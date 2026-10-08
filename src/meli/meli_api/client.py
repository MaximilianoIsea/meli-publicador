"""Cliente HTTP para api.mercadolibre.com.

- Rate limiting (token bucket).
- Reintentos con backoff exponencial + jitter ante 429, 5xx y errores de red.
- Los POST solo se reintentan si es seguro (el request no llegó o fue rechazado
  con 429). Ante un 5xx o un timeout en un POST no se reintenta: el ítem podría
  haberse creado y un reintento duplicaría la publicación.
- Ante un 401 renueva el token una sola vez y repite el request.
- Los errores se convierten en MeliAPIError con el motivo exacto de ML.
"""

import logging
import random
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

from meli.errors import MeliAPIError
from meli.meli_api.tokens import TokenManager

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
IDEMPOTENT_METHODS = {"GET", "HEAD", "PUT", "DELETE", "OPTIONS"}


class RateLimiter:
    """Token bucket: permite `rate` requests por segundo con ráfagas de hasta `burst`."""

    def __init__(
        self,
        rate: float,
        burst: int | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._rate = rate
        self._capacity = float(burst or max(1, int(rate)))
        self._tokens = self._capacity
        self._clock = clock
        self._sleep = sleep
        self._last = clock()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        if self._rate <= 0:
            return
        with self._lock:
            now = self._clock()
            self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
            self._last = now
            if self._tokens < 1:
                wait = (1 - self._tokens) / self._rate
                self._sleep(wait)
                self._last = self._clock()
                self._tokens = 0
            else:
                self._tokens -= 1


class MeliClient:
    def __init__(
        self,
        http: httpx.Client,
        tokens: TokenManager,
        *,
        base_url: str,
        max_retries: int = 4,
        backoff_base: float = 0.5,
        backoff_max: float = 30.0,
        rate_limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http = http
        self._tokens = tokens
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._limiter = rate_limiter
        self._sleep = sleep

    # --- atajos ---------------------------------------------------------
    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Any:
        return self.request("PUT", path, **kwargs)

    def get_me(self) -> dict:
        return self.get("/users/me")

    # --- núcleo ---------------------------------------------------------
    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json: Any = None,
        files: Any = None,
        auth: bool = True,
        retry_unsafe: bool = False,
    ) -> Any:
        """Ejecuta un request y devuelve el JSON de la respuesta.

        `retry_unsafe=True` permite reintentar un POST ante 5xx/timeout; usarlo
        solo para operaciones idempotentes (p. ej. /items/validate).
        """
        method = method.upper()
        safe_to_retry = method in IDEMPOTENT_METHODS or retry_unsafe
        refreshed = False
        attempt = 0

        while True:
            attempt += 1
            headers = {"accept": "application/json"}
            access_token = None
            if auth:
                access_token = self._tokens.get_access_token()
                headers["Authorization"] = f"Bearer {access_token}"
            if self._limiter:
                self._limiter.acquire()

            started = time.monotonic()
            try:
                resp = self._http.request(
                    method, self._base_url + path, params=params, json=json, files=files, headers=headers
                )
            except httpx.TransportError as exc:
                # ConnectError: el request nunca llegó al servidor, siempre es seguro reintentar
                retryable = safe_to_retry or isinstance(exc, httpx.ConnectError)
                log.warning(
                    "meli_request_transport_error",
                    extra={"method": method, "path": path, "attempt": attempt, "error": type(exc).__name__},
                )
                if retryable and attempt <= self._max_retries:
                    self._sleep(self._backoff(attempt))
                    continue
                raise MeliAPIError(method, path, 0, "transport_error", type(exc).__name__) from exc

            elapsed_ms = round((time.monotonic() - started) * 1000)
            log.info(
                "meli_request",
                extra={
                    "method": method,
                    "path": path,
                    "status": resp.status_code,
                    "attempt": attempt,
                    "elapsed_ms": elapsed_ms,
                },
            )

            if resp.status_code == 401 and auth and not refreshed:
                refreshed = True
                self._tokens.force_refresh(stale_access_token=access_token)
                continue

            if resp.status_code in RETRYABLE_STATUS and attempt <= self._max_retries:
                # 429 = rechazado por rate limit, el request no se procesó
                if resp.status_code == 429 or safe_to_retry:
                    self._sleep(self._retry_delay(resp, attempt))
                    continue

            if resp.is_success:
                return resp.json() if resp.content else None

            raise self._to_error(method, path, resp)

    def _backoff(self, attempt: int) -> float:
        delay = min(self._backoff_max, self._backoff_base * 2 ** (attempt - 1))
        return delay * random.uniform(0.5, 1.0)

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(self._backoff_max, float(retry_after))
            except ValueError:
                pass
        return self._backoff(attempt)

    @staticmethod
    def _to_error(method: str, path: str, resp: httpx.Response) -> MeliAPIError:
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        return MeliAPIError(
            method,
            path,
            resp.status_code,
            error=body.get("error") or body.get("code"),
            message=body.get("message") or resp.text[:500],
            cause=body.get("cause"),
        )
