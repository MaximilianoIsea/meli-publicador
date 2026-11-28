"""Recorrido del panel en un navegador real (Playwright), en tamaño celular. Solo con E2E=1."""

import os
import socket
import threading
import time

import pytest

from test_identification import root, sessions  # noqa: F401

pytestmark = [pytest.mark.e2e,
              pytest.mark.skipif(os.environ.get("E2E") != "1", reason="recorrido en navegador: correlo con E2E=1")]


@pytest.fixture
def live_panel(sessions, root):  # noqa: F811
    import uvicorn

    from meli.orchestrator.jobs import JobQueue
    from meli.web.app import create_app
    from test_listing import FakeAPI, listing_of, priced, service
    from test_web_panel import FakeCatalog, FakeFees, FakeWorkflow, settings_for

    pid = priced(sessions, root)
    api = FakeAPI()
    svc = service(sessions, root, api)
    svc.prepare(pid)
    with sessions.begin() as s:  # sin avisos, para poder aprobarla
        from meli.db.models import Listing
        s.get(Listing, listing_of(sessions, pid).id).warnings = []
    from types import SimpleNamespace

    services = SimpleNamespace(sessions=sessions, settings=settings_for(root))
    app = create_app(services, login_secret="e2e", listing_factory=lambda s: svc, workflow_factory=lambda s: FakeWorkflow(),
                     fee_factory=lambda s: FakeFees(), catalog_factory=lambda s: FakeCatalog(),
                     queue_factory=lambda s, w: JobQueue(sessions, {}))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield SimpleNamespace(url=f"http://127.0.0.1:{port}", pid=pid, api=api, listing=listing_of(sessions, pid))
    server.should_exit = True
    thread.join(timeout=5)


def test_phone_flow_from_product_to_published(live_panel):
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True).new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        page.goto(f"{live_panel.url}/?k=e2e")
        go = page.get_by_role("link", name="Revisar y publicar")
        expect(go).to_be_visible()
        go.click()
        expect(page.locator("h1").first).to_contain_text(live_panel.listing.name)

        price = page.locator('input[name="price"]')
        price.fill("100000")
        expect(page.locator("#fees")).to_contain_text("$ 84.500")  # htmx recalcula la comisión al escribir

        page.locator('form[action$="/aprobar"] input[name="confirm"]').fill("publicar")
        page.get_by_role("button", name="Aprobar y publicar").click()
        expect(page.get_by_text("Publicado").first).to_be_visible()
        assert live_panel.api.created and not errors
        browser.close()
