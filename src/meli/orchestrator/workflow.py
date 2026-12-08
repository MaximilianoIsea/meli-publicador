"""Arreglos con un clic (Fase 5): la misma lógica para la terminal y la web.

Cada arreglo escribe la respuesta en info.txt (la fuente de verdad del vendedor) y recalcula lo
que corresponde sin IA: estado, identificación (gratis), precio (reusa la investigación vigente)
y borrador. Si el precio necesitara una investigación nueva, no se paga sola: se informa el
costo estimado y hace falta confirmarla (`allow_research=True`).
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from meli.db.models import Product
from meli.errors import MeliAPIError
from meli.ingest.notes import update_notes_file
from meli.ingest.scanner import FolderScanner
from meli.orchestrator.analysis import ProductAnalyzer
from meli.orchestrator.identification import ProductIdentifier
from meli.orchestrator.listing import ListingService
from meli.orchestrator.pricing import ProductPricer
from meli.orchestrator.questions import QuestionPlanner

CONDITION_WORDS = {"new": "nuevo", "used": "usado", "refurbished": "reacondicionado", "open_box": "caja abierta"}


@dataclass
class ReflowReport:
    product_id: int
    steps: list[str] = field(default_factory=list)
    needs_research: bool = False
    research_cost: float = 0.0
    listing_id: int | None = None
    ready: bool = False
    needs_texts: bool = False  # hay que redactar de nuevo (IA): la web lo ofrece con su costo


class Workflow:
    def __init__(self, sessions: sessionmaker[Session], products_dir: Path, *, scanner: FolderScanner,
                 refresher: ProductAnalyzer, identifier: ProductIdentifier, pricer: ProductPricer | None,
                 listings: ListingService):
        self._sessions = sessions
        self._root = products_dir
        self._scanner = scanner
        self._refresher = refresher
        self._identifier = identifier
        self._pricer = pricer
        self._listings = listings

    # --- arreglos ----------------------------------------------------------
    def set_condition(self, product_id: int, condition: str) -> None:
        self._write(product_id, {"estado": CONDITION_WORDS[condition]})

    def set_barcode(self, product_id: int, value: str) -> None:
        self._write(product_id, {"código de barras": value.strip()})

    def choose_catalog(self, product_id: int, catalog_product_id: str | None) -> None:
        self._write(product_id, {"catalogo": catalog_product_id or "ninguno"})

    def category_options(self, product_id: int, query: str | None = None) -> list[dict]:
        return self._identifier.category_options(product_id, query)

    def set_category(self, product_id: int, category_id: str | None) -> ReflowReport:
        """Fija la categoría de ML (None = volver a la sugerida). Gratis: reidentifica y recalcula el precio
        reusando la investigación vigente (cambian la comisión y los atributos que pide la categoría)."""
        category_id = (category_id or "").strip().upper() or None
        if category_id:
            if not re.fullmatch(r"[A-Z]{3}\d+", category_id):
                raise ValueError("La categoría tiene que ser un código como MLA1234.")
            try:
                self._identifier.category_label(category_id)
            except MeliAPIError as exc:
                raise ValueError(f"Mercado Libre no reconoce la categoría {category_id}.") from exc
        with self._sessions.begin() as session:
            session.get(Product, product_id).category_override = category_id
        self._identifier.identify(product_id)
        report = self.reflow(product_id)
        report.steps.insert(0, "Categoría cambiada: identificación actualizada en Mercado Libre (gratis).")
        return report

    def set_answer(self, product_id: int, key: str, value: str) -> None:
        self._write(product_id, {key: value.strip()})

    # --- recalcular --------------------------------------------------------
    def reflow(self, product_id: int, allow_research: bool = False, allow_texts: bool = False) -> ReflowReport:
        report = ReflowReport(product_id)
        self._scanner.scan()  # toma el info.txt nuevo (sin IA: la huella es de las fotos)
        if product_id in self._refresher.notes_changed_ids():
            self._refresher.refresh_from_notes(product_id)
            report.steps.append("Estado recalculado con tu respuesta (sin IA).")
        if product_id in self._identifier.pending_ids():
            self._identifier.identify(product_id)
            report.steps.append("Identificación en Mercado Libre actualizada (gratis).")
        QuestionPlanner(self._sessions, self._root).update()
        if self._pricer is not None and product_id in self._pricer.pending_ids():
            if self._pricer.needs_research(product_id) and not allow_research:
                report.needs_research = True
                report.research_cost = self._pricer.estimated_research_cost()
                report.steps.append(f"El precio necesita una investigación nueva (≈ US$ {report.research_cost:.2f}).")
                return report
            self._pricer.price(product_id)
            report.steps.append("Precio recalculado.")
        if self._pricer is not None and product_id in self._pricer.pending_ids():
            return report  # sin precio todavía (por ejemplo, falta información): no hay publicación que armar
        prepared = self._listings.prepare(product_id, allow_ai=allow_texts)
        report.listing_id, report.ready, report.needs_texts = prepared.listing_id, prepared.ready, prepared.needs_ai
        if prepared.message:
            report.steps.append(prepared.message)
        else:
            report.steps.append("Publicación armada y validada de nuevo" + (" (con IA)." if prepared.ai_used else " (sin IA)."))
        return report

    def _write(self, product_id: int, values: dict[str, str]) -> None:
        with self._sessions() as session:
            folder = self._root / session.get(Product, product_id).folder_path
        update_notes_file(folder, values)
