"""Fase 3: comparación con el catálogo, requisitos de categoría y cliente."""

import json
from pathlib import Path

import pytest

from meli.catalog.client import CatalogClient
from meli.catalog.matcher import AMBIGUOUS, EXACT, NO_MATCH, PROBABLE, match, norm
from meli.catalog.requirements import build_requirements

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def product(pid, name, brand="Sony", model="WH-1000XM5", color="Negro", strategy=None, **extra):
    """Resultado de /products/search con la forma documentada (requiere token, por eso es sintético)."""
    attrs = [{"id": "BRAND", "name": "Marca", "value_name": brand}, {"id": "MODEL", "name": "Modelo", "value_name": model}]
    if color:
        attrs.append({"id": "COLOR", "name": "Color", "value_name": color})
    attrs += [{"id": k, "name": k, "value_name": v} for k, v in extra.items()]
    result = {"id": pid, "status": "active", "domain_id": "MLA-HEADPHONES", "name": name, "attributes": attrs}
    if strategy:
        result["settings"] = {"listing_strategy": strategy}
    return result


SONY_BLACK = product("MLA1", "Auriculares Sony WH-1000XM5 Negro")
SONY_SILVER = product("MLA2", "Auriculares Sony WH-1000XM5 Plata", color="Plata")
SONY_XM4 = product("MLA3", "Auriculares Sony WH-1000XM4 Negro", model="WH-1000XM4")


def seen(**kwargs):
    base = dict(brand="Sony", model="WH-1000XM5", model_number=None, color=None, capacity=None, size=None, version=None, variant=None)
    base.update(kwargs)
    return base


# --- matcher ---------------------------------------------------------------
def test_norm_ignores_case_accents_and_symbols():
    assert norm("WH-1000XM5 ") == norm("wh1000xm5") == "wh1000xm5"
    assert norm("Plateado Ñ") == "plateadon"


@pytest.mark.smoke
def test_brand_model_and_color_match_is_exact():
    result = match([SONY_SILVER, SONY_BLACK, SONY_XM4], seen(color="negro"), by_gtin=False)
    assert result.level == EXACT
    assert result.best.product_id == "MLA1"
    assert set(result.best.matched) == {"marca", "modelo", "color"}


def test_barcode_match_is_exact():
    result = match([SONY_BLACK], seen(brand=None, model=None), by_gtin=True)
    assert result.level == EXACT


@pytest.mark.smoke
def test_similar_model_is_never_accepted():
    iphone_pro = product("MLA9", "Apple iPhone 13 Pro 128 GB", brand="Apple", model="iPhone 13 Pro", color=None)
    result = match([iphone_pro], seen(brand="Apple", model="iPhone 13"), by_gtin=False)
    assert result.level == NO_MATCH
    assert "modelo" in result.reasons[0]


def test_other_brand_is_a_conflict():
    result = match([product("MLA5", "Auriculares Bose 700", brand="Bose", model="700")], seen(), by_gtin=False)
    assert result.level == NO_MATCH
    assert "marca" in result.candidates[0].conflicts[0]


def test_color_conflict_discards_candidate():
    result = match([SONY_SILVER], seen(color="Negro"), by_gtin=False)
    assert result.level == NO_MATCH


def test_unverifiable_variant_is_only_probable():
    result = match([SONY_BLACK], seen(color="Negro", capacity="64 GB"), by_gtin=False)
    assert result.level == PROBABLE
    assert "capacidad" in result.reasons[0]


def test_two_colors_without_seen_color_is_ambiguous():
    result = match([SONY_BLACK, SONY_SILVER], seen(), by_gtin=False)
    assert result.level == AMBIGUOUS
    assert "Negro" in result.reasons[0] and "Plata" in result.reasons[0]


def test_no_candidates():
    assert match([], seen(), by_gtin=False).level == NO_MATCH


# --- requisitos de categoría (respuesta real de MLA3697) ------------------
CATEGORY = fixture("category_MLA3697.json")
ATTRIBUTES = fixture("category_MLA3697_attributes.json")


def test_real_category_admits_open_box():
    reqs = build_requirements(CATEGORY, ATTRIBUTES, "new")
    assert set(reqs.allowed_conditions) == {"new", "used", "refurbished", "open_box"}
    assert reqs.max_title_length == 60
    assert reqs.path == ["Electrónica, Audio y Video", "Audio", "Auriculares"]


def test_required_attributes_come_from_the_api():
    reqs = build_requirements(CATEGORY, ATTRIBUTES, "new")
    assert {r["id"] for r in reqs.required} == {"BRAND", "MODEL"}
    assert "GTIN" in {r["id"] for r in reqs.conditional}


def test_attributes_hidden_for_the_condition_are_skipped():
    used = {r["id"] for r in build_requirements(CATEGORY, ATTRIBUTES, "used").conditional}
    refurbished = {r["id"] for r in build_requirements(CATEGORY, ATTRIBUTES, "refurbished").conditional}
    assert "GTIN" not in used  # used_hidden
    assert "GRADING" not in used
    assert "GRADING" in refurbished  # la graduación es para reacondicionados


def test_read_only_attributes_are_never_requested():
    reqs = build_requirements(CATEGORY, ATTRIBUTES, "new")
    read_only = {a["id"] for a in ATTRIBUTES if (a.get("tags") or {}).get("read_only")}
    assert not read_only & {r["id"] for r in reqs.required + reqs.conditional}


def test_category_without_item_condition_uses_legacy_setting():
    reqs = build_requirements({"id": "X", "settings": {"item_conditions": ["new", "not_specified", "used"]}}, [], None)
    assert reqs.allowed_conditions == ["new", "used"]


# --- cliente ---------------------------------------------------------------
def test_client_calls_documented_endpoints(client, linked, mock_api):
    discovery = mock_api.get("/sites/MLA/domain_discovery/search").respond(200, json=fixture("domain_discovery_sony.json"))
    search = mock_api.get("/products/search").respond(200, json={"results": [SONY_BLACK]})
    category = mock_api.get("/categories/MLA3697").respond(200, json=CATEGORY)
    catalog = CatalogClient(client, "MLA")

    assert catalog.predict_category("Auriculares Sony WH-1000XM5")[0]["category_id"] == "MLA3697"
    assert "Authorization" not in discovery.calls.last.request.headers  # público
    assert catalog.search_by_identifier("4548736132566") == [SONY_BLACK]
    params = dict(search.calls.last.request.url.params)
    assert params == {"site_id": "MLA", "status": "active", "product_identifier": "4548736132566"}
    assert search.calls.last.request.headers["Authorization"].startswith("Bearer ")
    catalog.category("MLA3697")
    catalog.category("MLA3697")
    assert category.call_count == 1  # cacheado


def test_client_treats_404_as_no_results(client, linked, mock_api):
    mock_api.get("/products/search").respond(404, json={"error": "not_found", "message": "no results"})
    assert CatalogClient(client, "MLA").search_by_text("algo inexistente") == []
