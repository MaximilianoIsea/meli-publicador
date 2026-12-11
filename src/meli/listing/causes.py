"""Mensajes de validación de Mercado Libre en castellano y con lo que hay que hacer.

La respuesta original se guarda completa en `listing.validation`; esto es solo lo que ve el vendedor.
Lo que no se reconoce se muestra tal cual, con el prefijo "Mercado Libre:".
"""

import re

_REQUIRED = re.compile(r"The attributes? \[([A-Z0-9_,\s]+)\] (?:are|is) required", re.IGNORECASE)
_KNOWN_NAMES = {"MODEL": "Modelo", "BRAND": "Marca", "GTIN": "Código universal (código de barras)",
                "ITEM_CONDITION": "Condición del ítem", "SELLER_SKU": "SKU"}


def explain_cause(message: str, attribute_names: dict[str, str] | None = None) -> str:
    names = {**_KNOWN_NAMES, **(attribute_names or {})}
    text = (message or "").strip()
    required = _REQUIRED.search(text)
    if required:
        ids = [i.strip() for i in required.group(1).split(",") if i.strip()]
        listed = ", ".join(names.get(i, i) for i in ids)
        what = "el dato" if len(ids) == 1 else "los datos"
        return f"Falta {what} {listed}, que la categoría exige para publicar. Completalo en el producto (Lo que falta)."
    lowered = text.lower()
    if "free shipping" in lowered and "exceed" in lowered:
        return ("Con envío gratis, el costo del envío supera lo que cobrás por la venta: subí el precio o revisá "
                "el envío antes de publicar.")
    return f"Mercado Libre: {text}"
