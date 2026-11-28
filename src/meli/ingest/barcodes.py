"""Lectura local (gratis) del código de barras en las fotos, antes de usar la IA (decisión del 2026-11-28).

Con el código el producto se busca por identificador en el catálogo de Mercado Libre. Si hay
coincidencia exacta con precio ganador, la investigación web no hace falta (es lo que más cuesta).
Solo se aceptan códigos de producto (EAN-13, EAN-8, UPC-A, UPC-E) con dígito verificador válido.
"""

import logging

from PIL import Image

try:
    import zxingcpp
except ImportError:  # pragma: no cover - la dependencia está en pyproject; sin ella no se lee nada
    zxingcpp = None

log = logging.getLogger(__name__)
MAX_SIDE = 2000  # suficiente para leer un código; más grande solo es más lento


def gtin_valid(code: str) -> bool:
    if not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in code]
    body, check = digits[:-1], digits[-1]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def read_gtin(img: Image.Image) -> str | None:
    if zxingcpp is None:
        return None
    gray = img.convert("L")
    gray.thumbnail((MAX_SIDE, MAX_SIDE))
    try:
        found = zxingcpp.read_barcodes(gray, formats=zxingcpp.BarcodeFormat.EANUPC)
    except Exception:  # una foto rara nunca corta el escaneo
        log.info("barcode_read_failed")
        return None
    for barcode in found:
        text = (barcode.text or "").strip()
        if gtin_valid(text):
            return text
    return None
