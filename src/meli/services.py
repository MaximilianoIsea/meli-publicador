"""Construcción de dependencias (un único lugar donde se cablea todo)."""

from dataclasses import dataclass
from datetime import timedelta

import httpx
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from meli.config import Settings
from meli.db.session import init_db, make_engine, make_session_factory
from meli.meli_api.client import MeliClient, RateLimiter
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import OAuthClient
from meli.meli_api.tokens import TokenManager, TokenStore


@dataclass
class Services:
    settings: Settings
    engine: Engine
    sessions: sessionmaker[Session]
    http: httpx.Client
    store: TokenStore
    tokens: TokenManager
    meli: MeliClient

    def close(self) -> None:
        self.http.close()
        self.engine.dispose()


def build_services(settings: Settings, http: httpx.Client | None = None) -> Services:
    settings.require_oauth()
    engine = make_engine(settings.database_url)
    init_db(engine)
    sessions = make_session_factory(engine)
    http = http or httpx.Client(timeout=settings.http_timeout_seconds)
    store = TokenStore(sessions, TokenCipher(settings.token_encryption_key.get_secret_value()))
    tokens = TokenManager(
        store,
        OAuthClient(settings, http),
        use_pkce=settings.meli_use_pkce,
        refresh_margin=timedelta(seconds=settings.token_refresh_margin_seconds),
        state_ttl=timedelta(seconds=settings.oauth_state_ttl_seconds),
        lock_path=settings.token_lock_path,
    )
    meli = MeliClient(
        http,
        tokens,
        base_url=settings.meli_api_base_url,
        max_retries=settings.http_max_retries,
        backoff_base=settings.http_backoff_base_seconds,
        backoff_max=settings.http_backoff_max_seconds,
        rate_limiter=RateLimiter(settings.http_rate_limit_per_second),
    )
    return Services(settings, engine, sessions, http, store, tokens, meli)
