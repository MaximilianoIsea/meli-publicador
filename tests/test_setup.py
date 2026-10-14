import stat

from typer.testing import CliRunner

from meli.cli import app
from meli.setup_env import ensure_env_file, read_env, redirect_uri_problem, update_env


def test_update_env_keeps_other_keys(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LOG_LEVEL=DEBUG\nMELI_CLIENT_ID=old\n")
    update_env(env, {"MELI_CLIENT_ID": "new", "MELI_USE_PKCE": "true"})
    assert read_env(env) == {"LOG_LEVEL": "DEBUG", "MELI_CLIENT_ID": "new", "MELI_USE_PKCE": "true"}


def test_env_file_is_created_private(tmp_path):
    env = tmp_path / ".env"
    example = tmp_path / ".env.example"
    example.write_text("AUTO_PUBLISH=false\n")
    ensure_env_file(env, example)
    assert read_env(env) == {"AUTO_PUBLISH": "false"}
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_redirect_uri_checks():
    assert redirect_uri_problem("https://midominio.com/callback") is None
    assert "HTTPS" in redirect_uri_problem("http://midominio.com/callback")
    assert "parámetros" in redirect_uri_problem("https://midominio.com/cb?user=1")
    assert redirect_uri_problem("cualquier cosa")


def test_setup_wizard_writes_env_without_linking(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env.example").write_text("AUTO_PUBLISH=false\n")
    # client_id, secret, redirect, PKCE=no, API key de Anthropic, vincular ahora=no
    answers = "123456\nmi-secreto\nhttps://midominio.com/callback\nn\nsk-ant-test\nn\n"
    result = CliRunner().invoke(app, ["setup"], input=answers)

    assert result.exit_code == 0, result.output
    env = read_env(tmp_path / ".env")
    assert env["MELI_CLIENT_ID"] == "123456"
    assert env["MELI_CLIENT_SECRET"] == "mi-secreto"
    assert env["MELI_REDIRECT_URI"] == "https://midominio.com/callback"
    assert env["MELI_USE_PKCE"] == "false"
    assert env["TOKEN_ENCRYPTION_KEY"]
    assert env["AUTO_PUBLISH"] == "false"
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert "mi-secreto" not in result.output
    assert "sk-ant-test" not in result.output


def test_setup_wizard_never_replaces_existing_key_or_secret(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "MELI_CLIENT_ID=123\nMELI_CLIENT_SECRET=viejo\nMELI_REDIRECT_URI=https://a.com/cb\nTOKEN_ENCRYPTION_KEY=clave-existente\n"
    )
    # Enter en todo: mantiene valores actuales
    result = CliRunner().invoke(app, ["setup"], input="\n\n\n\n\nn\n")

    assert result.exit_code == 0, result.output
    env = read_env(tmp_path / ".env")
    assert env["MELI_CLIENT_SECRET"] == "viejo"
    assert env["TOKEN_ENCRYPTION_KEY"] == "clave-existente"


def test_confirm_accepts_spanish_answers():
    import typer

    from meli.prompts import confirm

    app = typer.Typer()

    @app.command()
    def ask():
        typer.echo(f"resultado={confirm('¿Seguimos?', default=False)}")

    runner = CliRunner()
    assert "resultado=True" in runner.invoke(app, input="sí\n").output
    assert "resultado=True" in runner.invoke(app, input="S\n").output
    assert "resultado=False" in runner.invoke(app, input="no\n").output
    assert "resultado=False" in runner.invoke(app, input="\n").output
    out = runner.invoke(app, input="tal vez\ns\n").output
    assert "Respondé s (sí) o n (no)." in out and "resultado=True" in out
