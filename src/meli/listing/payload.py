"""Arma el JSON de la publicación y los controles previos (código, sin IA).

Estructura según la documentación oficial ("Publicar productos" y "Precio por variación"):
family_name (User Products) o title, category_id, price, currency_id, available_quantity,
buying_mode, listing_type_id, attributes (el estado va en ITEM_CONDITION: el campo condition se depreca), sale_terms
(garantía), shipping y pictures.

Controles que bloquean la aprobación (`blocking`) y avisos que se muestran (`warnings`).
"""

import re
from dataclasses import dataclass, field

from meli.agents.condition import CONDITION_LABELS
from meli.listing.rules import name_problems
from meli.orchestrator.questions import normalize_key

ITEM_CONDITION_NAMES = {"new": "Nuevo", "used": "Usado", "refurbished": "Reacondicionado", "open_box": "Caja abierta"}
# Atributos que arma este módulo, no la identificación
_OWN = {"ITEM_CONDITION", "SELLER_SKU", "GTIN", "EMPTY_GTIN_REASON"}
GTIN_KEYS = ("codigo de barras", "codigo", "gtin", "ean")
GTIN_HELP = (
    "Mercado Libre pide el código de barras: sacá una foto del código o escribilo en info.txt "
    "('código de barras: 7791234567890'). Si es usado y no tiene, alcanza con el motivo "
    "('código de barras: El producto no tiene código registrado'); para un producto nuevo de "
    "marca el motivo no se acepta (verificado con la cuenta real)."
)
_DIGITS = re.compile(r"^\d{8,14}$")


@dataclass
class ListingInput:
    name: str
    description: str
    price: float | None
    quantity: int
    listing_type_id: str
    sku: str
    condition: str | None
    attributes: dict  # de la identificación: id -> {name, value, source}
    seller_extra: dict  # info.txt: clave -> valor
    barcode: str | None  # leído en las fotos
    category_id: str
    category: dict  # /categories/{id}
    category_attributes: list[dict]  # /categories/{id}/attributes
    max_name_length: int
    catalog_required_unmatched: bool
    user_products: bool
    shipping_mode: str | None
    local_pick_up: bool
    warranty_type: str
    warranty_time: str
    picture_ids: list[str] = field(default_factory=list)
    price_range: tuple[float, float] | None = None  # (rápido, máximo) de la recomendación
    cost: float | None = None


@dataclass
class BuiltListing:
    payload: dict
    blocking: list[str]
    warnings: list[str]


def _value_entry(attr: dict | None, attr_id: str, value: str) -> dict:
    """Con value_id cuando la categoría tiene ese valor en su lista (la API lo exige en algunos, ej. EMPTY_GTIN_REASON)."""
    for v in (attr or {}).get("values") or []:
        if normalize_key(v.get("name", "")) == normalize_key(str(value)):
            return {"id": attr_id, "value_id": v["id"]}
    return {"id": attr_id, "value_name": str(value)}


def build_listing(data: ListingInput) -> BuiltListing:
    blocking: list[str] = []
    warnings: list[str] = []
    by_id = {a["id"]: a for a in data.category_attributes}
    attributes: list[dict] = []

    for attr_id, attr in data.attributes.items():
        if attr_id in _OWN or attr_id not in by_id:
            continue
        attributes.append(_value_entry(by_id[attr_id], attr_id, attr["value"]))

    # Estado: atributo ITEM_CONDITION con los valores que admite la categoría
    condition_attr = by_id.get("ITEM_CONDITION")
    allowed = {normalize_key(v["name"]): v["name"] for v in (condition_attr or {}).get("values") or []}
    if data.condition is None:
        blocking.append("Falta el estado del artículo.")
    else:
        name = ITEM_CONDITION_NAMES.get(data.condition)
        if allowed and normalize_key(name or "") not in allowed:
            options = " o ".join(allowed.values())
            blocking.append(
                f"La categoría no admite el estado '{CONDITION_LABELS.get(data.condition, data.condition)}': "
                f"elegí {options}. Si la caja está abierta pero el producto no se usó, podés publicarlo "
                "como Nuevo y la descripción lo aclara."
            )
        elif name:
            attributes.append(_value_entry(condition_attr, "ITEM_CONDITION", name))

    # Código de barras: leído en las fotos, declarado en info.txt o un motivo de la lista de la categoría
    declared = next((v for k, v in data.seller_extra.items() if normalize_key(k) in GTIN_KEYS), None)
    gtin = data.barcode or (data.attributes.get("GTIN") or {}).get("value")
    reason_attr = by_id.get("EMPTY_GTIN_REASON")
    if declared and _DIGITS.match(re.sub(r"\D", "", declared)) and not re.search(r"[a-zA-Z]", declared):
        gtin = re.sub(r"\D", "", declared)
    if gtin and "GTIN" in by_id:
        attributes.append({"id": "GTIN", "value_name": gtin})
    elif declared and reason_attr:
        entry = _value_entry(reason_attr, "EMPTY_GTIN_REASON", declared)
        if "value_id" in entry:
            attributes.append(entry)
        else:
            reasons = ", ".join(v["name"] for v in reason_attr.get("values") or [])
            blocking.append(f"'{declared}' no es un código ni un motivo válido. Motivos posibles: {reasons}.")

    if "SELLER_SKU" in by_id:
        attributes.append({"id": "SELLER_SKU", "value_name": data.sku})

    # Nombre
    for problem in name_problems(data.name, data.max_name_length):
        blocking.append(f"El nombre {problem}.")

    # Precio
    minimum = (data.category.get("settings") or {}).get("minimum_price")
    if data.price is None:
        blocking.append("No hay precio: primero hay que calcularlo (./meli price).")
    else:
        if minimum and data.price < minimum:
            blocking.append(f"La categoría exige un precio mínimo de $ {minimum:,.0f}.".replace(",", "."))
        if data.price_range and not (data.price_range[0] <= data.price <= data.price_range[1]):
            warnings.append("El precio está fuera del rango recomendado (rápido a máximo).")
        if data.cost and data.price <= data.cost:
            warnings.append("El precio no cubre tu costo.")

    if data.quantity < 1:
        blocking.append("La cantidad tiene que ser 1 o más.")
    if data.catalog_required_unmatched:
        blocking.append(
            "En esta categoría la publicación tiene que estar asociada al catálogo y no hay coincidencia "
            "exacta: elegí el producto del catálogo con ./meli completar."
        )

    # Garantía: sale_terms. Reacondicionado exige 90 días o más (doc "Publicar productos")
    sale_terms = [{"id": "WARRANTY_TYPE", "value_name": data.warranty_type}]
    if data.warranty_time and normalize_key(data.warranty_type) != "sin garantia":
        sale_terms.append({"id": "WARRANTY_TIME", "value_name": data.warranty_time})
    if data.condition == "refurbished" and not _at_least_90_days(data.warranty_time):
        blocking.append("Un reacondicionado necesita garantía de 90 días o más (LISTING_WARRANTY_TIME).")

    payload: dict = {
        "category_id": data.category_id,
        "price": data.price,
        "currency_id": "ARS",
        "available_quantity": data.quantity,
        "buying_mode": "buy_it_now",
        "listing_type_id": data.listing_type_id,
        "sale_terms": sale_terms,
        "pictures": [{"id": pid} for pid in data.picture_ids],
        "attributes": attributes,
    }
    payload["family_name" if data.user_products else "title"] = data.name
    if data.shipping_mode:
        payload["shipping"] = {"mode": data.shipping_mode, "local_pick_up": data.local_pick_up, "free_shipping": False}
    return BuiltListing(payload, blocking, warnings)


def _at_least_90_days(text: str) -> bool:
    match = re.match(r"\s*(\d+)\s*(\w+)", text or "")
    if not match:
        return False
    number, unit = int(match.group(1)), normalize_key(match.group(2))
    days = number * (365 if unit.startswith("ano") else 30 if unit.startswith("mes") else 1)
    return days >= 90
