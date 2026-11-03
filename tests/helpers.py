"""Utilidades para tests: imágenes sintéticas y resultados de visión."""

import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from meli.agents.schemas import ConditionAssessment, Defect, Detected, VisionResult


def make_photo(path: Path, size=(1600, 1200), blur: float = 0, seed: int = 1, fmt: str | None = None) -> Path:
    """Foto sintética con bordes nítidos (cambia `seed` para obtener otra imagen distinta)."""
    rng = random.Random(seed)
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    for _ in range(40):
        x, y = rng.randint(0, size[0] - 10), rng.randint(0, size[1] - 10)
        draw.rectangle([x, y, x + rng.randint(5, 200), y + rng.randint(5, 200)], outline="black", width=3)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format=fmt)
    return path


def detected(value, confidence=0.95, evidence="leído en la caja (imagen 1)") -> Detected:
    return Detected(value=value, confidence=confidence, evidence=evidence)


def assessment(
    suggested="used", confidence=0.9, grade="muy_bueno", packaging="sin_caja", defects=(), reasoning="Marcas leves de uso"
) -> ConditionAssessment:
    return ConditionAssessment(
        suggested=suggested,
        confidence=confidence,
        cosmetic_grade=grade,
        packaging=packaging,
        signals=[],
        defects=[Defect(description=d[0], severity=d[1], image_index=1) for d in defects],
        reasoning=reasoning,
    )


def vision_result(condition: ConditionAssessment | None = None, **overrides) -> VisionResult:
    none = detected(None, 0.0, "no se ve")
    fields = dict(
        product_type=detected("Auriculares inalámbricos"),
        category_hint=detected("Auriculares", 0.9),
        brand=detected("Sony"),
        license=none,
        model=detected("WH-1000XM5"),
        series_number=none,
        unbranded=False,
        variant=none,
        version=none,
        color=detected("Negro", 0.9),
        size=none,
        capacity=none,
        model_number=detected("WH1000XM5/B"),
        product_code=none,
        barcode=none,
        accessories=["Estuche", "Cable USB-C"],
        features=["Cancelación de ruido"],
        condition=condition or assessment(),
        same_product_in_all_images=True,
        notes_for_reviewer="",
    )
    fields.update(overrides)
    return VisionResult(**fields)
