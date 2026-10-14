import httpx
import pytest

from conftest import token_response
from meli.errors import MeliAPIError
from meli.meli_api.client import RateLimiter


def test_sends_bearer_token(client, linked, mock_api):
    route = mock_api.get("/users/me").respond(200, json={"id": 999})
    assert client.get_me() == {"id": 999}
    assert route.calls.last.request.headers["Authorization"] == "Bearer APP_USR-old-access"


def test_get_retries_on_503_then_succeeds(client, linked, mock_api, sleeps):
    mock_api.get("/items/MLA1").mock(
        side_effect=[httpx.Response(503), httpx.Response(503), httpx.Response(200, json={"id": "MLA1"})]
    )
    assert client.get("/items/MLA1") == {"id": "MLA1"}
    assert len(sleeps) == 2
    assert sleeps[1] >= 0.5  # backoff exponencial: base*2 con jitter >= 50%


def test_get_retries_on_timeout(client, linked, mock_api):
    mock_api.get("/items/MLA1").mock(side_effect=[httpx.ReadTimeout("t"), httpx.Response(200, json={"ok": 1})])
    assert client.get("/items/MLA1") == {"ok": 1}


def test_gives_up_after_max_retries(client, linked, mock_api, sleeps):
    route = mock_api.get("/items/MLA1").respond(500, json={"error": "internal_error", "message": "boom"})
    with pytest.raises(MeliAPIError) as exc:
        client.get("/items/MLA1")
    assert exc.value.status_code == 500
    assert route.call_count == 4  # 1 intento + 3 reintentos


@pytest.mark.smoke
def test_post_is_not_retried_on_500_to_avoid_duplicates(client, linked, mock_api):
    route = mock_api.post("/items").respond(500)
    with pytest.raises(MeliAPIError):
        client.post("/items", json={"title": "x"})
    assert route.call_count == 1


def test_post_is_not_retried_on_read_timeout(client, linked, mock_api):
    route = mock_api.post("/items").mock(side_effect=httpx.ReadTimeout("t"))
    with pytest.raises(MeliAPIError) as exc:
        client.post("/items", json={"title": "x"})
    assert exc.value.error == "transport_error"
    assert route.call_count == 1


def test_post_is_retried_on_connect_error(client, linked, mock_api):
    route = mock_api.post("/items").mock(
        side_effect=[httpx.ConnectError("down"), httpx.Response(201, json={"id": "MLA1"})]
    )
    assert client.post("/items", json={}) == {"id": "MLA1"}
    assert route.call_count == 2


def test_post_is_retried_on_429_honoring_retry_after(client, linked, mock_api, sleeps):
    mock_api.post("/items").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(201, json={"id": "MLA1"})]
    )
    assert client.post("/items", json={}) == {"id": "MLA1"}
    assert sleeps == [7.0]


@pytest.mark.smoke
def test_401_refreshes_token_once_and_retries(client, linked, store, mock_api):
    mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-new", "TG-new"))
    route = mock_api.get("/users/me").mock(
        side_effect=[httpx.Response(401, json={"error": "invalid_token"}), httpx.Response(200, json={"id": 999})]
    )
    assert client.get_me() == {"id": 999}
    assert route.calls[1].request.headers["Authorization"] == "Bearer APP_USR-new"
    assert store.load().refresh_token == "TG-new"


def test_persistent_401_raises_without_looping(client, linked, mock_api):
    refresh = mock_api.post("/oauth/token").respond(200, json=token_response("APP_USR-new", "TG-new"))
    mock_api.get("/users/me").respond(401, json={"error": "invalid_token", "message": "nope"})
    with pytest.raises(MeliAPIError) as exc:
        client.get_me()
    assert exc.value.status_code == 401
    assert refresh.call_count == 1


def test_error_keeps_exact_reason_from_meli(client, linked, mock_api):
    cause = [{"code": "item.category_id.invalid", "message": "Category MLA0 does not exist."}]
    mock_api.post("/items").respond(
        400, json={"message": "Validation error", "error": "validation_error", "status": 400, "cause": cause}
    )
    with pytest.raises(MeliAPIError) as exc:
        client.post("/items", json={})
    assert exc.value.error == "validation_error"
    assert exc.value.cause == cause
    assert exc.value.to_dict()["path"] == "/items"


def test_unauthenticated_request_has_no_auth_header(client, mock_api):
    route = mock_api.get("/sites/MLA/domain_discovery/search").respond(200, json=[])
    client.get("/sites/MLA/domain_discovery/search", params={"q": "auriculares"}, auth=False)
    assert "Authorization" not in route.calls.last.request.headers


def test_rate_limiter_waits_when_bucket_is_empty():
    now = [0.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    limiter = RateLimiter(rate=2, burst=2, clock=lambda: now[0], sleep=sleep)
    for _ in range(4):
        limiter.acquire()
    assert waits == [0.5, 0.5]
