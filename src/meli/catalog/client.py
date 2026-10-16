"""Consultas a Mercado Libre para identificar productos.

Endpoints (doc oficial, verificados el 2026-10-14):
- GET /sites/{site}/domain_discovery/search?q=&limit=  predictor de categorías (público)
- GET /products/search?site_id=&status=active&product_identifier=|q=  catálogo (requiere token)
- GET /categories/{id}  y  /categories/{id}/attributes  (públicos)
- GET /products/{id}  ficha del producto de catálogo, con buy_box_winner (requiere token)
"""

from meli.errors import MeliAPIError
from meli.meli_api.client import MeliClient


class CatalogClient:
    def __init__(self, meli: MeliClient, site_id: str):
        self._meli = meli
        self._site = site_id
        self._categories: dict[str, dict] = {}
        self._attributes: dict[str, list[dict]] = {}

    def predict_category(self, query: str, limit: int = 3) -> list[dict]:
        return self._meli.get(
            f"/sites/{self._site}/domain_discovery/search", params={"q": query, "limit": limit}, auth=False
        ) or []

    def search_by_identifier(self, gtin: str) -> list[dict]:
        return self._search({"product_identifier": gtin})

    def search_by_text(self, query: str, domain_id: str | None = None, limit: int = 10) -> list[dict]:
        params = {"q": query, "limit": limit}
        if domain_id:
            params["domain_id"] = domain_id
        return self._search(params)

    def product(self, product_id: str) -> dict:
        return self._meli.get(f"/products/{product_id}")

    def category(self, category_id: str) -> dict:
        if category_id not in self._categories:
            self._categories[category_id] = self._meli.get(f"/categories/{category_id}", auth=False)
        return self._categories[category_id]

    def category_attributes(self, category_id: str) -> list[dict]:
        if category_id not in self._attributes:
            self._attributes[category_id] = self._meli.get(f"/categories/{category_id}/attributes", auth=False)
        return self._attributes[category_id]

    def _search(self, params: dict) -> list[dict]:
        try:
            body = self._meli.get("/products/search", params={"site_id": self._site, "status": "active", **params})
        except MeliAPIError as exc:
            if exc.status_code == 404:  # sin resultados
                return []
            raise
        return (body or {}).get("results", [])
