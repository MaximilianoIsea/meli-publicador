"""Comisiones reales de Mercado Libre con el calculador oficial.

Doc "Comisión por vender" (verificada el 2026-10-15):
GET /sites/{site}/listing_prices?price=&currency_id=&category_id=&listing_type_id=
    &logistic_type=&shipping_mode=&billable_weight=   (requiere token)
- sale_fee_amount: lo que cobra ML por unidad vendida (porcentaje + cargo fijo).
- Desde el 12/03/2026 en Argentina el cargo fijo depende de la logística y del peso
  facturable (billable_weight, en gramos, obligatorio en MLA): sin peso, el cargo fijo
  calculado puede no coincidir con el real.
"""

from dataclasses import asdict, dataclass

from meli.meli_api.client import MeliClient


@dataclass(frozen=True)
class FeeQuote:
    price: float
    sale_fee: float
    percentage_fee: float | None
    fixed_fee: float | None
    exact: bool  # False si faltó el peso: el cargo fijo es aproximado

    def to_dict(self) -> dict:
        return asdict(self)


class FeeCalculator:
    def __init__(self, meli: MeliClient, site_id: str, *, listing_type: str, logistic_type: str, shipping_mode: str):
        self._meli = meli
        self._site = site_id
        self._listing_type = listing_type
        self._logistic_type = logistic_type
        self._shipping_mode = shipping_mode

    @property
    def listing_type(self) -> str:
        return self._listing_type

    def quote(self, price: float, category_id: str, billable_weight_g: int | None,
              listing_type: str | None = None) -> FeeQuote:
        listing_type = listing_type or self._listing_type
        params = {
            "price": round(price),
            "currency_id": "ARS",
            "category_id": category_id,
            "listing_type_id": listing_type,
            "logistic_type": self._logistic_type,
            "shipping_mode": self._shipping_mode,
        }
        if billable_weight_g:
            params["billable_weight"] = billable_weight_g
        body = self._meli.get(f"/sites/{self._site}/listing_prices", params=params)
        if isinstance(body, list):  # sin listing_type_id la API devuelve todos los tipos
            body = next((b for b in body if b.get("listing_type_id") == listing_type), body[0] if body else {})
        details = body.get("sale_fee_details") or {}
        return FeeQuote(
            price=price,
            sale_fee=float(body.get("sale_fee_amount") or 0),
            percentage_fee=details.get("percentage_fee"),
            fixed_fee=details.get("fixed_fee"),
            exact=billable_weight_g is not None,
        )
