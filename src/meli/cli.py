"""CLI: `meli --help`."""

import json
import webbrowser
from datetime import UTC, datetime
from pathlib import Path

import typer

from meli import cli_listing, cli_products, cli_watch
from meli.cli_drive import drive_app
from meli.cli_web import web_app
from meli.cli_monitor import monitor_app
from meli.config import get_settings
from meli.errors import MeliAPIError, MeliError
from meli.logging_setup import setup_logging
from meli.prompts import confirm
from meli.meli_api.crypto import TokenCipher
from meli.meli_api.oauth import parse_callback_url
from meli.services import Services, build_services
from meli.setup_env import ensure_env_file, read_env, redirect_uri_problem, update_env

ENV_PATH = Path(".env")
ENV_EXAMPLE_PATH = Path(".env.example")
DEVCENTER_URL = "https://developers.mercadolibre.com.ar/devcenter"

app = typer.Typer(help="Publicador automatizado para Mercado Libre Argentina.", no_args_is_help=True)
auth_app = typer.Typer(help="Vinculación OAuth con Mercado Libre.", no_args_is_help=True)
app.add_typer(auth_app, name="auth")
app.add_typer(drive_app, name="drive")
app.add_typer(web_app, name="web")
app.add_typer(monitor_app, name="monitor")
cli_products.register(app)
cli_listing.register(app)
cli_watch.register(app)


def _services() -> Services:
    settings = get_settings()
    # En la terminal, los logs técnicos solo si se pide más detalle (LOG_LEVEL=DEBUG)
    setup_logging("WARNING" if settings.log_level.upper() == "INFO" else settings.log_level)
    try:
        return build_services(settings)
    except MeliError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1) from exc


def _fail(exc: Exception) -> None:
    typer.secho(str(exc), fg="red", err=True)
    if isinstance(exc, MeliAPIError) and exc.cause:
        typer.echo(json.dumps(exc.cause, ensure_ascii=False, indent=2), err=True)
    raise typer.Exit(1)


@app.command()
def keygen() -> None:
    """Genera una clave para TOKEN_ENCRYPTION_KEY."""
    typer.echo(TokenCipher.generate_key())


def _run_login(services: Services) -> None:
    url = services.tokens.start_authorization()
    typer.echo("\n1) Se abre el navegador. Iniciá sesión con la cuenta ADMINISTRADORA (no un colaborador).")
    typer.echo(f"   Si no se abre solo, copiá esta URL:\n\n   {url}\n")
    webbrowser.open(url)
    typer.echo("2) Autorizá la aplicación. Mercado Libre te va a redirigir a tu redirect URI.")
    callback = typer.prompt("3) Copiá la URL completa de la barra del navegador y pegala acá")
    code, state = parse_callback_url(callback)
    tokens = services.tokens.complete_authorization(code, state)
    typer.secho(f"\nCuenta vinculada (user_id={tokens.user_id}).", fg="green")


@auth_app.command("login")
def auth_login() -> None:
    """Vincula tu cuenta de Mercado Libre."""
    services = _services()
    try:
        _run_login(services)
    except MeliError as exc:
        _fail(exc)
    finally:
        services.close()


@auth_app.command("status")
def auth_status() -> None:
    """Muestra si hay una cuenta vinculada y cuándo vence el access token."""
    services = _services()
    try:
        tokens = services.tokens.current()
        if tokens is None:
            typer.echo("No hay cuenta vinculada. Corré `meli auth login`.")
            raise typer.Exit(1)
        remaining = tokens.expires_at - datetime.now(UTC)
        typer.echo(f"user_id={tokens.user_id} scope='{tokens.scope}'")
        typer.echo(f"access token vence: {tokens.expires_at.isoformat()} (en {remaining})")
    finally:
        services.close()


@auth_app.command("refresh")
def auth_refresh() -> None:
    """Fuerza la renovación del access token."""
    services = _services()
    try:
        services.tokens.force_refresh()
        typer.secho("Token renovado.", fg="green")
    except MeliError as exc:
        _fail(exc)
    finally:
        services.close()


@auth_app.command("logout")
def auth_logout() -> None:
    """Borra los tokens guardados localmente (no revoca el permiso en ML)."""
    services = _services()
    try:
        services.store.delete_all()
        typer.echo("Tokens locales eliminados.")
    finally:
        services.close()


def _print_whoami(services: Services) -> None:
    me = services.meli.get_me()
    tags = me.get("tags", [])
    typer.echo(f"id:        {me.get('id')}")
    typer.echo(f"nickname:  {me.get('nickname')}")
    typer.echo(f"site_id:   {me.get('site_id')}")
    typer.echo(f"tags:      {', '.join(tags)}")
    if "user_product_seller" in tags:
        typer.echo("modelo:    User Products (se publica con family_name, sin title)")
    else:
        typer.echo("modelo:    legacy (se publica con title)")
    if "test_user" in tags:
        typer.secho("Esta es una cuenta de TEST.", fg="yellow")


@app.command()
def whoami() -> None:
    """Verifica la conexión y muestra el modelo de publicación de la cuenta."""
    services = _services()
    try:
        _print_whoami(services)
    except MeliError as exc:
        _fail(exc)
    finally:
        services.close()


@app.command()
def setup() -> None:
    """Asistente de configuración: credenciales, clave de cifrado y vinculación de la cuenta."""
    ensure_env_file(ENV_PATH, ENV_EXAMPLE_PATH)
    current = read_env(ENV_PATH)
    typer.secho("Configuración de Meli Publicador\n", bold=True)
    typer.echo(f"Necesitás una aplicación creada en {DEVCENTER_URL}")
    typer.echo("con permisos de lectura, escritura y offline_access.\n")

    client_id = typer.prompt("App ID (client_id)", default=current.get("MELI_CLIENT_ID") or None)
    has_secret = bool(current.get("MELI_CLIENT_SECRET"))
    secret = typer.prompt(
        "Secret Key (client_secret)" + (" [Enter para mantener la actual]" if has_secret else ""),
        default="" if has_secret else None,
        hide_input=True,
        show_default=False,
    )
    while True:
        redirect = typer.prompt(
            "Redirect URI (exactamente igual al registrado en la app)",
            default=current.get("MELI_REDIRECT_URI") or None,
        )
        problem = redirect_uri_problem(redirect)
        if not problem or confirm(f"Aviso: {problem} ¿Usarlo igual?", default=False):
            break
    use_pkce = confirm(
        "¿Tu app tiene PKCE habilitado?", default=current.get("MELI_USE_PKCE", "").lower() == "true"
    )

    has_anthropic_key = bool(current.get("ANTHROPIC_API_KEY"))
    anthropic_key = typer.prompt(
        "API key de Anthropic, para analizar las fotos (console.anthropic.com)"
        + (" [Enter para mantener la actual]" if has_anthropic_key else " [Enter para omitir]"),
        default="",
        hide_input=True,
        show_default=False,
    )

    values = {"MELI_CLIENT_ID": client_id.strip(), "MELI_REDIRECT_URI": redirect.strip()}
    values["MELI_USE_PKCE"] = "true" if use_pkce else "false"
    if secret:
        values["MELI_CLIENT_SECRET"] = secret.strip()
    if anthropic_key:
        values["ANTHROPIC_API_KEY"] = anthropic_key.strip()
    # Nunca regenerar una clave existente: dejaría ilegibles los tokens guardados
    if not current.get("TOKEN_ENCRYPTION_KEY"):
        values["TOKEN_ENCRYPTION_KEY"] = TokenCipher.generate_key()
    update_env(ENV_PATH, values)
    get_settings.cache_clear()
    typer.secho("Configuración guardada en .env\n", fg="green")

    if not confirm("¿Vinculamos tu cuenta de Mercado Libre ahora?", default=True):
        typer.echo("Cuando quieras: ./meli auth login")
        return
    services = _services()
    try:
        _run_login(services)
        typer.echo()
        _print_whoami(services)
        typer.secho("\nListo. Todo configurado.", fg="green", bold=True)
    except MeliError as exc:
        _fail(exc)
    finally:
        services.close()


@app.command("create-test-user")
def create_test_user() -> None:
    """Crea un usuario de test de MLA (máximo 10 por cuenta). ML no tiene sandbox."""
    services = _services()
    try:
        user = services.meli.post("/users/test_user", json={"site_id": services.settings.meli_site_id})
        typer.secho("Usuario de test creado. Guardá estos datos, ML no permite volver a consultarlos:", fg="green")
        typer.echo(json.dumps(user, ensure_ascii=False, indent=2))
    except MeliError as exc:
        _fail(exc)
    finally:
        services.close()


@app.command()
def demo(
    puerto: int = typer.Option(8010, help="Puerto del panel de la demo."),
    reiniciar: bool = typer.Option(False, "--reiniciar", help="Borra la demo anterior y empieza de cero."),
    host: str = typer.Option("127.0.0.1", help="Interfaz: 0.0.0.0 para atender desde afuera (deploy en la nube)."),
    publica: bool = typer.Option(False, "--publica", help="Demo en la nube: arranca de cero y avisa que es compartida."),
) -> None:
    """Prueba todo el sistema con Mercado Libre y Claude simulados: no usa tu cuenta, tus datos ni gasta."""
    import uvicorn

    from meli.demo.setup import DEMO_DIR, build

    app, secret, _, _ = build(reset=reiniciar, public=publica)
    typer.secho("DEMO: Mercado Libre y Claude están simulados. Nada se publica de verdad y no se gasta nada.", fg="yellow")
    typer.echo(f"Datos de la demo en {DEMO_DIR}/ (tu configuración, tu base y tus fotos no se tocan).")
    typer.echo(f"Abrí: http://{'127.0.0.1' if host == '0.0.0.0' else host}:{puerto}/?k={secret}   (o entrá con el PIN 123456)")
    typer.echo("Para empezar de cero: ./meli demo --reiniciar (o \"Reiniciar la demo\" en el panel). Ctrl+C para salir.")
    # Detrás del proxy de la nube (HTTPS): respeta el esquema original para que la cookie salga "secure"
    uvicorn.run(app, host=host, port=puerto, log_level="warning", proxy_headers=publica,
                forwarded_allow_ips="*" if publica else None)


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Levanta la app web: panel de publicaciones (también desde el celular) y callback OAuth."""
    import os
    import secrets

    import uvicorn

    from meli.web.app import LOGIN_SECRET_ENV

    secret = secrets.token_urlsafe(24)
    os.environ[LOGIN_SECRET_ENV] = secret  # la app lo lee al crearse, en este mismo proceso
    typer.echo(f"Panel: http://{host}:{port}/?k={secret}")
    typer.echo("Desde el celular (sin el link): entrá a /entrar con tu PIN (./meli web pin). Las tareas largas corren acá.")
    typer.echo(f"Para vincular la cuenta desde el navegador abrí: http://{host}:{port}/auth/login?k={secret}")
    typer.echo("(el link es secreto y cambia cada vez que corrés `meli serve`)")
    # factory=True: la app se crea después de fijar el secreto (si no, el link impreso no coincide)
    uvicorn.run("meli.web.app:create_app", factory=True, host=host, port=port)


if __name__ == "__main__":
    app()
