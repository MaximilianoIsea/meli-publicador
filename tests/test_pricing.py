"""Fase 4: orquestación del precio (investigación + motor + comisiones)."""

from contextlib import contextmanager

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from helpers import assessment, vision_result
from meli.agents.claude import AgentError
from meli.agents.research import ResearchOutcome, ResearchReport, normalize_url
from meli.db.models import PriceRecommendation, Product, ProductStatus, ResearchSource
from meli.errors import MeliAPIError
from meli.orchestrator.pricing import ProductPricer
from meli.pricing.exchange import ExchangeRate, ExchangeRateError
from meli.pricing.fees import FeeQuote
from test_catalog import SONY_BLACK
from test_identification import FakeCatalog, analyzed_product, identifier, root, sessions  # noqa: F401

MEP = ExchangeRate("USD", 1536.0, "dolarapi.com (dólar bolsa / MEP, venta)", "2026-10-15T20:57:00Z")

FINDINGS = [
    {"source": "Tienda A", "url": "https://tienda-a.example/xm5", "product_title": "Sony WH-1000XM5", "price": 699999,
     "currency": "ARS", "is_argentina": True, "condition": "new", "exact_match": True, "mismatch_reason": None},
    {"source": "Tienda B", "url": "https://tienda-b.example/xm5", "product_title": "Sony WH-1000XM5", "price": 649000,
     "currency": "ARS", "is_argentina": True, "condition": "new", "exact_match": True, "mismatch_reason": None},
    {"source": "Tienda C", "url": "https://tienda-c.example/xm4", "product_title": "Sony WH-1000XM4", "price": 289000,
     "currency": "ARS", "is_argentina": True, "condition": "new", "exact_match": False, "mismatch_reason": "Es el modelo anterior"},
    {"source": "Marketplace", "url": "https://market.example/usado", "product_title": "Sony WH-1000XM5 usado", "price": 248,
     "currency": "USD", "is_argentina": False, "condition": "used", "exact_match": True, "mismatch_reason": None},
    {"source": "Inventada", "url": "https://inventada.example/x", "product_title": "Sony WH-1000XM5", "price": 1000,
     "currency": "ARS", "is_argentina": True, "condition": "new", "exact_match": True, "mismatch_reason": None},
]


class FakeResearch:
    def __init__(self, findings=FINDINGS, error=None):
        self.findings, self.error, self.facts = findings, error, None

    def research(self, facts):
        self.facts = facts
        if self.error:
            raise AgentError(self.error)
        report = ResearchReport(observations=self.findings,
                                specs=[{"name": "Batería", "value": "30 h", "url": "https://tienda-a.example/xm5"}],
                                summary="Precios locales de nuevo y un usado internacional.")
        searched = {normalize_url(f["url"]) for f in self.findings if "inventada" not in f["url"]}
        return ResearchOutcome(report, searched, "claude-opus-5-5", 5000, 800)


class FakeFees:
    listing_type = "gold_special"

    def __init__(self, error=False):
        self.error, self.calls = error, []

    def quote(self, price, category_id, weight):
        self.calls.append((price, category_id, weight))
        if self.error:
            raise MeliAPIError("GET", "/sites/MLA/listing_prices", 403, "forbidden", "no")
        return FeeQuote(price, round(price * 0.15), 15, 0, weight is not None)


class FakeRates:
    def __init__(self, fail=False):
        self.fail = fail

    def usd(self):
        if self.fail:
            raise ExchangeRateError("No se pudo obtener la cotización del dólar MEP: timeout")
        return MEP


class CatalogWithBuyBox(FakeCatalog):
    def product(self, product_id):
        return {"id": product_id, "buy_box_winner": {"item_id": "MLA9", "price": 640000, "currency_id": "ARS", "condition": "new"}}


def identified(sessions, root, notes="estado: usado\ncosto: 200000\npeso: 800 g", result=None):  # noqa: F811
    pid = analyzed_product(sessions, root, result or vision_result(), notes=notes)
    identifier(sessions, CatalogWithBuyBox(by_text=[SONY_BLACK])).identify(pid)
    return pid


def pricer(sessions, research=None, fees=None, rates=None, catalog=None, strategy="equilibrado", shipping=0,  # noqa: F811
           skip_with_buy_box=False):
    return ProductPricer(sessions, research or FakeResearch(), catalog or CatalogWithBuyBox(), fees or FakeFees(),
                         rates or FakeRates(), min_sources=2, strategy=strategy, shipping_cost=shipping,
                         min_attribute_confidence=0.7, skip_with_buy_box=skip_with_buy_box)


def recommendation(sessions, pid) -> PriceRecommendation:  # noqa: F811
    with sessions() as session:
        rec = session.scalars(select(PriceRecommendation).where(PriceRecommendation.product_id == pid)).one()
        rec.sources  # carga
        return rec


@pytest.mark.smoke
def test_identified_used_product_gets_a_recommended_price(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    research = FakeResearch()

    report = pricer(sessions, research=research).price(pid)

    assert report.status == ProductStatus.PRICED
    rec = recommendation(sessions, pid)
    assert rec.recommended_price == rec.strategies["equilibrado"]["price"]
    assert set(rec.strategies) == {"rapido", "equilibrado", "maximo"}
    chosen = rec.strategies["equilibrado"]
    assert chosen["fee"] == round(chosen["price"] * 0.15)
    assert chosen["net"] == chosen["price"] - chosen["fee"]
    assert chosen["margin"] == chosen["net"] - 200000
    assert rec.exchange_rate["rate"] == 1536
    assert research.facts["brand"] == "Sony" and research.facts["condition"] == "used"
    assert "costo" not in str(research.facts)  # el costo no viaja a la IA


def test_sources_are_stored_with_status_and_reason(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    pricer(sessions).price(pid)
    sources = {s.source: s for s in recommendation(sessions, pid).sources}
    assert sources["Tienda A"].used
    assert sources["Tienda C"].discard_reason == "Es el modelo anterior"
    assert "no apareció" in sources["Inventada"].discard_reason
    usd = sources["Marketplace"]
    assert (usd.currency, usd.exchange_rate, usd.converted_price_ars) == ("USD", 1536, 248 * 1536)
    assert sources["Catálogo de ML: precio ganador (API)"].original_price == 640000


def test_weight_goes_to_fees_and_specs_are_kept_when_verified(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    fees = FakeFees()
    pricer(sessions, fees=fees).price(pid)
    assert {c[1:] for c in fees.calls} == {("MLA3697", 800)}
    assert recommendation(sessions, pid).specs[0]["name"] == "Batería"


def test_selling_below_cost_needs_review(sessions, root):  # noqa: F811
    pid = identified(sessions, root, notes="estado: usado\ncosto: 900000")
    report = pricer(sessions).price(pid)
    assert report.status == ProductStatus.NEEDS_REVIEW
    with sessions() as session:
        assert any("menos que tu costo" in r for r in session.get(Product, pid).review_reasons)


def test_missing_exchange_rate_drops_usd_and_asks_review(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    pricer(sessions, rates=FakeRates(fail=True)).price(pid)
    rec = recommendation(sessions, pid)
    assert any("dólar MEP" in r for r in rec.review_reasons)
    assert rec.exchange_rate is None


def test_fee_api_error_keeps_price_without_net(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    pricer(sessions, fees=FakeFees(error=True)).price(pid)
    rec = recommendation(sessions, pid)
    assert rec.recommended_price and rec.strategies["equilibrado"]["net"] is None
    assert any("comisión" in s for s in rec.steps)


def test_research_error_is_saved(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    report = pricer(sessions, research=FakeResearch(error="No hay conexión con la API de Anthropic.")).price(pid)
    assert report.message == "No hay conexión con la API de Anthropic."
    with sessions() as session:
        assert session.get(Product, pid).last_error == report.message


def test_unconfirmed_condition_is_not_priced(sessions, root):  # noqa: F811
    result = vision_result(condition=assessment("new", 0.95, packaging="abierto_completo"))
    pid = identified(sessions, root, notes="notas: x", result=result)
    pr = pricer(sessions)
    assert pid not in pr.pending_ids()
    assert "Falta confirmar el estado" in pr.price(pid).message


def test_pending_ids_once_per_version(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    pr = pricer(sessions)
    assert pr.pending_ids() == [pid]
    pr.price(pid)
    assert pr.pending_ids() == []


def test_price_command_and_show(sessions, root, monkeypatch):  # noqa: F811
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    pid = identified(sessions, root)
    settings = Settings(_env_file=None, database_url=str(sessions.kw["bind"].url), products_dir=root)

    @contextmanager
    def fake_open(s):
        yield pricer(sessions)

    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "open_pricer", fake_open)
    runner = CliRunner()

    result = runner.invoke(app, ["price", "--si"])
    assert result.exit_code == 0, result.output
    assert "Con precio" in result.output

    shown = runner.invoke(app, ["show", str(pid)])
    assert "→ Equilibrado" in shown.output
    assert "recibís" in shown.output and "margen" in shown.output
    assert "Descartado: Es el modelo anterior" in shown.output
    assert "Dólar MEP: $ 1.536" in shown.output


def test_price_without_anthropic_credentials_explains(tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/x.db", products_dir=tmp_path / "p")
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "has_anthropic_credentials", lambda s: False)
    assert "API key de Anthropic" in CliRunner().invoke(app, ["price"]).output
