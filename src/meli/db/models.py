"""Modelos de la base.

Fase 1: tokens OAuth y states pendientes.
Fase 2: productos (una carpeta = un producto), sus imágenes y los análisis de visión.
Fase 3: identificación contra el catálogo y la categoría de Mercado Libre.
Fase 4: investigación de precios, fuentes y recomendación de precio.

Migraciones livianas (db/session.py): las columnas nuevas tienen que ser nullable y se agregan
solas a las bases existentes.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class OAuthToken(Base):
    """Tokens del vendedor, cifrados con Fernet (TOKEN_ENCRYPTION_KEY)."""

    __tablename__ = "oauth_tokens"

    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    access_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    refresh_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    scope: Mapped[str] = mapped_column(String(255), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OAuthState(Base):
    """Autorización iniciada y todavía no completada (protección CSRF + PKCE)."""

    __tablename__ = "oauth_states"

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    code_verifier_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ProductStatus:
    """Estados del producto en el flujo. Strings simples para que se lean bien en la base."""

    PENDING_ANALYSIS = "pendiente_analisis"
    ANALYZED = "analizado"
    NEEDS_REVIEW = "requiere_revision"
    IDENTIFIED = "identificado"
    PRICED = "con_precio"
    ANALYSIS_ERROR = "error_analisis"
    NO_IMAGES = "sin_imagenes"
    DUPLICATE = "duplicado"
    FOLDER_MISSING = "carpeta_no_encontrada"
    MISSING_INFO = "falta_info"  # hay preguntas que bloquean la investigación de precios
    DRAFT = "borrador"  # publicación armada, esperando aprobación
    PUBLISHED = "publicado"
    REJECTED = "rechazado"


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    folder_path: Mapped[str] = mapped_column(String(1024), unique=True)
    # Hash de todas las fotos + info.txt: si cambia, el producto se vuelve a analizar
    fingerprint: Mapped[str] = mapped_column(String(64), default="")
    images_signature: Mapped[str] = mapped_column(String(64), default="", index=True)
    # Firma barata (nombre, tamaño, fecha) para no recalcular hashes en cada escaneo
    stat_signature: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(32), default=ProductStatus.PENDING_ANALYSIS, index=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True)

    seller_notes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # Huella de info.txt (sin costo ni peso): si cambia se recalcula sin volver a analizar las fotos
    notes_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Categoría de ML elegida por el vendedor (corrige al predictor); no cambia la investigación de precio
    category_override: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Resultado consolidado del último análisis
    detected_product: Mapped[str | None] = mapped_column(String(255), nullable=True)
    brand: Mapped[str | None] = mapped_column(String(255), nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    variant: Mapped[str | None] = mapped_column(String(255), nullable=True)
    condition: Mapped[str | None] = mapped_column(String(32), nullable=True)
    condition_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cosmetic_grade: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    review_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    images: Mapped[list["ProductImage"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="ProductImage.filename"
    )
    analyses: Mapped[list["VisionAnalysis"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="VisionAnalysis.id"
    )
    identifications: Mapped[list["CatalogIdentification"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="CatalogIdentification.id"
    )
    price_recommendations: Mapped[list["PriceRecommendation"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="PriceRecommendation.id"
    )
    listings: Mapped[list["Listing"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="Listing.id"
    )


class ProductImage(Base):
    __tablename__ = "product_images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    filename: Mapped[str] = mapped_column(String(512))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    format: Mapped[str | None] = mapped_column(String(16), nullable=True)
    sharpness: Mapped[float | None] = mapped_column(Float, nullable=True)
    issues: Mapped[list[str]] = mapped_column(JSON, default=list)
    usable: Mapped[bool] = mapped_column(default=True)
    barcode: Mapped[str | None] = mapped_column(String(14), nullable=True)  # leído localmente, gratis

    product: Mapped[Product] = relationship(back_populates="images")


class VisionAnalysis(Base):
    """Cada corrida del Vision Agent, con la respuesta completa para auditoría."""

    __tablename__ = "vision_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    condition_decision: Mapped[dict[str, Any]] = mapped_column(JSON)
    notes_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    product: Mapped[Product] = relationship(back_populates="analyses")


class CatalogIdentification(Base):
    """Resultado de confirmar el producto contra Mercado Libre (categoría, catálogo, requisitos)."""

    __tablename__ = "catalog_identifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    query: Mapped[str] = mapped_column(String(512))

    category_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    category_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    category_path: Mapped[list[str]] = mapped_column(JSON, default=list)
    domain_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    predictions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    match_level: Mapped[str] = mapped_column(String(32))  # exacto / probable / ambiguo / sin_coincidencia
    catalog_product_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    catalog_product_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    listing_strategy: Mapped[str | None] = mapped_column(String(64), nullable=True)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)

    attributes: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # id -> {name, value, source}
    missing_required: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    conditional_required: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    allowed_conditions: Mapped[list[str]] = mapped_column(JSON, default=list)
    max_title_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    review_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    notes_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    product: Mapped[Product] = relationship(back_populates="identifications")


class ImageFingerprint(Base):
    """Hash perceptual (dHash) de cada foto: detecta fotos casi idénticas entre productos."""

    __tablename__ = "image_fingerprints"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    dhash: Mapped[str] = mapped_column(String(16), index=True)


class PriceRecommendation(Base):
    """Resultado de la Fase 4: investigación, cálculo y precio recomendado."""

    __tablename__ = "price_recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    research_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)  # intensa / economica
    exchange_rate: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    specs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    steps: Mapped[list[str]] = mapped_column(JSON, default=list)
    strategies: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # nombre -> {price, fee, net}
    strategy: Mapped[str] = mapped_column(String(32))
    recommended_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence: Mapped[str | None] = mapped_column(String(16), nullable=True)  # alta / media / baja
    review_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Costo y peso de info.txt usados en el cálculo: si cambian, se recalcula el precio
    pricing_inputs: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Reuso de la investigación: mismo producto (identity_key) dentro de RESEARCH_CACHE_HOURS
    identity_key: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    research: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    research_reused: Mapped[bool | None] = mapped_column(nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    web_searches: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    product: Mapped[Product] = relationship(back_populates="price_recommendations")
    sources: Mapped[list["ResearchSource"]] = relationship(
        back_populates="recommendation", cascade="all, delete-orphan", order_by="ResearchSource.id"
    )


class ResearchSource(Base):
    """Cada precio encontrado, usado o descartado, con su motivo (tabla research_sources del pedido)."""

    __tablename__ = "research_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recommendation_id: Mapped[int] = mapped_column(ForeignKey("price_recommendations.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    source: Mapped[str] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    product_title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    condition: Mapped[str] = mapped_column(String(32))
    original_price: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8))
    exchange_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    converted_price_ars: Mapped[float | None] = mapped_column(Float, nullable=True)
    used: Mapped[bool] = mapped_column(default=False)
    discard_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    brand_store: Mapped[bool | None] = mapped_column(nullable=True)  # tienda oficial de la marca
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    recommendation: Mapped[PriceRecommendation] = relationship(back_populates="sources")


class ListingStatus:
    DRAFT = "borrador"
    PUBLISHING = "publicando"  # se envió a Mercado Libre: si se corta, se verifica por SKU antes de reintentar
    PUBLISHED = "publicado"
    REJECTED = "rechazado"


class Listing(Base):
    """Fase 5: la publicación armada, su aprobación y el resultado en Mercado Libre (tabla listings)."""

    __tablename__ = "listings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    notes_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recommendation_id: Mapped[int | None] = mapped_column(ForeignKey("price_recommendations.id"), nullable=True)
    identification_id: Mapped[int | None] = mapped_column(ForeignKey("catalog_identifications.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default=ListingStatus.DRAFT, index=True)
    # Textos: el nombre (family_name en User Products, title en el modelo anterior) y la descripción
    name: Mapped[str] = mapped_column(String(255))
    name_options: Mapped[list[str]] = mapped_column(JSON, default=list)
    description: Mapped[str] = mapped_column(Text, default="")
    # Parte redactada por la IA; el estado y los defectos se agregan por código en cada preparación
    ai_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # auditoría
    texts_key: Mapped[str | None] = mapped_column(String(64), nullable=True)  # datos usados: si no cambian, se reusan
    edited: Mapped[list[str]] = mapped_column(JSON, default=list)  # campos que cambió el vendedor
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    listing_type_id: Mapped[str] = mapped_column(String(32))
    sku: Mapped[str] = mapped_column(String(64), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    blocking: Mapped[list[str]] = mapped_column(JSON, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    validation: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)  # causas de /items/validate
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quality: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # estimación antes de publicar
    fees: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # tipo de publicación -> comisión y neto
    picture_ids: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)  # sha256 de la foto -> id en ML
    item_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    user_product_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    permalink: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    item_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description_uploaded: Mapped[bool] = mapped_column(default=False)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    product: Mapped[Product] = relationship(back_populates="listings")
    price_history: Mapped[list["PriceHistory"]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", order_by="PriceHistory.id"
    )
    events: Mapped[list["ListingEvent"]] = relationship(
        back_populates="listing", cascade="all, delete-orphan", order_by="ListingEvent.id"
    )


class ListingEvent(Base):
    """Auditoría: qué se preparó, editó, aprobó, rechazó o publicó, cuándo y desde dónde."""

    __tablename__ = "listing_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"), index=True)
    action: Mapped[str] = mapped_column(String(32))  # preparado / editado / aprobado / rechazado / publicado / error
    origin: Mapped[str] = mapped_column(String(16), default="terminal")  # terminal / web / automatico
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    listing: Mapped[Listing] = relationship(back_populates="events")


class PriceHistory(Base):
    """Cada precio con el que estuvo publicado un ítem (tabla price_history del pedido)."""

    __tablename__ = "price_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    item_id: Mapped[str] = mapped_column(String(32))
    price: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="ARS")
    reason: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    listing: Mapped[Listing] = relationship(back_populates="price_history")


class DriveToken(Base):
    """Refresh token de Google Drive, cifrado como los de Mercado Libre (una sola fila)."""

    __tablename__ = "drive_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    refresh_token_enc: Mapped[bytes] = mapped_column(LargeBinary)
    scope: Mapped[str] = mapped_column(String(512))
    connected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JobStatus:
    PENDING = "pendiente"
    RUNNING = "corriendo"
    DONE = "lista"
    ERROR = "error"
    INTERRUPTED = "interrumpida"  # se cortó el servidor: no se relanza sola (puede ser paga)


class Job(Base):
    """Tarea larga lanzada desde la web (analizar, investigar, preparar, procesar, Drive)."""

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default=JobStatus.PENDING, index=True)
    estimate_usd: Mapped[float] = mapped_column(Float, default=0.0)
    progress: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[list[str]] = mapped_column(JSON, default=list)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # resultado estructurado (ej. plan de orden)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WebSession(Base):
    """Sesión del panel web (30 días). Se guarda solo el hash del token: la cookie no se puede reconstruir."""

    __tablename__ = "web_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    via: Mapped[str] = mapped_column(String(16))  # link / pin
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(default=False)


class WebSetting(Base):
    """Ajustes del panel web (por ahora, el hash del PIN)."""

    __tablename__ = "web_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


# --- Fase 6: monitoreo ---------------------------------------------------------
class MonitoredItem(Base):
    """Publicación que se monitorea: las creadas por el sistema y las que ya tenías en la cuenta (adoptadas)."""

    __tablename__ = "monitored_items"

    item_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id"), nullable=True)  # None = adoptada
    title: Mapped[str] = mapped_column(String(255), default="")
    permalink: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    active: Mapped[bool] = mapped_column(default=True)  # se deja de monitorear al cerrarse
    # Límites de precio: nada (ni el ajuste automático) los cruza sin tu aprobación
    price_floor: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_ceiling: Mapped[float | None] = mapped_column(Float, nullable=True)
    quality_estimate: Mapped[int | None] = mapped_column(Integer, nullable=True)  # estimación de la Fase 5
    visits_daily: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)  # "2026-11-28" -> visitas
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ItemSnapshot(Base):
    """Foto del estado de una publicación en cada revisión (serie de tiempo)."""

    __tablename__ = "item_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("monitored_items.item_id"), index=True)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(32))
    sub_status: Mapped[list[str]] = mapped_column(JSON, default=list)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)  # precio de venta (/sale_price)
    regular_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # con promoción: el precio tachado
    available_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sold_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visits_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visits_30d: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reference_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # referencia de precios de ML
    reference_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    price_to_win: Mapped[float | None] = mapped_column(Float, nullable=True)  # competencia en catálogo
    automation: Mapped[bool] = mapped_column(default=False)  # automatización de precios de ML activa
    unanswered_questions: Mapped[int] = mapped_column(Integer, default=0)


class MonitorAlert(Base):
    __tablename__ = "monitor_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("monitored_items.item_id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # estado / sin_stock / venta / pregunta / mercado / calidad / visitas
    severity: Mapped[str] = mapped_column(String(16))  # urgente / aviso / info
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    seen: Mapped[bool] = mapped_column(default=False)


class ProposalStatus:
    PENDING = "pendiente"
    APPLIED = "aplicada"
    REJECTED = "rechazada"
    EXPIRED = "vencida"  # la reemplazó otra más nueva o cambió el precio
    ERROR = "error"


class PriceProposal(Base):
    """Cambio de precio propuesto por el monitor. Se aplica con tu aprobación (o solo, dentro de límites,
    si PRICE_AUTO_UPDATE=true)."""

    __tablename__ = "price_proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[str] = mapped_column(ForeignKey("monitored_items.item_id"), index=True)
    current_price: Mapped[float] = mapped_column(Float)
    proposed_price: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(64))
    within_limits: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(String(16), default=ProposalStatus.PENDING, index=True)
    decided_by: Mapped[str | None] = mapped_column(String(16), nullable=True)  # terminal / web / automatico
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Notification(Base):
    """Novedades de la detección automática (Fase 7): fotos sueltas, productos nuevos, listos para analizar."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(255), unique=True)  # evita repetir el mismo aviso
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(255), nullable=True)
    product_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    seen: Mapped[bool] = mapped_column(default=False)


class QuestionDraft(Base):
    """Respuesta sugerida por la IA a una pregunta de un comprador (la envía siempre el vendedor)."""

    __tablename__ = "question_drafts"

    question_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    item_id: Mapped[str] = mapped_column(String(32), index=True)
    question: Mapped[str] = mapped_column(Text)
    draft: Mapped[str] = mapped_column(Text)
    answerable: Mapped[bool] = mapped_column(default=True)
    missing: Mapped[str | None] = mapped_column(Text, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="borrador")  # borrador / enviada
    sent_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
