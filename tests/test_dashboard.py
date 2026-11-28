"""Fase 10: dashboard (datos desde la base, gráficos SVG y página)."""

import re
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from helpers import vision_result
from meli.db.models import ItemSnapshot, MonitoredItem, VisionAnalysis
from meli.orchestrator.dashboard import build
from meli.web import charts
from test_identification import analyzed_product, root, sessions  # noqa: F401

TODAY = date(2026, 11, 28)


def at(day: date, hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour).astimezone()


def seed(sessions, root):  # noqa: F811
    analyzed_product(sessions, root, vision_result())
    with sessions.begin() as s:
        a = s.query(VisionAnalysis).one()
        a.input_tokens, a.output_tokens, a.model, a.created_at = 100_000, 10_000, "claude-opus-5-5", at(TODAY - timedelta(days=1))
        s.add(MonitoredItem(item_id="MLA1", title="Comic <b>", permalink="https://x/MLA1", quality_estimate=70,
                            visits_daily={(TODAY - timedelta(days=i)).isoformat(): i for i in range(0, 40)}))
        s.flush()
        for days_ago, sold, price in ((10, 0, 100_000), (5, 2, 100_000), (1, 3, 120_000), (40, 0, 90_000)):
            s.add(ItemSnapshot(item_id="MLA1", taken_at=at(TODAY - timedelta(days=days_ago)), status="active",
                               price=price, sold_quantity=sold, quality_score=80))


def test_build_aggregates_sales_visits_spend_and_stages(sessions, root):  # noqa: F811
    seed(sessions, root)
    d = build(sessions, 7, budget=3.0, today=TODAY)
    assert len(d.dates) == 7 and d.dates[-1] == TODAY
    assert d.current.sold == 3 and d.current.revenue == 2 * 100_000 + 120_000
    assert d.current.visits == sum(range(0, 7)) and d.previous.visits == sum(range(7, 14))
    assert round(d.current.spend, 2) == 0.60 and d.spend_series["fotos"][-2] > 0
    assert d.sales_series[-6] == 2 and d.sales_series[-2] == 1
    assert d.active == 1 and d.items[0].quality == 80 and d.items[0].quality_estimate == 70
    assert dict(d.stages)["Identificado"] == 1
    assert build(sessions, 45, today=TODAY).days == 30  # solo 7, 30 o 90


def test_charts_are_clean_and_escaped():
    assert charts.nice_max(37) == (40, 10) and charts.nice_max(2.79) == (3, 1)
    assert "Todavía no hay datos" in charts.line_chart("Visitas", "", [TODAY], [0], "visitas")
    svg = charts.line_chart("Visitas", "", [TODAY - timedelta(days=1), TODAY], [1, 3], "visitas")
    assert svg.count('class="hit"') == 2 and "Ver los datos en una tabla" in svg and 'class="crosshair"' in svg
    cols = charts.stacked_columns("Gasto", "", [TODAY], [("<img>", [0.5]), ("b", [0.2])], lambda v: f"{v:.2f}", 3.0, "tope")
    assert "<img>" not in cols and "&lt;img&gt;" in cols and 'class="legend"' in cols and "tope" in cols
    bars = charts.hbars("Etapas", "", [("Por analizar", 0), ("Publicado", 4)])
    assert bars.count('class="hbar"') == 1 and "data-tip=" in bars
    assert "sin visitas" in charts.sparkline([0, 0], "x")


def test_dashboard_page(sessions, root):  # noqa: F811
    from meli.orchestrator.jobs import JobQueue
    from meli.web.app import create_app
    from test_web_panel import FakeWorkflow, settings_for

    seed(sessions, root)
    services = SimpleNamespace(sessions=sessions, settings=settings_for(root))
    app = create_app(services, login_secret="k", queue_factory=lambda s, w: JobQueue(sessions, {}),
                     workflow_factory=lambda s: FakeWorkflow(), listing_factory=lambda s: SimpleNamespace(origin=""),
                     fee_factory=lambda s: None, catalog_factory=lambda s: None, monitor_factory=lambda s: None)
    with TestClient(app) as web:
        web.get("/", params={"k": "k"})
        page = web.get("/dashboard", params={"dias": 90})
        assert page.status_code == 200 and "Ventas estimadas en los últimos 90 días" in page.text
        assert '/static/charts.js' in page.text and "<script>" not in page.text  # sin scripts en línea
        assert "Comic &lt;b&gt;" in page.text and "Productos por etapa" in page.text
        assert web.get("/static/charts.js").status_code == 200
        assert re.search(r'class="on">✓?\s*90 días|class="on">90 días', page.text)
