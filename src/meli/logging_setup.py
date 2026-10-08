"""Logs estructurados (JSON) que nunca exponen secretos."""

import json
import logging
import re
import sys
from datetime import UTC, datetime

_SECRET_PATTERNS = [
    (re.compile(r"""(Bearer\s+)[^\s"']+""", re.IGNORECASE), r"\1***"),
    # access tokens y refresh tokens de Mercado Libre
    (re.compile(r"APP_USR-[\w-]+"), "APP_USR-***"),
    (re.compile(r"TG-[\w-]+"), "TG-***"),
    # pares clave=valor o "clave": "valor" con nombres sensibles
    (
        re.compile(
            r"""(["']?\b(?:access_token|refresh_token|client_secret|code_verifier|password|code)["']?\s*[:=]\s*["']?)[^"'&,\s}]+""",
            re.IGNORECASE,
        ),
        r"\1***",
    ),
]


def redact(text: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class JsonFormatter(logging.Formatter):
    _RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in self._RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return redact(json.dumps(payload, ensure_ascii=False, default=str))


def setup_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # httpx loguea URLs completas; lo dejamos en WARNING
    logging.getLogger("httpx").setLevel(logging.WARNING)
