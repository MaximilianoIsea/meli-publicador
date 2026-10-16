"""App web. Fase 1: login OAuth y callback. Fases siguientes: preview y dashboard.

Seguridad: el redirect URI tiene que ser una URL pública, así que el servidor suele quedar
expuesto (por ejemplo, con un túnel). Por eso:
- iniciar el login y ver el estado requiere el link secreto que imprime `meli serve`;
- el callback nunca reemplaza una cuenta ya vinculada por otra (eso solo se hace desde el CLI).
"""

import os
import secrets
from contextlib import asynccontextmanager
from html import escape

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from meli.config import get_settings
from meli.errors import MeliError
from meli.logging_setup import setup_logging
from meli.services import Services, build_services


LOGIN_SECRET_ENV = "MELI_WEB_LOGIN_SECRET"


def create_app(services: Services | None = None, login_secret: str | None = None) -> FastAPI:
    secret = login_secret or os.environ.get(LOGIN_SECRET_ENV) or secrets.token_urlsafe(24)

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

    return app


def _page(title: str, body: str, status_code: int = 200) -> HTMLResponse:
    html = f"""<!doctype html><html lang="es"><meta charset="utf-8">
<title>{escape(title)}</title>
<body style="font-family:system-ui;max-width:560px;margin:4rem auto;padding:0 16px">
<h1>{escape(title)}</h1><p>{body}</p></body></html>"""
    return HTMLResponse(html, status_code=status_code)


app = create_app()
