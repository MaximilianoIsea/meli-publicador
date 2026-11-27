"""Análisis de productos pendientes: fotos → Vision Agent → política de estado → base."""

import logging
from dataclasses import dataclass
from pathlib import Path

from PIL import UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.condition import ConditionPolicy, identification_review_reasons, overall_confidence
from meli.agents.schemas import load_vision_result
from meli.agents.claude import AgentError, AgentOutcome
from meli.agents.vision import VisionAgent
from meli.db.models import Product, ProductStatus, VisionAnalysis
from meli.ingest.images import PreparedImage, prepare_for_vision

log = logging.getLogger(__name__)


@dataclass
class AnalysisReport:
    product_id: int
    folder: str
    status: str
    message: str = ""


class ProductAnalyzer:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        products_dir: Path,
        agent: VisionAgent,
        policy: ConditionPolicy,
        *,
        max_images: int,
        min_attribute_confidence: float,
    ):
        self._sessions = sessions
        self._root = products_dir
        self._agent = agent
        self._policy = policy
        self._max_images = max_images
        self._min_confidence = min_attribute_confidence

    def pending_ids(self, retry_errors: bool = False) -> list[int]:
        statuses = [ProductStatus.PENDING_ANALYSIS]
        if retry_errors:
            statuses.append(ProductStatus.ANALYSIS_ERROR)
        with self._sessions() as session:
            return list(session.scalars(select(Product.id).where(Product.status.in_(statuses)).order_by(Product.id)))

    def analyze(self, product_id: int) -> AnalysisReport:
        with self._sessions() as session:
            product = session.get(Product, product_id)
            if product is None:
                raise ValueError(f"No existe el producto {product_id}")
            folder = product.folder_path
            fingerprint = product.fingerprint
            notes = product.seller_notes or {}
            notes_hash = product.notes_hash
            # Primero las fotos sin advertencias; después el resto de las usables
            candidates = sorted((img for img in product.images if img.usable), key=lambda i: (bool(i.issues), i.filename))
            filenames = [img.filename for img in candidates[: self._max_images]]

        try:
            images = self._load_images(folder, filenames)
            # La llamada al modelo se hace fuera de la transacción: puede tardar
            outcome = self._agent.analyze(images, notes.get("agent_text", notes.get("raw")))
        except AgentError as exc:
            return self._save_error(product_id, fingerprint, str(exc))

        return self._save_result(product_id, fingerprint, notes.get("condition"), outcome, notes_hash)

    def _load_images(self, folder: str, filenames: list[str]) -> list[PreparedImage]:
        images = []
        for name in filenames:
            path = self._root / folder / name
            if not path.exists():
                raise AgentError(f"Falta la foto {name}: la carpeta cambió. Corré ./meli scan de nuevo.")
            try:
                images.append(prepare_for_vision(path))
            except (UnidentifiedImageError, OSError, ValueError) as exc:
                # La foto cambió o se dañó después del escaneo: error de este producto, no del lote
                raise AgentError(f"No se pudo abrir la foto {name}: reemplazala o borrala y corré ./meli scan.") from exc
        return images

    def _save_error(self, product_id: int, fingerprint: str, message: str) -> AnalysisReport:
        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            if product.fingerprint == fingerprint:
                product.status = ProductStatus.ANALYSIS_ERROR
                product.last_error = message
            log.warning("vision_analysis_failed", extra={"product_id": product_id, "error": message})
            return AnalysisReport(product_id, product.folder_path, product.status, message)

    def _save_result(
        self, product_id: int, fingerprint: str, declared: str | None, outcome: AgentOutcome, notes_hash: str | None = None
    ) -> AnalysisReport:
        result = outcome.result
        decision = self._policy.decide(result.condition, declared)
        reasons = identification_review_reasons(result, self._min_confidence) + decision.review_reasons

        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            session.add(
                VisionAnalysis(
                    product_id=product_id,
                    fingerprint=fingerprint,
                    model=outcome.model,
                    result=result.model_dump(),
                    condition_decision=decision.to_dict(),
                    input_tokens=outcome.input_tokens,
                    output_tokens=outcome.output_tokens,
                    request_id=outcome.request_id,
                    notes_hash=notes_hash,
                )
            )
            if product.fingerprint != fingerprint:
                # Se agregaron o cambiaron fotos mientras se analizaba: queda pendiente con las nuevas
                return AnalysisReport(product_id, product.folder_path, product.status, "La carpeta cambió durante el análisis.")

            product.detected_product = result.product_type.value
            product.brand = result.brand.value
            product.model = result.model.value
            product.variant = result.variant.value
            product.condition = decision.condition
            product.condition_source = decision.source
            product.cosmetic_grade = decision.cosmetic_grade
            product.confidence = overall_confidence(result)
            product.review_reasons = reasons
            product.last_error = None
            product.status = ProductStatus.NEEDS_REVIEW if reasons else ProductStatus.ANALYZED
            return AnalysisReport(product_id, product.folder_path, product.status)


    # --- cambios de info.txt sin volver a analizar las fotos ------------------
    def notes_changed_ids(self) -> list[int]:
        """Productos ya analizados (fotos actuales) cuyo info.txt cambió después del análisis."""
        with self._sessions() as session:
            result = []
            for p in session.scalars(select(Product).where(Product.status.not_in(_NOT_REFRESHABLE))):
                current = [a for a in p.analyses if a.fingerprint == p.fingerprint]
                if current and current[-1].notes_hash != p.notes_hash:
                    result.append(p.id)
            return result

    def refresh_from_notes(self, product_id: int) -> AnalysisReport:
        """Recalcula estado y motivos de revisión con lo declarado en info.txt. Código, sin IA."""
        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            analysis = [a for a in product.analyses if a.fingerprint == product.fingerprint][-1]
            result = load_vision_result(analysis.result)
            decision = self._policy.decide(result.condition, (product.seller_notes or {}).get("condition"))
            analysis.condition_decision = decision.to_dict()
            analysis.notes_hash = product.notes_hash
            product.condition = decision.condition
            product.condition_source = decision.source
            product.cosmetic_grade = decision.cosmetic_grade
            product.review_reasons = identification_review_reasons(result, self._min_confidence) + decision.review_reasons
            product.status = ProductStatus.NEEDS_REVIEW if product.review_reasons else ProductStatus.ANALYZED
            return AnalysisReport(product_id, product.folder_path, product.status)


_NOT_REFRESHABLE = (
    ProductStatus.PENDING_ANALYSIS, ProductStatus.DUPLICATE, ProductStatus.FOLDER_MISSING, ProductStatus.NO_IMAGES,
    ProductStatus.PUBLISHED,  # los cambios de una publicación activa son de la Fase 6 (monitoreo)
)
