"""Smoke suite: el programa instalado arranca y sus flujos principales funcionan.

Corre el CLI real como proceso (igual que `./meli ...`), sin red ni credenciales.
Se ejecuta en el CI antes que la suite completa: `pytest -m smoke`.
"""

import os
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet

from helpers import make_photo

pytestmark = pytest.mark.smoke

COMMANDS = ["setup", "auth", "whoami", "organize", "process", "scan", "analyze", "identify", "pendientes", "completar", "price", "costs", "products", "show", "serve"]


@pytest.fixture
def workdir(tmp_path):
    """Carpeta de trabajo aislada: sin .env, sin credenciales, con su propia base."""
    (tmp_path / "productos").mkdir()
    return tmp_path


def meli(workdir, *args, input=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "MELI_", "TOKEN_"))}
    env.update(
        HOME=str(workdir),
        PRODUCTS_DIR=str(workdir / "productos"),
        DATABASE_URL=f"sqlite:///{workdir}/smoke.db",
        COLUMNS="200",
    )
    return subprocess.run(
        [sys.executable, "-m", "meli.cli", *args],
        cwd=workdir,
        env=env,
        input=input,
        capture_output=True,
        text=True,
        timeout=60,
    )


def old_photo(path, **kwargs):
    make_photo(path, **kwargs)
    os.utime(path, (1, 1))  # ya terminó de copiarse


def test_cli_starts_and_lists_all_commands(workdir):
    result = meli(workdir, "--help")
    assert result.returncode == 0, result.stderr
    for command in COMMANDS:
        assert command in result.stdout


def test_keygen_produces_a_valid_encryption_key(workdir):
    result = meli(workdir, "keygen")
    assert result.returncode == 0
    Fernet(result.stdout.strip().encode())  # lanza si la clave no es válida


def test_scan_products_and_show_work_offline(workdir):
    root = workdir / "productos"
    old_photo(root / "auriculares" / "frente.jpg", seed=1)
    old_photo(root / "auriculares" / "dorso.jpg", seed=2, blur=12)
    old_photo(root / "chica" / "mini.jpg", size=(300, 300))

    scan = meli(workdir, "scan")
    assert scan.returncode == 0, scan.stderr
    assert "+ nuevo:       auriculares" in scan.stdout

    listed = meli(workdir, "products")
    assert "Pendiente de análisis" in listed.stdout
    assert "Sin fotos válidas" in listed.stdout

    shown = meli(workdir, "show", "1")
    assert shown.returncode == 0, shown.stderr
    assert "frente.jpg (1600x1200)" in shown.stdout
    assert "Parece desenfocada" in shown.stdout

    again = meli(workdir, "scan")
    assert "0 con cambios, 2 sin cambios" in again.stdout  # no se procesa dos veces


def test_ai_commands_explain_missing_credentials_without_touching_files(workdir):
    photo = workdir / "productos" / "suelta.jpg"
    old_photo(photo)

    organize = meli(workdir, "organize")
    assert "falta la API key" in organize.stdout
    assert photo.exists()

    old_photo(workdir / "productos" / "auriculares" / "a.jpg")
    meli(workdir, "scan")
    analyze = meli(workdir, "analyze")
    assert analyze.returncode == 1
    assert "./meli setup" in analyze.stderr + analyze.stdout


def test_meli_commands_explain_missing_configuration(workdir):
    result = meli(workdir, "whoami")
    assert result.returncode == 1
    assert "Faltan variables de entorno" in result.stderr


def test_web_app_health_and_login_redirect(tmp_path):
    from fastapi.testclient import TestClient

    from meli.config import Settings
    from meli.meli_api.crypto import TokenCipher
    from meli.services import build_services
    from meli.web.app import create_app

    settings = Settings(
        _env_file=None,
        meli_client_id="123",
        meli_client_secret="secreto",
        meli_redirect_uri="https://example.com/callback",
        token_encryption_key=TokenCipher.generate_key(),
        database_url=f"sqlite:///{tmp_path}/web.db",
    )
    with TestClient(create_app(build_services(settings), login_secret="k")) as web:
        assert web.get("/health").json() == {"status": "ok"}
        assert web.get("/auth/login", follow_redirects=False).status_code == 403
        login = web.get("/auth/login", params={"k": "k"}, follow_redirects=False)
        assert login.headers["location"].startswith("https://auth.mercadolibre.com.ar/authorization?")
