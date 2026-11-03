"""Política de estado del artículo y de revisión humana.

El Vision Agent sugiere; esta política (código determinístico y testeado) decide si
la sugerencia alcanza o si hace falta que una persona confirme. Criterio: publicar un
usado como "nuevo" o esconder un defecto genera reclamos y daña la reputación, así que
ante la duda se pide revisión.

Mercado Libre admite, según la categoría, "Nuevo", "Caja abierta", "Usado" y
"Reacondicionado" (atributo ITEM_CONDITION). Qué valores acepta cada categoría se consulta
en la Fase 3; acá se trabaja con new / open_box / used / refurbished.
"""

from dataclasses import asdict, dataclass, field

from meli.agents.schemas import ConditionAssessment, VisionResult

CONDITION_LABELS = {
    "new": "Nuevo",
    "open_box": "Caja abierta",
    "used": "Usado",
    "refurbished": "Reacondicionado",
    "unknown": "Sin determinar",
}

GRADE_LABELS = {
    "sin_uso": "Sin uso",
    "como_nuevo": "Como nuevo",
    "muy_bueno": "Muy bueno",
    "bueno": "Bueno",
    "aceptable": "Aceptable",
    "con_fallas": "Con fallas",
    "no_determinable": "No determinable",
}

# Atributos sin los cuales no se puede identificar el producto con seguridad
KEY_ATTRIBUTES = ("product_type", "brand", "model")
_ATTRIBUTE_LABELS = {"product_type": "tipo de producto", "brand": "marca", "model": "modelo"}


@dataclass
class ConditionDecision:
    condition: str | None  # new / open_box / used / refurbished, o None si falta confirmar
    source: str  # "vendedor" o "fotos"
    cosmetic_grade: str
    review_reasons: list[str] = field(default_factory=list)
    requirements: list[str] = field(default_factory=list)  # obligaciones para publicar

    @property
    def needs_review(self) -> bool:
        return bool(self.review_reasons)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ConditionPolicy:
    new_min_confidence: float = 0.85
    used_min_confidence: float = 0.6

    def decide(self, assessment: ConditionAssessment, declared: str | None) -> ConditionDecision:
        reasons: list[str] = []
        requirements: list[str] = []
        serious = [d for d in assessment.defects if d.severity in ("moderado", "grave")]

        if declared:
            condition, source = declared, "vendedor"
            if declared in ("new", "open_box"):
                label = CONDITION_LABELS[declared].lower()
                if assessment.suggested == "used" and assessment.confidence >= self.used_min_confidence:
                    reasons.append(
                        f"Declaraste '{label}' pero las fotos muestran señales de uso: {assessment.reasoning}"
                    )
                if serious:
                    reasons.append(
                        f"Declaraste '{label}' pero se ven defectos: "
                        + "; ".join(f"{d.description} (foto {d.image_index})" for d in serious)
                    )
                if declared == "new" and assessment.packaging in ("abierto_completo", "abierto_incompleto"):
                    reasons.append(
                        "Declaraste 'nuevo' pero la caja se ve abierta. Si nunca se usó, corresponde "
                        "'caja abierta' (estado: caja abierta en info.txt)."
                    )
        else:
            source = "fotos"
            condition = None
            suggested, confidence = assessment.suggested, assessment.confidence
            if suggested == "unknown":
                reasons.append("No se pudo determinar el estado. Indicalo en info.txt (estado: nuevo/usado).")
            elif suggested == "refurbished":
                reasons.append(
                    "Parece reacondicionado, pero eso no se puede confirmar por fotos. "
                    "Confirmalo en info.txt (estado: reacondicionado)."
                )
            elif suggested == "new":
                if assessment.packaging == "no_visible":
                    # Muchas cajas (Funko, figuras en blíster) no tienen precinto: no se puede saber por fotos
                    reasons.append(
                        "Parece nuevo, pero por fotos no se puede saber si la caja se abrió (muchas, como las "
                        "de Funko, no tienen precinto). Poné en info.txt 'estado: nuevo' si nunca se abrió, o "
                        "'estado: caja abierta' si se abrió pero no se usó."
                    )
                elif assessment.packaging != "sellado":
                    reasons.append(
                        "Parece nuevo, pero no se ve la caja sellada. Si es nuevo, agregá una foto del "
                        "precinto o confirmalo en info.txt (estado: nuevo). Si nunca se usó pero la caja "
                        "está abierta, corresponde 'caja abierta'."
                    )
                elif confidence < self.new_min_confidence:
                    reasons.append(f"Parece nuevo, con confianza baja ({confidence:.0%}). Confirmalo en info.txt.")
                else:
                    condition = "new"
            elif suggested == "open_box":
                if assessment.cosmetic_grade == "no_determinable":
                    reasons.append(
                        "Parece 'caja abierta', pero por fotos no se puede ver bien el artículo. Poné en "
                        "info.txt 'estado: nuevo', 'estado: caja abierta' o 'estado: usado'."
                    )
                elif assessment.cosmetic_grade != "sin_uso":
                    reasons.append(
                        "Parece 'caja abierta', pero se ven rastros de uso. Confirmá el estado en info.txt."
                    )
                elif confidence < self.new_min_confidence:
                    reasons.append(
                        f"Parece 'caja abierta', con confianza baja ({confidence:.0%}). Confirmalo en info.txt."
                    )
                else:
                    condition = "open_box"
            elif suggested == "used":
                if confidence < self.used_min_confidence:
                    reasons.append(f"Parece usado, con confianza baja ({confidence:.0%}). Confirmalo en info.txt.")
                else:
                    condition = "used"

        if condition == "refurbished":
            requirements.append("Reacondicionado: Mercado Libre exige garantía de 90 días o más.")
        if any(d.severity == "grave" for d in assessment.defects):
            reasons.append(
                "Hay defectos graves: revisá que la descripción los explique. "
                + "; ".join(f"{d.description} (foto {d.image_index})" for d in assessment.defects if d.severity == "grave")
            )
        if serious:
            requirements.append("Mencionar en la descripción los defectos detectados.")

        return ConditionDecision(
            condition=condition,
            source=source,
            cosmetic_grade=assessment.cosmetic_grade,
            review_reasons=reasons,
            requirements=requirements,
        )


def key_attributes(result: VisionResult) -> tuple[str, ...]:
    """Un artículo sin marca (mueble artesanal, genérico) se identifica solo por qué es."""
    return ("product_type",) if result.unbranded else KEY_ATTRIBUTES


def identification_review_reasons(result: VisionResult, min_confidence: float) -> list[str]:
    """Motivos de revisión por datos de identificación dudosos."""
    reasons = []
    for name in key_attributes(result):
        attr = getattr(result, name)
        label = _ATTRIBUTE_LABELS[name]
        if attr.value is None:
            reasons.append(f"No se pudo determinar {label}: {attr.evidence}")
        elif attr.confidence < min_confidence:
            reasons.append(f"{label.capitalize()} '{attr.value}' con confianza baja ({attr.confidence:.0%}): {attr.evidence}")
    if not result.same_product_in_all_images:
        reasons.append(
            "Alguna foto parece de otro producto. Separalas con: ./meli organize <nombre de la carpeta>"
        )
    return reasons


def overall_confidence(result: VisionResult) -> float:
    """Confianza de la identificación: el dato clave más débil."""
    names = key_attributes(result)
    return min(getattr(result, name).confidence if getattr(result, name).value else 0.0 for name in names)
