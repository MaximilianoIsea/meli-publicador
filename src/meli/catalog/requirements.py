"""Requisitos de una categoría de Mercado Libre, leídos en el momento (nunca hardcodeados).

Etiquetas de atributos (doc "Atributos"):
- required: obligatorio. new_required: obligatorio si el ítem es nuevo.
- conditional_required: puede ser obligatorio según el resto del ítem; se valida con
  POST /categories/{id}/attributes/conditional al armar la publicación (Fase 6).
- read_only / fixed / inferred: los completa Mercado Libre, no se envían.
- new_hidden / used_hidden / open_box_hidden: ocultos para ese estado.
"""

from dataclasses import dataclass, field

# Nombres del atributo ITEM_CONDITION -> código interno. "Caja abierta" no figura en la doc
# pero sí en la API (verificado en MLA3697): por eso se leen los valores de cada categoría.
ITEM_CONDITION_NAMES = {
    "nuevo": "new",
    "caja abierta": "open_box",
    "usado": "used",
    "reacondicionado": "refurbished",
}
# Reacondicionado no se oculta con used_hidden: GRADING (graduación) tiene new_hidden,
# used_hidden y open_box_hidden, o sea que existe justamente para los reacondicionados.
_HIDDEN_TAG = {"new": "new_hidden", "used": "used_hidden", "open_box": "open_box_hidden"}
_NOT_SENT = ("read_only", "fixed", "inferred")


@dataclass
class CategoryRequirements:
    category_id: str
    category_name: str
    path: list[str]
    allowed_conditions: list[str]
    required: list[dict] = field(default_factory=list)  # [{id, name}]
    conditional: list[dict] = field(default_factory=list)
    max_title_length: int | None = None
    listing_allowed: bool = True


def _tags(attribute: dict) -> dict:
    tags = attribute.get("tags") or {}
    return tags if isinstance(tags, dict) else {t: True for t in tags}


def build_requirements(category: dict, attributes: list[dict], condition: str | None) -> CategoryRequirements:
    settings = category.get("settings") or {}
    allowed: list[str] = []
    for attribute in attributes:
        if attribute.get("id") == "ITEM_CONDITION":
            allowed = [
                ITEM_CONDITION_NAMES[v["name"].strip().lower()]
                for v in attribute.get("values") or []
                if v.get("name", "").strip().lower() in ITEM_CONDITION_NAMES
            ]
    if not allowed:  # categorías sin ITEM_CONDITION: campo legacy settings.item_conditions
        allowed = [c for c in settings.get("item_conditions", []) if c in ("new", "used")]

    reqs = CategoryRequirements(
        category_id=category.get("id", ""),
        category_name=category.get("name", ""),
        path=[p.get("name", "") for p in category.get("path_from_root") or []],
        allowed_conditions=allowed,
        max_title_length=settings.get("max_title_length"),
        listing_allowed=settings.get("listing_allowed", True),
    )
    hidden_tag = _HIDDEN_TAG.get(condition or "")
    for attribute in attributes:
        tags = _tags(attribute)
        if attribute.get("id") == "ITEM_CONDITION" or any(tags.get(t) for t in _NOT_SENT):
            continue
        if hidden_tag and tags.get(hidden_tag):
            continue
        entry = {
            "id": attribute["id"],
            "name": attribute.get("name", attribute["id"]),
            "value_type": attribute.get("value_type"),
            # Valores permitidos (listas y sí/no) y unidades: sirven para ofrecer opciones y validar
            "values": [v["name"] for v in attribute.get("values") or [] if v.get("name")][:30],
            "unit": attribute.get("default_unit"),
        }
        if tags.get("required") or (tags.get("new_required") and condition == "new"):
            reqs.required.append(entry)
        elif tags.get("conditional_required"):
            reqs.conditional.append(entry)
    return reqs
