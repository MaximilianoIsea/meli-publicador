"""Reconocer si un producto nuevo corresponde a uno que ya existe (nota de la Fase 4).

Señales determinísticas, de la más segura a la menos:
- mismo producto del catálogo de ML (catalog_product_id);
- mismo código de barras (GTIN);
- fotos casi idénticas (hash perceptual a distancia <= 6 de 64 bits);
- misma marca y modelo normalizados.

No decide sola: devuelve los productos relacionados para que una persona elija entre
"más fotos del mismo artículo", "otra unidad nueva (sumar stock)" u "otra unidad usada".
"""

from dataclasses import dataclass
from pathlib import Path

from collections import defaultdict

from PIL import UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from meli.catalog.matcher import norm
from meli.db.models import CatalogIdentification, ImageFingerprint, Product, ProductImage, ProductStatus
from meli.agents.grouping import ExistingProduct
from meli.ingest.images import hamming, prepare_for_vision

NEAR_DUPLICATE_DISTANCE = 6
_IGNORED = (ProductStatus.DUPLICATE, ProductStatus.FOLDER_MISSING)


@dataclass
class Related:
    product_id: int
    folder: str
    signal: str


def _latest_identification(product: Product) -> CatalogIdentification | None:
    return product.identifications[-1] if product.identifications else None


def _dhashes_by_product(session: Session) -> dict[int, list[str]]:
    """Todos los hashes perceptuales de fotos usables, en una sola consulta."""
    rows = session.execute(
        select(ProductImage.product_id, ImageFingerprint.dhash)
        .join(ImageFingerprint, ImageFingerprint.sha256 == ProductImage.sha256)
        .where(ProductImage.usable.is_(True))
    )
    result: dict[int, list[str]] = defaultdict(list)
    for product_id, dhash in rows:
        result[product_id].append(dhash)
    return result


def find_related(session: Session, product: Product, ident: CatalogIdentification | None) -> list[Related]:
    own_gtin = ((ident.attributes or {}).get("GTIN") or {}).get("value") if ident else None
    own_catalog = ident.catalog_product_id if ident else None
    own_model = norm(f"{product.brand or ''}{product.model or ''}") if product.brand and product.model else None
    hashes = _dhashes_by_product(session)
    own_hashes = set(hashes.get(product.id, []))

    found: list[Related] = []
    others = session.scalars(
        select(Product)
        .where(Product.id != product.id, Product.status.not_in(_IGNORED))
        .options(selectinload(Product.identifications))
    )
    for other in others:
        other_ident = _latest_identification(other)
        signal = None
        if own_catalog and other_ident and other_ident.catalog_product_id == own_catalog:
            signal = "mismo producto del catálogo de Mercado Libre"
        elif own_gtin and other_ident and ((other_ident.attributes or {}).get("GTIN") or {}).get("value") == own_gtin:
            signal = "mismo código de barras"
        elif own_hashes and any(
            hamming(a, b) <= NEAR_DUPLICATE_DISTANCE for a in own_hashes for b in hashes.get(other.id, [])
        ):
            signal = "fotos casi idénticas"
        elif own_model and other.brand and other.model and norm(f"{other.brand}{other.model}") == own_model:
            signal = "misma marca y modelo"
        if signal:
            found.append(Related(other.id, other.folder_path, signal))
    return found


def related_review_reasons(related: list[Related]) -> list[str]:
    return [
        f"Posible mismo producto que #{r.product_id} ({r.folder}): {r.signal}. ¿Son más fotos del mismo "
        "artículo (sumalas a esa carpeta), otra unidad nueva (sumá 'cantidad' allá) u otra unidad usada "
        "(dejalo como producto aparte)?"
        for r in related
    ]


COVER_SIDE = 512  # alcanza para reconocer el artículo y abarata la llamada


def existing_products(session: Session, root: Path, limit: int = 12) -> list[ExistingProduct]:
    """Portada y descripción de los productos registrados más recientes, para el Grouping Agent.

    Una portada que ya no se puede abrir (borrada o dañada después del escaneo) se omite: nunca
    tiene que cortar el orden de fotos ni el resto de `process`.
    """
    products = session.scalars(
        select(Product).where(Product.status.not_in(_IGNORED)).order_by(Product.updated_at.desc()).limit(limit)
    )
    result = []
    for p in products:
        cover = next((img for img in p.images if img.usable), None)
        path = root / p.folder_path / cover.filename if cover else None
        if path is None or not path.exists():
            continue
        description = " ".join(x for x in (p.detected_product, p.brand, p.model) if x) or "sin analizar todavía"
        try:
            cover_image = prepare_for_vision(path, max_side=COVER_SIDE)
        except (UnidentifiedImageError, OSError, ValueError):
            continue
        result.append(ExistingProduct(p.id, p.folder_path, description, cover_image))
    return result
