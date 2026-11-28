"""Acceso al panel web: PIN para entrar desde el celular y cierre de sesiones."""

import typer

from meli.cli_products import _settings
from meli.services import build_database
from meli.web.auth import PanelAuth, valid_pin

web_app = typer.Typer(help="Acceso al panel web (meli serve).", no_args_is_help=True)


@web_app.command("pin")
def pin() -> None:
    """Configura o cambia el PIN para entrar al panel sin el link (por ejemplo, desde el celular)."""
    first = typer.prompt("PIN nuevo (6 a 12 números)", hide_input=True)
    if not valid_pin(first):
        typer.secho("El PIN tiene que tener de 6 a 12 números.", fg="red")
        raise typer.Exit(1)
    if typer.prompt("Repetilo", hide_input=True) != first:
        typer.secho("No coinciden. No se cambió nada.", fg="red")
        raise typer.Exit(1)
    engine, sessions = build_database(_settings())
    try:
        PanelAuth(sessions).set_pin(first)
    finally:
        engine.dispose()
    typer.secho("✓ PIN guardado. Entrá al panel desde cualquier dispositivo en /entrar.", fg="green")


@web_app.command("revocar")
def revoke() -> None:
    """Cierra todas las sesiones abiertas del panel (en todos los dispositivos)."""
    engine, sessions = build_database(_settings())
    try:
        count = PanelAuth(sessions).revoke_all()
    finally:
        engine.dispose()
    typer.echo(f"Se cerraron {count} sesión(es).")
