"""Fase 4: reconocer productos que ya existen."""

import os

from PIL import Image, ImageEnhance
from sqlalchemy import select

from helpers import detected, make_photo, vision_result
from meli.agents.claude import AgentOutcome
from meli.agents.condition import ConditionPolicy
from meli.db.models import Product
from meli.ingest.images import dhash, hamming
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from meli.orchestrator.identification import ProductIdentifier
from meli.orchestrator.related import existing_products
from test_catalog import SONY_BLACK
from test_identification import FakeCatalog, root, sessions  # noqa: F401


class FakeVision:
    def __init__(self, results):
        self.results = results

    def analyze(self, images, notes):
        return AgentOutcome(self.results.pop(0), "claude-opus-5-5", 1, 1, None)


def setup_two(sessions, root, second_photo_seed=2, results=None, catalogs=None):  # noqa: F811
    for name, seed in (("a_sony", 1), ("b_otro", second_photo_seed)):
        make_photo(root / name / "foto.jpg", seed=seed)
        (root / name / "info.txt").write_text("estado: usado")
        for f in (root / name).iterdir():
            os.utime(f, (1, 1))
    FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()
    analyzer = ProductAnalyzer(sessions, root, FakeVision(results or [vision_result(), vision_result()]),
                               ConditionPolicy(), max_images=10, min_attribute_confidence=0.7)
    with sessions() as s:
        ids = list(s.scalars(select(Product.id).order_by(Product.folder_path)))
    for pid, catalog in zip(ids, catalogs or [FakeCatalog(by_text=[SONY_BLACK])] * 2):
        analyzer.analyze(pid)
        ProductIdentifier(sessions, catalog, min_attribute_confidence=0.7).identify(pid)
    return ids


def reasons(sessions, pid):  # noqa: F811
    with sessions() as s:
        return s.get(Product, pid).review_reasons


def test_same_catalog_product_is_flagged_on_the_newer_one(sessions, root):  # noqa: F811
    first, second = setup_two(sessions, root)
    assert not any("Posible mismo producto" in r for r in reasons(sessions, first))
    flagged = [r for r in reasons(sessions, second) if "Posible mismo producto" in r]
    assert flagged and "#%d (a_sony)" % first in flagged[0]
    assert "mismo producto del catálogo" in flagged[0]


def test_same_brand_and_model_without_catalog_is_flagged(sessions, root):  # noqa: F811
    first, second = setup_two(sessions, root, catalogs=[FakeCatalog(), FakeCatalog()])
    assert any("misma marca y modelo" in r for r in reasons(sessions, second))


def test_near_identical_photos_are_flagged_even_with_other_model(sessions, root):  # noqa: F811
    other = vision_result(brand=detected("Bose"), model=detected("700"))
    first, second = setup_two(sessions, root, second_photo_seed=1, results=[vision_result(), other],
                              catalogs=[FakeCatalog(), FakeCatalog()])
    # misma foto en las dos carpetas -> mismo sha (scanner la marca duplicada) o casi igual
    assert any("Posible mismo producto" in r for r in reasons(sessions, second))


def test_different_products_are_not_flagged(sessions, root):  # noqa: F811
    other = vision_result(brand=detected("Bose"), model=detected("700"))
    first, second = setup_two(sessions, root, results=[vision_result(), other], catalogs=[FakeCatalog(), FakeCatalog()])
    assert not any("Posible mismo producto" in r for r in reasons(sessions, second))


def test_dhash_tolerates_recompression_and_brightness(tmp_path):
    path = make_photo(tmp_path / "a.png", seed=5)
    with Image.open(path) as img:
        original = dhash(img)
        variant = ImageEnhance.Brightness(img.convert("RGB")).enhance(1.15).resize((1200, 900))
        assert hamming(original, dhash(variant)) <= 6
    with Image.open(make_photo(tmp_path / "b.png", seed=6)) as other:
        assert hamming(original, dhash(other)) > 6


def test_existing_products_lists_covers_for_the_agent(sessions, root):  # noqa: F811
    setup_two(sessions, root)
    with sessions() as s:
        found = existing_products(s, root)
    assert {p.folder for p in found} == {"a_sony", "b_otro"}
    assert all(p.cover.media_type == "image/jpeg" for p in found)
    assert "Sony" in found[0].description
