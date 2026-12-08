"""Fase 5: panel web (vista previa, edición, aprobación por lote, arreglos y seguridad)."""

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meli.db.models import Listing, ListingEvent, ListingStatus
from meli.orchestrator.jobs import JobQueue
from meli.orchestrator.workflow import ReflowReport
from meli.pricing.fees import FeeQuote
from meli.web.app import create_app
from test_identification import root, sessions  # noqa: F401
from test_listing import FakeAPI, listing_of, priced, service

SECRET = "s3cr3t"
CSRF = None  # se completa con el de la sesión (sale de la cookie)


def settings_for(root):
    return SimpleNamespace(products_dir=root, meli_site_id="MLA", ai_daily_budget_usd=3.0, research_mode="intensa", drive_folder_id="",
                           listing_model="", vision_model="claude-opus-5-5", ingest_settle_seconds=10,
                           image_blur_threshold=30)


def csrf_of(html: str) -> str:
    return re.search(r'name="csrf" value="([0-9a-f]+)"', html).group(1)


class FakePricer:
    def __init__(self, needs=True):
        self.needs = needs

    def needs_research(self, product_id):
        return self.needs

    def estimated_research_cost(self, mode=None):
        return 0.08 if mode == "economica" else 0.3


class FakeWorkflow:
    def __init__(self):
        self.calls = []
        self._listings = SimpleNamespace(origin="terminal")
        self._pricer = FakePricer()

    def set_condition(self, product_id, condition):
        self.calls.append(("estado", product_id, condition))

    def set_barcode(self, product_id, value):
        self.calls.append(("codigo", product_id, value))

    def choose_catalog(self, product_id, catalog_id):
        self.calls.append(("catalogo", product_id, catalog_id))

    def category_options(self, product_id, query=None):
        self.calls.append(("opciones", product_id, query))
        return [{"id": "MLA1631", "name": "Mesas de luz", "path": ["Hogar", "Muebles", "Mesas de luz"]},
                {"id": "MLA1584", "name": "Veladores", "path": ["Hogar", "Iluminación", "Veladores"]}]

    def set_category(self, product_id, category_id):
        if category_id and not category_id.startswith("MLA"):
            raise ValueError("La categoría tiene que ser un código como MLA1234.")
        self.calls.append(("categoria", product_id, category_id))
        return ReflowReport(product_id, steps=["Categoría cambiada."])

    def reflow(self, product_id, allow_research=False, allow_texts=False):
        self.calls.append(("reflow", product_id, allow_research))
        return ReflowReport(product_id, steps=["Recalculado (sin IA)."], needs_research=not allow_research,
                            research_cost=0.3)


class FakeFees:
    def quote(self, price, category_id, weight, listing_type=None):
        rate = 0.155 if listing_type == "gold_special" else 0.30
        return FeeQuote(price, round(price * rate), rate * 100, 0, weight is not None)


class FakeCatalog:
    def product(self, product_id):
        return {"pictures": [{"url": "https://http2.mlstatic.com/x.jpg"}], "attributes": [{"name": "Marca", "value_name": "Sony"}]}


@pytest.fixture
def panel(sessions, root):  # noqa: F811
    pid = priced(sessions, root)
    api = FakeAPI()
    svc = service(sessions, root, api)
    svc.prepare(pid)
    services = SimpleNamespace(sessions=sessions, settings=settings_for(root))
    workflow = FakeWorkflow()
    ran = []
    queue = JobQueue(sessions, {k: (lambda kind: lambda pid, params, progress: ran.append((kind, pid, params)) or ["ok"])(k)
                                for k in ("analizar", "investigar", "preparar", "procesar", "drive")})
    app = create_app(services, login_secret=SECRET, listing_factory=lambda s: svc, workflow_factory=lambda s: workflow,
                     fee_factory=lambda s: FakeFees(), catalog_factory=lambda s: FakeCatalog(),
                     queue_factory=lambda s, w: queue)
    with TestClient(app) as web:
        global CSRF
        CSRF = csrf_of(web.get("/", params={"k": SECRET}).text)  # deja la cookie de la sesión
        yield SimpleNamespace(web=web, pid=pid, api=api, workflow=workflow, listing=listing_of(sessions, pid),
                              sessions=sessions, queue=queue, ran=ran, root=root)


def test_panel_requires_the_secret_link_or_pin(sessions, root):  # noqa: F811
    services = SimpleNamespace(sessions=sessions, settings=settings_for(root))
    queue = JobQueue(sessions, {})
    with TestClient(create_app(services, login_secret=SECRET, queue_factory=lambda s, w: queue,
                               workflow_factory=lambda s: FakeWorkflow(), listing_factory=lambda s: SimpleNamespace(origin=""),
                               fee_factory=lambda s: None, catalog_factory=lambda s: None)) as web:
        assert web.get("/", follow_redirects=False).headers["location"] == "/entrar"
        assert "meli web pin" in web.get("/entrar").text  # sin PIN configurado, solo el link
        entered = web.get("/", params={"k": SECRET}, follow_redirects=False)
        assert entered.status_code == 303 and "k=" not in entered.headers["location"]
        cookie = entered.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=2592000" in cookie
        page = web.get("/")
        assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]
        assert "<script>" not in page.text  # sin scripts en línea
    from meli.web.auth import PanelAuth

    PanelAuth(sessions).set_pin("123456")
    with TestClient(create_app(services, login_secret="otro", queue_factory=lambda s, w: queue,
                               workflow_factory=lambda s: FakeWorkflow(), listing_factory=lambda s: SimpleNamespace(origin=""),
                               fee_factory=lambda s: None, catalog_factory=lambda s: None)) as web:
        for _ in range(5):
            assert web.post("/entrar", data={"pin": "000000"}).status_code == 403
        assert web.post("/entrar", data={"pin": "123456"}).status_code == 429  # bloqueado aunque sea el correcto
    with TestClient(create_app(services, login_secret="otro", queue_factory=lambda s, w: queue,
                               workflow_factory=lambda s: FakeWorkflow(), listing_factory=lambda s: SimpleNamespace(origin=""),
                               fee_factory=lambda s: None, catalog_factory=lambda s: None)) as web:
        assert web.post("/entrar", data={"pin": "123456"}, follow_redirects=False).status_code == 303
        assert web.get("/").status_code == 200
        assert PanelAuth(sessions).revoke_all() >= 1
        assert web.get("/", follow_redirects=False).status_code == 303  # sesión revocada


@pytest.mark.smoke
def test_preview_and_edit_with_csrf(panel):
    page = panel.web.get(f"/publicacion/{panel.listing.id}")
    assert page.status_code == 200 and panel.listing.name in page.text and "Calidad estimada" in page.text
    assert panel.web.post(f"/publicacion/{panel.listing.id}/editar", data={"price": "555000"}).status_code == 403
    done = panel.web.post(f"/publicacion/{panel.listing.id}/editar",
                          data={"csrf": CSRF, "price": "555.000", "quantity": "2", "listing_type_id": "gold_pro"},
                          follow_redirects=False)
    assert done.status_code == 303
    saved = listing_of(panel.sessions, panel.pid)
    assert (saved.price, saved.quantity, saved.listing_type_id) == (555000, 2, "gold_pro")
    with panel.sessions() as s:
        assert s.query(ListingEvent).filter_by(action="editado", origin="web").count() == 1


def test_everything_from_ai_or_web_is_escaped(panel):
    panel.web.post(f"/publicacion/{panel.listing.id}/editar",
                   data={"csrf": CSRF, "description": "<script>alert(1)</script> Linda"})
    page = panel.web.get(f"/publicacion/{panel.listing.id}").text
    assert "<script>alert(1)</script>" not in page


def test_approve_requires_the_word_and_publishes(panel):
    url = f"/publicacion/{panel.listing.id}/aprobar"
    assert panel.web.post(url, data={"csrf": CSRF, "confirm": "si"}).status_code == 400
    assert panel.api.created == []
    page = panel.web.post(url, data={"csrf": CSRF, "confirm": "publicar"})
    assert "MLA123" in page.text and len(panel.api.created) == 1
    assert listing_of(panel.sessions, panel.pid).status == ListingStatus.PUBLISHED


def test_batch_approval_only_publishes_clean_drafts(panel):
    lid = str(panel.listing.id)
    assert f'value="{lid}"' not in panel.web.get("/borradores").text  # tiene un aviso (una sola foto)
    page = panel.web.post("/borradores/aprobar", data={"csrf": CSRF, "confirm": "publicar", "ids": [lid]})
    assert "se saltea" in page.text and panel.api.created == []
    with panel.sessions.begin() as s:
        s.get(Listing, panel.listing.id).warnings = []
    assert f'value="{lid}"' in panel.web.get("/borradores").text
    panel.web.post("/borradores/aprobar", data={"csrf": CSRF, "confirm": "no", "ids": [lid]})
    assert panel.api.created == []
    page = panel.web.post("/borradores/aprobar", data={"csrf": CSRF, "confirm": "publicar", "ids": [lid]})
    assert "MLA123" in page.text and len(panel.api.created) == 1


def test_photos_are_only_served_if_registered(panel):
    with panel.sessions() as s:
        from meli.db.models import Product
        filename = s.get(Product, panel.pid).images[0].filename
    assert panel.web.get(f"/foto/{panel.pid}/{filename}").status_code == 200
    assert panel.web.get(f"/foto/{panel.pid}/info.txt").status_code == 404
    assert panel.web.get(f"/foto/{panel.pid}/..%2F..%2Fsecret").status_code == 404


def test_one_click_fixes_and_paid_research_needs_a_click(panel):
    page = panel.web.post(f"/producto/{panel.pid}/estado", data={"csrf": CSRF, "condition": "new"})
    assert ("estado", panel.pid, "new") in panel.workflow.calls and "Investigar el precio de nuevo" in page.text
    assert ("reflow", panel.pid, False) in panel.workflow.calls
    panel.web.post(f"/producto/{panel.pid}/recalcular", data={"csrf": CSRF, "investigar": "1"})
    assert ("reflow", panel.pid, True) in panel.workflow.calls
    panel.web.post(f"/producto/{panel.pid}/codigo", data={"csrf": CSRF, "code": "7791234567890"})
    assert ("codigo", panel.pid, "7791234567890") in panel.workflow.calls
    choice = panel.web.get(f"/producto/{panel.pid}/catalogo")
    assert choice.status_code == 200 and "mlstatic.com/x.jpg" in choice.text
    panel.web.post(f"/producto/{panel.pid}/catalogo", data={"csrf": CSRF, "product_id": "ninguno"})
    assert ("catalogo", panel.pid, None) in panel.workflow.calls


def test_live_fees_for_both_listing_types(panel):
    rows = panel.web.get(f"/api/comisiones/{panel.listing.id}", params={"price": 100000}).json()
    assert [r["label"] for r in rows] == ["Clásica", "Premium"]
    assert rows[0]["net"] == "$ 84.500"


def test_home_cards_and_product_page_with_questions(panel):
    home = panel.web.get("/").text
    assert "Revisar y publicar" in home and f"/producto/{panel.pid}" in home
    page = panel.web.get(f"/producto/{panel.pid}")
    assert page.status_code == 200 and "Investigar el precio de nuevo" in page.text


def test_answers_are_saved_and_recalculated_without_ai(panel):
    page = panel.web.post(f"/producto/{panel.pid}/respuestas",
                          data={"csrf": CSRF, "q:Altura": "", "o:Altura": "55 cm", "q:costo": "1000"})
    notes = (panel.root / "auriculares" / "info.txt").read_text()
    assert "Altura: 55 cm" in notes and "costo: 1000" in notes
    assert ("reflow", panel.pid, False) in panel.workflow.calls and "Recalculado" in page.text


def test_paid_tasks_need_confirmation_with_cost(panel):
    url = f"/producto/{panel.pid}/tarea"
    page = panel.web.post(url, data={"csrf": CSRF, "kind": "investigar_de_nuevo"})
    assert "≈ US$ 0.30" in page.text and "Confirmar y lanzar" in page.text
    assert panel.queue.run_next() is None  # nada encolado todavía
    done = panel.web.post(url, data={"csrf": CSRF, "kind": "investigar_de_nuevo", "confirm": "1"}, follow_redirects=False)
    assert done.headers["location"] == "/tareas"
    panel.queue.run_next()
    assert panel.ran == [("investigar", panel.pid, {"fresh": True, "mode": "intensa"})]
    assert "Lista" in panel.web.get("/tareas").text
    assert panel.web.post(url, data={"csrf": CSRF, "kind": "borrar_todo"}).status_code == 400


def test_budget_over_needs_an_extra_confirmation(panel, monkeypatch):
    import meli.web.app as webapp
    from meli.orchestrator.spending import BudgetCheck

    monkeypatch.setattr(webapp, "check_budget", lambda s, b, est: BudgetCheck(2.9, 3.0, est))
    url = f"/producto/{panel.pid}/tarea"
    page = panel.web.post(url, data={"csrf": CSRF, "kind": "investigar_de_nuevo", "confirm": "1"})
    assert "Superar el tope" in page.text and panel.queue.run_next() is None
    panel.web.post(url, data={"csrf": CSRF, "kind": "investigar_de_nuevo", "confirm": "1", "superar": "1"})
    assert panel.queue.run_next() is not None


def test_upload_photos_from_the_phone(panel, tmp_path):
    from helpers import make_photo

    photo = make_photo(tmp_path / "x.jpg").read_bytes()
    bad = panel.web.post("/agregar", data={"csrf": CSRF}, files=[("fotos", ("a.txt", b"hola", "text/plain"))])
    assert bad.status_code == 400
    done = panel.web.post("/agregar", data={"csrf": CSRF, "nombre": "../Funko Flash!", "estado": "usado"},
                          files=[("fotos", ("../../evil.jpg", photo, "image/jpeg"))], follow_redirects=False)
    assert done.status_code == 303
    folder = panel.root / "funko_flash"
    assert (folder / "foto_1.jpg").read_bytes() == photo and "estado: usado" in (folder / "info.txt").read_text()
    assert not (panel.root.parent / "evil.jpg").exists()


def test_research_offers_intense_and_economic_modes_with_their_cost(panel):
    url = f"/producto/{panel.pid}/tarea"
    page = panel.web.post(url, data={"csrf": CSRF, "kind": "investigar_de_nuevo"})
    assert 'name="modo" value="intensa" checked' in page.text and 'value="economica"' in page.text
    assert "≈ US$ 0.30" in page.text and "≈ US$ 0.08" in page.text
    panel.web.post(url, data={"csrf": CSRF, "kind": "investigar_de_nuevo", "confirm": "1", "modo": "economica"})
    panel.queue.run_next()
    assert panel.ran[-1] == ("investigar", panel.pid, {"fresh": True, "mode": "economica"})


def test_seller_can_change_the_category_from_the_panel(panel):
    page = panel.web.get(f"/producto/{panel.pid}/categoria?q=mesa de luz")
    assert "Mesas de luz" in page.text and 'value="MLA1631" checked' in page.text
    assert ("opciones", panel.pid, "mesa de luz") in panel.workflow.calls
    done = panel.web.post(f"/producto/{panel.pid}/categoria", data={"csrf": CSRF, "category_id": "MLA1631"})
    assert "Categoría cambiada" in done.text and ("categoria", panel.pid, "MLA1631") in panel.workflow.calls
    assert panel.web.post(f"/producto/{panel.pid}/categoria", data={"csrf": CSRF, "category_id": "xx"}).status_code == 400
    assert "Cambiar la categoría" in panel.web.get(f"/producto/{panel.pid}").text
