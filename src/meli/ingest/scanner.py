"""Escaneo de la carpeta de productos: una subcarpeta = un producto.

- Registra carpetas nuevas y detecta fotos agregadas, cambiadas o borradas.
- No procesa archivos que se están copiando (cambiados hace menos de N segundos).
- Evita procesar dos veces lo mismo: si una carpeta tiene exactamente las mismas
  fotos que otro producto, se marca como duplicado; si una carpeta se renombró,
  se actualiza la ruta del producto existente.
- Las carpetas que empiezan con "_" o "." se ignoran (útil para archivar).
"""

import hashlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import ImageFingerprint, Product, ProductImage, ProductStatus
from meli.ingest.images import IMAGE_EXTENSIONS, ISSUE_DUPLICATE, ImageReport, inspect_image
from meli.ingest.notes import NOTES_FILENAME, NotesError, read_notes

log = logging.getLogger(__name__)


@dataclass
class ScanSummary:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    settling: list[str] = field(default_factory=list)
    moved: list[tuple[str, str]] = field(default_factory=list)
    duplicates: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class FolderScanner:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        products_dir: Path,
        *,
        settle_seconds: float,
        blur_threshold: float,
        clock: Callable[[], float] = time.time,
    ):
        self._sessions = sessions
        self._root = products_dir
        self._settle = settle_seconds
        self._blur_threshold = blur_threshold
        self._clock = clock

    def scan(self) -> ScanSummary:
        summary = ScanSummary()
        self._root.mkdir(parents=True, exist_ok=True)
        folders = sorted(
            d for d in self._root.iterdir() if d.is_dir() and not d.name.startswith((".", "_"))
        )
        current_names = {d.name for d in folders}

        with self._sessions.begin() as session:
            for folder in folders:
                self._scan_folder(session, folder, current_names, summary)

            for product in session.scalars(select(Product)):
                if product.folder_path not in current_names and product.status != ProductStatus.FOLDER_MISSING:
                    product.status = ProductStatus.FOLDER_MISSING
                    summary.missing.append(product.folder_path)

        log.info(
            "scan_done",
            extra={k: len(v) for k, v in vars(summary).items()},
        )
        return summary

    # ------------------------------------------------------------------
    def _scan_folder(self, session: Session, folder: Path, current_names: set[str], summary: ScanSummary) -> None:
        name = folder.name
        files = sorted(
            f for f in folder.iterdir()
            if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in IMAGE_EXTENSIONS
        )
        notes_path = folder / NOTES_FILENAME
        tracked = files + ([notes_path] if notes_path.exists() else [])

        now = self._clock()
        if any(now - f.stat().st_mtime < self._settle for f in tracked):
            summary.settling.append(name)
            return

        stat_signature = _sha("|".join(f"{f.name}:{f.stat().st_size}:{f.stat().st_mtime_ns}" for f in tracked))
        product = session.scalars(select(Product).where(Product.folder_path == name)).first()
        if product is not None and product.stat_signature == stat_signature:
            summary.unchanged.append(name)
            return

        try:
            notes = read_notes(folder)
        except NotesError as exc:
            notes, notes_error = {}, str(exc)
        else:
            notes_error = None

        reports = self._inspect(files)
        # images_signature (solo fotos usables) sirve para detectar duplicados y carpetas renombradas;
        # fingerprint (todas las fotos + info.txt) decide si hay que volver a analizar.
        usable_hashes = sorted({r.sha256 for r in reports if r.usable})
        images_signature = _sha("\n".join(usable_hashes)) if usable_hashes else ""
        all_hashes = "\n".join(sorted(f"{r.filename}:{r.sha256}" for r in reports))
        fingerprint = _sha(all_hashes + "\n" + (notes_error or notes.get("raw", "")))

        if product is not None and product.fingerprint == fingerprint:
            product.stat_signature = stat_signature  # p. ej. se tocó la fecha de un archivo
            summary.unchanged.append(name)
            return

        if product is None:
            product = self._find_moved(session, images_signature, current_names)
            if product is not None:
                summary.moved.append((product.folder_path, name))
                product.folder_path = name
                product.stat_signature = stat_signature
                if product.status == ProductStatus.FOLDER_MISSING:
                    product.status = ProductStatus.PENDING_ANALYSIS
                if product.fingerprint == fingerprint:
                    return
            else:
                product = Product(folder_path=name)
                session.add(product)
                summary.new.append(name)
        else:
            summary.changed.append(name)

        product.stat_signature = stat_signature
        product.fingerprint = fingerprint
        product.images_signature = images_signature
        product.seller_notes = notes
        product.review_reasons = []
        product.last_error = None
        product.duplicate_of_id = None
        for r in reports:
            if r.dhash and session.get(ImageFingerprint, r.sha256) is None:
                session.add(ImageFingerprint(sha256=r.sha256, dhash=r.dhash))
        product.images = [
            ProductImage(
                filename=r.filename,
                sha256=r.sha256,
                size_bytes=r.size_bytes,
                width=r.width,
                height=r.height,
                format=r.format,
                sharpness=r.sharpness,
                issues=r.issues,
                usable=r.usable,
            )
            for r in reports
        ]

        if notes_error:
            product.status = ProductStatus.ANALYSIS_ERROR
            product.last_error = notes_error
            summary.errors.append((name, notes_error))
            return
        if not any(r.usable for r in reports):
            product.status = ProductStatus.NO_IMAGES
            return

        original = self._find_duplicate(session, product, images_signature)
        if original is not None:
            product.status = ProductStatus.DUPLICATE
            product.duplicate_of_id = original.id
            summary.duplicates.append((name, original.folder_path))
            return

        product.status = ProductStatus.PENDING_ANALYSIS

    def _inspect(self, files: list[Path]) -> list[ImageReport]:
        reports: list[ImageReport] = []
        seen: set[str] = set()
        for f in files:
            report = inspect_image(f, self._blur_threshold)
            if report.sha256 in seen:
                report.issues.append(ISSUE_DUPLICATE)
            seen.add(report.sha256)
            reports.append(report)
        return reports

    @staticmethod
    def _find_moved(session: Session, images_signature: str, current_names: set[str]) -> Product | None:
        """Producto con las mismas fotos cuya carpeta ya no existe: la carpeta se renombró."""
        if not images_signature:
            return None
        for candidate in session.scalars(select(Product).where(Product.images_signature == images_signature)):
            if candidate.folder_path not in current_names:
                return candidate
        return None

    @staticmethod
    def _find_duplicate(session: Session, product: Product, images_signature: str) -> Product | None:
        session.flush()
        return session.scalars(
            select(Product)
            .where(Product.images_signature == images_signature)
            .where(Product.id != product.id)
            .where(Product.status != ProductStatus.DUPLICATE)
            .order_by(Product.id)
        ).first()
