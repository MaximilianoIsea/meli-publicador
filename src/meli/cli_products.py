"""Comandos de productos: organize, scan, analyze, identify, pendientes, completar, price, process, products, show."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import typer
from sqlalchemy import select

from meli.agents.claude import AgentError
from meli.agents.condition import CONDITION_LABELS, GRADE_LABELS
from meli.catalog.matcher import MATCH_LABELS
from meli.config import Settings, get_settings
from meli.db.models import Product, ProductStatus
from meli.errors import ConfigError, MeliError
from meli.ingest.images import ISSUE_LABELS
from meli.ingest.organizer import REVIEW_FOLDER, OrganizePlan
from meli.ingest.scanner import ScanSummary
from meli.logging_setup import setup_logging
from meli.prompts import confirm
from meli.ingest.notes import NotesError, _parse_amount, _parse_weight, parse_notes, update_notes_file
from meli.orchestrator.identification import ProductIdentifier
from meli.orchestrator.questions import BLOCKS, OPTIONAL, PENDING_FILENAME, ProductQuestions, QuestionPlanner
from meli.orchestrator.related import existing_products
from meli.pricing.engine import ars
from meli.services import (
    Services,
    build_analyzer,
    build_database,
    build_identifier,
    build_organizer,
    build_pricer,
    build_refresher,
    build_scanner,
    build_services,
    has_anthropic_credentials,
)

STATUS_LABELS = {
    ProductStatus.PENDING_ANALYSIS: ("Pendiente de análisis", "cyan"),
    ProductStatus.ANALYZED: ("Analizado", "green"),
    ProductStatus.IDENTIFIED: ("Identificado", "green"),
    ProductStatus.PRICED: ("Con precio", "green"),
    ProductStatus.NEEDS_REVIEW: ("Requiere revisión", "yellow"),
    ProductStatus.ANALYSIS_ERROR: ("Error", "red"),
    ProductStatus.NO_IMAGES: ("Sin fotos válidas", "red"),
    ProductStatus.DUPLICATE: ("Duplicado", "magenta"),
    ProductStatus.FOLDER_MISSING: ("Carpeta no encontrada", "red"),
    ProductStatus.MISSING_INFO: ("Falta información", "yellow"),
    ProductStatus.DRAFT: ("Borrador para revisar", "cyan"),
    ProductStatus.PUBLISHED: ("Publicado", "green"),
    ProductStatus.REJECTED: ("Rechazado", "magenta"),
}


def _settings() -> Settings:
    settings = get_settings()
    setup_logging("WARNING" if settings.log_level.upper() == "INFO" else settings.log_level)
    return settings


def _status(status: str) -> str:
    label, color = STATUS_LABELS.get(status, (status, "white"))
    return typer.style(label, fg=color)


def _print_scan(summary: ScanSummary) -> None:
    for name in summary.new:
        typer.echo(f"  + nuevo:       {name}")
    for name in summary.changed:
        typer.echo(f"  ~ actualizado: {name}")
    for old, new in summary.moved:
        typer.echo(f"  → renombrado:  {old} → {new}")
    for name, original in summary.duplicates:
        typer.secho(f"  = duplicado:   {name} (mismas fotos que {original}, no se analiza)", fg="magenta")
    for name in summary.notes_updated:
        typer.echo(f"  i info.txt:    {name} (se recalcula sin volver a analizar las fotos)")
    for name in summary.repriced:
        typer.echo(f"  $ costo/peso:  {name} (se recalcula el precio, sin volver a analizar)")
    for name in summary.settling:
        typer.echo(f"  … copiando:    {name} (se procesa en el próximo escaneo)")
    for name, error in summary.errors:
        typer.secho(f"  ! error:       {name}: {error}", fg="red")
    for name in summary.missing:
        typer.secho(f"  - no está:     {name}", fg="red")
    total_changes = len(summary.new) + len(summary.changed) + len(summary.moved)
    typer.echo(f"Escaneo listo: {total_changes} con cambios, {len(summary.unchanged)} sin cambios.")


def _run_scan(settings: Settings) -> None:
    engine, sessions = build_database(settings)
    try:
        typer.echo(f"Escaneando {settings.products_dir.resolve()} ...")
        _print_scan(build_scanner(settings, sessions).scan())
    finally:
        engine.dispose()


def _print_plan(plan: OrganizePlan) -> None:
    total = sum(len(g.files) for g in plan.groups) + len(plan.to_review)
    typer.echo(f"Se encontraron {len(plan.groups)} producto(s) en {total} foto(s):")
    for group in plan.groups:
        units = f", {group.quantity} unidades" if group.quantity > 1 else ""
        target = f"sumar a {group.folder}/ (producto #{group.existing_product_id} existente)" if group.existing_product_id else f"{group.folder}/"
        typer.secho(f"  → {target}  ({len(group.files)} foto(s){units}) {group.description}", fg="green")
        typer.echo(f"       {', '.join(f.name for f in group.files)}")
    if plan.to_review:
        typer.secho(f"  → {REVIEW_FOLDER}/  ({len(plan.to_review)} foto(s) para que las ubiques vos)", fg="yellow")
        for path, reason in plan.to_review:
            typer.echo(f"       {path.name}: {reason}")
    for path in plan.settling:
        typer.echo(f"  … {path.name} se está copiando: se ordena en la próxima corrida")


def _run_organize(settings: Settings, source: Path | None, yes: bool) -> None:
    """Agrupa fotos sueltas por producto y las mueve a una subcarpeta cada uno."""
    organizer = build_organizer(settings)
    folder = source or settings.products_dir
    ready, _ = organizer.loose_photos(folder)
    if not ready:
        return
    if not has_anthropic_credentials(settings):
        typer.secho(
            f"Hay {len(ready)} foto(s) sueltas en {folder}, pero para ordenarlas falta la API key "
            "de Anthropic (./meli setup). Mientras tanto, podés crear las carpetas a mano.",
            fg="yellow",
        )
        return
    typer.echo(f"Ordenando {len(ready)} foto(s) sueltas en {folder} ...")
    engine, sessions = build_database(settings)
    try:
        with sessions() as session:
            existing = existing_products(session, settings.products_dir)
    finally:
        engine.dispose()
    try:
        plan = organizer.plan(folder, existing)
    except AgentError as exc:
        typer.secho(f"No se pudieron ordenar las fotos: {exc}", fg="red", err=True)
        return
    if plan.is_empty:
        return
    _print_plan(plan)
    if not yes and not confirm("¿Muevo las fotos así?", default=True):
        typer.echo("No se movió nada.")
        return
    moves = organizer.apply(plan)
    typer.secho(f"Listo: {len(moves)} foto(s) movidas. Historial en {settings.products_dir}/_historial_organizar.txt", fg="green")


def budget_ok(settings: Settings, sessions, estimate: float, yes: bool) -> bool:
    """Tope diario de IA: superarlo pide confirmación extra; con --si no se supera solo."""
    from meli.orchestrator.spending import check_budget

    check = check_budget(sessions, settings.ai_daily_budget_usd, estimate)
    if not check.over:
        return True
    typer.secho(f"Tope diario de IA: {check.message()}", fg="yellow")
    if yes:
        typer.secho("Con --si no se supera el tope: corrélo sin --si para confirmarlo, o subí AI_DAILY_BUDGET_USD.", fg="yellow")
        return False
    return confirm("¿Superar el tope de hoy igual?", default=False)


def _run_analyze(settings: Settings, ids: list[int] | None, retry_errors: bool, yes: bool = False) -> None:
    engine, sessions = build_database(settings)
    try:
        if not has_anthropic_credentials(settings):
            typer.secho("Falta la API key de Anthropic para analizar fotos. Corré ./meli setup.", fg="red", err=True)
            raise typer.Exit(1)
        analyzer = build_analyzer(settings, sessions)

        targets = ids or analyzer.pending_ids(retry_errors=retry_errors)
        if not targets:
            typer.echo("No hay productos pendientes de análisis.")
            return
        from meli.orchestrator.spending import average_vision_cost

        if not budget_ok(settings, sessions, len(targets) * average_vision_cost(sessions), yes):
            typer.echo("No se analizó nada.")
            return
        typer.echo(f"Analizando {len(targets)} producto(s) con {settings.vision_model}...")
        for product_id in targets:
            typer.echo(f"  #{product_id} ...", nl=False)
            report = analyzer.analyze(product_id)
            typer.echo(f" {report.folder}: {_status(report.status)}")
            if report.message:
                typer.echo(f"      {report.message}")
        typer.echo("Detalle de cada uno: ./meli show <número>")
    finally:
        engine.dispose()


@contextmanager
def _linked_services(settings: Settings, purpose: str) -> Iterator[Services | None]:
    """Servicios con la cuenta de Mercado Libre vinculada, o None con un aviso de qué hacer."""
    try:
        settings.require_oauth()
    except ConfigError:
        typer.secho(f"Para {purpose} falta configurar la cuenta de Mercado Libre: ./meli setup", fg="yellow")
        yield None
        return
    services = build_services(settings)
    try:
        if services.tokens.current() is None:
            typer.secho(f"Para {purpose} falta vincular tu cuenta: ./meli auth login", fg="yellow")
            yield None
        else:
            yield services
    finally:
        services.close()


@contextmanager
def open_identifier(settings: Settings) -> Iterator[ProductIdentifier | None]:
    """El identificador necesita la cuenta de Mercado Libre vinculada (el catálogo usa el token)."""
    with _linked_services(settings, "identificar en el catálogo") as services:
        yield build_identifier(services) if services else None


@contextmanager
def open_pricer(settings: Settings):
    """El pricer necesita la cuenta de ML (comisiones, catálogo) y credenciales de Anthropic (búsqueda web)."""
    if not has_anthropic_credentials(settings):
        typer.secho("Para investigar precios falta la API key de Anthropic: ./meli setup", fg="yellow")
        yield None
        return
    with _linked_services(settings, "calcular comisiones y precios") as services:
        yield build_pricer(services) if services else None


def _run_refresh(settings: Settings) -> None:
    """Cambios en info.txt: recalcula el estado con la política, sin volver a analizar las fotos."""
    engine, sessions = build_database(settings)
    try:
        refresher = build_refresher(settings, sessions)
        ids = refresher.notes_changed_ids()
        if ids:
            typer.echo(f"Recalculando {len(ids)} producto(s) por cambios en info.txt (sin IA)...")
            for product_id in ids:
                report = refresher.refresh_from_notes(product_id)
                typer.echo(f"  #{product_id} {report.folder}: {_status(report.status)}")
            typer.echo()
    finally:
        engine.dispose()


def _run_questions(settings: Settings, quiet: bool = False) -> list[ProductQuestions]:
    engine, sessions = build_database(settings)
    try:
        pending = QuestionPlanner(sessions, settings.products_dir).update()
    finally:
        engine.dispose()
    blocking = [pq for pq in pending if pq.blocking]
    if pending and not quiet:
        typer.secho(
            f"{len(pending)} producto(s) con información pendiente"
            + (f" ({len(blocking)} sin precio hasta que respondas)" if blocking else "")
            + f". Respondé con ./meli completar · resumen en {settings.products_dir}/{PENDING_FILENAME}",
            fg="yellow",
        )
    return pending


def _run_price(settings: Settings, ids: list[int] | None, yes: bool = False, fresh: bool = False,
               mode: str | None = None) -> None:
    from meli.agents.research import RESEARCH_MODES, research_mode

    with open_pricer(settings) as pricer:
        if pricer is None:
            return
        targets = ids or pricer.pending_ids()
        if not targets:
            typer.echo("No hay productos para investigar precios.")
            return
        to_research = targets if fresh else [pid for pid in targets if pricer.needs_research(pid)]
        if to_research:
            if mode is None and not yes:
                typer.echo("Modos de búsqueda:")
                for m in RESEARCH_MODES.values():
                    cost = len(to_research) * pricer.estimated_research_cost(m.key)
                    typer.echo(f"  {m.key:<10} ≈ US$ {cost:.2f}  {m.description}")
                mode = typer.prompt("¿Qué modo usamos?", default=pricer.default_mode)
            mode = research_mode(mode, pricer.default_mode)
            estimate = len(to_research) * pricer.estimated_research_cost(mode)
            reused = len(targets) - len(to_research)
            typer.echo(
                f"Investigar {len(to_research)} producto(s), búsqueda {RESEARCH_MODES[mode].label.lower()}, ≈ US$ {estimate:.2f}"
                + (f" ({reused} reusan una investigación vigente, sin costo)" if reused else "")
            )
            if not yes and not confirm("¿Seguimos?", default=True):
                typer.echo("No se investigó nada. Cuando quieras: ./meli price")
                return
            if not budget_ok(settings, pricer._sessions, estimate, yes):
                typer.echo("No se investigó nada.")
                return
        typer.echo(f"Calculando precios de {len(targets)} producto(s) (búsqueda web + Mercado Libre)...")
        try:
            for product_id in targets:
                typer.echo(f"  #{product_id} ...", nl=False)
                report = pricer.price(product_id, fresh=fresh, mode=mode)
                price = f" · {ars(report.price)}" if report.price else ""
                typer.echo(f" {report.folder}: {_status(report.status)}{price}")
                if report.message:
                    typer.echo(f"      {report.message}")
        except MeliError as exc:
            typer.secho(f"\n{exc}", fg="red", err=True)
            raise typer.Exit(1) from exc
        typer.echo("Detalle y cálculo: ./meli show <número>")


def _run_identify(settings: Settings, ids: list[int] | None) -> None:
    with open_identifier(settings) as identifier:
        if identifier is None:
            return
        targets = ids or identifier.pending_ids()
        if not targets:
            typer.echo("No hay productos para identificar.")
            return
        typer.echo(f"Identificando {len(targets)} producto(s) en Mercado Libre...")
        try:
            for product_id in targets:
                typer.echo(f"  #{product_id} ...", nl=False)
                report = identifier.identify(product_id)
                typer.echo(f" {report.folder}: {_status(report.status)}")
                if report.message:
                    typer.echo(f"      {report.message}")
        except MeliError as exc:
            typer.secho(f"\n{exc}", fg="red", err=True)
            raise typer.Exit(1) from exc
        typer.echo("Detalle de cada uno: ./meli show <número>")


def register(app: typer.Typer) -> None:
    @app.command()
    def organize(
        carpeta: str = typer.Argument(None, help="Carpeta con productos mezclados. Sin indicar: las fotos sueltas en productos/."),
        si: bool = typer.Option(False, "--si", help="Mueve sin pedir confirmación."),
    ) -> None:
        """Ordena fotos sueltas en una subcarpeta por producto (nombre por marca y modelo)."""
        settings = _settings()
        source = None
        if carpeta:
            source = settings.products_dir / carpeta
            if not source.is_dir():
                typer.secho(f"No existe la carpeta {source}.", fg="red")
                raise typer.Exit(1)
        if not build_organizer(settings).loose_photos(source)[0]:
            typer.echo("No hay fotos sueltas para ordenar.")
            return
        _run_organize(settings, source, si)

    @app.command()
    def scan() -> None:
        """Busca productos nuevos o con fotos nuevas en la carpeta de productos."""
        _run_scan(_settings())

    @app.command()
    def analyze(
        ids: list[int] = typer.Argument(None, help="Números de producto. Sin números: todos los pendientes."),
        reintentar: bool = typer.Option(False, "--reintentar", help="Incluye los que terminaron con error."),
    ) -> None:
        """Analiza las fotos con IA: identifica el producto y evalúa su estado."""
        _run_analyze(_settings(), ids, reintentar)

    @app.command()
    def identify(
        ids: list[int] = typer.Argument(None, help="Números de producto. Sin números: todos los analizados pendientes."),
    ) -> None:
        """Confirma el producto en Mercado Libre: categoría, catálogo y atributos obligatorios."""
        _run_identify(_settings(), ids)

    @app.command()
    def pendientes() -> None:
        """Lista lo que falta en cada producto y actualiza productos/_PENDIENTES.txt."""
        settings = _settings()
        pending = _run_questions(settings)
        if not pending:
            typer.echo("No hay información pendiente.")
            return
        for pq in pending:
            typer.secho(f"\n#{pq.product_id} {pq.name}  ({pq.folder})", bold=True)
            for q in pq.questions:
                typer.echo(f"  [{q.level}] {q.label}" + (f" · {q.help}" if q.help else ""))

    @app.command()
    def completar(
        ids: list[int] = typer.Argument(None, help="Números de producto. Sin números: todos los que tienen pendientes."),
        opcionales: bool = typer.Option(True, "--opcionales/--sin-opcionales", help="Preguntar también costo y peso."),
    ) -> None:
        """Responde lo que falta producto por producto y lo guarda en el info.txt de cada carpeta."""
        settings = _settings()
        engine, sessions = build_database(settings)
        try:
            pending = QuestionPlanner(sessions, settings.products_dir).update()
        finally:
            engine.dispose()
        pending = [pq for pq in pending if not ids or pq.product_id in ids]
        if not pending:
            typer.echo("No hay información pendiente.")
            return
        _ask_all(settings, pending, opcionales)
        if confirm("¿Recalculo ahora con los datos nuevos?", default=True):
            _run_pipeline(settings, False, False)

    @app.command()
    def price(
        ids: list[int] = typer.Argument(None, help="Números de producto. Sin números: todos los identificados pendientes."),
        si: bool = typer.Option(False, "--si", help="Investiga sin pedir confirmación del costo."),
        de_nuevo: bool = typer.Option(False, "--investigar-de-nuevo", help="No reusa la investigación vigente (se paga de nuevo)."),
        modo: str = typer.Option(None, "--modo", help="intensa (más búsquedas, más precisa) o economica (más barata). "
                                 "Sin indicarlo, pregunta mostrando el costo de cada uno."),
    ) -> None:
        """Investiga precios en la web y en Mercado Libre y recomienda un precio con su explicación."""
        if de_nuevo and not ids:
            typer.secho("Con --investigar-de-nuevo indicá los números de producto (para no pagar todo de nuevo).", fg="yellow")
            raise typer.Exit(1)
        _run_price(_settings(), ids, si, de_nuevo, modo)

    @app.command()
    def process(
        reintentar: bool = typer.Option(False, "--reintentar", help="Incluye los que terminaron con error."),
        si: bool = typer.Option(False, "--si", help="Sin confirmaciones: ordena las fotos e investiga precios directamente."),
        drive: bool = typer.Option(False, "--drive", help="Antes baja las fotos nuevas de la carpeta de Google Drive."),
    ) -> None:
        """Ordena las fotos sueltas, escanea, analiza, identifica, pregunta lo que falta e investiga precios."""
        settings = _settings()
        if drive:
            from meli.cli_drive import run_sync
            from meli.drive.auth import DriveAuthError

            try:
                if run_sync(settings) is None:
                    typer.secho("Drive no está configurado: ./meli drive connect", fg="yellow")
            except DriveAuthError as exc:
                typer.secho(f"{exc} (se sigue con lo que ya está en productos/)", fg="yellow")
        _run_organize(settings, None, si)
        _run_pipeline(settings, reintentar, si)

    @app.command("categoria")
    def categoria(
        product_id: int = typer.Argument(..., help="Número de producto."),
        codigo: str = typer.Argument(None, help="Código de la categoría a usar (ej. MLA1234)."),
        buscar: str = typer.Option(None, "--buscar", help="Buscar categorías por texto, ej. \"mesa de luz\"."),
        sugerida: bool = typer.Option(False, "--sugerida", help="Volver a la categoría que sugiere Mercado Libre."),
    ) -> None:
        """Muestra o cambia la categoría de Mercado Libre de un producto (gratis, sin IA)."""
        from meli.services import build_workflow

        with _linked_services(_settings(), "consultar categorías") as services:
            if services is None:
                raise typer.Exit(1)
            workflow = build_workflow(services)
            if not codigo and not sugerida:
                options = workflow.category_options(product_id, buscar)
                if not options:
                    typer.echo("Mercado Libre no sugirió categorías. Probá con --buscar \"texto\".")
                    return
                typer.echo("Categorías posibles:" if not buscar else f"Categorías para \"{buscar}\":")
                for o in options:
                    typer.echo(f"  {o['id']:<10} {' > '.join(o['path'])}")
                typer.echo(f"Para usar una: ./meli categoria {product_id} <código>")
                return
            try:
                report = workflow.set_category(product_id, None if sugerida else codigo)
            except ValueError as exc:
                typer.secho(str(exc), fg="red")
                raise typer.Exit(1) from exc
            for step in report.steps:
                typer.echo(f"  • {step}")
            typer.echo(f"Detalle: ./meli show {product_id}")

    @app.command()
    def products() -> None:
        """Lista los productos registrados y su estado."""
        settings = _settings()
        engine, sessions = build_database(settings)
        try:
            with sessions() as session:
                rows = list(session.scalars(select(Product).order_by(Product.id)))
            if not rows:
                typer.echo(f"No hay productos. Creá una carpeta por producto en {settings.products_dir}/ y corré ./meli process")
                return
            for p in rows:
                name = " ".join(x for x in (p.detected_product, p.brand, p.model) if x) or "-"
                condition = CONDITION_LABELS.get(p.condition, "-") if p.condition else "-"
                typer.echo(f"#{p.id:<4} {p.folder_path:<24} {_status(p.status):<32} {name[:40]:<40} {condition}")
        finally:
            engine.dispose()

    @app.command()
    def costs() -> None:
        """Costo estimado de la IA: análisis de fotos e investigación de precios (no incluye el orden de fotos)."""
        from meli.db.models import PriceRecommendation, VisionAnalysis
        from meli.pricing.api_costs import Usage

        settings = _settings()
        engine, sessions = build_database(settings)
        try:
            with sessions() as session:
                analyses = list(session.scalars(select(VisionAnalysis)))
                recs = list(session.scalars(select(PriceRecommendation)))
        finally:
            engine.dispose()
        vision = sum(Usage(a.input_tokens or 0, a.output_tokens or 0).cost(a.model) for a in analyses)
        fresh = [r for r in recs if not r.research_reused]
        reused = len(recs) - len(fresh)
        research = sum(
            Usage(r.input_tokens or 0, r.output_tokens or 0, r.cache_read_tokens or 0, r.cache_write_tokens or 0,
                  r.web_searches or 0).cost(r.model or "")
            for r in fresh
        )
        searches = sum(r.web_searches or 0 for r in fresh)
        typer.echo(f"Análisis de fotos:      {len(analyses):>3} llamada(s)   US$ {vision:6.2f}")
        typer.echo(f"Investigación precios:  {len(fresh):>3} búsqueda(s)  US$ {research:6.2f}   ({searches} búsquedas web)")
        if reused:
            typer.echo(f"Precios con investigación reutilizada: {reused} (sin costo de IA)")
        typer.secho(f"Total estimado:                         US$ {vision + research:6.2f}", bold=True)
        from meli.orchestrator.spending import spent, today_start

        engine, sessions = build_database(settings)
        try:
            today = spent(sessions, today_start())
        finally:
            engine.dispose()
        budget = f" de un tope de US$ {settings.ai_daily_budget_usd:.2f}" if settings.ai_daily_budget_usd > 0 else ""
        typer.echo(f"Hoy: US$ {today.total:.2f}{budget} (incluye la redacción de publicaciones).")
        typer.echo("Estimación con precios de lista; la factura real está en console.anthropic.com.")

    @app.command()
    def show(product_id: int = typer.Argument(..., help="Número de producto (ver ./meli products)")) -> None:
        """Muestra el detalle de un producto: fotos, datos detectados y estado."""
        settings = _settings()
        engine, sessions = build_database(settings)
        try:
            with sessions() as session:
                p = session.get(Product, product_id)
                if p is None:
                    typer.secho(f"No existe el producto #{product_id}.", fg="red")
                    raise typer.Exit(1)
                _print_product(p)
        finally:
            engine.dispose()


def _print_product(p: Product) -> None:
    typer.secho(f"Producto #{p.id} — carpeta '{p.folder_path}'", bold=True)
    typer.echo(f"Estado del flujo: {_status(p.status)}")
    if p.last_error:
        typer.secho(f"Error: {p.last_error}", fg="red")

    typer.echo("\nFotos:")
    for img in p.images:
        size = f"{img.width}x{img.height}" if img.width else "?"
        mark = "✓" if img.usable else "✗"
        issues = "; ".join(ISSUE_LABELS.get(i, i) for i in img.issues)
        typer.echo(f"  {mark} {img.filename} ({size}) {issues}")

    if not p.analyses:
        return
    result = p.analyses[-1].result
    decision = p.analyses[-1].condition_decision

    typer.echo("\nDatos detectados (confianza):")
    for key, label in (
        ("product_type", "Producto"), ("brand", "Marca"), ("model", "Modelo"), ("variant", "Variante"),
        ("version", "Versión"), ("color", "Color"), ("size", "Tamaño"), ("capacity", "Capacidad"),
        ("model_number", "N.º de modelo"), ("product_code", "Código"), ("barcode", "Código de barras"),
    ):
        attr = result[key]
        if attr["value"]:
            typer.echo(f"  {label:<17} {attr['value']} ({attr['confidence']:.0%})")
    if result["accessories"]:
        typer.echo(f"  {'Incluye':<17} {', '.join(result['accessories'])}")

    cond = result["condition"]
    typer.echo("\nEstado del artículo:")
    final = CONDITION_LABELS[decision["condition"]] if decision["condition"] else "A confirmar"
    typer.echo(f"  Condición:        {final} (según {decision['source']})")
    typer.echo(f"  Sugerida (fotos): {CONDITION_LABELS[cond['suggested']]} ({cond['confidence']:.0%})")
    typer.echo(f"  Estado estético:  {GRADE_LABELS.get(cond['cosmetic_grade'], cond['cosmetic_grade'])}")
    typer.echo(f"  Explicación:      {cond['reasoning']}")
    for defect in cond["defects"]:
        typer.echo(f"  Defecto ({defect['severity']}): {defect['description']} (foto {defect['image_index']})")
    for req in decision["requirements"]:
        typer.echo(f"  Requisito: {req}")

    if p.identifications:
        _print_identification(p.identifications[-1])
    if p.price_recommendations:
        _print_pricing(p.price_recommendations[-1])

    if p.review_reasons:
        typer.secho("\nPara revisar:", fg="yellow")
        for reason in p.review_reasons:
            typer.echo(f"  • {reason}")
    if result["notes_for_reviewer"]:
        typer.echo(f"\nNotas del análisis: {result['notes_for_reviewer']}")


def _print_identification(ident) -> None:
    typer.echo("\nMercado Libre:")
    if ident.category_id:
        product = getattr(ident, "product", None)
        chosen = " · elegida por vos" if product is not None and product.category_override else ""
        typer.echo(f"  Categoría:        {' > '.join(ident.category_path)} ({ident.category_id}{chosen})")
        typer.echo(f"                    ¿No es la correcta? ./meli categoria {ident.product_id}")
    typer.echo(f"  Catálogo:         {MATCH_LABELS.get(ident.match_level, ident.match_level)}")
    if ident.catalog_product_id:
        typer.echo(f"                    {ident.catalog_product_name} ({ident.catalog_product_id})")
    elif ident.match_level in ("probable", "ambiguo") and ident.candidates:
        for c in ident.candidates[:3]:
            if not c["conflicts"]:
                typer.echo(f"                    ¿{c['name']}? ({c['product_id']})")
    if ident.listing_strategy == "catalog_required":
        typer.echo("                    Se publica obligatoriamente en catálogo")
    if ident.allowed_conditions:
        typer.echo(f"  Estados admitidos: {', '.join(CONDITION_LABELS[c] for c in ident.allowed_conditions)}")
    if ident.attributes:
        typer.echo("  Atributos:")
        for attr_id, a in sorted(ident.attributes.items()):
            typer.echo(f"    {a['name'][:28]:<28} {str(a['value'])[:40]:<40} ({a['source']})")
    if ident.missing_required:
        names = ", ".join(r["name"] for r in ident.missing_required)
        typer.secho(f"  Faltan obligatorios: {names} (se buscan en la Fase 4)", fg="yellow")
    if ident.conditional_required:
        names = ", ".join(r["name"] for r in ident.conditional_required)
        typer.echo(f"  Pueden ser obligatorios según el resto de la publicación: {names}")


def _money(amount: float, currency: str) -> str:
    if currency == "ARS":
        return ars(amount)
    if currency == "USD":
        return "US$ " + f"{amount:,.0f}".replace(",", ".")
    return f"{currency} " + f"{amount:,.0f}".replace(",", ".")


def _print_pricing(rec) -> None:
    typer.echo("\nPrecio:")
    for name, s in rec.strategies.items():
        mark = "→" if name == rec.strategy else " "
        net = f" · recibís {ars(s['net'])}" if s.get("net") is not None else ""
        margin = f" · margen {ars(s['margin'])}" if s.get("margin") is not None else ""
        typer.echo(f"  {mark} {s['label']:<14} {ars(s['price']):>12}{net}{margin}")
    if not rec.strategies:
        typer.secho("  Sin precio recomendado: no hubo fuentes confiables.", fg="yellow")
    typer.echo("  Cómo se calculó:")
    for step in rec.steps:
        typer.echo(f"    • {step}")
    typer.echo("  Fuentes:")
    for src in rec.sources:
        mark = "✓" if src.used else "✗"
        original = _money(src.original_price, src.currency)
        converted = f" = {ars(src.converted_price_ars)}" if src.currency != "ARS" and src.converted_price_ars else ""
        name = (src.source[:24] + " (tienda oficial)") if src.brand_store else src.source[:40]
        typer.echo(f"    {mark} {name:<40} {src.condition:<11} {original}{converted}")
        if src.url:
            typer.echo(f"        {src.url}")
        if src.discard_reason:
            typer.echo(f"        Descartado: {src.discard_reason}")
    if rec.summary:
        typer.echo(f"  Resumen de la búsqueda: {rec.summary}")


def _run_pipeline(settings: Settings, retry_errors: bool, yes: bool) -> None:
    """Escaneo → análisis (IA, solo fotos nuevas) → cambios de info.txt (sin IA) → identificación →
    preguntas → precio (IA, solo si no falta información que lo bloquee)."""
    _run_scan(settings)
    typer.echo()
    _run_analyze(settings, None, retry_errors, yes)
    typer.echo()
    _run_refresh(settings)
    _run_identify(settings, None)
    typer.echo()
    _run_questions(settings)
    typer.echo()
    _run_price(settings, None, yes)
    _run_questions(settings, quiet=True)  # la investigación completa atributos: se actualiza _PENDIENTES.txt


def _ask(question) -> str | None:
    """Pregunta una sola cosa. Enter = saltear. Devuelve el valor para info.txt."""
    suffix = f" · {question.help}" if question.help else ""
    typer.echo(f"  [{question.level}] {question.label}{suffix}")
    if question.kind == "photo":
        typer.echo("      (sacá la foto y dejala en la carpeta del producto)")
        return None
    if question.kind == "choice":
        for i, option in enumerate(question.options, start=1):
            mark = "  ← sugerido" if option == question.suggestion else ""
            typer.echo(f"      {i}) {option}{mark}")
    while True:
        default = ""
        if question.kind == "choice" and question.suggestion:
            default = str(question.options.index(question.suggestion) + 1)
        answer = typer.prompt("      >", default=default, show_default=bool(default)).strip()
        if not answer:
            return None
        if question.kind == "choice":
            if answer.isdigit() and 1 <= int(answer) <= len(question.options):
                return question.options[int(answer) - 1]
            if question.allow_other:
                return answer  # un valor que no estaba entre las opciones
            try:
                if parse_notes(f"estado: {answer}").get("condition"):
                    return answer
            except NotesError:
                pass
            typer.echo("      Elegí un número de la lista (o Enter para saltear)." if not question.allow_other
                       else "      Elegí un número o escribí el valor (Enter para saltear).")
            continue
        if question.kind == "amount" and _parse_amount(answer) is None:
            typer.echo("      Escribí solo el número, ej. 250000.")
            continue
        if question.kind == "weight" and _parse_weight(answer) is None:
            typer.echo("      Escribí el peso con unidad, ej. 800 g o 1,2 kg.")
            continue
        return answer


def _ask_all(settings: Settings, pending: list[ProductQuestions], include_optional: bool) -> None:
    batch_condition: str | None = None
    for index, pq in enumerate(pending):
        typer.secho(f"\n#{pq.product_id} {pq.name}  ({pq.folder})", bold=True)
        if pq.autofilled:
            typer.echo(f"  Completado automáticamente ({len(pq.autofilled)} dato(s)), revisalo:")
            for name, value, source in pq.autofilled:
                typer.echo(f"    {name}: {value}  ({source})")
            typer.echo("  Si algo está mal, escribí en info.txt 'Nombre del dato: valor correcto' (tu dato manda).")
        answers: dict[str, str] = {}
        for question in pq.questions:
            if question.level == OPTIONAL and not include_optional:
                continue
            if question.key == "estado" and batch_condition:
                answers["estado"] = batch_condition
                typer.echo(f"  [{BLOCKS}] Estado: {batch_condition} (respuesta en lote)")
                continue
            value = _ask(question)
            if value is None:
                continue
            if question.key == "catalogo":
                match_id = re.search(r"\(([A-Z]{3}[\w-]+)\)$", value)
                value = match_id.group(1) if match_id else "ninguno"
            answers[question.key] = value
            others = [p for p in pending[index + 1:] if any(q.key == "estado" for q in p.questions)]
            if question.key == "estado" and others and batch_condition is None:
                if confirm(f"      ¿Usar '{value}' también para los otros {len(others)} producto(s) sin estado?", default=False):
                    batch_condition = value
        if answers:
            update_notes_file(settings.products_dir / pq.folder, answers)
            typer.secho(f"  Guardado en {pq.folder}/info.txt", fg="green")
