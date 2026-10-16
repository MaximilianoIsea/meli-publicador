from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from conftest import token_response
from meli.services import build_services
from meli.web.app import create_app


def test_login_redirect_and_callback_link_account(settings, http, mock_api):
    mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-a1", "TG-r1", user_id=42))
    services = build_services(settings, http=http)
    with TestClient(create_app(services, login_secret="s3cr3t")) as web:
        login = web.get("/auth/login", params={"k": "s3cr3t"}, follow_redirects=False)
        assert login.status_code == 307
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]

        done = web.get("/auth/callback", params={"code": "TG-code", "state": state})
        assert done.status_code == 200
        assert "42" in done.text
        assert web.get("/auth/status", params={"k": "s3cr3t"}).json()["user_id"] == 42


def test_callback_rejects_forged_state(settings, http):
    services = build_services(settings, http=http)
    with TestClient(create_app(services)) as web:
        resp = web.get("/auth/callback", params={"code": "TG-code", "state": "<script>forged</script>"})
        assert resp.status_code == 400
        assert "<script>" not in resp.text


def test_login_and_status_require_the_secret_link(settings, http):
    services = build_services(settings, http=http)
    with TestClient(create_app(services, login_secret="s3cr3t")) as web:
        assert web.get("/auth/login", follow_redirects=False).status_code == 403
        assert web.get("/auth/login", params={"k": "otro"}, follow_redirects=False).status_code == 403
        assert web.get("/auth/status").status_code == 403


def test_web_callback_never_replaces_a_linked_account(settings, http, mock_api, linked):
    # Hay una cuenta vinculada (999); alguien completa el login web con otra cuenta (42)
    mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-atacante", "TG-x", user_id=42))
    services = build_services(settings, http=http)
    with TestClient(create_app(services, login_secret="s3cr3t")) as web:
        login = web.get("/auth/login", params={"k": "s3cr3t"}, follow_redirects=False)
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
        resp = web.get("/auth/callback", params={"code": "TG-code", "state": state})
    assert resp.status_code == 400
    assert "otra cuenta" in resp.text
    assert services.store.load().user_id == 999
