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

from PIL import Image, ImageOps

from meli.db.models import ImageFingerprint, Product, ProductImage, ProductStatus
from meli.ingest.barcodes import read_gtin
from meli.ingest.images import IMAGE_EXTENSIONS, ISSUE_DUPLICATE, ImageReport, inspect_image
from meli.ingest.notes import NOTES_FILENAME, NotesError, notes_key, pricing_inputs, read_notes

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
    repriced: list[str] = field(default_factory=list)  # solo cambió costo o peso
    notes_updated: list[str] = field(default_factory=list)  # cambió info.txt: se recalcula sin analizar fotos


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def restored_status(product: Product) -> str:
    """Estado que corresponde según lo ya hecho para la versión actual del producto.

    Sirve cuando una carpeta vuelve a aparecer o un duplicado pasa a ser el original: se
    recupera el avance sin repetir análisis pagos.
    """
    fp = product.fingerprint
    if any(r.fingerprint == fp for r in product.price_recommendations):
        done = ProductStatus.PRICED
    elif any(i.fingerprint == fp for i in product.identifications):
        done = ProductStatus.IDENTIFIED
    elif any(a.fingerprint == fp for a in product.analyses):
        done = ProductStatus.ANALYZED
    elif product.images and not any(img.usable for img in product.images):
        return ProductStatus.NO_IMAGES
    else:
        return ProductStatus.PENDING_ANALYSIS
    return ProductStatus.NEEDS_REVIEW if product.review_reasons else done


def _same_photos(product: Product, reports: list[ImageReport]) -> bool:
    current = sorted((r.filename, r.sha256) for r in reports)
    return bool(current) and current == sorted((i.filename, i.sha256) for i in product.images)


def _migrate_fingerprint(product: Product, fingerprint: str) -> None:
    """Pasa a la huella actual (solo fotos) lo hecho con la huella vieja: no se vuelve a pagar el análisis."""
    old = product.fingerprint
    for row in [*product.analyses, *product.identifications, *product.price_recommendations]:
        if row.fingerprint == old:
            row.fingerprint = fingerprint
    product.fingerprint = fingerprint
    log.info("fingerprint_migrated", extra={"product_id": product.id})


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
                # Cada carpeta en su propio savepoint: un archivo que desaparece o no se puede
                # leer en una carpeta no descarta lo escaneado en las demás
                try:
                    with session.begin_nested():
                        self._scan_folder(session, folder, current_names, summary)
                except OSError as exc:
                    message = f"No se pudo leer la carpeta: {exc.strerror or exc}. Se reintenta en el próximo escaneo."
                    summary.errors.append((folder.name, message))
                    log.warning("scan_folder_failed", extra={"folder": folder.name, "error": type(exc).__name__})

            for product in session.scalars(select(Product)):
                if product.folder_path not in current_names and product.status != ProductStatus.FOLDER_MISSING:
                    product.status = ProductStatus.FOLDER_MISSING
                    summary.missing.append(product.folder_path)
            self._promote_orphan_duplicates(session)
            self._read_missing_barcodes(session)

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
        if product is not None and product.status == ProductStatus.FOLDER_MISSING:
            product.status = restored_status(product)  # la carpeta volvió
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
        # fingerprint (solo las fotos) decide si hay que volver a analizar con IA. Los cambios de
        # info.txt se resuelven sin IA: recálculo del estado, identificación y precio.
        usable_hashes = sorted({r.sha256 for r in reports if r.usable})
        images_signature = _sha("\n".join(usable_hashes)) if usable_hashes else ""
        fingerprint = _sha("\n".join(sorted(f"{r.filename}:{r.sha256}" for r in reports)))
        new_notes_hash = _sha("error:" + notes_error) if notes_error else notes_key(notes)

        if product is not None and product.fingerprint != fingerprint and _same_photos(product, reports):
            _migrate_fingerprint(product, fingerprint)  # huella de antes de 2026-11-13 (fotos + info.txt)
        if product is not None and product.fingerprint == fingerprint:
            product.stat_signature = stat_signature  # p. ej. se tocó la fecha de un archivo
            if notes_error:
                if product.notes_hash != new_notes_hash:
                    product.notes_hash = new_notes_hash
                    product.status = ProductStatus.ANALYSIS_ERROR
                    product.last_error = notes_error
                    summary.errors.append((name, notes_error))
                else:
                    summary.unchanged.append(name)
                return
            if product.status == ProductStatus.ANALYSIS_ERROR and NOTES_FILENAME in (product.last_error or ""):
                product.last_error = None  # se corrigió el info.txt
                product.status = restored_status(product)
            if new_notes_hash != product.notes_hash:
                product.seller_notes = notes
                product.notes_hash = new_notes_hash
                summary.notes_updated.append(name)
            elif pricing_inputs(notes) != pricing_inputs(product.seller_notes or {}):
                product.seller_notes = notes  # costo o peso: se recalcula el precio, sin volver a analizar
                summary.repriced.append(name)
            else:
                summary.unchanged.append(name)
            return

        if product is None:
            product = self._find_moved(session, images_signature, current_names)
            if product is not None:
                summary.moved.append((product.folder_path, name))
                product.folder_path = name
                product.stat_signature = stat_signature
                if product.status == ProductStatus.FOLDER_MISSING:
                    product.status = restored_status(product)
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
        product.notes_hash = new_notes_hash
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
                barcode=r.barcode or "",  # "" = ya se buscó y no había código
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

    def _read_missing_barcodes(self, session: Session) -> None:
        """Fotos escaneadas antes de la lectura local de códigos: se leen una sola vez (gratis)."""
        for img in session.scalars(select(ProductImage).where(ProductImage.barcode.is_(None), ProductImage.usable.is_(True))):
            path = self._root / img.product.folder_path / img.filename
            try:
                with Image.open(path) as opened:
                    img.barcode = read_gtin(ImageOps.exif_transpose(opened)) or ""
            except (OSError, ValueError):
                img.barcode = ""

    @staticmethod
    def _promote_orphan_duplicates(session: Session) -> None:
        """Un duplicado cuyo original ya no existe pasa a ser el producto principal."""
        duplicates = session.scalars(select(Product).where(Product.status == ProductStatus.DUPLICATE))
        for dup in duplicates:
            original = session.get(Product, dup.duplicate_of_id) if dup.duplicate_of_id else None
            if original is not None and original.status != ProductStatus.FOLDER_MISSING:
                continue
            other = session.scalars(
                select(Product)
                .where(Product.images_signature == dup.images_signature, Product.id != dup.id)
                .where(Product.status.not_in([ProductStatus.DUPLICATE, ProductStatus.FOLDER_MISSING]))
            ).first()
            if other is not None:
                dup.duplicate_of_id = other.id
            else:
                dup.duplicate_of_id = None
                dup.status = restored_status(dup)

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
