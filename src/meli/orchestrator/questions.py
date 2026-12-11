"""Preguntas al vendedor antes de investigar precios (requisito del 2026-11-13).

Las preguntas salen de código, no de IA (cuestan cero):
- el estado del artículo, si las fotos no alcanzan para decidirlo;
- los atributos obligatorios reales de la categoría de Mercado Libre;
- medidas (BLOQUEA: sin ellas la búsqueda de parecidos no sirve) y material para artículos sin marca;
- una foto del código de barras para coleccionables que no lo muestran;
- costo y peso, opcionales.

Niveles: BLOQUEA (sin la respuesta no se investiga el precio), MEJORA, PUBLICAR, OPCIONAL.
"""

import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from meli.agents.schemas import Detected, VisionResult, load_vision_result
from meli.db.models import CatalogIdentification, Product, ProductStatus, VisionAnalysis

BLOCKS, IMPROVES, PUBLISH, OPTIONAL = "BLOQUEA", "MEJORA", "PUBLICAR", "OPCIONAL"
LEVEL_ORDER = {BLOCKS: 0, IMPROVES: 1, PUBLISH: 2, OPTIONAL: 3}
PENDING_FILENAME = "_PENDIENTES.txt"
CONDITION_OPTIONS = ["nuevo", "caja abierta", "usado", "reacondicionado"]
_SUGGESTED_CONDITION = {"new": "nuevo", "open_box": "caja abierta", "used": "usado", "refurbished": "reacondicionado"}
_DIMENSION_HINTS = ("HEIGHT", "WIDTH", "DEPTH", "LENGTH", "DIAMETER")
_COLLECTIBLE_WORDS = ("figura", "funko", "coleccionable", "muñeco", "estatuilla")
AUTOFILL_SOURCES = ("catálogo", "publicación ganadora", "web")
_SKIP_ATTRIBUTES = {"BRAND", "MODEL", "ITEM_CONDITION", "GTIN", "EMPTY_GTIN_REASON", "VALUE_ADDED_TAX", "IMPORT_DUTY"}


def normalize_key(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.strip().lower())
    return "".join(c for c in text if not unicodedata.combining(c))


@dataclass
class Question:
    key: str  # clave en info.txt
    label: str
    level: str
    kind: str = "text"  # choice / text / amount / weight / photo
    options: list[str] = field(default_factory=list)
    suggestion: str | None = None
    help: str = ""
    allow_other: bool = False  # se puede escribir un valor que no está entre las opciones


@dataclass
class ProductQuestions:
    product_id: int
    folder: str
    name: str
    questions: list[Question]
    autofilled: list[tuple[str, str, str]] = field(default_factory=list)  # (atributo, valor, origen)

    @property
    def blocking(self) -> bool:
        return any(q.level == BLOCKS for q in self.questions)


SERIES_KEYS = ("numero de la coleccion", "numero de coleccion", "numero")
BRAND_KEYS = ("marca", "fabricante")


def local_barcode(product: Product) -> str | None:
    """Código de barras leído localmente en alguna foto usable (gratis, antes de la IA)."""
    return next((img.barcode for img in product.images if img.usable and img.barcode), None)


def with_declared(result: VisionResult, notes: dict, barcode: str | None = None) -> VisionResult:
    """Lo que declaró el vendedor (marca, número de colección) y el código leído localmente completan
    lo que la IA no vio en las fotos."""
    if barcode and not result.barcode.value:
        result.barcode = Detected(value=barcode, confidence=1.0, evidence="leído en la foto (lectura local, gratis)")
    declared = {normalize_key(k): v for k, v in (notes.get("extra") or {}).items() if v}
    for keys, field in ((BRAND_KEYS, "brand"), (SERIES_KEYS, "series_number")):
        value = next((declared[k] for k in keys if k in declared), None)
        if value and not getattr(result, field).value:
            setattr(result, field, Detected(value=value, confidence=1.0, evidence="declarado por el vendedor"))
    return result


def answered_keys(notes: dict) -> set[str]:
    keys = {normalize_key(k) for k in (notes.get("extra") or {})}
    if notes.get("condition"):
        keys.add("estado")
    if notes.get("cost"):
        keys.add("costo")
    if notes.get("weight_g"):
        keys.add("peso")
    return keys


def build_questions(product: Product, result: VisionResult, ident: CatalogIdentification | None) -> list[Question]:
    notes = product.seller_notes or {}
    done = answered_keys(notes)
    questions: list[Question] = []

    if product.condition is None and "estado" not in done:
        suggested = _SUGGESTED_CONDITION.get(result.condition.suggested)
        help_text = (
            "Por fotos no se puede saber si la caja se abrió (muchas no tienen precinto)."
            if result.condition.packaging in ("no_visible", "abierto_completo")
            else "Las fotos no alcanzan para decidirlo."
        )
        questions.append(Question("estado", "Estado", BLOCKS, "choice", CONDITION_OPTIONS, suggested, help_text))

    if ident and ident.match_level in ("probable", "ambiguo") and "catalogo" not in done:
        options = [f"{c['name']} ({c['product_id']})" for c in (ident.candidates or []) if not c["conflicts"]][:4]
        if options:
            questions.append(Question(
                "catalogo", "¿Cuál de estos productos del catálogo es el tuyo?", IMPROVES, "choice",
                options + ["ninguno de estos"],
                help="Si elegís uno, la ficha técnica se completa sola con los datos del catálogo.",
            ))

    collectible = bool(result.license.value or result.series_number.value) or any(
        w in (result.product_type.value or "").lower() for w in _COLLECTIBLE_WORDS
    )
    if collectible and not result.barcode.value:
        questions.append(Question(
            "foto_codigo", "Foto del código de barras de la caja", IMPROVES, "photo",
            help="Con el código el producto se identifica exacto en el catálogo y la búsqueda de precios es mucho más barata. Dejá la foto en la carpeta.",
        ))

    if collectible and not result.series_number.value and not (set(SERIES_KEYS) & done):
        questions.append(Question(
            "Número de la colección", "Número de la colección", IMPROVES,
            help="Está en la base, la caja o el fascículo (ej. Funko #128, Eaglemoss n.º 9). Sin él no se sabe qué figura es.",
        ))

    if not result.unbranded and not result.brand.value and not ({"marca", "fabricante"} & done):
        questions.append(Question(
            "Marca", "Marca (fabricante)", IMPROVES,
            help="Suele estar en el dorso o la base de la caja (ej. Hasbro, Diamond Select). Mejora la búsqueda en el catálogo.",
        ))

    # Si la categoría ya pide el material como atributo, esa pregunta alcanza (no se pregunta dos veces)
    asked_by_category = any("material" in normalize_key(a["name"]) for a in (ident.missing_required if ident else []))
    if result.unbranded and "material" not in done and not asked_by_category:
        questions.append(Question("material", "Material", IMPROVES, help="Sirve para buscar artículos parecidos."))

    for attr in (ident.missing_required if ident else []):
        if normalize_key(attr["name"]) in done:
            continue
        if attr["id"] == "MODEL" and result.unbranded:
            # Sin marca no hay modelo en la web ni en el catálogo: lo decide el vendedor
            questions.append(Question(attr["name"], attr["name"], PUBLISH, "choice", ["Genérico"], allow_other=True,
                                      help="Mercado Libre lo pide. Sin marca podés elegir Genérico o escribir uno "
                                           "descriptivo (ej. Escandinava, Línea Oslo)."))
            continue
        if attr["id"] in _SKIP_ATTRIBUTES:
            continue
        is_dimension = any(h in attr["id"] for h in _DIMENSION_HINTS)
        # Sin marca, el precio sale de artículos parecidos: sin medidas la búsqueda no sirve y se pagaría en vano
        level = BLOCKS if (result.unbranded and is_dimension) else PUBLISH
        help_text = "Con unidad, ej. 55 cm." if is_dimension else ""
        options = attr.get("options") or []
        questions.append(Question(attr["name"], attr["name"], level, "choice" if options else "text", options,
                                  help=help_text, allow_other=bool(options)))

    if "costo" not in done:
        questions.append(Question("costo", "Costo (para ver tu margen, nunca se envía a la IA)", OPTIONAL, "amount"))
    if "peso" not in done:
        questions.append(Question("peso", "Peso con embalaje (comisión exacta)", OPTIONAL, "weight", help="Ej. 800 g o 1,2 kg."))
    return sorted(questions, key=lambda q: LEVEL_ORDER[q.level])


def _display_name(product: Product, result: VisionResult) -> str:
    parts = [result.brand.value, result.license.value if not result.brand.value else None, result.model.value]
    named = " ".join(p for p in parts if p)
    if result.series_number.value:
        named += f" #{result.series_number.value}"
    return f"{result.product_type.value or 'Producto'} {named}".strip()


class QuestionPlanner:
    """Calcula las preguntas pendientes, marca `falta_info` y escribe _PENDIENTES.txt."""

    def __init__(self, sessions: sessionmaker[Session], products_dir: Path):
        self._sessions = sessions
        self._root = products_dir

    def update(self) -> list[ProductQuestions]:
        pending: list[ProductQuestions] = []
        with self._sessions.begin() as session:
            for product in session.scalars(select(Product).order_by(Product.id)):
                pq = self._for_product(session, product)
                if pq is None:
                    continue
                if pq.blocking:
                    product.status = ProductStatus.MISSING_INFO
                elif product.status == ProductStatus.MISSING_INFO:
                    product.status = ProductStatus.NEEDS_REVIEW if product.review_reasons else ProductStatus.IDENTIFIED
                if any(q.level != OPTIONAL for q in pq.questions):
                    pending.append(pq)
        self._write_file(pending)
        return pending

    def _for_product(self, session: Session, product: Product) -> ProductQuestions | None:
        if product.status in (ProductStatus.PENDING_ANALYSIS, ProductStatus.DUPLICATE, ProductStatus.FOLDER_MISSING,
                              ProductStatus.NO_IMAGES, ProductStatus.ANALYSIS_ERROR, ProductStatus.PUBLISHED,
                              ProductStatus.REJECTED):
            return None
        analysis = session.scalars(
            select(VisionAnalysis).where(VisionAnalysis.product_id == product.id,
                                         VisionAnalysis.fingerprint == product.fingerprint)
            .order_by(VisionAnalysis.id.desc())
        ).first()
        if analysis is None:
            return None
        ident = session.scalars(
            select(CatalogIdentification).where(CatalogIdentification.product_id == product.id,
                                                CatalogIdentification.fingerprint == product.fingerprint)
            .order_by(CatalogIdentification.id.desc())
        ).first()
        result = with_declared(load_vision_result(analysis.result), product.seller_notes or {}, local_barcode(product))
        autofilled = [
            (a["name"], str(a["value"]), a["source"]) for a in (ident.attributes if ident else {}).values()
            if a.get("source") in AUTOFILL_SOURCES
        ]
        return ProductQuestions(product.id, product.folder_path, _display_name(product, result),
                                build_questions(product, result, ident), autofilled)

    def _write_file(self, pending: list[ProductQuestions]) -> None:
        path = self._root / PENDING_FILENAME
        if not pending:
            path.unlink(missing_ok=True)
            return
        lines = [
            "PRODUCTOS: LO QUE FALTA",
            f"Actualizado el {datetime.now():%d/%m/%Y %H:%M}. Para responder: ./meli completar",
            "",
            "  [BLOQUEA]  sin este dato no se calcula el precio",
            "  [MEJORA]   mejora la identificación o el precio",
            "  [PUBLICAR] Mercado Libre lo pide para publicar",
            "  [OPCIONAL] costo (tu margen) y peso (comisión exacta)",
            "",
        ]
        for pq in pending:
            lines.append(f"#{pq.product_id}  {pq.folder}  ({pq.name})")
            for q in pq.questions:
                extra = f" ({' / '.join(q.options)})" if q.options else ""
                hint = f" · {q.help}" if q.help else ""
                lines.append(f"  [{q.level}] {q.label}{extra}{hint}")
            lines.append("")
        self._root.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
