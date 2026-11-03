"""Comparación entre lo detectado en las fotos y los productos del catálogo de Mercado Libre.

Asociar una publicación a un producto de catálogo equivocado genera reclamos y puede
suspender la cuenta (doc "Publicar en catálogo"). Por eso el criterio es estricto:

- "exacto": un único candidato que coincide por código de barras, o por marca y modelo
  sin ningún dato en contra y con todas las variantes vistas confirmadas.
- "probable": coincide marca y modelo, pero alguna variante (capacidad, color...) no se
  pudo verificar. Requiere confirmación humana.
- "ambiguo": varios candidatos igual de compatibles.
- "sin_coincidencia": ninguno es compatible.

Un dato en contra (otra marca, otro modelo, otro color) descarta al candidato.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field

EXACT = "exacto"
PROBABLE = "probable"
AMBIGUOUS = "ambiguo"
NO_MATCH = "sin_coincidencia"
NOT_APPLICABLE = "no_aplica"  # artículo sin marca: no existe en el catálogo

MATCH_LABELS = {
    EXACT: "Coincidencia exacta",
    PROBABLE: "Coincidencia probable (confirmar)",
    AMBIGUOUS: "Varios candidatos posibles",
    NO_MATCH: "Sin coincidencia en el catálogo",
    NOT_APPLICABLE: "No aplica (artículo sin marca)",
}

# Variantes que se buscan como texto en el nombre y los atributos del candidato
_TEXT_VARIANTS = {"capacity": "capacidad", "size": "tamaño", "version": "versión", "variant": "variante"}


def norm(text: str | None) -> str:
    """'WH-1000XM5 ' -> 'wh1000xm5'; sin tildes, solo letras y números."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]", "", text)


def _values(candidate: dict, *ids: str) -> list[str]:
    return [a.get("value_name") or "" for a in candidate.get("attributes") or [] if a.get("id") in ids]


@dataclass
class CandidateEvaluation:
    product_id: str
    name: str
    domain_id: str | None
    listing_strategy: str | None
    score: float = 0.0
    matched: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)

    @property
    def compatible(self) -> bool:
        return not self.conflicts

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class MatchResult:
    level: str
    best: CandidateEvaluation | None
    candidates: list[CandidateEvaluation]
    reasons: list[str]


def evaluate(candidate: dict, seen: dict[str, str | None], by_gtin: bool) -> CandidateEvaluation:
    """`seen`: datos de las fotos (brand, model, model_number, color, capacity, size, version, variant)."""
    ev = CandidateEvaluation(
        product_id=candidate.get("id", ""),
        name=candidate.get("name", ""),
        domain_id=candidate.get("domain_id"),
        listing_strategy=(candidate.get("settings") or {}).get("listing_strategy"),
    )
    haystack = norm(" ".join([ev.name, *(a.get("value_name") or "" for a in candidate.get("attributes") or [])]))

    if by_gtin:
        ev.matched.append("código de barras")
        ev.score += 3

    brand = seen.get("brand")
    cand_brands = _values(candidate, "BRAND")
    if brand and cand_brands:
        if norm(brand) in {norm(b) for b in cand_brands}:
            ev.matched.append("marca")
            ev.score += 1
        else:
            ev.conflicts.append(f"marca: fotos '{brand}' vs catálogo '{cand_brands[0]}'")

    # Número de colección (Funko Pop #128): identifica el producto dentro de la marca
    series = seen.get("series_number")
    series_matched = False
    if series:
        digits = re.sub(r"\D", "", series)
        names = " ".join([ev.name, *_values(candidate, "MODEL", "ALPHANUMERIC_MODEL", "COLLECTION_NUMBER")])
        numbers_in_name = re.findall(r"#\s?(\d+)", ev.name)
        if digits and re.search(rf"(?<!\d){digits}(?!\d)", names):
            ev.matched.append("número de colección")
            ev.score += 2
            series_matched = True
        elif digits and numbers_in_name:
            ev.conflicts.append(f"número: fotos #{digits} vs catálogo #{numbers_in_name[0]}")

    models = [m for m in (seen.get("model"), seen.get("model_number"), series) if m]
    cand_models = _values(candidate, "MODEL", "ALPHANUMERIC_MODEL")
    if models:
        if cand_models:
            # Con atributo de modelo se exige igualdad: "iPhone 13" no es "iPhone 13 Pro"
            if {norm(m) for m in models} & {norm(c) for c in cand_models}:
                ev.matched.append("modelo")
                ev.score += 2
            elif series_matched:
                # El catálogo de coleccionables tiene el Modelo mal cargado ("Pop"); con el número
                # coincidente no se descarta, pero nunca llega a "exacto"
                ev.matched.append("modelo")
                ev.unverified.append(f"modelo (catálogo dice '{cand_models[0]}')")
            else:
                ev.conflicts.append(f"modelo: fotos '{models[0]}' vs catálogo '{cand_models[0]}'")
        elif any(len(norm(m)) >= 4 and norm(m) in haystack for m in models):
            # Sin atributo de modelo solo hay coincidencia de texto: "iphone13" está dentro de
            # "iphone13pro". Nunca alcanza para "exacto": queda como probable, para confirmar.
            ev.matched.append("modelo")
            ev.unverified.append("modelo exacto (el catálogo no tiene el atributo Modelo)")
            ev.score += 1.5

    color = seen.get("color")
    cand_colors = _values(candidate, "COLOR", "MAIN_COLOR")
    if color:
        if not cand_colors:
            ev.unverified.append("color")
        elif norm(color) in {norm(c) for c in cand_colors}:
            ev.matched.append("color")
            ev.score += 0.5
        else:
            ev.conflicts.append(f"color: fotos '{color}' vs catálogo '{cand_colors[0]}'")

    for key, label in _TEXT_VARIANTS.items():
        value = seen.get(key)
        if not value:
            continue
        if norm(value) and norm(value) in haystack:
            ev.matched.append(label)
            ev.score += 0.5
        else:
            ev.unverified.append(label)
    return ev


def match(candidates: list[dict], seen: dict[str, str | None], by_gtin: bool) -> MatchResult:
    evaluations = sorted(
        (evaluate(c, seen, by_gtin) for c in candidates), key=lambda e: e.score, reverse=True
    )
    identified = [
        e for e in evaluations
        if e.compatible and ("código de barras" in e.matched or {"marca", "modelo"} <= set(e.matched)
                             or ("modelo" in e.matched and not seen.get("brand")))
    ]

    if not evaluations:
        return MatchResult(NO_MATCH, None, [], ["No se encontró el producto en el catálogo de Mercado Libre."])
    if not identified:
        best = evaluations[0]
        detail = "; ".join(best.conflicts) if best.conflicts else "faltan marca o modelo para confirmarlo"
        return MatchResult(
            NO_MATCH, None, evaluations,
            [f"Ningún producto del catálogo coincide con las fotos (el más parecido, '{best.name}': {detail})."],
        )

    top = identified[0]
    tied = [e for e in identified[1:] if top.score - e.score < 0.5]
    if tied:
        names = ", ".join(f"'{e.name}'" for e in [top, *tied][:4])
        return MatchResult(
            AMBIGUOUS, None, evaluations,
            [f"Hay varios productos del catálogo posibles: {names}. Agregá una foto que muestre "
             "la variante (capacidad, color, etiqueta) o el código de barras."],
        )
    if top.unverified:
        return MatchResult(
            PROBABLE, top, evaluations,
            [f"Probablemente es '{top.name}', pero no se pudo verificar: {', '.join(top.unverified)}. Confirmalo."],
        )
    return MatchResult(EXACT, top, evaluations, [])
