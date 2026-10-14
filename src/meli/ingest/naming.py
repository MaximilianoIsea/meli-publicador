"""Nombres de carpeta cortos y legibles a partir de marca, modelo o tipo de producto."""

import re
import unicodedata

DEFAULT_MAX_LENGTH = 40


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^a-z0-9-]+", "_", text)
    return re.sub(r"_+", "_", text).strip("_-")


def _truncate(slug: str, max_length: int) -> str:
    if len(slug) <= max_length:
        return slug
    cut = slug[:max_length]
    if slug[max_length] in "_-":
        return cut.strip("_-")  # el corte ya cae entre dos palabras
    # Cortar en el último separador para no dejar palabras a medias
    boundary = cut.rfind("_")
    return (cut[:boundary] if boundary >= max_length // 2 else cut).strip("_-")


def folder_name(
    brand: str | None,
    model: str | None,
    product_type: str | None,
    taken: set[str],
    max_length: int = DEFAULT_MAX_LENGTH,
) -> str:
    """Ej.: ('Sony', 'WH-1000XM5', ...) -> 'sony_wh-1000xm5'.

    Sin marca ni modelo usa el tipo de producto. Si el nombre ya existe agrega _2, _3...
    """
    brand_slug = slugify(brand or "")
    model_slug = slugify(model or "")
    has_brand_and_model = bool(brand_slug and model_slug)
    if has_brand_and_model and model_slug.startswith(brand_slug):
        brand_slug = ""  # evita 'apple_apple_iphone_13'
    parts = [p for p in (brand_slug, model_slug) if p]
    if not has_brand_and_model and product_type:
        parts.insert(0, slugify(product_type))  # 'auriculares_sony' o solo 'auriculares'
    base = _truncate("_".join(p for p in parts if p) or "producto", max_length)

    candidate, n = base, 2
    while candidate in taken:
        suffix = f"_{n}"
        candidate = _truncate(base, max_length - len(suffix)) + suffix
        n += 1
    return candidate
