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
    exchange_rate: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    specs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    steps: Mapped[list[str]] = mapped_column(JSON, default=list)
    strategies: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # nombre -> {price, fee, net}
    strategy: Mapped[str] = mapped_column(String(32))
    recommended_price: Mapped[float | None] = mapped_column(Float, nullable=True)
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
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    recommendation: Mapped[PriceRecommendation] = relationship(back_populates="sources")
