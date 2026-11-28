"""Lectura local (gratis) del código de barras y su uso antes de la IA."""

import pytest
import zxingcpp
from PIL import Image

from helpers import vision_result
from meli.db.models import CatalogIdentification, PriceRecommendation, ProductImage
from meli.ingest.barcodes import gtin_valid, read_gtin
from meli.ingest.images import inspect_image
from meli.orchestrator.questions import build_questions, with_declared
from test_identification import FakeCatalog, analyzed_product, identifier, root, sessions  # noqa: F401
from test_catalog import SONY_BLACK
from test_pricing import CatalogWithBuyBox, FakeResearch, identified, pricer

CODE = "7791234567898"


def barcode_photo(path, code=CODE):
    img = zxingcpp.write_barcode_to_image(zxingcpp.create_barcode(code, zxingcpp.BarcodeFormat.EAN13), scale=4)
    canvas = Image.new("RGB", (1600, 1200), "white")
    canvas.paste(Image.fromarray(img) if not isinstance(img, Image.Image) else img, (300, 400))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path)
    return path


def test_check_digit():
    assert gtin_valid(CODE) and gtin_valid("4548736132566")
    assert not gtin_valid("7791234567897") and not gtin_valid("12345") and not gtin_valid("abc")


def test_reads_the_barcode_from_a_photo(tmp_path):
    report = inspect_image(barcode_photo(tmp_path / "caja.jpg"), blur_threshold=0)
    assert report.barcode == CODE
    assert read_gtin(Image.new("RGB", (800, 600), "white")) is None


def test_local_barcode_completes_vision_and_removes_the_photo_question(sessions, root):  # noqa: F811
    result = with_declared(vision_result(), {}, CODE)
    assert result.barcode.value == CODE and result.barcode.confidence == 1.0
    pid = analyzed_product(sessions, root, vision_result(product_type=vision_result().product_type))
    with sessions() as s:
        from meli.db.models import Product
        product = s.get(Product, pid)
        figure = vision_result()
        figure.series_number = figure.model
        assert not any(q.key == "foto_codigo" for q in build_questions(product, with_declared(figure, {}, CODE), None))


def test_identification_searches_by_the_local_barcode(sessions, root):  # noqa: F811
    pid = analyzed_product(sessions, root, vision_result())
    with sessions.begin() as s:
        s.query(ProductImage).filter_by(product_id=pid).update({"barcode": CODE})
    catalog = FakeCatalog(by_gtin=[SONY_BLACK])
    identifier(sessions, catalog).identify(pid)
    assert ("gtin", CODE) in catalog.calls
    with sessions() as s:
        assert s.query(CatalogIdentification).one().catalog_product_id == "MLA1"


@pytest.mark.smoke
def test_exact_catalog_match_with_buy_box_skips_the_paid_search(sessions, root):  # noqa: F811
    pid = identified(sessions, root)
    research = FakeResearch()
    pr = pricer(sessions, research=research, catalog=CatalogWithBuyBox(), skip_with_buy_box=True)
    assert pr.needs_research(pid) is False
    pr.price(pid)
    assert research.facts is None  # no se llamó a la búsqueda web
    with sessions() as s:
        rec = s.query(PriceRecommendation).one()
        assert rec.recommended_price and rec.confidence == "alta" and rec.web_searches in (None, 0)
        assert "no se buscó en la web" in rec.summary
