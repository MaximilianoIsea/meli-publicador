"""App web: login OAuth (Fase 1) y panel de publicaciones (Fase 5), también desde el celular.

Seguridad: el redirect URI tiene que ser una URL pública, así que el servidor suele quedar
expuesto (por ejemplo, con un túnel). Por eso:
- iniciar el login, ver el estado y entrar al panel requiere el link secreto que imprime
  `meli serve`; el panel deja una cookie HttpOnly y SameSite=Strict derivada del secreto;
- cada formulario lleva un token anti-CSRF; publicar exige escribir "publicar", como en la terminal;
- las fotos solo se sirven si figuran en la base para ese producto (sin rutas armadas por el usuario);
- el callback nunca reemplaza una cuenta ya vinculada por otra (eso solo se hace desde el CLI).
"""

import hashlib
import hmac
import os
import secrets
from contextlib import asynccontextmanager
from html import escape
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import select

from meli.catalog.client import CatalogClient
from meli.config import get_settings
from meli.db.models import Listing, ListingStatus, PriceRecommendation, Product
from meli.errors import MeliAPIError, MeliError
from meli.logging_setup import setup_logging
from meli.orchestrator.listing import LISTING_TYPES, ListingError
from meli.orchestrator.workflow import CONDITION_WORDS
from meli.pricing.engine import ars
from meli.services import Services, build_fee_calculator, build_listing_service, build_services, build_workflow
from meli.web import pages

COOKIE = "meli_panel"
CONFIRM_WORD = "publicar"


LOGIN_SECRET_ENV = "MELI_WEB_LOGIN_SECRET"


def create_app(services: Services | None = None, login_secret: str | None = None,
               listing_factory=None, workflow_factory=None, fee_factory=None, catalog_factory=None) -> FastAPI:
    secret = login_secret or os.environ.get(LOGIN_SECRET_ENV) or secrets.token_urlsafe(24)
    session_token = hmac.new(secret.encode(), b"panel-session", hashlib.sha256).hexdigest()
    csrf_token = hmac.new(secret.encode(), b"panel-csrf", hashlib.sha256).hexdigest()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if services is None:
            settings = get_settings()
            setup_logging(settings.log_level)
            app.state.services = build_services(settings)
        else:
            app.state.services = services
        yield
        if services is None:
            app.state.services.close()

    app = FastAPI(title="Meli Publicador", lifespan=lifespan)

    def svc(request: Request) -> Services:
        return request.app.state.services

    def require_secret(k: str | None) -> None:
        if not k or not secrets.compare_digest(k, secret):
            raise HTTPException(403, "Usá el link que imprime `meli serve`.")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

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

    # --- panel (Fase 5) ------------------------------------------------------
    def tools(request: Request) -> dict:
        state = request.app.state
        if not hasattr(state, "tools"):
            services_ = svc(request)
            listings = (listing_factory or build_listing_service)(services_)
            listings.origin = "web"
            state.tools = {
                "listings": listings,
                "workflow": (workflow_factory or build_workflow)(services_),
                "fees": (fee_factory or build_fee_calculator)(services_),
                "catalog": (catalog_factory or (lambda s: CatalogClient(s.meli, s.settings.meli_site_id)))(services_),
            }
            state.tools["workflow"]._listings.origin = "web"
        return state.tools

    def authorized(request: Request) -> bool:
        return secrets.compare_digest(request.cookies.get(COOKIE, ""), session_token)

    async def form(request: Request) -> dict[str, list[str]]:
        if not authorized(request):
            raise HTTPException(403, "Entrá con el link que imprime `meli serve`.")
        data = parse_qs((await request.body()).decode(), keep_blank_values=True)
        if not secrets.compare_digest((data.get("csrf") or [""])[0], csrf_token):
            raise HTTPException(403, "El formulario venció: recargá la página.")
        return data

    def first(data: dict, key: str) -> str:
        return (data.get(key) or [""])[0].strip()

    def render(title: str, body: str, status: int = 200, flash: str = "") -> HTMLResponse:
        return HTMLResponse(pages.layout(title, body, flash), status_code=status)

    @app.middleware("http")
    async def panel_auth(request: Request, call_next):
        path = request.url.path
        if path.startswith(("/auth/", "/health")):
            return await call_next(request)
        k = request.query_params.get("k")
        if k is not None and secrets.compare_digest(k, secret):
            response = RedirectResponse(path, status_code=303)
            response.set_cookie(COOKIE, session_token, httponly=True, samesite="strict",
                                secure=request.url.scheme == "https", max_age=12 * 3600)
            return response
        if not authorized(request):
            return HTMLResponse(pages.layout("Acceso", "<h1>Entrá con el link que imprime <code>meli serve</code></h1>"), 403)
        try:
            return await call_next(request)
        except (ListingError, MeliError) as exc:
            return render("Error", f'<h1>No se pudo</h1><div class="card bad">{escape(str(exc))}</div>', 400)

    def latest_listing(session, product_id: int) -> Listing | None:
        return session.scalars(select(Listing).where(Listing.product_id == product_id).order_by(Listing.id.desc())).first()

    @app.get("/", response_class=HTMLResponse)
    def panel_home(request: Request):
        with svc(request).sessions() as session:
            products = session.scalars(select(Product).order_by(Product.id)).all()
            counts: dict[str, int] = {}
            for p in products:
                counts[p.status.replace("_", " ")] = counts.get(p.status.replace("_", " "), 0) + 1
            return render("Productos", pages.home(products, counts))

    @app.get("/borradores", response_class=HTMLResponse)
    def panel_drafts(request: Request):
        with svc(request).sessions() as session:
            rows = session.scalars(select(Listing).where(Listing.status == ListingStatus.DRAFT).order_by(Listing.product_id)).all()
            items = [(l, session.get(Product, l.product_id)) for l in rows]
            for _, p in items:
                p.images  # carga
            return render("Borradores", pages.drafts(items, csrf_token))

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
                results.append(f"<li>{raw}: se saltea (tiene pendientes o avisos)</li>")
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
            return render(listing.name, pages.preview(listing, product, rec, csrf_token, allowed, catalog_link))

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
            current = session.get(Listing, listing_id)
            changes = {k: v for k, v in changes.items() if v != getattr(current, k)}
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

    @app.post("/publicacion/{listing_id}/rechazar")
    async def panel_reject(request: Request, listing_id: int):
        await form(request)
        tools(request)["listings"].reject(listing_id)
        return RedirectResponse("/borradores", status_code=303)

    def reflow_page(request: Request, product_id: int, allow_research: bool = False) -> HTMLResponse:
        report = tools(request)["workflow"].reflow(product_id, allow_research=allow_research)
        return render("Recalculado", pages.reflow_result(report.steps, product_id, report.listing_id, csrf_token,
                                                         report.research_cost if report.needs_research else None))

    @app.post("/producto/{product_id}/estado", response_class=HTMLResponse)
    async def panel_condition(request: Request, product_id: int):
        data = await form(request)
        condition = first(data, "condition")
        if condition not in CONDITION_WORDS:
            raise HTTPException(400, "Estado inválido.")
        tools(request)["workflow"].set_condition(product_id, condition)
        return reflow_page(request, product_id)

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
        return render("Catálogo", pages.catalog_choice(product, candidates, csrf_token))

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

    @app.get("/api/comisiones/{listing_id}")
    def panel_fees(request: Request, listing_id: int, price: float):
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
        return JSONResponse(rows)

    return app


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    html = f"""<!doctype html><html lang="es"><meta charset="utf-8">
<title>{escape(title)}</title>
<body style="font-family:system-ui;max-width:560px;margin:4rem auto;padding:0 16px">
<h1>{escape(title)}</h1><p>{body}</p></body></html>"""
    return HTMLResponse(html, status_code=status_code)


app = create_app()
