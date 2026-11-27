"""Fotos listas para subir a Mercado Libre.

Según la documentación oficial ("Imágenes en publicaciones"): JPG/JPEG/PNG de hasta 10 MB,
recomendado 1200 x 1200 px y máximo 1920 x 1920 px. Cada foto se vuelve a codificar como JPEG:
- se gira según la orientación EXIF (las fotos del celular vienen giradas);
- se eliminan los metadatos EXIF, que pueden incluir la ubicación GPS de tu casa;
- se reduce a 1920 px como máximo; nunca se agranda.
"""

import io
from pathlib import Path

from PIL import Image, ImageOps

try:  # fotos HEIC del iPhone
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover
    pass

MAX_SIDE = 1920
JPEG_QUALITY = 90


def prepare_for_upload(path: Path) -> bytes:
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        # Sin exif ni info: Pillow no copia metadatos si no se los pasa explícitamente
        img.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        return out.getvalue()
