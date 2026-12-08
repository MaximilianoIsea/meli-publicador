"""Preguntas antes de investigar: generación, bloqueo, respuestas y recálculo sin IA."""

import os
from contextlib import contextmanager

from sqlalchemy import select
from typer.testing import CliRunner

from helpers import assessment, detected, vision_result
from meli.agents.condition import ConditionPolicy
from meli.db.models import Product, ProductStatus, VisionAnalysis
from meli.ingest.notes import update_notes_file
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from meli.orchestrator.questions import BLOCKS, IMPROVES, OPTIONAL, PENDING_FILENAME, PUBLISH, QuestionPlanner
from test_catalog import SONY_BLACK
from test_identification import ATTRIBUTES, FakeCatalog, analyzed_product, identifier, root, sessions  # noqa: F401
from test_pricing import FakeResearch, pricer

NONE = detected(None, 0.0, "no se ve")
FUNKO = vision_result(product_type=detected("Figura coleccionable"), brand=detected("Funko"), license=detected("Marvel"),
                      model=detected("War Machine"), series_number=detected("128"), barcode=NONE,
                      condition=assessment("new", 0.5, grade="como_nuevo", packaging="no_visible"))
MESA = vision_result(product_type=detected("Mesa de luz"), brand=NONE, model=NONE, model_number=NONE, unbranded=True,
                     condition=assessment("used", 0.8, grade="bueno"))
FURNITURE_ATTRS = ATTRIBUTES + [
    {"id": "HEIGHT", "name": "Altura", "tags": {"required": True}, "value_type": "number_unit"},
    {"id": "REQUIRES_ASSEMBLY", "name": "Requiere ensamblado", "tags": {"required": True}, "value_type": "boolean"},
]


class FurnitureCatalog(FakeCatalog):
    def category_attributes(self, category_id):
        return FURNITURE_ATTRS


def ready(sessions, root, result, notes="notas: -", catalog=None):  # noqa: F811
    pid = analyzed_product(sessions, root, result, notes=notes)
    identifier(sessions, catalog or FakeCatalog(by_text=[SONY_BLACK])).identify(pid)
    return pid


def questions(sessions, root, pid):  # noqa: F811
    pending = QuestionPlanner(sessions, root).update()
    return next((pq for pq in pending if pq.product_id == pid), None)


def test_figure_without_condition_blocks_with_suggestion_and_barcode_tip(sessions, root):  # noqa: F811
    pid = ready(sessions, root, FUNKO)
    pq = questions(sessions, root, pid)
    estado = pq.questions[0]
    assert (estado.key, estado.level, estado.suggestion) == ("estado", BLOCKS, "nuevo")
    assert "precinto" in estado.help
    assert any(q.kind == "photo" and q.level == IMPROVES for q in pq.questions)
    with sessions() as s:
        assert s.get(Product, pid).status == ProductStatus.MISSING_INFO
    text = (root / PENDING_FILENAME).read_text()
    assert "[BLOQUEA] Estado" in text and "War Machine #128" in text


def test_unbranded_item_blocks_research_until_dimensions_are_known(sessions, root):  # noqa: F811
    pid = ready(sessions, root, MESA, notes="estado: usado", catalog=FurnitureCatalog())
    pq = questions(sessions, root, pid)
    levels = {q.key: q.level for q in pq.questions}
    assert levels["Altura"] == BLOCKS and levels["material"] == IMPROVES
    assert levels["Requiere ensamblado"] == PUBLISH
    assert levels["costo"] == OPTIONAL
    assert pq.blocking
    with sessions() as s:
        assert s.get(Product, pid).status == ProductStatus.MISSING_INFO
    assert pid not in pricer(sessions).pending_ids()  # no se paga una búsqueda sin medidas


def test_answered_questions_are_not_asked_again(sessions, root):  # noqa: F811
    pid = ready(sessions, root, MESA, notes="estado: usado\nAltura: 55 cm\nmaterial: pino\ncosto: 1000\npeso: 5 kg",
                catalog=FurnitureCatalog())
    keys = {q.key for q in questions(sessions, root, pid).questions}
    assert keys == {"Requiere ensamblado", "Modelo"}  # sin marca: el modelo lo decide el vendedor


def test_seller_answers_fill_category_attributes(sessions, root):  # noqa: F811
    pid = ready(sessions, root, MESA, notes="estado: usado\nAltura: 55 cm", catalog=FurnitureCatalog())
    with sessions() as s:
        ident = s.get(Product, pid).identifications[-1]
    assert ident.attributes["HEIGHT"] == {"name": "Altura", "value": "55 cm", "source": "vendedor"}
    assert "HEIGHT" not in {m["id"] for m in ident.missing_required}


def test_product_with_only_optional_questions_is_not_listed(sessions, root):  # noqa: F811
    pid = ready(sessions, root, vision_result(), notes="estado: usado")
    assert questions(sessions, root, pid) is None
    assert not (root / PENDING_FILENAME).exists()


def test_answering_condition_recalculates_without_ai_and_unblocks(sessions, root):  # noqa: F811
    pid = ready(sessions, root, FUNKO)
    QuestionPlanner(sessions, root).update()
    update_notes_file(root / "auriculares", {"estado": "nuevo"})
    os.utime(root / "auriculares" / "info.txt", (5, 5))
    summary = FolderScanner(sessions, root, settle_seconds=10, blur_threshold=30).scan()
    assert summary.notes_updated == ["auriculares"]

    refresher = ProductAnalyzer(sessions, root, None, ConditionPolicy(), max_images=10, min_attribute_confidence=0.7)
    assert refresher.notes_changed_ids() == [pid]
    refresher.refresh_from_notes(pid)  # agent=None: si llamara a la IA, fallaría
    with sessions() as s:
        product = s.get(Product, pid)
        assert (product.condition, product.condition_source) == ("new", "vendedor")
        assert s.scalars(select(VisionAnalysis)).one()  # no hubo un análisis nuevo

    ident = identifier(sessions, FakeCatalog(by_text=[SONY_BLACK]))
    assert ident.pending_ids() == [pid]  # se vuelve a identificar (gratis)
    ident.identify(pid)
    QuestionPlanner(sessions, root).update()
    with sessions() as s:
        assert s.get(Product, pid).status != ProductStatus.MISSING_INFO
    assert pricer(sessions).pending_ids() == [pid]


def test_completar_writes_answers_and_applies_condition_in_batch(sessions, root, monkeypatch):  # noqa: F811
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    first = ready(sessions, root, FUNKO)
    settings = Settings(_env_file=None, database_url=str(sessions.kw["bind"].url), products_dir=root)
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    # estado=1 (nuevo); costo y peso: Enter para saltear; no recalcular
    result = CliRunner().invoke(app, ["completar"], input="1\n\n\nn\n")
    assert result.exit_code == 0, result.output
    assert "estado: nuevo" in (root / "auriculares" / "info.txt").read_text()
    assert "Guardado en auriculares/info.txt" in result.output


def test_price_asks_cost_confirmation_and_can_be_declined(sessions, root, monkeypatch):  # noqa: F811
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    pid = ready(sessions, root, vision_result(), notes="estado: usado")
    research = FakeResearch()
    research.called = False
    original = research.research

    def spy(facts):
        research.called = True
        return original(facts)

    research.research = spy
    settings = Settings(_env_file=None, database_url=str(sessions.kw["bind"].url), products_dir=root)

    @contextmanager
    def fake_open(s):
        yield pricer(sessions, research=research)

    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "open_pricer", fake_open)
    result = CliRunner().invoke(app, ["price"], input="\nn\n")  # modo por defecto, después "no"
    assert "Modos de búsqueda" in result.output and "economica" in result.output
    assert "Investigar 1 producto(s), búsqueda intensa, ≈ US$" in result.output
    assert "No se investigó nada" in result.output
    assert not research.called


def test_new_analysis_of_same_photos_triggers_identification_and_pricing(sessions, root):  # noqa: F811
    from test_identification import FakeVision

    pid = ready(sessions, root, vision_result(), notes="estado: usado")
    pr = pricer(sessions)
    pr.price(pid)
    ident = identifier(sessions, FakeCatalog(by_text=[SONY_BLACK]))
    assert ident.pending_ids() == [] and pr.pending_ids() == []

    ProductAnalyzer(sessions, root, FakeVision(vision_result()), ConditionPolicy(), max_images=10,
                    min_attribute_confidence=0.7).analyze(pid)  # mismo producto, prompt mejorado
    assert ident.pending_ids() == [pid]
    ident.identify(pid)
    assert pr.pending_ids() == [pid]


def test_branded_item_without_readable_brand_asks_manufacturer(sessions, root):  # noqa: F811
    result = vision_result(brand=NONE, license=detected("Marvel"), model=detected("Iron Man"))
    pid = ready(sessions, root, result, notes="estado: nuevo")
    keys = {q.key: q.level for q in questions(sessions, root, pid).questions}
    assert keys["Marca"] == IMPROVES


def test_declared_brand_is_used_to_search_the_catalog(sessions, root):  # noqa: F811
    result = vision_result(brand=NONE, license=detected("Marvel"), model=detected("Iron Man"))
    pid = analyzed_product(sessions, root, result, notes="estado: nuevo\nMarca: Diamond Select")
    catalog = FakeCatalog(by_text=[])
    identifier(sessions, catalog).identify(pid)
    text_queries = [c[1] for c in catalog.calls if c[0] == "text"]
    assert text_queries and "Diamond Select" in text_queries[0]


def test_collection_number_is_asked_and_used():
    from helpers import detected, vision_result
    from meli.db.models import Product
    from meli.orchestrator.questions import build_questions, with_declared

    none = detected(None, 0.0, "no se ve")
    figure = vision_result(product_type=detected("Figura coleccionable"), brand=detected("Eaglemoss"),
                           license=detected("Marvel"), model=detected("Iron Man"), series_number=none, barcode=none)
    product = Product(folder_path="x", seller_notes={}, condition="used")
    assert any(q.key == "Número de la colección" for q in build_questions(product, figure, None))
    product.seller_notes = {"extra": {"Número de la colección": "9"}}
    assert not any(q.key == "Número de la colección" for q in build_questions(product, figure, None))
    assert with_declared(figure, product.seller_notes).series_number.value == "9"


def test_unbranded_products_ask_for_the_model_with_a_generic_option():
    from types import SimpleNamespace

    from helpers import vision_result
    from meli.orchestrator.questions import build_questions

    result = vision_result().model_copy(update={"unbranded": True})
    product = SimpleNamespace(seller_notes={"raw": "estado: usado\nmaterial: pino"}, condition="used")
    ident = SimpleNamespace(missing_required=[{"id": "MODEL", "name": "Modelo"}], match_level="no_aplica", candidates=[])
    model = next(q for q in build_questions(product, result, ident) if q.key == "Modelo")
    assert model.options == ["Genérico"] and model.allow_other

    branded = vision_result()  # con marca, el modelo sale de la web o del catálogo: no se pregunta
    assert not any(q.key == "Modelo" for q in build_questions(product, branded, ident))
