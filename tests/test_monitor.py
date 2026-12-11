"""Fase 6: monitoreo (reglas, servicio con API simulada y panel web)."""

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meli.db.models import ItemSnapshot, MonitorAlert, MonitoredItem, PriceProposal, ProposalStatus
from meli.errors import MeliAPIError
from meli.monitor.rules import Snap, evaluate
from meli.monitor.service import MonitorError, MonitorService
from test_identification import root, sessions  # noqa: F401


# --- reglas ------------------------------------------------------------------
def ev(prev, cur, floor=90_000, ceiling=130_000, age=30):
    return evaluate(prev, cur, floor=floor, ceiling=ceiling, alert_pct=10, age_days=age, no_visits_days=14)


def test_rules_state_stock_sales_questions_quality_visits():
    base = Snap("active", price=100_000, available_quantity=2, sold_quantity=0, visits_30d=5, quality_score=90)
    assert ev(None, base) == ([], None)  # primera revisión sin novedades: nada
    alerts, _ = ev(base, Snap("under_review", ["warning"], 100_000, None, 0, 2, 0, 70, unanswered_questions=1))
    kinds = {a.kind: a for a in alerts}
    assert kinds["estado"].severity == "urgente" and "en revisión" in kinds["estado"].message
    assert {"sin_stock", "venta", "pregunta", "calidad", "visitas"} <= kinds.keys()
    again, _ = ev(Snap("under_review", ["warning"], 100_000, None, 0, 2, 0, 70, unanswered_questions=1),
                  Snap("under_review", ["warning"], 100_000, None, 0, 2, 0, 70, unanswered_questions=1))
    assert again == []  # no se repiten


def test_market_move_creates_proposal_marking_limits():
    cur = Snap("active", price=100_000, reference_price=125_000)
    alerts, proposal = ev(None, cur)
    assert alerts[0].kind == "mercado" and "25 % más alto" in alerts[0].message
    assert proposal.proposed == 124_900 and proposal.within_limits
    _, outside = ev(None, Snap("active", price=100_000, reference_price=150_000))
    assert not outside.within_limits
    assert ev(None, Snap("active", price=100_000, reference_price=105_000)) == ([], None)  # dentro del 10 %
    alerts, proposal = ev(cur, Snap("active", price=100_000, reference_price=125_000))
    assert proposal is None  # misma referencia: no se repite


# --- servicio --------------------------------------------------------------------
class FakeMonitorAPI:
    def __init__(self):
        self.items = {"MLA1": {"title": "Comic", "status": "active", "sub_status": [], "available_quantity": 1,
                               "sold_quantity": 0, "permalink": "https://x/MLA1", "date_created": "2026-01-01T00:00:00Z"}}
        self.price, self.regular, self.reference, self.automation = 100_000, None, None, False
        self.questions, self.answers, self.puts, self.multi = [], [], [], False

    def me(self):
        return {"id": 1, "tags": ["warehouse_management"] if self.multi else []}

    def account_items(self, status="active"):
        return list(self.items)

    def item(self, item_id):
        return dict(self.items[item_id])

    def sale_price(self, item_id):
        return {"amount": self.price, "regular_amount": self.regular}

    def visits_total(self, item_id):
        return 10

    def visits_last_days(self, item_id, days=30):
        return 3

    def visits_daily(self, item_id, days=90):
        return {"2026-11-27": 1, "2026-11-28": 2}

    def price_reference(self, item_id):
        return {"status": "with_benchmark_high", "suggested_price": {"amount": self.reference}} if self.reference else None

    def price_to_win(self, item_id):
        return {"status": "not_listed"}

    def performance(self, item_id):
        return {"score": 80, "level_wording": "Estándar"}

    def automation_active(self, item_id):
        return self.automation

    def unanswered_questions(self, item_id):
        return self.questions

    def multi_origin(self):
        return self.multi

    def update_price(self, item_id, price):
        self.puts.append(("price", price))
        self.price = price

    def update_stock(self, item_id, quantity):
        self.puts.append(("stock", quantity))
        self.items[item_id]["available_quantity"] = quantity

    def answer(self, question_id, text):
        self.answers.append((question_id, text))


def monitor(sessions, api, auto=False):  # noqa: F811
    return MonitorService(sessions, api, alert_pct=10, band_pct=15, max_auto_change_pct=20, no_visits_days=14,
                          auto_update=auto)


@pytest.mark.smoke
def test_adopt_check_and_apply_only_with_approval(sessions):  # noqa: F811
    api = FakeMonitorAPI()
    m = monitor(sessions, api)
    assert m.adopt_account_items() == ["MLA1"] and m.adopt_account_items() == []
    with sessions() as s:
        item = s.get(MonitoredItem, "MLA1")
        assert (item.price_floor, item.price_ceiling) == (85_000, 115_000)
    api.reference = 112_000
    report = m.check_all()
    assert report.checked == 1 and report.proposals and api.puts == []  # sin PRICE_AUTO_UPDATE no se toca
    with sessions() as s:
        proposal = s.query(PriceProposal).one()
        assert proposal.proposed_price == 111_900 and proposal.within_limits
        assert s.query(ItemSnapshot).one().quality_score == 80
    assert m.apply(proposal.id) == 111_900 and api.puts == [("price", 111_900)]
    with sessions() as s:
        assert s.get(PriceProposal, proposal.id).status == ProposalStatus.APPLIED


def test_price_changed_or_automation_blocks_and_never_overwrites(sessions):  # noqa: F811
    api = FakeMonitorAPI()
    m = monitor(sessions, api)
    m.adopt_account_items()
    api.reference = 112_000
    m.check_all()
    with sessions() as s:
        pid = s.query(PriceProposal).one().id
    api.price = 95_000  # lo cambiaste en Mercado Libre
    with pytest.raises(MonitorError, match="ya cambió"):
        m.apply(pid)
    assert api.puts == []
    api.price, api.reference = 95_000, 130_000
    m.check_all()
    with sessions() as s:
        pending = s.query(PriceProposal).filter_by(status=ProposalStatus.PENDING).one()
    api.automation = True
    with pytest.raises(MonitorError, match="automatización"):
        m.apply(pending.id)
    assert api.puts == []


def test_auto_update_only_within_limits_and_small_changes(sessions):  # noqa: F811
    api = FakeMonitorAPI()
    m = monitor(sessions, api, auto=True)
    m.adopt_account_items()
    api.reference = 114_000  # +14 %: con un máximo de 110.000 queda fuera de tus límites
    m.set_limits("MLA1", 85_000, 110_000)
    assert m.check_all().applied == [] and api.puts == []  # fuera de límites: nunca automático
    m.set_limits("MLA1", 85_000, 200_000)
    api.reference = 130_000  # +30 % > 20 % de máximo automático: queda pendiente
    assert m.check_all().applied == [] and api.puts == []
    api.reference = 115_000  # +15 %: dentro de límites y del máximo
    report = m.check_all()
    assert report.applied and api.puts == [("price", 114_900)]
    api.reference, api.regular = 140_000, 150_000  # promoción activa: nunca automático
    assert m.check_all().applied == []


def test_stock_questions_and_limits(sessions):  # noqa: F811
    api = FakeMonitorAPI()
    m = monitor(sessions, api)
    m.adopt_account_items()
    assert m.add_stock("MLA1", 2) == 3 and api.puts == [("stock", 3)]
    api.multi = True
    with pytest.raises(MonitorError, match="multiorigen"):
        m.add_stock("MLA1", 1)
    with pytest.raises(MonitorError):
        m.set_limits("MLA1", 200, 100)
    with pytest.raises(MonitorError):
        m.answer(5, "  ")
    m.answer(5, "Sí, está disponible.")
    assert api.answers == [(5, "Sí, está disponible.")]


def test_api_errors_do_not_stop_other_items(sessions):  # noqa: F811
    api = FakeMonitorAPI()
    api.items["MLA2"] = dict(api.items["MLA1"], title="Otro")
    m = monitor(sessions, api)
    m.adopt_account_items()
    original = api.item

    def item(item_id):
        if item_id == "MLA2":
            raise MeliAPIError("GET", "/items/MLA2", 503, "unavailable", "caído")
        return original(item_id)

    api.item = item
    report = m.check_all()
    assert report.checked == 1 and "503" in report.errors[0]


# --- web -------------------------------------------------------------------------
def test_monitor_page_and_actions(sessions, root):  # noqa: F811
    from meli.orchestrator.jobs import JobQueue
    from meli.web.app import create_app
    from test_web_panel import FakeWorkflow, settings_for

    api = FakeMonitorAPI()
    m = monitor(sessions, api)
    m.adopt_account_items()
    api.reference, api.questions = 140_000, [{"id": 7, "text": "¿Tiene detalles?"}]
    m.check_all()
    services = SimpleNamespace(sessions=sessions, settings=settings_for(root))
    queue = JobQueue(sessions, {"monitorear": lambda pid, params, progress: ["ok"]})
    from meli.monitor.answers import AnswerService

    app = create_app(services, login_secret="k", queue_factory=lambda s, w: queue, monitor_factory=lambda s: m,
                     answers_factory=lambda s: AnswerService(sessions, api, None),
                     workflow_factory=lambda s: FakeWorkflow(), listing_factory=lambda s: SimpleNamespace(origin=""),
                     fee_factory=lambda s: None, catalog_factory=lambda s: None)
    with TestClient(app) as web:
        page = web.get("/", params={"k": "k"})
        csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', page.text).group(1)
        mon = web.get("/monitoreo").text
        assert "Comic" in mon and "fuera de tus límites" in mon and "1 pregunta(s) sin responder" in mon
        with sessions() as s:
            pid = s.query(PriceProposal).one().id
        assert web.post(f"/monitoreo/propuesta/{pid}/aplicar", data={"csrf": csrf, "confirm": ""}).status_code == 400
        assert api.puts == []
        done = web.post(f"/monitoreo/propuesta/{pid}/aplicar", data={"csrf": csrf, "confirm": "aplicar"})
        assert "Precio cambiado" in done.text and api.puts == [("price", 139_900)]
        assert web.post("/monitoreo/MLA1/stock", data={"csrf": csrf, "cantidad": "1", "confirm": ""}).status_code == 400
        web.post("/monitoreo/MLA1/stock", data={"csrf": csrf, "cantidad": "1", "confirm": "sumar"})
        assert ("stock", 2) in api.puts
        assert "¿Tiene detalles?" in web.get("/monitoreo/MLA1/preguntas").text
        web.post("/monitoreo/preguntas/7/responder", data={"csrf": csrf, "item": "MLA1", "text": "Sí, sin detalles."})
        assert api.answers == [(7, "Sí, sin detalles.")]
        web.post("/monitoreo/visto", data={"csrf": csrf})
        with sessions() as s:
            assert s.query(MonitorAlert).filter_by(seen=False).count() == 0
        web.post("/monitoreo/revisar", data={"csrf": csrf})
        assert queue.run_next() is not None


def test_scheduled_monitoring_is_enqueued_by_interval(sessions):  # noqa: F811
    from meli.orchestrator.jobs import JobQueue

    queue = JobQueue(sessions, {"monitorear": lambda pid, params, progress: []})
    queue.schedule("monitorear", 60)
    assert len(queue.enqueue_due()) == 1
    queue.run_next()
    assert queue.enqueue_due() == []  # ya corrió hace menos de una hora


def test_rounding_never_pushes_a_proposal_out_of_limits():
    _, proposal = ev(None, Snap("active", price=423_900, reference_price=360_315), floor=360_315, ceiling=487_485)
    assert proposal.proposed == 360_900 and proposal.within_limits
    assert proposal.reason.startswith("Referencia de precios de Mercado Libre")


def test_adopting_after_publishing_keeps_our_listings_as_ours(sessions):  # noqa: F811
    from unittest.mock import patch

    api = FakeMonitorAPI()
    m = monitor(sessions, api)
    with patch.object(MonitorService, "register_published", wraps=m.register_published) as reg:
        m.adopt_account_items()
    assert reg.called  # se registran las del sistema antes de adoptar las demás


def test_paused_item_extras_do_not_stop_the_sale_check():
    """Un ítem pausado después de venderse: Mercado Libre responde 400 en los datos que solo calcula para
    activos. Eso no puede cortar la revisión (ni esconder la venta)."""
    from meli.errors import MeliAPIError
    from meli.monitor.api import _optional

    def inactive():
        raise MeliAPIError("GET", "/items/MLA1/price_to_win", 400, "bad_request",
                           "Entity not calculated: Only status active is supported")

    def broken():
        raise MeliAPIError("GET", "/items/MLA1/price_to_win", 400, "bad_request", "invalid param")

    assert _optional(inactive) is None
    with pytest.raises(MeliAPIError):
        _optional(broken)  # un 400 de otro tipo sigue siendo un error


def test_price_changed_on_mercado_libre_moves_limits_and_never_proposes_going_back(sessions):  # noqa: F811
    """El vendedor sube el precio desde Mercado Libre: la app lo toma, corre los límites y no propone volver."""
    api = FakeMonitorAPI()
    m = monitor(sessions, api)
    m.adopt_account_items()
    m.check_all()
    api.price, api.reference = 200_000, 110_000  # cambio hecho en ML, y una referencia que antes daba propuesta
    report = m.check_all()
    with sessions() as s:
        item = s.get(MonitoredItem, "MLA1")
        assert (item.price_floor, item.price_ceiling) == (170_000, 230_000)
        assert s.query(PriceProposal).count() == 0
        assert any(a.kind == "limites" for a in s.query(MonitorAlert))
    assert any("límites ajustados" in a for a in report.alerts)
    api.price = 210_000  # dentro de los límites nuevos: no se vuelven a mover
    m.check_all()
    with sessions() as s:
        assert s.get(MonitoredItem, "MLA1").price_floor == 170_000


def test_new_publication_is_followed_right_away(sessions):  # noqa: F811
    """Al publicar, la publicación entra al monitoreo y se revisa sin esperar la revisión de cada hora."""
    from meli.orchestrator.listing import ListingService

    service = ListingService.__new__(ListingService)
    followed = []
    service.on_published = followed.append
    service._notify_published("MLA9")
    assert followed == ["MLA9"]

    def broken(item_id):
        raise RuntimeError("sin red")

    service.on_published = broken
    service._notify_published("MLA9")  # nunca hace fallar una publicación que ya salió
