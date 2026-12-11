"""Comandos de la Fase 6: monitoreo de publicaciones."""

import typer

from meli.monitor.rules import translate_alert
from sqlalchemy import select

from meli.cli_products import _linked_services, _settings
from meli.db.models import ItemSnapshot, MonitorAlert, MonitoredItem, PriceProposal, ProposalStatus
from meli.monitor.service import MonitorError
from meli.pricing.engine import ars
from meli.prompts import confirm
from meli.services import build_monitor

monitor_app = typer.Typer(help="Monitoreo de publicaciones: estado, precio, mercado, visitas, ventas, stock y preguntas.")
SEVERITY_COLOR = {"urgente": "red", "aviso": "yellow", "info": "white"}
OUTSIDE_WORD = "aplicar"


def _print_status(services) -> None:
    with services.sessions() as session:
        items = session.scalars(select(MonitoredItem).order_by(MonitoredItem.title)).all()
        if not items:
            typer.echo("No hay publicaciones en el monitoreo. Sumá las que ya tenías: ./meli monitor adoptar")
            return
        typer.echo(f"{'Publicación':<42} {'Precio':>12} {'Stock':>5} {'Vend.':>5} {'Visitas 30d':>11} {'Calidad':>8}")
        for it in items:
            snap = session.scalars(select(ItemSnapshot).where(ItemSnapshot.item_id == it.item_id)
                                   .order_by(ItemSnapshot.id.desc())).first()
            if snap is None:
                typer.echo(f"{it.title[:42]:<42} (sin revisar todavía)")
                continue
            state = "" if snap.status == "active" else f"  [{snap.status}]"
            typer.echo(f"{it.title[:42]:<42} {ars(snap.price) if snap.price else '-':>12} {snap.available_quantity or 0:>5} "
                       f"{snap.sold_quantity or 0:>5} {snap.visits_30d if snap.visits_30d is not None else '-':>11} "
                       f"{snap.quality_score if snap.quality_score is not None else '-':>8}{state}")
        alerts = session.scalars(select(MonitorAlert).where(MonitorAlert.seen.is_(False)).order_by(MonitorAlert.id)).all()
        if alerts:
            typer.echo("\nAlertas nuevas:")
            for a in alerts:
                title = session.get(MonitoredItem, a.item_id).title[:30]
                typer.secho(f"  [{a.severity}] {title}: {translate_alert(a.message)}", fg=SEVERITY_COLOR.get(a.severity, "white"))
        pending = session.scalars(select(PriceProposal).where(PriceProposal.status == ProposalStatus.PENDING)).all()
        if pending:
            typer.echo(f"\n{len(pending)} propuesta(s) de precio esperando tu aprobación: ./meli monitor precios")


@monitor_app.callback(invoke_without_command=True)
def monitor(ctx: typer.Context) -> None:
    """Revisa ahora todas las publicaciones (lecturas gratis de la API) y muestra alertas y propuestas."""
    if ctx.invoked_subcommand:
        return
    with _linked_services(_settings(), "monitorear") as services:
        if services is None:
            return
        report = build_monitor(services).check_all()
        typer.echo(f"Revisadas: {report.checked}.")
        for line in report.applied:
            typer.secho(f"  Precio ajustado: {line}", fg="green")
        for line in report.errors:
            typer.secho(f"  {line}", fg="red")
        _print_status(services)


@monitor_app.command("adoptar")
def adopt() -> None:
    """Suma al monitoreo las publicaciones activas que ya tenías en la cuenta (creadas a mano)."""
    with _linked_services(_settings(), "monitorear") as services:
        if services is None:
            return
        adopted = build_monitor(services).adopt_account_items()
        typer.echo(f"Se sumaron {len(adopted)} publicación(es)" + (f": {', '.join(adopted)}" if adopted else "."))
        if adopted:
            typer.echo("Límites de precio por defecto: ±15 % del precio actual. Cambialos con ./meli monitor limites")


@monitor_app.command("precios")
def prices() -> None:
    """Revisa las propuestas de precio: aplicar o rechazar cada una (nada se aplica sin tu aprobación)."""
    with _linked_services(_settings(), "cambiar precios") as services:
        if services is None:
            return
        service = build_monitor(services)
        with services.sessions() as session:
            pending = [(p, session.get(MonitoredItem, p.item_id)) for p in session.scalars(
                select(PriceProposal).where(PriceProposal.status == ProposalStatus.PENDING).order_by(PriceProposal.id))]
        if not pending:
            typer.echo("No hay propuestas de precio pendientes.")
            return
        for p, item in pending:
            typer.secho(f"\n{item.title}", bold=True)
            typer.echo(f"  {ars(p.current_price)} → {ars(p.proposed_price)}  ·  {p.reason}")
            typer.echo(f"  Tus límites: {ars(item.price_floor) if item.price_floor else 'sin mínimo'} a "
                       f"{ars(item.price_ceiling) if item.price_ceiling else 'sin máximo'}")
            if not p.within_limits:
                typer.secho("  Queda FUERA de tus límites.", fg="yellow")
            choice = typer.prompt("  [a] aplicar  [r] rechazar  [s] saltear", default="s").strip().lower()
            try:
                if choice == "a":
                    if not p.within_limits and typer.prompt(f"  Para cruzar tus límites escribí '{OUTSIDE_WORD}'",
                                                            default="").strip().lower() != OUTSIDE_WORD:
                        typer.echo("  No se cambió.")
                        continue
                    if p.within_limits and not confirm(f"  ¿Cambiar el precio en Mercado Libre a {ars(p.proposed_price)}?", default=False):
                        continue
                    typer.secho(f"  ✓ Precio cambiado a {ars(service.apply(p.id))}.", fg="green")
                elif choice == "r":
                    service.reject(p.id)
                    typer.echo("  Rechazada.")
            except MonitorError as exc:
                typer.secho(f"  {exc}", fg="red")


@monitor_app.command("limites")
def limits(item_id: str, minimo: float = typer.Argument(..., help="Precio mínimo"),
           maximo: float = typer.Argument(..., help="Precio máximo")) -> None:
    """Cambia los límites de precio de una publicación (ningún ajuste los cruza sin tu aprobación)."""
    with _linked_services(_settings(), "monitorear") as services:
        if services is None:
            return
        try:
            build_monitor(services).set_limits(item_id, minimo, maximo)
        except MonitorError as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(1) from exc
        typer.echo(f"Límites de {item_id}: {ars(minimo)} a {ars(maximo)}.")


@monitor_app.command("stock")
def stock(item_id: str, cantidad: int = typer.Argument(..., help="Unidades a sumar")) -> None:
    """Suma unidades al stock de una publicación (por ejemplo, otra unidad nueva igual)."""
    with _linked_services(_settings(), "cambiar stock") as services:
        if services is None:
            return
        if not confirm(f"¿Sumar {cantidad} unidad(es) a {item_id} en Mercado Libre?", default=False):
            return
        try:
            total = build_monitor(services).add_stock(item_id, cantidad)
        except MonitorError as exc:
            typer.secho(str(exc), fg="red")
            raise typer.Exit(1) from exc
        typer.secho(f"✓ Stock de {item_id}: {total}.", fg="green")


@monitor_app.command("preguntas")
def questions() -> None:
    """Muestra las preguntas sin responder y te deja responderlas (con una sugerencia de la IA si querés)."""
    from meli.monitor.answers import AnswerError
    from meli.pricing.api_costs import Usage
    from meli.services import build_answer_service

    settings = _settings()
    with _linked_services(settings, "responder preguntas") as services:
        if services is None:
            return
        service = build_monitor(services)
        answers = build_answer_service(services)
        cost = Usage(3000, 300).cost(settings.answer_model or settings.vision_model)
        with services.sessions() as session:
            items = session.scalars(select(MonitoredItem).where(MonitoredItem.active.is_(True))).all()
        found = False
        for it in items:
            for q in service.questions(it.item_id):
                found = True
                typer.secho(f"\n{it.title}", bold=True)
                typer.echo(f"  Pregunta: {q.get('text')}")
                text = typer.prompt(f"  Tu respuesta (vacío = saltear, 'ia' = sugerir con IA ≈ US$ {cost:.2f})",
                                    default="").strip()
                if text.lower() == "ia":
                    try:
                        suggestion = answers.suggest(it.item_id, int(q["id"]))
                    except AnswerError as exc:
                        typer.secho(f"  {exc}", fg="red")
                        continue
                    typer.echo(f"  Sugerencia: {suggestion.draft}")
                    for w in suggestion.warnings:
                        typer.secho(f"  ! {w}", fg="yellow")
                    text = typer.prompt("  Respuesta a enviar (Enter = la sugerencia, vacío con '-' = saltear)",
                                        default=suggestion.draft).strip()
                    if text == "-":
                        continue
                if not text:
                    continue
                problems = answers.check(text)
                if problems:
                    typer.secho("  No se envió: " + " ".join(problems), fg="red")
                    continue
                try:
                    service.answer(q["id"], text)
                    answers.mark_sent(int(q["id"]), text)
                    typer.secho("  ✓ Respondida.", fg="green")
                except MonitorError as exc:
                    typer.secho(f"  {exc}", fg="red")
        if not found:
            typer.echo("No hay preguntas sin responder.")


@monitor_app.command("visto")
def seen() -> None:
    """Marca todas las alertas como vistas."""
    from meli.services import build_database

    engine, sessions = build_database(_settings())
    try:
        with sessions.begin() as session:
            for a in session.scalars(select(MonitorAlert).where(MonitorAlert.seen.is_(False))):
                a.seen = True
    finally:
        engine.dispose()
    typer.echo("Listo.")
