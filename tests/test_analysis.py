import os

import pytest
from sqlalchemy import select
from typer.testing import CliRunner

from helpers import assessment, detected, make_photo, vision_result
from meli.agents.condition import ConditionPolicy
from meli.agents.claude import AgentError, AgentOutcome
from meli.db.models import Product, ProductStatus, VisionAnalysis
from meli.db.session import init_db, make_engine, make_session_factory
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer


class FakeAgent:
    def __init__(self, result=None, error=None, on_call=None):
        self.result = result or vision_result()
        self.error = error
        self.on_call = on_call
        self.calls = []

    def analyze(self, images, seller_notes):
        self.calls.append(([i.filename for i in images], seller_notes))
        if self.on_call:
            self.on_call()
        if self.error:
            raise AgentError(self.error)
        return AgentOutcome(self.result, "claude-opus-5-5", 3000, 400, "req_1")


@pytest.fixture
def root(tmp_path):
    return tmp_path / "productos"


@pytest.fixture
def sessions(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path}/a.db")
    init_db(engine)
    return make_session_factory(engine)


def add_folder(root, name, n_photos=2, notes=None, **photo_kwargs):
    for i in range(n_photos):
        make_photo(root / name / f"foto{i}.jpg", seed=hash(name) % 1000 + i, **photo_kwargs)
    if notes:
        (root / name / "info.txt").write_text(notes)
    for f in (root / name).iterdir():
        os.utime(f, (1, 1))


def scan(sessions, root):
    FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()


def analyzer(sessions, root, agent, max_images=10):
    return ProductAnalyzer(sessions, root, agent, ConditionPolicy(), max_images=max_images, min_attribute_confidence=0.7)


def only_product(sessions) -> Product:
    with sessions() as session:
        return session.scalars(select(Product)).one()


def test_confident_analysis_marks_product_analyzed(sessions, root):
    add_folder(root, "auriculares", notes="estado: usado")
    scan(sessions, root)
    agent = FakeAgent()

    report = analyzer(sessions, root, agent).analyze(only_product(sessions).id)

    assert report.status == ProductStatus.ANALYZED
    p = only_product(sessions)
    assert (p.brand, p.model, p.condition, p.condition_source) == ("Sony", "WH-1000XM5", "used", "vendedor")
    assert p.cosmetic_grade == "muy_bueno"
    assert p.confidence == 0.95
    assert agent.calls[0][1] == "estado: usado"
    with sessions() as session:
        saved = session.scalars(select(VisionAnalysis)).one()
        assert saved.result["brand"]["value"] == "Sony"
        assert saved.input_tokens == 3000


def test_doubtful_condition_sends_product_to_review(sessions, root):
    add_folder(root, "auriculares")
    scan(sessions, root)
    agent = FakeAgent(vision_result(condition=assessment("new", 0.95, packaging="abierto_completo")))

    report = analyzer(sessions, root, agent).analyze(only_product(sessions).id)

    assert report.status == ProductStatus.NEEDS_REVIEW
    p = only_product(sessions)
    assert p.condition is None
    assert any("caja sellada" in r for r in p.review_reasons)


def test_unknown_brand_sends_product_to_review(sessions, root):
    add_folder(root, "auriculares", notes="estado: usado")
    scan(sessions, root)
    agent = FakeAgent(vision_result(brand=detected(None, 0.0, "sin logo visible")))

    analyzer(sessions, root, agent).analyze(only_product(sessions).id)

    p = only_product(sessions)
    assert p.status == ProductStatus.NEEDS_REVIEW
    assert p.review_reasons == ["No se pudo determinar marca: sin logo visible"]


def test_agent_error_is_saved_and_can_be_retried(sessions, root):
    add_folder(root, "auriculares")
    scan(sessions, root)
    az = analyzer(sessions, root, FakeAgent(error="No hay conexión con la API de Anthropic."))
    product_id = only_product(sessions).id

    report = az.analyze(product_id)

    assert report.status == ProductStatus.ANALYSIS_ERROR
    assert only_product(sessions).last_error == "No hay conexión con la API de Anthropic."
    assert az.pending_ids() == []
    assert az.pending_ids(retry_errors=True) == [product_id]


def test_result_is_discarded_if_folder_changes_during_analysis(sessions, root):
    add_folder(root, "auriculares")
    scan(sessions, root)

    def add_photo_meanwhile():
        make_photo(root / "auriculares" / "nueva.jpg", seed=99)
        os.utime(root / "auriculares" / "nueva.jpg", (1, 1))
        scan(sessions, root)

    report = analyzer(sessions, root, FakeAgent(on_call=add_photo_meanwhile)).analyze(only_product(sessions).id)

    assert "cambió" in report.message
    p = only_product(sessions)
    assert p.status == ProductStatus.PENDING_ANALYSIS
    assert p.brand is None


def test_photos_without_warnings_are_sent_first_up_to_the_limit(sessions, root):
    make_photo(root / "auriculares" / "a_borrosa.jpg", blur=12, seed=1)
    make_photo(root / "auriculares" / "b_nitida.jpg", seed=2)
    make_photo(root / "auriculares" / "c_nitida.jpg", seed=3)
    for f in (root / "auriculares").iterdir():
        os.utime(f, (1, 1))
    scan(sessions, root)
    agent = FakeAgent()

    analyzer(sessions, root, agent, max_images=2).analyze(only_product(sessions).id)

    assert agent.calls[0][0] == ["b_nitida.jpg", "c_nitida.jpg"]


def test_process_command_end_to_end(sessions, root, tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    add_folder(root, "auriculares", notes="estado: usado")
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/cli.db", products_dir=root)
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(
        cli_products, "build_analyzer", lambda s, sess: analyzer(sess, root, FakeAgent())
    )
    monkeypatch.setattr(cli_products, "has_anthropic_credentials", lambda s: True)

    runner = CliRunner()
    result = runner.invoke(app, ["process"])
    assert result.exit_code == 0, result.output
    assert "+ nuevo:       auriculares" in result.output
    assert "Analizado" in result.output

    shown = runner.invoke(app, ["show", "1"])
    assert shown.exit_code == 0, shown.output
    assert "WH-1000XM5 (95%)" in shown.output
    assert "Usado (según vendedor)" in shown.output

    listed = runner.invoke(app, ["products"])
    assert "Sony" in listed.output


def test_analyze_without_credentials_explains_what_to_do(tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/cli.db", products_dir=tmp_path / "p")
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "has_anthropic_credentials", lambda s: False)

    result = CliRunner().invoke(app, ["analyze"])

    assert result.exit_code == 1
    assert "./meli setup" in result.output
