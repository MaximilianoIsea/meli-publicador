import json
import logging

import pytest
from sqlalchemy import text

from meli.config import Settings
from meli.errors import ConfigError
from meli.logging_setup import JsonFormatter, redact
from meli.meli_api.crypto import TokenCipher


@pytest.mark.smoke
def test_tokens_are_encrypted_at_rest(store, linked):
    with store._sessions() as session:
        raw = session.execute(text("SELECT access_token_enc, refresh_token_enc FROM oauth_tokens")).one()
    blob = b"".join(raw)
    assert b"APP_USR" not in blob
    assert b"TG-old-refresh" not in blob
    assert store.load().access_token == "APP_USR-old-access"


def test_wrong_key_cannot_decrypt():
    data = TokenCipher(TokenCipher.generate_key()).encrypt("APP_USR-x")
    with pytest.raises(ConfigError):
        TokenCipher(TokenCipher.generate_key()).decrypt(data)


def test_tokenset_repr_hides_secrets(linked):
    assert "APP_USR" not in repr(linked)
    assert "TG-" not in repr(linked)


@pytest.mark.parametrize(
    "raw",
    [
        "Authorization: Bearer APP_USR-12345678-031820-X-12345678",
        '{"access_token": "abc123", "refresh_token": "TG-5b9032b4"}',
        "client_secret=s3cr3t&code=TG-xyz",
        "password: clave-de-ejemplo-123",
    ],
)
def test_redact_removes_secrets(raw):
    out = redact(raw)
    for secret in ("12345678-031820", "abc123", "5b9032b4", "s3cr3t", "TG-xyz", "clave-de-ejemplo-123"):
        assert secret not in out


def test_redact_keeps_harmless_fields():
    assert redact('{"status_code": 400, "user_id": 999}') == '{"status_code": 400, "user_id": 999}'


def test_json_formatter_redacts_extra_fields():
    record = logging.makeLogRecord({"msg": "x", "levelname": "INFO", "name": "t", "detail": "Bearer APP_USR-1-2"})
    payload = json.loads(JsonFormatter().format(record))
    assert payload["detail"] == "Bearer ***"


def test_missing_config_is_reported():
    with pytest.raises(ConfigError, match="MELI_CLIENT_ID"):
        Settings(_env_file=None).require_oauth()
