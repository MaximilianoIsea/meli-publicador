"""Fase 5: Google Drive (OAuth de escritorio con PKCE y sincronización de solo lectura)."""

import json
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from meli.db.models import DriveToken
from meli.drive.auth import SCOPE, TOKEN_URL, DriveAuth, DriveAuthError, pkce_pair
from meli.drive.sync import FILES_URL, DriveSync, folder_id_from, safe_name
from meli.meli_api.crypto import TokenCipher
from test_identification import sessions  # noqa: F401

CIPHER = TokenCipher(TokenCipher.generate_key())
FOLDER = "1AbCdEfGhIjKlMnOp"


def auth_for(sessions, http):  # noqa: F811
    return DriveAuth(http, sessions, CIPHER, client_id="cliente.apps.googleusercontent.com")


def test_folder_links_and_safe_names():
    assert folder_id_from(f"https://drive.google.com/drive/u/0/folders/{FOLDER}?usp=sharing") == FOLDER
    assert folder_id_from(FOLDER) == FOLDER
    assert folder_id_from("https://example.com/x") is None
    assert safe_name("../../etc") is None and safe_name("..") is None and safe_name(".oculto") is None
    assert safe_name("a/b.jpg") == "a_b.jpg"


def test_pkce_is_s256():
    import base64
    import hashlib

    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


@respx.mock
def test_authorize_with_loopback_pkce_and_encrypted_token(sessions):  # noqa: F811
    token = respx.post(TOKEN_URL).respond(200, json={"access_token": "ya29", "refresh_token": "1//refresh",
                                                     "expires_in": 3600, "scope": SCOPE})
    respx.route(host="127.0.0.1").pass_through()
    seen = {}

    def browser(url):
        query = parse_qs(urlsplit(url).query)
        seen.update({k: v[0] for k, v in query.items()})

        def answer():
            time.sleep(0.2)
            try:  # el navegador suele pedir el favicon antes: no tiene que cortar la espera
                urllib.request.urlopen(f"{seen['redirect_uri']}/favicon.ico")
            except urllib.error.HTTPError:
                pass
            urllib.request.urlopen(f"{seen['redirect_uri']}/?code=4/abc&state={seen['state']}").read()
        threading.Thread(target=answer).start()

    with httpx.Client() as http:
        auth_for(sessions, http).authorize(open_browser=browser, timeout=10)
    assert seen["code_challenge_method"] == "S256" and seen["scope"] == SCOPE
    sent = parse_qs(token.calls[0].request.content.decode())
    assert sent["code_verifier"][0] and "client_secret" not in sent
    with sessions() as s:
        row = s.query(DriveToken).one()
        assert b"1//refresh" not in row.refresh_token_enc and CIPHER.decrypt(row.refresh_token_enc) == "1//refresh"


@respx.mock
def test_expired_grant_explains_how_to_reconnect(sessions):  # noqa: F811
    with sessions.begin() as s:
        s.add(DriveToken(refresh_token_enc=CIPHER.encrypt("viejo"), scope=SCOPE))
    respx.post(TOKEN_URL).respond(400, json={"error": "invalid_grant"})
    with httpx.Client() as http, pytest.raises(DriveAuthError, match="7 días"):
        auth_for(sessions, http).access_token()


def item(id_, name, mime="image/jpeg", md5="m1", size="100", modified="2026-11-01T10:00:00Z"):
    return {"id": id_, "name": name, "mimeType": mime, "md5Checksum": md5, "size": size, "modifiedTime": modified}


@respx.mock
def test_sync_downloads_new_files_once_and_never_writes_to_drive(sessions, tmp_path):  # noqa: F811
    with sessions.begin() as s:
        s.add(DriveToken(refresh_token_enc=CIPHER.encrypt("r"), scope=SCOPE))
    respx.post(TOKEN_URL).respond(200, json={"access_token": "ya29", "expires_in": 3600})
    listing = respx.get(FILES_URL).mock(side_effect=lambda req: httpx.Response(200, json={"files": {
        f"'{FOLDER}' in parents and trashed = false": [
            item("f1", "suelta.jpg"), {"id": "d1", "name": "funko_128", "mimeType": "application/vnd.google-apps.folder"},
            {"id": "d2", "name": "_archivo", "mimeType": "application/vnd.google-apps.folder"},
            item("g1", "notas", mime="application/vnd.google-apps.document", md5=None),
            item("f9", "subiendo.jpg", modified="2026-11-27T12:00:00Z"),
        ],
        "'d1' in parents and trashed = false": [item("f2", "frente.jpg"), item("f3", "info.txt", mime="text/plain")],
    }[req.url.params["q"]]}))
    respx.get(url__regex=rf"{FILES_URL}/f\d").mock(side_effect=lambda req: httpx.Response(200, content=b"bytes-" + req.url.path[-2:].encode()))
    dest, manifest = tmp_path / "productos", tmp_path / "data" / "drive_manifest.json"
    clock = lambda: time.mktime(time.strptime("2026-11-27 12:00:10", "%Y-%m-%d %H:%M:%S")) - time.timezone  # noqa: E731
    with httpx.Client() as http:
        sync = DriveSync(http, auth_for(sessions, http), FOLDER, dest, manifest, settle_seconds=30, clock=clock)
        first = sync.sync()
        assert sorted(first.downloaded) == ["funko_128/frente.jpg", "funko_128/info.txt", "suelta.jpg"]
        assert first.waiting == ["subiendo.jpg"] and "notas" in first.ignored
        assert (dest / "funko_128" / "frente.jpg").read_bytes() == b"bytes-f2"
        assert (dest / "suelta.jpg").stat().st_mtime < time.time() - 3600  # fecha de Drive, no "copiando"
        (dest / "suelta.jpg").rename(dest / "funko_128" / "suelta.jpg")  # el orden automático la movió
        second = sync.sync()
    assert second.downloaded == [] and second.unchanged == 3
    assert not (dest / "suelta.jpg").exists()
    assert all(call.request.method == "GET" for call in listing.calls)
    assert json.loads(manifest.read_text())["f2"]["md5"] == "m1"
