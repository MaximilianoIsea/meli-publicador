"""Fase 10: datos del dashboard, armados solo desde la base (sin llamar a la API al abrir la página).

- Ventas: aumentos de "vendidos" entre revisiones del monitor, al precio de esa revisión (es una
  estimación: el detalle exacto de cada venta está en Mercado Libre).
- Visitas: la serie diaria que guarda el monitor (time_window) de cada publicación.
- Gasto de IA: tokens guardados de análisis, investigaciones nuevas y redacciones, por día.
- Etapas: los productos según dónde están en el flujo.
Todas las fechas son del día local del vendedor.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import (
    ItemSnapshot,
    Listing,
    MonitoredItem,
    PriceRecommendation,
    Product,
    ProductStatus,
    QuestionDraft,
    VisionAnalysis,
)
from meli.db.session import as_utc
from meli.pricing.api_costs import Usage

RANGES = (7, 30, 90)
STAGES = (
    ("Por analizar", (ProductStatus.PENDING_ANALYSIS, ProductStatus.ANALYSIS_ERROR)),
    ("Falta información", (ProductStatus.MISSING_INFO,)),
    ("Identificado", (ProductStatus.ANALYZED, ProductStatus.IDENTIFIED, ProductStatus.NEEDS_REVIEW)),
    ("Con precio", (ProductStatus.PRICED,)),
    ("Borrador", (ProductStatus.DRAFT,)),
    ("Publicado", (ProductStatus.PUBLISHED,)),
)
SPEND_KINDS = (("fotos", "Análisis de fotos"), ("precios", "Investigación de precios"), ("textos", "Textos y respuestas"))


def local_day(moment: datetime) -> date:
    return as_utc(moment).astimezone().date()


@dataclass
class Period:
    sold: int = 0
    revenue: float = 0.0
    visits: int = 0
    spend: float = 0.0

    @property
    def conversion(self) -> float | None:
        return self.sold / self.visits * 100 if self.visits else None


@dataclass
class ItemRow:
    item_id: str
    title: str
    permalink: str | None
    status: str
    price: float | None
    reference: float | None
    visits: int
    daily: list[int]
    sold_total: int
    sold_period: int
    quality: int | None
    quality_estimate: int | None

    @property
    def conversion(self) -> float | None:
        return self.sold_period / self.visits * 100 if self.visits else None


@dataclass
class Dashboard:
    days: int
    dates: list[date]
    current: Period
    previous: Period
    active: int
    visits_series: list[int]
    spend_series: dict[str, list[float]]
    sales_series: list[int]
    stages: list[tuple[str, int]]
    items: list[ItemRow] = field(default_factory=list)
    budget: float = 0.0


def build(sessions: sessionmaker[Session], days: int, budget: float = 0.0, today: date | None = None) -> Dashboard:
    days = days if days in RANGES else 30
    today = today or datetime.now().astimezone().date()
    dates = [today - timedelta(days=days - 1 - i) for i in range(days)]
    prev_dates = {d - timedelta(days=days) for d in dates}
    in_range, index = set(dates), {d: i for i, d in enumerate(dates)}

    current, previous = Period(), Period()
    visits_series, sales_series = [0] * days, [0] * days
    spend_series = {kind: [0.0] * days for kind, _ in SPEND_KINDS}
    items: list[ItemRow] = []

    with sessions() as session:
        monitored = session.scalars(select(MonitoredItem).order_by(MonitoredItem.title)).all()
        active = 0
        for it in monitored:
            snaps = session.scalars(select(ItemSnapshot).where(ItemSnapshot.item_id == it.item_id)
                                    .order_by(ItemSnapshot.taken_at, ItemSnapshot.id)).all()
            last = snaps[-1] if snaps else None
            active += bool(last and last.status == "active")
            sold_period = 0
            for before, after in zip(snaps, snaps[1:]):
                if after.sold_quantity is None or before.sold_quantity is None or after.sold_quantity <= before.sold_quantity:
                    continue
                units, day = after.sold_quantity - before.sold_quantity, local_day(after.taken_at)
                money = units * (after.price or 0)
                if day in in_range:
                    current.sold, current.revenue, sold_period = current.sold + units, current.revenue + money, sold_period + units
                    sales_series[index[day]] += units
                elif day in prev_dates:
                    previous.sold, previous.revenue = previous.sold + units, previous.revenue + money
            daily_map = {date.fromisoformat(k): v for k, v in (it.visits_daily or {}).items()}
            daily = [daily_map.get(d, 0) for d in dates]
            for i, v in enumerate(daily):
                visits_series[i] += v
            item_visits = sum(daily)
            current.visits += item_visits
            previous.visits += sum(v for d, v in daily_map.items() if d in prev_dates)
            items.append(ItemRow(
                item_id=it.item_id, title=it.title, permalink=it.permalink, status=last.status if last else "sin revisar",
                price=last.price if last else None, reference=(last.price_to_win or last.reference_price) if last else None,
                visits=item_visits, daily=daily, sold_total=(last.sold_quantity or 0) if last else 0, sold_period=sold_period,
                quality=last.quality_score if last else None, quality_estimate=it.quality_estimate,
            ))

        def add_spend(moment, kind: str, cost: float) -> None:
            day = local_day(moment)
            if day in in_range:
                spend_series[kind][index[day]] += cost
                current.spend += cost
            elif day in prev_dates:
                previous.spend += cost

        for a in session.scalars(select(VisionAnalysis)):
            add_spend(a.created_at, "fotos", Usage(a.input_tokens or 0, a.output_tokens or 0).cost(a.model))
        for r in session.scalars(select(PriceRecommendation).where(PriceRecommendation.research_reused.is_not(True))):
            add_spend(r.created_at, "precios", Usage(r.input_tokens or 0, r.output_tokens or 0, r.cache_read_tokens or 0,
                                                     r.cache_write_tokens or 0, r.web_searches or 0).cost(r.model or ""))
        for l in session.scalars(select(Listing).where(Listing.input_tokens.is_not(None))):
            add_spend(l.created_at, "textos", Usage(l.input_tokens or 0, l.output_tokens or 0).cost(l.model or ""))
        for q in session.scalars(select(QuestionDraft).where(QuestionDraft.input_tokens.is_not(None))):
            add_spend(q.created_at, "textos", Usage(q.input_tokens or 0, q.output_tokens or 0).cost(q.model or ""))

        counts: dict[str, int] = defaultdict(int)
        for status in session.scalars(select(Product.status)):
            counts[status] += 1
        stages = [(name, sum(counts[s] for s in statuses)) for name, statuses in STAGES]

    return Dashboard(days, dates, current, previous, active, visits_series, spend_series, sales_series, stages,
                     sorted(items, key=lambda r: (-r.visits, r.title)), budget)
