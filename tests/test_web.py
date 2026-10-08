from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from conftest import token_response
from meli.services import build_services
from meli.web.app import create_app


def test_login_redirect_and_callback_link_account(settings, http, mock_api):
    mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-a1", "TG-r1", user_id=42))
    services = build_services(settings, http=http)
    with TestClient(create_app(services)) as web:
        login = web.get("/auth/login", follow_redirects=False)
        assert login.status_code == 307
        state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]

        done = web.get("/auth/callback", params={"code": "TG-code", "state": state})
        assert done.status_code == 200
        assert "42" in done.text
        assert web.get("/auth/status").json()["user_id"] == 42


def test_callback_rejects_forged_state(settings, http):
    services = build_services(settings, http=http)
    with TestClient(create_app(services)) as web:
        resp = web.get("/auth/callback", params={"code": "TG-code", "state": "<script>forged</script>"})
        assert resp.status_code == 400
        assert "<script>" not in resp.text
