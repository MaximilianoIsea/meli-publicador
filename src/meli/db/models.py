"""Modelos de la base.

Fase 1: tokens OAuth y states pendientes.
Fase 2: productos (una carpeta = un producto), sus imágenes y los análisis de visión.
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
    ANALYSIS_ERROR = "error_analisis"
    NO_IMAGES = "sin_imagenes"
    DUPLICATE = "duplicado"
    FOLDER_MISSING = "carpeta_no_encontrada"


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
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    product: Mapped[Product] = relationship(back_populates="analyses")
