"""Motor de precios (Fase 4): código puro, determinístico y explicable.

Recibe los precios que encontró el Research Agent (y el precio ganador del catálogo de ML,
si hay coincidencia exacta) y calcula el precio recomendado para ESTE artículo:

1. Descarta lo que no sirve, con motivo: URL que no apareció en la búsqueda, otra variante,
   moneda sin cotización, precio inválido o valor atípico.
2. Convierte a ARS con el dólar MEP.
3. Referencia de nuevo: mediana de precios locales de nuevos; si no hay, internacionales
   (y se pide revisión).
4. Valuación por estado: nuevo, caja abierta, usado o reacondicionado, con factores por
   estado estético y por defectos (configurables y visibles en la explicación).
5. Combina con precios de usados comparables, si hay.
6. Estrategias: vender rápido / equilibrado / mejor precio, redondeadas a ...900.
"""

import math
import statistics
from dataclasses import asdict, dataclass, field

from meli.pricing.exchange import ExchangeRate

# Valor de un usado respecto del nuevo, según estado estético (punto de partida ajustable)
GRADE_FACTORS = {
    "sin_uso": 0.80,
    "como_nuevo": 0.75,
    "muy_bueno": 0.65,
    "bueno": 0.55,
    "aceptable": 0.42,
    "con_fallas": 0.28,
    "no_determinable": 0.50,
}
OPEN_BOX_FACTOR = 0.85
REFURBISHED_FACTOR = 0.75
DEFECT_PENALTY = {"leve": 0.02, "moderado": 0.08, "grave": 0.20}
MIN_DEFECT_FACTOR = 0.50
STRATEGY_FACTORS = {"rapido": 0.93, "equilibrado": 1.00, "maximo": 1.07}
# Sin marca el precio sale de artículos parecidos: más incertidumbre, rango más amplio
GENERIC_STRATEGY_FACTORS = {"rapido": 0.85, "equilibrado": 1.00, "maximo": 1.15}
STRATEGY_LABELS = {"rapido": "Vender rápido", "equilibrado": "Equilibrado", "maximo": "Mejor precio"}
CONDITION_LABELS = {"new": "nuevo", "open_box": "caja abierta", "used": "usado", "refurbished": "reacondicionado"}


@dataclass
class Observation:
    source: str
    url: str | None
    price: float
    currency: str
    condition: str  # new / open_box / used / refurbished / unknown
    exact_match: bool
    product_title: str = ""
    mismatch_reason: str | None = None
    verified: bool = True  # la URL apareció en los resultados de búsqueda (o vino de la API de ML)
    official: bool = False  # proviene de la API oficial de Mercado Libre
    local: bool | None = None  # la tienda vende en Argentina; None = deducirlo de la moneda
    similar: bool = False  # artículo parecido (solo cuenta para productos sin marca)
    brand_store: bool = False  # tienda oficial de la marca (precio de lista)
    # Completados por el motor
    exchange_rate: float | None = None
    price_ars: float | None = None
    used: bool = False
    discard_reason: str | None = None

    @property
    def is_local(self) -> bool:
        if self.official:
            return True
        return self.local if self.local is not None else self.currency == "ARS"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PricingInput:
    condition: str
    cosmetic_grade: str | None
    defect_severities: list[str]
    observations: list[Observation]
    usd_rate: ExchangeRate | None
    min_sources: int = 2
    generic: bool = False  # producto sin marca: se valúa con artículos parecidos
    # Multiplica las referencias que solo son del exterior (impuestos y envío de importación).
    # 1.0 = sin ajuste; calibralo comparando con ventas reales en Argentina.
    import_factor: float = 1.0
    # Productos internacionales: ganancia sobre el precio oficial de la marca convertido (0.30 = 30 %)
    import_margin: float = 0.0


@dataclass
class PricingResult:
    observations: list[Observation]
    reference_new: float | None
    base_price: float | None
    strategies: dict[str, float]
    steps: list[str] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    confidence: str = "baja"  # alta / media / baja: qué tan respaldado está el precio


CONFIDENCE_LABELS = {
    "alta": "alta (precios de Argentina del mismo producto)",
    "media": "media (pocos precios de Argentina, artículos parecidos o precio oficial de la marca con importación)",
    "baja": "baja (solo precios del exterior o sin precios): revisalo antes de publicar",
}


def ars(value: float) -> str:
    return "$ " + f"{round(value):,}".replace(",", ".")


def round_price(value: float) -> float:
    """Precio "terminado en 900" más cercano por debajo: 399.072 -> 398.900, 399.950 -> 399.900.
    Para precios bajos, a múltiplos de 10."""
    if value >= 10_000:
        return float(math.floor((value + 100) / 1000) * 1000 - 100)
    return float(max(10, math.floor(value / 10) * 10))


def _without_outliers(values: list[float]) -> tuple[list[float], set[int]]:
    """Mediana y desvío absoluto mediano (MAD): descarta lo que se aleja más de 3 desvíos.

    Nunca es atípico algo a menos de ±25 % de la mediana: con pocos precios muy parecidos el
    MAD es chico y, sin ese piso, una diferencia normal entre tiendas (8 %) parecería atípica.
    Con menos de 3 valores no se puede decidir qué es atípico y se conservan todos.
    """
    if len(values) < 3:
        return values, set()
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values) * 1.4826
    limit = max(3 * mad, med * 0.25)
    out = {i for i, v in enumerate(values) if abs(v - med) > limit}
    return [v for i, v in enumerate(values) if i not in out], out


def _condition_factor(data: PricingInput) -> tuple[float, list[str]]:
    notes: list[str] = []
    if data.condition == "new":
        return 1.0, notes
    if data.condition == "open_box":
        notes.append(f"Caja abierta: × {OPEN_BOX_FACTOR}")
        factor = OPEN_BOX_FACTOR
    elif data.condition == "refurbished":
        notes.append(f"Reacondicionado: × {REFURBISHED_FACTOR}")
        factor = REFURBISHED_FACTOR
    else:
        grade = data.cosmetic_grade or "no_determinable"
        factor = GRADE_FACTORS.get(grade, GRADE_FACTORS["no_determinable"])
        notes.append(f"Usado, estado \"{grade.replace('_', ' ')}\": × {factor}")
    penalty = sum(DEFECT_PENALTY.get(s, 0) for s in data.defect_severities)
    if penalty:
        defect_factor = max(MIN_DEFECT_FACTOR, 1 - penalty)
        counts = ", ".join(f"{data.defect_severities.count(s)} {s}" for s in DEFECT_PENALTY if s in data.defect_severities)
        notes.append(f"Defectos ({counts}): × {defect_factor:.2f}")
        factor *= defect_factor
    return factor, notes


def calculate(data: PricingInput) -> PricingResult:
    steps: list[str] = []
    reasons: list[str] = []
    obs = data.observations

    # 1-2. validar y convertir
    for o in obs:
        if not o.verified:
            o.discard_reason = "La URL no apareció en los resultados de búsqueda: no se puede verificar."
        elif not o.exact_match and not (data.generic and o.similar):
            o.discard_reason = o.mismatch_reason or "No es exactamente el mismo producto o variante."
        elif o.price <= 0:
            o.discard_reason = "Precio inválido."
        elif o.condition not in CONDITION_LABELS:
            o.discard_reason = "No se pudo saber si es nuevo o usado."
        elif o.currency == "ARS":
            o.price_ars = o.price
        elif o.currency == "USD" and data.usd_rate:
            o.exchange_rate = data.usd_rate.rate
            o.price_ars = round(o.price * data.usd_rate.rate)
        elif o.currency == "USD":
            o.discard_reason = "Precio en dólares sin cotización MEP disponible."
        else:
            o.discard_reason = f"Moneda {o.currency} no soportada (solo ARS y USD)."
    if data.usd_rate and any(o.exchange_rate for o in obs):
        steps.append(f"Dólar MEP: {ars(data.usd_rate.rate)} por US$ 1 ({data.usd_rate.source}, {data.usd_rate.quoted_at}).")

    # 3. referencia de nuevo. "Local" = la tienda vende en Argentina, aunque publique en dólares.
    def pool(local: bool, conditions: tuple[str, ...]) -> list[Observation]:
        return [o for o in obs if o.price_ars and not o.discard_reason and o.condition in conditions
                and o.is_local == local]

    def take(group: list[Observation]) -> list[float]:
        kept, out = _without_outliers([o.price_ars for o in group])
        for i in out:
            group[i].discard_reason = "Valor atípico respecto del resto de los precios."
        for o in group:
            o.used = o.discard_reason is None
        return kept

    new_local = take(pool(True, ("new",)))
    # Producto internacional: el precio de lista de la tienda oficial de la marca, con el dólar del día y
    # la ganancia de importar, es la referencia de nuevo (mejor que Amazon o eBay sin importación)
    brand_group = [o for o in pool(False, ("new",)) if o.brand_store] if not new_local else []
    brand_new = take(brand_group) if brand_group else []
    new_intl = take([o for o in pool(False, ("new",)) if not o.brand_store]) if not new_local and not brand_new else []
    reference_new = None
    if new_local:
        reference_new = statistics.median(new_local)
        steps.append(f"Referencia de nuevo: mediana de {len(new_local)} precio(s) en Argentina = {ars(reference_new)}.")
    elif brand_new:
        reference_new = statistics.median(brand_new)
        listed = ", ".join(f"{o.source} {o.currency} {o.price:,.2f}" for o in brand_group if o.used)
        rate = (f" × dólar MEP {ars(data.usd_rate.rate)} del {data.usd_rate.quoted_at}"
                if data.usd_rate and any(o.currency == "USD" for o in brand_group if o.used) else "")
        steps.append(f"Producto internacional: precio en la tienda oficial de la marca ({listed}){rate} = {ars(reference_new)}.")
        if data.import_factor != 1.0:
            reference_new *= data.import_factor
            steps.append(f"Ajuste por importación (PRICING_IMPORT_FACTOR): × {data.import_factor} = {ars(reference_new)}.")
        if data.import_margin:
            reference_new *= 1 + data.import_margin
            steps.append(f"Ganancia recomendada de un importado (PRICING_IMPORT_MARGIN_PCT): + {data.import_margin * 100:g} % "
                         f"= {ars(reference_new)}. Es la referencia de cuánto vale nuevo en Argentina.")
    elif new_intl:
        reference_new = statistics.median(new_intl)
        steps.append(f"Referencia de nuevo: mediana de {len(new_intl)} precio(s) internacionales = {ars(reference_new)}.")
        if data.import_factor != 1.0:
            reference_new *= data.import_factor
            steps.append(f"Ajuste por importación (PRICING_IMPORT_FACTOR): × {data.import_factor} = {ars(reference_new)}.")
        if data.import_margin:
            reference_new *= 1 + data.import_margin
            steps.append(f"Ganancia recomendada de un importado (PRICING_IMPORT_MARGIN_PCT): + {data.import_margin * 100:g} % "
                         f"= {ars(reference_new)}.")
        reasons.append("No hay precios de nuevo en Argentina: la referencia sale de precios internacionales "
                       "convertidos, que no incluyen impuestos de importación. Revisá el precio.")

    # 4. comparables del mismo estado (solo si el artículo no es nuevo). Primero los de Argentina:
    # los internacionales no incluyen impuestos de importación y bajarían el precio.
    comparable: list[float] = []
    comparable_local = False
    label = CONDITION_LABELS.get(data.condition, data.condition)
    if data.condition != "new":
        comparable = take(pool(True, (data.condition,)))
        comparable_local = bool(comparable)
        # Los usados del exterior no incluyen la importación: solo cuentan si no hay ninguna referencia
        # argentina ni de la tienda oficial, y con el mismo ajuste que la referencia de nuevo
        if not comparable and not new_local and not brand_new:
            comparable = [v * data.import_factor * (1 + data.import_margin) for v in take(pool(False, (data.condition,)))]

    # 5. valuación por estado, combinada con los comparables
    base = None
    if reference_new:
        factor, notes = _condition_factor(data)
        valuation = reference_new * factor
        if notes:
            steps.append("Valuación por estado: " + "; ".join(notes) + f" = {ars(valuation)}.")
        base = valuation
        if comparable:
            evidence = statistics.median(comparable)
            weight = 0.5 if len(comparable) >= 2 else 0.3
            base = valuation * (1 - weight) + evidence * weight
            origin = "en Argentina" if comparable_local else "internacionales (con dólar e importación)"
            steps.append(
                f"Artículos en estado {label} comparables {origin}: mediana de {len(comparable)} = {ars(evidence)}. "
                f"Combinado {round((1 - weight) * 100)} % valuación + {round(weight * 100)} % comparables = {ars(base)}."
            )
        elif data.condition != "new":
            steps.append(f"No se encontraron artículos en estado {label} comparables: se usa solo la valuación.")
    elif comparable:
        # Sin precio de nuevo, los comparables del mismo estado son la mejor evidencia disponible
        base = statistics.median(comparable)
        steps.append(f"Sin precios de nuevo: se usa la mediana de {len(comparable)} artículo(s) en estado {label} = {ars(base)}.")
        reasons.append(f"No hay precios del producto nuevo: el precio sale solo de artículos en estado {label}. Revisalo.")
        if not comparable_local:
            reasons.append("Esos precios son internacionales y no incluyen impuestos de importación.")
    else:
        reasons.append("No se encontraron precios confiables del producto: hay que fijar el precio a mano.")

    # Precio ganador del catálogo de ML (API oficial): referencia directa para nuevos
    buy_box = next((o for o in obs if o.official and o.price_ars and not o.discard_reason), None)

    # Todo precio no usado lleva su motivo, para que la tabla de fuentes se entienda
    for o in obs:
        if o.used or o.discard_reason:
            continue
        if not o.is_local and ((o.condition == "new" and new_local) or (o.condition == data.condition and comparable_local)):
            o.discard_reason = "Hay precios en Argentina: los internacionales no se usan como referencia."
        elif not o.is_local and brand_new and o.condition in ("new", data.condition):
            o.discard_reason = ("Hay precio de la tienda oficial de la marca: se usa ese, con el dólar del día y la "
                                "ganancia de importar (este precio del exterior no incluye la importación).")
        elif not o.is_local and new_local and o.condition == data.condition:
            o.discard_reason = ("Hay precios de nuevo en Argentina: los usados del exterior no incluyen la importación "
                                "y bajarían el precio.")
        else:
            o.discard_reason = f"No es comparable con un artículo {label}."

    used_sources = [o for o in obs if o.used]
    if base and len(used_sources) < data.min_sources and not buy_box:
        reasons.append(f"Solo {len(used_sources)} fuente(s) válida(s) (mínimo {data.min_sources}): el precio es poco confiable.")

    strategies: dict[str, float] = {}
    if base and data.generic:
        reasons.append("Precio estimado con artículos parecidos (no hay \"el mismo\" producto sin marca): revisalo.")
        steps.append("Producto sin marca: se usaron artículos parecidos y el rango de precios es más amplio.")
    if base:
        factors = GENERIC_STRATEGY_FACTORS if data.generic else STRATEGY_FACTORS
        strategies = {name: round_price(base * f) for name, f in factors.items()}
        if buy_box and data.condition == "new" and strategies["rapido"] >= buy_box.price_ars:
            strategies["rapido"] = round_price(buy_box.price_ars * 0.99)
            steps.append(f"Para vender rápido se queda por debajo del precio ganador del catálogo ({ars(buy_box.price_ars)}).")
        steps.append(
            "Estrategias: " + ", ".join(f"{STRATEGY_LABELS[k]} {ars(v)}" for k, v in strategies.items())
            + " (redondeadas a precios terminados en 900)."
        )
    local_used = [o for o in used_sources if o.is_local]
    if not base or not local_used:
        confidence = "baja"
    elif len(local_used) >= data.min_sources and not data.generic and (new_local or comparable_local):
        confidence = "alta"
    else:
        confidence = "media"
    if brand_new and base and confidence == "baja":
        confidence = "media"  # precio oficial de la marca: referencia firme, con la ganancia como supuesto
    if buy_box and base:
        confidence = "alta"  # precio ganador del catálogo: referencia oficial de Mercado Libre
    steps.append(f"Precisión del precio: {CONFIDENCE_LABELS[confidence]}.")
    return PricingResult(obs, reference_new, base, strategies, steps, reasons, confidence)
