"""Endpoints de monitoreo (documentación oficial consultada el 2026-11-28 y probados con la cuenta real).

Lectura (gratis):
- GET /items/{id}: estado, sub_status, stock, vendidos, tags.
- GET /items/{id}/sale_price?context=channel_marketplace: precio de venta real. Los campos de precio
  de /items se van a eliminar; regular_amount presente = hay una promoción activa.
- GET /visits/items?ids= y /items/{id}/visits/time_window?last=30&unit=day: visitas.
- GET /suggestions/items/{id}/details: referencia de precios de ML (404 = sin referencia).
- GET /items/{id}/price_to_win?version=v2: competencia en catálogo (status not_listed si no compite).
- GET /item/{id}/performance: calidad (score y Básica / Estándar / Profesional).
- GET /pricing-automation/items/{id}/automation: automatización de precios (404 = no tiene).
- GET /questions/search?item=&status=UNANSWERED&api_version=4: preguntas sin responder.
Escritura (solo con aprobación):
- PUT /items/{id} {"price"}: cambiar el precio. Con automatización activa se rechaza (doc "Precios
  de productos"), así que se verifica antes.
- PUT /items/{id} {"available_quantity"}: stock, para vendedores sin multiorigen (doc "Stock
  distribuido"); ML lo sincroniza en todos los ítems del mismo user_product_id.
- POST /answers {"question_id", "text"}: responder una pregunta.
"""

from meli.errors import MeliAPIError
from meli.meli_api.client import MeliClient


def _optional(call):
    """Datos extra del ítem: si no existen no es un error.

    404 = no existe para este ítem (sin referencia, sin automatización). 400 "Only status active is
    supported" / "not calculated" = el ítem está pausado o cerrado (por ejemplo, después de venderse):
    ese dato solo se calcula para publicaciones activas, y no tiene que cortar la revisión de la venta.
    """
    try:
        return call()
    except MeliAPIError as exc:
        text = f"{exc.error or ''} {exc.message or ''}".lower()
        if exc.status_code == 404 or (exc.status_code == 400 and ("status active" in text or "not calculated" in text)):
            return None
        raise


class MonitorAPI:
    def __init__(self, meli: MeliClient):
        self._meli = meli
        self._me: dict | None = None

    def me(self) -> dict:
        if self._me is None:
            self._me = self._meli.get_me()
        return self._me

    def account_items(self, status: str = "active") -> list[str]:
        ids, offset = [], 0
        while True:
            body = self._meli.get(f"/users/{self.me()['id']}/items/search",
                                  params={"status": status, "offset": offset, "limit": 50})
            results = body.get("results") or []
            ids += results
            offset += len(results)
            if not results or offset >= (body.get("paging") or {}).get("total", 0):
                return ids

    def item(self, item_id: str) -> dict:
        return self._meli.get(f"/items/{item_id}")

    def sale_price(self, item_id: str) -> dict | None:
        return _optional(lambda: self._meli.get(f"/items/{item_id}/sale_price", params={"context": "channel_marketplace"}))

    def visits_total(self, item_id: str) -> int | None:
        body = _optional(lambda: self._meli.get("/visits/items", params={"ids": item_id})) or {}
        return body.get(item_id)

    def visits_last_days(self, item_id: str, days: int = 30) -> int | None:
        body = _optional(lambda: self._meli.get(f"/items/{item_id}/visits/time_window",
                                                params={"last": days, "unit": "day"})) or {}
        return body.get("total_visits")

    def visits_daily(self, item_id: str, days: int = 90) -> dict[str, int]:
        """Visitas por día (time_window, unit=day): fecha ISO -> visitas."""
        body = _optional(lambda: self._meli.get(f"/items/{item_id}/visits/time_window",
                                                params={"last": days, "unit": "day"})) or {}
        return {r["date"][:10]: int(r.get("total") or 0) for r in body.get("results") or [] if r.get("date")}

    def price_reference(self, item_id: str) -> dict | None:
        return _optional(lambda: self._meli.get(f"/suggestions/items/{item_id}/details"))

    def price_to_win(self, item_id: str) -> dict | None:
        return _optional(lambda: self._meli.get(f"/items/{item_id}/price_to_win", params={"version": "v2"}))

    def performance(self, item_id: str) -> dict | None:
        return _optional(lambda: self._meli.get(f"/item/{item_id}/performance"))

    def automation_active(self, item_id: str) -> bool:
        body = _optional(lambda: self._meli.get(f"/pricing-automation/items/{item_id}/automation"))
        return bool(body) and body.get("status") == "ACTIVE"

    def unanswered_questions(self, item_id: str) -> list[dict]:
        body = self._meli.get("/questions/search", params={"item": item_id, "status": "UNANSWERED", "api_version": 4})
        return list(body.get("questions") or [])

    def item_description(self, item_id: str) -> str:
        body = _optional(lambda: self._meli.get(f"/items/{item_id}/description")) or {}
        return body.get("plain_text") or ""

    def answered_questions(self, item_id: str, limit: int = 10) -> list[dict]:
        body = self._meli.get("/questions/search", params={"item": item_id, "status": "ANSWERED", "api_version": 4})
        questions = sorted(body.get("questions") or [], key=lambda q: q.get("date_created") or "", reverse=True)
        return questions[:limit]

    def multi_origin(self) -> bool:
        return "warehouse_management" in (self.me().get("tags") or [])

    def update_price(self, item_id: str, price: float) -> dict:
        return self._meli.put(f"/items/{item_id}", json={"price": round(price)})

    def update_stock(self, item_id: str, quantity: int) -> dict:
        return self._meli.put(f"/items/{item_id}", json={"available_quantity": quantity})

    def answer(self, question_id: int, text: str) -> dict:
        return self._meli.post("/answers", json={"question_id": question_id, "text": text})
