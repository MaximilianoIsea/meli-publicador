import json
import os

import anthropic
import httpx2
import pytest
from anthropic import DefaultHttpxClient
from typer.testing import CliRunner

from helpers import make_photo
from meli.agents.claude import AgentError, AgentOutcome
from meli.agents.grouping import GroupingAgent, GroupingResult, PhotoGroup, UnassignedPhoto, normalize_grouping
from meli.ingest.images import PreparedImage
from meli.ingest.naming import folder_name, slugify
from meli.ingest.organizer import HISTORY_FILE, REVIEW_FOLDER, PhotoOrganizer


def group(indices, brand="Sony", model="WH-1000XM5", product_type="Auriculares", quantity=1, confidence=0.9, existing=None):
    return PhotoGroup(
        product_type=product_type,
        brand=brand,
        model=model,
        description=f"{product_type} {brand or ''}".strip(),
        image_indices=indices,
        quantity=quantity,
        confidence=confidence,
        reasoning="mismo color y logo",
        existing_product_id=existing,
    )


# --- nombres de carpeta -----------------------------------------------------
def test_folder_name_uses_brand_and_model():
    assert folder_name("Sony", "WH-1000XM5", "Auriculares", set()) == "sony_wh-1000xm5"


def test_folder_name_without_model_includes_product_type():
    assert folder_name("Nike", None, "Zapatillas", set()) == "zapatillas_nike"


def test_folder_name_only_product_type():
    assert folder_name(None, None, "Lámpara de pie", set()) == "lampara_de_pie"


def test_folder_name_fallback():
    assert folder_name(None, None, None, set()) == "producto"


def test_folder_name_avoids_repeating_brand():
    assert folder_name("Apple", "Apple iPhone 13 Pro", "Celular", set()) == "apple_iphone_13_pro"


def test_folder_name_is_short_and_cut_at_word_boundary():
    name = folder_name("Samsung", "Galaxy S24 Ultra 512GB Titanium Black Edición Especial", "Celular", set(), 30)
    assert len(name) <= 30
    assert name == "samsung_galaxy_s24_ultra_512gb"


def test_folder_name_resolves_collisions():
    taken = {"sony_wh-1000xm5", "sony_wh-1000xm5_2"}
    assert folder_name("Sony", "WH-1000XM5", None, taken) == "sony_wh-1000xm5_3"


def test_slugify_removes_accents_and_symbols():
    assert slugify("Café & Té / Edición ñ") == "cafe_te_edicion_n"


# --- normalización del agrupamiento ----------------------------------------
def test_normalize_keeps_valid_grouping():
    result = normalize_grouping(GroupingResult(groups=[group([1, 2]), group([3], brand="Nike")], unassigned=[]), 3)
    assert [g.image_indices for g in result.groups] == [[1, 2], [3]]
    assert result.unassigned == []


@pytest.mark.smoke
def test_photo_in_two_groups_goes_to_review():
    result = normalize_grouping(GroupingResult(groups=[group([1, 2]), group([2, 3])], unassigned=[]), 3)
    assert [g.image_indices for g in result.groups] == [[1], [3]]
    assert [u.image_index for u in result.unassigned] == [2]


def test_forgotten_and_out_of_range_photos_are_handled():
    result = normalize_grouping(GroupingResult(groups=[group([1, 9])], unassigned=[]), 3)
    assert result.groups[0].image_indices == [1]
    assert [u.image_index for u in result.unassigned] == [2, 3]


def test_empty_groups_are_dropped_and_quantity_is_at_least_one():
    raw = GroupingResult(groups=[group([7]), group([1], quantity=0)], unassigned=[UnassignedPhoto(image_index=2, reason="borrosa")])
    result = normalize_grouping(raw, 2)
    assert len(result.groups) == 1
    assert result.groups[0].quantity == 1
    assert result.unassigned[0].reason == "borrosa"


# --- organizador ------------------------------------------------------------
class FakeGroupingAgent:
    def __init__(self, result: GroupingResult | None = None, error: str | None = None):
        self.result = result
        self.error = error
        self.calls = []

    def group(self, images, existing=()):
        self.calls.append([i.filename for i in images])
        self.existing = existing
        if self.error:
            raise AgentError(self.error)
        ids = frozenset(p.product_id for p in existing)
        return AgentOutcome(normalize_grouping(self.result, len(images), ids), "claude-opus-5-5", 1, 1, None)


@pytest.fixture
def root(tmp_path):
    return tmp_path / "productos"


def loose(root, names, sub=None):
    folder = root / sub if sub else root
    for i, name in enumerate(names):
        make_photo(folder / name, seed=i + 10)
        os.utime(folder / name, (1, 1))


def organizer(root, agent, **kwargs):
    options = dict(settle_seconds=10, max_images=80, min_confidence=0.6, name_max_length=40)
    options.update(kwargs)
    return PhotoOrganizer(root, agent, **options)


def test_loose_photos_of_several_products_are_split_into_folders(root):
    loose(root, ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"])
    agent = FakeGroupingAgent(
        GroupingResult(
            groups=[
                group([1, 3, 4]),  # 3 fotos de unos auriculares
                group([2], brand="Nike", model=None, product_type="Zapatillas"),  # 1 foto
                group([5], brand=None, model=None, product_type="Termo", quantity=3),  # 3 unidades
            ],
            unassigned=[],
        )
    )
    org = organizer(root, agent)

    plan = org.plan()
    assert [(g.folder, [f.name for f in g.files]) for g in plan.groups] == [
        ("sony_wh-1000xm5", ["a.jpg", "c.jpg", "d.jpg"]),
        ("zapatillas_nike", ["b.jpg"]),
        ("termo", ["e.jpg"]),
    ]
    assert not any(root.joinpath(n).exists() for n in ("sony_wh-1000xm5",))  # plan no mueve nada

    org.apply(plan)

    assert sorted(p.name for p in (root / "sony_wh-1000xm5").iterdir()) == ["a.jpg", "c.jpg", "d.jpg"]
    assert [p.name for p in (root / "zapatillas_nike").iterdir()] == ["b.jpg"]
    assert (root / "termo" / "info.txt").read_text() == "cantidad: 3\n"
    assert not list(root.glob("*.jpg"))
    assert "a.jpg -> sony_wh-1000xm5/a.jpg" in (root / HISTORY_FILE).read_text()


def test_doubtful_and_unassigned_photos_go_to_review_folder(root):
    loose(root, ["a.jpg", "b.jpg", "c.jpg"])
    agent = FakeGroupingAgent(
        GroupingResult(
            groups=[group([1]), group([2], confidence=0.4)],
            unassigned=[UnassignedPhoto(image_index=3, reason="no se ve ningún producto")],
        )
    )
    org = organizer(root, agent)
    plan = org.plan()
    assert [g.folder for g in plan.groups] == ["sony_wh-1000xm5"]
    reasons = {p.name: r for p, r in plan.to_review}
    assert reasons["b.jpg"].startswith("Agrupación dudosa (40%)")
    assert reasons["c.jpg"] == "no se ve ningún producto"

    org.apply(plan)
    assert sorted(p.name for p in (root / REVIEW_FOLDER).iterdir()) == ["b.jpg", "c.jpg"]


def test_existing_folder_names_are_not_reused(root):
    (root / "sony_wh-1000xm5").mkdir(parents=True)
    loose(root, ["a.jpg"])
    plan = organizer(root, FakeGroupingAgent(GroupingResult(groups=[group([1])], unassigned=[]))).plan()
    assert plan.groups[0].folder == "sony_wh-1000xm5_2"


def test_mixed_subfolder_is_split_and_removed_when_empty(root):
    loose(root, ["a.jpg", "b.jpg"], sub="mezcla")
    agent = FakeGroupingAgent(
        GroupingResult(groups=[group([1]), group([2], brand="Nike", model="Air Max 90", product_type="Zapatillas")], unassigned=[])
    )
    org = organizer(root, agent)
    org.apply(org.plan(root / "mezcla"))
    assert (root / "sony_wh-1000xm5" / "a.jpg").exists()
    assert (root / "nike_air_max_90" / "b.jpg").exists()
    assert not (root / "mezcla").exists()


def test_files_being_copied_are_left_for_next_run(root):
    loose(root, ["a.jpg"])
    make_photo(root / "nueva.jpg")  # recién copiada
    agent = FakeGroupingAgent(GroupingResult(groups=[group([1])], unassigned=[]))
    plan = organizer(root, agent).plan()
    assert agent.calls == [["a.jpg"]]
    assert [p.name for p in plan.settling] == ["nueva.jpg"]


def test_corrupt_file_goes_to_review_without_calling_the_agent_for_it(root):
    loose(root, ["a.jpg"])
    (root / "roto.jpg").write_bytes(b"no es imagen")
    os.utime(root / "roto.jpg", (1, 1))
    agent = FakeGroupingAgent(GroupingResult(groups=[group([1])], unassigned=[]))
    plan = organizer(root, agent).plan()
    assert agent.calls == [["a.jpg"]]
    assert plan.to_review[0][0].name == "roto.jpg"


def test_too_many_photos_asks_to_split_in_batches(root):
    loose(root, ["a.jpg", "b.jpg", "c.jpg"])
    with pytest.raises(AgentError, match="tandas"):
        organizer(root, FakeGroupingAgent(), max_images=2).plan()


@pytest.mark.smoke
def test_moving_never_overwrites_existing_files(root):
    (root / "sony_wh-1000xm5").mkdir(parents=True)
    make_photo(root / "sony_wh-1000xm5" / "a.jpg", seed=99)
    loose(root, ["a.jpg"])
    org = organizer(root, FakeGroupingAgent(GroupingResult(groups=[group([1])], unassigned=[])))
    plan = org.plan()
    plan.groups[0].folder = "sony_wh-1000xm5"  # forzar el mismo destino
    org.apply(plan)
    assert sorted(p.name for p in (root / "sony_wh-1000xm5").iterdir()) == ["a.jpg", "a_2.jpg"]


# --- Grouping Agent con el SDK real (transporte simulado) -----------------
def test_grouping_agent_sends_all_photos_and_normalizes_answer():
    raw = GroupingResult(groups=[group([1, 2, 2]), group([2])], unassigned=[])
    requests = []

    def handler(request):
        requests.append(request)
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": raw.model_dump_json()}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 9000, "output_tokens": 300},
            },
        )

    client = anthropic.Anthropic(
        api_key="sk-ant-test", max_retries=0, http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    )
    images = [PreparedImage(f"{n}.jpg", "image/jpeg", "AAAA") for n in "abc"]

    outcome = GroupingAgent(client, model="claude-opus-5-5", effort="high").group(images)

    body = json.loads(requests[0].content)
    assert sum(1 for c in body["messages"][0]["content"] if c["type"] == "image") == 3
    assert body["fallbacks"] == "default"
    # la foto 2 aparece en dos grupos: va a revisión; la 3 no se asignó
    assert [g.image_indices for g in outcome.result.groups] == [[1]]
    assert [u.image_index for u in outcome.result.unassigned] == [2, 3]


# --- CLI ------------------------------------------------------------------
def test_organize_command_shows_plan_and_moves_after_confirmation(root, tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    loose(root, ["a.jpg", "b.jpg"])
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/c.db", products_dir=root)
    agent = FakeGroupingAgent(
        GroupingResult(groups=[group([1, 2], quantity=1)], unassigned=[])
    )
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "build_organizer", lambda s: organizer(root, agent))
    monkeypatch.setattr(cli_products, "has_anthropic_credentials", lambda s: True)

    declined = CliRunner().invoke(app, ["organize"], input="n\n")
    assert "sony_wh-1000xm5/  (2 foto(s))" in declined.output
    assert "No se movió nada" in declined.output
    assert (root / "a.jpg").exists()

    accepted = CliRunner().invoke(app, ["organize"], input="s\n")
    assert accepted.exit_code == 0, accepted.output
    assert (root / "sony_wh-1000xm5" / "a.jpg").exists()


def test_process_organizes_loose_photos_before_scanning(root, tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    loose(root, ["a.jpg"])
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/c.db", products_dir=root)
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(
        cli_products, "build_organizer",
        lambda s: organizer(root, FakeGroupingAgent(GroupingResult(groups=[group([1])], unassigned=[]))),
    )
    monkeypatch.setattr(cli_products, "has_anthropic_credentials", lambda s: True)
    monkeypatch.setattr(cli_products, "build_analyzer", lambda s, sess: type("A", (), {"pending_ids": lambda self, retry_errors: []})())

    result = CliRunner().invoke(app, ["process", "--si"])

    assert result.exit_code == 0, result.output
    assert "Listo: 1 foto(s) movidas" in result.output
    # la carpeta recién creada se escanea en la misma corrida... salvo que la foto movida sea "reciente"
    assert "sony_wh-1000xm5" in result.output


def test_loose_photos_without_credentials_get_a_hint(root, tmp_path, monkeypatch):
    from meli import cli_products
    from meli.cli import app
    from meli.config import Settings

    loose(root, ["a.jpg"])
    settings = Settings(_env_file=None, database_url=f"sqlite:///{tmp_path}/c.db", products_dir=root)
    monkeypatch.setattr(cli_products, "get_settings", lambda: settings)
    monkeypatch.setattr(cli_products, "build_organizer", lambda s: organizer(root, FakeGroupingAgent()))
    monkeypatch.setattr(cli_products, "has_anthropic_credentials", lambda s: False)

    result = CliRunner().invoke(app, ["organize"])
    assert "falta la API key" in result.output
    assert (root / "a.jpg").exists()



# --- fotos nuevas de un producto que ya existe (nota de la Fase 4) ---------
def existing_sony(root):
    from meli.agents.grouping import ExistingProduct

    return ExistingProduct(1, "sony_wh-1000xm5", "Auriculares Sony WH-1000XM5", PreparedImage("frente.jpg", "image/jpeg", "AAAA"))


def test_new_photos_of_an_existing_product_go_to_its_folder(root):
    (root / "sony_wh-1000xm5").mkdir(parents=True)
    loose(root, ["a.jpg", "b.jpg"])
    agent = FakeGroupingAgent(GroupingResult(groups=[group([1, 2], quantity=3, existing=1)], unassigned=[]))
    org = organizer(root, agent)

    plan = org.plan(existing=[existing_sony(root)])

    assert plan.groups[0].folder == "sony_wh-1000xm5"
    assert plan.groups[0].existing_product_id == 1
    org.apply(plan)
    assert sorted(p.name for p in (root / "sony_wh-1000xm5").iterdir()) == ["a.jpg", "b.jpg"]
    assert not (root / "sony_wh-1000xm5" / "info.txt").exists()  # nunca cambia el stock solo


def test_unknown_existing_product_id_is_ignored(root):
    loose(root, ["a.jpg"])
    agent = FakeGroupingAgent(GroupingResult(groups=[group([1], existing=99)], unassigned=[]))
    plan = organizer(root, agent).plan(existing=[existing_sony(root)])
    assert plan.groups[0].existing_product_id is None
    assert plan.groups[0].folder == "sony_wh-1000xm5"  # carpeta nueva con nombre por marca/modelo


def test_grouping_agent_receives_existing_covers_separately():
    from meli.agents.grouping import ExistingProduct

    raw = GroupingResult(groups=[group([1], existing=1)], unassigned=[])
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": raw.model_dump_json()}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = anthropic.Anthropic(api_key="sk-ant-test", max_retries=0, http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    existing = [ExistingProduct(1, "sony", "Auriculares Sony", PreparedImage("c.jpg", "image/jpeg", "CCCC"))]
    outcome = GroupingAgent(client, model="claude-opus-5-5", effort="high").group([PreparedImage("a.jpg", "image/jpeg", "AAAA")], existing)

    texts = [c["text"] for c in requests[0]["messages"][0]["content"] if c["type"] == "text"]
    assert any("Portada del producto existente #1" in t for t in texts)
    assert "Imagen 1 (a.jpg):" in texts  # las fotos nuevas siguen numeradas desde 1
    assert outcome.result.groups[0].existing_product_id == 1
