"""Fase 5: preparar la publicación, mostrarla para aprobar y publicarla.

Flujo (nada se publica sin aprobación humana, AUTO_PUBLISH=false):
1. preparar: el Listing Agent redacta nombre y descripción (IA, barata); el código arma el JSON,
   aplica los controles y lo valida con POST /items/validate (gratis, no publica).
2. revisar: vista previa con [aprobar y publicar] [editar] [rechazar]. Editar no usa IA.
3. publicar: sube las fotos sin metadatos, vuelve a validar con las fotos, crea el ítem y carga
   la descripción. Antes de crear busca el SKU en tu cuenta: si un intento anterior se cortó y el
   ítem ya existe, lo recupera en lugar de duplicarlo.
"""

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.claude import AgentError
from meli.agents.condition import CONDITION_LABELS, GRADE_LABELS
from meli.agents.schemas import VisionResult, load_vision_result
from meli.db.models import (
    CatalogIdentification,
    Listing,
    ListingEvent,
    ListingStatus,
    PriceHistory,
    PriceRecommendation,
    Product,
    ProductStatus,
    VisionAnalysis,
    utcnow,
)
from meli.errors import MeliAPIError
from meli.listing.agent import ListingAgent
from meli.listing.api import PICTURES_REQUIRED, ListingAPI
from meli.listing.causes import explain_cause
from meli.listing.payload import GTIN_HELP, ListingInput, build_listing
from meli.listing.pictures import prepare_for_upload
from meli.listing.quality import estimate as quality_estimate
from meli.orchestrator.questions import local_barcode, normalize_key, with_declared
from meli.listing.rules import clean_description, clean_name, description_problems, fallback_name, name_problems

log = logging.getLogger(__name__)

# Avisos de validación que no aportan nada al vendedor
_IGNORED_CAUSES = {"shipping.lost_me1_by_user"}
_FACT_SOURCES = ("catálogo", "publicación ganadora", "web", "vendedor", "fotos", "sin marca")
_NOT_IN_FACTS = {"ITEM_CONDITION", "SELLER_SKU", "GTIN", "EMPTY_GTIN_REASON"}
# Respuestas de info.txt que no aportan al texto: cambiarlas no tiene que volver a pagar la redacción
_NOT_FOR_TEXTS = {"estado", "catalogo", "codigo de barras", "codigo", "gtin", "ean", "cantidad"}
EDITABLE = ("name", "description", "price", "quantity", "listing_type_id")
LISTING_TYPES = {"gold_special": "Clásica", "gold_pro": "Premium"}


class ListingError(Exception):
    pass


@dataclass
class PrepareReport:
    product_id: int
    folder: str
    listing_id: int | None
    ready: bool
    message: str = ""
    ai_used: bool = False
    needs_ai: bool = False


@dataclass
class PublishReport:
    listing_id: int
    status: str
    item_id: str | None = None
    permalink: str | None = None
    message: str = ""


def _key(data: object) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def listing_facts(result: VisionResult, ident: CatalogIdentification, rec: PriceRecommendation | None,
                  notes: dict, min_confidence: float) -> dict:
    """Solo datos confirmados: fotos con confianza suficiente, ficha (con su origen) y specs con URL verificada."""
    seen = {}
    for field, label in (("product_type", "producto"), ("brand", "marca"), ("license", "licencia"),
                         ("model", "modelo"), ("series_number", "número en la colección"), ("variant", "variante"),
                         ("version", "versión"), ("color", "color"), ("size", "tamaño"), ("capacity", "capacidad")):
        detected = getattr(result, field)
        if detected.value and detected.confidence >= min_confidence:
            seen[label] = detected.value
    facts: dict = {"categoría": ident.category_name, **seen}
    if result.unbranded:
        facts["marca"] = "sin marca (artículo genérico o artesanal)"
    sheet = {a["name"]: a["value"] for attr_id, a in (ident.attributes or {}).items()
             if attr_id not in _NOT_IN_FACTS and a.get("source") in _FACT_SOURCES and a["name"] != attr_id}
    if sheet:
        facts["ficha técnica"] = sheet
    specs = [f"{s['name']}: {s['value']}" for s in (rec.specs if rec else []) if s.get("name")]
    if specs:
        facts["especificaciones verificadas en la web"] = specs
    if result.accessories:
        facts["accesorios que se ven en las fotos"] = result.accessories
    if result.features:
        facts["características que se ven en las fotos"] = result.features
    text = "\n".join(line for line in (notes.get("agent_text") or "").splitlines()
                     if normalize_key(line.split(":", 1)[0]) not in _NOT_FOR_TEXTS)
    if text.strip():
        facts["notas del vendedor"] = text  # sin costo (agent_text lo excluye)
    return facts


def condition_section(condition: str | None, result: VisionResult, notes: dict) -> str:
    """Estado y defectos, escritos por código: el comprador tiene que saberlos y la IA no los puede omitir."""
    lines = [f"ESTADO: {CONDITION_LABELS.get(condition, 'Sin determinar')}"]
    grade = GRADE_LABELS.get(result.condition.cosmetic_grade)
    if condition in ("used", "refurbished") and grade:
        lines.append(f"- Estado general: {grade.lower()}.")
    if notes.get("condition") == "open_box" and condition == "new":
        lines.append("- La caja fue abierta; el producto no tiene uso.")
    for defect in result.condition.defects:
        lines.append(f"- {defect.description[0].upper()}{defect.description[1:]} ({defect.severity}).")
    if condition in ("used", "refurbished") and not result.condition.defects:
        lines.append("- Sin defectos visibles en las fotos.")
    lines.append("Mirá todas las fotos: muestran el estado real del producto.")
    return "\n".join(lines)


class ListingService:
    def __init__(self, sessions: sessionmaker[Session], api: ListingAPI, agent: ListingAgent | None, products_dir: Path,
                 *, listing_type: str, warranty_type: str, warranty_time: str, local_pick_up: bool,
                 sku_prefix: str, min_attribute_confidence: float, fees=None):
        self._sessions = sessions
        self._api = api
        self._agent = agent
        self._root = products_dir
        self._listing_type = listing_type
        self._warranty = (warranty_type, warranty_time)
        self._local_pick_up = local_pick_up
        self._sku_prefix = sku_prefix
        self._min_confidence = min_attribute_confidence
        self._fees = fees
        self._categories: dict[str, tuple[dict, list[dict]]] = {}
        self.origin = "terminal"  # la web lo cambia a "web" (auditoría)
        # Al publicar: la publicación entra al monitoreo y se revisa (lo conecta services.build_listing_service)
        self.on_published: Callable[[str], None] | None = None

    # --- qué falta preparar ----------------------------------------------
    def pending_ids(self) -> list[int]:
        ids = []
        with self._sessions() as session:
            products = session.scalars(select(Product).where(Product.status.in_(
                [ProductStatus.PRICED, ProductStatus.NEEDS_REVIEW, ProductStatus.DRAFT]
            )).order_by(Product.id))
            for product in products:
                ident, rec, _ = self._current(session, product)
                if rec is None or rec.recommended_price is None or self._published(session, product.id):
                    continue
                draft = self._draft(session, product.id)
                if draft is None or (draft.recommendation_id, draft.identification_id, draft.notes_hash) != (
                    rec.id, ident.id if ident else None, product.notes_hash
                ):
                    ids.append(product.id)
        return ids

    def needs_texts(self, product_id: int) -> bool:
        """True si preparar va a usar IA (no hay textos vigentes para estos datos)."""
        with self._sessions() as session:
            product = session.get(Product, product_id)
            ident, rec, analysis = self._current(session, product)
            draft = self._draft(session, product_id)
            if draft is None or ident is None or analysis is None:
                return True
            return draft.texts_key != self._texts_key(session, product, ident, rec, analysis)

    # --- preparar ----------------------------------------------------------
    def prepare(self, product_id: int, allow_ai: bool = True) -> PrepareReport:
        with self._sessions() as session:
            product = session.get(Product, product_id)
            folder = product.folder_path
            ident, rec, analysis = self._current(session, product)
            if self._published(session, product_id):
                return PrepareReport(product_id, folder, None, False, "Ya está publicado.")
            if analysis is None or ident is None or not ident.category_id:
                return PrepareReport(product_id, folder, None, False, "Falta identificar el producto en Mercado Libre.")
            if rec is None or rec.recommended_price is None:
                return PrepareReport(product_id, folder, None, False, "Falta el precio: ./meli price")
            result = with_declared(load_vision_result(analysis.result), product.seller_notes or {}, local_barcode(product))
            notes = product.seller_notes or {}
            draft = self._draft(session, product_id)
            edited = {f: getattr(draft, f) for f in (draft.edited if draft else [])}
            texts_key = self._texts_key(session, product, ident, rec, analysis)
            facts = listing_facts(result, ident, rec, notes, self._min_confidence)
            category, category_attrs = self._category(ident.category_id)
            max_len = ident.max_title_length or (category.get("settings") or {}).get("max_title_length") or 60
            reuse = draft is not None and draft.texts_key == texts_key

        usage = None
        if reuse:
            name, options, ai_body = draft.name, draft.name_options, draft.ai_description or ""
        elif not allow_ai:
            return PrepareReport(product_id, folder, draft.id if draft else None, False,
                                 "Hace falta redactar la publicación de nuevo (IA, unos centavos).", needs_ai=True)
        else:
            if self._agent is None:
                raise ListingError("Para redactar la publicación falta la API key de Anthropic: ./meli setup")
            try:
                outcome = self._agent.write(facts, max_len)
            except AgentError as exc:
                return PrepareReport(product_id, folder, draft.id if draft else None, False, str(exc))
            usage = outcome
            options = [clean_name(n) for n in outcome.result.names if n.strip()]
            ranked = ([options[outcome.result.best]] if 0 <= outcome.result.best < len(options) else []) + options
            name = next((n for n in ranked if not name_problems(n, max_len)), None) or fallback_name(
                [result.product_type.value, result.brand.value, result.license.value, result.model.value,
                 result.series_number.value], max_len)
            ai_body = clean_description(outcome.result.description)
        name = edited.get("name", name)
        # El estado se escribe por código cada vez: cambiarlo no vuelve a pagar la redacción
        body = edited.get("description", ai_body + "\n\n" + condition_section(product.condition, result, notes))
        price = edited.get("price", rec.recommended_price)
        quantity = edited.get("quantity", notes.get("quantity") or 1)
        listing_type = edited.get("listing_type_id", self._listing_type)

        with self._sessions.begin() as session:
            product = session.get(Product, product_id)
            listing = self._draft(session, product_id) or Listing(product_id=product_id, sku=self.sku(product_id))
            if listing.id is None:
                session.add(listing)
            listing.fingerprint, listing.notes_hash = product.fingerprint, product.notes_hash
            listing.recommendation_id, listing.identification_id = rec.id, ident.id
            listing.name, listing.name_options, listing.description = name, options, body
            listing.ai_description, listing.texts_key = ai_body, texts_key
            listing.price, listing.quantity, listing.listing_type_id = price, quantity, listing_type
            if usage is not None:
                listing.model, listing.input_tokens, listing.output_tokens = usage.model, usage.input_tokens, usage.output_tokens
            self._build_and_validate(session, listing, product, result, ident, rec, category, category_attrs, max_len)
            listing.last_error = None
            product.status = ProductStatus.DRAFT
            session.flush()
            self._event(session, listing, "preparado", {"ia": usage is not None, "bloquea": listing.blocking})
            return PrepareReport(product_id, product.folder_path, listing.id, not listing.blocking, ai_used=usage is not None)

    def edit(self, listing_id: int, **changes) -> Listing:
        """Cambios del vendedor (sin IA): se guardan como editados y se vuelve a validar."""
        unknown = set(changes) - set(EDITABLE)
        if unknown:
            raise ListingError(f"No se puede editar: {', '.join(sorted(unknown))}")
        with self._sessions.begin() as session:
            listing = session.get(Listing, listing_id)
            if listing.status != ListingStatus.DRAFT:
                raise ListingError("Solo se puede editar un borrador.")
            if "name" in changes:
                changes["name"] = clean_name(changes["name"])
            if "description" in changes:
                changes["description"] = clean_description(changes["description"])
            for field, value in changes.items():
                setattr(listing, field, value)
            listing.edited = sorted(set(listing.edited) | set(changes))
            product_id = listing.product_id
            self._event(session, listing, "editado", {k: v for k, v in changes.items() if k != "description"}
                        | ({"description": True} if "description" in changes else {}))
        self.prepare(product_id)
        with self._sessions() as session:
            return session.get(Listing, listing_id)

    def reject(self, listing_id: int) -> None:
        with self._sessions.begin() as session:
            listing = session.get(Listing, listing_id)
            if listing.status != ListingStatus.DRAFT:
                raise ListingError("Solo se puede rechazar un borrador.")
            listing.status, listing.decided_at = ListingStatus.REJECTED, utcnow()
            session.get(Product, listing.product_id).status = ProductStatus.REJECTED
            self._event(session, listing, "rechazado")

    def sku(self, product_id: int) -> str:
        return f"{self._sku_prefix}-{product_id}"

    # --- publicar ----------------------------------------------------------
    def publish(self, listing_id: int) -> PublishReport:
        """Publica un borrador aprobado, o retoma una publicación que se cortó a mitad de camino."""
        with self._sessions.begin() as session:
            listing = session.get(Listing, listing_id)
            status, sku = listing.status, listing.sku
            if status == ListingStatus.REJECTED:
                raise ListingError("La publicación fue rechazada.")
            if status == ListingStatus.DRAFT:
                other = self._published(session, listing.product_id)
                if other is not None:
                    raise ListingError(f"Este producto ya tiene una publicación ({other.item_id or 'en curso'}).")
                if listing.blocking:
                    raise ListingError("Hay controles sin resolver: " + " ".join(listing.blocking))
                if self._is_stale(session, listing):
                    raise ListingError("El producto cambió desde que se preparó: volvé a correr ./meli preparar.")
                # Se marca antes de tocar la red: si algo se corta, el próximo intento verifica por SKU
                listing.status = ListingStatus.PUBLISHING
                listing.approved_payload = listing.payload
                self._event(session, listing, "aprobado", {"precio": listing.price, "nombre": listing.name})
            item_id, permalink, described = listing.item_id, listing.permalink, listing.description_uploaded

        if status == ListingStatus.PUBLISHED:
            if not described:
                return self._upload_description(listing_id)
            return PublishReport(listing_id, status, item_id, permalink, "Ya estaba publicado.")

        existing = self._api.find_by_sku(sku)
        if existing:
            return self._adopt(listing_id, existing[0], "Ya existía en tu cuenta (se recuperó, no se duplicó).")
        if status == ListingStatus.PUBLISHING:
            # Retomar nunca vuelve a crear: la búsqueda por SKU puede tardar en mostrar un ítem recién creado
            self._back_to_draft(listing_id, "El intento anterior no llegó a crear la publicación.")
            return PublishReport(listing_id, ListingStatus.DRAFT, message=(
                "No está en tu cuenta: el intento anterior no la creó. Si fue hace menos de unos minutos, "
                "esperá y volvé a verificar; si no, aprobala de nuevo con ./meli revisar."))

        try:
            self._upload_pictures(listing_id)
            with self._sessions.begin() as session:
                listing = session.get(Listing, listing_id)
                product = session.get(Product, listing.product_id)
                ident, rec, analysis = self._current(session, product)
                category, attrs = self._category(ident.category_id)
                max_len = ident.max_title_length or (category.get("settings") or {}).get("max_title_length") or 60
                self._build_and_validate(session, listing, product, with_declared(load_vision_result(analysis.result), product.seller_notes or {}, local_barcode(product)), ident, rec,
                                         category, attrs, max_len)
                if listing.blocking:
                    listing.status = ListingStatus.DRAFT
                    return PublishReport(listing_id, listing.status, message="Mercado Libre no la aceptó: " + " ".join(listing.blocking))
                payload = listing.payload
        except MeliAPIError as exc:
            self._back_to_draft(listing_id, f"No se pudieron subir las fotos ({exc.status_code}): {exc.message}")
            raise ListingError(f"No se pudieron subir las fotos: {exc.message or exc.error}") from exc

        try:
            item = self._api.create_item(payload)
        except MeliAPIError as exc:
            if exc.status_code == 0 or exc.status_code >= 500:
                # No se sabe si se creó: queda "publicando" y el próximo intento lo verifica por SKU
                with self._sessions.begin() as session:
                    session.get(Listing, listing_id).last_error = f"Sin respuesta de Mercado Libre ({exc.status_code})."
                return PublishReport(listing_id, ListingStatus.PUBLISHING, message=(
                    "Mercado Libre no respondió: no se sabe si se publicó. Corré ./meli publicar "
                    f"{listing_id} para verificarlo (busca por SKU, no duplica)."))
            causes = "; ".join(c.get("message", "") for c in (exc.cause or []) if isinstance(c, dict)) or exc.message
            self._back_to_draft(listing_id, f"Mercado Libre rechazó la publicación: {causes}")
            raise ListingError(f"Mercado Libre rechazó la publicación: {causes}") from exc

        self._save_item(listing_id, item)
        return self._upload_description(listing_id)

    # --- internos ----------------------------------------------------------
    def _build_and_validate(self, session: Session, listing: Listing, product: Product, result: VisionResult,
                            ident: CatalogIdentification, rec: PriceRecommendation, category: dict,
                            category_attrs: list[dict], max_len: int) -> None:
        notes = product.seller_notes or {}
        account = self._api.account()
        strategies = [s["price"] for s in (rec.strategies or {}).values() if s.get("price")]
        built = build_listing(ListingInput(
            name=listing.name, description=listing.description, price=listing.price, quantity=listing.quantity,
            listing_type_id=listing.listing_type_id, sku=listing.sku, condition=product.condition,
            attributes=ident.attributes or {}, seller_extra=notes.get("extra") or {},
            barcode=result.barcode.value if result.barcode.confidence >= self._min_confidence else None,
            category_id=ident.category_id, category=category, category_attributes=category_attrs,
            max_name_length=max_len,
            catalog_required_unmatched=ident.listing_strategy == "catalog_required" and ident.match_level != "exacto",
            user_products=account.user_products, shipping_mode=account.shipping_mode,
            local_pick_up=self._local_pick_up, warranty_type=self._warranty[0], warranty_time=self._warranty[1],
            picture_ids=[listing.picture_ids[img.sha256] for img in self._pictures(product, category)
                         if img.sha256 in listing.picture_ids],
            price_range=(min(strategies), max(strategies)) if strategies else None, cost=notes.get("cost"),
        ))
        blocking, warnings = built.blocking, built.warnings
        for problem in description_problems(listing.description):
            blocking.append(f"La descripción {problem}.")
        pictures = self._pictures(product, category)
        if len(pictures) < 2:
            warnings.append(f"Tiene {len(pictures)} foto: con más fotos (frente, dorso, laterales, base) se vende mejor.")
        warnings += [f"Revisión: {r}" for r in product.review_reasons or []]
        if rec.confidence == "baja":
            warnings.append("Precisión del precio baja (solo precios del exterior o pocas fuentes): revisalo antes de publicar.")
        twin = self._same_catalog_listing(session, product.id, ident.catalog_product_id)
        if twin is not None:
            warnings.append(f"Ya publicaste este producto del catálogo ({twin.item_id}): quizás convenga sumar stock "
                            "a esa publicación en lugar de crear otra.")
        max_description = (category.get("settings") or {}).get("max_description_length")
        if max_description and len(listing.description) > max_description:
            blocking.append(f"La descripción supera el máximo de la categoría ({max_description} caracteres).")

        has_pictures = bool(built.payload["pictures"])
        causes = self._api.validate(built.payload)
        for cause in causes:
            code = cause.get("code", "")
            if code in _IGNORED_CAUSES or (code == PICTURES_REQUIRED and not has_pictures):
                continue
            names = {a["id"]: a.get("name", a["id"]) for a in category_attrs or []}
            message = GTIN_HELP if "[GTIN]" in cause.get("message", "") else explain_cause(cause.get("message", code), names)
            (blocking if cause.get("type") == "error" else warnings).append(message)

        listing.payload, listing.blocking, listing.warnings = built.payload, blocking, warnings
        listing.validation, listing.validated_at = causes, utcnow()
        listing.quality = quality_estimate(built.payload, category_attrs, pictures, listing.description)
        listing.fees = self._fees_by_type(listing, ident.category_id, notes.get("weight_g"))

    def _fees_by_type(self, listing: Listing, category_id: str, weight: int | None) -> dict | None:
        """Clásica y Premium con números: comisión y cuánto recibís en cada una (Premium ofrece cuotas sin interés)."""
        if self._fees is None or not listing.price:
            return None
        out = {}
        for listing_type in LISTING_TYPES:
            try:
                quote = self._fees.quote(listing.price, category_id, weight, listing_type)
            except MeliAPIError:
                continue
            out[listing_type] = {"fee": quote.sale_fee, "net": listing.price - quote.sale_fee, "exact": quote.exact}
        return out or None

    def _pictures(self, product: Product, category: dict) -> list:
        """Fotos propias, la mejor primero (sin avisos y la más nítida): es la portada."""
        limit = (category.get("settings") or {}).get("max_pictures_per_item") or 10
        usable = [img for img in product.images if img.usable]
        # La foto del código de barras sirve para identificar, no para vender: nunca es la portada
        cover = min(usable, key=lambda i: (bool(i.barcode), bool(i.issues), -(i.sharpness or 0), i.filename), default=None)
        rest = sorted((i for i in usable if i is not cover), key=lambda i: (bool(i.barcode), i.filename))
        return ([cover] + rest)[:limit] if cover else []

    def _upload_pictures(self, listing_id: int) -> None:
        with self._sessions() as session:
            listing = session.get(Listing, listing_id)
            product = session.get(Product, listing.product_id)
            ident, _, _ = self._current(session, product)
            category, _ = self._category(ident.category_id)
            todo = [(img.sha256, img.filename) for img in self._pictures(product, category)
                    if img.sha256 not in listing.picture_ids]
            folder = self._root / product.folder_path
        for sha, filename in todo:
            picture_id = self._api.upload_picture(prepare_for_upload(folder / filename), Path(filename).stem + ".jpg")
            with self._sessions.begin() as session:  # de a una: si se corta, no se vuelven a subir
                listing = session.get(Listing, listing_id)
                listing.picture_ids = {**listing.picture_ids, sha: picture_id}

    def _save_item(self, listing_id: int, item: dict, message: str = "") -> None:
        with self._sessions.begin() as session:
            listing = session.get(Listing, listing_id)
            listing.status, listing.item_id = ListingStatus.PUBLISHED, item["id"]
            listing.permalink, listing.item_status = item.get("permalink"), item.get("status")
            listing.user_product_id = item.get("user_product_id")
            listing.published_at = listing.decided_at = utcnow()
            listing.last_error = None
            price = item.get("price", listing.price)
            listing.price_history.append(PriceHistory(
                product_id=listing.product_id, item_id=item["id"], price=price,
                currency=item.get("currency_id", "ARS"), reason=message or "Publicación inicial",
            ))
            session.get(Product, listing.product_id).status = ProductStatus.PUBLISHED
            self._event(session, listing, "publicado", {"item_id": item["id"], "motivo": message or "creada"})
        log.info("listing_published", extra={"listing_id": listing_id, "item_id": item["id"]})

    def _adopt(self, listing_id: int, item_id: str, message: str) -> PublishReport:
        item = self._api.item(item_id)
        self._save_item(listing_id, item, "Recuperada por SKU")
        report = self._upload_description(listing_id)
        report.message = message + (f" {report.message}" if report.message else "")
        return report

    def _upload_description(self, listing_id: int) -> PublishReport:
        with self._sessions() as session:
            listing = session.get(Listing, listing_id)
            item_id, text, permalink = listing.item_id, listing.description, listing.permalink
        message = ""
        try:
            self._api.add_description(item_id, text)
            uploaded, error = True, None
        except MeliAPIError as exc:
            uploaded, error = False, f"La descripción no se cargó ({exc.status_code}): {exc.message}"
            message = f"Publicado, pero la descripción no se cargó: corré ./meli publicar {listing_id} para reintentarlo."
        with self._sessions.begin() as session:
            listing = session.get(Listing, listing_id)
            listing.description_uploaded, listing.last_error = uploaded, error
        self._notify_published(item_id)
        return PublishReport(listing_id, ListingStatus.PUBLISHED, item_id, permalink, message)

    def _notify_published(self, item_id: str) -> None:
        """Nunca hace fallar una publicación que ya salió: si el monitoreo no puede, la toma la próxima revisión."""
        if self.on_published is None:
            return
        try:
            self.on_published(item_id)
        except Exception:  # noqa: BLE001
            log.warning("follow_after_publish_failed", extra={"item_id": item_id}, exc_info=True)

    def _back_to_draft(self, listing_id: int, error: str) -> None:
        with self._sessions.begin() as session:
            listing = session.get(Listing, listing_id)
            listing.status, listing.last_error = ListingStatus.DRAFT, error
            self._event(session, listing, "error", {"mensaje": error})

    def _event(self, session: Session, listing: Listing, action: str, detail: dict | None = None) -> None:
        session.add(ListingEvent(listing_id=listing.id, action=action, origin=self.origin, detail=detail or {}))

    def _category(self, category_id: str) -> tuple[dict, list[dict]]:
        if category_id not in self._categories:
            self._categories[category_id] = (self._api.category(category_id), self._api.category_attributes(category_id))
        return self._categories[category_id]

    def _texts_key(self, session: Session, product: Product, ident, rec, analysis) -> str:
        result = with_declared(load_vision_result(analysis.result), product.seller_notes or {}, local_barcode(product))
        facts = listing_facts(result, ident, rec, product.seller_notes or {}, self._min_confidence)
        return _key([facts, ident.max_title_length])

    @staticmethod
    def _current(session: Session, product: Product):
        def latest(model):
            return session.scalars(
                select(model).where(model.product_id == product.id, model.fingerprint == product.fingerprint)
                .order_by(model.id.desc())
            ).first()
        return latest(CatalogIdentification), latest(PriceRecommendation), latest(VisionAnalysis)

    @staticmethod
    def _same_catalog_listing(session: Session, product_id: int, catalog_product_id: str | None) -> Listing | None:
        if not catalog_product_id:
            return None
        return session.scalars(
            select(Listing).join(CatalogIdentification, Listing.identification_id == CatalogIdentification.id)
            .where(CatalogIdentification.catalog_product_id == catalog_product_id, Listing.product_id != product_id,
                   Listing.status == ListingStatus.PUBLISHED)
        ).first()

    @staticmethod
    def _draft(session: Session, product_id: int) -> Listing | None:
        return session.scalars(
            select(Listing).where(Listing.product_id == product_id, Listing.status == ListingStatus.DRAFT)
            .order_by(Listing.id.desc())
        ).first()

    @staticmethod
    def _published(session: Session, product_id: int) -> Listing | None:
        return session.scalars(
            select(Listing).where(Listing.product_id == product_id,
                                  Listing.status.in_([ListingStatus.PUBLISHED, ListingStatus.PUBLISHING]))
        ).first()

    def _is_stale(self, session: Session, listing: Listing) -> bool:
        product = session.get(Product, listing.product_id)
        ident, rec, _ = self._current(session, product)
        return (listing.fingerprint, listing.notes_hash, listing.recommendation_id, listing.identification_id) != (
            product.fingerprint, product.notes_hash, rec.id if rec else None, ident.id if ident else None
        )
