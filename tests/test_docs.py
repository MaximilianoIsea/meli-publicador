"""La documentación de los agentes tiene que coincidir con el código."""

from pathlib import Path

import pytest

from meli.agents.answers import SYSTEM_PROMPT as ANSWER_PROMPT
from meli.agents.grouping import SYSTEM_PROMPT as GROUPING_PROMPT
from meli.agents.research import SYSTEM_PROMPT as RESEARCH_PROMPT
from meli.agents.vision import SYSTEM_PROMPT as VISION_PROMPT
from meli.listing.agent import SYSTEM_PROMPT as LISTING_PROMPT

DOCS = Path(__file__).parent.parent / "docs"


@pytest.mark.smoke
@pytest.mark.parametrize("filename", ["AGENTES.md", "PROMPT_GENERICO.md"])
def test_docs_contain_the_exact_system_prompts(filename):
    doc = (DOCS / filename).read_text(encoding="utf-8")
    assert VISION_PROMPT in doc, f"El prompt del Vision Agent cambió: actualizá docs/{filename}"
    assert GROUPING_PROMPT in doc, f"El prompt del Grouping Agent cambió: actualizá docs/{filename}"
    assert RESEARCH_PROMPT in doc, f"El prompt del Research Agent cambió: actualizá docs/{filename}"
    assert LISTING_PROMPT in doc, f"El prompt del Listing Agent cambió: actualizá docs/{filename}"
    assert ANSWER_PROMPT in doc, f"El prompt del Answer Agent cambió: actualizá docs/{filename}"
