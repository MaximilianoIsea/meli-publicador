"""Costo estimado de las llamadas a Claude, a partir de los tokens guardados.

Precios por millón de tokens (USD, tabla de modelos vigente al 2026-11). Escribir en caché cuesta
1,25 veces la entrada y leer de caché una fracción. La búsqueda web se cobra aparte, por cantidad
de búsquedas. Es una estimación: la factura real está en console.anthropic.com.
"""

from dataclasses import dataclass

PRICES = {  # modelo: (entrada, salida, lectura de caché)
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.20),
    "claude-haiku-4-5": (1.0, 5.0, 0.10),
}
CACHE_WRITE_FACTOR = 1.25
WEB_SEARCH_PER_1000 = 10.0


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_searches: int = 0

    def cost(self, model: str) -> float:
        p_in, p_out, p_cache = PRICES.get(model, PRICES["claude-opus-5-5"])
        return (
            self.input_tokens * p_in
            + self.output_tokens * p_out
            + self.cache_read_tokens * p_cache
            + self.cache_write_tokens * p_in * CACHE_WRITE_FACTOR
        ) / 1_000_000 + self.web_searches * WEB_SEARCH_PER_1000 / 1000
