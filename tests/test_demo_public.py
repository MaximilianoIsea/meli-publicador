"""Demo pública (deploy en la nube): arranca de cero, solo con servicios simulados, y se puede reiniciar."""

import re

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def public_demo(tmp_path):
    from meli import services
    from meli.demo.setup import build
    from meli.web import pages

    built = build(base=tmp_path / "demo", public=True)
    yield built
    services.ANTHROPIC_CLIENT_OVERRIDE = None
    pages.BANNER, pages.BANNER_EXTRA = "", ""


def csrf_of(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def test_public_demo_only_uses_simulated_services(public_demo):
    from meli import services
    from meli.demo import fake_claude

    app, secret, settings, _ = public_demo
    assert services.ANTHROPIC_CLIENT_OVERRIDE is fake_claude.client  # nunca la API real de Anthropic
    assert settings.anthropic_api_key.get_secret_value() == "demo"
    assert settings.meli_client_secret.get_secret_value() == "demo"
    assert "demo" in settings.database_url  # nunca la base real
    with TestClient(app) as client:
        home = client.get(f"/?k={secret}")
        assert "DEMO PÚBLICA" in home.text and "Reiniciar la demo" in home.text


def test_public_demo_always_starts_from_scratch(tmp_path):
    from meli import services
    from meli.demo.setup import build

    base = tmp_path / "demo"
    build(base=base)
    leftover = base / "productos" / "algo_viejo"
    leftover.mkdir(parents=True)
    build(base=base, public=True)
    services.ANTHROPIC_CLIENT_OVERRIDE = None
    assert not leftover.exists()


def test_reset_button_brings_everything_back_to_the_start(public_demo):
    from sqlalchemy import select

    from meli.db.models import Product

    app, secret, settings, market = public_demo
    with TestClient(app) as client:
        client.get(f"/?k={secret}")
        sessions = app.state.services.sessions
        with sessions.begin() as s:
            s.add(Product(folder_path="probado_por_alguien", fingerprint="x"))
        market.items["MLA9999999"] = {"id": "MLA9999999"}
        page = client.get("/demo/reiniciar")
        assert "Reiniciar la demo" in page.text
        assert client.post("/demo/reiniciar", data={"csrf": "otro"}).status_code == 403  # protegido como todo form
        done = client.post("/demo/reiniciar", data={"csrf": csrf_of(page.text)}, follow_redirects=False)
        assert done.status_code == 303
        with sessions() as s:
            assert s.scalars(select(Product)).first() is None
        assert "MLA9999999" not in market.items and "MLA8000001" in market.items
        assert (settings.products_dir / "auriculares_sony").exists()  # fotos de ejemplo de nuevo
        assert client.get("/", follow_redirects=False).status_code == 200  # sigue con la sesión abierta
