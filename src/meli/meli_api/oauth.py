"""OAuth 2.0 (Authorization Code, server side) de Mercado Libre.

Doc: https://developers.mercadolibre.com.ar/es_ar/autenticacion-y-autorizacion
- access_token: 6 horas.
- refresh_token: 6 meses, de UN SOLO USO (solo vale el último emitido).
"""

import base64
import hashlib
import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from meli.config import Settings
from meli.errors import InvalidGrantError, OAuthError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TokenSet:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: datetime
    user_id: int
    scope: str = ""

    @classmethod
    def from_response(cls, data: dict, now: datetime) -> "TokenSet":
        try:
            return cls(
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                expires_at=now + timedelta(seconds=int(data["expires_in"])),
                user_id=int(data["user_id"]),
                scope=data.get("scope", ""),
            )
        except (KeyError, TypeError, ValueError) as exc:
            # Sin refresh_token no podemos renovar: suele indicar que falta el scope offline_access
            raise OAuthError(f"Respuesta de token incompleta (falta {exc}). ¿La app tiene offline_access?") from exc


def generate_pkce_pair() -> tuple[str, str]:
    """Devuelve (code_verifier, code_challenge) con método S256 (RFC 7636)."""
    verifier = secrets.token_urlsafe(64)
    return verifier, pkce_challenge(verifier)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def parse_callback_url(url: str) -> tuple[str, str | None]:
    """Extrae (code, state) de la URL a la que ML redirigió al usuario."""
    query = parse_qs(urlparse(url.strip()).query)
    if "error" in query:
        raise OAuthError(f"Mercado Libre rechazó la autorización: {query['error'][0]}")
    if "code" not in query:
        raise OAuthError("La URL no contiene el parámetro 'code'. Pegá la URL completa de redirección.")
    return query["code"][0], query.get("state", [None])[0]


class OAuthClient:
    def __init__(self, settings: Settings, http: httpx.Client):
        self._settings = settings
        self._http = http

    def authorization_url(self, state: str, code_challenge: str | None = None) -> str:
        params = {
            "response_type": "code",
            "client_id": self._settings.meli_client_id,
            "redirect_uri": self._settings.meli_redirect_uri,
            "state": state,
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{self._settings.meli_auth_base_url}/authorization?{urlencode(params)}"

    def exchange_code(self, code: str, code_verifier: str | None, now: datetime) -> TokenSet:
        data = {
            "grant_type": "authorization_code",
            "client_id": self._settings.meli_client_id,
            "client_secret": self._settings.meli_client_secret.get_secret_value(),
            "code": code,
            "redirect_uri": self._settings.meli_redirect_uri,
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        return self._post_token(data, now)

    def refresh(self, refresh_token: str, now: datetime) -> TokenSet:
        return self._post_token(
            {
                "grant_type": "refresh_token",
                "client_id": self._settings.meli_client_id,
                "client_secret": self._settings.meli_client_secret.get_secret_value(),
                "refresh_token": refresh_token,
            },
            now,
        )

    def _post_token(self, data: dict, now: datetime) -> TokenSet:
        # Sin reintentos automáticos: el refresh_token es de un solo uso y un
        # reintento ciego tras un timeout puede usar un token ya consumido.
        url = f"{self._settings.meli_api_base_url}/oauth/token"
        try:
            resp = self._http.post(url, data=data, headers={"accept": "application/json"})
        except httpx.HTTPError as exc:
            raise OAuthError(f"Error de red contra /oauth/token: {type(exc).__name__}") from exc

        if resp.status_code == 200:
            tokens = TokenSet.from_response(resp.json(), now)
            log.info("oauth_token_ok", extra={"grant_type": data["grant_type"], "user_id": tokens.user_id})
            return tokens

        try:
            body = resp.json()
        except ValueError:
            body = {}
        error = body.get("error")
        message = body.get("message") or resp.text[:200]
        log.warning(
            "oauth_token_error",
            extra={"grant_type": data["grant_type"], "status": resp.status_code, "error": error},
        )
        if error == "invalid_grant":
            raise InvalidGrantError(message, resp.status_code, error)
        raise OAuthError(f"/oauth/token respondió {resp.status_code}: {error} {message}", resp.status_code, error)
