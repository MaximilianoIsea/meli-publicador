"""Cotización del dólar MEP (decisión del 2026-10-14) desde dolarapi.com.

Respuesta verificada de https://dolarapi.com/v1/dolares/bolsa:
{"moneda": "USD", "casa": "bolsa", "nombre": "Bolsa", "compra": 1531.4, "venta": 1536,
 "fechaActualizacion": "2026-10-15T20:57:00.000Z"}

Se usa el valor de venta: es lo que cuesta comprar los dólares para reponer el producto.
"""

from dataclasses import asdict, dataclass

import httpx


class ExchangeRateError(Exception):
    pass


@dataclass(frozen=True)
class ExchangeRate:
    currency: str
    rate: float
    source: str
    quoted_at: str

    def to_dict(self) -> dict:
        return asdict(self)


class MepRateProvider:
    def __init__(self, http: httpx.Client, url: str):
        self._http = http
        self._url = url
        self._cached: ExchangeRate | None = None

    def usd(self) -> ExchangeRate:
        if self._cached is None:
            try:
                resp = self._http.get(self._url, timeout=10)
                resp.raise_for_status()
                data = resp.json()
                rate = float(data["venta"])
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                raise ExchangeRateError(f"No se pudo obtener la cotización del dólar MEP: {exc}") from exc
            if rate <= 0:
                raise ExchangeRateError("La cotización del dólar MEP vino en cero.")
            self._cached = ExchangeRate("USD", rate, "dolarapi.com (dólar bolsa / MEP, venta)", data.get("fechaActualizacion", ""))
        return self._cached
