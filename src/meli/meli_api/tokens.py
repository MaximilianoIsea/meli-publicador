"""Persistencia y renovación de tokens.

El refresh_token de ML es de un solo uso, así que:
- la renovación se hace bajo un lock entre hilos y entre procesos (cada comando del CLI
  y `meli serve` son procesos distintos), así que nunca hay dos renovaciones a la vez;
- el token nuevo se persiste en la misma operación en que se recibe;
- si otra renovación ya ocurrió, se reutiliza su resultado en lugar de volver a renovar;
- si ML rechaza el refresh_token pero en la base ya hay uno más nuevo (lo renovó otro
  proceso fuera del lock, p. ej. en otra máquina), se usa ese en vez de pedir re-login.
"""

import logging
import secrets
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: solo queda el lock entre hilos.
    fcntl = None

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import OAuthState, OAuthToken, utcnow
from meli.db.session import as_utc
from meli.errors import InvalidGrantError, InvalidStateError, OAuthError, ReauthorizationRequired
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import OAuthClient, TokenSet, generate_pkce_pair

log = logging.getLogger(__name__)


class TokenStore:
    def __init__(self, session_factory: sessionmaker[Session], cipher: TokenCipher):
        self._sessions = session_factory
        self._cipher = cipher

    def save(self, tokens: TokenSet) -> None:
        with self._sessions.begin() as session:
            # El sistema opera con un solo vendedor: si se vinculó otra cuenta, se borra la anterior.
            session.execute(delete(OAuthToken).where(OAuthToken.user_id != tokens.user_id))
            row = session.get(OAuthToken, tokens.user_id) or OAuthToken(user_id=tokens.user_id)
            row.access_token_enc = self._cipher.encrypt(tokens.access_token)
            row.refresh_token_enc = self._cipher.encrypt(tokens.refresh_token)
            row.scope = tokens.scope
            row.expires_at = tokens.expires_at
            row.updated_at = utcnow()
            session.add(row)

    def load(self) -> TokenSet | None:
        """Devuelve los tokens de la cuenta vinculada (el sistema opera con un solo vendedor)."""
        with self._sessions() as session:
            row = session.scalars(select(OAuthToken).order_by(OAuthToken.updated_at.desc())).first()
            if row is None:
                return None
            return TokenSet(
                access_token=self._cipher.decrypt(row.access_token_enc),
                refresh_token=self._cipher.decrypt(row.refresh_token_enc),
                expires_at=as_utc(row.expires_at),
                user_id=row.user_id,
                scope=row.scope,
            )

    def delete_all(self) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(OAuthToken))

    def create_state(self, code_verifier: str | None, ttl: timedelta, now: datetime) -> str:
        state = secrets.token_urlsafe(32)
        with self._sessions.begin() as session:
            # Los states abandonados se purgan acá para que la tabla no crezca sin límite.
            session.execute(delete(OAuthState).where(OAuthState.created_at < now - ttl))
            session.add(
                OAuthState(
                    state=state,
                    created_at=now,
                    code_verifier_enc=self._cipher.encrypt(code_verifier) if code_verifier else None,
                )
            )
        return state

    def consume_state(self, state: str, ttl: timedelta, now: datetime) -> str | None:
        """Valida y elimina el state (uso único). Devuelve el code_verifier asociado."""
        with self._sessions.begin() as session:
            row = session.get(OAuthState, state)
            if row is None:
                raise InvalidStateError("State desconocido: iniciá de nuevo con `meli auth login`.")
            session.delete(row)
            created_at, verifier_enc = as_utc(row.created_at), row.code_verifier_enc
        if now - created_at > ttl:
            raise InvalidStateError("La autorización venció: iniciá de nuevo con `meli auth login`.")
        return self._cipher.decrypt(verifier_enc) if verifier_enc else None


class TokenManager:
    def __init__(
        self,
        store: TokenStore,
        oauth: OAuthClient,
        *,
        use_pkce: bool,
        refresh_margin: timedelta,
        state_ttl: timedelta,
        clock: Callable[[], datetime] = utcnow,
        lock_path: Path | None = None,
    ):
        self._store = store
        self._oauth = oauth
        self._use_pkce = use_pkce
        self._margin = refresh_margin
        self._state_ttl = state_ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._cached: TokenSet | None = None
        self._lock_path = lock_path

    def start_authorization(self) -> str:
        verifier, challenge = generate_pkce_pair() if self._use_pkce else (None, None)
        state = self._store.create_state(verifier, self._state_ttl, self._clock())
        return self._oauth.authorization_url(state, challenge)

    def complete_authorization(self, code: str, state: str | None, allow_account_change: bool = True) -> TokenSet:
        """`allow_account_change=False` (callback web): nunca reemplaza una cuenta ya vinculada."""
        if not state:
            raise InvalidStateError("Falta el parámetro state en la redirección.")
        verifier = self._store.consume_state(state, self._state_ttl, self._clock())
        tokens = self._oauth.exchange_code(code, verifier, self._clock())
        current = self._store.load()
        if not allow_account_change and current is not None and current.user_id != tokens.user_id:
            raise OAuthError(
                f"Ya hay otra cuenta de Mercado Libre vinculada (usuario {current.user_id}). "
                "Para cambiarla corré `meli auth logout` y después `meli auth login`."
            )
        self._store.save(tokens)
        self._cached = tokens
        return tokens

    def current(self) -> TokenSet | None:
        return self._store.load()

    def get_access_token(self) -> str:
        # Caché en memoria: evita leer la base y descifrar en cada request mientras el token
        # siga vigente. Un 401 llama a force_refresh, que relee la base.
        cached = self._cached
        if cached is not None and cached.expires_at - self._margin > self._clock():
            return cached.access_token
        tokens = self._store.load()
        self._cached = tokens
        if tokens is None:
            raise ReauthorizationRequired("No hay cuenta vinculada. Corré `meli auth login`.")
        if tokens.expires_at - self._margin > self._clock():
            return tokens.access_token
        return self.force_refresh(stale_access_token=tokens.access_token)

    def force_refresh(self, stale_access_token: str | None = None) -> str:
        """Renueva el token. Si `stale_access_token` ya fue reemplazado por otro hilo o proceso, no renueva de nuevo."""
        with self._lock, self._process_lock():
            tokens = self._store.load()
            if tokens is None:
                raise ReauthorizationRequired("No hay cuenta vinculada. Corré `meli auth login`.")
            already_refreshed = (
                stale_access_token is not None
                and tokens.access_token != stale_access_token
                and tokens.expires_at - self._margin > self._clock()
            )
            if already_refreshed:
                return tokens.access_token
            try:
                new_tokens = self._oauth.refresh(tokens.refresh_token, self._clock())
            except InvalidGrantError as exc:
                latest = self._store.load()
                if latest is not None and latest.refresh_token != tokens.refresh_token:
                    log.info("access_token_refreshed_elsewhere", extra={"user_id": latest.user_id})
                    self._cached = latest
                    return latest.access_token
                log.error("refresh_token_invalid", extra={"user_id": tokens.user_id})
                raise ReauthorizationRequired(
                    "El refresh_token ya no es válido (venció, se revocó o cambió la contraseña). "
                    "Corré `meli auth login`."
                ) from exc
            except OAuthError as exc:
                # El refresh_token es de un solo uso: si ML lo procesó antes de que se cortara la red,
                # el nuevo se perdió y no hay forma de recuperarlo. Se explica qué hacer.
                raise OAuthError(
                    f"{exc} Probá de nuevo; si después pide volver a vincular la cuenta, corré `meli auth login`."
                ) from exc
            self._store.save(new_tokens)
            self._cached = new_tokens
            log.info("access_token_refreshed", extra={"user_id": new_tokens.user_id})
            return new_tokens.access_token

    @contextmanager
    def _process_lock(self) -> Iterator[None]:
        if self._lock_path is None or fcntl is None:
            yield
            return
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
