from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from conftest import token_response
from meli.errors import InvalidStateError, OAuthError, ReauthorizationRequired
from meli.meli_api.oauth import parse_callback_url, pkce_challenge


def test_pkce_challenge_matches_rfc7636_vector():
    # Vector de prueba del Apéndice B de RFC 7636
    assert pkce_challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_authorization_url_has_required_params(tokens):
    url = tokens.start_authorization()
    parsed = urlparse(url)
    q = parse_qs(parsed.query)
    assert parsed.netloc == "auth.mercadolibre.com.ar"
    assert parsed.path == "/authorization"
    assert q["response_type"] == ["code"]
    assert q["client_id"] == ["123456"]
    assert q["redirect_uri"] == ["https://example.com/callback"]
    assert q["code_challenge_method"] == ["S256"]
    assert len(q["state"][0]) >= 32


def test_complete_authorization_exchanges_code_with_verifier_and_persists(tokens, store, mock_api):
    route = mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-a1", "TG-r1"))
    url = tokens.start_authorization()
    q = parse_qs(urlparse(url).query)

    result = tokens.complete_authorization("TG-code", q["state"][0])

    body = parse_qs(route.calls.last.request.content.decode())
    assert body["grant_type"] == ["authorization_code"]
    assert body["code"] == ["TG-code"]
    assert body["redirect_uri"] == ["https://example.com/callback"]
    assert pkce_challenge(body["code_verifier"][0]) == q["code_challenge"][0]
    assert result.user_id == 999
    assert store.load().refresh_token == "TG-r1"


def test_state_is_single_use(tokens, mock_api):
    mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-a1", "TG-r1"))
    state = parse_qs(urlparse(tokens.start_authorization()).query)["state"][0]
    tokens.complete_authorization("TG-code", state)
    with pytest.raises(InvalidStateError):
        tokens.complete_authorization("TG-code", state)


def test_unknown_or_expired_state_is_rejected(tokens, clock):
    with pytest.raises(InvalidStateError):
        tokens.complete_authorization("TG-code", "forged-state")
    state = parse_qs(urlparse(tokens.start_authorization()).query)["state"][0]
    clock.advance(minutes=11)
    with pytest.raises(InvalidStateError):
        tokens.complete_authorization("TG-code", state)


def test_valid_token_is_returned_without_refresh(tokens, linked, mock_api):
    route = mock_api.post("/oauth/token")
    assert tokens.get_access_token() == "APP_USR-old-access"
    assert not route.called


def test_expiring_token_is_refreshed_and_rotation_persisted(tokens, linked, store, clock, mock_api):
    route = mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-new", "TG-new"))
    clock.advance(hours=5, minutes=56)  # dentro del margen de 5 minutos

    assert tokens.get_access_token() == "APP_USR-new"
    body = parse_qs(route.calls.last.request.content.decode())
    assert body["grant_type"] == ["refresh_token"]
    assert body["refresh_token"] == ["TG-old-refresh"]
    saved = store.load()
    assert saved.refresh_token == "TG-new"
    assert saved.expires_at == clock.now + timedelta(hours=6)


def test_force_refresh_skips_when_another_refresh_already_happened(tokens, linked, mock_api):
    route = mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-new", "TG-new"))
    tokens.force_refresh(stale_access_token="APP_USR-old-access")
    # Un segundo llamador con el token viejo no debe consumir el refresh_token nuevo
    assert tokens.force_refresh(stale_access_token="APP_USR-old-access") == "APP_USR-new"
    assert route.call_count == 1


def test_invalid_grant_requires_reauthorization(tokens, linked, mock_api):
    mock_api.post("/oauth/token").respond(
        400, json={"error": "invalid_grant", "message": "Error validating grant", "status": 400, "cause": []}
    )
    with pytest.raises(ReauthorizationRequired):
        tokens.force_refresh()


def test_no_tokens_requires_authorization(tokens):
    with pytest.raises(ReauthorizationRequired):
        tokens.get_access_token()


def test_token_endpoint_is_not_retried_on_timeout(tokens, linked, mock_api):
    route = mock_api.post("/oauth/token").mock(side_effect=httpx.ReadTimeout("timeout"))
    with pytest.raises(OAuthError):
        tokens.force_refresh()
    assert route.call_count == 1


def test_response_without_refresh_token_is_an_error(tokens, linked, mock_api):
    mock_api.post("/oauth/token").respond(200, json={"access_token": "APP_USR-x", "expires_in": 21600, "user_id": 1})
    with pytest.raises(OAuthError, match="offline_access"):
        tokens.force_refresh()


def test_parse_callback_url():
    assert parse_callback_url("https://example.com/callback?code=TG-abc&state=xyz") == ("TG-abc", "xyz")
    with pytest.raises(OAuthError):
        parse_callback_url("https://example.com/callback?error=access_denied")
    with pytest.raises(OAuthError):
        parse_callback_url("https://example.com/callback")
