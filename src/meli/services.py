"""Construcción de dependencias (un único lugar donde se cablea todo)."""

import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import anthropic
import httpx
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.condition import ConditionPolicy
from meli.agents.grouping import GroupingAgent
from meli.agents.research import ResearchAgent
from meli.agents.vision import VisionAgent
from meli.config import Settings
from meli.db.session import init_db, make_engine, make_session_factory
from meli.meli_api.client import MeliClient, RateLimiter
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import OAuthClient
from meli.meli_api.tokens import TokenManager, TokenStore
from meli.catalog.client import CatalogClient
from meli.ingest.organizer import PhotoOrganizer
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from meli.orchestrator.identification import ProductIdentifier
from meli.orchestrator.pricing import ProductPricer
from meli.pricing.exchange import MepRateProvider
from meli.pricing.fees import FeeCalculator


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
    engine, sessions = build_database(settings)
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


def build_database(settings: Settings) -> tuple[Engine, sessionmaker[Session]]:
    """Solo la base: escanear y analizar no requiere credenciales de Mercado Libre."""
    engine = make_engine(settings.database_url)
    init_db(engine)
    return engine, make_session_factory(engine)


def build_scanner(settings: Settings, sessions: sessionmaker[Session]) -> FolderScanner:
    return FolderScanner(
        sessions,
        settings.products_dir,
        settle_seconds=settings.ingest_settle_seconds,
        blur_threshold=settings.image_blur_threshold,
    )


def has_anthropic_credentials(settings: Settings) -> bool:
    """Misma resolución que el SDK: key en .env, variables de entorno o perfil de `ant auth login`."""
    if settings.anthropic_api_key.get_secret_value():
        return True
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    config_dir = Path(os.environ.get("ANTHROPIC_CONFIG_DIR", Path.home() / ".config" / "anthropic"))
    return config_dir.is_dir() and any(config_dir.iterdir())


def _anthropic_client(settings: Settings) -> anthropic.Anthropic:
    key = settings.anthropic_api_key.get_secret_value()
    # Sin key en .env, el SDK usa ANTHROPIC_API_KEY del entorno o el perfil de `ant auth login`
    return anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()


def build_organizer(settings: Settings, client: anthropic.Anthropic | None = None) -> PhotoOrganizer:
    agent = GroupingAgent(client or _anthropic_client(settings), model=settings.vision_model, effort=settings.vision_effort)
    return PhotoOrganizer(
        settings.products_dir,
        agent,
        settle_seconds=settings.ingest_settle_seconds,
        max_images=settings.grouping_max_images,
        min_confidence=settings.grouping_min_confidence,
        name_max_length=settings.folder_name_max_length,
    )


def build_refresher(settings: Settings, sessions: sessionmaker[Session]) -> ProductAnalyzer:
    """Analizador sin IA: solo recalcula el estado cuando cambia info.txt."""
    policy = ConditionPolicy(
        new_min_confidence=settings.condition_new_min_confidence,
        used_min_confidence=settings.condition_used_min_confidence,
    )
    return ProductAnalyzer(sessions, settings.products_dir, None, policy, max_images=settings.vision_max_images,
                           min_attribute_confidence=settings.min_attribute_confidence)


def build_analyzer(
    settings: Settings, sessions: sessionmaker[Session], client: anthropic.Anthropic | None = None
) -> ProductAnalyzer:
    client = client or _anthropic_client(settings)
    agent = VisionAgent(client, model=settings.vision_model, effort=settings.vision_effort)
    policy = ConditionPolicy(
        new_min_confidence=settings.condition_new_min_confidence,
        used_min_confidence=settings.condition_used_min_confidence,
    )
    return ProductAnalyzer(
        sessions,
        settings.products_dir,
        agent,
        policy,
        max_images=settings.vision_max_images,
        min_attribute_confidence=settings.min_attribute_confidence,
    )


def build_identifier(services: Services) -> ProductIdentifier:
    """Requiere la cuenta de Mercado Libre vinculada: la búsqueda en el catálogo usa el token."""
    return ProductIdentifier(
        services.sessions,
        CatalogClient(services.meli, services.settings.meli_site_id),
        min_attribute_confidence=services.settings.min_attribute_confidence,
    )


def build_pricer(services: Services, client: anthropic.Anthropic | None = None) -> ProductPricer:
    """Requiere la cuenta de ML (comisiones y precio del catálogo) y credenciales de Anthropic."""
    settings = services.settings
    agent = ResearchAgent(
        client or _anthropic_client(settings),
        model=settings.research_model or settings.vision_model,
        effort=settings.research_effort,
        max_searches=settings.research_max_searches,
    )
    fees = FeeCalculator(
        services.meli,
        settings.meli_site_id,
        listing_type=settings.pricing_listing_type,
        logistic_type=settings.pricing_logistic_type,
        shipping_mode=settings.pricing_shipping_mode,
    )
    return ProductPricer(
        services.sessions,
        agent,
        CatalogClient(services.meli, settings.meli_site_id),
        fees,
        MepRateProvider(services.http, settings.exchange_rate_url),
        min_sources=settings.pricing_min_sources,
        strategy=settings.pricing_strategy,
        shipping_cost=settings.pricing_shipping_cost_estimate,
        min_attribute_confidence=settings.min_attribute_confidence,
        research_cache_hours=settings.research_cache_hours,
    )
