"""Fase 5: textos, armado de la publicación, vista previa, aprobación y publicación."""

import json

import pytest
from PIL import Image
from sqlalchemy import select

from helpers import make_photo
from meli.agents.claude import AgentOutcome
from meli.db.models import Listing, ListingStatus, PriceHistory, Product, ProductStatus
from meli.errors import MeliAPIError
from meli.listing.agent import ListingTexts
from meli.listing.api import PICTURES_REQUIRED, Account
from meli.listing.payload import ListingInput, build_listing
from meli.listing.pictures import prepare_for_upload
from meli.listing.rules import clean_description, clean_name, fallback_name, name_problems
from meli.orchestrator.listing import ListingError, ListingService
from test_identification import ATTRIBUTES, CATEGORY, root, sessions  # noqa: F401
from test_pricing import identified, pricer

GTIN_CAUSE = {"type": "error", "code": "item.attribute.missing_conditional_required",
              "message": "The attributes [GTIN] are required for category [MLA3697]."}


class FakeAPI:
    def __init__(self, causes=None, existing=None, create_error=None, user_products=True):
        self.causes = causes if causes is not None else [{"type": "error", "code": PICTURES_REQUIRED, "message": "pics"}]
        self.existing = existing or []
        self.create_error = create_error
        self.user_products = user_products
        self.validated, self.uploads, self.created, self.descriptions = [], [], [], []

    def account(self):
        return Account(1, "VENDEDOR", self.user_products, "me2")

    def validate(self, payload):
        self.validated.append(payload)
        return [c for c in self.causes if not (c["code"] == PICTURES_REQUIRED and payload["pictures"])]

    def upload_picture(self, content, filename):
        self.uploads.append(content)
        return f"PIC{len(self.uploads)}"

    def create_item(self, payload):
        self.created.append(payload)
        if self.create_error:
            raise self.create_error
        return {"id": "MLA123", "permalink": "https://articulo.mercadolibre.com.ar/MLA-123", "status": "active",
                "user_product_id": "MLAU9", "price": payload["price"], "currency_id": "ARS"}

    def add_description(self, item_id, text):
        self.descriptions.append((item_id, text))

    def item(self, item_id):
        return {"id": item_id, "permalink": "https://x/" + item_id, "status": "active", "price": 1}

    def find_by_sku(self, sku):
        return self.existing

    def category(self, category_id):
        return CATEGORY

    def category_attributes(self, category_id):
        return ATTRIBUTES


class FakeAgent:
    def __init__(self, names=("Auriculares Sony WH-1000XM5 Negro", "Sony WH-1000XM5"), best=0):
        self.names, self.best, self.calls, self.facts = list(names), best, 0, None

    def write(self, facts, max_name_length):
        self.calls += 1
        self.facts = facts
        texts = ListingTexts(names=self.names, best=self.best, description="Auriculares <b>Sony</b> 🎧 con cancelación de ruido.")
        return AgentOutcome(texts, "claude-opus-5-5", 2000, 500, None)


def service(sessions, root, api=None, agent=None, warranty=("Sin garantía", "")):  # noqa: F811
    return ListingService(sessions, api or FakeAPI(), agent or FakeAgent(), root, listing_type="gold_special",
                          warranty_type=warranty[0], warranty_time=warranty[1], local_pick_up=False,
                          sku_prefix="MELIPUB", min_attribute_confidence=0.7)


def priced(sessions, root, notes="estado: usado\ncosto: 200000\npeso: 800 g"):  # noqa: F811
    pid = identified(sessions, root, notes=notes)
    pricer(sessions).price(pid)
    return pid


def listing_of(sessions, pid) -> Listing:  # noqa: F811
    with sessions() as s:
        return s.scalars(select(Listing).where(Listing.product_id == pid).order_by(Listing.id.desc())).first()


# --- reglas -----------------------------------------------------------------
def test_name_rules():
    assert clean_name("Funko Pop! Marvel: War Machine #128") == "Funko Pop Marvel War Machine 128"
    assert clean_name("Sony WH-1000XM5 - 15.5 cm") == "Sony WH-1000XM5 15.5 cm"
    assert name_problems("Funko Pop Nuevo Envío Gratis", 60) == ["menciona nuevo, envio, gratis (no se permite en el título)"]
    assert "máximo de la categoría es 10" in name_problems("Auriculares Sony", 10)[0]
    assert fallback_name(["Figura", "Funko", "Funko", "War Machine", "128"], 20) == "Figura Funko War"


def test_description_is_plain_text():
    text = clean_description("<p>Hola</p>\n\n\n\nLinda 😀 figura   \t con base")
    assert text == "Hola\n\nLinda figura con base"


def test_pictures_are_reencoded_without_metadata(tmp_path):
    path = make_photo(tmp_path / "a.jpg", size=(3000, 2000))
    img = Image.open(path)
    exif = img.getexif()
    exif[0x8825] = {2: (34, 36, 0)}  # GPSInfo
    img.save(path, exif=exif)
    out = tmp_path / "out.jpg"
    out.write_bytes(prepare_for_upload(path))
    with Image.open(out) as result:
        assert max(result.size) == 1920
        assert not result.getexif()


# --- armado -----------------------------------------------------------------
def base_input(**overrides) -> ListingInput:
    data = dict(name="Auriculares Sony WH-1000XM5", description="Texto", price=500000, quantity=1,
                listing_type_id="gold_special", sku="MELIPUB-1", condition="used",
                attributes={"BRAND": {"name": "Marca", "value": "Sony", "source": "catálogo"},
                            "MODEL": {"name": "Modelo", "value": "WH-1000XM5", "source": "catálogo"},
                            "NOT_IN_CATEGORY": {"name": "X", "value": "Y", "source": "web"}},
                seller_extra={}, barcode=None, category_id="MLA3697", category=CATEGORY, category_attributes=ATTRIBUTES,
                max_name_length=60, catalog_required_unmatched=False, user_products=True, shipping_mode="me2",
                local_pick_up=False, warranty_type="Sin garantía", warranty_time="")
    data.update(overrides)
    return ListingInput(**data)


def test_payload_uses_family_name_and_value_ids():
    built = build_listing(base_input())
    p = built.payload
    assert p["family_name"] == "Auriculares Sony WH-1000XM5" and "title" not in p
    assert "condition" not in p  # deprecado: el estado va en ITEM_CONDITION
    attrs = {a["id"]: a for a in p["attributes"]}
    assert attrs["ITEM_CONDITION"] == {"id": "ITEM_CONDITION", "value_id": "2230581"}
    assert attrs["SELLER_SKU"]["value_name"] == "MELIPUB-1"
    assert "NOT_IN_CATEGORY" not in attrs
    assert p["shipping"]["mode"] == "me2" and p["sale_terms"] == [{"id": "WARRANTY_TYPE", "value_name": "Sin garantía"}]
    assert built.blocking == []
    assert "title" in build_listing(base_input(user_products=False)).payload


def test_gtin_from_notes_number_or_reason():
    attrs = {a["id"]: a for a in build_listing(base_input(seller_extra={"código de barras": "4548736132566"})).payload["attributes"]}
    assert attrs["GTIN"]["value_name"] == "4548736132566"
    attrs = {a["id"]: a for a in build_listing(
        base_input(seller_extra={"Código de barras": "el producto no tiene código registrado"})).payload["attributes"]}
    assert attrs["EMPTY_GTIN_REASON"] == {"id": "EMPTY_GTIN_REASON", "value_id": "17055160"}
    assert "no es un código ni un motivo" in build_listing(base_input(seller_extra={"codigo": "no sé"})).blocking[0]


def test_blocking_controls():
    without_open_box = [a if a["id"] != "ITEM_CONDITION" else {**a, "values": [v for v in a["values"] if v["name"] != "Caja abierta"]}
                        for a in ATTRIBUTES]
    blocked = build_listing(base_input(condition="open_box", category_attributes=without_open_box)).blocking
    assert any("no admite el estado 'Caja abierta'" in b for b in blocked)
    assert any("precio mínimo" in b for b in build_listing(base_input(price=500)).blocking)
    assert any("90 días" in b for b in build_listing(base_input(condition="refurbished", warranty_time="30 días")).blocking)
    assert not build_listing(base_input(condition="refurbished", warranty_type="Garantía del vendedor",
                                        warranty_time="3 meses")).blocking
    assert any("catálogo" in b for b in build_listing(base_input(catalog_required_unmatched=True)).blocking)
    assert any("nuevo" in b for b in build_listing(base_input(name="Auriculares Sony nuevos nuevo")).blocking)
    warns = build_listing(base_input(price=100000, price_range=(400000, 600000), cost=200000)).warnings
    assert len(warns) == 2


# --- preparar ---------------------------------------------------------------
@pytest.mark.smoke
def test_prepare_creates_validated_draft(sessions, root):  # noqa: F811
    pid = priced(sessions, root)
    api, agent = FakeAPI(causes=[{"type": "error", "code": PICTURES_REQUIRED, "message": "pics"}, GTIN_CAUSE]), FakeAgent()
    report = service(sessions, root, api, agent).prepare(pid)
    listing = listing_of(sessions, pid)
    assert report.ai_used and not report.ready
    assert listing.name == "Auriculares Sony WH-1000XM5 Negro"
    assert listing.description.startswith("Auriculares Sony con cancelación de ruido.")
    assert "ESTADO: Usado" in listing.description
    assert listing.blocking == [b for b in listing.blocking if "código de barras" in b] and len(listing.blocking) == 1
    assert listing.price and listing.sku == f"MELIPUB-{pid}"
    assert "200000" not in json.dumps(agent.facts)  # el costo nunca va a la IA
    with sessions() as s:
        assert s.get(Product, pid).status == ProductStatus.DRAFT


def test_prepare_again_reuses_texts_and_keeps_edits(sessions, root):  # noqa: F811
    pid = priced(sessions, root)
    agent = FakeAgent()
    svc = service(sessions, root, FakeAPI(), agent)
    svc.prepare(pid)
    listing = svc.edit(listing_of(sessions, pid).id, price=777000)
    svc.prepare(pid)
    assert agent.calls == 1
    assert listing.price == 777000 and listing_of(sessions, pid).price == 777000
    assert listing_of(sessions, pid).edited == ["price"]


def test_invalid_suggested_names_fall_back_to_code(sessions, root):  # noqa: F811
    pid = priced(sessions, root)
    service(sessions, root, FakeAPI(), FakeAgent(names=["Auriculares Sony usados envio gratis"])).prepare(pid)
    assert listing_of(sessions, pid).name == "Auriculares inalámbricos Sony WH-1000XM5"


# --- publicar ---------------------------------------------------------------
def ready_draft(sessions, root, api):  # noqa: F811
    pid = priced(sessions, root)
    svc = service(sessions, root, api)
    svc.prepare(pid)
    return pid, svc, listing_of(sessions, pid)


@pytest.mark.smoke
def test_publish_uploads_pictures_creates_item_and_description(sessions, root):  # noqa: F811
    api = FakeAPI()
    pid, svc, listing = ready_draft(sessions, root, api)
    report = svc.publish(listing.id)
    assert report.item_id == "MLA123"
    created = api.created[0]
    assert created["pictures"] == [{"id": "PIC1"}] and created["family_name"] and "title" not in created
    assert api.descriptions == [("MLA123", listing.description)]
    with sessions() as s:
        saved = s.get(Listing, listing.id)
        assert (saved.status, saved.user_product_id, saved.description_uploaded) == (ListingStatus.PUBLISHED, "MLAU9", True)
        assert s.get(Product, pid).status == ProductStatus.PUBLISHED
        assert [h.price for h in s.scalars(select(PriceHistory))] == [created["price"]]
    assert svc.prepare(pid).message == "Ya está publicado."
    assert pid not in svc.pending_ids()


def test_existing_item_with_same_sku_is_recovered_not_duplicated(sessions, root):  # noqa: F811
    api = FakeAPI(existing=["MLA999"])
    _, svc, listing = ready_draft(sessions, root, api)
    report = svc.publish(listing.id)
    assert report.item_id == "MLA999" and api.created == [] and api.uploads == []
    assert "no se duplicó" in report.message


def test_no_answer_leaves_publishing_and_resume_never_recreates(sessions, root):  # noqa: F811
    api = FakeAPI(create_error=MeliAPIError("POST", "/items", 0, "transport_error", "ReadTimeout"))
    _, svc, listing = ready_draft(sessions, root, api)
    report = svc.publish(listing.id)
    assert report.status == ListingStatus.PUBLISHING and "no se sabe" in report.message
    api.create_error = None
    report = svc.publish(listing.id)  # retomar: no está por SKU -> vuelve a borrador, sin crear
    assert report.status == ListingStatus.DRAFT and len(api.created) == 1
    api.existing = ["MLA123"]
    with sessions.begin() as s:
        s.get(Listing, listing.id).status = ListingStatus.PUBLISHING
    assert svc.publish(listing.id).item_id == "MLA123" and len(api.created) == 1


def test_rejected_by_meli_goes_back_to_draft(sessions, root):  # noqa: F811
    error = MeliAPIError("POST", "/items", 400, "validation_error", "x",
                         cause=[{"type": "error", "message": "Título inválido"}])
    _, svc, listing = ready_draft(sessions, root, FakeAPI(create_error=error))
    with pytest.raises(ListingError, match="Título inválido"):
        svc.publish(listing.id)
    assert listing_of(sessions, listing.product_id).status == ListingStatus.DRAFT


def test_blocking_or_stale_drafts_cannot_be_published(sessions, root):  # noqa: F811
    api = FakeAPI(causes=[GTIN_CAUSE])
    _, svc, listing = ready_draft(sessions, root, api)
    with pytest.raises(ListingError, match="código de barras"):
        svc.publish(listing.id)
    api.causes = []
    svc.prepare(listing.product_id)
    with sessions.begin() as s:
        s.get(Product, listing.product_id).notes_hash = "cambió"
    with pytest.raises(ListingError, match="cambió"):
        svc.publish(listing.id)
    assert api.created == []


def test_reject(sessions, root):  # noqa: F811
    pid, svc, listing = ready_draft(sessions, root, FakeAPI())
    svc.reject(listing.id)
    with sessions() as s:
        assert s.get(Listing, listing.id).status == ListingStatus.REJECTED
        assert s.get(Product, pid).status == ProductStatus.REJECTED
    with pytest.raises(ListingError):
        svc.publish(listing.id)


def test_terminal_preview_shows_everything(sessions, root, capsys):  # noqa: F811
    from meli.cli_listing import print_preview

    pid, _, listing = ready_draft(sessions, root, FakeAPI(causes=[GTIN_CAUSE]))
    with sessions() as s:
        print_preview(s, s.get(Listing, listing.id))
    out = capsys.readouterr().out
    for text in (listing.name, "Nombre (family_name)", "ESTADO: Usado", "Calidad estimada", "✗ Mercado Libre pide el código",
                 "sin metadatos", "Marca"):
        assert text in out, text


def test_one_click_condition_fix_reuses_research_and_texts(sessions, root):  # noqa: F811
    from helpers import vision_result
    from meli.agents.condition import ConditionPolicy
    from meli.ingest.scanner import FolderScanner
    from meli.orchestrator.analysis import ProductAnalyzer
    from meli.orchestrator.workflow import Workflow
    from test_generic_and_costs import CountingResearch
    from test_identification import FakeVision, identifier
    from test_pricing import CatalogWithBuyBox, SONY_BLACK

    research, agent = CountingResearch(), FakeAgent()
    pid = identified(sessions, root)
    pr = pricer(sessions, research=research)
    pr.price(pid)
    svc = service(sessions, root, FakeAPI(), agent)
    svc.prepare(pid)
    workflow = Workflow(
        sessions, root, scanner=FolderScanner(sessions, root, settle_seconds=0, blur_threshold=30),
        refresher=ProductAnalyzer(sessions, root, FakeVision(vision_result()), ConditionPolicy(), max_images=10,
                                  min_attribute_confidence=0.7),
        identifier=identifier(sessions, CatalogWithBuyBox(by_text=[SONY_BLACK])), pricer=pr, listings=svc)
    workflow.set_condition(pid, "new")
    assert "estado: nuevo" in (root / "auriculares" / "info.txt").read_text()
    report = workflow.reflow(pid)
    listing = listing_of(sessions, pid)
    assert report.listing_id == listing.id and "ESTADO: Nuevo" in listing.description
    assert research.calls == 1 and agent.calls == 1  # ni investigación ni redacción nuevas


def test_barcode_photo_is_never_the_cover(sessions, root):  # noqa: F811
    from meli.db.models import ProductImage

    pid, svc, listing = ready_draft(sessions, root, FakeAPI())
    make_photo(root / "auriculares" / "z_codigo.jpg", seed=9)
    with sessions.begin() as s:
        product = s.get(Product, pid)
        product.images.append(ProductImage(filename="z_codigo.jpg", sha256="cod", size_bytes=1, width=1600, height=1200,
                                           format="JPEG", sharpness=999, issues=[], usable=True, barcode="7791234567898"))
    with sessions() as s:
        product = s.get(Product, pid)
        pictures = svc._pictures(product, {"settings": {}})
        assert pictures[0].filename != "z_codigo.jpg" and pictures[-1].filename == "z_codigo.jpg"


def test_mercado_libre_causes_are_explained_in_spanish():
    from meli.listing.causes import explain_cause

    msg = ("The attributes [MODEL] are required for category MLA4764 and channel marketplace. Check the attribute "
           "is present in the attributes list or in all variation's attributes_combination or attributes.")
    assert explain_cause(msg).startswith("Falta el dato Modelo, que la categoría exige")
    assert "Color" in explain_cause("The attributes [MODEL, COLOR] are required for category X", {"COLOR": "Color"})
    assert "envío gratis" in explain_cause("Free shipping costs exceeds sale")
    assert explain_cause("Algo nuevo") == "Mercado Libre: Algo nuevo"
