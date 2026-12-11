"""Reglas del monitor (código puro): compara dos revisiones y decide alertas y propuestas de precio.

- Estado: pausada, en revisión (moderación), cerrada o inactiva → alerta.
- Stock: sin unidades → alerta (se puede sumar stock desde el panel o la terminal).
- Ventas y preguntas nuevas → aviso.
- Calidad: si baja 10 puntos o más → alerta.
- Visitas: una publicación con más de N días y sin visitas en 30 días → aviso.
- Mercado: si la referencia (precio para ganar en catálogo o referencia de precios de ML) se aleja
  más de MONITOR_MARKET_ALERT_PCT del precio actual → alerta y propuesta de precio. La propuesta
  marca si queda dentro de tus límites: afuera, solo se aplica con tu aprobación explícita.
Las alertas no se repiten en cada revisión: solo cuando algo cambió.
"""

from dataclasses import dataclass, field

from meli.pricing.engine import ars, round_price

URGENT, WARN, INFO = "urgente", "aviso", "info"
STATUS_TEXT = {"paused": "pausada", "under_review": "en revisión por Mercado Libre", "closed": "cerrada",
               "inactive": "inactiva", "active": "activa"}


@dataclass
class Snap:
    status: str
    sub_status: list[str] = field(default_factory=list)
    price: float | None = None
    regular_price: float | None = None
    available_quantity: int | None = None
    sold_quantity: int | None = None
    visits_30d: int | None = None
    quality_score: int | None = None
    reference_price: float | None = None
    price_to_win: float | None = None
    unanswered_questions: int = 0

    @property
    def market_reference(self) -> tuple[float | None, str]:
        if self.price_to_win:
            return self.price_to_win, "precio para ganar en el catálogo"
        if self.reference_price:
            return self.reference_price, "referencia de precios de Mercado Libre"
        return None, ""


@dataclass
class AlertSpec:
    kind: str
    severity: str
    message: str
    data: dict = field(default_factory=dict)


@dataclass
class ProposalSpec:
    proposed: float
    reason: str
    source: str
    within_limits: bool


# Motivo de la pausa o del aviso, como lo informa Mercado Libre (sub_status del ítem)
SUB_STATUS_TEXT = {"out_of_stock": "sin stock", "warning": "con advertencias de Mercado Libre",
                   "waiting_for_patch": "esperando una corrección", "picture_download_pending": "procesando las fotos",
                   "suspended": "suspendida", "freezed": "congelada", "held": "retenida", "deleted": "eliminada",
                   "expired": "vencida", "banned": "dada de baja por Mercado Libre"}

def translate_alert(message: str) -> str:
    """Alertas guardadas antes de traducir los motivos de Mercado Libre (ej. "(out_of_stock)")."""
    for code, text in SUB_STATUS_TEXT.items():
        message = message.replace(f"({code})", f"({text})").replace(f", {code}", f", {text}")
    return message

def evaluate(prev: Snap | None, cur: Snap, *, floor: float | None, ceiling: float | None, alert_pct: float,
             age_days: float, no_visits_days: int) -> tuple[list[AlertSpec], ProposalSpec | None]:
    alerts: list[AlertSpec] = []

    new_sub = set(cur.sub_status) - set(prev.sub_status if prev else [])
    status_changed = prev is not None and prev.status != cur.status
    if status_changed and cur.status == "active" and not new_sub:
        alerts.append(AlertSpec("estado", INFO, "La publicación volvió a estar activa."))
    elif (prev is None and (cur.status != "active" or cur.sub_status)) or (prev is not None and (status_changed or new_sub)):
        detail = f" ({', '.join(SUB_STATUS_TEXT.get(s, s) for s in cur.sub_status)})" if cur.sub_status else ""
        severity = URGENT if cur.status in ("under_review", "inactive") or "warning" in cur.sub_status else WARN
        alerts.append(AlertSpec("estado", severity, f"La publicación está {STATUS_TEXT.get(cur.status, cur.status)}{detail}.",
                                {"status": cur.status, "sub_status": cur.sub_status}))

    if cur.available_quantity == 0 and (prev is None or prev.available_quantity != 0):
        alerts.append(AlertSpec("sin_stock", WARN, "Sin stock: si tenés más unidades, sumalas para que no se pause."))

    if prev and cur.sold_quantity is not None and prev.sold_quantity is not None and cur.sold_quantity > prev.sold_quantity:
        sold = cur.sold_quantity - prev.sold_quantity
        alerts.append(AlertSpec("venta", INFO, f"Vendiste {sold} unidad(es) (total: {cur.sold_quantity}).", {"sold": sold}))

    if cur.unanswered_questions and (prev is None or cur.unanswered_questions > prev.unanswered_questions):
        alerts.append(AlertSpec("pregunta", WARN, f"Tenés {cur.unanswered_questions} pregunta(s) sin responder: "
                                                  "responder rápido ayuda a vender."))

    if prev and prev.quality_score is not None and cur.quality_score is not None and prev.quality_score - cur.quality_score >= 10:
        alerts.append(AlertSpec("calidad", WARN, f"La calidad bajó de {prev.quality_score} a {cur.quality_score}: "
                                                 "revisá qué falta en la publicación."))

    if age_days >= no_visits_days and cur.visits_30d == 0 and (prev is None or prev.visits_30d != 0):
        alerts.append(AlertSpec("visitas", WARN, "Sin visitas en los últimos 30 días: revisá el precio, las fotos o el nombre."))

    proposal = None
    reference, source = cur.market_reference
    if reference and cur.price:
        diff = (reference - cur.price) / cur.price * 100
        prev_reference = prev.market_reference[0] if prev else None
        changed = prev_reference is None or abs(reference - prev_reference) / prev_reference > 0.01
        if abs(diff) > alert_pct and changed:
            direction = "más alto" if diff > 0 else "más bajo"
            alerts.append(AlertSpec("mercado", WARN, f"El mercado está {abs(diff):.0f} % {direction} que tu precio "
                                                     f"({source}: {ars(reference)}; tu precio: {ars(cur.price)}).",
                                    {"reference": reference, "diff_pct": round(diff, 1)}))
            proposed = round_price(reference)
            if floor is not None and proposed < floor <= reference:
                proposed = round_price(reference + 1000)  # el redondeo a ...900 no puede sacarla de tus límites
            within = (floor is None or proposed >= floor) and (ceiling is None or proposed <= ceiling)
            reason = f"{source[0].upper()}{source[1:]}: {ars(reference)} ({diff:+.0f} %)."
            proposal = ProposalSpec(proposed, reason, source, within)
        if prev_reference and abs(reference - prev_reference) / prev_reference * 100 > alert_pct:
            move = (reference - prev_reference) / prev_reference * 100
            alerts.append(AlertSpec("mercado", INFO, f"El mercado se movió {move:+.0f} % desde la revisión anterior."))
    return alerts, proposal
