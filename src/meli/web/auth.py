"""Acceso al panel web (decisión del 2026-11-28: PIN + sesión larga).

- Se entra con el link secreto que imprime `meli serve` (en la computadora) o con el PIN
  (`./meli web pin`), cómodo desde el celular porque no cambia en cada `serve`.
- La sesión dura 30 días. La cookie lleva un token al azar y la base guarda solo su hash.
  `./meli web revocar` cierra todas las sesiones.
- El PIN se guarda con PBKDF2-SHA256 y sal. Hay un máximo de 5 intentos fallidos cada 15
  minutos por dirección (detrás de un túnel suele ser una sola: es un límite global, más seguro).
- El token anti-CSRF se deriva del token de la sesión, que un atacante no puede leer.
"""

import hashlib
import hmac
import secrets
import threading
import time
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import WebSession, WebSetting, utcnow
from meli.db.session import as_utc

SESSION_DAYS = 30
PIN_ITERATIONS = 200_000
MAX_FAILURES = 5
FAILURE_WINDOW = 15 * 60


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_for(token: str) -> str:
    return hmac.new(token.encode(), b"panel-csrf", hashlib.sha256).hexdigest()


def hash_pin(pin: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PIN_ITERATIONS)
    return f"pbkdf2_sha256${PIN_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
    except ValueError:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(candidate.hex(), digest)


def valid_pin(pin: str) -> bool:
    return pin.isdigit() and 6 <= len(pin) <= 12


class PanelAuth:
    def __init__(self, sessions: sessionmaker[Session], clock=time.monotonic):
        self._sessions = sessions
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    # --- PIN ---------------------------------------------------------------
    def set_pin(self, pin: str) -> None:
        if not valid_pin(pin):
            raise ValueError("El PIN tiene que tener de 6 a 12 números.")
        with self._sessions.begin() as session:
            session.merge(WebSetting(key="pin_hash", value=hash_pin(pin)))

    def has_pin(self) -> bool:
        with self._sessions() as session:
            return session.get(WebSetting, "pin_hash") is not None

    def blocked(self, address: str) -> bool:
        now = self._clock()
        with self._lock:
            recent = [t for t in self._failures.get(address, []) if now - t < FAILURE_WINDOW]
            self._failures[address] = recent
            return len(recent) >= MAX_FAILURES

    def check_pin(self, pin: str, address: str) -> bool:
        if self.blocked(address):
            return False
        with self._sessions() as session:
            row = session.get(WebSetting, "pin_hash")
        ok = row is not None and verify_pin(pin, row.value)
        if not ok:
            with self._lock:
                self._failures.setdefault(address, []).append(self._clock())
        return ok

    # --- sesiones ----------------------------------------------------------
    def open_session(self, via: str, user_agent: str = "") -> str:
        token = secrets.token_urlsafe(32)
        with self._sessions.begin() as session:
            session.add(WebSession(token_hash=_hash_token(token), via=via, user_agent=user_agent[:255],
                                   expires_at=utcnow() + timedelta(days=SESSION_DAYS)))
        return token

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self._sessions() as session:
            row = session.scalars(select(WebSession).where(WebSession.token_hash == _hash_token(token))).first()
            return row is not None and not row.revoked and as_utc(row.expires_at) > utcnow()

    def close_session(self, token: str) -> None:
        with self._sessions.begin() as session:
            session.execute(update(WebSession).where(WebSession.token_hash == _hash_token(token)).values(revoked=True))

    def revoke_all(self) -> int:
        with self._sessions.begin() as session:
            result = session.execute(update(WebSession).where(WebSession.revoked.is_(False)).values(revoked=True))
            return result.rowcount or 0
