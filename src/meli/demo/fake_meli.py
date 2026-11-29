"""Mercado Libre simulado para la demo: las rutas y formatos que usa el proyecto, con datos inventados.

Es un mercado en memoria: lo que la demo publica queda en `items` y el monitoreo lo lee de ahí.
Incluye una publicación "creada a mano" (para ver la adopción), una referencia de precios más baja
en los auriculares (para ver una propuesta de precio) y preguntas de compradores.
"""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx

USER_ID = 1001
FUNKO_GTIN = "7791234567898"

CONDITION = {"id": "ITEM_CONDITION", "name": "Condición del ítem", "tags": {"hidden": True}, "value_type": "list",
             "values": [{"id": "2230284", "name": "Nuevo"}, {"id": "2230581", "name": "Usado"},
                        {"id": "2230582", "name": "Reacondicionado"}]}
GTIN = {"id": "GTIN", "name": "Código universal de producto", "tags": {"conditional_required": True}, "value_type": "string"}
EMPTY_GTIN = {"id": "EMPTY_GTIN_REASON", "name": "Motivo de GTIN vacío", "tags": {"conditional_required": True},
              "value_type": "list", "values": [{"id": "17055158", "name": "El producto es una pieza artesanal"},
                                               {"id": "17055160", "name": "El producto no tiene código registrado"}]}
SKU = {"id": "SELLER_SKU", "name": "SKU", "tags": {"hidden": True}, "value_type": "string"}


def _brand(*names):
    return {"id": "BRAND", "name": "Marca", "tags": {"required": True}, "value_type": "string",
            "values": [{"id": str(9000 + i), "name": n} for i, n in enumerate(names)]}


CATEGORIES = {
    "MLA3422": ("MLA-ACTION_FIGURES", "Figuras de Acción", ["Juegos y Juguetes", "Muñecos y Muñecas", "Figuras de Acción"],
                [_brand("Funko", "Hasbro"), {"id": "MODEL", "name": "Modelo", "tags": {"required": True}, "value_type": "string"},
                 {"id": "COLLECTION", "name": "Colección", "tags": {"required": True}, "value_type": "string"},
                 GTIN, EMPTY_GTIN, CONDITION, SKU]),
    "MLA3697": ("MLA-HEADPHONES", "Auriculares", ["Electrónica, Audio y Video", "Audio", "Auriculares"],
                [_brand("Sony", "JBL"), {"id": "MODEL", "name": "Modelo", "tags": {"required": True}, "value_type": "string"},
                 {"id": "COLOR", "name": "Color", "tags": {}, "value_type": "list",
                  "values": [{"id": "52049", "name": "Negro"}, {"id": "52055", "name": "Blanco"}]},
                 GTIN, EMPTY_GTIN, CONDITION, SKU]),
    "MLA436288": ("MLA-BEDSIDE_TABLES", "Mesas de Luz", ["Hogar, Muebles y Jardín", "Muebles para el Hogar", "Mesas de Luz"],
                  [_brand("Genérica"), {"id": "HEIGHT", "name": "Altura", "tags": {"required": True},
                                        "value_type": "number_unit", "default_unit": "cm"},
                   {"id": "MATERIAL", "name": "Material", "tags": {"required": True}, "value_type": "list",
                    "values": [{"id": "1", "name": "Pino"}, {"id": "2", "name": "MDF"}, {"id": "3", "name": "Roble"}]},
                   EMPTY_GTIN, CONDITION, SKU]),
    "MLA436290": ("MLA-MUGS", "Tazas", ["Hogar, Muebles y Jardín", "Cocina", "Tazas"],
                  [_brand("Genérica"), EMPTY_GTIN, CONDITION, SKU]),
}
CATALOG = {
    "MLA27000001": {"id": "MLA27000001", "status": "active", "domain_id": "MLA-ACTION_FIGURES",
                    "name": "Funko Pop DC Batman 01",
                    "attributes": [{"id": "BRAND", "name": "Marca", "value_name": "Funko"},
                                   {"id": "MODEL", "name": "Modelo", "value_name": "Batman"},
                                   {"id": "COLLECTION", "name": "Colección", "value_name": "DC"},
                                   {"id": "GTIN", "name": "Código universal de producto", "value_name": FUNKO_GTIN}],
                    "pictures": [], "buy_box_winner": {"item_id": "MLA5000001", "price": 38000, "currency_id": "ARS",
                                                       "condition": "new"}},
    "MLA21000001": {"id": "MLA21000001", "status": "active", "domain_id": "MLA-HEADPHONES",
                    "name": "Auriculares Sony WH-1000XM5 Negro",
                    "attributes": [{"id": "BRAND", "name": "Marca", "value_name": "Sony"},
                                   {"id": "MODEL", "name": "Modelo", "value_name": "WH-1000XM5"},
                                   {"id": "COLOR", "name": "Color", "value_name": "Negro"}],
                    "pictures": [], "buy_box_winner": None},
}


def _json(data, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data)


class FakeMarket:
    def __init__(self):
        self.items: dict[str, dict] = {}
        self.descriptions: dict[str, str] = {}
        self.questions: list[dict] = []
        self.pictures = 0
        self._next = 9000001
        created = (datetime.now(UTC) - timedelta(days=60)).isoformat()
        self.items["MLA8000001"] = {
            "id": "MLA8000001", "title": "Libro de Cocina Ilustrado (publicado a mano)", "family_name": "Libro de Cocina Ilustrado",
            "status": "active", "sub_status": [], "price": 25000, "available_quantity": 5, "sold_quantity": 0,
            "condition": "new", "warranty": "Sin garantía", "permalink": None, "date_created": created,
            "shipping": {"mode": "me2", "free_shipping": False, "local_pick_up": False}, "seller_sku": None,
            "attributes": [{"id": "BRAND", "name": "Marca", "value_name": "Editorial Demo"},
                           {"id": "PAGES", "name": "Cantidad de páginas", "value_name": "240"}],
        }
        self.descriptions["MLA8000001"] = "Libro de cocina con 120 recetas ilustradas. Tapa dura."
        self.questions.append({"id": 501, "item_id": "MLA8000001", "status": "UNANSWERED",
                               "text": "Hola, ¿hacen envíos a Córdoba?", "date_created": created})
        self._checks: dict[str, int] = {}

    # --- enrutador -------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        method = request.method
        if "dolarapi" in url.netloc:
            return _json({"compra": 1180, "venta": 1200, "fechaActualizacion": "demo"})
        try:
            body = json.loads(request.content) if request.content and request.headers.get("content-type", "").startswith(
                "application/json") else {}
        except ValueError:
            body = {}
        routes = [
            ("GET", r"/users/me", lambda m: _json({"id": USER_ID, "nickname": "VENDEDOR_DEMO",
                                                    "tags": ["normal", "user_product_seller"],
                                                    "status": {"list": {"allow": True}}})),
            ("GET", rf"/users/{USER_ID}/shipping_preferences", lambda m: _json({"mandatory_settings": {"mode": "me2"}})),
            ("GET", rf"/users/{USER_ID}/items/search", lambda m: self._search_items(query)),
            ("GET", r"/sites/MLA/domain_discovery/search", lambda m: self._discovery(query.get("q", ""))),
            ("GET", r"/products/search", lambda m: self._products(query)),
            ("GET", r"/products/([A-Z0-9]+)", lambda m: _json(CATALOG[m[1]]) if m[1] in CATALOG else _json({}, 404)),
            ("POST", r"/catalog_domains/[^/]+/attributes/[^/]+/top_values", lambda m: _json([{"name": "DC"}, {"name": "Marvel"}])),
            ("GET", r"/categories/([A-Z0-9]+)/attributes", lambda m: _json(CATEGORIES[m[1]][3])),
            ("GET", r"/categories/([A-Z0-9]+)", lambda m: self._category(m[1])),
            ("GET", r"/sites/MLA/listing_prices", lambda m: self._fees(query)),
            ("POST", r"/items/validate", lambda m: self._validate(body)),
            ("POST", r"/pictures/items/upload", lambda m: self._picture()),
            ("POST", r"/items/([A-Z0-9]+)/description", lambda m: self._describe(m[1], body)),
            ("GET", r"/items/([A-Z0-9]+)/description", lambda m: _json({"plain_text": self.descriptions.get(m[1], "")})),
            ("POST", r"/items", lambda m: self._create(body)),
            ("GET", r"/items/([A-Z0-9]+)/sale_price", lambda m: self._sale_price(m[1])),
            ("GET", r"/items/([A-Z0-9]+)/visits/time_window", lambda m: self._visits(m[1], int(query.get("last", 30)))),
            ("GET", r"/items/([A-Z0-9]+)/price_to_win", lambda m: _json({"status": "not_listed"})),
            ("GET", r"/items/([A-Z0-9]+)", lambda m: self._item(m[1])),
            ("PUT", r"/items/([A-Z0-9]+)", lambda m: self._update(m[1], body)),
            ("GET", r"/visits/items", lambda m: _json({query["ids"]: sum(self._daily(query["ids"], 90))})),
            ("GET", r"/suggestions/items/([A-Z0-9]+)/details", lambda m: self._reference(m[1])),
            ("GET", r"/item/([A-Z0-9]+)/performance", lambda m: self._performance(m[1])),
            ("GET", r"/pricing-automation/items/[A-Z0-9]+/automation",
             lambda m: _json({"message": "Automation not found", "error": "automation_not_found"}, 404)),
            ("GET", r"/questions/search", lambda m: self._questions(query)),
            ("POST", r"/answers", lambda m: self._answer(body)),
        ]
        for verb, pattern, fn in routes:
            match = re.fullmatch(pattern, path)
            if verb == method and match:
                return fn(match)
        return _json({"message": f"demo: {method} {path} no está simulado", "error": "not_found"}, 404)

    # --- catálogo y categorías -------------------------------------------------
    def _discovery(self, q: str) -> httpx.Response:
        q = q.lower()
        category = ("MLA3422" if any(w in q for w in ("figura", "funko", "batman")) else
                    "MLA3697" if any(w in q for w in ("auricular", "sony")) else
                    "MLA436288" if "mesa" in q else "MLA436290")
        domain, name, _, _ = CATEGORIES[category]
        return _json([{"domain_id": domain, "domain_name": name, "category_id": category, "category_name": name, "attributes": []}])

    def _products(self, query: dict) -> httpx.Response:
        if query.get("product_identifier") == FUNKO_GTIN:
            return _json({"results": [CATALOG["MLA27000001"]]})
        if "sony" in query.get("q", "").lower():
            return _json({"results": [CATALOG["MLA21000001"]]})
        return _json({"results": []})

    def _category(self, category_id: str) -> httpx.Response:
        if category_id not in CATEGORIES:
            return _json({}, 404)
        _, name, path, _ = CATEGORIES[category_id]
        return _json({"id": category_id, "name": name, "path_from_root": [{"name": p} for p in path],
                      "settings": {"max_title_length": 60, "minimum_price": 1000, "max_pictures_per_item": 12,
                                   "listing_allowed": True, "item_conditions": ["new", "used"]}})

    def _fees(self, query: dict) -> httpx.Response:
        price = float(query.get("price", 0))
        rate = 0.155 if query.get("listing_type_id", "gold_special") == "gold_special" else 0.30
        return _json({"listing_type_id": query.get("listing_type_id"), "sale_fee_amount": round(price * rate),
                      "sale_fee_details": {"percentage_fee": rate * 100, "fixed_fee": 0}})

    # --- publicar --------------------------------------------------------------
    def _validate(self, payload: dict) -> httpx.Response:
        if not payload.get("pictures"):
            return _json({"message": "Validation error", "error": "validation_error", "status": 400, "cause": [
                {"type": "error", "code": "item.listing_type_id.requiresPictures",
                 "message": "Item pictures are mandatory for listing type gold_special"}]}, 400)
        return httpx.Response(204)

    def _picture(self) -> httpx.Response:
        self.pictures += 1
        return _json({"id": f"DEMO-PIC-{self.pictures}", "variations": []})

    def _create(self, payload: dict) -> httpx.Response:
        item_id = f"MLA{self._next}"
        self._next += 1
        attrs = {a["id"]: a for a in payload.get("attributes", [])}
        names = {a["id"]: a["name"] for cat in CATEGORIES.values() for a in cat[3]}
        self.items[item_id] = {
            "id": item_id, "title": payload.get("family_name") or payload.get("title"), "family_name": payload.get("family_name"),
            "status": "active", "sub_status": [], "price": payload["price"], "available_quantity": payload["available_quantity"],
            "sold_quantity": 0, "condition": "used" if (attrs.get("ITEM_CONDITION") or {}).get("value_id") == "2230581" else "new",
            "warranty": "Sin garantía", "permalink": None, "date_created": datetime.now(UTC).isoformat(),
            "seller_sku": (attrs.get("SELLER_SKU") or {}).get("value_name"), "category_id": payload["category_id"],
            "shipping": {"mode": "me2", "free_shipping": False, "local_pick_up": False}, "user_product_id": f"MLAU{item_id[3:]}",
            "attributes": [{"id": k, "name": names.get(k, k), "value_name": a.get("value_name") or a.get("value_id")}
                           for k, a in attrs.items()],
        }
        if len(self.items) == 2:  # la primera publicación de la demo recibe una pregunta
            self.questions.append({"id": 502, "item_id": item_id, "status": "UNANSWERED",
                                   "text": "Hola, ¿está disponible? ¿Hacen envíos?", "date_created": datetime.now(UTC).isoformat()})
        return _json(self.items[item_id], 201)

    def _describe(self, item_id: str, body: dict) -> httpx.Response:
        self.descriptions[item_id] = body.get("plain_text", "")
        return _json({}, 201)

    def _item(self, item_id: str) -> httpx.Response:
        item = self.items.get(item_id)
        if item is None:
            if item_id == "MLA5000001":  # publicación ganadora del catálogo (de otro vendedor)
                return _json({"id": item_id, "attributes": [{"id": "COLLECTION", "name": "Colección", "value_name": "DC"}]})
            return _json({"message": "not_found"}, 404)
        if item_id == "MLA8000001":  # la publicación hecha a mano va vendiendo en cada revisión
            self._checks[item_id] = self._checks.get(item_id, 0) + 1
            sold = min(self._checks[item_id] - 1, 4)
            item["sold_quantity"], item["available_quantity"] = sold, 5 - sold
        return _json(item)

    def _update(self, item_id: str, body: dict) -> httpx.Response:
        item = self.items[item_id]
        for key in ("price", "available_quantity"):
            if key in body:
                item[key] = body[key]
        return _json(item)

    # --- monitoreo -------------------------------------------------------------
    def _sale_price(self, item_id: str) -> httpx.Response:
        item = self.items.get(item_id)
        return _json({"amount": item["price"], "regular_amount": None}) if item else _json({}, 404)

    def _daily(self, item_id: str, days: int) -> list[int]:
        seed = int(hashlib.sha256(item_id.encode()).hexdigest(), 16)
        return [(seed >> (i % 60)) % 7 + (3 if i > days - 10 else 0) for i in range(days)]

    def _visits(self, item_id: str, days: int) -> httpx.Response:
        today = datetime.now(UTC).date()
        values = self._daily(item_id, days)
        results = [{"date": f"{today - timedelta(days=days - 1 - i)}T00:00:00Z", "total": v} for i, v in enumerate(values)]
        return _json({"total_visits": sum(values), "last": days, "unit": "day", "results": results})

    def _reference(self, item_id: str) -> httpx.Response:
        item = self.items.get(item_id)
        if item and "Sony" in (item.get("title") or ""):
            suggested = round(item["price"] * 0.85)
            return _json({"status": "with_benchmark_high", "suggested_price": {"amount": suggested},
                          "lowest_price": {"amount": suggested - 20000}})
        return _json({"message": "price suggestion not found"}, 404)

    def _performance(self, item_id: str) -> httpx.Response:
        score = 92 if item_id == "MLA8000001" else 78
        return _json({"score": score, "level": "good" if score >= 80 else "medium",
                      "level_wording": "Profesional" if score >= 80 else "Estándar"})

    def _questions(self, query: dict) -> httpx.Response:
        found = [q for q in self.questions if q["item_id"] == query.get("item") and q["status"] == query.get("status", q["status"])]
        return _json({"total": len(found), "questions": found})

    def _answer(self, body: dict) -> httpx.Response:
        for q in self.questions:
            if q["id"] == body.get("question_id"):
                q["status"], q["answer"] = "ANSWERED", {"text": body.get("text"), "status": "ACTIVE"}
                return _json({"id": q["id"], "status": "ANSWERED"})
        return _json({"message": "question not found"}, 404)

    def _search_items(self, query: dict) -> httpx.Response:
        if query.get("seller_sku"):
            results = [i for i, item in self.items.items() if item.get("seller_sku") == query["seller_sku"]]
        else:
            results = [i for i, item in self.items.items() if item["status"] == query.get("status", "active")]
        return _json({"results": results, "paging": {"total": len(results)}})
