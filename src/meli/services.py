"""Construcción de dependencias (un único lugar donde se cablea todo)."""

import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import anthropic
import httpx
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.condition import ConditionPolicy
from meli.agents.grouping import GroupingAgent
from meli.agents.research import ResearchAgent
from meli.agents.vision import VisionAgent
from meli.config import Settings
from meli.db.session import init_db, make_engine, make_session_factory
from meli.meli_api.client import MeliClient, RateLimiter
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import OAuthClient
from meli.meli_api.tokens import TokenManager, TokenStore
from meli.catalog.client import CatalogClient
from meli.ingest.organizer import PhotoOrganizer
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from meli.orchestrator.identification import ProductIdentifier
from meli.listing.agent import ListingAgent
from meli.listing.api import ListingAPI
from meli.orchestrator.listing import ListingService
from meli.orchestrator.pricing import ProductPricer
from meli.pricing.exchange import MepRateProvider
from meli.pricing.fees import FeeCalculator


@dataclass
class Services:
    settings: Settings
    engine: Engine
    sessions: sessionmaker[Session]
    http: httpx.Client
    store: TokenStore
    tokens: TokenManager
    meli: MeliClient

    def close(self) -> None:
        self.http.close()
        self.engine.dispose()


def build_services(settings: Settings, http: httpx.Client | None = None) -> Services:
    settings.require_oauth()
    engine, sessions = build_database(settings)
    http = http or httpx.Client(timeout=settings.http_timeout_seconds)
    store = TokenStore(sessions, TokenCipher(settings.token_encryption_key.get_secret_value()))
    tokens = TokenManager(
        store,
        OAuthClient(settings, http),
        use_pkce=settings.meli_use_pkce,
        refresh_margin=timedelta(seconds=settings.token_refresh_margin_seconds),
        state_ttl=timedelta(seconds=settings.oauth_state_ttl_seconds),
        lock_path=settings.token_lock_path,
    )
    meli = MeliClient(
        http,
        tokens,
        base_url=settings.meli_api_base_url,
        max_retries=settings.http_max_retries,
        backoff_base=settings.http_backoff_base_seconds,
        backoff_max=settings.http_backoff_max_seconds,
        rate_limiter=RateLimiter(settings.http_rate_limit_per_second),
    )
    return Services(settings, engine, sessions, http, store, tokens, meli)


def build_database(settings: Settings) -> tuple[Engine, sessionmaker[Session]]:
    """Solo la base: escanear y analizar no requiere credenciales de Mercado Libre."""
    engine = make_engine(settings.database_url)
    init_db(engine)
    return engine, make_session_factory(engine)


def build_scanner(settings: Settings, sessions: sessionmaker[Session]) -> FolderScanner:
    return FolderScanner(
        sessions,
        settings.products_dir,
        settle_seconds=settings.ingest_settle_seconds,
        blur_threshold=settings.image_blur_threshold,
    )


def has_anthropic_credentials(settings: Settings) -> bool:
    """Misma resolución que el SDK: key en .env, variables de entorno o perfil de `ant auth login`."""
    if settings.anthropic_api_key.get_secret_value():
        return True
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    config_dir = Path(os.environ.get("ANTHROPIC_CONFIG_DIR", Path.home() / ".config" / "anthropic"))
    return config_dir.is_dir() and any(config_dir.iterdir())


# Solo para `meli demo`: un cliente con las respuestas simuladas (nunca se usa con la configuración real)
ANTHROPIC_CLIENT_OVERRIDE = None


def _anthropic_client(settings: Settings) -> anthropic.Anthropic:
    if ANTHROPIC_CLIENT_OVERRIDE is not None:
        return ANTHROPIC_CLIENT_OVERRIDE(settings)
    key = settings.anthropic_api_key.get_secret_value()
    # Sin key en .env, el SDK usa ANTHROPIC_API_KEY del entorno o el perfil de `ant auth login`
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


def build_organizer(settings: Settings, client: anthropic.Anthropic | None = None) -> PhotoOrganizer:
    agent = GroupingAgent(client or _anthropic_client(settings), model=settings.vision_model, effort=settings.vision_effort)
    return PhotoOrganizer(
        settings.products_dir,
        agent,
        settle_seconds=settings.ingest_settle_seconds,
        max_images=settings.grouping_max_images,
        min_confidence=settings.grouping_min_confidence,
        name_max_length=settings.folder_name_max_length,
    )


def build_refresher(settings: Settings, sessions: sessionmaker[Session]) -> ProductAnalyzer:
    """Analizador sin IA: solo recalcula el estado cuando cambia info.txt."""
    policy = ConditionPolicy(
        new_min_confidence=settings.condition_new_min_confidence,
        used_min_confidence=settings.condition_used_min_confidence,
    )
    return ProductAnalyzer(sessions, settings.products_dir, None, policy, max_images=settings.vision_max_images,
                           min_attribute_confidence=settings.min_attribute_confidence)


def build_analyzer(
    settings: Settings, sessions: sessionmaker[Session], client: anthropic.Anthropic | None = None
) -> ProductAnalyzer:
    client = client or _anthropic_client(settings)
    agent = VisionAgent(client, model=settings.vision_model, effort=settings.vision_effort)
    policy = ConditionPolicy(
        new_min_confidence=settings.condition_new_min_confidence,
        used_min_confidence=settings.condition_used_min_confidence,
    )
    return ProductAnalyzer(
        sessions,
        settings.products_dir,
        agent,
        policy,
        max_images=settings.vision_max_images,
        min_attribute_confidence=settings.min_attribute_confidence,
    )


def build_identifier(services: Services) -> ProductIdentifier:
    """Requiere la cuenta de Mercado Libre vinculada: la búsqueda en el catálogo usa el token."""
    return ProductIdentifier(
        services.sessions,
        CatalogClient(services.meli, services.settings.meli_site_id),
        min_attribute_confidence=services.settings.min_attribute_confidence,
    )


def build_pricer(services: Services, client: anthropic.Anthropic | None = None) -> ProductPricer:
    """Requiere la cuenta de ML (comisiones y precio del catálogo) y credenciales de Anthropic."""
    settings = services.settings
    client = client or _anthropic_client(settings)
    agent = ResearchAgent(
        client,
        model=settings.research_model or settings.vision_model,
        effort=settings.research_effort,
        max_searches=settings.research_max_searches,
        local_retry=settings.research_local_retry,
    )
    # Modo económico: modelo más barato, esfuerzo bajo, pocas búsquedas y sin la vuelta extra local
    economic = ResearchAgent(client, model=settings.research_economic_model, effort="low",
                             max_searches=settings.research_economic_searches, local_retry=False)
    fees = FeeCalculator(
        services.meli,
        settings.meli_site_id,
        listing_type=settings.pricing_listing_type,
        logistic_type=settings.pricing_logistic_type,
        shipping_mode=settings.pricing_shipping_mode,
    )
    return ProductPricer(
        services.sessions,
        agent,
        CatalogClient(services.meli, settings.meli_site_id),
        fees,
        MepRateProvider(services.http, settings.exchange_rate_url),
        min_sources=settings.pricing_min_sources,
        strategy=settings.pricing_strategy,
        shipping_cost=settings.pricing_shipping_cost_estimate,
        min_attribute_confidence=settings.min_attribute_confidence,
        research_cache_hours=settings.research_cache_hours,
        import_factor=settings.pricing_import_factor,
        import_margin_pct=settings.pricing_import_margin_pct,
        skip_with_buy_box=settings.research_skip_with_buy_box,
        economic_agent=economic,
        default_mode=settings.research_mode,
    )


def build_listing_service(services: Services, client: anthropic.Anthropic | None = None) -> ListingService:
    """Requiere la cuenta de ML. La API key de Anthropic solo para redactar textos nuevos."""
    settings = services.settings
    agent = None
    if client is not None or has_anthropic_credentials(settings):
        agent = ListingAgent(client or _anthropic_client(settings),
                             model=settings.listing_model or settings.vision_model, effort=settings.listing_effort)
    service = ListingService(
        services.sessions, ListingAPI(services.meli), agent, settings.products_dir,
        listing_type=settings.pricing_listing_type, warranty_type=settings.listing_warranty_type,
        warranty_time=settings.listing_warranty_time, local_pick_up=settings.listing_local_pick_up,
        sku_prefix=settings.listing_sku_prefix, min_attribute_confidence=settings.min_attribute_confidence,
        fees=build_fee_calculator(services),
    )
    # Recién publicada: entra al monitoreo y se revisa ya (sin esperar la revisión de cada hora)
    service.on_published = lambda item_id: build_monitor(services).follow(item_id)
    return service


def build_fee_calculator(services: Services) -> FeeCalculator:
    settings = services.settings
    return FeeCalculator(services.meli, settings.meli_site_id, listing_type=settings.pricing_listing_type,
                         logistic_type=settings.pricing_logistic_type, shipping_mode=settings.pricing_shipping_mode)


def build_workflow(services: Services, client: anthropic.Anthropic | None = None):
    """Arreglos con un clic: escáner sin espera (los archivos los escribe la propia app)."""
    from meli.orchestrator.workflow import Workflow

    settings = services.settings
    scanner = FolderScanner(services.sessions, settings.products_dir, settle_seconds=0,
                            blur_threshold=settings.image_blur_threshold)
    pricer = build_pricer(services, client) if (client is not None or has_anthropic_credentials(settings)) else None
    return Workflow(services.sessions, settings.products_dir, scanner=scanner,
                    refresher=build_refresher(settings, services.sessions), identifier=build_identifier(services),
                    pricer=pricer, listings=build_listing_service(services, client))


def build_job_queue(services: Services, workflow=None):
    """Cola de tareas de la web con los mismos servicios que la terminal."""
    from meli.orchestrator.jobs import KIND_LABELS, JobQueue
    from meli.orchestrator.questions import QuestionPlanner

    settings = services.settings
    workflow = workflow or build_workflow(services)
    analyzer = build_analyzer(settings, services.sessions) if has_anthropic_credentials(settings) else None

    def need(component, what: str):
        if component is None:
            raise RuntimeError(f"Para {what} falta la API key de Anthropic: ./meli setup")
        return component

    def reflow_lines(product_id: int) -> list[str]:
        return workflow.reflow(product_id).steps

    from meli.orchestrator.spending import average_vision_cost, check_budget

    def budget_allows(estimate: float) -> tuple[bool, str]:
        check = check_budget(services.sessions, settings.ai_daily_budget_usd, estimate)
        return (not check.over, f"Procesamiento automático en pausa: {check.message()} Lanzalo a mano si querés superar el tope.")

    def chain(kind: str, product_id: int, estimate: float) -> list[str]:
        """Paso siguiente automático (AUTO_RESEARCH / AUTO_PREPARE), siempre dentro del tope diario."""
        allowed, reason = budget_allows(estimate)
        if not allowed:
            return [reason]
        queue.enqueue(kind, product_id, {"auto": True}, estimate)
        return [f"Siguiente paso automático: {KIND_LABELS[kind].lower()} (≈ US$ {estimate:.2f})."]

    def analizar(product_id, params, progress):
        progress("Analizando las fotos con IA...")
        report = need(analyzer, "analizar fotos").analyze(product_id)
        lines = [report.message or f"Fotos analizadas: {report.status}."] + reflow_lines(product_id)
        pricer = workflow._pricer
        if settings.auto_research and pricer is not None and product_id in pricer.pending_ids():
            cost = pricer.estimated_research_cost() if pricer.needs_research(product_id) else 0.0
            lines += chain("investigar", product_id, cost)
        return lines

    def investigar(product_id, params, progress):
        progress("Buscando precios en la web y en Mercado Libre...")
        report = need(workflow._pricer, "investigar precios").price(product_id, fresh=bool(params.get("fresh")),
                                                                           mode=params.get("mode"))
        lines = [report.message or "Precio calculado."] + reflow_lines(product_id)
        if settings.auto_prepare and report.price:
            texts = workflow._listings.needs_texts(product_id)
            from meli.pricing.api_costs import Usage

            cost = Usage(2500, 800).cost(settings.listing_model or settings.vision_model) if texts else 0.0
            lines += chain("preparar", product_id, cost)
        return lines

    def preparar(product_id, params, progress):
        progress("Redactando y validando con Mercado Libre...")
        report = workflow._listings.prepare(product_id, allow_ai=True)
        return [report.message or ("Lista para revisar." if report.ready else "Armada, con pendientes.")]

    def procesar(product_id, params, progress):
        progress("Buscando fotos nuevas...")
        summary = build_scanner(settings, services.sessions).scan()
        lines = [f"{len(summary.new)} carpeta(s) nueva(s), {len(summary.changed)} con cambios."]
        pending = analyzer.pending_ids() if analyzer is not None else []
        if analyzer is None and (summary.new or summary.changed):
            lines.append("Hay fotos nuevas, pero para analizarlas falta la API key de Anthropic: ./meli setup")
        for i, pid in enumerate(pending, 1):
            progress(f"Analizando {i} de {len(pending)}...")
            lines.append(f"#{pid}: {analyzer.analyze(pid).status}")
        for pid in workflow._refresher.notes_changed_ids():
            workflow._refresher.refresh_from_notes(pid)
        for pid in workflow._identifier.pending_ids():
            progress(f"Identificando #{pid} en Mercado Libre...")
            workflow._identifier.identify(pid)
        QuestionPlanner(services.sessions, settings.products_dir).update()
        return lines + ["Identificación y preguntas actualizadas."]

    def drive(product_id, params, progress):
        from meli.cli_drive import sync_quiet

        progress("Bajando fotos nuevas de Google Drive...")
        return sync_quiet(settings)

    def monitorear(product_id, params, progress):
        monitor = build_monitor(services)
        lines = []
        if params.get("adoptar"):
            progress("Buscando tus publicaciones activas...")
            adopted = monitor.adopt_account_items()
            lines.append(f"Se sumaron {len(adopted)} publicación(es) al monitoreo.")
        progress("Revisando publicaciones (gratis)...")
        report = monitor.check_all()
        if settings.auto_suggest_answers:
            lines += suggest_new_answers(progress)
        return (lines + [f"Revisadas: {report.checked}. Alertas nuevas: {len(report.alerts)}. "
                         f"Propuestas de precio: {len(report.proposals)}."]
                + [f"Precio ajustado: {a}" for a in report.applied] + report.errors)

    def suggest_new_answers(progress) -> list[str]:
        """AUTO_SUGGEST_ANSWERS: borrador para cada pregunta nueva, dentro del tope diario. Se envía a mano."""
        from meli.db.models import MonitoredItem, QuestionDraft
        from meli.orchestrator.detector import notify
        from meli.pricing.api_costs import Usage

        answers = build_answer_service(services)
        cost = Usage(3000, 300).cost(settings.answer_model or settings.vision_model)
        made = []
        with services.sessions() as session:
            items = [(i.item_id, i.title) for i in session.query(MonitoredItem).filter_by(active=True)]
        for item_id, title in items:
            for q in answers._api.unanswered_questions(item_id):
                with services.sessions() as session:
                    if session.get(QuestionDraft, int(q["id"])):
                        continue
                allowed, reason = budget_allows(cost)
                if not allowed:
                    return made + [reason]
                progress(f"Sugiriendo respuesta para {title}...")
                try:
                    answers.suggest(item_id, int(q["id"]))
                except Exception as exc:  # una falla no corta el monitoreo
                    made.append(f"No se pudo sugerir la respuesta ({exc}).")
                    continue
                with services.sessions.begin() as session:
                    notify(session, f"respuesta:{q['id']}", "pregunta", f"Pregunta nueva en {title}: hay una respuesta "
                           "sugerida para revisar y enviar.", f"/monitoreo/{item_id}/preguntas")
                made.append(f"Respuesta sugerida para {title}.")
        return made

    def detectar(product_id, params, progress):
        from meli.orchestrator.detector import Detector

        progress("Buscando fotos y carpetas nuevas...")
        drive_sync = None
        if settings.drive_folder_id:
            from meli.cli_drive import sync_quiet

            drive_sync = lambda: sync_quiet(settings)  # noqa: E731

        def enqueue_analysis(ids: list[int]) -> tuple[bool, str]:
            cost = average_vision_cost(services.sessions)
            allowed, reason = budget_allows(cost * len(ids))
            if allowed:
                for pid in ids:
                    queue.enqueue("analizar", pid, {"auto": True}, cost)
            return allowed, reason

        detector = Detector(services.sessions, settings.products_dir, build_scanner(settings, services.sessions),
                            drive_sync=drive_sync,
                            enqueue_analysis=enqueue_analysis if settings.auto_analyze and analyzer else None,
                            analysis_cost=lambda: average_vision_cost(services.sessions))
        report = detector.run()
        lines = report.notices or ["Sin novedades."]
        if report.queued:
            lines.append(f"Se analizan solos: {', '.join(report.queued)}.")
        return lines

    def ordenar(product_id, params, progress):
        from meli.ingest.organizer import plan_to_dict
        from meli.orchestrator.related import existing_products

        progress("La IA está agrupando las fotos sueltas por producto...")
        organizer = build_organizer(settings)
        with services.sessions() as session:
            existing = existing_products(session, settings.products_dir)
        plan = organizer.plan(settings.products_dir, existing)
        if plan.is_empty:
            return ["No había fotos sueltas para ordenar."], None
        total = sum(len(g.files) for g in plan.groups) + len(plan.to_review)
        lines = [f"Plan: {len(plan.groups)} producto(s) en {total} foto(s). Revisalo y aplicalo para mover las fotos."]
        return lines, plan_to_dict(plan, settings.products_dir)

    queue = JobQueue(services.sessions, {"analizar": analizar, "investigar": investigar, "preparar": preparar,
                                         "procesar": procesar, "drive": drive, "monitorear": monitorear,
                                         "detectar": detectar, "ordenar": ordenar})
    queue.schedule("monitorear", settings.monitor_interval_minutes)
    queue.schedule("detectar", settings.detect_interval_minutes)
    return queue


def build_monitor(services: Services):
    from meli.monitor.api import MonitorAPI
    from meli.monitor.service import MonitorService

    settings = services.settings
    return MonitorService(services.sessions, MonitorAPI(services.meli), alert_pct=settings.monitor_market_alert_pct,
                          band_pct=settings.monitor_price_band_pct, max_auto_change_pct=settings.monitor_max_auto_change_pct,
                          no_visits_days=settings.monitor_no_visits_days, auto_update=settings.price_auto_update)


def build_answer_service(services: Services, client: anthropic.Anthropic | None = None):
    from meli.agents.answers import AnswerAgent
    from meli.monitor.api import MonitorAPI
    from meli.monitor.answers import AnswerService

    settings = services.settings
    agent = None
    if client is not None or has_anthropic_credentials(settings):
        agent = AnswerAgent(client or _anthropic_client(settings), model=settings.answer_model or settings.vision_model,
                            effort=settings.answer_effort)
    return AnswerService(services.sessions, MonitorAPI(services.meli), agent)
