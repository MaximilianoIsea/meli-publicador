"""Regresiones de los 10 hallazgos de la code review de la Fase 4."""

import os

import pytest
from PIL import Image
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from helpers import make_photo, vision_result
from meli.cli_products import _money
from meli.db.models import PriceRecommendation, Product, ProductStatus
from meli.db.session import init_db
from meli.ingest.notes import parse_notes, parse_number
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.related import existing_products
from meli.pricing.engine import Observation, PricingInput, calculate, round_price
from meli.pricing.exchange import ExchangeRate
from test_identification import root, sessions  # noqa: F401
from test_pricing import identified, pricer, recommendation

MEP = ExchangeRate("USD", 1500.0, "test", "hoy")


def obs(price, currency="ARS", condition="new", local=None):
    return Observation(source="T", url=f"https://t.example/{price}", price=price, currency=currency,
                       condition=condition, exact_match=True, local=local)


# 1. usado sin precio de nuevo: usa los comparables
def test_used_without_new_reference_uses_comparables():
    result = calculate(PricingInput("used", "muy_bueno", [], [obs(300_000, condition="used"), obs(320_000, condition="used")], MEP))
    assert result.base_price == 310_000
    assert result.strategies
    assert all(o.used for o in result.observations)
    assert any("No hay precios del producto nuevo" in r for r in result.review_reasons)


# 2 y 3. números a la argentina
@pytest.mark.parametrize("text,expected", [
    ("250.000", 250_000), ("1.500", 1_500), ("1500.50", 1_500.5), ("1.5", 1.5), ("99999,50", 99_999.5),
    ("1,2", 1.2), ("1.250.000,50", 1_250_000.5), ("1.2.3", None), ("12,3,4", None), ("abc", None),
])
def test_parse_number(text, expected):
    assert parse_number(text) == expected


def test_weight_with_thousands_dot_is_grams_not_kilos():
    assert parse_notes("peso: 1.500 g")["weight_g"] == 1500
    assert parse_notes("peso: 1.5 kg")["weight_g"] == 1500


def test_cost_with_decimal_dot_is_not_inflated():
    assert parse_notes("costo: 1500.50")["cost"] == 1500.5
    assert parse_notes("costo: $ 250.000")["cost"] == 250_000


# 4. redondeo al ...900 más cercano por debajo
@pytest.mark.parametrize("value,expected", [(399_950, 399_900), (399_072, 398_900), (10_950, 10_900), (400_000, 399_900)])
def test_round_price(value, expected):
    assert round_price(value) == expected


def test_strategies_do_not_collapse_near_ten_thousand():
    s = calculate(PricingInput("new", None, [], [obs(10_200), obs(10_200)], MEP)).strategies
    assert s["equilibrado"] != s["maximo"]


# 5. tienda argentina que publica en dólares cuenta como local
def test_argentine_store_in_usd_is_local():
    result = calculate(PricingInput("new", None, [], [obs(900, "USD", local=True), obs(900, "USD", local=True), obs(1_400_000)], MEP))
    assert all(o.used for o in result.observations)
    assert not any("internacionales" in r for r in result.review_reasons)


# 6. comparables: primero los de Argentina
def test_local_comparables_win_over_international():
    observations = [obs(700_000), obs(700_000), obs(300_000, condition="used"), obs(310_000, condition="used"),
                    obs(120, "USD", "used"), obs(125, "USD", "used"), obs(118, "USD", "used")]
    result = calculate(PricingInput("used", "muy_bueno", [], observations, MEP))
    intl = [o for o in result.observations if o.currency == "USD"]
    assert not any(o.used for o in intl)
    assert all("Hay precios en Argentina" in o.discard_reason for o in intl)
    assert any("comparables en Argentina" in s for s in result.steps)


# 7. cambiar costo o peso recalcula el precio sin volver a analizar
def test_cost_change_reprices_without_reanalysis(sessions, root):  # noqa: F811
    pid = identified(sessions, root, notes="estado: usado\ncosto: 200000\npeso: 800 g")
    pr = pricer(sessions)
    pr.price(pid)
    with sessions() as s:
        fingerprint, status = s.get(Product, pid).fingerprint, s.get(Product, pid).status
    assert pr.pending_ids() == []

    notes = root / "auriculares" / "info.txt"
    notes.write_text("estado: usado\ncosto: 350000\npeso: 800 g")
    os.utime(notes, (5, 5))
    summary = FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()

    assert summary.repriced == ["auriculares"] and summary.changed == []
    with sessions() as s:
        product = s.get(Product, pid)
        assert (product.fingerprint, product.status) == (fingerprint, status)  # no se reanaliza
        assert product.seller_notes["cost"] == 350000
    assert pr.pending_ids() == [pid]
    pr.price(pid)
    with sessions() as s:
        recs = s.query(PriceRecommendation).filter_by(product_id=pid).order_by(PriceRecommendation.id).all()
        assert recs[-1].pricing_inputs == {"cost": 350000, "weight_g": 800}
        assert recs[-1].strategies["equilibrado"]["margin"] == recs[-1].strategies["equilibrado"]["net"] - 350000


# 8. una portada dañada no corta el orden de fotos
def test_corrupted_cover_is_skipped(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    with sessions() as s:
        cover = s.get(Product, pid).images[0].filename
    (root / "auriculares" / cover).write_bytes(b"ya no es una imagen")
    with sessions() as s:
        assert existing_products(s, root) == []


# 10. cada moneda con su símbolo
def test_money_format_by_currency():
    assert _money(300, "EUR") == "EUR 300"
    assert _money(248, "USD") == "US$ 248"
    assert _money(1500000, "ARS") == "$ 1.500.000"


# migración liviana: columnas nuevas nullable en tablas existentes
def test_missing_nullable_columns_are_added(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    init_db(engine)
    with engine.begin() as conn:  # simula una base creada antes de pricing_inputs
        conn.execute(text("ALTER TABLE price_recommendations DROP COLUMN pricing_inputs"))
    assert "pricing_inputs" not in {c["name"] for c in inspect(engine).get_columns("price_recommendations")}
    init_db(engine)
    assert "pricing_inputs" in {c["name"] for c in inspect(create_engine(f"sqlite:///{tmp_path}/old.db")).get_columns("price_recommendations")}
