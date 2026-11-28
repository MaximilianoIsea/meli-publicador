"""Inspección de calidad de las fotos y preparación para el modelo de visión.

Límites de Mercado Libre (doc "Trabajar con imágenes"):
- mínimo 500 px (no agranda imágenes más chicas),
- recomendado 1200 x 1200 px,
- hasta 10 MB por archivo.
"""

import base64
import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path

from meli.ingest.barcodes import read_gtin
from PIL import Image, ImageFilter, ImageOps, ImageStat, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()  # fotos de iPhone (.heic)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}

MELI_MIN_SIDE = 500
MELI_RECOMMENDED_SIDE = 1200
MELI_MAX_BYTES = 10 * 1024 * 1024
VISION_MAX_SIDE = 1568  # más resolución no mejora el análisis y encarece la llamada

# Códigos de problema (se guardan en la base y se muestran traducidos)
ISSUE_UNREADABLE = "no_se_pudo_leer"
ISSUE_TOO_SMALL = "resolucion_insuficiente"
ISSUE_LOW_RES = "resolucion_mejorable"
ISSUE_TOO_LARGE = "archivo_mayor_10mb"
ISSUE_BLURRY = "posible_desenfoque"
ISSUE_DUPLICATE = "foto_repetida"

ISSUE_LABELS = {
    ISSUE_UNREADABLE: "No se pudo abrir el archivo",
    ISSUE_TOO_SMALL: f"Menos de {MELI_MIN_SIDE} px: Mercado Libre no la acepta",
    ISSUE_LOW_RES: f"Menos de {MELI_RECOMMENDED_SIDE} px: se acepta, pero no permite zoom",
    ISSUE_TOO_LARGE: "Pesa más de 10 MB: se va a recomprimir al publicar",
    ISSUE_BLURRY: "Parece desenfocada",
    ISSUE_DUPLICATE: "Es la misma foto que otra de la carpeta",
}

# Problemas que impiden usar la foto
BLOCKING_ISSUES = {ISSUE_UNREADABLE, ISSUE_TOO_SMALL, ISSUE_DUPLICATE}

_LAPLACIAN = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


@dataclass
class ImageReport:
    filename: str
    sha256: str
    size_bytes: int
    width: int | None = None
    height: int | None = None
    format: str | None = None
    sharpness: float | None = None
    dhash: str | None = None
    barcode: str | None = None  # EAN/UPC leído localmente (gratis)
    issues: list[str] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return not BLOCKING_ISSUES.intersection(self.issues)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sharpness_score(img: Image.Image) -> float:
    """Varianza del Laplaciano: valores bajos indican una foto borrosa."""
    gray = ImageOps.exif_transpose(img).convert("L")
    gray.thumbnail((512, 512))
    edges = gray.filter(_LAPLACIAN)
    w, h = edges.size
    # El borde de la imagen filtrada tiene artefactos que inflan el puntaje
    return ImageStat.Stat(edges.crop((2, 2, max(3, w - 2), max(3, h - 2)))).var[0]


def dhash(img: Image.Image) -> str:
    """Hash perceptual de 64 bits: fotos casi iguales (recortadas, recomprimidas) dan hashes cercanos."""
    small = ImageOps.exif_transpose(img).convert("L").resize((9, 8), Image.Resampling.LANCZOS)
    pixels = list(small.getdata())
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (pixels[row * 9 + col] > pixels[row * 9 + col + 1])
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def inspect_image(path: Path, blur_threshold: float) -> ImageReport:
    report = ImageReport(filename=path.name, sha256=file_sha256(path), size_bytes=path.stat().st_size)
    if report.size_bytes > MELI_MAX_BYTES:
        report.issues.append(ISSUE_TOO_LARGE)
    try:
        with Image.open(path) as img:
            report.format = img.format
            oriented = ImageOps.exif_transpose(img)
            report.width, report.height = oriented.size
            report.sharpness = round(sharpness_score(img), 1)
            report.dhash = dhash(img)
            report.barcode = read_gtin(oriented)
    except (UnidentifiedImageError, OSError, ValueError):
        report.issues.append(ISSUE_UNREADABLE)
        return report

    short_side = min(report.width, report.height)
    if short_side < MELI_MIN_SIDE:
        report.issues.append(ISSUE_TOO_SMALL)
    elif short_side < MELI_RECOMMENDED_SIDE:
        report.issues.append(ISSUE_LOW_RES)
    if report.sharpness < blur_threshold:
        report.issues.append(ISSUE_BLURRY)
    return report


@dataclass(frozen=True)
class PreparedImage:
    filename: str
    media_type: str
    data_b64: str


def prepare_for_vision(path: Path, max_side: int = VISION_MAX_SIDE) -> PreparedImage:
    """Orienta según EXIF, reduce a `max_side` y convierte a JPEG."""
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
    return PreparedImage(path.name, "image/jpeg", base64.standard_b64encode(buf.getvalue()).decode("ascii"))
