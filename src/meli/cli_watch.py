"""Fase 7: `meli vigilar`, la detección automática en la terminal (lo mismo que hace `meli serve` de fondo)."""

import time

import typer

from meli.cli_products import _linked_services, _settings
from meli.db.models import Job, JobStatus
from meli.orchestrator.jobs import KIND_LABELS
from meli.services import build_job_queue


def register(app: typer.Typer) -> None:
    @app.command()
    def vigilar(
        intervalo: int = typer.Option(0, help="Minutos entre búsquedas de novedades (por defecto DETECT_INTERVAL_MINUTES)."),
    ) -> None:
        """Busca fotos y carpetas nuevas sola, cada pocos minutos, y monitorea las publicaciones. Ctrl+C para salir."""
        settings = _settings()
        with _linked_services(settings, "vigilar") as services:
            if services is None:
                return
            queue = build_job_queue(services)
            queue.recover()
            minutes = intervalo or settings.detect_interval_minutes or 5
            queue.schedule("detectar", minutes)
            automatic = [name for name, on in (("analizar", settings.auto_analyze), ("investigar", settings.auto_research),
                                               ("preparar", settings.auto_prepare)) if on]
            typer.echo(f"Vigilando {settings.products_dir}/ cada {minutes} minuto(s)"
                       + (" y Google Drive" if settings.drive_folder_id else "") + ". Ctrl+C para salir.")
            typer.echo("Automático (dentro del tope diario): " + (", ".join(automatic) if automatic else
                       "nada pago; solo avisa (AUTO_ANALYZE / AUTO_RESEARCH / AUTO_PREPARE)") + ". Publicar: siempre con vos.")
            try:
                while True:
                    queue.enqueue_due()
                    job_id = queue.run_next()
                    if job_id is None:
                        time.sleep(5)
                        continue
                    with services.sessions() as session:
                        job = session.get(Job, job_id)
                        color = "red" if job.status == JobStatus.ERROR else None
                        stamp = time.strftime("%H:%M")
                        typer.secho(f"[{stamp}] {KIND_LABELS.get(job.kind, job.kind)}"
                                    + (f" #{job.product_id}" if job.product_id else "") + ":", bold=True, fg=color)
                        for line in (job.result or [job.error or ""]):
                            if line and line != "Sin novedades.":
                                typer.echo(f"   {line}")
            except KeyboardInterrupt:
                typer.echo("\nListo, se dejó de vigilar.")
