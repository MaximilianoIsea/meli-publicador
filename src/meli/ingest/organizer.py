"""Ordena fotos sueltas en una subcarpeta por producto.

Fotos "sueltas" son las que están directamente en `productos/` (o en la carpeta que se
indique, si mezcla varios productos). El Grouping Agent decide qué fotos van juntas; el
nombre de cada carpeta lo arma código determinístico (corto y sin caracteres raros).

Primero se arma un plan (`plan`) y recién después de confirmarlo se mueven los archivos
(`apply`). Las fotos dudosas van a `_revisar/` en lugar de adivinar. Cada movimiento queda
registrado en `_historial_organizar.txt`.
"""

import logging
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PIL import UnidentifiedImageError

from meli.agents.claude import AgentError
from meli.agents.grouping import ExistingProduct, GroupingAgent
from meli.ingest.images import IMAGE_EXTENSIONS, prepare_for_vision
from meli.ingest.naming import folder_name
from meli.ingest.notes import NOTES_FILENAME

log = logging.getLogger(__name__)

REVIEW_FOLDER = "_revisar"
HISTORY_FILE = "_historial_organizar.txt"
GROUPING_IMAGE_SIDE = 1024  # alcanza para reconocer productos y permite mandar muchas fotos juntas


@dataclass
class PlannedGroup:
    folder: str
    files: list[Path]
    description: str
    quantity: int
    confidence: float
    reasoning: str
    existing_product_id: int | None = None  # fotos nuevas de un producto ya registrado


@dataclass
class OrganizePlan:
    source: Path
    groups: list[PlannedGroup] = field(default_factory=list)
    to_review: list[tuple[Path, str]] = field(default_factory=list)
    settling: list[Path] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.groups and not self.to_review


@dataclass
class Move:
    source: Path
    destination: Path


class PhotoOrganizer:
    def __init__(
        self,
        products_dir: Path,
        agent: GroupingAgent,
        *,
        settle_seconds: float,
        max_images: int,
        min_confidence: float,
        name_max_length: int,
        clock: Callable[[], float] = time.time,
    ):
        self._root = products_dir
        self._agent = agent
        self._settle = settle_seconds
        self._max_images = max_images
        self._min_confidence = min_confidence
        self._name_max_length = name_max_length
        self._clock = clock

    def loose_photos(self, source: Path | None = None) -> tuple[list[Path], list[Path]]:
        """Devuelve (listas, todavía copiándose)."""
        folder = source or self._root
        if not folder.is_dir():
            return [], []
        photos = sorted(
            f for f in folder.iterdir()
            if f.is_file() and not f.name.startswith(".") and f.suffix.lower() in IMAGE_EXTENSIONS
        )
        now = self._clock()
        ready = [f for f in photos if now - f.stat().st_mtime >= self._settle]
        settling = [f for f in photos if now - f.stat().st_mtime < self._settle]
        return ready, settling

    def plan(self, source: Path | None = None, existing: list[ExistingProduct] = ()) -> OrganizePlan:
        folder = source or self._root
        ready, settling = self.loose_photos(folder)
        plan = OrganizePlan(source=folder, settling=settling)
        if not ready:
            return plan
        if len(ready) > self._max_images:
            raise AgentError(
                f"Hay {len(ready)} fotos sueltas y el máximo por vez es {self._max_images}. "
                "Mové algunas a otra carpeta temporal y ordenalas en tandas."
            )

        readable, images = [], []
        for path in ready:
            try:
                images.append(prepare_for_vision(path, max_side=GROUPING_IMAGE_SIDE))
                readable.append(path)
            except (UnidentifiedImageError, OSError, ValueError):
                plan.to_review.append((path, "No se pudo abrir el archivo."))
        if not readable:
            return plan

        result = self._agent.group(images, existing).result
        existing_folders = {p.product_id: p.folder for p in existing}
        # En minúsculas: el disco de macOS (APFS) no distingue mayúsculas, así que "Sony_X" y
        # "sony_x" son la misma carpeta y no se pueden usar los dos nombres
        taken = {d.name.lower() for d in self._root.iterdir() if d.is_dir()} if self._root.exists() else set()
        for group in result.groups:
            files = [readable[i - 1] for i in group.image_indices]
            if group.confidence < self._min_confidence:
                reason = f"Agrupación dudosa ({group.confidence:.0%}): {group.reasoning}"
                plan.to_review.extend((f, reason) for f in files)
                continue
            if group.existing_product_id in existing_folders:
                plan.groups.append(PlannedGroup(
                    existing_folders[group.existing_product_id], files, group.description, 1,
                    group.confidence, group.reasoning, group.existing_product_id,
                ))
                continue
            name = folder_name(group.brand, group.model, group.product_type, taken, self._name_max_length)
            taken.add(name)
            plan.groups.append(
                PlannedGroup(name, files, group.description, group.quantity, group.confidence, group.reasoning)
            )
        plan.to_review.extend((readable[u.image_index - 1], u.reason) for u in result.unassigned)
        return plan

    def apply(self, plan: OrganizePlan) -> list[Move]:
        moves: list[Move] = []
        for group in plan.groups:
            destination = self._root / group.folder
            destination.mkdir(parents=True, exist_ok=True)
            moves += [self._move(f, destination) for f in group.files]
            notes = destination / NOTES_FILENAME
            if group.existing_product_id is None and group.quantity > 1 and not notes.exists():
                notes.write_text(f"cantidad: {group.quantity}\n", encoding="utf-8")

        if plan.to_review:
            review = self._root / REVIEW_FOLDER
            review.mkdir(parents=True, exist_ok=True)
            moves += [self._move(f, review) for f, _ in plan.to_review]

        # Si se ordenó una subcarpeta que quedó vacía, se elimina
        if plan.source != self._root and plan.source.is_dir() and not any(plan.source.iterdir()):
            plan.source.rmdir()

        self._record(moves)
        log.info("photos_organized", extra={"groups": len(plan.groups), "moved": len(moves)})
        return moves

    @staticmethod
    def _move(path: Path, destination: Path) -> Move:
        target = destination / path.name
        n = 2
        while target.exists():  # nunca pisar una foto existente
            target = destination / f"{path.stem}_{n}{path.suffix}"
            n += 1
        shutil.move(str(path), target)
        return Move(path, target)

    def _record(self, moves: list[Move]) -> None:
        if not moves:
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines = [f"{stamp}  {m.source.relative_to(self._root)} -> {m.destination.relative_to(self._root)}" for m in moves]
        with open(self._root / HISTORY_FILE, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def plan_to_dict(plan: OrganizePlan, root: Path) -> dict:
    """Para guardar el plan y aplicarlo después de que el vendedor lo apruebe (web)."""
    def rel(path: Path) -> str:
        return str(path.relative_to(root))

    return {
        "source": rel(plan.source) if plan.source != root else "",
        "groups": [{"folder": g.folder, "files": [rel(f) for f in g.files], "description": g.description,
                    "quantity": g.quantity, "confidence": g.confidence, "reasoning": g.reasoning,
                    "existing_product_id": g.existing_product_id} for g in plan.groups],
        "to_review": [[rel(f), reason] for f, reason in plan.to_review],
    }


def plan_from_dict(data: dict, root: Path) -> OrganizePlan:
    """Reconstruye el plan aprobado. Solo rutas dentro de la carpeta de productos y que sigan existiendo."""
    base = root.resolve()

    def safe(rel: str) -> Path | None:
        path = (base / rel).resolve()
        # Se valida con la ruta absoluta, pero se devuelve con la misma forma que la carpeta configurada
        # (puede ser relativa, como "productos"): el historial de movimientos la necesita así
        return root / path.relative_to(base) if base in path.parents and path.is_file() else None

    def safe_folder(name: str) -> str | None:
        target = (base / name).resolve()
        return name if target.parent == base and not name.startswith((".", "_")) else None

    groups = []
    for g in data.get("groups", []):
        files = [p for p in (safe(f) for f in g["files"]) if p]
        folder = safe_folder(g["folder"])
        if files and folder:
            groups.append(PlannedGroup(folder, files, g["description"], g["quantity"], g["confidence"], g["reasoning"],
                                       g.get("existing_product_id")))
    to_review = [(p, reason) for p, reason in ((safe(f), r) for f, r in data.get("to_review", [])) if p]
    source = (base / data["source"]).resolve() if data.get("source") else base
    source = root / source.relative_to(base) if base in source.parents else root
    return OrganizePlan(source, groups, to_review)
