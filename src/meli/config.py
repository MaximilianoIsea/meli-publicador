"""Configuración leída desde variables de entorno (o un archivo .env)."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from meli.errors import ConfigError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    meli_client_id: str = ""
    meli_client_secret: SecretStr = SecretStr("")
    meli_redirect_uri: str = ""
    meli_use_pkce: bool = False
    meli_site_id: str = "MLA"
    meli_auth_base_url: str = "https://auth.mercadolibre.com.ar"
    meli_api_base_url: str = "https://api.mercadolibre.com"

    token_encryption_key: SecretStr = SecretStr("")
    database_url: str = "sqlite:///data/meli.db"
    products_dir: Path = Path("productos")

    http_timeout_seconds: float = 20.0
    http_max_retries: int = 4
    http_backoff_base_seconds: float = 0.5
    http_backoff_max_seconds: float = 30.0
    http_rate_limit_per_second: float = 5.0
    token_refresh_margin_seconds: int = 300
    oauth_state_ttl_seconds: int = 600
    token_lock_path: Path = Path("data/meli.token.lock")

    auto_publish: bool = False
    price_auto_update: bool = False
    log_level: str = "INFO"

    def require_oauth(self) -> None:
        """Falla con un mensaje claro si faltan credenciales para operar con ML."""
        missing = [
            name
            for name, value in (
                ("MELI_CLIENT_ID", self.meli_client_id),
                ("MELI_CLIENT_SECRET", self.meli_client_secret.get_secret_value()),
                ("MELI_REDIRECT_URI", self.meli_redirect_uri),
                ("TOKEN_ENCRYPTION_KEY", self.token_encryption_key.get_secret_value()),
            )
            if not value
        ]
        if missing:
            raise ConfigError(f"Faltan variables de entorno: {', '.join(missing)}")


@lru_cache
def get_settings() -> Settings:
    return Settings()
