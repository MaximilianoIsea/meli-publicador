"""Gasto de IA estimado y tope diario (AI_DAILY_BUDGET_USD).

El gasto sale de los tokens guardados: análisis de fotos, investigaciones nuevas (las reusadas no
cuestan) y redacción de publicaciones. Es una estimación con precios de lista; la factura real
está en console.anthropic.com.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import Listing, PriceRecommendation, QuestionDraft, VisionAnalysis
from meli.db.session import as_utc
from meli.pricing.api_costs import Usage


@dataclass
class Spend:
    vision: float
    research: float
    listing: float
    searches: int

    @property
    def total(self) -> float:
        return self.vision + self.research + self.listing


def today_start() -> datetime:
    """Medianoche local, en UTC (el "día" del tope es el del vendedor)."""
    return datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def spent(sessions: sessionmaker[Session], since: datetime | None = None) -> Spend:
    def after(rows):
        return [r for r in rows if since is None or as_utc(r.created_at) >= since]

    with sessions() as session:
        analyses = after(session.scalars(select(VisionAnalysis)))
        recs = [r for r in after(session.scalars(select(PriceRecommendation))) if not r.research_reused]
        listings = [l for l in after(session.scalars(select(Listing))) if l.input_tokens]
        listings += [d for d in after(session.scalars(select(QuestionDraft))) if d.input_tokens]  # respuestas sugeridas
    return Spend(
        vision=sum(Usage(a.input_tokens or 0, a.output_tokens or 0).cost(a.model) for a in analyses),
        research=sum(Usage(r.input_tokens or 0, r.output_tokens or 0, r.cache_read_tokens or 0,
                           r.cache_write_tokens or 0, r.web_searches or 0).cost(r.model or "") for r in recs),
        listing=sum(Usage(l.input_tokens or 0, l.output_tokens or 0).cost(l.model or "") for l in listings),
        searches=sum(r.web_searches or 0 for r in recs),
    )


@dataclass
class BudgetCheck:
    spent_today: float
    budget: float
    estimate: float

    @property
    def over(self) -> bool:
        return self.budget > 0 and self.spent_today + self.estimate > self.budget

    def message(self) -> str:
        return (f"Hoy llevás US$ {self.spent_today:.2f} de un tope de US$ {self.budget:.2f}; esto suma ≈ US$ "
                f"{self.estimate:.2f}.")


def check_budget(sessions: sessionmaker[Session], budget: float, estimate: float) -> BudgetCheck:
    return BudgetCheck(spent(sessions, today_start()).total, budget, estimate)


def average_vision_cost(sessions: sessionmaker[Session], fallback: float = 0.08) -> float:
    with sessions() as session:
        rows = list(session.scalars(select(VisionAnalysis).order_by(VisionAnalysis.id.desc()).limit(20)))
    costs = [Usage(a.input_tokens or 0, a.output_tokens or 0).cost(a.model) for a in rows if a.input_tokens]
    return sum(costs) / len(costs) if costs else fallback
