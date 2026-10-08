"""Lectura y escritura del archivo .env para el asistente `meli setup`."""

import shutil
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values, set_key


def ensure_env_file(env_path: Path, example_path: Path) -> None:
    """Crea .env a partir de .env.example si todavía no existe."""
    if env_path.exists():
        return
    if example_path.exists():
        shutil.copyfile(example_path, env_path)
    else:
        env_path.touch()
    env_path.chmod(0o600)  # solo el dueño puede leer los secretos


def read_env(env_path: Path) -> dict[str, str]:
    if not env_path.exists():
        return {}
    return {k: v or "" for k, v in dotenv_values(env_path).items()}


def update_env(env_path: Path, values: dict[str, str]) -> None:
    """Actualiza solo las claves indicadas y conserva el resto del archivo."""
    for key, value in values.items():
        set_key(env_path, key, value, quote_mode="never")


def redirect_uri_problem(uri: str) -> str | None:
    """Devuelve un aviso si el redirect URI no parece válido para Mercado Libre."""
    parsed = urlparse(uri.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return "No parece una URL válida (ejemplo: https://midominio.com/callback)."
    if parsed.scheme != "https":
        return "Mercado Libre normalmente exige HTTPS en el redirect URI."
    if parsed.query:
        return "El redirect URI no puede tener parámetros variables (?algo=...)."
    return None
