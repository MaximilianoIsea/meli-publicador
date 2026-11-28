"""Comandos de Google Drive (Fase 5): conectar una carpeta y bajar las fotos a productos/."""

import webbrowser
from pathlib import Path

import httpx
import typer

from meli.cli_products import _settings
from meli.config import Settings, get_settings
from meli.drive.auth import DriveAuth, DriveAuthError
from meli.drive.sync import DriveSync, SyncSummary, folder_id_from
from meli.meli_api.crypto import TokenCipher
from meli.services import build_database
from meli.setup_env import update_env

ENV_PATH = Path(".env")
CLIENT_HELP = """Para conectar Drive hace falta un cliente OAuth de Google (una sola vez):
  1. https://console.cloud.google.com/ → creá un proyecto (o usá uno).
  2. APIs y servicios → Biblioteca → habilitá "Google Drive API".
  3. Pantalla de consentimiento (Google Auth Platform): tipo Externo si es una cuenta personal
     (agregate como usuario de prueba) o Interno si es Google Workspace.
  4. Clientes → Crear cliente → tipo "App de escritorio". Copiá el ID de cliente.
Con cuenta personal y la app en modo Testing, Google pide reconectar cada 7 días."""

drive_app = typer.Typer(help="Fotos desde una carpeta de Google Drive (solo lectura).", no_args_is_help=True)


def _auth(settings: Settings, http: httpx.Client, sessions) -> DriveAuth:
    key = settings.token_encryption_key.get_secret_value()
    if not key:
        raise DriveAuthError("Falta la clave de cifrado: corré ./meli setup primero.")
    return DriveAuth(http, sessions, TokenCipher(key), client_id=settings.google_client_id,
                     client_secret=settings.google_client_secret.get_secret_value())


def run_sync(settings: Settings) -> SyncSummary | None:
    """Baja lo nuevo de Drive. None si Drive no está configurado (no es un error: es opcional)."""
    if not settings.drive_folder_id:
        return None
    engine, sessions = build_database(settings)
    try:
        with httpx.Client(timeout=settings.http_timeout_seconds) as http:
            auth = _auth(settings, http, sessions)
            summary = DriveSync(http, auth, settings.drive_folder_id, settings.products_dir, settings.drive_manifest_path,
                                settle_seconds=settings.drive_settle_seconds).sync()
    finally:
        engine.dispose()
    typer.echo(f"Google Drive: {len(summary.downloaded)} archivo(s) nuevo(s), {summary.unchanged} sin cambios.")
    for rel in summary.downloaded:
        typer.echo(f"  ↓ {rel}")
    for rel in summary.waiting:
        typer.echo(f"  … {rel} (se está subiendo: se baja en la próxima)")
    return summary


def _open_browser(url: str) -> None:
    typer.echo(f"Si no se abre, entrá a:\n{url}")
    webbrowser.open(url)


def sync_quiet(settings: Settings) -> list[str]:
    """Para la web: baja lo nuevo y devuelve el resumen en líneas."""
    if not settings.drive_folder_id:
        raise DriveAuthError("Drive no está configurado: ./meli drive connect")
    engine, sessions = build_database(settings)
    try:
        with httpx.Client(timeout=settings.http_timeout_seconds) as http:
            summary = DriveSync(http, _auth(settings, http, sessions), settings.drive_folder_id, settings.products_dir,
                                settings.drive_manifest_path, settle_seconds=settings.drive_settle_seconds).sync()
    finally:
        engine.dispose()
    return ([f"{len(summary.downloaded)} archivo(s) nuevo(s), {summary.unchanged} sin cambios."]
            + [f"↓ {rel}" for rel in summary.downloaded]
            + [f"… {rel} se está subiendo: se baja la próxima vez" for rel in summary.waiting])


@drive_app.command("connect")
def connect(carpeta: str = typer.Argument(None, help="Link de la carpeta de Drive (o su id).")) -> None:
    """Autoriza el acceso de solo lectura y elige la carpeta de Drive con las fotos."""
    settings = _settings()
    if not settings.google_client_id:
        typer.echo(CLIENT_HELP)
        client_id = typer.prompt("\nID de cliente (termina en .apps.googleusercontent.com)").strip()
        update_env(ENV_PATH, {"GOOGLE_CLIENT_ID": client_id})
        get_settings.cache_clear()
        settings = _settings()
    link = carpeta or typer.prompt("Link de la carpeta de Drive con las fotos")
    folder_id = folder_id_from(link)
    if folder_id is None:
        typer.secho("No parece un link de carpeta de Drive (https://drive.google.com/drive/folders/...).", fg="red")
        raise typer.Exit(1)
    engine, sessions = build_database(settings)
    try:
        with httpx.Client(timeout=settings.http_timeout_seconds) as http:
            auth = _auth(settings, http, sessions)
            typer.echo("Se abre el navegador para autorizar el acceso de SOLO LECTURA a tu Drive...")
            auth.authorize(open_browser=_open_browser)
    except DriveAuthError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1) from exc
    finally:
        engine.dispose()
    update_env(ENV_PATH, {"DRIVE_FOLDER_ID": folder_id})
    typer.secho("✓ Google Drive conectado. Bajá las fotos con ./meli drive sync o ./meli process --drive", fg="green")


@drive_app.command("sync")
def sync() -> None:
    """Baja las fotos nuevas o modificadas de la carpeta de Drive a productos/."""
    settings = _settings()
    try:
        if run_sync(settings) is None:
            typer.echo("Drive no está configurado: ./meli drive connect")
    except DriveAuthError as exc:
        typer.secho(str(exc), fg="red")
        raise typer.Exit(1) from exc


@drive_app.command("status")
def status() -> None:
    """Muestra si Drive está conectado y qué carpeta se sincroniza."""
    settings = _settings()
    engine, sessions = build_database(settings)
    try:
        with httpx.Client(timeout=settings.http_timeout_seconds) as http:
            connected = settings.token_encryption_key.get_secret_value() and _auth(settings, http, sessions).connected()
    finally:
        engine.dispose()
    typer.echo(f"Conectado: {'sí' if connected else 'no'}")
    typer.echo(f"Carpeta: {settings.drive_folder_id or 'sin elegir'}")


@drive_app.command("disconnect")
def disconnect() -> None:
    """Revoca el permiso de Google Drive y borra el token guardado."""
    settings = _settings()
    engine, sessions = build_database(settings)
    try:
        with httpx.Client(timeout=settings.http_timeout_seconds) as http:
            _auth(settings, http, sessions).disconnect()
    finally:
        engine.dispose()
    typer.echo("Google Drive desconectado. Las fotos ya bajadas quedan en productos/.")
