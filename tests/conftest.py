from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from meli.config import Settings
from meli.db.session import init_db, make_engine, make_session_factory
from meli.meli_api.client import MeliClient
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import OAuthClient, TokenSet
from meli.meli_api.tokens import TokenManager, TokenStore

API = "https://api.mercadolibre.com"


class FakeClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        meli_client_id="123456",
        meli_client_secret="super-secret",
        meli_redirect_uri="https://example.com/callback",
        meli_use_pkce=True,
        token_encryption_key=TokenCipher.generate_key(),
        database_url=f"sqlite:///{tmp_path}/test.db",
    )


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 10, 8, 12, 0, tzinfo=UTC))


@pytest.fixture
def store(settings) -> TokenStore:
    engine = make_engine(settings.database_url)
    init_db(engine)
    return TokenStore(make_session_factory(engine), TokenCipher(settings.token_encryption_key.get_secret_value()))


@pytest.fixture
def mock_api():
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield router


@pytest.fixture
def http(mock_api):
    with httpx.Client() as client:
        yield client


@pytest.fixture
def tokens(settings, store, http, clock, tmp_path) -> TokenManager:
    return TokenManager(
        store,
        OAuthClient(settings, http),
        use_pkce=True,
        refresh_margin=timedelta(minutes=5),
        state_ttl=timedelta(minutes=10),
        clock=clock,
        lock_path=tmp_path / "token.lock",
    )


@pytest.fixture
def linked(store, clock) -> TokenSet:
    """Cuenta ya vinculada con un access token vigente."""
    tokens = TokenSet(
        access_token="APP_USR-old-access",
        refresh_token="TG-old-refresh",
        expires_at=clock.now + timedelta(hours=6),
        user_id=999,
        scope="offline_access read write",
    )
    store.save(tokens)
    return tokens


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def client(http, tokens, sleeps) -> MeliClient:
    return MeliClient(http, tokens, base_url=API, max_retries=3, sleep=sleeps.append)


def token_response(access: str, refresh: str, user_id: int = 999) -> dict:
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_in": 21600,
        "scope": "offline_access read write",
        "user_id": user_id,
        "refresh_token": refresh,
    }
