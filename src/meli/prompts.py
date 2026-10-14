"""Preguntas por consola en español (typer.confirm solo acepta y/n)."""

import typer

_YES = {"s", "si", "sí", "y", "yes"}
_NO = {"n", "no"}


def confirm(question: str, default: bool = True) -> bool:
    hint = "[S/n]" if default else "[s/N]"
    while True:
        answer = typer.prompt(f"{question} {hint}", default="", show_default=False).strip().lower()
        if not answer:
            return default
        if answer in _YES:
            return True
        if answer in _NO:
            return False
        typer.echo("Respondé s (sí) o n (no).")
