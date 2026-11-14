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
    agent_lines, product_lines = [], []
    for line in text.splitlines():
        key = _normalize(line.split(":", 1)[0])
        if not key.startswith("costo"):
            agent_lines.append(line)
        if not key.startswith(("costo", "peso")):
            product_lines.append(line)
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
    # Lo que define al producto: costo y peso solo afectan el precio, no requieren volver a analizar
    result["product_text"] = "\n".join(product_lines).strip()
    return result


def notes_key(notes: dict) -> str:
    """Huella de lo declarado en info.txt, sin costo ni peso (esos solo cambian el precio)."""
    import hashlib

    return hashlib.sha256((notes.get("product_text") or "").encode()).hexdigest()


def pricing_inputs(notes: dict) -> dict:
    """Datos de info.txt que cambian el precio sin cambiar el producto."""
    return {"cost": notes.get("cost"), "weight_g": notes.get("weight_g")}


_THOUSANDS_WITH_DOTS = re.compile(r"\d{1,3}(\.\d{3})+")


def parse_number(text: str) -> float | None:
    """Número escrito a la argentina, sin ambigüedades peligrosas.

    - '250.000' / '1.500'  -> punto de miles (grupos de exactamente 3 dígitos).
    - '1500.50' / '1.5'    -> punto decimal (cualquier otro uso del punto).
    - '99999,50' / '1,2'   -> coma decimal.
    - '1.250.000,50'       -> puntos de miles y coma decimal.
    """
    text = text.strip()
    if not re.fullmatch(r"[\d.,]+", text) or not any(c.isdigit() for c in text):
        return None
    if "," in text:
        integer, _, decimals = text.rpartition(",")
        if "," in integer or not decimals.isdigit():
            return None
        if "." in integer and not _THOUSANDS_WITH_DOTS.fullmatch(integer):
            return None
        text = integer.replace(".", "") + "." + decimals
    elif _THOUSANDS_WITH_DOTS.fullmatch(text):
        text = text.replace(".", "")
    elif text.count(".") > 1:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_amount(value: str) -> float | None:
    amount = parse_number(value.replace("$", "").replace("ARS", "").replace(" ", ""))
    return amount if amount and amount > 0 else None


def _parse_weight(value: str) -> int | None:
    match = re.fullmatch(r"\s*([\d.,]+)\s*(kg|kgs|kilos?|g|gr|grs|gramos?)?\s*", value.lower())
    if not match:
        return None
    number = parse_number(match.group(1))
    if number is None:
        return None
    unit = match.group(2) or "g"
    grams = number * 1000 if unit.startswith("k") else number
    return round(grams) if grams >= 1 else None


def read_notes(folder: Path) -> dict:
    path = folder / NOTES_FILENAME
    if not path.exists():
        return {}
    return parse_notes(path.read_text(encoding="utf-8", errors="replace"))


def update_notes_file(folder: Path, values: dict[str, str]) -> None:
    """Escribe respuestas en info.txt: reemplaza la línea de cada clave o la agrega al final.

    Conserva todo lo demás (otras líneas, comentarios). Las claves se comparan sin mayúsculas ni tildes.
    """
    path = folder / NOTES_FILENAME
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    pending = {_normalize(k): (k, v) for k, v in values.items() if v}
    for i, line in enumerate(lines):
        if ":" in line and not line.lstrip().startswith("#"):
            key = _normalize(line.split(":", 1)[0])
            if key in pending:
                original, value = pending.pop(key)
                lines[i] = f"{original}: {value}"
    lines += [f"{k}: {v}" for k, v in pending.values()]
    path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
