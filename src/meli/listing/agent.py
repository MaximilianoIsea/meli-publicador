"""Listing Agent: redacta el nombre de la publicación y la descripción a partir de datos ya verificados.

No investiga ni completa datos: recibe solo lo confirmado (fotos con confianza suficiente, catálogo,
búsqueda web con URL verificada y lo que declaró el vendedor). El estado y los defectos los agrega
el código al final de la descripción, así nunca se omiten.
"""

import json

import anthropic
from pydantic import BaseModel, Field

from meli.agents.claude import AgentOutcome, parse_structured

SYSTEM_PROMPT = """\
Sos redactor de publicaciones de Mercado Libre Argentina. Con los datos que te paso, escribí el \
nombre de la publicación y la descripción.

Reglas del nombre (names):
- Proponé 2 o 3 opciones y elegí la mejor en best (posición desde 0).
- Estructura: Producto + Marca + Modelo + especificaciones que ayuden a identificarlo \
(ej.: "Figura Funko Pop Marvel War Machine 128"). Debe entrar en el largo máximo que te indico.
- Sin estado (nuevo, usado, caja abierta), envío, cuotas, stock, ofertas ni garantía.
- Sin signos de puntuación ni símbolos; palabras separadas por espacios.
- La licencia o franquicia (Marvel, DC...) va solo si es parte del nombre oficial del producto. \
Nunca nombres otras marcas.

Reglas de la descripción (description):
- Texto plano en español rioplatense neutro y profesional: sin HTML, emojis, negritas ni links.
- Usá solo los datos que te paso. Si un dato no está, no lo menciones ni lo supongas.
- Estructura: un párrafo breve que presente el producto y una lista con guiones de las \
características confirmadas. Si hay accesorios incluidos, una sección INCLUYE.
- No escribas el estado ni los defectos: se agregan aparte, tal como los informó la revisión.
- Sin precio, envío, medios de pago, stock, datos de contacto ni promesas que no estén en los datos.
- Máximo 1200 caracteres.\
"""


class ListingTexts(BaseModel):
    names: list[str] = Field(description="2 o 3 nombres posibles para la publicación")
    best: int = Field(description="Posición del mejor nombre en names, desde 0")
    description: str = Field(description="Descripción en texto plano, sin el estado del artículo")


class ListingAgent:
    def __init__(self, client: anthropic.Anthropic, *, model: str, effort: str):
        self._client = client
        self._model = model
        self._effort = effort

    def write(self, facts: dict, max_name_length: int) -> AgentOutcome[ListingTexts]:
        content = [{
            "type": "text",
            "text": (
                f"Largo máximo del nombre: {max_name_length} caracteres.\n\n"
                f"Datos verificados del producto:\n<datos>\n{json.dumps(facts, ensure_ascii=False, indent=1)}\n</datos>"
            ),
        }]
        return parse_structured(
            self._client,
            model=self._model,
            effort=self._effort,
            system=SYSTEM_PROMPT,
            content=content,
            output_format=ListingTexts,
            task="listing",
        )
