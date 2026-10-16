"""Regresiones de la code review del resto del repo (Fases 1 a 3)."""

import os
from datetime import timedelta
from unittest import mock

import pytest
from sqlalchemy import select

from conftest import token_response
from helpers import make_photo, vision_result
from meli.agents.condition import ConditionPolicy
from meli.catalog.matcher import EXACT, PROBABLE, match
from meli.db.models import Product, ProductStatus
from meli.db.session import init_db, make_engine, make_session_factory
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from test_analysis import FakeAgent
from test_organize import FakeGroupingAgent, group, loose, organizer
from meli.agents.grouping import GroupingResult


@pytest.fixture
def env(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/r.db")
    init_db(engine)
    return make_session_factory(engine), tmp_path / "productos"


def scan(sessions, root):
    return FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()


def folder(root, name, seed=1):
    make_photo(root / name / "a.jpg", seed=seed)
    os.utime(root / name / "a.jpg", (1, 1))


def status(sessions, name):
    with sessions() as s:
        return s.scalars(select(Product).where(Product.folder_path == name)).one().status


def test_folder_that_comes_back_recovers_its_progress(env):
    sessions, root = env
    folder(root, "auriculares")
    scan(sessions, root)
    with sessions() as s:
        pid = s.scalars(select(Product.id)).one()
    ProductAnalyzer(sessions, root, FakeAgent(), ConditionPolicy(), max_images=10, min_attribute_confidence=0.7).analyze(pid)
    assert status(sessions, "auriculares") in (ProductStatus.ANALYZED, ProductStatus.NEEDS_REVIEW)
    before = status(sessions, "auriculares")

    (root / "auriculares").rename(root.parent / "afuera")
    scan(sessions, root)
    assert status(sessions, "auriculares") == ProductStatus.FOLDER_MISSING
    (root.parent / "afuera").rename(root / "auriculares")
    scan(sessions, root)
    assert status(sessions, "auriculares") == before  # sin repetir el análisis


def test_duplicate_becomes_original_when_original_disappears(env):
    sessions, root = env
    folder(root, "a_original")
    scan(sessions, root)
    folder(root, "b_copia")
    scan(sessions, root)
    assert status(sessions, "b_copia") == ProductStatus.DUPLICATE
    for f in (root / "a_original").iterdir():
        f.unlink()
    (root / "a_original").rmdir()
    scan(sessions, root)
    assert status(sessions, "b_copia") == ProductStatus.PENDING_ANALYSIS


def test_error_in_one_folder_does_not_discard_the_others(env):
    sessions, root = env
    folder(root, "a_bien", seed=1)
    folder(root, "b_mal", seed=2)
    real_inspect = __import__("meli.ingest.scanner", fromlist=["inspect_image"]).inspect_image

    def flaky(path, threshold):
        if "b_mal" in str(path):
            raise PermissionError(13, "Permission denied")
        return real_inspect(path, threshold)

    with mock.patch("meli.ingest.scanner.inspect_image", side_effect=flaky):
        summary = scan(sessions, root)
    assert summary.new == ["a_bien"]
    assert summary.errors[0][0] == "b_mal" and "Permission denied" in summary.errors[0][1]
    assert status(sessions, "a_bien") == ProductStatus.PENDING_ANALYSIS


def test_unreadable_photo_fails_only_that_product(env):
    sessions, root = env
    folder(root, "auriculares")
    scan(sessions, root)
    (root / "auriculares" / "a.jpg").write_bytes(b"ya no es una imagen")
    with sessions() as s:
        pid = s.scalars(select(Product.id)).one()
    report = ProductAnalyzer(sessions, root, FakeAgent(), ConditionPolicy(), max_images=10, min_attribute_confidence=0.7).analyze(pid)
    assert report.status == ProductStatus.ANALYSIS_ERROR
    assert "No se pudo abrir la foto a.jpg" in report.message


def test_substring_model_without_model_attribute_is_never_exact():
    candidate = {"id": "MLA1", "name": "Apple iPhone 13 Pro 128 GB", "domain_id": "MLA-CELLPHONES",
                 "attributes": [{"id": "BRAND", "value_name": "Apple"}]}
    seen = dict(brand="Apple", model="iPhone 13", model_number=None, color=None, capacity=None, size=None, version=None, variant=None)
    result = match([candidate], seen, by_gtin=False)
    assert result.level == PROBABLE
    assert result.level != EXACT


def test_folder_names_are_compared_without_case(tmp_path):
    root = tmp_path / "productos"
    (root / "Sony_WH-1000XM5").mkdir(parents=True)
    loose(root, ["a.jpg"])
    plan = organizer(root, FakeGroupingAgent(GroupingResult(groups=[group([1])], unassigned=[]))).plan()
    assert plan.groups[0].folder == "sony_wh-1000xm5_2"


def test_valid_access_token_is_cached(tokens, linked, store):
    assert tokens.get_access_token() == "APP_USR-old-access"
    with mock.patch.object(store, "load", side_effect=AssertionError("no debería leer la base")):
        assert tokens.get_access_token() == "APP_USR-old-access"


def test_cache_expires_and_refreshes(tokens, linked, store, clock, mock_api):
    mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-new", "TG-new"))
    tokens.get_access_token()
    clock.advance(hours=6)
    assert tokens.get_access_token() == "APP_USR-new"
