"""Comandos de la Fase 5: preparar, revisar (aprobar / editar / rechazar), publicar y publicaciones."""

import typer
from sqlalchemy import select

from meli.cli_products import _linked_services, _settings, budget_ok
from meli.config import Settings
from meli.db.models import Listing, ListingStatus, PriceRecommendation, Product
from meli.errors import MeliError
from meli.orchestrator.listing import LISTING_TYPES, ListingError, ListingService
from meli.orchestrator.workflow import CONDITION_WORDS, Workflow
from meli.pricing.api_costs import Usage
from meli.pricing.engine import ars
from meli.prompts import confirm
from meli.services import build_listing_service, build_workflow

LISTING_LABELS = {
    ListingStatus.DRAFT: ("Borrador", "cyan"),
    ListingStatus.PUBLISHING: ("Publicando (verificar)", "yellow"),
    ListingStatus.PUBLISHED: ("Publicado", "green"),
    ListingStatus.REJECTED: ("Rechazado", "magenta"),
}
CONFIRM_WORD = "publicar"
# Costo aproximado de redactar los textos de una publicación (≈ 2.500 tokens de entrada y 800 de salida)
_TEXT_USAGE = Usage(input_tokens=2500, output_tokens=800)


def _label(status: str) -> str:
    text, color = LISTING_LABELS.get(status, (status, "white"))
    return typer.style(text, fg=color)


def latest_listing(sessions, product_id: int) -> Listing | None:
    with sessions() as session:
        return session.scalars(
            select(Listing).where(Listing.product_id == product_id).order_by(Listing.id.desc())
        ).first()


def _run_prepare(settings: Settings, service: ListingService, ids: list[int] | None, yes: bool) -> list[int]:
    targets = ids or service.pending_ids()
    if not targets:
        typer.echo("No hay productos con precio para preparar.")
        return []
    with_ai = [pid for pid in targets if service.needs_texts(pid)]
    if with_ai:
        cost = len(with_ai) * _TEXT_USAGE.cost(settings.listing_model or settings.vision_model)
        typer.echo(f"Redactar {len(with_ai)} publicación(es) ≈ US$ {cost:.2f} (el resto reusa sus textos, sin costo)")
        if not yes and not confirm("¿Seguimos?", default=True):
            return []
        if not budget_ok(settings, service._sessions, cost, yes):
            return []
    ready = []
    typer.echo(f"Preparando {len(targets)} publicación(es) y validándolas con Mercado Libre (no se publica nada)...")
    for product_id in targets:
        report = service.prepare(product_id)
        state = typer.style("lista para revisar", fg="green") if report.ready else typer.style("con pendientes", fg="yellow")
        typer.echo(f"  #{product_id} {report.folder}: {report.message or state}")
        if report.ready:
            ready.append(product_id)
    typer.echo("Vista previa y aprobación: ./meli revisar")
    return ready


def print_preview(session, listing: Listing) -> None:
    product = session.get(Product, listing.product_id)
    rec = session.get(PriceRecommendation, listing.recommendation_id) if listing.recommendation_id else None
    typer.secho(f"\n━━ #{product.id} {product.folder_path} · publicación {listing.id} · ", bold=True, nl=False)
    typer.echo(_label(listing.status))
    field = "Nombre (family_name)" if "family_name" in listing.payload else "Título"
    typer.secho(f"\n{listing.name}", bold=True)
    typer.echo(f"  {field}, {len(listing.name)} caracteres")
    others = [n for n in listing.name_options if n != listing.name]
    if others:
        typer.echo("  Alternativas: " + " · ".join(others))
    ident = product.identifications[-1] if product.identifications else None
    if ident:
        typer.echo(f"\nCategoría: {' > '.join(ident.category_path)} ({ident.category_id})")
    condition = next((a.get("value_name") for a in listing.payload.get("attributes", []) if a["id"] == "ITEM_CONDITION"), None)
    warranty = " · ".join(t["value_name"] for t in listing.payload.get("sale_terms", []))
    shipping = (listing.payload.get("shipping") or {}).get("mode", "sin definir")
    typer.echo(f"Estado: {condition or 'según ITEM_CONDITION'} · Garantía: {warranty} · Envío: {shipping} · "
               f"Tipo: {LISTING_TYPES.get(listing.listing_type_id, listing.listing_type_id)} · Cantidad: {listing.quantity}")

    typer.echo(f"\nPrecio: {ars(listing.price) if listing.price else 'sin precio'}"
               + (" (editado por vos)" if "price" in listing.edited else ""))
    if rec and rec.strategies:
        typer.echo("  Recomendados: " + " · ".join(f"{s['label']} {ars(s['price'])}" for s in rec.strategies.values()))
    if rec and rec.confidence:
        color = {"alta": "green", "media": "yellow", "baja": "red"}[rec.confidence]
        typer.echo("  Precisión: " + typer.style(rec.confidence, fg=color))
    for listing_type, fee in (listing.fees or {}).items():
        mark = "→" if listing_type == listing.listing_type_id else " "
        approx = "" if fee["exact"] else " (aprox.: falta el peso)"
        extra = " · cuotas sin interés" if listing_type == "gold_pro" else ""
        typer.echo(f"  {mark} {LISTING_TYPES[listing_type]:<8} comisión {ars(fee['fee'])}{approx} · recibís {ars(fee['net'])}{extra}")

    photos = [i.filename for i in product.images if i.usable]
    typer.echo(f"\nFotos ({len(photos)}), la primera es la portada. Se suben al aprobar, sin metadatos (sin ubicación GPS).")
    names = {a_id: a["name"] for a_id, a in (ident.attributes if ident else {}).items()}
    origin = {a_id: a for a_id, a in (ident.attributes if ident else {}).items()}
    typer.echo("\nAtributos (origen de cada dato):")
    for a in listing.payload.get("attributes", []):
        value = origin.get(a["id"], {}).get("value") or a.get("value_name") or f"(id {a.get('value_id')})"
        src = origin.get(a["id"], {})
        where = f" ({src['source']}{': ' + src['url'] if src.get('url') else ''})" if src else ""
        typer.echo(f"  {names.get(a['id'], a['id'])[:28]:<28} {str(value)[:44]}{where}")
    typer.echo("\nDescripción:")
    for line in listing.description.splitlines():
        typer.echo(f"  {line}")

    if listing.quality:
        q = listing.quality
        typer.echo(f"\nCalidad estimada: {q['level']} ({q['score']}/100)")
        for item in q["todo"]:
            typer.echo(f"  · {item}")
    typer.echo("\nControles:")
    for b in listing.blocking:
        typer.secho(f"  ✗ {b}", fg="red")
    for w in listing.warnings:
        typer.secho(f"  ! {w}", fg="yellow")
    if not listing.blocking:
        typer.secho("  ✓ Mercado Libre validó la publicación (las fotos se validan al subirlas).", fg="green")
    if listing.item_id:
        typer.echo(f"\nPublicada: {listing.item_id} {listing.permalink or ''}")
    if listing.last_error:
        typer.secho(f"\nÚltimo error: {listing.last_error}", fg="red")


def _reflow(workflow: Workflow, product_id: int) -> None:
    report = workflow.reflow(product_id)
    if report.needs_research and confirm(f"Hace falta investigar el precio de nuevo (≈ US$ {report.research_cost:.2f}). ¿Seguimos?",
                                         default=False):
        report = workflow.reflow(product_id, allow_research=True)
    if report.needs_texts and confirm(f"Hace falta redactar la publicación de nuevo (≈ US$ {_TEXT_USAGE.cost('claude-opus-5-5'):.2f}). ¿Seguimos?",
                                      default=True):
        report = workflow.reflow(product_id, allow_texts=True)
    for step in report.steps:
        typer.echo(f"  • {step}")


def _allowed_conditions(session, listing: Listing) -> list[str]:
    product = session.get(Product, listing.product_id)
    ident = product.identifications[-1] if product.identifications else None
    allowed = ident.allowed_conditions if ident and ident.allowed_conditions else list(CONDITION_WORDS)
    return [c for c in allowed if c in CONDITION_WORDS]


def _edit(services, service: ListingService, workflow: Workflow, listing: Listing) -> None:
    typer.echo("Qué querés cambiar: [1] nombre  [2] precio  [3] cantidad  [4] descripción  [5] tipo de publicación\n"
               "                    [6] estado  [7] código de barras  [8] producto del catálogo")
    choice = typer.prompt("Opción", default="").strip()
    try:
        if choice == "1":
            for i, option in enumerate(listing.name_options, 1):
                typer.echo(f"  {i}) {option}")
            answer = typer.prompt("Número de alternativa o nombre nuevo", default=listing.name)
            pick = answer.isdigit() and 0 < int(answer) <= len(listing.name_options)
            service.edit(listing.id, name=listing.name_options[int(answer) - 1] if pick else answer)
        elif choice == "2":
            answer = typer.prompt("Precio en pesos", default=str(round(listing.price or 0)))
            service.edit(listing.id, price=float(answer.replace(".", "").replace(",", ".")))
        elif choice == "3":
            service.edit(listing.id, quantity=int(typer.prompt("Cantidad", default=str(listing.quantity))))
        elif choice == "4":
            text = typer.edit(listing.description)
            if text is not None:
                service.edit(listing.id, description=text)
        elif choice == "5":
            answer = typer.prompt("Tipo: clasica o premium", default="clasica").strip().lower()
            service.edit(listing.id, listing_type_id="gold_pro" if answer.startswith("p") else "gold_special")
        elif choice == "6":
            with services.sessions() as session:
                options = _allowed_conditions(session, listing)
            for i, c in enumerate(options, 1):
                typer.echo(f"  {i}) {CONDITION_WORDS[c]}")
            answer = typer.prompt("Estado (número)", default="")
            if answer.isdigit() and 0 < int(answer) <= len(options):
                workflow.set_condition(listing.product_id, options[int(answer) - 1])
                _reflow(workflow, listing.product_id)
        elif choice == "7":
            answer = typer.prompt("Código de barras (números) o motivo si no tiene", default="").strip()
            if answer:
                workflow.set_barcode(listing.product_id, answer)
                _reflow(workflow, listing.product_id)
        elif choice == "8":
            with services.sessions() as session:
                product = session.get(Product, listing.product_id)
                ident = product.identifications[-1] if product.identifications else None
                candidates = [c for c in (ident.candidates if ident else []) if not c["conflicts"]][:5]
            for i, c in enumerate(candidates, 1):
                typer.echo(f"  {i}) {c['name']} ({c['product_id']})")
            typer.echo(f"  {len(candidates) + 1}) ninguno de estos")
            answer = typer.prompt("Producto (número)", default="")
            if answer.isdigit() and 0 < int(answer) <= len(candidates) + 1:
                chosen = candidates[int(answer) - 1]["product_id"] if int(answer) <= len(candidates) else None
                workflow.choose_catalog(listing.product_id, chosen)
                _reflow(workflow, listing.product_id)
    except ValueError:
        typer.secho("Valor inválido, no se cambió nada.", fg="red")
    except (ListingError, MeliError) as exc:
        typer.secho(str(exc), fg="red")


def _publish(service: ListingService, listing: Listing) -> bool:
    try:
        report = service.publish(listing.id)
    except (ListingError, MeliError) as exc:
        typer.secho(str(exc), fg="red")
        return False
    if report.item_id:
        typer.secho(f"✓ Publicado: {report.item_id} {report.permalink or ''}", fg="green")
    if report.message:
        typer.secho(report.message, fg="yellow")
    return bool(report.item_id)


def _approve(service: ListingService, listing: Listing) -> bool:
    if listing.blocking:
        typer.secho("No se puede aprobar: resolvé primero los controles marcados con ✗.", fg="red")
        return False
    if listing.warnings and not confirm("Hay avisos (!). ¿Los revisaste y querés seguir?", default=False):
        return False
    typer.secho(f"\nVas a publicar en Mercado Libre: '{listing.name}' a {ars(listing.price)}.", bold=True)
    if typer.prompt(f"Para confirmar escribí '{CONFIRM_WORD}'", default="").strip().lower() != CONFIRM_WORD:
        typer.echo("No se publicó.")
        return False
    return _publish(service, listing)


def _review(services, service: ListingService, workflow: Workflow, product_ids: list[int]) -> None:
    for product_id in product_ids:
        while True:
            listing = latest_listing(services.sessions, product_id)
            if listing is None or listing.status != ListingStatus.DRAFT:
                break
            with services.sessions() as session:
                print_preview(session, session.get(Listing, listing.id))
            typer.echo("\n[a] Aprobar y publicar  [e] Editar o corregir  [r] Rechazar  [s] Saltear")
            choice = typer.prompt("Opción", default="s").strip().lower()
            if choice == "a":
                if _approve(service, listing):
                    break
            elif choice == "e":
                _edit(services, service, workflow, listing)
            elif choice == "r":
                if confirm("¿Rechazar esta publicación? (no se publica; podés volver a prepararla)", default=False):
                    service.reject(listing.id)
                    typer.echo("Rechazada.")
                    break
            else:
                break


def _batch(services, service: ListingService, product_ids: list[int]) -> None:
    """Aprobación por lote: solo los borradores sin controles que bloqueen ni avisos."""
    with services.sessions() as session:
        drafts = [l for l in session.scalars(select(Listing).where(Listing.status == ListingStatus.DRAFT,
                                                                   Listing.product_id.in_(product_ids)))]
    clean = [l for l in drafts if not l.blocking and not l.warnings]
    skipped = len(drafts) - len(clean)
    if not clean:
        typer.echo("No hay borradores sin pendientes ni avisos para aprobar en lote. Revisalos de a uno: ./meli revisar")
        return
    typer.echo("Se van a publicar:")
    for l in clean:
        typer.echo(f"  #{l.product_id:<4} {ars(l.price):>12}  {l.name}")
    if skipped:
        typer.echo(f"({skipped} con pendientes o avisos quedan afuera: revisalos de a uno.)")
    word = f"{CONFIRM_WORD} {len(clean)}"
    if typer.prompt(f"Para confirmar escribí '{word}'", default="").strip().lower() != word:
        typer.echo("No se publicó nada.")
        return
    for l in clean:
        typer.echo(f"#{l.product_id}: ", nl=False)
        _publish(service, l)


def register(app: typer.Typer) -> None:
    @app.command()
    def preparar(
        numeros: list[int] = typer.Argument(None, help="Productos a preparar. Sin indicar: los que tienen precio."),
        si: bool = typer.Option(False, "--si", help="No pide confirmar el costo de redactar."),
    ) -> None:
        """Arma la publicación (nombre, descripción, atributos, precio) y la valida con Mercado Libre, sin publicar."""
        settings = _settings()
        with _linked_services(settings, "preparar publicaciones") as services:
            if services is None:
                return
            service = build_listing_service(services)
            try:
                ready = _run_prepare(settings, service, numeros or None, si)
                if settings.auto_publish and ready:
                    typer.secho("AUTO_PUBLISH=true: se publican las que pasaron todos los controles sin avisos.", fg="yellow")
                    service.origin = "automatico"
                    for product_id in ready:
                        listing = latest_listing(services.sessions, product_id)
                        if listing and not listing.blocking and not listing.warnings:
                            report = service.publish(listing.id)
                            typer.echo(f"  #{product_id}: {report.item_id or report.message}")
            except (ListingError, MeliError) as exc:
                typer.secho(str(exc), fg="red", err=True)
                raise typer.Exit(1) from exc

    @app.command()
    def revisar(
        numeros: list[int] = typer.Argument(None, help="Productos a revisar. Sin indicar: todos los borradores."),
        lote: bool = typer.Option(False, "--lote", help="Aprueba juntos los borradores sin pendientes ni avisos."),
    ) -> None:
        """Vista previa de cada publicación para aprobarla y publicarla, editarla o rechazarla."""
        settings = _settings()
        with _linked_services(settings, "revisar publicaciones") as services:
            if services is None:
                return
            service = build_listing_service(services)
            with services.sessions() as session:
                ids = numeros or list(session.scalars(
                    select(Listing.product_id).where(Listing.status == ListingStatus.DRAFT).order_by(Listing.product_id)
                ))
            if not ids:
                typer.echo("No hay borradores para revisar. Primero: ./meli preparar")
                return
            if lote:
                _batch(services, service, ids)
            else:
                _review(services, service, build_workflow(services), ids)

    @app.command()
    def publicar(numero: int = typer.Argument(..., help="Número de publicación (lo muestra ./meli publicaciones)")) -> None:
        """Retoma una publicación: verifica por SKU si quedó a medias o reintenta cargar la descripción."""
        settings = _settings()
        with _linked_services(settings, "publicar") as services:
            if services is None:
                return
            with services.sessions() as session:
                listing = session.get(Listing, numero)
            if listing is None:
                typer.secho("No existe esa publicación.", fg="red")
                raise typer.Exit(1)
            if listing.status == ListingStatus.DRAFT:
                typer.echo("Es un borrador: se aprueba desde la vista previa (./meli revisar).")
                return
            try:
                report = build_listing_service(services).publish(numero)
            except (ListingError, MeliError) as exc:
                typer.secho(str(exc), fg="red", err=True)
                raise typer.Exit(1) from exc
            typer.echo(f"{_label(report.status)} {report.item_id or ''} {report.permalink or ''}")
            if report.message:
                typer.secho(report.message, fg="yellow")

    @app.command()
    def publicaciones() -> None:
        """Lista las publicaciones: borradores, publicadas y rechazadas."""
        settings = _settings()
        from meli.services import build_database

        engine, sessions = build_database(settings)
        try:
            with sessions() as session:
                rows = session.scalars(select(Listing).order_by(Listing.id)).all()
                if not rows:
                    typer.echo("Todavía no hay publicaciones. Primero: ./meli preparar")
                for l in rows:
                    price = ars(l.price) if l.price else "-"
                    typer.echo(f"{l.id:<4} #{l.product_id:<4} {_label(l.status):<30} {price:>12}  {l.name[:50]}  {l.item_id or ''}")
        finally:
            engine.dispose()
