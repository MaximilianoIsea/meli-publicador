"""Endpoints de publicación de Mercado Libre (documentación oficial consultada el 2026-11-27).

- POST /items/validate: valida sin publicar. Si está todo bien no devuelve cuerpo; si no, 400 con
  `cause` (type error bloquea, warning informa). Probado con la cuenta real.
- POST /pictures/items/upload: sube una foto (multipart, campo `file`) y devuelve su id.
- POST /items: crea la publicación. En User Products se envía family_name y no title.
- POST /items/{id}/description: descripción en texto plano, después de crear el ítem.
- GET /users/{id}/items/search?seller_sku=: busca por SKU; sirve para no publicar dos veces.
"""

from dataclasses import dataclass

from meli.errors import MeliAPIError
from meli.meli_api.client import MeliClient

# Falta subir las fotos: en la vista previa todavía no se subieron, se suben al aprobar
PICTURES_REQUIRED = "item.listing_type_id.requiresPictures"


@dataclass
class Account:
    user_id: int
    nickname: str
    user_products: bool  # tag user_product_seller: family_name en lugar de title
    shipping_mode: str | None  # modo obligatorio de envío (me2 en la cuenta probada)


class ListingAPI:
    def __init__(self, meli: MeliClient):
        self._meli = meli
        self._account: Account | None = None

    def account(self) -> Account:
        if self._account is None:
            me = self._meli.get_me()
            prefs = self._meli.get(f"/users/{me['id']}/shipping_preferences")
            self._account = Account(
                user_id=me["id"],
                nickname=me.get("nickname", ""),
                user_products="user_product_seller" in (me.get("tags") or []),
                shipping_mode=(prefs.get("mandatory_settings") or {}).get("mode"),
            )
        return self._account

    def validate(self, payload: dict) -> list[dict]:
        """Causas devueltas por Mercado Libre; lista vacía = válida."""
        try:
            self._meli.post("/items/validate", json=payload, retry_unsafe=True)
        except MeliAPIError as exc:
            if exc.status_code != 400:
                raise
            if exc.cause:
                return list(exc.cause)
            return [{"type": "error", "code": exc.error or "invalid", "message": exc.message or "Error de validación"}]
        return []

    def upload_picture(self, content: bytes, filename: str) -> str:
        body = self._meli.post("/pictures/items/upload", files={"file": (filename, content, "image/jpeg")})
        return body["id"]

    def create_item(self, payload: dict) -> dict:
        # Sin reintentos automáticos: un reintento ciego puede duplicar la publicación
        return self._meli.post("/items", json=payload)

    def add_description(self, item_id: str, text: str) -> None:
        self._meli.post(f"/items/{item_id}/description", json={"plain_text": text})

    def item(self, item_id: str) -> dict:
        return self._meli.get(f"/items/{item_id}")

    def find_by_sku(self, sku: str) -> list[str]:
        body = self._meli.get(f"/users/{self.account().user_id}/items/search", params={"seller_sku": sku})
        return list(body.get("results") or [])

    def category(self, category_id: str) -> dict:
        return self._meli.get(f"/categories/{category_id}")

    def category_attributes(self, category_id: str) -> list[dict]:
        return self._meli.get(f"/categories/{category_id}/attributes")
