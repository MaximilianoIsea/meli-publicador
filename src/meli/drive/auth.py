"""OAuth de Google para la app de escritorio (documentación oficial consultada el 2026-11-27).

- Cliente de tipo "App de escritorio": es un cliente público, así que el secreto es opcional y el
  intercambio del código se protege con PKCE (S256), como recomienda Google.
- Redirección loopback: un servidor local en 127.0.0.1 y un puerto libre recibe el código; se
  verifica `state`.
- Permiso `drive.readonly`: solo lectura, nunca se modifica ni se borra nada en Drive. Es un permiso
  "restringido": con la app en modo Testing y una cuenta personal (usuario externo), Google hace
  vencer el refresh token a los 7 días y hay que volver a conectar. Con Google Workspace y la app
  configurada como interna no vence así.
- El refresh token se guarda cifrado en la base (misma clave que los tokens de Mercado Libre) y
  nunca se loguea.
"""

import base64
import hashlib
import logging
import secrets
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import DriveToken
from meli.meli_api.crypto import TokenCipher

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
RECONNECT = "Volvé a conectar Google Drive: ./meli drive connect"


class DriveAuthError(Exception):
    pass


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class DriveAuth:
    def __init__(self, http: httpx.Client, sessions: sessionmaker[Session], cipher: TokenCipher, *,
                 client_id: str, client_secret: str = ""):
        self._http = http
        self._sessions = sessions
        self._cipher = cipher
        self._client_id = client_id
        self._client_secret = client_secret
        self._access: tuple[str, float] | None = None
        self._lock = threading.Lock()

    def connected(self) -> bool:
        with self._sessions() as session:
            return session.scalars(select(DriveToken)).first() is not None

    # --- autorizar (una vez) ---------------------------------------------------
    def authorize(self, open_browser: Callable[[str], object] = webbrowser.open, timeout: float = 300) -> str:
        if not self._client_id:
            raise DriveAuthError("Falta GOOGLE_CLIENT_ID en .env (cliente OAuth de tipo App de escritorio).")
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(24)
        result: dict[str, str] = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                query = parse_qs(urlsplit(self.path).query)
                result.update({k: v[0] for k, v in query.items()})
                ok = "code" in query and secrets.compare_digest(result.get("state", ""), state)
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                text = "Google Drive conectado. Ya podés volver a la terminal." if ok else "No se completó la conexión."
                self.wfile.write(f"<!doctype html><meta charset=utf-8><p style='font-family:system-ui'>{text}</p>".encode())

            def log_message(self, *args):  # sin logs con el código en la URL
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        server.timeout = 5
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}"
        url = AUTH_URL + "?" + urlencode({
            "response_type": "code", "client_id": self._client_id, "redirect_uri": redirect_uri, "scope": SCOPE,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        })
        open_browser(url)
        deadline = time.monotonic() + timeout
        try:  # el navegador puede pedir otras rutas (favicon): se espera el código hasta el límite
            while time.monotonic() < deadline and not ({"code", "error"} & result.keys()):
                server.handle_request()
        finally:
            server.server_close()
        if result.get("error"):
            raise DriveAuthError(f"Google no autorizó el acceso: {result['error']}")
        if "code" not in result or not secrets.compare_digest(result.get("state", ""), state):
            raise DriveAuthError("No llegó la autorización de Google (o vino de otro intento). Probá de nuevo.")
        body = self._token_request({
            "client_id": self._client_id, "code": result["code"], "code_verifier": verifier,
            "grant_type": "authorization_code", "redirect_uri": redirect_uri,
        })
        if "refresh_token" not in body:
            raise DriveAuthError("Google no devolvió un refresh token. Probá de nuevo.")
        granted = body.get("scope", "")
        if SCOPE not in granted.split():
            raise DriveAuthError("No se otorgó el permiso de lectura de Drive: hay que marcarlo al autorizar.")
        with self._sessions.begin() as session:
            for old in session.scalars(select(DriveToken)):
                session.delete(old)
            session.add(DriveToken(refresh_token_enc=self._cipher.encrypt(body["refresh_token"]), scope=granted))
        self._access = (body["access_token"], time.time() + int(body.get("expires_in", 3600)))
        log.info("drive_connected")
        return granted

    # --- usar ----------------------------------------------------------------
    def access_token(self) -> str:
        with self._lock:
            if self._access and self._access[1] - 60 > time.time():
                return self._access[0]
            with self._sessions() as session:
                row = session.scalars(select(DriveToken)).first()
            if row is None:
                raise DriveAuthError("Google Drive no está conectado: ./meli drive connect")
            body = self._token_request({
                "client_id": self._client_id, "grant_type": "refresh_token",
                "refresh_token": self._cipher.decrypt(row.refresh_token_enc),
            })
            self._access = (body["access_token"], time.time() + int(body.get("expires_in", 3600)))
            return self._access[0]

    def disconnect(self) -> None:
        with self._sessions.begin() as session:
            rows = list(session.scalars(select(DriveToken)))
            tokens = [self._cipher.decrypt(r.refresh_token_enc) for r in rows]
            for r in rows:
                session.delete(r)
        for token in tokens:
            try:
                self._http.post(REVOKE_URL, data={"token": token})
            except httpx.HTTPError:
                pass  # se borró localmente igual
        self._access = None

    def _token_request(self, data: dict) -> dict:
        if self._client_secret:
            data["client_secret"] = self._client_secret
        try:
            resp = self._http.post(TOKEN_URL, data=data)
        except httpx.HTTPError as exc:
            raise DriveAuthError(f"No hay conexión con Google ({type(exc).__name__}).") from exc
        if resp.status_code == 400 and (resp.json() if resp.content else {}).get("error") == "invalid_grant":
            raise DriveAuthError(
                "El permiso de Google Drive venció o se revocó (con la app en modo Testing vence a los 7 días). " + RECONNECT
            )
        if resp.status_code != 200:
            raise DriveAuthError(f"Google rechazó el pedido de token ({resp.status_code}).")
        return resp.json()
