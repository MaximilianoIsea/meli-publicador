"""Calidad estimada de la publicación ANTES de publicar (código, sin IA).

Mercado Libre mide la calidad recién publicada (/item/{id}/performance: Básica, Estándar o
Profesional). Esta estimación usa lo mismo que sabemos antes: ficha técnica completa, fotos,
código universal y descripción. En la Fase 6 se compara con el puntaje real para calibrarla.
"""

LEVELS = ((80, "Profesional"), (50, "Estándar"), (0, "Básica"))
IDEAL_PICTURES = 6
ZOOM_SIDE = 1200


def estimate(payload: dict, category_attributes: list[dict], pictures: list, description: str) -> dict:
    sent = {a["id"] for a in payload.get("attributes", [])}
    relevant = [a for a in category_attributes
                if not (a.get("tags") or {}).get("hidden") and not (a.get("tags") or {}).get("read_only")
                and ((a.get("tags") or {}).get("required") or (a.get("tags") or {}).get("catalog_required")
                     or a.get("relevance") == 1)]
    filled = [a for a in relevant if a["id"] in sent]
    missing = [a["name"] for a in relevant if a["id"] not in sent]
    score, todo = 0.0, []

    ratio = len(filled) / len(relevant) if relevant else 1.0
    score += 40 * ratio
    if missing:
        todo.append("Completar la ficha: " + ", ".join(missing[:6]) + ("…" if len(missing) > 6 else ""))

    score += 25 * min(len(pictures), IDEAL_PICTURES) / IDEAL_PICTURES
    if len(pictures) < IDEAL_PICTURES:
        todo.append(f"Sumar fotos: hay {len(pictures)}, lo ideal son {IDEAL_PICTURES} o más (frente, dorso, laterales, detalles).")
    cover = pictures[0] if pictures else None
    if cover is not None and min(cover.width or 0, cover.height or 0) >= ZOOM_SIDE:
        score += 10
    else:
        todo.append(f"Portada de {ZOOM_SIDE} px o más por lado (permite zoom).")

    if sent & {"GTIN", "EMPTY_GTIN_REASON"}:
        score += 10
    else:
        todo.append("Cargar el código universal (código de barras).")

    if len(description) >= 300:
        score += 15
    else:
        todo.append("Una descripción más completa (300 caracteres o más).")

    score = round(score)
    level = next(name for threshold, name in LEVELS if score >= threshold)
    return {"score": score, "level": level, "todo": todo}
