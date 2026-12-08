"""Fase 4: investigación de precios y precio recomendado para cada producto identificado."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.claude import AgentError
from meli.agents.condition import identification_review_reasons
from meli.agents.research import (
    RESEARCH_MODES, ResearchAgent, ResearchOutcome, ResearchReport, normalize_url, research_mode,
)
from meli.agents.schemas import load_vision_result
from meli.catalog.attribute_values import normalize_value
from meli.catalog.client import CatalogClient
from meli.db.models import CatalogIdentification, PriceRecommendation, Product, ProductStatus, ResearchSource, VisionAnalysis
from meli.errors import MeliAPIError
from meli.catalog.matcher import norm
from meli.db.models import utcnow
from meli.db.session import as_utc
from meli.ingest.notes import pricing_inputs
from meli.orchestrator.questions import local_barcode, with_declared
from meli.pricing.engine import STRATEGY_LABELS, Observation, PricingInput, ars, calculate
from meli.pricing.exchange import ExchangeRateError, MepRateProvider
from meli.pricing.fees import FeeCalculator

log = logging.getLogger(__name__)


# Atributos que nunca se toman de la web: códigos e impuestos son del vendedor y su publicación
_NOT_FROM_WEB = {"GTIN", "EMPTY_GTIN_REASON", "VALUE_ADDED_TAX", "IMPORT_DUTY", "ITEM_CONDITION", "SELLER_SKU"}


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
        research_cache_hours: int = 72,
        import_factor: float = 1.0,
        import_margin_pct: float = 0.0,
        skip_with_buy_box: bool = True,
        economic_agent: ResearchAgent | None = None,
        default_mode: str = "intensa",
    ):
        self._agents = {"intensa": agent, "economica": economic_agent or agent}
        self._default_mode = research_mode(default_mode)
        self._import_factor = import_factor
        self._import_margin = import_margin_pct / 100
        self._skip_with_buy_box = skip_with_buy_box
        self._sessions = sessions
        self._agent = agent
        self._catalog = catalog
        self._fees = fees
        self._rates = rates
        self._min_sources = min_sources
        self._strategy = strategy
        self._shipping = shipping_cost
        self._min_confidence = min_attribute_confidence
        self._cache_ttl = timedelta(hours=research_cache_hours)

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
                idents = [i for i in p.identifications if i.fingerprint == p.fingerprint]
                if not idents:
                    continue
                current = [r for r in p.price_recommendations if r.fingerprint == p.fingerprint]
                if (not current or current[-1].pricing_inputs != pricing_inputs(p.seller_notes or {})
                        or current[-1].notes_hash != p.notes_hash
                        or as_utc(current[-1].created_at) < as_utc(idents[-1].created_at)):  # identificación más nueva
                    pending.append(p.id)
            return pending

    def price(self, product_id: int, fresh: bool = False, mode: str | None = None) -> PricingReport:
        """fresh=True: no reusa la investigación vigente (por ejemplo, después de mejorar la búsqueda).
        mode: intensa / economica (None = el modo por defecto de la configuración)."""
        mode = research_mode(mode, self._default_mode)
        with self._sessions() as session:
            product = session.get(Product, product_id)
            analysis = _current(session, VisionAnalysis, product)
            ident = _current(session, CatalogIdentification, product)
            if analysis is None or ident is None:
                return PricingReport(product_id, product.folder_path, product.status, message="Primero hay que analizar e identificar el producto.")
            if product.condition is None:
                return PricingReport(product_id, product.folder_path, product.status, message="Falta confirmar el estado del artículo (info.txt).")
            result = with_declared(load_vision_result(analysis.result), product.seller_notes or {}, local_barcode(product))
            base_reasons = (
                identification_review_reasons(result, self._min_confidence)
                + list(analysis.condition_decision.get("review_reasons", []))
                + list(ident.review_reasons)
            )
            notes = product.seller_notes or {}
            facts = {f: getattr(result, f).value for f in
                     ("product_type", "brand", "license", "model", "series_number", "variant", "version", "color",
                      "capacity", "size", "model_number", "barcode")}
            facts.update(
                catalog_name=ident.catalog_product_name if ident.catalog_product_id else None,
                condition=product.condition, cosmetic_grade=product.cosmetic_grade,
                unbranded=result.unbranded,
                # Medidas y material ayudan a encontrar parecidos; el costo nunca viaja a la IA
                seller_notes=notes.get("agent_text") or None,
                # Nivel 1: la misma búsqueda completa la ficha (sin búsquedas extra). Los artículos sin
                # marca no: sus medidas son únicas y las da el vendedor
                missing_attributes=[] if result.unbranded else [
                    m for m in ident.missing_required if m["id"] not in _NOT_FROM_WEB
                ],
            )
            identity = identity_key(product, ident, facts)
            ctx = dict(
                fingerprint=product.fingerprint, notes_hash=product.notes_hash, folder=product.folder_path, condition=product.condition,
                grade=product.cosmetic_grade, defects=[d.severity for d in result.condition.defects],
                catalog_product_id=ident.catalog_product_id, category_id=ident.category_id,
                cost=notes.get("cost"), weight=notes.get("weight_g"), generic=result.unbranded,
            )

        research = None if fresh else self._reusable_research(identity)
        if research is None and self._skip_with_buy_box and self._buy_box(ctx["catalog_product_id"]):
            # Coincidencia exacta con el catálogo y precio ganador de ML (API oficial, gratis): no hace
            # falta pagar una búsqueda web. Es el ahorro que da la foto del código de barras.
            research = ResearchOutcome(report=ResearchReport(
                observations=[], specs=[],
                summary="Coincidencia exacta con el catálogo: se usó el precio ganador de Mercado Libre y no se buscó en la web.",
            ), researched_at=utcnow().isoformat())
        if research is None:
            try:
                research = self._agents[mode].research(facts)
            except AgentError as exc:
                return self._save_error(product_id, str(exc))

        steps_extra: list[str] = []
        if research.reused_from:
            steps_extra.append(f"Se reutilizó la investigación de precios del {research.reused_from} (sin costo de IA).")
        reasons: list[str] = []
        observations = [
            Observation(
                source=f.source, url=f.url, price=f.price, currency=f.currency, condition=f.condition,
                exact_match=f.exact_match, product_title=f.product_title, mismatch_reason=f.mismatch_reason,
                local=f.is_argentina,
                verified=normalize_url(f.url) in research.search_urls, similar=f.similar, brand_store=f.brand_store,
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
            observations=observations, usd_rate=usd, min_sources=self._min_sources, generic=ctx["generic"],
            import_factor=self._import_factor, import_margin=self._import_margin,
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
            filled = self._apply_attributes(session, product_id, ctx["fingerprint"], research)
            if filled:
                steps_extra.append(
                    "Ficha completada con la búsqueda web: " + ", ".join(f"{n}: {v}" for n, v in filled) + "."
                )
            rec = PriceRecommendation(
                product_id=product_id, fingerprint=ctx["fingerprint"], model=research.model,
                research_mode=None if research.reused_from or not research.input_tokens else mode,
                exchange_rate=usd.to_dict() if usd else None, specs=verified_specs,
                steps=calc.steps + steps_extra, strategies=strategies, strategy=self._strategy,
                recommended_price=chosen["price"] if chosen else None, review_reasons=reasons,
                confidence=calc.confidence,
                pricing_inputs=pricing_inputs(notes), notes_hash=ctx["notes_hash"],
                summary=research.report.summary, input_tokens=research.input_tokens, output_tokens=research.output_tokens,
                cache_read_tokens=research.cache_read_tokens, cache_write_tokens=research.cache_write_tokens,
                web_searches=research.web_searches, identity_key=identity, research_reused=bool(research.reused_from),
                research={"report": research.report.model_dump(), "search_urls": sorted(research.search_urls),
                          "model": research.model,
                          # Fecha de la búsqueda real: un reuso no extiende el vencimiento
                          "researched_at": research.researched_at or utcnow().isoformat()},
            )
            rec.sources = [
                ResearchSource(
                    product_id=product_id, source=o.source, url=o.url, product_title=o.product_title or None,
                    condition=o.condition, original_price=o.price, currency=o.currency, exchange_rate=o.exchange_rate,
                    converted_price_ars=o.price_ars, used=o.used, discard_reason=o.discard_reason,
                    brand_store=o.brand_store or None,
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

    def needs_research(self, product_id: int) -> bool:
        """True si calcular el precio requiere una investigación nueva (paga); False si hay una vigente."""
        with self._sessions() as session:
            product = session.get(Product, product_id)
            analysis = _current(session, VisionAnalysis, product)
            ident = _current(session, CatalogIdentification, product)
            if analysis is None or ident is None or product.condition is None:
                return False
            # Igual que price(): con lo declarado (marca, número de colección), o la identidad no coincide
            # y se pediría pagar una investigación que ya está hecha
            result = with_declared(load_vision_result(analysis.result), product.seller_notes or {}, local_barcode(product))
            facts = {f: getattr(result, f).value for f in
                     ("brand", "license", "model", "series_number", "variant", "version", "color", "capacity", "size")}
            facts["unbranded"] = result.unbranded
            identity = identity_key(product, ident, facts)
            catalog_product_id = ident.catalog_product_id
        if self._skip_with_buy_box and self._buy_box(catalog_product_id):
            return False  # alcanza con el precio ganador del catálogo (gratis)
        return self._reusable_research(identity) is None

    @property
    def default_mode(self) -> str:
        return self._default_mode

    def estimated_research_cost(self, mode: str | None = None) -> float:
        """Costo promedio de una investigación nueva en ese modo, según el historial (o un valor de referencia)."""
        from meli.pricing.api_costs import Usage

        mode = research_mode(mode, self._default_mode)
        query = (select(PriceRecommendation).where(PriceRecommendation.research_reused.is_not(True))
                 .where(PriceRecommendation.input_tokens.is_not(None)))
        # Las investigaciones anteriores a los modos fueron todas intensas
        query = query.where(PriceRecommendation.research_mode == mode) if mode != "intensa" else query.where(
            (PriceRecommendation.research_mode == mode) | PriceRecommendation.research_mode.is_(None))
        with self._sessions() as session:
            recs = list(session.scalars(query.order_by(PriceRecommendation.id.desc()).limit(20)))
        costs = [Usage(r.input_tokens or 0, r.output_tokens or 0, r.cache_read_tokens or 0, r.cache_write_tokens or 0,
                       r.web_searches or 0).cost(r.model or "") for r in recs if (r.input_tokens or 0) > 0]
        return sum(costs) / len(costs) if costs else RESEARCH_MODES[mode].default_cost

    def _reusable_research(self, identity: str) -> ResearchOutcome | None:
        """La investigación más reciente del mismo producto, si no venció: se reusa sin pagar de nuevo."""
        if self._cache_ttl.total_seconds() <= 0:
            return None
        with self._sessions() as session:
            rec = session.scalars(
                select(PriceRecommendation)
                .where(PriceRecommendation.identity_key == identity, PriceRecommendation.research.is_not(None))
                .order_by(PriceRecommendation.id.desc())
            ).first()
            if rec is None:
                return None
            data = rec.research
            researched_at = as_utc(datetime.fromisoformat(data["researched_at"])) if data.get("researched_at") else as_utc(rec.created_at)
        if utcnow() - researched_at > self._cache_ttl:
            return None
        return ResearchOutcome(
            report=ResearchReport.model_validate(data["report"]), search_urls=set(data["search_urls"]),
            model=data.get("model", ""), reused_from=researched_at.strftime("%d/%m/%Y %H:%M"),
            researched_at=researched_at.isoformat(),
        )

    @staticmethod
    def _apply_attributes(session: Session, product_id: int, fingerprint: str, research: ResearchOutcome) -> list:
        """Incorpora a la ficha los atributos que trajo la investigación: URL verificada y valor válido."""
        ident = session.scalars(
            select(CatalogIdentification)
            .where(CatalogIdentification.product_id == product_id, CatalogIdentification.fingerprint == fingerprint)
            .order_by(CatalogIdentification.id.desc())
        ).first()
        if ident is None or not research.report.attributes:
            return []
        missing = {m["id"]: m for m in ident.missing_required}
        attributes = dict(ident.attributes or {})
        filled = []
        for finding in research.report.attributes:
            entry = missing.get(finding.id)
            if entry is None or finding.id in attributes or normalize_url(finding.url) not in research.search_urls:
                continue
            value = normalize_value(entry, finding.value)
            if value is None:
                continue
            attributes[finding.id] = {"name": entry["name"], "value": value, "source": "web", "url": finding.url}
            filled.append((entry["name"], value))
        if filled:
            ident.attributes = attributes  # objetos nuevos: SQLAlchemy detecta el cambio en JSON
            ident.missing_required = [m for m in ident.missing_required if m["id"] not in attributes]
        return filled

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


def identity_key(product: Product, ident: CatalogIdentification, facts: dict) -> str:
    """Qué producto es, para reusar investigaciones: catálogo > marca/modelo/variante > el propio artículo."""
    if ident.catalog_product_id:
        return f"catalogo:{ident.catalog_product_id}"
    if facts.get("unbranded") or not (facts.get("brand") or facts.get("model")):
        # Único: se reusa solo para el mismo artículo con las mismas notas (medidas, material)
        return f"articulo:{product.id}:{product.fingerprint}:{product.notes_hash}"
    fields = ("brand", "license", "model", "series_number", "variant", "version", "color", "capacity", "size")
    return "producto:" + "|".join(norm(facts.get(f)) for f in fields)
