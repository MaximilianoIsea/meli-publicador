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

    # Fase 2: ingesta de carpetas y análisis por visión
    anthropic_api_key: SecretStr = SecretStr("")
    vision_model: str = "claude-opus-5-5"
    vision_effort: str = "high"
    vision_max_images: int = 10
    ingest_settle_seconds: int = 10
    image_blur_threshold: float = 30.0
    min_attribute_confidence: float = 0.7
    condition_new_min_confidence: float = 0.85
    condition_used_min_confidence: float = 0.6
    # Ordenar fotos sueltas en subcarpetas por producto
    grouping_max_images: int = 80
    grouping_min_confidence: float = 0.6
    folder_name_max_length: int = 40

    # Fase 4: investigación de precios y pricing
    research_model: str = ""  # vacío = el mismo de VISION_MODEL; ej. claude-sonnet-5-5 cuesta la mitad
    research_effort: str = "medium"  # menos esfuerzo = menos búsquedas y tokens
    research_max_searches: int = 5
    research_cache_hours: int = 72  # reusar la investigación del mismo producto sin volver a pagarla
    exchange_rate_url: str = "https://dolarapi.com/v1/dolares/bolsa"  # dólar MEP
    pricing_min_sources: int = 2
    pricing_listing_type: str = "gold_special"  # clásica; gold_pro = premium
    pricing_logistic_type: str = "drop_off"
    pricing_shipping_mode: str = "me2"
    pricing_shipping_cost_estimate: float = 0.0  # ARS a cargo del vendedor, si se conoce
    pricing_strategy: str = "equilibrado"  # rapido / equilibrado / maximo
    pricing_import_margin_pct: float = 30.0  # internacionales: ganancia sobre el precio oficial de la marca
    pricing_import_factor: float = 1.0  # ajuste de referencias solo del exterior; 1.0 = sin ajuste
    research_skip_with_buy_box: bool = True  # coincidencia exacta + precio ganador de ML: sin búsqueda web
    research_mode: str = "intensa"  # modo por defecto: intensa / economica (se elige en cada investigación)
    research_economic_model: str = "claude-sonnet-5-5"  # modo económico: modelo más barato y búsqueda web
    research_economic_searches: int = 2
    research_local_retry: bool = True  # sin precios de Argentina: una vuelta corta solo con tiendas locales

    # Fase 5: fotos desde Google Drive (opcional)
    google_client_id: str = ""  # cliente OAuth de tipo "App de escritorio" en Google Cloud
    google_client_secret: SecretStr = SecretStr("")  # opcional: las apps de escritorio son clientes públicos
    drive_folder_id: str = ""
    drive_manifest_path: Path = Path("data/drive_manifest.json")
    drive_settle_seconds: float = 30.0  # un archivo modificado hace menos se baja en la próxima sincronización

    # Fase 5: publicación
    listing_model: str = ""  # vacío = el mismo modelo que la visión
    listing_effort: str = "low"  # redactar nombre y descripción es barato
    listing_warranty_type: str = "Sin garantía"  # valores de /categories/{id}/sale_terms
    listing_warranty_time: str = ""  # ej. "30 días"; obligatorio (90 días o más) para reacondicionados
    listing_local_pick_up: bool = False
    listing_sku_prefix: str = "MELIPUB"  # SKU = prefijo-número de producto: evita publicar dos veces
    ai_daily_budget_usd: float = 3.0  # tope diario de gasto de IA; superarlo pide confirmación extra (0 = sin tope)
    # Fase 7: detección automática de fotos y carpetas nuevas
    detect_interval_minutes: int = 5  # cada cuánto busca novedades `meli serve` (0 = solo a mano); es gratis
    auto_analyze: bool = False  # analizar con IA lo nuevo sin preguntar (dentro del tope diario)
    auto_research: bool = False  # investigar el precio cuando no falta información (dentro del tope diario)
    auto_prepare: bool = False  # armar la publicación cuando hay precio (dentro del tope diario)

    # Fase 6: monitoreo
    monitor_interval_minutes: int = 60  # cada cuánto revisa `meli serve` (0 = solo a mano)
    monitor_market_alert_pct: float = 10.0  # alerta si la referencia del mercado se aleja más que esto
    monitor_price_band_pct: float = 15.0  # límites por defecto: ± este % del precio al empezar a monitorear
    # Ajuste automático máximo por vez (solo con PRICE_AUTO_UPDATE): mayor que la alerta, que salta desde el 10 %
    monitor_max_auto_change_pct: float = 20.0
    monitor_no_visits_days: int = 14  # aviso si una publicación de más de N días no tuvo visitas en 30 días
    # Respuestas sugeridas a preguntas de compradores (siempre las envía el vendedor)
    answer_model: str = ""  # vacío = el mismo modelo que la visión
    answer_effort: str = "low"
    auto_suggest_answers: bool = False  # sugerir al llegar preguntas nuevas (dentro del tope diario)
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
