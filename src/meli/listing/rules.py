"""Reglas de Mercado Libre para el nombre y la descripción, aplicadas por código (la IA sugiere, el código decide).

Fuente: documentación oficial "Publicar productos" (título) y "Descripción de productos":
- el nombre sigue Producto + Marca + Modelo + especificaciones, sin signos de puntuación ni símbolos;
- no menciona estado (nuevo, usado...), envío, cuotas, stock ni promociones;
- el largo máximo es `max_title_length` de la categoría;
- la descripción es texto plano: sin HTML, emojis ni formato; solo saltos de línea.
"""

import re
import unicodedata

DESCRIPTION_MAX_LENGTH = 5000

# Palabras que Mercado Libre no permite en el título (estado, beneficios, stock y promociones)
_BANNED_NAME_WORDS = (
    "nuevo", "nueva", "nuevos", "usado", "usada", "usados", "reacondicionado", "reacondicionada",
    "caja abierta", "sellado", "sellada", "envio", "gratis", "cuotas", "interes", "stock", "oferta",
    "descuento", "promo", "promocion", "liquidacion", "oportunidad", "imperdible", "garantia",
)
# Datos de contacto o links: no van en ninguna parte de la publicación
_CONTACT = re.compile(r"https?://|www\.|@[a-z0-9]|\b\d{2,4}[ -]?\d{4}[ -]?\d{4}\b|whats ?app", re.I)
# Dentro del nombre solo letras, números y espacios; se conservan - / . entre letras o números (WH-1000XM5, 1/6, 15.5)
_NAME_SYMBOLS = re.compile(r"(?<![\w])[-/.]|[-/.](?![\w])|[^\w\s\-/.]")


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def clean_name(name: str) -> str:
    name = _NAME_SYMBOLS.sub(" ", name.replace("#", " "))
    return re.sub(r"\s+", " ", name).strip()


def name_problems(name: str, max_length: int) -> list[str]:
    problems = []
    if not name:
        return ["está vacío"]
    if len(name) > max_length:
        problems.append(f"tiene {len(name)} caracteres y el máximo de la categoría es {max_length}")
    plain = _plain(name)
    banned = [w for w in _BANNED_NAME_WORDS if re.search(rf"\b{w}\b", plain)]
    if banned:
        problems.append("menciona " + ", ".join(banned) + " (no se permite en el título)")
    if _CONTACT.search(name):
        problems.append("tiene datos de contacto o links")
    return problems


def clean_description(text: str) -> str:
    """Texto plano: sin HTML, emojis ni caracteres de control; saltos de línea simples."""
    text = re.sub(r"<[^>]*>", " ", text)
    text = "".join(
        c for c in text
        if c == "\n" or (unicodedata.category(c)[0] != "C" and ord(c) <= 0xFFFF and unicodedata.category(c) != "So")
    )
    text = text.replace("<", "").replace(">", "")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return text[:DESCRIPTION_MAX_LENGTH]


def description_problems(text: str) -> list[str]:
    problems = []
    if not text.strip():
        problems.append("está vacía")
    if _CONTACT.search(text):
        problems.append("tiene datos de contacto o links (Mercado Libre no lo permite)")
    return problems


def fallback_name(parts: list[str | None], max_length: int) -> str:
    """Nombre armado por código si ninguna sugerencia cumple las reglas: Producto + Marca + Modelo + datos."""
    words: list[str] = []
    for part in parts:
        for word in clean_name(part or "").split():
            if _plain(word) not in {_plain(w) for w in words}:
                words.append(word)
    name = ""
    for word in words:
        candidate = f"{name} {word}".strip()
        if len(candidate) > max_length:
            break
        name = candidate
    return name
