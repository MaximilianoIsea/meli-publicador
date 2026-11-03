"""Salida estructurada del Vision Agent (validada por Pydantic)."""

from typing import Literal

from pydantic import BaseModel, Field

Condition = Literal["new", "open_box", "used", "refurbished", "unknown"]

CosmeticGrade = Literal[
    "sin_uso",  # sin rastros de uso
    "como_nuevo",  # uso mínimo, sin marcas visibles
    "muy_bueno",  # marcas leves solo de cerca
    "bueno",  # desgaste normal visible
    "aceptable",  # desgaste marcado, funciona
    "con_fallas",  # daños o partes faltantes
    "no_determinable",
]

Packaging = Literal["sellado", "abierto_completo", "abierto_incompleto", "sin_caja", "no_visible"]


class Detected(BaseModel):
    """Un dato detectado en las fotos. `value` es null si no se puede ver."""

    value: str | None = Field(description="Valor visto en las fotos, o null si no se puede determinar")
    confidence: float = Field(description="0 a 1. 1 = leído literalmente en el producto o la caja")
    evidence: str = Field(description="Dónde se ve (número de imagen y detalle) o por qué no se pudo determinar")


class ConditionSignal(BaseModel):
    description: str = Field(description="Ej.: 'film protector en la pantalla', 'desgaste en las esquinas'")
    points_to: Literal["new", "open_box", "used", "refurbished", "neutral"]
    image_index: int = Field(description="Número de imagen (desde 1)")


class Defect(BaseModel):
    description: str
    severity: Literal["leve", "moderado", "grave"]
    image_index: int


class ConditionAssessment(BaseModel):
    suggested: Condition
    confidence: float = Field(description="0 a 1")
    cosmetic_grade: CosmeticGrade
    packaging: Packaging
    signals: list[ConditionSignal]
    defects: list[Defect]
    reasoning: str = Field(description="Explicación breve en español")


class VisionResult(BaseModel):
    product_type: Detected = Field(description="Qué es, en 1 a 4 palabras y sin marca (ej. 'Figura coleccionable', 'Mesa de luz')")
    category_hint: Detected
    brand: Detected = Field(description="Fabricante (Funko, Hasbro, Sony...). Nunca la licencia o franquicia")
    license: Detected = Field(description="Licencia o franquicia del personaje o diseño (Marvel, DC, Disney...); null si no aplica")
    model: Detected = Field(description="Nombre corto del modelo o personaje, sin repetir marca, línea ni número")
    series_number: Detected = Field(description="Número dentro de la colección o línea (ej. el '128' de un Funko Pop #128)")
    unbranded: bool = Field(description="true si el artículo no tiene marca: artesanal, genérico o de fabricación no identificada")
    variant: Detected
    version: Detected
    color: Detected
    size: Detected
    capacity: Detected
    model_number: Detected
    product_code: Detected
    barcode: Detected = Field(description="EAN, UPC u otro código; solo si se lee completo")
    accessories: list[str] = Field(description="Accesorios visibles en las fotos")
    features: list[str] = Field(description="Características visibles relevantes para la publicación")
    condition: ConditionAssessment
    same_product_in_all_images: bool = Field(description="false si alguna foto parece de otro producto")
    notes_for_reviewer: str = Field(description="Dudas o datos que conviene que confirme una persona")


_ADDED_FIELDS = ("license", "series_number")


def load_vision_result(data: dict) -> VisionResult:
    """Lee un análisis guardado; completa los campos agregados después de que se guardó."""
    data = dict(data)
    for name in _ADDED_FIELDS:
        data.setdefault(name, {"value": None, "confidence": 0.0, "evidence": "análisis anterior al campo"})
    data.setdefault("unbranded", False)
    return VisionResult.model_validate(data)
