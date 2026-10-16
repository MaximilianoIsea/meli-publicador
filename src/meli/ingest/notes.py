"""Lectura del archivo opcional `info.txt` dentro de la carpeta de cada producto.

Formato libre, una línea por dato:

    estado: usado
    cantidad: 1
    costo: 250000        (opcional: lo que te costó, para calcular tu margen)
    peso: 800 g          (opcional: peso con embalaje; ML lo usa para el cargo fijo)
    notas: tiene un rayón chico en la tapa, incluye cargador original

Las claves conocidas se normalizan; cualquier otra línea se pasa como contexto al agente.
"""

import re
import unicodedata
from pathlib import Path

NOTES_FILENAME = "info.txt"

_CONDITION_ALIASES = {
    "nuevo": "new",
    "nueva": "new",
    "new": "new",
    "sellado": "new",
    "caja abierta": "open_box",
    "open box": "open_box",
    "open_box": "open_box",
    "usado": "used",
    "usada": "used",
    "used": "used",
    "reacondicionado": "refurbished",
    "reacondicionada": "refurbished",
    "refurbished": "refurbished",
}


class NotesError(ValueError):
    pass


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def parse_notes(text: str) -> dict:
    """Devuelve {'condition': ..., 'quantity': ..., 'extra': {...}, 'raw': texto}."""
    result: dict = {"raw": text.strip(), "extra": {}}
    agent_lines = []
    for line in text.splitlines():
        if not _normalize(line.split(":", 1)[0]).startswith("costo"):
            agent_lines.append(line)
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        norm_key = _normalize(key)
        if not value:
            continue
        if norm_key in ("estado", "condicion", "condition"):
            condition = _CONDITION_ALIASES.get(_normalize(value))
            if condition is None:
                raise NotesError(f"Estado '{value}' no reconocido en {NOTES_FILENAME}. Usá: nuevo, caja abierta, usado o reacondicionado.")
            result["condition"] = condition
        elif norm_key in ("costo", "costo unitario"):
            amount = _parse_amount(value)
            if amount is None:
                raise NotesError(f"Costo '{value}' inválido en {NOTES_FILENAME}: escribí solo el número, ej. 250000.")
            result["cost"] = amount
        elif norm_key in ("peso", "peso con embalaje"):
            grams = _parse_weight(value)
            if grams is None:
                raise NotesError(f"Peso '{value}' inválido en {NOTES_FILENAME}: usá por ejemplo '800 g' o '1,2 kg'.")
            result["weight_g"] = grams
        elif norm_key in ("cantidad", "stock"):
            if not value.isdigit() or int(value) < 1:
                raise NotesError(f"Cantidad '{value}' inválida en {NOTES_FILENAME}: tiene que ser un número entero mayor a 0.")
            result["quantity"] = int(value)
        else:
            result["extra"][key] = value
    # Lo que ven los agentes de IA: todo menos el costo, que es dato privado del vendedor
    result["agent_text"] = "\n".join(agent_lines).strip()
    return result


def _parse_amount(value: str) -> float | None:
    """'250.000', '$ 250000', '250000,50' -> número. Punto = miles; coma = decimales (formato argentino)."""
    cleaned = value.replace("$", "").replace("ARS", "").strip().replace(".", "").replace(",", ".")
    try:
        amount = float(cleaned)
    except ValueError:
        return None
    return amount if amount > 0 else None


def _parse_weight(value: str) -> int | None:
    match = re.fullmatch(r"\s*([\d.,]+)\s*(kg|kgs|kilos?|g|gr|grs|gramos?)?\s*", value.lower())
    if not match:
        return None
    try:
        number = float(match.group(1).replace(",", "."))
    except ValueError:
        return None
    unit = match.group(2) or "g"
    grams = number * 1000 if unit.startswith("k") else number
    return round(grams) if grams > 0 else None


def read_notes(folder: Path) -> dict:
    path = folder / NOTES_FILENAME
    if not path.exists():
        return {}
    return parse_notes(path.read_text(encoding="utf-8", errors="replace"))
