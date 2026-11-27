"""Fase 4: motor de precios (código puro)."""

import pytest

from meli.pricing.engine import Observation, PricingInput, calculate, round_price
from meli.pricing.exchange import ExchangeRate

MEP = ExchangeRate("USD", 1536.0, "dolarapi.com (dólar bolsa / MEP, venta)", "2026-10-15T20:57:00Z")


def obs(price, currency="ARS", condition="new", exact=True, verified=True, source="Tienda", **kw):
    return Observation(source=source, url=f"https://tienda.example/{price}", price=price, currency=currency,
                       condition=condition, exact_match=exact, verified=verified, **kw)


def run(observations, condition="new", grade=None, defects=(), rate=MEP, min_sources=2):
    return calculate(PricingInput(condition, grade, list(defects), observations, rate, min_sources))


def test_round_price_ends_in_900():
    assert round_price(399_072) == 398_900
    assert round_price(1_250_400) == 1_249_900
    assert round_price(5_437) == 5_430


@pytest.mark.smoke
def test_new_product_uses_median_of_local_prices():
    result = run([obs(699_999), obs(649_000), obs(679_000)])
    assert result.reference_new == 679_000
    assert result.strategies == {"rapido": 630_900, "equilibrado": 678_900, "maximo": 725_900}
    assert all(o.used for o in result.observations)
    assert result.review_reasons == []


@pytest.mark.smoke
def test_unverified_url_and_other_variant_are_discarded_with_reason():
    result = run([
        obs(699_999), obs(649_000),
        obs(100_000, verified=False),
        obs(289_000, exact=False, mismatch_reason="Es el WH-1000XM4"),
    ])
    reasons = {o.price: o.discard_reason for o in result.observations}
    assert "no apareció en los resultados" in reasons[100_000]
    assert reasons[289_000] == "Es el WH-1000XM4"
    assert result.reference_new == pytest.approx((699_999 + 649_000) / 2)


def test_outlier_is_discarded():
    result = run([obs(680_000), obs(690_000), obs(675_000), obs(150_000)])
    outlier = next(o for o in result.observations if o.price == 150_000)
    assert outlier.discard_reason == "Valor atípico respecto del resto de los precios."
    assert result.reference_new == 680_000


def test_normal_spread_between_stores_is_not_an_outlier():
    result = run([obs(699_999), obs(649_000), obs(640_000)])
    assert all(o.used for o in result.observations)


def test_usd_prices_are_converted_with_mep():
    result = run([obs(248, "USD", "used"), obs(219, "USD", "used"), obs(699_999), obs(649_000)],
                 condition="used", grade="muy_bueno")
    usd = [o for o in result.observations if o.currency == "USD"]
    assert usd[0].price_ars == round(248 * 1536)
    assert usd[0].exchange_rate == 1536
    assert any("Dólar MEP: $ 1.536" in s for s in result.steps)


def test_usd_without_rate_is_discarded():
    result = run([obs(400, "USD"), obs(699_999), obs(649_000)], rate=None)
    assert "sin cotización" in next(o for o in result.observations if o.currency == "USD").discard_reason


@pytest.mark.smoke
def test_used_valuation_depends_on_grade_and_defects():
    prices = [obs(700_000), obs(700_000)]
    very_good = run(prices, condition="used", grade="muy_bueno").base_price
    fair = run([obs(700_000), obs(700_000)], condition="used", grade="aceptable").base_price
    damaged = run([obs(700_000), obs(700_000)], condition="used", grade="muy_bueno", defects=["grave"]).base_price
    assert very_good == pytest.approx(700_000 * 0.65)
    assert fair == pytest.approx(700_000 * 0.42)
    assert damaged == pytest.approx(700_000 * 0.65 * 0.80)


def test_used_comparables_are_blended():
    result = run([obs(700_000), obs(700_000), obs(400_000, condition="used"), obs(420_000, condition="used")],
                 condition="used", grade="muy_bueno")
    valuation = 700_000 * 0.65
    assert result.base_price == pytest.approx(valuation * 0.5 + 410_000 * 0.5)
    assert any("comparables" in s for s in result.steps)


def test_open_box_factor():
    result = run([obs(700_000), obs(700_000)], condition="open_box")
    assert result.base_price == pytest.approx(700_000 * 0.85)


def test_only_international_new_prices_need_review():
    result = run([obs(399, "USD"), obs(410, "USD")])
    assert result.reference_new == pytest.approx(404.5 * 1536)
    assert any("internacionales" in r for r in result.review_reasons)


def test_international_new_ignored_when_local_exists():
    result = run([obs(699_999), obs(649_000), obs(399, "USD")])
    intl = next(o for o in result.observations if o.currency == "USD")
    assert not intl.used
    assert "Hay precios en Argentina" in intl.discard_reason


def test_few_sources_need_review():
    result = run([obs(699_999)])
    assert any("Solo 1 fuente" in r for r in result.review_reasons)


def test_no_sources_means_manual_price():
    result = run([obs(100, verified=False)])
    assert result.strategies == {}
    assert any("a mano" in r for r in result.review_reasons)


def test_catalog_buy_box_caps_the_fast_price_for_new_items():
    buy_box = Observation(source="Catálogo ML", url=None, price=640_000, currency="ARS", condition="new",
                          exact_match=True, official=True)
    result = run([obs(699_999), obs(679_000), buy_box])
    assert result.strategies["rapido"] < 640_000
    assert buy_box.used


def test_unsupported_currency_is_discarded():
    result = run([obs(500, "EUR"), obs(699_999), obs(649_000)])
    assert "EUR no soportada" in next(o for o in result.observations if o.currency == "EUR").discard_reason


def test_every_unused_source_has_a_reason():
    result = run([obs(699_999), obs(649_000), obs(300_000, condition="used")], condition="new")
    assert all(o.used or o.discard_reason for o in result.observations)


def _obs(price, currency="ARS", local=None, condition="new"):
    from meli.pricing.engine import Observation
    return Observation(source="x", url="u", product_title="t", price=price, currency=currency, condition=condition,
                       exact_match=True, verified=True, local=local)


def test_confidence_and_import_factor():
    from meli.pricing.engine import PricingInput, calculate
    from meli.pricing.exchange import ExchangeRate

    rate = ExchangeRate(currency="USD", rate=1000.0, source="MEP", quoted_at="hoy")
    local = calculate(PricingInput("new", None, [], [_obs(100000), _obs(110000)], rate))
    assert local.confidence == "alta"
    one = calculate(PricingInput("new", None, [], [_obs(100000), _obs(20, "USD", local=False)], rate))
    assert one.confidence == "media"
    foreign = calculate(PricingInput("new", None, [], [_obs(20, "USD", local=False), _obs(22, "USD", local=False)], rate))
    assert foreign.confidence == "baja" and foreign.reference_new == 21000
    adjusted = calculate(PricingInput("new", None, [], [_obs(20, "USD", local=False), _obs(22, "USD", local=False)], rate,
                                      import_factor=1.5))
    assert adjusted.reference_new == 31500
    assert any("PRICING_IMPORT_FACTOR" in s for s in adjusted.steps)
