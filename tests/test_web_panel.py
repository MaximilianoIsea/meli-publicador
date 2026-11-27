"""Fase 5: panel web (vista previa, edición, aprobación por lote, arreglos y seguridad)."""

import hashlib
import hmac
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meli.db.models import Listing, ListingEvent, ListingStatus
from meli.orchestrator.workflow import ReflowReport
from meli.pricing.fees import FeeQuote
from meli.web.app import create_app
from test_identification import root, sessions  # noqa: F401
from test_listing import FakeAPI, listing_of, priced, service

SECRET = "s3cr3t"
CSRF = hmac.new(SECRET.encode(), b"panel-csrf", hashlib.sha256).hexdigest()


class FakeWorkflow:
    def __init__(self):
        self.calls = []
        self._listings = SimpleNamespace(origin="terminal")

    def set_condition(self, product_id, condition):
        self.calls.append(("estado", product_id, condition))

    def set_barcode(self, product_id, value):
        self.calls.append(("codigo", product_id, value))

    def choose_catalog(self, product_id, catalog_id):
        self.calls.append(("catalogo", product_id, catalog_id))

    def reflow(self, product_id, allow_research=False):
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
    services = SimpleNamespace(sessions=sessions, settings=SimpleNamespace(products_dir=root, meli_site_id="MLA"))
    workflow = FakeWorkflow()
    app = create_app(services, login_secret=SECRET, listing_factory=lambda s: svc, workflow_factory=lambda s: workflow,
                     fee_factory=lambda s: FakeFees(), catalog_factory=lambda s: FakeCatalog())
    with TestClient(app) as web:
        web.get("/", params={"k": SECRET})  # deja la cookie
        yield SimpleNamespace(web=web, pid=pid, api=api, workflow=workflow, listing=listing_of(sessions, pid),
                              sessions=sessions)


def test_panel_requires_the_secret_link(sessions, root):  # noqa: F811
    services = SimpleNamespace(sessions=sessions, settings=SimpleNamespace(products_dir=root, meli_site_id="MLA"))
    with TestClient(create_app(services, login_secret=SECRET)) as web:
        assert web.get("/").status_code == 403
        assert web.get("/", params={"k": "otro"}).status_code == 403
        entered = web.get("/", params={"k": SECRET}, follow_redirects=False)
        assert entered.status_code == 303 and "k=" not in entered.headers["location"]
        cookie = entered.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert web.get("/").status_code == 200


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
