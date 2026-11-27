"""Fase 4: Research Agent con el SDK real y transporte simulado."""

import json

import anthropic
import httpx
import httpx2
import pytest
import respx
from anthropic import DefaultHttpxClient

from meli.agents.claude import AgentError
from meli.agents.research import MELI_DOMAINS, ResearchAgent, describe_product, normalize_url
from meli.pricing.exchange import ExchangeRateError, MepRateProvider
from meli.pricing.fees import FeeCalculator

FACTS = {"product_type": "Auriculares", "brand": "Sony", "model": "WH-1000XM5", "color": "Negro", "condition": "used",
         "cosmetic_grade": "muy_bueno"}

REPORT = {
    "observations": [
        {"source": "Tienda A", "url": "https://www.tienda-a.example/sony-wh-1000xm5/", "product_title": "Sony WH-1000XM5 Negro",
         "price": 699999, "currency": "ARS", "is_argentina": True, "condition": "new", "exact_match": True, "mismatch_reason": None},
    ],
    "specs": [{"name": "Batería", "value": "Hasta 30 h", "url": "https://sony.example/wh1000xm5"}],
    "summary": "Un precio local de nuevo.",
}


def message(content, stop_reason):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": content,
            "stop_reason": stop_reason, "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 200}}


def search_blocks(n, urls):
    return [
        {"type": "server_tool_use", "id": f"srvtoolu_{n}", "name": "web_search", "input": {"query": "sony wh-1000xm5 precio"}},
        {"type": "web_search_tool_result", "tool_use_id": f"srvtoolu_{n}",
         "content": [{"type": "web_search_result", "url": u, "title": "t", "encrypted_content": "x", "page_age": None} for u in urls]},
    ]


def report_block(data=REPORT):
    return {"type": "tool_use", "id": "toolu_1", "name": "report_prices", "input": data}


def agent_with(responses, local_retry=False):
    requests = []
    queue = list(responses)

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(200, json=queue.pop(0))

    client = anthropic.Anthropic(api_key="sk-ant-test", max_retries=0,
                                 http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    return ResearchAgent(client, model="claude-opus-5-5", effort="high", max_searches=8, local_retry=local_retry), requests


def test_normalize_url_ignores_scheme_www_query_and_trailing_slash():
    assert normalize_url("https://www.Tienda.example/p/1/?utm=x#a") == normalize_url("http://tienda.example/p/1")


@pytest.mark.smoke
def test_research_resumes_after_pause_and_collects_search_urls():
    agent, requests = agent_with([
        message(search_blocks(1, ["https://tienda-a.example/sony-wh-1000xm5"]), "pause_turn"),
        message(search_blocks(2, ["https://sony.example/wh1000xm5"]) + [report_block()], "tool_use"),
    ])

    outcome = agent.research(FACTS)

    assert len(outcome.report.observations) == 1
    assert outcome.search_urls == {"tienda-a.example/sony-wh-1000xm5", "sony.example/wh1000xm5"}
    assert (outcome.input_tokens, outcome.output_tokens) == (2000, 400)
    first, second = requests
    web_search = first["tools"][0]
    assert web_search["type"] == "web_search_20260209"
    assert web_search["blocked_domains"] == MELI_DOMAINS
    assert web_search["user_location"]["country"] == "AR"
    assert first["tools"][1]["name"] == "report_prices" and first["tools"][1]["strict"] is True
    assert first["fallbacks"] == "default"
    # la continuación reenvía el turno pausado sin agregar mensajes del usuario
    assert [m["role"] for m in second["messages"]] == ["user", "assistant"]


def test_reminds_once_when_model_ends_without_report():
    agent, requests = agent_with([
        message([{"type": "text", "text": "Encontré algunos precios."}], "end_turn"),
        message([report_block()], "tool_use"),
    ])
    agent.research(FACTS)
    assert "report_prices" in requests[1]["messages"][-1]["content"]


def test_gives_up_after_reminder():
    agent, _ = agent_with([
        message([{"type": "text", "text": "a"}], "end_turn"),
        message([{"type": "text", "text": "b"}], "end_turn"),
    ])
    with pytest.raises(AgentError, match="no terminó con un informe"):
        agent.research(FACTS)


def test_refusal_is_reported():
    agent, _ = agent_with([message([], "refusal")])
    with pytest.raises(AgentError, match="rechazo"):
        agent.research(FACTS)


def test_invalid_report_is_rejected():
    agent, _ = agent_with([message([report_block({"observations": "nada"})], "tool_use")])
    with pytest.raises(AgentError, match="formato inválido"):
        agent.research(FACTS)


def test_search_errors_do_not_add_urls():
    error_block = {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1",
                   "content": {"type": "web_search_tool_result_error", "error_code": "max_uses_exceeded"}}
    agent, _ = agent_with([message([error_block, report_block({**REPORT, "observations": []})], "tool_use")])
    outcome = agent.research(FACTS)
    assert outcome.search_urls == set()


def test_describe_product_lists_known_facts_only():
    text = describe_product({**FACTS, "variant": None})
    assert "- Marca: Sony" in text and "Variante" not in text


# --- tipo de cambio y comisiones ----------------------------------------------
def test_mep_rate_uses_sell_value_and_caches():
    with respx.mock(assert_all_called=False) as router:
        route = router.get("https://dolarapi.com/v1/dolares/bolsa").respond(
            200, json={"moneda": "USD", "casa": "bolsa", "compra": 1531.4, "venta": 1536, "fechaActualizacion": "2026-10-15T20:57:00.000Z"})
        with httpx.Client() as http:
            provider = MepRateProvider(http, "https://dolarapi.com/v1/dolares/bolsa")
            rate = provider.usd()
            provider.usd()
    assert rate.rate == 1536 and "MEP" in rate.source and rate.quoted_at.startswith("2026-10-15")
    assert route.call_count == 1


def test_mep_rate_failure_is_explicit():
    with respx.mock(assert_all_called=False) as router:
        router.get("https://dolarapi.com/v1/dolares/bolsa").respond(503)
        with httpx.Client() as http, pytest.raises(ExchangeRateError, match="dólar MEP"):
            MepRateProvider(http, "https://dolarapi.com/v1/dolares/bolsa").usd()


@pytest.mark.smoke
def test_fee_quote_sends_documented_parameters(client, linked, mock_api):
    # Forma de respuesta de la doc "Comisión por vender"
    route = mock_api.get("/sites/MLA/listing_prices").respond(200, json={
        "currency_id": "ARS", "listing_type_id": "gold_special", "listing_fee_amount": 0,
        "sale_fee_amount": 60500, "sale_fee_details": {"financing_add_on_fee": 0, "fixed_fee": 0, "meli_percentage_fee": 15, "percentage_fee": 15}})
    fees = FeeCalculator(client, "MLA", listing_type="gold_special", logistic_type="drop_off", shipping_mode="me2")

    quote = fees.quote(398_900, "MLA3697", 800)

    params = dict(route.calls.last.request.url.params)
    assert params == {"price": "398900", "currency_id": "ARS", "category_id": "MLA3697", "listing_type_id": "gold_special",
                      "logistic_type": "drop_off", "shipping_mode": "me2", "billable_weight": "800"}
    assert (quote.sale_fee, quote.percentage_fee, quote.exact) == (60500, 15, True)


def test_fee_quote_without_weight_is_approximate(client, linked, mock_api):
    mock_api.get("/sites/MLA/listing_prices").respond(200, json=[
        {"listing_type_id": "gold_pro", "sale_fee_amount": 90000, "sale_fee_details": {}},
        {"listing_type_id": "gold_special", "sale_fee_amount": 60000, "sale_fee_details": {}},
    ])
    fees = FeeCalculator(client, "MLA", listing_type="gold_special", logistic_type="drop_off", shipping_mode="me2")
    quote = fees.quote(398_900, "MLA3697", None)
    assert quote.sale_fee == 60000 and quote.exact is False


FOREIGN = {**REPORT, "observations": [{**REPORT["observations"][0], "source": "eBay", "url": "https://ebay.example/xm5",
                                         "currency": "USD", "price": 300, "is_argentina": False}]}


def test_without_argentine_prices_a_short_local_pass_is_made_and_merged():
    agent, requests = agent_with([
        message(search_blocks(1, ["https://ebay.example/xm5"]) + [report_block(FOREIGN)], "tool_use"),
        message(search_blocks(2, ["https://www.tienda-a.example/sony-wh-1000xm5"]) + [report_block()], "tool_use"),
    ], local_retry=True)
    outcome = agent.research(FACTS)
    assert len(requests) == 2
    follow_up = requests[1]["messages"][-1]["content"]
    assert follow_up[0] == {"type": "tool_result", "tool_use_id": "toolu_1", "content": "Recibido."}
    assert "solo de tiendas que venden en Argentina" in follow_up[1]["text"]
    assert {o.source for o in outcome.report.observations} == {"Tienda A", "eBay"}


def test_local_pass_is_not_repeated_and_not_needed_with_local_prices():
    agent, requests = agent_with([message([report_block()], "tool_use")], local_retry=True)
    agent.research(FACTS)
    assert len(requests) == 1
    agent, requests = agent_with([message([report_block(FOREIGN)], "tool_use"), message([report_block(FOREIGN)], "tool_use")],
                                 local_retry=True)
    assert len(agent.research(FACTS).report.observations) == 1 and len(requests) == 2


def test_all_mercado_libre_countries_are_blocked():
    for domain in ("mercadolibre.com.co", "mercadolibre.cl", "mercadolibre.com.mx", "mercadolivre.com.br"):
        assert domain in MELI_DOMAINS
    assert len(MELI_DOMAINS) <= 64
