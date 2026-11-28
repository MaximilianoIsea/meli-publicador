"""Cola de tareas largas para la web (decisión del 2026-11-28: corren dentro de `meli serve`).

- Cada tarea queda en la tabla `jobs` con su costo estimado, su avance y su resultado.
- Un solo worker (un hilo) las corre de a una, en orden: no hay dos llamadas pagas en paralelo
  ni dos escrituras al mismo producto a la vez.
- Si el servidor se corta, lo que estaba corriendo queda "interrumpida" y no se relanza sola: puede
  ser paga y se vuelve a lanzar a mano.
- Las tareas pagas se encolan solo después de que el vendedor confirmó el costo (lo hace la web).
"""

import logging
import threading
from collections.abc import Callable

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import Job, JobStatus, utcnow

log = logging.getLogger(__name__)

# kind -> función(product_id, params, avance) -> líneas de resultado, o (líneas, resultado estructurado)
Handler = Callable[[int | None, dict, Callable[[str], None]], list[str] | tuple[list[str], dict]]

KIND_LABELS = {
    "procesar": "Procesar fotos nuevas",
    "analizar": "Analizar fotos",
    "investigar": "Investigar precio",
    "preparar": "Preparar publicación",
    "drive": "Bajar fotos de Google Drive",
    "monitorear": "Revisar publicaciones",
    "detectar": "Buscar fotos y carpetas nuevas",
    "ordenar": "Agrupar fotos sueltas por producto",
}


class JobQueue:
    def __init__(self, sessions: sessionmaker[Session], handlers: dict[str, Handler]):
        self._sessions = sessions
        self._handlers = handlers
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._schedules: dict[str, int] = {}  # tarea gratis -> cada cuántos minutos se encola sola

    def enqueue(self, kind: str, product_id: int | None = None, params: dict | None = None,
                estimate_usd: float = 0.0) -> int:
        if kind not in self._handlers:
            raise ValueError(f"Tarea desconocida: {kind}")
        with self._sessions.begin() as session:
            active = session.scalars(select(Job).where(
                Job.kind == kind, Job.product_id == product_id, Job.status.in_([JobStatus.PENDING, JobStatus.RUNNING])
            )).first()
            if active is not None:
                return active.id  # ya está en curso: no se paga dos veces
            job = Job(kind=kind, product_id=product_id, params=params or {}, estimate_usd=estimate_usd)
            session.add(job)
            session.flush()
            job_id = job.id
        self._wake.set()
        return job_id

    def recover(self) -> int:
        """Al arrancar: lo que quedó corriendo se marca interrumpido (no se relanza solo)."""
        with self._sessions.begin() as session:
            result = session.execute(update(Job).where(Job.status == JobStatus.RUNNING).values(
                status=JobStatus.INTERRUPTED, finished_at=utcnow(),
                error="Se cortó el servidor mientras corría. Volvé a lanzarla si hace falta.",
            ))
            return result.rowcount or 0

    def run_next(self) -> int | None:
        """Corre la próxima tarea pendiente. Devuelve su id, o None si no había."""
        with self._sessions.begin() as session:
            job = session.scalars(select(Job).where(Job.status == JobStatus.PENDING).order_by(Job.id)).first()
            if job is None:
                return None
            job.status, job.started_at = JobStatus.RUNNING, utcnow()
            job_id, kind, product_id, params = job.id, job.kind, job.product_id, dict(job.params)

        def progress(text: str) -> None:
            with self._sessions.begin() as session:
                session.get(Job, job_id).progress = text

        output = None
        try:
            lines = self._handlers[kind](product_id, params, progress)
            if isinstance(lines, tuple):
                lines, output = lines
            status, error = JobStatus.DONE, None
        except Exception as exc:  # la tarea falla sola, el worker sigue
            log.warning("job_failed", extra={"job_id": job_id, "kind": kind, "error": type(exc).__name__})
            lines, status, error = [], JobStatus.ERROR, str(exc) or type(exc).__name__
        with self._sessions.begin() as session:
            job = session.get(Job, job_id)
            job.status, job.error, job.result, job.finished_at = status, error, lines, utcnow()
            job.output = output
        return job_id

    def schedule(self, kind: str, every_minutes: int) -> None:
        """Solo para tareas gratis (por ejemplo, el monitoreo): las pagas siempre las lanza el vendedor."""
        if every_minutes > 0:
            self._schedules[kind] = every_minutes

    def enqueue_due(self) -> list[int]:
        """Encola las tareas programadas cuya última corrida es más vieja que su intervalo."""
        from datetime import timedelta

        from meli.db.session import as_utc

        ids = []
        for kind, minutes in self._schedules.items():
            with self._sessions() as session:
                last = session.scalars(select(Job).where(Job.kind == kind).order_by(Job.id.desc())).first()
            if last is None or utcnow() - as_utc(last.created_at) >= timedelta(minutes=minutes):
                ids.append(self.enqueue(kind))
        return ids

    # --- hilo dentro de meli serve -------------------------------------------
    def start(self) -> None:
        self.recover()
        self._thread = threading.Thread(target=self._loop, name="meli-jobs", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.enqueue_due()
            if self.run_next() is None:
                self._wake.wait(timeout=2)
                self._wake.clear()
