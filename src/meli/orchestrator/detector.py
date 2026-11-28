"""Fase 7: detección automática de fotos y carpetas nuevas ("escaneo periódico y procesamiento completo
con aprobación según la configuración", pedido original).

Cada vuelta es gratis: baja lo nuevo de Google Drive (si está conectado), cuenta las fotos sueltas,
escanea las carpetas (respetando las que se están copiando) y deja avisos en Novedades. Lo pago solo
corre solo si lo activaste (AUTO_ANALYZE / AUTO_RESEARCH / AUTO_PREPARE) y siempre dentro del tope
diario. Publicar nunca es automático salvo AUTO_PUBLISH, que sigue en false por defecto.
"""

import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import Notification, Product, ProductStatus
from meli.ingest.images import IMAGE_EXTENSIONS
from meli.ingest.scanner import FolderScanner

log = logging.getLogger(__name__)


@dataclass
class DetectReport:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    loose: int = 0
    pending_analysis: list[int] = field(default_factory=list)
    queued: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


def loose_photos(root: Path) -> list[Path]:
    """Fotos sueltas en la raíz de productos/ (las que el orden automático agrupa en carpetas)."""
    if not root.is_dir():
        return []
    return sorted(f for f in root.iterdir()
                  if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in IMAGE_EXTENSIONS)


def notify(session: Session, key: str, kind: str, message: str, link: str | None = None,
           product_id: int | None = None) -> bool:
    """Agrega un aviso si no existe uno con la misma clave (no se repite en cada vuelta)."""
    if session.scalars(select(Notification).where(Notification.key == key)).first() is not None:
        return False
    session.add(Notification(key=key[:255], kind=kind, message=message, link=link, product_id=product_id))
    return True


class Detector:
    def __init__(self, sessions: sessionmaker[Session], root: Path, scanner: FolderScanner, *,
                 drive_sync: Callable[[], list[str]] | None = None,
                 enqueue_analysis: Callable[[list[int]], tuple[bool, str]] | None = None,
                 analysis_cost: Callable[[], float] = lambda: 0.0):
        self._sessions = sessions
        self._root = root
        self._scanner = scanner
        self._drive_sync = drive_sync
        self._enqueue_analysis = enqueue_analysis  # solo con AUTO_ANALYZE; devuelve (encolado, motivo)
        self._analysis_cost = analysis_cost

    def run(self) -> DetectReport:
        report = DetectReport()
        if self._drive_sync is not None:
            try:
                report.notices += [line for line in self._drive_sync() if line.startswith("↓")]
            except Exception as exc:  # Drive caído o vencido: la detección local sigue igual
                self._notify(f"drive:{datetime.now():%Y%m%d}", "drive", f"Google Drive: {exc}")

        loose = loose_photos(self._root)
        report.loose = len(loose)
        if loose:
            digest = hashlib.sha256("|".join(f.name for f in loose).encode()).hexdigest()[:16]
            if self._notify(f"sueltas:{digest}", "sueltas", f"Hay {len(loose)} foto(s) sueltas: tocá 'Ordenar fotos sueltas' "
                            "para que la IA las agrupe por producto.", "/"):
                report.notices.append(f"{len(loose)} foto(s) sueltas para ordenar")

        summary = self._scanner.scan()
        report.new, report.changed = summary.new, summary.changed
        with self._sessions.begin() as session:
            for name in summary.new:
                product = session.scalars(select(Product).where(Product.folder_path == name)).first()
                if product and notify(session, f"nuevo:{name}:{product.fingerprint}", "nuevo", f"Producto nuevo: {name}.",
                                      f"/producto/{product.id}", product.id):
                    report.notices.append(f"Producto nuevo: {name}")
            pending = list(session.scalars(select(Product).where(Product.status == ProductStatus.PENDING_ANALYSIS)
                                           .order_by(Product.id)))
            report.pending_analysis = [p.id for p in pending]
            pending_info = [(p.id, p.folder_path, p.fingerprint) for p in pending]

        if not pending_info:
            return report
        if self._enqueue_analysis is not None:
            queued, reason = self._enqueue_analysis([pid for pid, _, _ in pending_info])
            if queued:
                report.queued += [folder for _, folder, _ in pending_info]
            else:
                self._notify(f"tope:{datetime.now():%Y%m%d}", "tope", reason, "/costos")
            return report
        cost = self._analysis_cost()
        for pid, folder, fingerprint in pending_info:
            self._notify(f"analizar:{pid}:{fingerprint}", "analizar",
                         f"{folder}: fotos listas para analizar (≈ US$ {cost:.2f}).", f"/producto/{pid}", pid)
        return report

    def _notify(self, key: str, kind: str, message: str, link: str | None = None, product_id: int | None = None) -> bool:
        with self._sessions.begin() as session:
            return notify(session, key, kind, message, link, product_id)
