import pytest

from helpers import assessment, detected, vision_result
from meli.agents.condition import ConditionPolicy, identification_review_reasons, overall_confidence

policy = ConditionPolicy(new_min_confidence=0.85, used_min_confidence=0.6)


# --- sin declaración del vendedor: decide la evidencia de las fotos --------
def test_sealed_box_with_high_confidence_is_new():
    d = policy.decide(assessment("new", 0.95, grade="sin_uso", packaging="sellado"), declared=None)
    assert d.condition == "new"
    assert d.source == "fotos"
    assert not d.needs_review


@pytest.mark.smoke
def test_pristine_but_unsealed_is_not_assumed_new():
    d = policy.decide(assessment("new", 0.95, grade="como_nuevo", packaging="abierto_completo"), declared=None)
    assert d.condition is None
    assert "caja sellada" in d.review_reasons[0]


def test_new_with_low_confidence_needs_review():
    d = policy.decide(assessment("new", 0.7, packaging="sellado"), declared=None)
    assert d.condition is None and d.needs_review


def test_used_with_enough_confidence_is_used():
    d = policy.decide(assessment("used", 0.8), declared=None)
    assert d.condition == "used"
    assert not d.needs_review


def test_used_with_low_confidence_needs_review():
    d = policy.decide(assessment("used", 0.4), declared=None)
    assert d.condition is None and d.needs_review


@pytest.mark.smoke
def test_refurbished_is_never_accepted_from_photos_alone():
    d = policy.decide(assessment("refurbished", 0.99), declared=None)
    assert d.condition is None
    assert "reacondicionado" in d.review_reasons[0]


def test_unknown_needs_review():
    d = policy.decide(assessment("unknown", 0.2, grade="no_determinable", packaging="no_visible"), declared=None)
    assert d.condition is None and d.needs_review


def test_unused_with_open_box_is_open_box():
    d = policy.decide(assessment("open_box", 0.9, grade="sin_uso", packaging="abierto_completo"), declared=None)
    assert d.condition == "open_box"
    assert not d.needs_review


def test_open_box_with_signs_of_use_needs_review():
    d = policy.decide(assessment("open_box", 0.9, grade="muy_bueno", packaging="abierto_completo"), declared=None)
    assert d.condition is None
    assert "rastros de uso" in d.review_reasons[0]


def test_unsealed_new_suggests_open_box():
    d = policy.decide(assessment("new", 0.95, grade="sin_uso", packaging="abierto_completo"), declared=None)
    assert "caja abierta" in d.review_reasons[0]


# --- con declaración del vendedor -------------------------------------------
def test_seller_declaration_wins_when_consistent():
    d = policy.decide(assessment("used", 0.9), declared="used")
    assert d.condition == "used" and d.source == "vendedor"
    assert not d.needs_review


def test_declared_new_but_photos_show_use_needs_review():
    d = policy.decide(assessment("used", 0.85, reasoning="desgaste en las almohadillas"), declared="new")
    assert d.condition == "new"
    assert d.needs_review
    assert "desgaste en las almohadillas" in d.review_reasons[0]


def test_declared_new_with_visible_defects_needs_review():
    d = policy.decide(assessment("new", 0.9, defects=[("golpe en la esquina", "moderado")]), declared="new")
    assert any("golpe en la esquina" in r for r in d.review_reasons)


def test_declared_new_with_open_box_suggests_open_box():
    d = policy.decide(assessment("new", 0.9, grade="sin_uso", packaging="abierto_completo"), declared="new")
    assert d.condition == "new"
    assert any("caja abierta" in r for r in d.review_reasons)


def test_declared_open_box_with_signs_of_use_needs_review():
    d = policy.decide(assessment("used", 0.8, reasoning="rayones"), declared="open_box")
    assert d.condition == "open_box"
    assert "Declaraste 'caja abierta'" in d.review_reasons[0]


def test_declared_refurbished_requires_90_day_warranty():
    d = policy.decide(assessment("used", 0.8), declared="refurbished")
    assert d.condition == "refurbished"
    assert any("90 días" in r for r in d.requirements)


# --- defectos ---------------------------------------------------------------
@pytest.mark.smoke
def test_serious_defect_always_needs_review_and_must_be_described():
    d = policy.decide(assessment("used", 0.9, defects=[("pantalla rajada", "grave")]), declared="used")
    assert d.needs_review
    assert any("pantalla rajada" in r for r in d.review_reasons)
    assert any("descripción" in r for r in d.requirements)


def test_minor_defect_does_not_block():
    d = policy.decide(assessment("used", 0.9, defects=[("rayón mínimo", "leve")]), declared=None)
    assert not d.needs_review
    assert d.requirements == []


# --- identificación ---------------------------------------------------------
def test_confident_identification_needs_no_review():
    assert identification_review_reasons(vision_result(), 0.7) == []


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("brand", detected(None, 0.0, "no se ve el logo"), "No se pudo determinar marca"),
        ("model", detected("WH-1000XM4", 0.5, "inferido por el diseño"), "Modelo 'WH-1000XM4' con confianza baja"),
    ],
)
def test_weak_key_attributes_need_review(field, value, expected):
    reasons = identification_review_reasons(vision_result(**{field: value}), 0.7)
    assert reasons and reasons[0].startswith(expected)


def test_mixed_products_in_folder_need_review():
    reasons = identification_review_reasons(vision_result(same_product_in_all_images=False), 0.7)
    assert "otro producto" in reasons[0]


def test_overall_confidence_is_the_weakest_key_attribute():
    assert overall_confidence(vision_result(model=detected("X", 0.6))) == 0.6
    assert overall_confidence(vision_result(brand=detected(None, 0.0))) == 0.0
