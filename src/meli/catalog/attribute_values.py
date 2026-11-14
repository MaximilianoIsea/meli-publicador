"""Validación de valores de atributos que vienen de fuentes externas (búsqueda web).

Un valor solo se acepta si encaja con lo que la categoría de Mercado Libre espera:
- con opciones (lista, sí/no): tiene que coincidir con una opción (se devuelve la opción oficial);
- con unidad (number_unit): tiene que tener un número; si no trae unidad se usa la de la categoría;
- texto libre: se recorta y se limita a 255 caracteres.
"""

import re
import unicodedata

_YES = {"si", "yes", "true", "verdadero"}
_NO = {"no", "false", "falso"}
_NUMBER = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([a-zA-Záéíóú\"']*)\s*$")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def normalize_value(entry: dict, value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    value = str(value).strip()
    options = entry.get("values") or entry.get("options") or []
    if entry.get("value_type") == "boolean":
        if _norm(value) in _YES:
            return next((o for o in options if _norm(o) == "si"), "Sí")
        if _norm(value) in _NO:
            return next((o for o in options if _norm(o) == "no"), "No")
        return None
    if entry.get("value_type") == "list" and entry.get("values"):
        return next((o for o in entry["values"] if _norm(o) == _norm(value)), None)
    if entry.get("value_type") == "number_unit":
        match = _NUMBER.match(value)
        if not match:
            return None
        number, unit = match.group(1).replace(",", "."), match.group(2) or entry.get("unit") or ""
        return f"{number} {unit}".strip()
    if entry.get("value_type") == "number":
        match = _NUMBER.match(value)
        return match.group(1).replace(",", ".") if match and not match.group(2) else None
    return value[:255]
