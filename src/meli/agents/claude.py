"""Llamada estructurada a Claude compartida por los agentes (visión, agrupamiento, ...)."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Generic, TypeVar

import anthropic
import pydantic

from meli.ingest.images import PreparedImage

log = logging.getLogger(__name__)

T = TypeVar("T", bound=pydantic.BaseModel)


class AgentError(Exception):
    """Un agente no pudo completar su tarea; el motivo es apto para mostrar al usuario."""


@dataclass(frozen=True)
class AgentOutcome(Generic[T]):
    result: T
    model: str
    input_tokens: int | None
    output_tokens: int | None
    request_id: str | None


def image_blocks(images: list[PreparedImage]) -> list[dict]:
    """Cada imagen precedida por su número, para que el modelo pueda referirse a ella."""
    blocks: list[dict] = []
    for index, image in enumerate(images, start=1):
        blocks.append({"type": "text", "text": f"Imagen {index} ({image.filename}):"})
        blocks.append(
            {"type": "image", "source": {"type": "base64", "media_type": image.media_type, "data": image.data_b64}}
        )
    return blocks


# Parámetros comunes a todas las llamadas: si un clasificador de seguridad rechaza por error,
# la API reintenta en el modelo recomendado dentro de la misma llamada.
FALLBACK_KWARGS = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


@contextmanager
def api_errors(model: str) -> Iterator[None]:
    """Traduce los errores del SDK a AgentError con un mensaje en español que dice qué hacer."""
    try:
        yield
    except pydantic.ValidationError as exc:
        # El SDK valida el JSON al parsear: falla si la respuesta se cortó (max_tokens) o vino mal formada
        raise AgentError("La respuesta del modelo quedó incompleta o no es válida. Probá con menos fotos.") from exc
    except anthropic.AuthenticationError as exc:
        raise AgentError("La API key de Anthropic no es válida. Revisá ANTHROPIC_API_KEY (./meli setup).") from exc
    except anthropic.PermissionDeniedError as exc:
        raise AgentError(f"La API key no tiene permiso para usar {model}.") from exc
    except anthropic.RateLimitError as exc:
        raise AgentError("Límite de uso de la API de Anthropic alcanzado. Probá de nuevo en unos minutos.") from exc
    except anthropic.BadRequestError as exc:
        raise AgentError(f"La API de Anthropic rechazó el pedido: {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise AgentError(f"Error de la API de Anthropic ({exc.status_code}). Probá de nuevo más tarde.") from exc
    except anthropic.APIConnectionError as exc:
        raise AgentError("No hay conexión con la API de Anthropic.") from exc


def parse_structured(
    client: anthropic.Anthropic,
    *,
    model: str,
    effort: str,
    system: str,
    content: list[dict],
    output_format: type[T],
    task: str,
) -> AgentOutcome[T]:
    with api_errors(model):
        response = client.beta.messages.parse(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_format=output_format,
            output_config={"effort": effort},
            **FALLBACK_KWARGS,
        )

    if response.stop_reason == "refusal":
        raise AgentError("El modelo no analizó estas fotos (rechazo de seguridad). Revisalas manualmente.")
    if response.stop_reason == "max_tokens":
        raise AgentError("La respuesta del modelo quedó incompleta. Probá con menos fotos.")
    if response.parsed_output is None:
        raise AgentError("El modelo no devolvió un resultado válido.")

    usage = response.usage
    log.info(
        "agent_call_ok",
        extra={
            "task": task,
            "model": response.model,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
        },
    )
    return AgentOutcome(
        result=response.parsed_output,
        model=response.model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        request_id=getattr(response, "_request_id", None),
    )
