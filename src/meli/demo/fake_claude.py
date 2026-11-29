"""Claude simulado para la demo: responde según el agente (se reconoce por su prompt de sistema).

Las respuestas siguen los esquemas reales (VisionResult, GroupingResult, report_prices, ListingTexts,
AnswerDraft), así que el código del proyecto las procesa igual que a las de la API.
"""

import json

import anthropic
import httpx2
from anthropic import DefaultHttpxClient

from meli.agents.answers import AnswerDraft
from meli.agents.grouping import GroupingResult, PhotoGroup
from meli.agents.schemas import ConditionAssessment, Defect, Detected, VisionResult
from meli.listing.agent import ListingTexts


def _d(value, confidence=0.95, evidence="se lee en la caja (demo)"):
    return Detected(value=value, confidence=confidence if value else 0.0,
                    evidence=evidence if value else "no se ve (demo)")


def _vision(kind: str) -> VisionResult:
    none = _d(None)
    base = dict(category_hint=none, license=none, series_number=none, variant=none, version=none, color=none,
                size=none, capacity=none, model_number=none, product_code=none, barcode=none, accessories=[],
                features=[], same_product_in_all_images=True, notes_for_reviewer="")
    if kind == "funko":
        base.update(product_type=_d("Figura de vinilo"), brand=_d("Funko"), license=_d("DC"), model=_d("Batman"),
                    series_number=_d("01"), unbranded=False, features=["Caja original"],
                    condition=ConditionAssessment(suggested="new", confidence=0.9, cosmetic_grade="sin_uso",
                                                  packaging="sellado", signals=[], defects=[],
                                                  reasoning="Caja sellada, sin marcas de uso (demo)."))
    elif kind == "sony":
        base.update(product_type=_d("Auriculares inalámbricos"), brand=_d("Sony"), model=_d("WH-1000XM5"),
                    color=_d("Negro", 0.9), unbranded=False, accessories=["Estuche", "Cable USB-C"],
                    features=["Cancelación de ruido"],
                    condition=ConditionAssessment(suggested="used", confidence=0.85, cosmetic_grade="muy_bueno",
                                                  packaging="no_visible", signals=[],
                                                  defects=[Defect(description="leve marca en la vincha", severity="leve",
                                                                  image_index=2)],
                                                  reasoning="Uso leve, una marca chica en la vincha (demo)."))
    elif kind == "taza":
        base.update(product_type=_d("Taza de cerámica"), brand=_d(None), model=_d(None), unbranded=True,
                    features=["Hecha a mano"],
                    condition=ConditionAssessment(suggested="new", confidence=0.9, cosmetic_grade="sin_uso",
                                                  packaging="sin_caja", signals=[], defects=[],
                                                  reasoning="Sin marcas de uso (demo)."))
    else:  # mesa de luz sin marca
        base.update(product_type=_d("Mesa de luz"), brand=_d(None), model=_d(None), unbranded=True,
                    features=["Un cajón", "Madera"],
                    condition=ConditionAssessment(suggested="unknown", confidence=0.4, cosmetic_grade="bueno",
                                                  packaging="no_visible", signals=[], defects=[],
                                                  reasoning="No se puede saber el estado solo con la foto (demo)."))
    return VisionResult(**base)


def _message(content: list[dict], stop: str = "end_turn", searches: int = 0) -> dict:
    usage = {"input_tokens": 3200, "output_tokens": 600, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    if searches:
        usage["server_tool_use"] = {"web_search_requests": searches}
    return {"id": "msg_demo", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop, "stop_sequence": None, "usage": usage}


def _text(model) -> dict:
    return _message([{"type": "text", "text": model.model_dump_json()}])


def _research(prompt: str) -> dict:
    if "Taza" in prompt:
        obs = [("Ceramica del Sur", "https://demo.example/taza-1", "Taza artesanal de ceramica", 9500, "new"),
               ("Mercadito Deco", "https://demo.example/taza-2", "Taza de ceramica hecha a mano", 12000, "new")]
        similar = True
    elif "Mesa de luz" in prompt or "Sin marca" in prompt:
        obs = [("Muebles Palermo", "https://demo.example/mesa-pino-1", "Mesa de luz de pino 1 cajón", 95000, "used"),
               ("Deco Sur", "https://demo.example/mesa-pino-2", "Mesa de luz pino natural", 120000, "new"),
               ("Casa Roble", "https://demo.example/mesa-pino-3", "Mesita de noche pino", 88000, "used")]
        similar = True
    else:
        obs = [("Tienda Audio", "https://demo.example/sony-xm5-a", "Sony WH-1000XM5 Negro", 690000, "new"),
               ("Electro Centro", "https://demo.example/sony-xm5-b", "Sony WH-1000XM5", 650000, "new"),
               ("Usados Ya", "https://demo.example/sony-xm5-usado", "Sony WH-1000XM5 usado", 420000, "used")]
        similar = False
    report = {
        "observations": [{"source": s, "url": u, "product_title": t, "price": p, "currency": "ARS", "is_argentina": True,
                          "condition": c, "exact_match": not similar, "similar": similar,
                          "mismatch_reason": "Artículo parecido (demo)" if similar else None} for s, u, t, p, c in obs],
        "specs": [], "attributes": [],
        "summary": "Precios de ejemplo de la demo: tiendas argentinas inventadas, nada es real.",
    }
    results = [{"type": "web_search_result", "url": u, "title": t, "encrypted_content": "x", "page_age": None}
               for _, u, t, _, _ in obs]
    return _message([
        {"type": "server_tool_use", "id": "srvtoolu_demo", "name": "web_search", "input": {"query": "demo"}},
        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_demo", "content": results},
        {"type": "tool_use", "id": "toolu_demo", "name": "report_prices", "input": report},
    ], stop="tool_use", searches=2)


def _grouping(body: dict) -> dict:
    count = sum(1 for c in body["messages"][0]["content"] if c.get("type") == "image")
    group = PhotoGroup(product_type="Taza de cerámica", brand=None, model=None, description="Taza de cerámica artesanal",
                       image_indices=list(range(1, count + 1)), quantity=1, confidence=0.9,
                       reasoning="Las fotos muestran la misma taza (demo).", existing_product_id=None)
    return _text(GroupingResult(groups=[group], unassigned=[]))


def handler(request: httpx2.Request) -> httpx2.Response:
    body = json.loads(request.content)
    system = body.get("system") if isinstance(body.get("system"), str) else json.dumps(body.get("system"))
    prompt = json.dumps(body.get("messages"), ensure_ascii=False)
    if "especialista en identificar productos" in system:
        kind = ("funko" if "demo-funko" in prompt else "sony" if "demo-sony" in prompt
                else "mesa" if "demo-mesa" in prompt else "taza")
        return httpx2.Response(200, json=_text(_vision(kind)))
    if "investigador de precios" in system:
        return httpx2.Response(200, json=_research(prompt))
    if "redactor de publicaciones" in system:
        name = ("Figura Funko Pop DC Batman 01" if "Funko" in prompt else "Auriculares Sony WH-1000XM5 Negro"
                if "Sony" in prompt else "Taza de Cerámica Artesanal" if "Taza" in prompt else "Mesa de Luz de Pino con Cajón")
        return httpx2.Response(200, json=_text(ListingTexts(
            names=[name, name.replace("con Cajón", "")], best=0,
            description=f"{name}.\n\nCARACTERÍSTICAS\n- Datos tomados de las fotos y del catálogo (demo).")))
    if "atiende las preguntas" in system:
        return httpx2.Response(200, json=_text(AnswerDraft(
            answer="¡Hola! Sí, hacemos envíos a todo el país por Mercado Envíos; el costo exacto lo ves en la "
                   "publicación al poner tu código postal. ¡Saludos!", answerable=True, missing=None)))
    if "agrupar" in system.lower() or "fotos sueltas" in system.lower() or "grupos" in system.lower():
        return httpx2.Response(200, json=_grouping(body))
    return httpx2.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": "demo"}})


def client(settings=None) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key="demo", max_retries=0,
                               http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
