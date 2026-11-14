"""Autocompletado de la ficha técnica: nivel 0 (API de Mercado Libre, gratis) y nivel 1 (misma búsqueda de precios)."""

import pytest
from sqlalchemy import select

from helpers import detected, vision_result
from meli.agents.research import ResearchOutcome, ResearchReport, describe_product, normalize_url
from meli.catalog.attribute_values import normalize_value
from meli.db.models import CatalogIdentification, PriceRecommendation, Product
from meli.orchestrator.questions import build_questions
from test_catalog import SONY_BLACK, SONY_SILVER
from test_identification import ATTRIBUTES, FakeCatalog, analyzed_product, get, identifier, root, sessions  # noqa: F401
from test_pricing import FINDINGS, FakeResearch, pricer

EXTRA_REQUIRED = [
    {"id": "WEIGHT", "name": "Peso", "tags": {"required": True}, "value_type": "number_unit", "default_unit": "g"},
    {"id": "MATERIALS", "name": "Materiales", "tags": {"required": True}, "value_type": "list",
     "values": [{"id": "1", "name": "Plástico"}, {"id": "2", "name": "Metal"}]},
    {"id": "COLLECTION", "name": "Colección", "tags": {"required": True}, "value_type": "string"},
    {"id": "IS_WIRELESS", "name": "Es inalámbrico", "tags": {"required": True}, "value_type": "boolean"},
]


class RichCatalog(FakeCatalog):
    """Catálogo con ficha completa, publicación ganadora y valores más usados."""

    def __init__(self, sheet=None, winner=None, top=None, **kwargs):
        super().__init__(**kwargs)
        self.sheet, self.winner, self.top = sheet or [], winner or [], top or ["Serie 1000X", "Pro"]

    def category_attributes(self, category_id):
        return ATTRIBUTES + EXTRA_REQUIRED

    def product(self, product_id):
        return {"id": product_id, "name": "Auriculares Sony", "attributes": self.sheet,
                "buy_box_winner": {"item_id": "MLA9"} if self.winner else None}

    def item(self, item_id):
        self.calls.append(("item", item_id))
        return {"attributes": self.winner}

    def top_values(self, domain_id, attribute_id, limit=8):
        self.calls.append(("top_values", attribute_id))
        return self.top


def attr(attr_id, value):
    return {"id": attr_id, "name": attr_id, "value_name": value}


def ident_of(sessions, pid) -> CatalogIdentification:  # noqa: F811
    return get(sessions, pid).identifications[-1]


# --- nivel 0 -----------------------------------------------------------------
def test_full_sheet_and_buy_box_fill_required_attributes(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result())
    catalog = RichCatalog(by_text=[SONY_BLACK, SONY_SILVER], sheet=[attr("WEIGHT", "250 g")],
                          winner=[attr("MATERIALS", "Plástico"), attr("ITEM_CONDITION", "Nuevo")])
    identifier(sessions, catalog).identify(pid)
    ident = ident_of(sessions, pid)
    assert ident.attributes["WEIGHT"]["source"] == "catálogo"
    assert ident.attributes["MATERIALS"]["source"] == "publicación ganadora"
    assert ident.attributes["ITEM_CONDITION"]["value"] == "Usado"  # el estado nunca se copia de otro vendedor
    assert {m["id"] for m in ident.missing_required} == {"COLLECTION", "IS_WIRELESS"}


def test_search_attributes_are_used_when_the_sheet_is_empty(sessions, root):  # noqa: F811
    black = {**SONY_BLACK, "attributes": SONY_BLACK["attributes"] + [attr("COLLECTION", "1000X")]}
    pid = analyzed_product(sessions, root, vision_result())
    identifier(sessions, RichCatalog(by_text=[black, SONY_SILVER])).identify(pid)
    assert ident_of(sessions, pid).attributes["COLLECTION"]["value"] == "1000X"


def test_seller_declared_attribute_wins(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result(), notes="estado: usado\nColección: Edición 2024")
    identifier(sessions, RichCatalog(by_text=[SONY_BLACK, SONY_SILVER], sheet=[attr("COLLECTION", "1000X")])).identify(pid)
    expected = {"name": "Colección", "value": "Edición 2024", "source": "vendedor"}
    assert ident_of(sessions, pid).attributes["COLLECTION"] == expected


def test_missing_attributes_come_with_options(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result())
    catalog = RichCatalog(by_text=[SONY_BLACK, SONY_SILVER])
    identifier(sessions, catalog).identify(pid)
    options = {m["id"]: m.get("options") for m in ident_of(sessions, pid).missing_required}
    assert options["MATERIALS"] == ["Plástico", "Metal"]
    assert options["IS_WIRELESS"] == ["Sí", "No"]
    assert options["COLLECTION"] == ["Serie 1000X", "Pro"]
    assert ("top_values", "COLLECTION") in catalog.calls and ("top_values", "MATERIALS") not in catalog.calls


def test_confirmed_catalog_product_is_used_without_searching(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result(), notes="estado: usado\ncatalogo: MLA77")
    catalog = RichCatalog(sheet=[attr("WEIGHT", "250 g")])
    identifier(sessions, catalog).identify(pid)
    ident = ident_of(sessions, pid)
    assert (ident.match_level, ident.catalog_product_id) == ("exacto", "MLA77")
    assert ident.attributes["WEIGHT"]["source"] == "catálogo"
    assert not any(c[0] in ("text", "gtin") for c in catalog.calls)


def test_probable_match_asks_which_catalog_product(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result(color=detected(None, 0.0, "no se ve")))
    identifier(sessions, RichCatalog(by_text=[SONY_BLACK, SONY_SILVER])).identify(pid)
    with sessions() as s:
        product = s.get(Product, pid)
        ident = s.scalars(select(CatalogIdentification)).all()[-1]
        questions = build_questions(product, vision_result(color=detected(None, 0.0, "no se ve")), ident)
    assert ident.match_level in ("probable", "ambiguo")
    catalog_q = next(q for q in questions if q.key == "catalogo")
    assert catalog_q.options[-1] == "ninguno de estos" and "(MLA1)" in " ".join(catalog_q.options)


# --- nivel 1 -----------------------------------------------------------------
class AttributeResearch(FakeResearch):
    def __init__(self, attributes):
        super().__init__()
        self.attributes = attributes

    def research(self, facts):
        outcome = super().research(facts)
        report = ResearchReport(**{**outcome.report.model_dump(), "attributes": self.attributes})
        return ResearchOutcome(report, outcome.search_urls, outcome.model, outcome.input_tokens, outcome.output_tokens)


def identified_with_missing(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result(), notes="estado: usado\ncosto: 200000\npeso: 800 g")
    identifier(sessions, RichCatalog(by_text=[SONY_BLACK, SONY_SILVER])).identify(pid)
    return pid


def test_research_receives_missing_attributes(sessions, root):  # noqa: F811
    pid = identified_with_missing(sessions, root)
    research = FakeResearch()
    pricer(sessions, research=research).price(pid)
    ids = {m["id"] for m in research.facts["missing_attributes"]}
    assert ids == {"WEIGHT", "MATERIALS", "COLLECTION", "IS_WIRELESS"}
    text = describe_product(research.facts)
    assert "Atributos que faltan" in text and "MATERIALS: Materiales (opciones: Plástico, Metal)" in text
    assert "WEIGHT: Peso [unidad: g]" in text


@pytest.mark.smoke
def test_web_attributes_are_validated_and_merged(sessions, root):  # noqa: F811
    pid = identified_with_missing(sessions, root)
    url = FINDINGS[0]["url"]
    research = AttributeResearch([
        {"id": "WEIGHT", "value": "250", "url": url},  # sin unidad: se usa la de la categoría
        {"id": "MATERIALS", "value": "plastico", "url": url},  # se devuelve la opción oficial
        {"id": "IS_WIRELESS", "value": "sí", "url": "https://inventada.example/x"},  # URL no buscada
        {"id": "COLLECTION", "value": "Madera", "url": url},  # texto libre: se acepta
        {"id": "BRAND", "value": "Otra", "url": url},  # no faltaba: se ignora
    ])
    pricer(sessions, research=research).price(pid)
    ident = ident_of(sessions, pid)
    assert ident.attributes["WEIGHT"] == {"name": "Peso", "value": "250 g", "source": "web", "url": url}
    assert ident.attributes["MATERIALS"]["value"] == "Plástico"
    assert ident.attributes["BRAND"]["source"] != "web"
    assert "IS_WIRELESS" not in ident.attributes
    assert [m["id"] for m in ident.missing_required] == ["IS_WIRELESS"]
    with sessions() as s:
        steps = s.scalars(select(PriceRecommendation)).one().steps
    assert any(step.startswith("Ficha completada con la búsqueda web") for step in steps)
    assert normalize_url(url)  # la URL verificada es la de una observación real


def test_invalid_option_is_rejected(sessions, root):  # noqa: F811
    pid = identified_with_missing(sessions, root)
    research = AttributeResearch([{"id": "MATERIALS", "value": "Cuero", "url": FINDINGS[0]["url"]}])
    pricer(sessions, research=research).price(pid)
    assert "MATERIALS" not in ident_of(sessions, pid).attributes


def test_normalize_value():
    assert normalize_value({"value_type": "boolean"}, "si") == "Sí"
    assert normalize_value({"value_type": "list", "values": ["Vinilo", "PVC"]}, "vinilo") == "Vinilo"
    assert normalize_value({"value_type": "list", "values": ["Vinilo"]}, "Madera") is None
    assert normalize_value({"value_type": "number_unit", "unit": "cm"}, "15,5") == "15.5 cm"
    assert normalize_value({"value_type": "number_unit"}, "alto") is None
    assert normalize_value({"value_type": "number"}, "4") == "4"
    assert normalize_value({"value_type": "string"}, "  Marvel ") == "Marvel"
    assert normalize_value({"value_type": "string"}, "") is None
