"""Fase 3: orquestación de la identificación contra Mercado Libre."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from helpers import assessment, detected, make_photo, vision_result
from meli.agents.claude import AgentOutcome
from meli.agents.condition import ConditionPolicy
from meli.db.models import CatalogIdentification, Product, ProductStatus
from meli.db.session import init_db, make_engine, make_session_factory
from meli.errors import MeliAPIError
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from meli.orchestrator.identification import ProductIdentifier
from test_catalog import SONY_BLACK, SONY_SILVER, product

FIXTURES = Path(__file__).parent / "fixtures"
CATEGORY = json.loads((FIXTURES / "category_MLA3697.json").read_text())
ATTRIBUTES = json.loads((FIXTURES / "category_MLA3697_attributes.json").read_text())
DISCOVERY = json.loads((FIXTURES / "domain_discovery_sony.json").read_text())


class FakeCatalog:
    def __init__(self, by_text=None, by_gtin=None, predictions=DISCOVERY, error=None):
        self.by_text = by_text or []
        self.by_gtin = by_gtin or []
        self.predictions = predictions
        self.error = error
        self.calls = []

    def predict_category(self, query, limit=3):
        self.calls.append(("predict", query))
        return self.predictions

    def search_by_identifier(self, gtin):
        self.calls.append(("gtin", gtin))
        if self.error:
            raise self.error
        return self.by_gtin

    def search_by_text(self, query, domain_id=None, limit=10):
        self.calls.append(("text", query, domain_id))
        if self.error:
            raise self.error
        return self.by_text

    def product(self, product_id):
        return next((c for c in self.by_text + self.by_gtin if c.get("id") == product_id), {})

    def item(self, item_id):
        raise MeliAPIError("GET", f"/items/{item_id}", 404, "not_found", "no")

    def top_values(self, domain_id, attribute_id, limit=8):
        self.calls.append(("top_values", attribute_id))
        return []

    def category(self, category_id):
        return CATEGORY

    def category_attributes(self, category_id):
        return ATTRIBUTES


class FakeVision:
    def __init__(self, result):
        self.result = result

    def analyze(self, images, notes):
        return AgentOutcome(self.result, "claude-opus-5-5", 1, 1, None)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "productos"


@pytest.fixture
def sessions(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/i.db")
    init_db(engine)
    return make_session_factory(engine)


def analyzed_product(sessions, root, result, notes="estado: usado"):
    make_photo(root / "auriculares" / "a.jpg")
    (root / "auriculares" / "info.txt").write_text(notes)
    for f in (root / "auriculares").iterdir():
        os.utime(f, (1, 1))
    FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()
    analyzer = ProductAnalyzer(sessions, root, FakeVision(result), ConditionPolicy(), max_images=10, min_attribute_confidence=0.7)
    with sessions() as session:
        pid = session.scalars(select(Product.id)).one()
    analyzer.analyze(pid)
    return pid


def get(sessions, pid) -> Product:
    with sessions() as session:
        p = session.get(Product, pid)
        p.identifications  # carga
        return p


def identifier(sessions, catalog):
    return ProductIdentifier(sessions, catalog, min_attribute_confidence=0.7)


@pytest.mark.smoke
def test_exact_match_marks_product_identified_with_category_and_attributes(sessions, root):
    pid = analyzed_product(sessions, root, vision_result())
    catalog = FakeCatalog(by_text=[SONY_SILVER, SONY_BLACK])

    report = identifier(sessions, catalog).identify(pid)

    assert report.status == ProductStatus.IDENTIFIED
    p = get(sessions, pid)
    ident = p.identifications[-1]
    assert (ident.category_id, ident.domain_id) == ("MLA3697", "MLA-HEADPHONES")
    assert ident.catalog_product_id == "MLA1"
    assert ident.match_level == "exacto"
    assert ident.attributes["BRAND"]["source"] == "catálogo"
    assert ident.attributes["ITEM_CONDITION"]["value"] == "Usado"
    assert ident.missing_required == []
    assert set(ident.allowed_conditions) == {"new", "used", "refurbished", "open_box"}
    assert ("text", "Sony WH-1000XM5 Negro", "MLA-HEADPHONES") in catalog.calls


def test_barcode_is_searched_first(sessions, root):
    pid = analyzed_product(sessions, root, vision_result(barcode=detected("4548736132566")))
    catalog = FakeCatalog(by_gtin=[SONY_BLACK])
    identifier(sessions, catalog).identify(pid)
    assert ("gtin", "4548736132566") in catalog.calls
    assert not any(c[0] == "text" for c in catalog.calls)
    assert get(sessions, pid).identifications[-1].catalog_product_id == "MLA1"


def test_ambiguous_catalog_sends_to_review_without_associating(sessions, root):
    pid = analyzed_product(sessions, root, vision_result(color=detected(None, 0.0, "no se ve")))
    identifier(sessions, FakeCatalog(by_text=[SONY_BLACK, SONY_SILVER])).identify(pid)
    p = get(sessions, pid)
    assert p.status == ProductStatus.NEEDS_REVIEW
    assert p.identifications[-1].catalog_product_id is None
    assert any("varios productos del catálogo" in r for r in p.review_reasons)


def test_catalog_required_without_exact_match_is_flagged(sessions, root):
    pid = analyzed_product(sessions, root, vision_result(color=detected(None, 0.0, "no se ve")))
    required = [product("MLA1", "Sony WH-1000XM5 Negro", strategy="catalog_required"),
                product("MLA2", "Sony WH-1000XM5 Plata", color="Plata", strategy="catalog_required")]
    identifier(sessions, FakeCatalog(by_text=required)).identify(pid)
    assert any("obligatoriamente en catálogo" in r for r in get(sessions, pid).review_reasons)


def test_condition_not_admitted_by_category_is_flagged(sessions, root, monkeypatch):
    pid = analyzed_product(sessions, root, vision_result())
    only_new = [dict(a, values=[{"id": "1", "name": "Nuevo"}]) if a["id"] == "ITEM_CONDITION" else a for a in ATTRIBUTES]
    catalog = FakeCatalog(by_text=[SONY_BLACK])
    monkeypatch.setattr(catalog, "category_attributes", lambda cid: only_new)
    identifier(sessions, catalog).identify(pid)
    assert any("no admite el estado 'Usado'" in r for r in get(sessions, pid).review_reasons)


def test_vision_review_reasons_are_kept(sessions, root):
    # estado sin confirmar (nuevo sin caja sellada) + identificación exacta
    result = vision_result(condition=assessment("new", 0.95, packaging="abierto_completo"))
    pid = analyzed_product(sessions, root, result, notes="notas: x")
    identifier(sessions, FakeCatalog(by_text=[SONY_BLACK])).identify(pid)
    p = get(sessions, pid)
    assert p.status == ProductStatus.NEEDS_REVIEW
    assert any("caja sellada" in r for r in p.review_reasons)
    assert p.identifications[-1].catalog_product_id == "MLA1"


def test_low_confidence_photo_attributes_are_not_counted(sessions, root):
    pid = analyzed_product(sessions, root, vision_result(model=detected("WH-1000XM5", 0.5)))
    identifier(sessions, FakeCatalog(by_text=[])).identify(pid)
    ident = get(sessions, pid).identifications[-1]
    assert "MODEL" not in ident.attributes
    assert "MODEL" in {r["id"] for r in ident.missing_required}


def test_pending_ids_only_once_per_version(sessions, root):
    pid = analyzed_product(sessions, root, vision_result())
    ident = identifier(sessions, FakeCatalog(by_text=[SONY_BLACK]))
    assert ident.pending_ids() == [pid]
    ident.identify(pid)
    assert ident.pending_ids() == []


def test_api_error_is_reported_and_can_be_retried(sessions, root):
    pid = analyzed_product(sessions, root, vision_result())
    error = MeliAPIError("GET", "/products/search", 500, "internal_error", "boom")
    ident = identifier(sessions, FakeCatalog(error=error))
    report = ident.identify(pid)
    assert "Error consultando Mercado Libre (500)" in report.message
    assert get(sessions, pid).last_error.startswith("Error consultando")
    assert ident.pending_ids() == [pid]


def test_identify_command_and_show(sessions, root, tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    pid = analyzed_product(sessions, root, vision_result())
    db = sessions.kw["bind"].url
    settings = Settings(_env_file=None, database_url=str(db), products_dir=root)

    @contextmanager
    def fake_open(s):
        yield identifier(sessions, FakeCatalog(by_text=[SONY_BLACK]))

    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "open_identifier", fake_open)
    runner = CliRunner()

    result = runner.invoke(app, ["identify"])
    assert result.exit_code == 0, result.output
    assert "Identificado" in result.output

    shown = runner.invoke(app, ["show", str(pid)])
    assert "Electrónica, Audio y Video > Audio > Auriculares (MLA3697)" in shown.output
    assert "Coincidencia exacta" in shown.output
    assert "Caja abierta" in shown.output  # estados admitidos


def test_identify_without_linked_account_explains_what_to_do(tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/x.db", products_dir=tmp_path / "p")
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    result = CliRunner().invoke(app, ["identify"])
    assert "./meli setup" in result.output


def test_legacy_fingerprint_is_migrated_without_paying_a_new_analysis(sessions, root):
    """Huella de antes de 2026-11-13 (fotos + info.txt): mismas fotos, no se vuelve a analizar."""
    pid = analyzed_product(sessions, root, vision_result())
    identifier(sessions, FakeCatalog(by_text=[SONY_SILVER, SONY_BLACK])).identify(pid)
    with sessions.begin() as s:
        p = s.get(Product, pid)
        for row in [p, *p.analyses, *p.identifications]:
            row.fingerprint = "legacy"
    notes = root / "auriculares" / "info.txt"
    notes.write_text("estado: usado\nColor: Negro")
    os.utime(notes, (2, 2))
    FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()
    with sessions() as s:
        p = s.get(Product, pid)
        assert p.status != ProductStatus.PENDING_ANALYSIS
        assert p.fingerprint != "legacy"
        assert all(row.fingerprint == p.fingerprint for row in [*p.analyses, *p.identifications])


class CatalogByCategory(FakeCatalog):
    """Devuelve la categoría pedida (para probar la elección del vendedor)."""

    def category(self, category_id):
        names = {"MLA3697": "Auriculares", "MLA1631": "Mesas de luz"}
        if category_id not in names:
            raise MeliAPIError("GET", f"/categories/{category_id}", 404, "not_found", "no")
        return {**CATEGORY, "id": category_id, "name": names[category_id],
                "path_from_root": [{"id": "MLA1574", "name": "Hogar"}, {"id": category_id, "name": names[category_id]}]}


def test_seller_chosen_category_overrides_the_predictor(sessions, root):
    pid = analyzed_product(sessions, root, vision_result())
    ident = identifier(sessions, CatalogByCategory(by_text=[SONY_SILVER, SONY_BLACK]))
    ident.identify(pid)
    assert get(sessions, pid).identifications[-1].category_id == "MLA3697"

    with sessions.begin() as session:
        session.get(Product, pid).category_override = "MLA1631"
    ident.identify(pid)
    chosen = get(sessions, pid).identifications[-1]
    assert chosen.category_id == "MLA1631" and chosen.category_path == ["Hogar", "Mesas de luz"]

    options = ident.category_options(pid, "mesa de luz")
    assert options and options[0]["path"][-1]  # predictor + ruta de cada categoría
    assert ident.category_label("MLA1631") == ["Hogar", "Mesas de luz"]
    with pytest.raises(MeliAPIError):
        ident.category_label("MLA999")
