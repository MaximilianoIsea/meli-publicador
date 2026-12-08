"""Fase 3: confirmar contra Mercado Libre lo que detectó el Vision Agent.

1. Predice la categoría con el predictor oficial.
2. Busca el producto en el catálogo (primero por código de barras, después por texto) y lo
   compara con las fotos (`catalog.matcher`).
3. Lee los requisitos de la categoría: estados admitidos, atributos obligatorios y
   condicionales, y si exige publicar en catálogo.
4. Une los atributos con su origen (catálogo, fotos, estado) y lista los obligatorios que faltan.
"""

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.condition import CONDITION_LABELS, identification_review_reasons
from meli.agents.schemas import Detected, VisionResult, load_vision_result
from meli.catalog.client import CatalogClient
from meli.catalog.matcher import EXACT, NOT_APPLICABLE, CandidateEvaluation, MatchResult, match
from meli.catalog.requirements import build_requirements
from meli.db.models import CatalogIdentification, Product, ProductStatus, VisionAnalysis
from meli.db.session import as_utc
from meli.errors import MeliAPIError
from meli.orchestrator.questions import local_barcode, normalize_key, with_declared
from meli.orchestrator.related import find_related, related_review_reasons

log = logging.getLogger(__name__)

# Datos de las fotos -> atributo de Mercado Libre (solo correspondencias inequívocas)
VISION_TO_MELI = {"brand": "BRAND", "model": "MODEL", "color": "COLOR", "barcode": "GTIN", "model_number": "ALPHANUMERIC_MODEL"}
VARIANT_FIELDS = ("variant", "version", "capacity", "size", "color")
CONDITION_TO_ITEM_CONDITION = {"new": "Nuevo", "open_box": "Caja abierta", "used": "Usado", "refurbished": "Reacondicionado"}


@dataclass
class IdentificationReport:
    product_id: int
    folder: str
    status: str
    message: str = ""


def seen_attributes(result: VisionResult) -> dict[str, str | None]:
    fields = ("brand", "model", "model_number", "series_number", "license", "color", "capacity", "size",
              "version", "variant", "barcode")
    return {f: getattr(result, f).value for f in fields}


def category_query(result: VisionResult) -> str:
    """Corta: el predictor de categorías se confunde con descripciones largas."""
    parts = [result.product_type.value, result.brand.value, result.license.value, result.model.value]
    return " ".join(dict.fromkeys(p for p in parts if p))


def catalog_query(result: VisionResult) -> str:
    # La doc recomienda mandar todos los detalles de la ficha en q para afinar la búsqueda
    parts = [result.brand.value, result.license.value, result.model.value, result.series_number.value,
             *(getattr(result, f).value for f in VARIANT_FIELDS)]
    return " ".join(dict.fromkeys(p for p in parts if p))


# Atributos propios de cada publicación, que no se copian de otro vendedor
_SELLER_SPECIFIC = {"ITEM_CONDITION", "SELLER_SKU", "IS_KIT", "IS_FLAMMABLE", "EMPTY_GTIN_REASON"}
MAX_TOP_VALUES_PER_PRODUCT = 6


class ProductIdentifier:
    def __init__(self, sessions: sessionmaker[Session], catalog: CatalogClient, *, min_attribute_confidence: float):
        self._sessions = sessions
        self._catalog = catalog
        self._min_confidence = min_attribute_confidence

    def pending_ids(self) -> list[int]:
        """Productos analizados cuya versión actual (fingerprint) todavía no se identificó."""
        with self._sessions() as session:
            products = session.scalars(
                select(Product)
                .where(Product.status.in_([ProductStatus.ANALYZED, ProductStatus.NEEDS_REVIEW, ProductStatus.MISSING_INFO]))
                .order_by(Product.id)
            )
            pending = []
            for p in products:
                analyses = [a for a in p.analyses if a.fingerprint == p.fingerprint]
                current = [i for i in p.identifications if i.fingerprint == p.fingerprint]
                if not analyses:
                    continue
                # También si cambió info.txt (estados admitidos, atributos) o si hubo un análisis más
                # nuevo de las mismas fotos (por ejemplo, con un prompt mejorado)
                if (not current or current[-1].notes_hash != p.notes_hash
                        or as_utc(current[-1].created_at) < as_utc(analyses[-1].created_at)):
                    pending.append(p.id)
            return pending

    def identify(self, product_id: int) -> IdentificationReport:
        with self._sessions() as session:
            product = session.get(Product, product_id)
            analysis = session.scalars(
                select(VisionAnalysis)
                .where(VisionAnalysis.product_id == product_id, VisionAnalysis.fingerprint == product.fingerprint)
                .order_by(VisionAnalysis.id.desc())
            ).first()
            if analysis is None:
                return IdentificationReport(product_id, product.folder_path, product.status, "Primero hay que analizar las fotos.")
            result = load_vision_result(analysis.result)
            vision_reasons = identification_review_reasons(result, self._min_confidence) + list(
                analysis.condition_decision.get("review_reasons", [])
            )
            fingerprint, condition, folder = product.fingerprint, product.condition, product.folder_path
            notes_hash = product.notes_hash
            declared = (product.seller_notes or {}).get("extra") or {}
            override = product.category_override
            # Marca y número de colección declarados (preguntas) se usan para buscar en el catálogo
            result = with_declared(result, product.seller_notes or {}, local_barcode(product))

        try:
            data = self._lookup(result, condition, declared, override)
        except MeliAPIError as exc:
            message = f"Error consultando Mercado Libre ({exc.status_code}): {exc.message or exc.error}"
            with self._sessions.begin() as session:
                session.get(Product, product_id).last_error = message
            log.warning("identification_failed", extra={"product_id": product_id, "status": exc.status_code})
            return IdentificationReport(product_id, folder, ProductStatus.NEEDS_REVIEW, message)

        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            ident = CatalogIdentification(product_id=product_id, fingerprint=fingerprint, notes_hash=notes_hash, **data)
            session.add(ident)
            if product.fingerprint != fingerprint:
                return IdentificationReport(product_id, folder, product.status, "La carpeta cambió durante la identificación.")
            ident.review_reasons = data["review_reasons"] + related_review_reasons(find_related(session, product, ident))
            product.review_reasons = vision_reasons + ident.review_reasons
            product.last_error = None
            product.status = ProductStatus.NEEDS_REVIEW if product.review_reasons else ProductStatus.IDENTIFIED
            return IdentificationReport(product_id, folder, product.status)

    # ------------------------------------------------------------------
    def _lookup(self, result: VisionResult, condition: str | None, declared: dict | None = None,
                category_override: str | None = None) -> dict:
        reasons: list[str] = []
        seen = seen_attributes(result)

        predictions = self._catalog.predict_category(category_query(result)) if category_query(result) else []
        top = predictions[0] if predictions else None
        if category_override:
            # El vendedor eligió la categoría: manda sobre el predictor
            chosen = next((p for p in predictions if p.get("category_id") == category_override), None)
            top = chosen or {"category_id": category_override, "domain_id": None}

        candidates, by_gtin = [], False
        by_name = {normalize_key(k): v for k, v in (declared or {}).items()}
        confirmed = (by_name.get("catalogo") or "").strip()
        if result.unbranded:
            # Artículo sin marca (mueble artesanal, genérico): no existe en el catálogo
            found = MatchResult(NOT_APPLICABLE, None, [], [])
        elif confirmed and normalize_key(confirmed) != "ninguno":
            # El vendedor eligió el producto del catálogo entre los candidatos (./meli completar)
            product = self._safe(self._catalog.product, confirmed) or {"id": confirmed, "name": confirmed}
            candidates = [product]
            best = CandidateEvaluation(
                product_id=confirmed, name=product.get("name", confirmed), domain_id=product.get("domain_id"),
                listing_strategy=(product.get("settings") or {}).get("listing_strategy"), matched=["confirmado por vos"],
            )
            found = MatchResult(EXACT, best, [best], [])
        elif seen["barcode"]:
            candidates = self._catalog.search_by_identifier(seen["barcode"])
            by_gtin = bool(candidates)
        query = catalog_query(result)
        if not result.unbranded and not (confirmed and normalize_key(confirmed) != "ninguno"):
            if not candidates and (seen["brand"] or seen["model"]):
                candidates = self._catalog.search_by_text(query, domain_id=top["domain_id"] if top else None)
            found = match(candidates, seen, by_gtin)
        best = found.best
        # La exigencia de catálogo se mira en todos los candidatos compatibles: si hay varios
        # posibles no se elige ninguno como "best", pero la exigencia igual aplica
        strategies = {c.listing_strategy for c in found.candidates if c.compatible and c.listing_strategy}
        listing_strategy = best.listing_strategy if best else next(iter(sorted(strategies)), None)

        data = {
            "query": query or category_query(result),
            "predictions": predictions,
            "match_level": found.level,
            "catalog_product_id": best.product_id if found.level == EXACT and best else None,
            "catalog_product_name": best.name if best else None,
            "listing_strategy": listing_strategy,
            "candidates": [c.to_dict() for c in found.candidates[:5]],
            "category_id": None, "category_name": None, "category_path": [], "domain_id": None,
            "attributes": {}, "missing_required": [], "conditional_required": [],
            "allowed_conditions": [], "max_title_length": None,
        }
        if found.level not in (EXACT, NOT_APPLICABLE):
            reasons += found.reasons
        if top is None:
            reasons.append("No se pudo predecir la categoría de Mercado Libre: faltan datos del producto.")
            data["review_reasons"] = reasons
            return data

        reqs = build_requirements(
            self._catalog.category(top["category_id"]), self._catalog.category_attributes(top["category_id"]), condition
        )
        catalog_attrs, winner_attrs = [], []
        if found.level == EXACT and best:
            # Ficha completa del producto de catálogo (más rica que el resultado de la búsqueda)
            from_search = next((c for c in candidates if c.get("id") == best.product_id), {})
            product = self._safe(self._catalog.product, best.product_id) or from_search
            catalog_attrs = product.get("attributes") or from_search.get("attributes") or []
            # La publicación ganadora del catálogo: atributos ya cargados por otro vendedor (API oficial)
            item_id = (product.get("buy_box_winner") or {}).get("item_id")
            if item_id:
                winner_attrs = (self._safe(self._catalog.item, item_id) or {}).get("attributes") or []
        attributes = self._merge_attributes(result, condition, catalog_attrs, winner_attrs, self._min_confidence)
        # Lo que el vendedor declaró en info.txt con el nombre del atributo ("Altura: 55 cm") manda
        for entry in reqs.required + reqs.conditional:
            value = by_name.get(normalize_key(entry["name"]))
            if value:
                attributes[entry["id"]] = {"name": entry["name"], "value": value, "source": "vendedor"}
        missing = [r for r in reqs.required if r["id"] not in attributes]
        conditional = [r for r in reqs.conditional if r["id"] not in attributes]
        self._add_options(missing, top.get("domain_id"))
        data.update(
            category_id=reqs.category_id,
            category_name=reqs.category_name,
            category_path=reqs.path,
            domain_id=top.get("domain_id"),
            attributes=attributes,
            missing_required=missing,
            conditional_required=conditional,
            allowed_conditions=reqs.allowed_conditions,
            max_title_length=reqs.max_title_length,
        )

        if not reqs.listing_allowed:
            reasons.append(f"La categoría '{reqs.category_name}' no permite publicar.")
        if best and found.level == EXACT and best.domain_id and best.domain_id != top.get("domain_id"):
            reasons.append(
                f"El producto del catálogo es del dominio {best.domain_id}, distinto de la categoría sugerida "
                f"({top.get('domain_id')}). Confirmá la categoría."
            )
        if "catalog_required" in strategies and found.level != EXACT:
            reasons.append("Este producto se publica obligatoriamente en catálogo y no hay coincidencia exacta.")
        if condition and reqs.allowed_conditions and condition not in reqs.allowed_conditions:
            allowed = ", ".join(CONDITION_LABELS[c] for c in reqs.allowed_conditions)
            reasons.append(
                f"La categoría '{reqs.category_name}' no admite el estado '{CONDITION_LABELS[condition]}' "
                f"(admite: {allowed})."
            )
        data["review_reasons"] = reasons
        return data

    def category_options(self, product_id: int, query: str | None = None, limit: int = 8) -> list[dict]:
        """Categorías posibles para elegir: las del predictor de ML para el producto o para un texto buscado."""
        if not query:
            with self._sessions() as session:
                product = session.get(Product, product_id)
                analysis = session.scalars(
                    select(VisionAnalysis)
                    .where(VisionAnalysis.product_id == product_id, VisionAnalysis.fingerprint == product.fingerprint)
                    .order_by(VisionAnalysis.id.desc())
                ).first()
                if analysis is None:
                    return []
                query = category_query(with_declared(load_vision_result(analysis.result), product.seller_notes or {}))
        options, seen = [], set()
        for p in self._catalog.predict_category(query, limit=limit) if query else []:
            if p.get("category_id") in seen:
                continue
            seen.add(p["category_id"])
            category = self._safe(self._catalog.category, p["category_id"]) or {}
            path = [c.get("name", "") for c in category.get("path_from_root") or []] or [p.get("category_name", "")]
            options.append({"id": p["category_id"], "name": p.get("category_name") or path[-1], "path": path})
        return options

    def category_label(self, category_id: str) -> list[str]:
        """Ruta de la categoría; MeliAPIError si no existe."""
        category = self._catalog.category(category_id)
        return [c.get("name", "") for c in category.get("path_from_root") or []] or [category.get("name", category_id)]

    @staticmethod
    def _safe(call, *args):
        """Las fuentes extra (ficha, publicación ganadora, valores más usados) nunca cortan la identificación."""
        try:
            return call(*args)
        except MeliAPIError as exc:
            log.info("optional_source_unavailable", extra={"status": exc.status_code, "path": exc.path})
            return None

    def _add_options(self, missing: list[dict], domain_id: str | None) -> None:
        """Opciones para preguntar eligiendo en lugar de escribir: valores permitidos o los más usados en ML."""
        calls = 0
        for entry in missing:
            if entry.get("values"):
                entry["options"] = entry["values"][:8]
            elif entry.get("value_type") == "boolean":
                entry["options"] = ["Sí", "No"]
            elif entry.get("value_type") in ("string", "list") and domain_id and calls < MAX_TOP_VALUES_PER_PRODUCT:
                calls += 1
                entry["options"] = self._safe(self._catalog.top_values, domain_id, entry["id"]) or []

    @staticmethod
    def _merge_attributes(
        result: VisionResult, condition: str | None, catalog_attrs: list[dict], winner_attrs: list[dict],
        min_confidence: float,
    ) -> dict:
        """Atributo -> {name, value, source}. Prioridad: catálogo > publicación ganadora > fotos."""
        merged: dict[str, dict] = {}
        for attrs, source in ((catalog_attrs, "catálogo"), (winner_attrs, "publicación ganadora")):
            for a in attrs:
                if a.get("value_name") and a["id"] not in merged and a["id"] not in _SELLER_SPECIFIC:
                    merged[a["id"]] = {"name": a.get("name", a["id"]), "value": a["value_name"], "source": source}
        if result.unbranded:
            # Mercado Libre pide "Genérica" cuando el producto no tiene marca (doc "Características del producto")
            merged["BRAND"] = {"name": "Marca", "value": "Genérica", "source": "sin marca"}
        for field, attr_id in VISION_TO_MELI.items():
            detected = getattr(result, field)
            if detected.value and detected.confidence >= min_confidence and attr_id not in merged:
                merged[attr_id] = {"name": attr_id, "value": detected.value, "source": "fotos"}
        if condition:
            merged["ITEM_CONDITION"] = {
                "name": "Condición del ítem", "value": CONDITION_TO_ITEM_CONDITION[condition], "source": "estado"
            }
        return merged
