"""App web: login OAuth (Fase 1) y panel (Fase 5 + plan de la UI): todas las funciones desde el navegador.

Seguridad: el redirect URI tiene que ser una URL pública, así que el servidor suele quedar
expuesto (por ejemplo, con un túnel). Por eso:
- al panel se entra con el link secreto que imprime `meli serve` o con el PIN (`./meli web pin`);
  la sesión dura 30 días, la base guarda solo el hash del token y `./meli web revocar` las cierra;
- cookie HttpOnly y SameSite=Strict, token anti-CSRF por sesión en cada formulario y límite de
  intentos del PIN;
- Content-Security-Policy sin scripts en línea (solo htmx servido localmente);
- todo lo pago pasa por una confirmación con su costo y el tope diario (AI_DAILY_BUDGET_USD);
- publicar exige escribir "publicar", como en la terminal;
- las fotos solo se sirven si figuran en la base; las subidas se validan (tipo, tamaño) y nunca
  usan el nombre del archivo subido como ruta;
- el callback de OAuth nunca reemplaza una cuenta ya vinculada (eso solo se hace desde el CLI).
"""

import io
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select

from meli.catalog.client import CatalogClient
from meli.config import get_settings
from meli.db.models import (
    CatalogIdentification,
    ItemSnapshot,
    Job,
    Listing,
    ListingStatus,
    MonitorAlert,
    MonitoredItem,
    Notification,
    PriceProposal,
    PriceRecommendation,
    Product,
    ProductStatus,
    ProposalStatus,
)
from meli.monitor.service import MonitorError
from meli.orchestrator.detector import loose_photos
from meli.errors import MeliAPIError, MeliError
from meli.ingest.images import MELI_MAX_BYTES
from meli.ingest.naming import slugify
from meli.ingest.notes import update_notes_file
from meli.logging_setup import setup_logging
from meli.orchestrator.jobs import KIND_LABELS
from meli.orchestrator.listing import LISTING_TYPES, ListingError
from meli.orchestrator.questions import BLOCKS, QuestionPlanner
from meli.orchestrator.spending import average_vision_cost, check_budget, spent, today_start
from meli.orchestrator.workflow import CONDITION_WORDS
from meli.pricing.api_costs import Usage
from meli.pricing.engine import ars
from meli.services import Services, build_fee_calculator, build_listing_service, build_services, build_workflow
from meli.web import pages
from meli.web.auth import SESSION_DAYS, PanelAuth, csrf_for

LOGIN_SECRET_ENV = "MELI_WEB_LOGIN_SECRET"
COOKIE = "meli_panel"
CONFIRM_WORD = "publicar"
MAX_UPLOAD_FILES = 12
STATIC = Path(__file__).parent / "static"
CSP = ("default-src 'self'; img-src 'self' data: https://*.mlstatic.com; style-src 'self' 'unsafe-inline'; "
       "script-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
_PUBLIC = ("/auth/", "/health", "/static/", "/entrar")
_TEXT_USAGE = Usage(input_tokens=2500, output_tokens=800)


def create_app(services: Services | None = None, login_secret: str | None = None,
               listing_factory=None, workflow_factory=None, fee_factory=None, catalog_factory=None,
               queue_factory=None, monitor_factory=None, organizer_factory=None, answers_factory=None,
               start_worker: bool | None = None, demo_reset=None) -> FastAPI:
    """demo_reset: solo en `meli demo`. Función que vuelve la demo a cero; habilita /demo/reiniciar."""
    secret = login_secret or os.environ.get(LOGIN_SECRET_ENV) or secrets.token_urlsafe(24)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned = services is None
        if owned:
            settings = get_settings()
            setup_logging(settings.log_level)
            app.state.services = build_services(settings)
        else:
            app.state.services = services
        app.state.auth = PanelAuth(app.state.services.sessions)
        worker = start_worker if start_worker is not None else owned
        if worker:
            tools(app)["queue"].start()
        yield
        if worker and "queue" in getattr(app.state, "tools", {}):
            app.state.tools["queue"].stop()
        if owned:
            app.state.services.close()

    app = FastAPI(title="Publicador", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def svc(request_or_app) -> Services:
        state = request_or_app.app.state if isinstance(request_or_app, Request) else request_or_app.state
        return state.services

    def tools(request_or_app) -> dict:
        state = request_or_app.app.state if isinstance(request_or_app, Request) else request_or_app.state
        if not hasattr(state, "tools"):
            services_ = state.services
            listings = (listing_factory or build_listing_service)(services_)
            listings.origin = "web"
            workflow = (workflow_factory or build_workflow)(services_)
            if hasattr(workflow, "_listings"):
                workflow._listings.origin = "web"
            if queue_factory:
                queue = queue_factory(services_, workflow)
            else:
                from meli.services import build_job_queue
                queue = build_job_queue(services_, workflow)
            state.tools = {
                "listings": listings, "workflow": workflow, "queue": queue,
                "fees": (fee_factory or build_fee_calculator)(services_),
                "catalog": (catalog_factory or (lambda s: CatalogClient(s.meli, s.settings.meli_site_id)))(services_),
            }
        return state.tools

    def monitor_of(request: Request):
        state = request.app.state
        if not hasattr(state, "monitor"):  # se arma al usarlo: el panel funciona aunque falte la cuenta de ML
            if monitor_factory:
                state.monitor = monitor_factory(state.services)
            else:
                from meli.services import build_monitor
                state.monitor = build_monitor(state.services)
        return state.monitor

    def answers_of(request: Request):
        state = request.app.state
        if not hasattr(state, "answers"):
            if answers_factory:
                state.answers = answers_factory(state.services)
            else:
                from meli.services import build_answer_service
                state.answers = build_answer_service(state.services)
        return state.answers

    def answer_cost() -> float:
        settings = svc(app).settings
        return Usage(3000, 300).cost(getattr(settings, "answer_model", "") or settings.vision_model)

    def auth(request: Request) -> PanelAuth:
        return request.app.state.auth

    def session_token(request: Request) -> str:
        return request.cookies.get(COOKIE, "")

    def csrf(request: Request) -> str:
        return csrf_for(session_token(request))

    async def form(request: Request) -> dict[str, list[str]]:
        data = parse_qs((await request.body()).decode(), keep_blank_values=True)
        if not secrets.compare_digest((data.get("csrf") or [""])[0], csrf(request)):
            raise HTTPException(403, "El formulario venció: recargá la página.")
        return data

    def first(data: dict, key: str) -> str:
        return (data.get(key) or [""])[0].strip()

    def render(title: str, body: str, status: int = 200, flash: str = "") -> HTMLResponse:
        return HTMLResponse(pages.layout(title, body, flash), status_code=status)

    def with_session(response, token: str, request: Request):
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https",
                            max_age=SESSION_DAYS * 24 * 3600)
        return response

    @app.middleware("http")
    async def panel_auth(request: Request, call_next):
        path = request.url.path
        if path.startswith(_PUBLIC):
            response = await call_next(request)
        else:
            k = request.query_params.get("k")
            if k is not None and secrets.compare_digest(k, secret):
                token = auth(request).open_session("link", request.headers.get("user-agent", ""))
                return with_session(RedirectResponse(path, status_code=303), token, request)
            if not auth(request).valid(session_token(request)):
                return RedirectResponse("/entrar", status_code=303) if request.method == "GET" else \
                    HTMLResponse("Sesión vencida: volvé a entrar.", status_code=403)
            try:
                response = await call_next(request)
            except (ListingError, MeliError, MonitorError, RuntimeError) as exc:
                response = render("Error", f'<h1>No se pudo</h1><div class="card bad">{escape(str(exc))}</div>', 400)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    # --- Fase 1: OAuth ---------------------------------------------------------
    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    def require_secret(k: str | None) -> None:
        if not k or not secrets.compare_digest(k, secret):
            raise HTTPException(403, "Usá el link que imprime `meli serve`.")

    @app.get("/auth/login")
    def login(request: Request, k: str | None = None) -> RedirectResponse:
        require_secret(k)
        return RedirectResponse(svc(request).tokens.start_authorization())

    # Esta ruta solo se usa si MELI_REDIRECT_URI apunta a este servidor.
    @app.get("/auth/callback", response_class=HTMLResponse)
    def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
        if error or not code:
            return _page("No se completó la autorización", escape(error or "Falta el parámetro code."), 400)
        try:
            tokens = svc(request).tokens.complete_authorization(code, state, allow_account_change=False)
        except MeliError as exc:
            return _page("Error de autorización", escape(str(exc)), 400)
        return _page("Cuenta vinculada", f"Usuario de Mercado Libre: {tokens.user_id}. Ya podés cerrar esta pestaña.")

    @app.get("/auth/status")
    def status(request: Request, k: str | None = None) -> dict:
        require_secret(k)
        tokens = svc(request).tokens.current()
        if tokens is None:
            return {"linked": False}
        return {"linked": True, "user_id": tokens.user_id, "expires_at": tokens.expires_at.isoformat()}

    # --- acceso al panel -------------------------------------------------------
    if demo_reset is not None:
        @app.get("/demo/reiniciar", response_class=HTMLResponse)
        def demo_reset_page(request: Request):
            return render("Reiniciar demo", f"""<div class="card" style="max-width:560px"><h1>Reiniciar la demo</h1>
<p>Vuelve todo al principio: fotos de ejemplo, sin productos analizados ni publicaciones. Lo que hiciste se borra
(también para otras personas que la estén probando en este momento).</p>
<form method="post" action="/demo/reiniciar">{pages.hidden(csrf(request))}<div class="actions">
<button>Reiniciar la demo</button><a class="btn secondary" href="/">Cancelar</a></div></form></div>""")

        @app.post("/demo/reiniciar", response_class=HTMLResponse)
        async def demo_reset_run(request: Request):
            await form(request)
            problem = demo_reset()
            if problem:
                return render("Reiniciar demo", f'<div class="card warn">{escape(problem)}</div><p><a href="/">Volver</a></p>', 409)
            return RedirectResponse("/", status_code=303)

    @app.get("/entrar", response_class=HTMLResponse)
    def enter_page(request: Request):
        return HTMLResponse(pages.login(auth(request).has_pin()))

    @app.post("/entrar", response_class=HTMLResponse)
    async def enter(request: Request):
        data = parse_qs((await request.body()).decode())
        address = request.client.host if request.client else "?"
        if auth(request).blocked(address):
            return HTMLResponse(pages.login(True, "Demasiados intentos: esperá 15 minutos."), status_code=429)
        if not auth(request).check_pin(first(data, "pin"), address):
            return HTMLResponse(pages.login(True, "PIN incorrecto."), status_code=403)
        token = auth(request).open_session("pin", request.headers.get("user-agent", ""))
        return with_session(RedirectResponse("/", status_code=303), token, request)

    @app.post("/salir")
    async def leave(request: Request):
        await form(request)
        auth(request).close_session(session_token(request))
        response = RedirectResponse("/entrar", status_code=303)
        response.delete_cookie(COOKIE)
        return response

    # --- productos -------------------------------------------------------------
    def current(session, model, product: Product):
        return session.scalars(select(model).where(model.product_id == product.id, model.fingerprint == product.fingerprint)
                               .order_by(model.id.desc())).first()

    def latest_listing(session, product_id: int) -> Listing | None:
        return session.scalars(select(Listing).where(Listing.product_id == product_id).order_by(Listing.id.desc())).first()

    def next_step(product: Product, rec, listing, questions) -> tuple[str, str, str, bool]:
        """(qué falta, texto del botón de la tarjeta, acción o link, es la acción principal)."""
        blocking = questions and any(q.level == BLOCKS for q in questions.questions)
        if listing and listing.status == ListingStatus.PUBLISHED:
            return "Publicado en Mercado Libre.", "Ver publicación", f"/publicacion/{listing.id}", False
        if listing and listing.status == ListingStatus.DRAFT:
            return ("Borrador con pendientes." if listing.blocking else "Listo para revisar y publicar."), \
                "Revisar y publicar", f"/publicacion/{listing.id}", True
        if product.status in (ProductStatus.PENDING_ANALYSIS, ProductStatus.ANALYSIS_ERROR):
            return "Falta analizar las fotos con IA.", "Analizar fotos", "analizar", True
        if blocking or product.status == ProductStatus.MISSING_INFO:
            return "Falta información para calcular el precio.", "Completar datos", "", True
        if product.status in (ProductStatus.NO_IMAGES, ProductStatus.DUPLICATE, ProductStatus.FOLDER_MISSING):
            return "Revisá las fotos o la carpeta.", "Ver detalle", "", False
        if rec is None or rec.recommended_price is None:
            return "Listo para investigar el precio.", "Investigar precio", "investigar", True
        return "Tiene precio: falta armar la publicación.", "Preparar publicación", "preparar", True

    def product_questions(session, product: Product):
        return QuestionPlanner(svc(app).sessions, svc(app).settings.products_dir)._for_product(session, product)

    @app.get("/", response_class=HTMLResponse)
    def panel_home(request: Request):
        settings = svc(request).settings
        with svc(request).sessions() as session:
            products = session.scalars(select(Product).where(Product.status != ProductStatus.DUPLICATE).order_by(Product.id)).all()
            cards = []
            for p in products:
                rec = current(session, PriceRecommendation, p)
                listing = latest_listing(session, p.id)
                questions = product_questions(session, p)
                text, cta, target, primary = next_step(p, rec, listing, questions)
                price = (listing.price if listing and listing.price else None) or (rec.recommended_price if rec else None)
                cards.append({"product": p, "cover": pages.cover_url(p), "next": text, "cta": cta, "primary": primary,
                              "price": price, "href": target if target.startswith("/") else f"/producto/{p.id}"})
            stale = [n for n in session.scalars(select(Notification).where(Notification.seen.is_(False),
                                                                          Notification.kind == "analizar"))
                     if (product := session.get(Product, n.product_id)) is None
                     or product.status != ProductStatus.PENDING_ANALYSIS]
            if stale:  # "fotos listas para analizar" de productos que ya se analizaron
                with svc(request).sessions.begin() as write:
                    for n in stale:
                        write.get(Notification, n.id).seen = True
            notices = [n for n in session.scalars(select(Notification).where(Notification.seen.is_(False))
                                                  .order_by(Notification.id.desc()).limit(15)) if n not in stale]
            monitor_alerts = len(session.scalars(select(MonitorAlert.id).where(MonitorAlert.seen.is_(False))).all())
            box = pages.notices_box(notices, monitor_alerts, len(loose_photos(settings.products_dir)), csrf(request))
        spend_today = spent(svc(request).sessions, today_start()).total
        cap = f" de US$ {settings.ai_daily_budget_usd:.2f}" if settings.ai_daily_budget_usd > 0 else ""
        return render("Productos", pages.home(cards, csrf(request), bool(settings.drive_folder_id),
                                              f"IA hoy: US$ {spend_today:.2f}{cap}", box))

    @app.get("/producto/{product_id}", response_class=HTMLResponse)
    def panel_product(request: Request, product_id: int):
        with svc(request).sessions() as session:
            product = session.get(Product, product_id)
            if product is None:
                raise HTTPException(404)
            ident = current(session, CatalogIdentification, product)
            rec = current(session, PriceRecommendation, product)
            listing = latest_listing(session, product_id)
            questions = product_questions(session, product)
            _, cta, target, primary = next_step(product, rec, listing, questions)
            actions = []
            if target:
                actions.append((cta, target, primary))
            if rec and rec.recommended_price and target != "investigar":
                actions.append(("Investigar el precio de nuevo", "investigar_de_nuevo", False))
            if product.status not in (ProductStatus.PENDING_ANALYSIS,) and target != "analizar":
                actions.append(("Analizar las fotos de nuevo", "analizar", False))
            if ident and ident.match_level in ("probable", "ambiguo"):
                actions.append(("Elegir el producto del catálogo", f"/producto/{product_id}/catalogo", False))
            product.images  # carga
            return render(pages.product_name(product),
                          pages.product_page(product, ident, rec, listing, questions, actions, csrf(request)))

    @app.post("/producto/{product_id}/respuestas", response_class=HTMLResponse)
    async def panel_answers(request: Request, product_id: int):
        data = await form(request)
        values: dict[str, str] = {}
        for raw_key, raw in data.items():
            if raw_key.startswith("q:"):
                key = raw_key[2:]
                other = first(data, f"o:{key}")
                value = (other or raw[0]).strip()
                if value:
                    values[key] = value
        if not values:
            return RedirectResponse(f"/producto/{product_id}", status_code=303)
        with svc(request).sessions() as session:
            folder = svc(request).settings.products_dir / session.get(Product, product_id).folder_path
        update_notes_file(folder, values)
        return reflow_page(request, product_id)

    def estimate_for(kind: str, product_id: int | None, mode: str | None = None) -> float:
        workflow = tools(app)["workflow"]
        sessions = svc(app).sessions
        if kind == "ordenar":
            settings = svc(app).settings
            count = len(loose_photos(settings.products_dir))
            return Usage(input_tokens=1300 * count + 1500, output_tokens=1200).cost(settings.vision_model)
        if kind == "procesar":
            from meli.services import build_scanner

            build_scanner(svc(app).settings, sessions).scan()  # gratis: para saber cuántas carpetas hay que analizar
            with sessions() as session:
                pending = len(session.scalars(select(Product.id).where(Product.status == ProductStatus.PENDING_ANALYSIS)).all())
            return pending * average_vision_cost(sessions)
        if kind == "analizar":
            return average_vision_cost(sessions)
        if kind == "investigar":
            pricer = workflow._pricer
            if pricer is None:
                raise RuntimeError("Para investigar precios falta la API key de Anthropic: ./meli setup")
            return pricer.estimated_research_cost(mode) if pricer.needs_research(product_id) else 0.0
        if kind == "investigar_de_nuevo":
            return workflow._pricer.estimated_research_cost(mode)
        if kind == "preparar":
            settings = svc(app).settings
            return _TEXT_USAGE.cost(settings.listing_model or settings.vision_model) \
                if tools(app)["listings"].needs_texts(product_id) else 0.0
        return 0.0

    async def launch(request: Request, kind: str, product_id: int | None, back: str, label: str) -> HTMLResponse:
        data = await form(request)
        settings = svc(request).settings
        modes = None
        mode = None
        if kind in ("investigar", "investigar_de_nuevo"):
            from meli.agents.research import RESEARCH_MODES, research_mode

            mode = research_mode(first(data, "modo"), settings.research_mode)
            if kind == "investigar_de_nuevo" or tools(request)["workflow"]._pricer.needs_research(product_id):
                modes = [(m.key, m.label, m.description, estimate_for(kind, product_id, m.key), m.key == mode)
                         for m in RESEARCH_MODES.values()]
        estimate = estimate_for(kind, product_id, mode)
        budget = check_budget(svc(request).sessions, settings.ai_daily_budget_usd, estimate)
        if first(data, "confirm") != "1" or (budget.over and first(data, "superar") != "1"):
            action = f"/producto/{product_id}/tarea" if product_id else f"/tareas/{kind}"
            fields = {"kind": kind} if product_id else {}
            return render("Confirmar", pages.confirm_task(label, KIND_LABELS.get(kind.removesuffix("_de_nuevo"), kind),
                                                          estimate, budget.message(), budget.over, action, fields,
                                                          csrf(request), back, modes))
        real_kind, params = (("investigar", {"fresh": True}) if kind == "investigar_de_nuevo" else (kind, {}))
        if mode:
            params = {**params, "mode": mode}
        tools(request)["queue"].enqueue(real_kind, product_id, params, estimate)
        return RedirectResponse("/tareas", status_code=303)

    @app.post("/producto/{product_id}/tarea", response_class=HTMLResponse)
    async def panel_task(request: Request, product_id: int):
        body = (await request.body()).decode()
        kind = (parse_qs(body).get("kind") or [""])[0]
        if kind not in ("analizar", "investigar", "investigar_de_nuevo", "preparar"):
            raise HTTPException(400, "Tarea inválida.")
        with svc(request).sessions() as session:
            product = session.get(Product, product_id)
            label = f"#{product.id} {pages.product_name(product)}"
        return await launch(request, kind, product_id, f"/producto/{product_id}", label)

    @app.post("/tareas/procesar", response_class=HTMLResponse)
    async def panel_process(request: Request):
        return await launch(request, "procesar", None, "/", "Escanear carpetas, analizar fotos nuevas, identificar y preguntar")

    @app.post("/tareas/ordenar", response_class=HTMLResponse)
    async def panel_organize(request: Request):
        return await launch(request, "ordenar", None, "/", "La IA agrupa las fotos sueltas por producto (todavía no se mueve nada)")

    @app.post("/tareas/detectar")
    async def panel_detect(request: Request):
        await form(request)
        tools(request)["queue"].enqueue("detectar")
        return RedirectResponse("/tareas", status_code=303)

    @app.post("/novedades/visto")
    async def panel_notices_seen(request: Request):
        await form(request)
        with svc(request).sessions.begin() as session:
            for n in session.scalars(select(Notification).where(Notification.seen.is_(False))):
                n.seen = True
        return RedirectResponse("/", status_code=303)

    @app.get("/ordenar/{job_id}", response_class=HTMLResponse)
    def panel_organize_plan(request: Request, job_id: int):
        with svc(request).sessions() as session:
            job = session.get(Job, job_id)
            if job is None or job.kind != "ordenar":
                raise HTTPException(404)
            if job.output is None:
                return render("Ordenar", f'<div class="card">{escape(" ".join(job.result) or "El plan todavía no está listo.")}</div>'
                                         '<p><a href="/tareas">Ver tareas</a></p>')
            return render("Ordenar", pages.organize_plan(job_id, job.output, csrf(request)))

    @app.post("/ordenar/{job_id}/aplicar", response_class=HTMLResponse)
    async def panel_organize_apply(request: Request, job_id: int):
        await form(request)
        from meli.ingest.organizer import plan_from_dict
        from meli.services import build_organizer, build_scanner

        settings = svc(request).settings
        with svc(request).sessions.begin() as session:
            job = session.get(Job, job_id)
            if job is None or job.kind != "ordenar" or not job.output:
                raise HTTPException(404)
            data, job.output = job.output, None  # un plan se aplica una sola vez
        plan = plan_from_dict(data, settings.products_dir)
        moves = (organizer_factory or build_organizer)(settings).apply(plan)
        build_scanner(settings, svc(request).sessions).scan()
        return render("Ordenar", f'<h1 class="ok">Listo: {len(moves)} foto(s) movidas</h1>'
                                 '<p>Las carpetas nuevas aparecen como productos para analizar.</p><p><a href="/">Ver productos</a></p>')

    @app.get("/suelta/{filename}")
    def panel_loose_photo(request: Request, filename: str):
        match = next((f for f in loose_photos(svc(request).settings.products_dir) if f.name == filename), None)
        if match is None:
            raise HTTPException(404)
        return FileResponse(match, headers={"Cache-Control": "private, max-age=600"})

    @app.post("/tareas/drive")
    async def panel_drive(request: Request):
        await form(request)
        tools(request)["queue"].enqueue("drive")
        return RedirectResponse("/tareas", status_code=303)

    @app.get("/tareas", response_class=HTMLResponse)
    def panel_jobs(request: Request):
        with svc(request).sessions() as session:
            jobs = session.scalars(select(Job).order_by(Job.id.desc()).limit(30)).all()
            return render("Tareas", pages.jobs_page(jobs))

    @app.get("/parcial/tareas", response_class=HTMLResponse)
    def panel_jobs_partial(request: Request):
        with svc(request).sessions() as session:
            jobs = session.scalars(select(Job).order_by(Job.id.desc()).limit(30)).all()
            return HTMLResponse(pages.jobs_rows(jobs))

    @app.get("/costos", response_class=HTMLResponse)
    def panel_costs(request: Request):
        sessions = svc(request).sessions
        month_start = today_start().replace(day=1)
        return render("Costos", pages.costs_page(spent(sessions, today_start()).total, spent(sessions, month_start).total,
                                                 spent(sessions), svc(request).settings.ai_daily_budget_usd))

    # --- subir fotos desde el celular -----------------------------------------
    @app.get("/agregar", response_class=HTMLResponse)
    def panel_add_page(request: Request):
        return render("Agregar producto", pages.add_product(csrf(request)))

    @app.post("/agregar", response_class=HTMLResponse)
    async def panel_add(request: Request):
        if int(request.headers.get("content-length") or 0) > MAX_UPLOAD_FILES * MELI_MAX_BYTES + 1_000_000:
            return render("Agregar producto", pages.add_product(csrf(request), "Demasiado grande."), 413)
        data = await request.form()
        if not secrets.compare_digest(str(data.get("csrf") or ""), csrf(request)):
            raise HTTPException(403, "El formulario venció: recargá la página.")
        uploads = [f for f in data.getlist("fotos") if hasattr(f, "read")][:MAX_UPLOAD_FILES + 1]
        if not uploads or len(uploads) > MAX_UPLOAD_FILES:
            return render("Agregar producto", pages.add_product(csrf(request), f"Subí de 1 a {MAX_UPLOAD_FILES} fotos."), 400)
        photos = []
        for upload in uploads:
            content = await upload.read(MELI_MAX_BYTES + 1)
            if len(content) > MELI_MAX_BYTES:
                return render("Agregar producto", pages.add_product(csrf(request), "Cada foto puede pesar hasta 10 MB."), 400)
            try:
                with Image.open(io.BytesIO(content)) as img:
                    img.verify()
                    fmt = (img.format or "").lower()
            except (UnidentifiedImageError, OSError, ValueError):
                return render("Agregar producto", pages.add_product(csrf(request), "Algún archivo no es una foto válida."), 400)
            ext = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "heif": ".heic"}.get(fmt)
            if ext is None:
                return render("Agregar producto", pages.add_product(csrf(request), "Formatos admitidos: JPG, PNG, WEBP o HEIC."), 400)
            photos.append((content, ext))
        root = svc(request).settings.products_dir
        base = slugify(str(data.get("nombre") or ""))[:40].strip("_-") or f"producto_{datetime.now():%Y%m%d_%H%M}"
        folder, n = root / base, 2
        while folder.exists():
            folder, n = root / f"{base}_{n}", n + 1
        folder.mkdir(parents=True)
        for i, (content, ext) in enumerate(photos, 1):
            (folder / f"foto_{i}{ext}").write_bytes(content)
        estado = str(data.get("estado") or "")
        if estado in CONDITION_WORDS.values():
            update_notes_file(folder, {"estado": estado})
        settings = svc(request).settings
        old = datetime.now().timestamp() - settings.ingest_settle_seconds - 1
        for f in folder.iterdir():  # ya terminaron de subirse: el escáner no tiene que esperar
            os.utime(f, (old, old))
        from meli.services import build_scanner

        build_scanner(settings, svc(request).sessions).scan()
        with svc(request).sessions() as session:
            product = session.scalars(select(Product).where(Product.folder_path == folder.name)).first()
        return RedirectResponse(f"/producto/{product.id}" if product else "/", status_code=303)

    # --- publicaciones ---------------------------------------------------------
    @app.get("/borradores", response_class=HTMLResponse)
    def panel_drafts(request: Request):
        with svc(request).sessions() as session:
            rows = session.scalars(select(Listing).where(Listing.status == ListingStatus.DRAFT).order_by(Listing.product_id)).all()
            items = [(l, session.get(Product, l.product_id)) for l in rows]
            for _, p in items:
                p.images  # carga
            return render("Borradores", pages.drafts(items, csrf(request)))

    @app.post("/borradores/aprobar", response_class=HTMLResponse)
    async def panel_batch(request: Request):
        data = await form(request)
        if first(data, "confirm").lower() != CONFIRM_WORD:
            return render("Borradores", "<h1>No se publicó nada</h1><p>Para confirmar hay que escribir <code>publicar</code>.</p>", 400)
        results = []
        for raw in data.get("ids") or []:
            with svc(request).sessions() as session:
                listing = session.get(Listing, int(raw))
            if listing is None or listing.status != ListingStatus.DRAFT or listing.blocking or listing.warnings:
                results.append(f"<li>{escape(raw)}: se saltea (tiene pendientes o avisos)</li>")
                continue
            try:
                report = tools(request)["listings"].publish(listing.id)
                results.append(f"<li>{escape(listing.name)}: <strong>{escape(report.item_id or report.status)}</strong> "
                               f"{escape(report.message)}</li>")
            except (ListingError, MeliError) as exc:
                results.append(f'<li class="bad">{escape(listing.name)}: {escape(str(exc))}</li>')
        return render("Publicación", f'<h1>Resultado</h1><div class="card"><ul>{"".join(results)}</ul></div>')

    @app.get("/publicadas", response_class=HTMLResponse)
    def panel_published(request: Request):
        with svc(request).sessions() as session:
            rows = session.scalars(select(Listing).where(Listing.status.in_(
                [ListingStatus.PUBLISHED, ListingStatus.PUBLISHING, ListingStatus.REJECTED])).order_by(Listing.id.desc())).all()
            body = "".join(
                f'<div class="card"><a href="/publicacion/{l.id}"><strong>{escape(l.name)}</strong></a>'
                f'<div class="muted">{escape(pages.STATUS_TEXT.get(l.status, (l.status,))[0])} · {escape(ars(l.price) if l.price else "")}'
                f' · {escape(l.item_id or "")}</div></div>' for l in rows) or '<div class="card">Todavía no hay publicaciones.</div>'
            return render("Publicadas", "<h1>Publicaciones</h1>" + body)

    @app.get("/publicacion/{listing_id}", response_class=HTMLResponse)
    def panel_preview(request: Request, listing_id: int):
        with svc(request).sessions() as session:
            listing = session.get(Listing, listing_id)
            if listing is None:
                raise HTTPException(404)
            product = session.get(Product, listing.product_id)
            rec = session.get(PriceRecommendation, listing.recommendation_id) if listing.recommendation_id else None
            ident = product.identifications[-1] if product.identifications else None
            allowed = [c for c in (ident.allowed_conditions if ident and ident.allowed_conditions else CONDITION_WORDS)
                       if c in CONDITION_WORDS and c != product.condition]
            catalog_link = bool(ident and [c for c in ident.candidates or [] if not c["conflicts"]] and ident.match_level != "exacto")
            product.images  # carga
            return render(listing.name, pages.preview(listing, product, rec, csrf(request), allowed, catalog_link))

    @app.post("/publicacion/{listing_id}/editar")
    async def panel_edit(request: Request, listing_id: int):
        data = await form(request)
        changes: dict = {}
        if "name" in data or "name_custom" in data:
            changes["name"] = first(data, "name_custom") or first(data, "name")
        if "price" in data:
            changes["price"] = float(first(data, "price").replace(".", "").replace(",", ".") or 0)
            changes["quantity"] = int(first(data, "quantity") or 1)
            if first(data, "listing_type_id") in LISTING_TYPES:
                changes["listing_type_id"] = first(data, "listing_type_id")
        if "description" in data:
            changes["description"] = first(data, "description")
        with svc(request).sessions() as session:
            current_listing = session.get(Listing, listing_id)
            changes = {k: v for k, v in changes.items() if v != getattr(current_listing, k)}
        if changes:
            tools(request)["listings"].edit(listing_id, **changes)
        return RedirectResponse(f"/publicacion/{listing_id}", status_code=303)

    @app.post("/publicacion/{listing_id}/aprobar", response_class=HTMLResponse)
    async def panel_approve(request: Request, listing_id: int):
        data = await form(request)
        if first(data, "confirm").lower() != CONFIRM_WORD:
            return render("Aprobar", f'<h1>No se publicó</h1><p>Para confirmar hay que escribir <code>publicar</code>.</p>'
                                     f'<p><a href="/publicacion/{listing_id}">Volver</a></p>', 400)
        report = tools(request)["listings"].publish(listing_id)
        body = (f'<h1 class="ok">Publicado</h1><div class="card">{escape(report.item_id or "")} '
                f'<a href="{escape(report.permalink or "")}" target="_blank" rel="noreferrer noopener">ver en Mercado Libre</a>'
                f'<p>{escape(report.message)}</p></div>' if report.item_id
                else f'<h1>No se publicó</h1><div class="card warn">{escape(report.message)}</div>')
        return render("Publicación", body + f'<p><a href="/publicacion/{listing_id}">Volver</a></p>')

    @app.post("/publicacion/{listing_id}/retomar", response_class=HTMLResponse)
    async def panel_resume(request: Request, listing_id: int):
        await form(request)
        with svc(request).sessions() as session:
            listing = session.get(Listing, listing_id)
            if listing is None or listing.status == ListingStatus.DRAFT:
                raise HTTPException(400, "Un borrador se aprueba desde la vista previa.")
        report = tools(request)["listings"].publish(listing_id)  # verifica por SKU; nunca crea a ciegas
        body = (f'<h1 class="ok">Publicada: {escape(report.item_id)}</h1>' if report.item_id
                else '<h1>Sin publicar</h1>') + (f'<div class="card">{escape(report.message)}</div>' if report.message else "")
        return render("Publicación", body + f'<p><a href="/publicacion/{listing_id}">Volver</a></p>')

    @app.post("/publicacion/{listing_id}/rechazar")
    async def panel_reject(request: Request, listing_id: int):
        await form(request)
        tools(request)["listings"].reject(listing_id)
        return RedirectResponse("/borradores", status_code=303)

    def reflow_page(request: Request, product_id: int, allow_research: bool = False) -> HTMLResponse:
        report = tools(request)["workflow"].reflow(product_id, allow_research=allow_research)
        return render("Recalculado", pages.reflow_result(report.steps, product_id, report.listing_id, csrf(request),
                                                         report.research_cost if report.needs_research else None,
                                                         getattr(report, "needs_texts", False)))

    @app.post("/producto/{product_id}/estado", response_class=HTMLResponse)
    async def panel_condition(request: Request, product_id: int):
        data = await form(request)
        condition = first(data, "condition")
        if condition not in CONDITION_WORDS:
            raise HTTPException(400, "Estado inválido.")
        tools(request)["workflow"].set_condition(product_id, condition)
        return reflow_page(request, product_id)

    @app.get("/producto/{product_id}/categoria", response_class=HTMLResponse)
    def panel_category(request: Request, product_id: int, q: str = ""):
        workflow = tools(request)["workflow"]
        with svc(request).sessions() as session:
            product = session.get(Product, product_id)
            if product is None:
                raise HTTPException(404, "No existe ese producto.")
            ident = session.scalars(select(CatalogIdentification).where(CatalogIdentification.product_id == product_id)
                                    .order_by(CatalogIdentification.id.desc())).first()
            current = list(ident.category_path or []) if ident else []
            body_product = product
        try:
            options = workflow.category_options(product_id, q.strip() or None)
        except MeliAPIError as exc:
            return render("Categoría", f'<div class="card bad">Mercado Libre no respondió ({exc.status_code}). Probá de nuevo.</div>', 502)
        return render("Categoría", pages.category_page(body_product, current, options, q.strip(), csrf(request)))

    @app.post("/producto/{product_id}/categoria", response_class=HTMLResponse)
    async def panel_set_category(request: Request, product_id: int):
        data = await form(request)
        try:
            report = tools(request)["workflow"].set_category(product_id, first(data, "category_id") or None)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return render("Recalculado", pages.reflow_result(report.steps, product_id, report.listing_id, csrf(request),
                                                         report.research_cost if report.needs_research else None,
                                                         getattr(report, "needs_texts", False)))

    @app.post("/producto/{product_id}/codigo", response_class=HTMLResponse)
    async def panel_barcode(request: Request, product_id: int):
        data = await form(request)
        if not first(data, "code"):
            raise HTTPException(400, "Falta el código.")
        tools(request)["workflow"].set_barcode(product_id, first(data, "code"))
        return reflow_page(request, product_id)

    @app.post("/producto/{product_id}/recalcular", response_class=HTMLResponse)
    async def panel_reflow(request: Request, product_id: int):
        data = await form(request)
        if first(data, "investigar") == "1":
            settings = svc(request).settings
            budget = check_budget(svc(request).sessions, settings.ai_daily_budget_usd, estimate_for("investigar", product_id))
            if budget.over:
                return render("Tope diario", f'<div class="card warn">{escape(budget.message())} Lanzalo desde el producto '
                                             f'para confirmarlo.</div><p><a href="/producto/{product_id}">Ir al producto</a></p>', 400)
        return reflow_page(request, product_id, allow_research=first(data, "investigar") == "1")

    @app.get("/producto/{product_id}/catalogo", response_class=HTMLResponse)
    def panel_catalog(request: Request, product_id: int):
        with svc(request).sessions() as session:
            product = session.get(Product, product_id)
            if product is None:
                raise HTTPException(404)
            ident = product.identifications[-1] if product.identifications else None
            raw = [c for c in (ident.candidates if ident else []) if not c["conflicts"]][:5]
            product.images  # carga
        candidates = []
        for c in raw:
            try:
                detail = tools(request)["catalog"].product(c["product_id"])
            except MeliAPIError:
                detail = {}
            candidates.append({
                "product_id": c["product_id"], "name": c["name"],
                "pictures": [p.get("secure_url") or p.get("url") for p in detail.get("pictures") or [] if p.get("url") or p.get("secure_url")],
                "attributes": [(a.get("name", a.get("id")), a.get("value_name")) for a in detail.get("attributes") or [] if a.get("value_name")],
            })
        return render("Catálogo", pages.catalog_choice(product, candidates, csrf(request)))

    @app.post("/producto/{product_id}/catalogo", response_class=HTMLResponse)
    async def panel_catalog_choose(request: Request, product_id: int):
        data = await form(request)
        chosen = first(data, "product_id")
        tools(request)["workflow"].choose_catalog(product_id, None if chosen == "ninguno" else chosen)
        return reflow_page(request, product_id)

    @app.get("/foto/{product_id}/{filename}")
    def panel_photo(request: Request, product_id: int, filename: str):
        with svc(request).sessions() as session:
            product = session.get(Product, product_id)
            if product is None or filename not in {i.filename for i in product.images}:
                raise HTTPException(404)
            path = svc(request).settings.products_dir / product.folder_path / filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"})

    def fee_quotes(request: Request, listing_id: int, price: float) -> list[dict]:
        with svc(request).sessions() as session:
            listing = session.get(Listing, listing_id)
            product = session.get(Product, listing.product_id) if listing else None
            ident = product.identifications[-1] if product and product.identifications else None
            weight = (product.seller_notes or {}).get("weight_g") if product else None
        if not ident or price <= 0:
            raise HTTPException(404)
        rows = []
        for listing_type, label in LISTING_TYPES.items():
            try:
                quote = tools(request)["fees"].quote(price, ident.category_id, weight, listing_type)
            except MeliAPIError:
                continue
            rows.append({"label": label, "fee": ars(quote.sale_fee), "net": ars(price - quote.sale_fee)})
        return rows

    @app.get("/api/comisiones/{listing_id}")
    def panel_fees(request: Request, listing_id: int, price: float):
        return JSONResponse(fee_quotes(request, listing_id, price))

    @app.get("/parcial/comisiones/{listing_id}", response_class=HTMLResponse)
    def panel_fees_partial(request: Request, listing_id: int, price: str = ""):
        digits = "".join(ch for ch in price if ch.isdigit())
        if not digits:
            return HTMLResponse(pages.fee_rows([]))
        return HTMLResponse(pages.fee_rows(fee_quotes(request, listing_id, float(digits))))

    # --- Fase 10: dashboard -----------------------------------------------------
    @app.get("/dashboard", response_class=HTMLResponse)
    def panel_dashboard(request: Request, dias: int = 30):
        from meli.orchestrator.dashboard import build
        from meli.web import charts

        data = build(svc(request).sessions, dias, getattr(svc(request).settings, "ai_daily_budget_usd", 0.0))
        return HTMLResponse(pages.layout("Dashboard", pages.dashboard(data, charts), scripts=("/static/charts.js",)))

    # --- Fase 6: monitoreo -------------------------------------------------------
    @app.get("/monitoreo", response_class=HTMLResponse)
    def panel_monitor(request: Request):
        with svc(request).sessions() as session:
            items = session.scalars(select(MonitoredItem).order_by(MonitoredItem.active.desc(), MonitoredItem.title)).all()
            rows = [{"item": it, "snap": session.scalars(select(ItemSnapshot).where(ItemSnapshot.item_id == it.item_id)
                                                         .order_by(ItemSnapshot.id.desc())).first()} for it in items]
            titles = {it.item_id: it.title for it in items}
            alerts = [(a, titles.get(a.item_id, a.item_id)) for a in session.scalars(
                select(MonitorAlert).where(MonitorAlert.seen.is_(False)).order_by(MonitorAlert.id.desc()))]
            proposals = [(p, session.get(MonitoredItem, p.item_id)) for p in session.scalars(
                select(PriceProposal).where(PriceProposal.status == ProposalStatus.PENDING).order_by(PriceProposal.id))]
            return render("Monitoreo", pages.monitor_page(rows, alerts, proposals, csrf(request),
                                                          bool(getattr(svc(request).settings, "price_auto_update", False))))

    @app.post("/monitoreo/revisar")
    async def panel_monitor_check(request: Request):
        data = await form(request)
        tools(request)["queue"].enqueue("monitorear", None, {"adoptar": True} if first(data, "adoptar") == "1" else {})
        return RedirectResponse("/tareas", status_code=303)

    @app.post("/monitoreo/visto")
    async def panel_monitor_seen(request: Request):
        await form(request)
        with svc(request).sessions.begin() as session:
            for a in session.scalars(select(MonitorAlert).where(MonitorAlert.seen.is_(False))):
                a.seen = True
        return RedirectResponse("/monitoreo", status_code=303)

    @app.post("/monitoreo/propuesta/{proposal_id}/aplicar", response_class=HTMLResponse)
    async def panel_proposal_apply(request: Request, proposal_id: int):
        data = await form(request)
        if first(data, "confirm").lower() != "aplicar":
            return render("Precio", '<div class="card warn">Para aplicar un precio fuera de tus límites hay que escribir '
                                    '<code>aplicar</code>.</div><p><a href="/monitoreo">Volver</a></p>', 400)
        try:
            price = monitor_of(request).apply(proposal_id, origin="web")
        except MonitorError as exc:
            return render("Precio", f'<div class="card bad">{escape(str(exc))}</div><p><a href="/monitoreo">Volver</a></p>', 400)
        return render("Precio", f'<h1 class="ok">Precio cambiado a {escape(ars(price))}</h1><p><a href="/monitoreo">Volver</a></p>')

    @app.post("/monitoreo/propuesta/{proposal_id}/rechazar")
    async def panel_proposal_reject(request: Request, proposal_id: int):
        await form(request)
        monitor_of(request).reject(proposal_id, origin="web")
        return RedirectResponse("/monitoreo", status_code=303)

    def money(text: str) -> float | None:
        digits = "".join(ch for ch in text if ch.isdigit())
        return float(digits) if digits else None

    @app.post("/monitoreo/{item_id}/limites", response_class=HTMLResponse)
    async def panel_limits(request: Request, item_id: str):
        data = await form(request)
        try:
            monitor_of(request).set_limits(item_id, money(first(data, "minimo")), money(first(data, "maximo")))
        except MonitorError as exc:
            return render("Límites", f'<div class="card bad">{escape(str(exc))}</div><p><a href="/monitoreo">Volver</a></p>', 400)
        return RedirectResponse("/monitoreo", status_code=303)

    @app.post("/monitoreo/{item_id}/stock", response_class=HTMLResponse)
    async def panel_stock(request: Request, item_id: str):
        data = await form(request)
        quantity = int(money(first(data, "cantidad")) or 0)
        if first(data, "confirm").lower() != "sumar":
            return render("Stock", '<div class="card warn">Para sumar stock escribí <code>sumar</code>.</div>'
                                   '<p><a href="/monitoreo">Volver</a></p>', 400)
        try:
            total = monitor_of(request).add_stock(item_id, quantity)
        except MonitorError as exc:
            return render("Stock", f'<div class="card bad">{escape(str(exc))}</div><p><a href="/monitoreo">Volver</a></p>', 400)
        return render("Stock", f'<h1 class="ok">Stock actualizado: {total}</h1><p><a href="/monitoreo">Volver</a></p>')

    def questions_view(request: Request, item_id: str, error: str = "", texts: dict | None = None, status: int = 200):
        with svc(request).sessions() as session:
            item = session.get(MonitoredItem, item_id)
            if item is None:
                raise HTTPException(404)
            title = item.title
        questions = monitor_of(request).questions(item_id)
        return render("Preguntas", pages.questions_page(title, item_id, questions, csrf(request), answers_of(request).drafts(item_id),
                                                        answer_cost(), error, texts), status)

    @app.get("/monitoreo/{item_id}/preguntas", response_class=HTMLResponse)
    def panel_questions(request: Request, item_id: str):
        return questions_view(request, item_id)

    @app.post("/monitoreo/preguntas/{question_id}/sugerir", response_class=HTMLResponse)
    async def panel_suggest(request: Request, question_id: int):
        data = await form(request)
        item_id = first(data, "item")
        settings = svc(request).settings
        budget = check_budget(svc(request).sessions, settings.ai_daily_budget_usd, answer_cost())
        if budget.over and first(data, "superar") != "1":
            return render("Confirmar", pages.confirm_task("Respuesta sugerida", "Sugerir respuesta con IA", answer_cost(),
                                                          budget.message(), True, f"/monitoreo/preguntas/{question_id}/sugerir",
                                                          {"item": item_id}, csrf(request), f"/monitoreo/{item_id}/preguntas"))
        from meli.monitor.answers import AnswerError

        try:
            answers_of(request).suggest(item_id, question_id)
        except AnswerError as exc:
            return questions_view(request, item_id, str(exc), status=400)
        return RedirectResponse(f"/monitoreo/{item_id}/preguntas", status_code=303)

    @app.post("/monitoreo/preguntas/{question_id}/responder", response_class=HTMLResponse)
    async def panel_answer(request: Request, question_id: int):
        data = await form(request)
        item_id, text = first(data, "item"), first(data, "text")
        problems = answers_of(request).check(text)
        if problems:  # lo que Mercado Libre bloquearía o un [dato] sin completar: no se envía
            return questions_view(request, item_id, " ".join(problems), {question_id: text}, 400)
        try:
            monitor_of(request).answer(question_id, text)
        except MonitorError as exc:
            return questions_view(request, item_id, str(exc), {question_id: text}, 400)
        answers_of(request).mark_sent(question_id, text)
        return RedirectResponse(f"/monitoreo/{item_id}/preguntas", status_code=303)

    return app


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    html = f"""<!doctype html><html lang="es"><meta charset="utf-8">
<title>{escape(title)}</title>
<body style="font-family:system-ui;max-width:560px;margin:4rem auto;padding:0 16px">
<h1>{escape(title)}</h1><p>{body}</p></body></html>"""
    return HTMLResponse(html, status_code=status_code)


app = create_app()
