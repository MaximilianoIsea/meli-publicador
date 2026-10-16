"""Fase 4: investigación de precios y precio recomendado para cada producto identificado."""

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.claude import AgentError
from meli.agents.condition import identification_review_reasons
from meli.agents.research import ResearchAgent, normalize_url
from meli.agents.schemas import VisionResult
from meli.catalog.client import CatalogClient
from meli.db.models import CatalogIdentification, PriceRecommendation, Product, ProductStatus, ResearchSource, VisionAnalysis
from meli.errors import MeliAPIError
from meli.ingest.notes import pricing_inputs
from meli.pricing.engine import STRATEGY_LABELS, Observation, PricingInput, ars, calculate
from meli.pricing.exchange import ExchangeRateError, MepRateProvider
from meli.pricing.fees import FeeCalculator

log = logging.getLogger(__name__)


@dataclass
class PricingReport:
    product_id: int
    folder: str
    status: str
    price: float | None = None
    message: str = ""


def _current(session: Session, model, product: Product):
    return session.scalars(
        select(model).where(model.product_id == product.id, model.fingerprint == product.fingerprint).order_by(model.id.desc())
    ).first()


class ProductPricer:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        agent: ResearchAgent,
        catalog: CatalogClient,
        fees: FeeCalculator,
        rates: MepRateProvider,
        *,
        min_sources: int,
        strategy: str,
        shipping_cost: float,
        min_attribute_confidence: float,
    ):
        self._sessions = sessions
        self._agent = agent
        self._catalog = catalog
        self._fees = fees
        self._rates = rates
        self._min_sources = min_sources
        self._strategy = strategy
        self._shipping = shipping_cost
        self._min_confidence = min_attribute_confidence

    def pending_ids(self) -> list[int]:
        """Identificados (en su versión actual) con estado decidido y sin precio calculado,
        o con precio calculado para otro costo o peso."""
        with self._sessions() as session:
            products = session.scalars(
                select(Product)
                .where(Product.status.in_([ProductStatus.IDENTIFIED, ProductStatus.NEEDS_REVIEW, ProductStatus.PRICED]))
                .where(Product.condition.is_not(None))
                .order_by(Product.id)
            )
            pending = []
            for p in products:
                if not any(i.fingerprint == p.fingerprint for i in p.identifications):
                    continue
                current = [r for r in p.price_recommendations if r.fingerprint == p.fingerprint]
                if not current or current[-1].pricing_inputs != pricing_inputs(p.seller_notes or {}):
                    pending.append(p.id)
            return pending

    def price(self, product_id: int) -> PricingReport:
        with self._sessions() as session:
            product = session.get(Product, product_id)
            analysis = _current(session, VisionAnalysis, product)
            ident = _current(session, CatalogIdentification, product)
            if analysis is None or ident is None:
                return PricingReport(product_id, product.folder_path, product.status, message="Primero hay que analizar e identificar el producto.")
            if product.condition is None:
                return PricingReport(product_id, product.folder_path, product.status, message="Falta confirmar el estado del artículo (info.txt).")
            result = VisionResult.model_validate(analysis.result)
            base_reasons = (
                identification_review_reasons(result, self._min_confidence)
                + list(analysis.condition_decision.get("review_reasons", []))
                + list(ident.review_reasons)
            )
            notes = product.seller_notes or {}
            facts = {f: getattr(result, f).value for f in
                     ("product_type", "brand", "model", "variant", "version", "color", "capacity", "size", "model_number", "barcode")}
            facts.update(
                catalog_name=ident.catalog_product_name if ident.catalog_product_id else None,
                condition=product.condition, cosmetic_grade=product.cosmetic_grade,
            )
            ctx = dict(
                fingerprint=product.fingerprint, folder=product.folder_path, condition=product.condition,
                grade=product.cosmetic_grade, defects=[d.severity for d in result.condition.defects],
                catalog_product_id=ident.catalog_product_id, category_id=ident.category_id,
                cost=notes.get("cost"), weight=notes.get("weight_g"),
            )

        try:
            research = self._agent.research(facts)
        except AgentError as exc:
            return self._save_error(product_id, str(exc))

        steps_extra: list[str] = []
        reasons: list[str] = []
        observations = [
            Observation(
                source=f.source, url=f.url, price=f.price, currency=f.currency, condition=f.condition,
                exact_match=f.exact_match, product_title=f.product_title, mismatch_reason=f.mismatch_reason,
                local=f.is_argentina,
                verified=normalize_url(f.url) in research.search_urls,
            )
            for f in research.report.observations
        ]
        buy_box = self._buy_box(ctx["catalog_product_id"])
        if buy_box:
            observations.append(buy_box)

        try:
            usd = self._rates.usd()
        except ExchangeRateError as exc:
            usd = None
            if any(o.currency == "USD" for o in observations):
                reasons.append(f"{exc} Los precios en dólares no se usaron.")

        calc = calculate(PricingInput(
            condition=ctx["condition"], cosmetic_grade=ctx["grade"], defect_severities=ctx["defects"],
            observations=observations, usd_rate=usd, min_sources=self._min_sources,
        ))
        reasons += calc.review_reasons

        strategies: dict[str, dict] = {}
        for name, price in calc.strategies.items():
            entry = {"label": STRATEGY_LABELS[name], "price": price, "fee": None, "fee_exact": None,
                     "shipping": self._shipping, "net": None, "margin": None}
            if ctx["category_id"]:
                try:
                    quote = self._fees.quote(price, ctx["category_id"], ctx["weight"])
                    entry.update(fee=quote.sale_fee, fee_exact=quote.exact,
                                 net=round(price - quote.sale_fee - self._shipping, 2))
                    if ctx["cost"]:
                        entry["margin"] = round(entry["net"] - ctx["cost"], 2)
                except MeliAPIError as exc:
                    steps_extra.append(f"No se pudo consultar la comisión de Mercado Libre ({exc.status_code}).")
            strategies[name] = entry

        chosen = strategies.get(self._strategy) or strategies.get("equilibrado")
        if chosen and chosen["fee"] is not None:
            steps_extra.append(
                f"Comisión de Mercado Libre ({self._fees.listing_type}) para {ars(chosen['price'])}: {ars(chosen['fee'])}"
                + ("" if chosen["fee_exact"] else " (cargo fijo aproximado: agregá 'peso:' en info.txt para el valor exacto)")
                + (f"; envío a tu cargo {ars(self._shipping)}" if self._shipping else "")
                + f". Recibís {ars(chosen['net'])}."
            )
            if chosen["margin"] is not None and chosen["margin"] < 0:
                reasons.append(f"Con el precio recomendado recibís menos que tu costo (margen {ars(chosen['margin'])}).")
        verified_specs = [s.model_dump() for s in research.report.specs if normalize_url(s.url) in research.search_urls]

        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            rec = PriceRecommendation(
                product_id=product_id, fingerprint=ctx["fingerprint"], model=research.model,
                exchange_rate=usd.to_dict() if usd else None, specs=verified_specs,
                steps=calc.steps + steps_extra, strategies=strategies, strategy=self._strategy,
                recommended_price=chosen["price"] if chosen else None, review_reasons=reasons,
                pricing_inputs=pricing_inputs(notes),
                summary=research.report.summary, input_tokens=research.input_tokens, output_tokens=research.output_tokens,
            )
            rec.sources = [
                ResearchSource(
                    product_id=product_id, source=o.source, url=o.url, product_title=o.product_title or None,
                    condition=o.condition, original_price=o.price, currency=o.currency, exchange_rate=o.exchange_rate,
                    converted_price_ars=o.price_ars, used=o.used, discard_reason=o.discard_reason,
                )
                for o in calc.observations
            ]
            session.add(rec)
            if product.fingerprint != ctx["fingerprint"]:
                return PricingReport(product_id, ctx["folder"], product.status, message="La carpeta cambió durante la investigación.")
            product.review_reasons = base_reasons + reasons
            product.last_error = None
            product.status = ProductStatus.NEEDS_REVIEW if product.review_reasons else ProductStatus.PRICED
            return PricingReport(product_id, ctx["folder"], product.status, rec.recommended_price)

    def _buy_box(self, catalog_product_id: str | None) -> Observation | None:
        """Precio ganador del catálogo de ML (API oficial), solo con coincidencia exacta."""
        if not catalog_product_id:
            return None
        try:
            winner = (self._catalog.product(catalog_product_id) or {}).get("buy_box_winner")
        except MeliAPIError as exc:
            log.warning("buy_box_unavailable", extra={"status": exc.status_code})
            return None
        if not winner or not winner.get("price"):
            return None
        return Observation(
            source="Catálogo de ML: precio ganador (API)", url=None,
            price=float(winner["price"]), currency=winner.get("currency_id", "ARS"),
            condition=winner.get("condition", "new"), exact_match=True, official=True,
            product_title=f"Producto de catálogo {catalog_product_id}",
        )

    def _save_error(self, product_id: int, message: str) -> PricingReport:
        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            product.last_error = message
            return PricingReport(product_id, product.folder_path, product.status, message=message)
