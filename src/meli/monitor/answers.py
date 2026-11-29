"""Respuestas sugeridas a preguntas de compradores.

- Datos solo de la API de Mercado Libre (la verdad de la publicación) y, si la creó el sistema, las
  notas del vendedor (nunca el costo).
- El borrador pasa por los mismos controles que la descripción: sin datos de contacto ni links
  (Mercado Libre bloquea esas respuestas) y con largo máximo.
- Nada se envía solo: la respuesta la manda el vendedor, editada o tal cual.
"""

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from meli.agents.answers import AnswerAgent
from meli.agents.claude import AgentError
from meli.db.models import Listing, MonitoredItem, Product, QuestionDraft
from meli.listing.rules import description_problems
from meli.monitor.api import MonitorAPI

log = logging.getLogger(__name__)
MAX_ANSWER = 2000
CONDITION = {"new": "nuevo", "used": "usado", "refurbished": "reacondicionado", "not_specified": "sin especificar"}


class AnswerError(Exception):
    pass


@dataclass
class Suggestion:
    question_id: int
    draft: str
    answerable: bool
    missing: str | None
    warnings: list[str]


class AnswerService:
    def __init__(self, sessions: sessionmaker[Session], api: MonitorAPI, agent: AnswerAgent | None):
        self._sessions = sessions
        self._api = api
        self._agent = agent

    def facts(self, item_id: str) -> dict:
        item = self._api.item(item_id)
        price = (self._api.sale_price(item_id) or {}).get("amount") or item.get("price")
        shipping = item.get("shipping") or {}
        facts = {
            "nombre": item.get("family_name") or item.get("title"),
            "estado": CONDITION.get(item.get("condition"), item.get("condition")),
            "precio": price,
            "disponibles": item.get("available_quantity"),
            "garantía": item.get("warranty") or "sin dato",
            "envío": {"Mercado Envíos": shipping.get("mode") == "me2", "envío gratis": bool(shipping.get("free_shipping")),
                      "retiro en persona": bool(shipping.get("local_pick_up"))},
            "ficha técnica": {a["name"]: a.get("value_name") for a in item.get("attributes") or [] if a.get("value_name")},
            "descripción": self._api.item_description(item_id)[:4000],
        }
        with self._sessions() as session:
            monitored = session.get(MonitoredItem, item_id)
            if monitored and monitored.listing_id:
                product = session.get(Product, session.get(Listing, monitored.listing_id).product_id)
                notes = (product.seller_notes or {}).get("agent_text")  # agent_text nunca incluye el costo
                if notes:
                    facts["notas del vendedor"] = notes
        return facts

    def suggest(self, item_id: str, question_id: int) -> Suggestion:
        if self._agent is None:
            raise AnswerError("Para sugerir respuestas falta la API key de Anthropic: ./meli setup")
        question = next((q for q in self._api.unanswered_questions(item_id) if int(q["id"]) == int(question_id)), None)
        if question is None:
            raise AnswerError("Esa pregunta ya no está sin responder.")
        previous = [{"pregunta": q.get("text"), "respuesta": (q.get("answer") or {}).get("text")}
                    for q in self._api.answered_questions(item_id) if (q.get("answer") or {}).get("text")]
        try:
            outcome = self._agent.suggest(question.get("text") or "", self.facts(item_id), previous)
        except AgentError as exc:
            raise AnswerError(str(exc)) from exc
        draft = outcome.result.answer.strip()[:MAX_ANSWER]
        warnings = [f"La respuesta {p}." for p in description_problems(draft)]
        if not outcome.result.answerable:
            warnings.append(f"Falta un dato: {outcome.result.missing or 'completá lo que está entre corchetes'}.")
        with self._sessions.begin() as session:
            row = session.get(QuestionDraft, question_id) or QuestionDraft(question_id=question_id, item_id=item_id)
            row.question, row.draft, row.answerable = question.get("text") or "", draft, outcome.result.answerable
            row.missing, row.warnings, row.status = outcome.result.missing, warnings, "borrador"
            row.model, row.input_tokens, row.output_tokens = outcome.model, outcome.input_tokens, outcome.output_tokens
            session.merge(row)
        log.info("answer_suggested", extra={"item_id": item_id, "answerable": outcome.result.answerable})
        return Suggestion(question_id, draft, outcome.result.answerable, outcome.result.missing, warnings)

    def check(self, text: str) -> list[str]:
        """Controles antes de enviar: lo que Mercado Libre bloquearía."""
        problems = [f"La respuesta {p}." for p in description_problems(text)]
        if "[" in text and "]" in text:
            problems.append("Todavía tiene un [dato] para completar.")
        if len(text) > MAX_ANSWER:
            problems.append(f"Supera los {MAX_ANSWER} caracteres.")
        return problems

    def mark_sent(self, question_id: int, text: str) -> None:
        with self._sessions.begin() as session:
            row = session.get(QuestionDraft, question_id)
            if row is not None:
                row.status, row.sent_text = "enviada", text

    def drafts(self, item_id: str) -> dict[int, QuestionDraft]:
        with self._sessions() as session:
            return {d.question_id: d for d in session.query(QuestionDraft).filter_by(item_id=item_id)}
