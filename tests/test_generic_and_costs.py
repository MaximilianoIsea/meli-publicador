"""Artículos sin marca, coleccionables, mensajes de estado y reducción de costos de investigación."""

import json
from datetime import timedelta

import anthropic
import httpx2
import pytest
from anthropic import DefaultHttpxClient
from sqlalchemy import select
from typer.testing import CliRunner

from helpers import assessment, detected, vision_result
from meli.agents.condition import ConditionPolicy, identification_review_reasons, overall_confidence
from meli.agents.research import ResearchAgent, ResearchOutcome, ResearchReport, describe_product
from meli.agents.schemas import load_vision_result
from meli.catalog.matcher import NOT_APPLICABLE, PROBABLE, match
from meli.db.models import PriceRecommendation, Product, utcnow
from meli.orchestrator.identification import catalog_query, category_query
from meli.pricing.engine import Observation, PricingInput, calculate
from meli.pricing.exchange import ExchangeRate
from test_catalog import SONY_BLACK
from test_identification import FakeCatalog, analyzed_product, identifier, root, sessions  # noqa: F401
from test_pricing import FakeResearch, identified, pricer

NONE = detected(None, 0.0, "no se ve")
MESA = vision_result(product_type=detected("Mesa de luz"), brand=NONE, model=NONE, model_number=NONE, unbranded=True,
                     condition=assessment("used", 0.8, grade="bueno"))
FUNKO = vision_result(product_type=detected("Figura coleccionable"), brand=detected("Funko"), license=detected("Marvel"),
                      model=detected("War Machine"), series_number=detected("128"), model_number=NONE, color=NONE)


# --- sin marca --------------------------------------------------------------
def test_unbranded_item_only_needs_product_type():
    assert identification_review_reasons(MESA, 0.7) == []
    assert overall_confidence(MESA) == 0.95


def test_branded_item_with_unreadable_brand_still_needs_review():
    result = vision_result(brand=NONE)
    assert any("marca" in r for r in identification_review_reasons(result, 0.7))


def test_unbranded_is_not_searched_in_catalog_and_uses_generic_brand(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, MESA)
    catalog = FakeCatalog(by_text=[SONY_BLACK])
    identifier(sessions, catalog).identify(pid)
    assert not any(c[0] in ("text", "gtin") for c in catalog.calls)
    with sessions() as s:
        p = s.get(Product, pid)
        ident = p.identifications[-1]
        assert ident.match_level == NOT_APPLICABLE
        assert ident.attributes["BRAND"] == {"name": "Marca", "value": "Genérica", "source": "sin marca"}
        assert not any("catálogo" in r for r in p.review_reasons)


def obs(price, condition="used", exact=False, similar=True):
    return Observation(source="T", url=f"https://t.example/{price}", price=price, currency="ARS", condition=condition,
                       exact_match=exact, similar=similar, mismatch_reason="parecida, otra marca")


def test_generic_pricing_uses_similar_items_with_wider_range():
    result = calculate(PricingInput("used", "bueno", [], [obs(80_000), obs(90_000), obs(85_000)], None, generic=True))
    assert result.base_price == 85_000
    assert result.strategies["rapido"] < 85_000 * 0.9 and result.strategies["maximo"] > 85_000 * 1.1
    assert any("artículos parecidos" in r for r in result.review_reasons)


def test_similar_items_never_count_for_branded_products():
    result = calculate(PricingInput("used", "bueno", [], [obs(80_000), obs(90_000)], None, generic=False))
    assert result.strategies == {}
    assert all(not o.used for o in result.observations)


def test_research_facts_include_measurements_but_never_cost(sessions, root):  # noqa: F811
    pid = identified(sessions, root, notes="estado: usado\ncosto: 50000\nnotas: alto 55 cm, ancho 45 cm", result=MESA)
    research = FakeResearch()
    pricer(sessions, research=research).price(pid)
    assert research.facts["unbranded"] is True
    assert "alto 55 cm" in research.facts["seller_notes"]
    assert "50000" not in json.dumps(research.facts)


# --- coleccionables -----------------------------------------------------------
def test_queries_are_short_and_include_license_and_number():
    assert category_query(FUNKO) == "Figura coleccionable Funko Marvel War Machine"
    assert "128" in catalog_query(FUNKO) and "Marvel" in catalog_query(FUNKO)


def funko(pid, name, model):
    return {"id": pid, "name": name, "domain_id": "MLA-ACTION_FIGURES",
            "attributes": [{"id": "BRAND", "value_name": "Funko"}, {"id": "MODEL", "value_name": model}]}


SEEN = dict(brand="Funko", model="War Machine", model_number=None, series_number="128", license="Marvel",
            color=None, capacity=None, size=None, version=None, variant=None)


def test_collection_number_matches_even_with_junk_model_attribute():
    result = match([funko("MLA1", "Funko Pop Marvel Civil War War Machine #128", "Pop")], SEEN, by_gtin=False)
    assert result.level == PROBABLE  # nunca exacto con el Modelo mal cargado
    assert "número de colección" in result.best.matched


def test_other_collection_number_is_a_conflict():
    result = match([funko("MLA2", "Funko Pop Marvel Falcon #1152", "War Machine")], SEEN, by_gtin=False)
    assert result.candidates[0].conflicts[0].startswith("número")


# --- mensajes ---------------------------------------------------------------
policy = ConditionPolicy()


def test_box_without_seal_explains_what_to_write():
    d = policy.decide(assessment("new", 0.5, grade="como_nuevo", packaging="no_visible"), declared=None)
    assert "estado: nuevo" in d.review_reasons[0] and "Funko" in d.review_reasons[0]


def test_undeterminable_open_box_does_not_claim_signs_of_use():
    d = policy.decide(assessment("open_box", 0.5, grade="no_determinable", packaging="abierto_completo"), declared=None)
    assert "rastros de uso" not in d.review_reasons[0]
    assert "no se puede ver bien" in d.review_reasons[0]


def test_old_saved_analysis_still_loads():
    old = vision_result().model_dump()
    for key in ("license", "series_number", "unbranded"):
        old.pop(key)
    loaded = load_vision_result(old)
    assert loaded.unbranded is False and loaded.license.value is None


# --- costos -----------------------------------------------------------------
class CountingResearch(FakeResearch):
    def __init__(self):
        super().__init__()
        self.calls = 0

    def research(self, facts):
        self.calls += 1
        outcome = super().research(facts)
        outcome.web_searches, outcome.cache_read_tokens = 4, 30000
        return outcome


def test_research_is_reused_within_ttl_and_not_paid_twice(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    research = CountingResearch()
    pr = pricer(sessions, research=research)
    pr.price(pid)
    with sessions.begin() as s:  # simula un cambio de costo: hay que recalcular
        s.get(Product, pid).seller_notes = {**s.get(Product, pid).seller_notes, "cost": 999}
    pr.price(pid)
    assert research.calls == 1
    with sessions() as s:
        recs = s.scalars(select(PriceRecommendation).order_by(PriceRecommendation.id)).all()
        assert [r.research_reused for r in recs] == [False, True]
        assert recs[0].web_searches == 4 and recs[0].cache_read_tokens == 30000
        assert any("Se reutilizó la investigación" in step for step in recs[1].steps)


def test_reuse_expires_from_the_original_research_date(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    research = CountingResearch()
    pr = pricer(sessions, research=research)
    pr.price(pid)
    with sessions.begin() as s:
        rec = s.scalars(select(PriceRecommendation)).one()
        rec.research = {**rec.research, "researched_at": (utcnow() - timedelta(hours=100)).isoformat()}
        s.get(Product, pid).seller_notes = {**s.get(Product, pid).seller_notes, "cost": 999}
    pr.price(pid)
    assert research.calls == 2


def test_research_sends_cache_control_and_counts_searches():
    requests = []
    report = {"observations": [], "specs": [], "summary": "nada"}

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": "tool_use",
            "stop_sequence": None, "content": [{"type": "tool_use", "id": "t", "name": "report_prices", "input": report}],
            "usage": {"input_tokens": 100, "output_tokens": 10, "cache_read_input_tokens": 5000,
                      "cache_creation_input_tokens": 2000, "server_tool_use": {"web_search_requests": 3}}})

    client = anthropic.Anthropic(api_key="k", max_retries=0, http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    outcome = ResearchAgent(client, model="claude-opus-5-5", effort="medium", max_searches=5, local_retry=False).research({"product_type": "Mesa"})
    assert requests[0]["cache_control"] == {"type": "ephemeral"}
    assert requests[0]["output_config"]["effort"] == "medium"
    assert requests[0]["tools"][0]["max_uses"] == 5
    assert (outcome.web_searches, outcome.cache_read_tokens, outcome.cache_write_tokens) == (3, 5000, 2000)


def test_describe_product_for_unbranded_asks_for_similar_items():
    text = describe_product({"product_type": "Mesa de luz", "unbranded": True, "seller_notes": "alto 55 cm"})
    assert "artículos parecidos" in text and "alto 55 cm" in text


def test_costs_command(sessions, root, monkeypatch):  # noqa: F811
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    pid = identified(sessions, root)
    research = CountingResearch()
    pr = pricer(sessions, research=research)
    pr.price(pid)
    with sessions.begin() as s:
        s.get(Product, pid).seller_notes = {**s.get(Product, pid).seller_notes, "cost": 999}
    pr.price(pid)
    settings = Settings(_env_file=None, database_url=str(sessions.kw["bind"].url), products_dir=root)
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    out = CliRunner().invoke(app, ["costs"]).output
    assert "4 búsquedas web" in out
    assert "reutilizada: 1" in out


def test_fresh_research_skips_reuse(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    research = CountingResearch()
    pr = pricer(sessions, research=research)
    pr.price(pid)
    pr.price(pid, fresh=True)
    assert research.calls == 2
