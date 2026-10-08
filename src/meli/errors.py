"""Jerarquía de errores del proyecto."""

from typing import Any


class MeliError(Exception):
    """Base de todos los errores propios."""


class ConfigError(MeliError):
    pass


class OAuthError(MeliError):
    def __init__(self, message: str, status_code: int | None = None, error: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.error = error


class InvalidGrantError(OAuthError):
    """El code o refresh_token ya no existe (vencido, usado o revocado)."""


class InvalidStateError(OAuthError):
    """El parámetro state del callback es desconocido o venció."""


class ReauthorizationRequired(MeliError):
    """No hay tokens válidos: hay que volver a correr `meli auth login`."""


class MeliAPIError(MeliError):
    """Error devuelto por la API de Mercado Libre, con el motivo exacto."""

    def __init__(
        self,
        method: str,
        path: str,
        status_code: int,
        error: str | None = None,
        message: str | None = None,
        cause: Any = None,
    ):
        self.method = method
        self.path = path
        self.status_code = status_code
        self.error = error
        self.message = message
        self.cause = cause
        super().__init__(f"{method} {path} -> {status_code} {error or ''}: {message or ''}".strip())

    @property
    def retryable(self) -> bool:
        return self.status_code == 429 or self.status_code >= 500

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "path": self.path,
            "status_code": self.status_code,
            "error": self.error,
            "message": self.message,
            "cause": self.cause,
        }
