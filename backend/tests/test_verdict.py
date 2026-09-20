"""Phase 4.4 - food-drug interaction & severity scoring.

Loads the real reference CSVs once (also exercising the extended
``scripts.load_risk_tables.load_all``), then checks the deduction model, the
exact Phase 2.1 tier thresholds, the allergen hard-stop, and the endpoint.
"""

from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import create_access_token, hash_phone
from app.models import (
    Allergy,
    AuditLog,
    Condition,
    HealthProfile,
    LifestyleProfile,
    Medication,
    User,
)
from app.services import verdict as V
from app.services.ingredient_risk import resolve_ingredients
from scripts.load_risk_tables import load_all


@pytest.fixture(scope="module", autouse=True)
def _ref_data(engine):
    with Session(engine) as s:
        counts = load_all(s, settings.risk_data_path)
    assert counts["interaction_rules"] > 50
    assert counts["drug_class_lookup"] > 500
    assert counts["allergen_aliases"] > 20
    yield


@pytest.fixture
def user(db) -> User:
    u = User(phone_hash=hash_phone("+919444100001"))
    db.add(u)
    db.flush()
    return u


@pytest.fixture
def auth(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id)}"}


def _score(db, ingredients, *, conditions=(), allergies=(), medications=(),
           nutriments=None, lifestyle_scores=None, diet_preferences=None,
           serving_size_g=None):
    res = resolve_ingredients(db, list(ingredients), nutriments=nutriments or {},
                              queue_unresolved=False)
    return V.score_verdict(
        db, resolution=res, conditions=list(conditions), allergies=list(allergies),
        medications=list(medications), nutriments=nutriments or {},
        lifestyle_scores=lifestyle_scores, diet_preferences=diet_preferences,
        serving_size_g=serving_size_g,
    )


# ------------------------------------------------------------------ tiers (2.1)
@pytest.mark.parametrize(
    "score,tier",
    [(100, "safe"), (70, "safe"), (69, "caution"), (45, "caution"), (44, "avoid"), (0, "avoid")],
)
def test_tier_thresholds_match_phase_2_1(score, tier):
    assert V.tier_for(score) == tier


# ------------------------------------------------------------- drug-class mapping
@pytest.mark.parametrize(
    "name,expected",
    [
        ("Warfarin 5mg", "Anticoagulant (vitamin K antagonist)"),
        ("Telmisartan 40 mg tablet", "Angiotensin receptor blocker (ARB)"),
        ("ramipril", "ACE inhibitor"),
        ("lithium carbonate", "Mood stabiliser"),
        ("omeprazole 20mg capsule", "Proton pump inhibitor"),  # via -prazole stem
    ],
)
def test_drug_class_resolution(db, name, expected):
    rules = V._load_rules(db)
    assert expected in V._drug_classes_for(name, rules)


def test_unknown_drug_is_not_identified(db):
    rules = V._load_rules(db)
    assert V._drug_classes_for("Zibblewockzine XR", rules) == []


# ------------------------------------------------------------------- clean case
def test_clean_product_scores_100_safe(db):
    v = _score(db, ["Rolled oats", "Water"])
    assert v.score == 100
    assert v.tier == "safe"
    assert v.hard_stop is False
    assert [r.kind for r in v.reasons] == ["clear"]


# --------------------------------------------------------------- allergen hard stop
def test_allergen_match_is_a_hard_stop_regardless_of_score(db):
    v = _score(db, ["Cashew nuts", "Sugar"], allergies=["Peanuts"])
    assert v.hard_stop is True
    assert v.tier == "avoid"
    assert v.score == 0
    top = v.reasons[0]
    assert top.kind == "allergen"
    assert top.points == 0  # a stop, not a deduction
    assert "allergic to Peanuts" in top.title


def test_no_allergy_stored_means_no_hard_stop(db):
    v = _score(db, ["Cashew nuts"])
    assert v.hard_stop is False
    assert v.tier != "avoid" or v.score > 0


# ------------------------------------------- diet-exclusion hard stop (Veg/Vegan/Jain)
def test_vegetarian_meat_is_a_hard_stop(db):
    v = _score(db, ["Chicken", "Salt"], diet_preferences=["Vegetarian"])
    assert v.diet_stop is True
    assert v.hard_stop is False  # distinct from an allergen stop
    assert v.tier == "avoid"
    assert v.score == 0
    top = next(r for r in v.reasons if r.kind == "diet_exclusion")
    assert top.points == 0
    assert "Vegetarian" in top.title


def test_vegetarian_egg_is_a_hard_stop_indian_convention(db):
    # Indian "vegetarian" excludes egg, unlike the Western eggetarian reading.
    v = _score(db, ["Egg powder", "Maida"], diet_preferences=["Vegetarian"])
    assert v.diet_stop is True


def test_vegetarian_onion_garlic_is_not_a_conflict(db):
    v = _score(db, ["Onion", "Garlic", "Ghee"], diet_preferences=["Vegetarian"])
    assert v.diet_stop is False
    assert v.tier == "safe"


def test_jain_onion_garlic_is_a_hard_stop(db):
    v = _score(db, ["Onion", "Garlic"], diet_preferences=["Jain"])
    assert v.diet_stop is True
    assert v.tier == "avoid"


def test_jain_root_vegetable_is_a_hard_stop(db):
    v = _score(db, ["Potato", "Salt"], diet_preferences=["Jain"])
    assert v.diet_stop is True


def test_jain_ginger_is_not_flagged(db):
    # deliberately excluded from the root-vegetable list — ubiquitous even in
    # strict Jain kitchens; flagging it would make almost every dish "avoid".
    v = _score(db, ["Ginger", "Rice"], diet_preferences=["Jain"])
    assert v.diet_stop is False


def test_vegan_dairy_and_honey_are_hard_stops(db):
    v_dairy = _score(db, ["Paneer", "Salt"], diet_preferences=["Vegan"])
    assert v_dairy.diet_stop is True
    v_honey = _score(db, ["Honey", "Water"], diet_preferences=["Vegan"])
    assert v_honey.diet_stop is True
    # a vegetarian is fine with both
    assert _score(db, ["Paneer"], diet_preferences=["Vegetarian"]).diet_stop is False
    assert _score(db, ["Honey"], diet_preferences=["Vegetarian"]).diet_stop is False


def test_no_diet_preference_means_no_diet_stop(db):
    v = _score(db, ["Chicken", "Onion", "Paneer"])
    assert v.diet_stop is False
    assert v.score == 100


def test_endpoint_scores_diet_exclusion_from_health_profile(client, db, user, auth):
    db.add(HealthProfile(user_id=user.id, diet_type=["Vegan"]))
    db.flush()
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Whey powder", "Sugar"], "nutriments": {}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["diet_stop"] is True
    assert body["tier"] == "avoid"
    assert body["score"] == 0
    assert any(x["kind"] == "diet_exclusion" for x in body["reasons"])


# -------------------------------------- previously-dormant allergen categories
# fish_allergen / crustacean_shellfish_allergen / mustard_allergen /
# sulphite_allergen had zero ingredient_aliases.csv rows before this pass —
# an allergy to any of them silently never fired. These lock that in.
@pytest.mark.parametrize(
    "ingredient,allergy",
    [
        ("Prawns", "shellfish"),
        ("Rohu fish", "fish"),
        ("Mustard oil", "mustard"),
        ("Sodium metabisulphite", "sulphite"),
    ],
)
def test_previously_unwired_allergens_now_fire(db, ingredient, allergy):
    v = _score(db, [ingredient], allergies=[allergy])
    assert v.hard_stop is True, f"{allergy} allergy did not fire on {ingredient!r}"


def test_onboarding_allergy_chip_labels_all_match(db):
    # the exact chip labels in onboarding_screen.dart's _allergyOpts — a
    # plural chip ('Sulphites') must still word-boundary-match its alias row,
    # which is why sulphites/sulfites were added alongside the singular forms.
    chips = ["Dairy", "Egg", "Soy", "Wheat", "Peanuts", "Shellfish", "Sesame",
             "Tree nuts", "Fish", "Mustard", "Sulphites"]
    for chip in chips:
        v = _score(db, ["Rolled oats"], allergies=[chip])
        assert v.hard_stop is False  # oats trigger nothing on their own

    v = _score(db, ["Sodium metabisulphite"], allergies=["Sulphites"])
    assert v.hard_stop is True, "the 'Sulphites' chip label must match the sulphite_allergen alias"


# -------------------------------------------------- proposal interaction examples
def test_warfarin_vitamin_k_interaction(db):
    v = _score(db, ["Broccoli", "Water"], medications=["Warfarin 5mg"])
    r = next(r for r in v.reasons if r.kind == "drug_interaction")
    assert "Vitamin K" in r.title
    assert r.severity == "high"
    assert r.points == 35
    assert v.score == 65
    assert v.tier == "caution"
    # the deduction is attributed back to the medication that caused it, not
    # just buried in the reasons list
    assert v.medications[0].name == "Warfarin 5mg"
    assert v.medications[0].points == 35


def test_medication_with_no_interaction_reads_zero_points_not_unchecked(db):
    # Ramipril is identified (an ACE inhibitor) but nothing here triggers it —
    # 0 points must mean "checked, clean", distinct from `identified=False`.
    v = _score(db, ["Rolled oats", "Water"], medications=["Ramipril 5mg"])
    m = v.medications[0]
    assert m.identified is True
    assert m.points == 0


def test_lithium_sodium_interaction(db):
    v = _score(db, ["Iodised salt", "Wheat flour"], medications=["Lithium carbonate 300mg"])
    kinds = {r.kind for r in v.reasons}
    assert "drug_interaction" in kinds
    r = next(r for r in v.reasons if r.kind == "drug_interaction")
    assert "sodium" in r.title.lower()
    assert r.points == 35  # HIGH


# ---------------------------------------------------------- condition rules
def test_condition_nutrient_ceiling_exceeded(db):
    v = _score(db, ["Wheat flour"], conditions=["Hypertension"],
               nutriments={"sodium_mg_100g": 1200})
    ceil = next(r for r in v.reasons if r.kind == "condition_ceiling")
    assert "sodium" in ceil.title.lower()
    assert ceil.points >= 25
    # the same sodium must not also be double-counted as general poor-fit
    assert not any(r.kind == "poor_fit" and "odium" in r.title for r in v.reasons)


def test_condition_ceiling_not_triggered_below_limit(db):
    v = _score(db, ["Wheat flour"], conditions=["Hypertension"],
               nutriments={"sodium_mg_100g": 100})
    assert not any(r.kind == "condition_ceiling" for r in v.reasons)


def test_condition_risk_compound_without_nutriments(db):
    v = _score(db, ["Chicken liver", "Salt"], conditions=["Gout"])
    r = next(r for r in v.reasons if r.kind == "condition_compound")
    assert "purine" in r.title.lower()
    assert r.severity == "high"
    assert r.points == 28


# ------------------------------------------------------ diet-preference ceilings
def test_diet_preference_ceiling_exceeded_is_no_longer_safe(db):
    # the exact scenario reported: 20 g sugar / 100 g with no diagnosed
    # diabetes, just a self-picked "Low sugar" preference.
    v = _score(db, ["Rolled oats"], nutriments={"sugars_g_100g": 20},
               diet_preferences=["Low sugar"])
    r = next(r for r in v.reasons if r.kind == "diet_preference")
    assert r.severity == "high"
    assert r.points > 0
    assert v.tier != "safe"  # the HIGH-severity floor applies to preferences too


def test_diet_preference_not_triggered_below_the_ceiling(db):
    v = _score(db, ["Rolled oats"], nutriments={"sugars_g_100g": 5},
               diet_preferences=["Low sugar"])
    assert not any(r.kind == "diet_preference" for r in v.reasons)
    assert v.score == 100 and v.tier == "safe"


def test_diet_preference_with_no_matching_preference_is_a_no_op(db):
    v = _score(db, ["Rolled oats"], nutriments={"sugars_g_100g": 20})
    assert not any(r.kind == "diet_preference" for r in v.reasons)
    # non-numeric preferences (Vegetarian, Jain, ...) never match the table
    v2 = _score(db, ["Rolled oats"], nutriments={"sugars_g_100g": 20},
                diet_preferences=["Vegetarian", "High protein"])
    assert not any(r.kind == "diet_preference" for r in v2.reasons)


def test_diet_preference_does_not_double_count_a_diagnosed_condition(db):
    # type 2 diabetes already ceilings sugar at 15 g/100g (HIGH); adding the
    # matching "Low sugar" preference must not deduct for it twice.
    with_condition_only = _score(
        db, ["Rolled oats"], conditions=["Type 2 diabetes"],
        nutriments={"sugars_g_100g": 20},
    )
    with_both = _score(
        db, ["Rolled oats"], conditions=["Type 2 diabetes"],
        nutriments={"sugars_g_100g": 20}, diet_preferences=["Low sugar"],
    )
    assert with_both.score == with_condition_only.score
    assert not any(r.kind == "diet_preference" for r in with_both.reasons)


def test_low_potassium_preference_ceiling(db):
    v = _score(db, ["Rolled oats"], nutriments={"potassium_mg_100g": 450},
               diet_preferences=["Low potassium"])
    r = next(r for r in v.reasons if r.kind == "diet_preference")
    assert r.factor == "potassium"
    assert v.tier != "safe"


def test_low_potassium_does_not_double_count_ckd_condition(db):
    # CKD's potassium rule is ingredient-tag based (risk_compound), not a
    # nutrient ceiling — a banana should only be counted once even with both
    # the condition and the matching preference set.
    with_condition_only = _score(db, ["Banana"], conditions=["Chronic kidney disease"])
    with_both = _score(db, ["Banana"], conditions=["Chronic kidney disease"],
                        diet_preferences=["Low potassium"])
    assert with_both.score == with_condition_only.score


def test_serving_size_adds_context_but_never_changes_scoring(db):
    with_serving = _score(db, ["Rolled oats"], nutriments={"sugars_g_100g": 30},
                           diet_preferences=["Low sugar"], serving_size_g=25)
    without_serving = _score(db, ["Rolled oats"], nutriments={"sugars_g_100g": 30},
                              diet_preferences=["Low sugar"])
    assert with_serving.score == without_serving.score
    assert with_serving.tier == without_serving.tier
    r = next(r for r in with_serving.reasons if r.kind == "diet_preference")
    assert "~7.5g in this 25g serving" in r.detail
    r2 = next(r for r in without_serving.reasons if r.kind == "diet_preference")
    assert "serving" not in r2.detail


def test_serving_size_note_on_a_condition_ceiling(db):
    v = _score(db, ["Wheat flour"], conditions=["Hypertension"],
               nutriments={"sodium_mg_100g": 1200}, serving_size_g=50)
    r = next(r for r in v.reasons if r.kind == "condition_ceiling")
    assert "~600.0mg in this 50g serving" in r.detail


def test_endpoint_scores_diet_preference_from_health_profile(client, db, user, auth):
    db.add(HealthProfile(user_id=user.id, diet_type=["Low sugar"]))
    db.flush()
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Rolled oats"], "nutriments": {"sugars_g_100g": 30}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert any(x["kind"] == "diet_preference" for x in body["reasons"])
    assert body["tier"] != "safe"


# ------------------------------------------------------------------ unverified
def test_unverified_ingredient_lowers_the_score_and_is_listed(db):
    v = _score(db, ["Zorblax crystalline extract", "Water"])
    r = next(r for r in v.reasons if r.kind == "unverified" and r.points > 0)
    assert r.points == 4
    assert v.score == 96
    assert v.unverified == ["zorblax crystalline extract"]


# --------------------------------------------------------- deduction stacking / tiers
def test_stacked_high_interactions_reach_avoid(db):
    # warfarin x vitamin K (broccoli) + lithium x sodium (salt) = -35 -35
    v = _score(db, ["Broccoli", "Iodised salt"],
               medications=["Warfarin", "Lithium carbonate"])
    assert v.score == 30
    assert v.tier == "avoid"
    assert v.hard_stop is False  # avoid by score, not a hard stop


def test_single_moderate_interaction_stays_safe(db):
    # ACE inhibitor x sodium is MODERATE (-20) -> 80
    v = _score(db, ["Iodised salt", "Wheat flour"], medications=["Ramipril 5mg"])
    r = next(r for r in v.reasons if r.kind == "drug_interaction")
    assert r.points == 20
    assert v.score == 80 and v.tier == "safe"


# ---------------------------------------------------- 7b: lifestyle multipliers
def test_poor_stress_amplifies_an_added_sugar_deduction(db):
    base = _score(db, ["Sugar", "Water"])
    poor = next(r for r in base.reasons if r.kind == "poor_fit")
    assert poor.factor == "added_sugar" and poor.points == 6
    assert base.lifestyle_applied == []

    # stress 22/100 (< 35) -> x1.25 -> 6 -> 8
    hi = _score(db, ["Sugar", "Water"], lifestyle_scores={"stress": 22})
    poor2 = next(r for r in hi.reasons if r.kind == "poor_fit")
    assert poor2.points == 8
    assert hi.score == base.score - 2
    assert hi.lifestyle_applied == ["stress 22/100 ×1.25 on added_sugar"]

    # a moderate stress score (>= 50) changes nothing
    ok = _score(db, ["Sugar", "Water"], lifestyle_scores={"stress": 80})
    assert next(r for r in ok.reasons if r.kind == "poor_fit").points == 6
    assert ok.lifestyle_applied == []


def test_lifestyle_never_touches_allergens_or_drug_interactions(db):
    # allergen hard stop: score 0 regardless
    v = _score(db, ["Peanuts", "Sugar"], allergies=["Peanut"],
               lifestyle_scores={"stress": 10, "exercise": 10})
    assert v.hard_stop and v.score == 0

    # a drug-interaction deduction is not scaled (no amplifier maps to it)
    v2 = _score(db, ["Iodised salt", "Wheat flour"], medications=["Ramipril 5mg"],
                lifestyle_scores={"exercise": 10, "stress": 10})
    assert next(r for r in v2.reasons if r.kind == "drug_interaction").points == 20
    assert v2.lifestyle_applied == []


def test_unanswered_lifestyle_dimension_is_a_no_op(db):
    # stress not in the map -> no multiplier even though exercise is terrible
    v = _score(db, ["Sugar", "Water"], lifestyle_scores={"exercise": 10})
    assert next(r for r in v.reasons if r.kind == "poor_fit").points == 6
    assert v.lifestyle_applied == []


def test_endpoint_returns_lifestyle_applied(client, db, user, auth):
    db.add(LifestyleProfile(user_id=user.id, data={"stress": 5}))  # -> score 22
    db.flush()
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Sugar", "Water"], "nutriments": {}},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["lifestyle_applied"] == ["stress 22/100 ×1.25 on added_sugar"]


# ------------------------------------------------------------------- endpoint
def _add_vault(db, user, *, conditions=(), allergies=(), meds=()):
    for c in conditions:
        db.add(Condition(user_id=user.id, condition_name=c))
    for a in allergies:
        db.add(Allergy(user_id=user.id, allergen_name=a))
    for m in meds:
        db.add(Medication(user_id=user.id, name=m))
    db.flush()


def test_endpoint_scores_against_the_stored_vault(client, db, user, auth):
    _add_vault(db, user, conditions=["Hypertension"], meds=["Warfarin 5mg"])
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={
            "ingredients": ["Broccoli", "Iodised salt"],
            "nutriments": {"sodium_mg_100g": 1300},
            "product_name": "Green mix",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tier"] == "avoid"
    assert body["score"] < 45
    kinds = {x["kind"] for x in body["reasons"]}
    assert {"drug_interaction", "condition_ceiling"} <= kinds
    assert body["medications"][0]["identified"] is True
    assert "Anticoagulant (vitamin K antagonist)" in body["medications"][0]["drug_classes"]


def test_endpoint_allergen_hard_stop(client, db, user, auth):
    _add_vault(db, user, allergies=["tree nuts"])
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Roasted cashew", "Sugar"], "nutriments": {}},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["hard_stop"] is True
    assert body["tier"] == "avoid"
    assert body["score"] == 0
    assert body["reasons"][0]["kind"] == "allergen"


def test_endpoint_writes_an_audit_row(client, db, user, auth):
    client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Oats"], "nutriments": {}},
    )
    rows = db.scalars(
        select(AuditLog).where(AuditLog.user_id == user.id,
                               AuditLog.resource == "scan_verdict")
    ).all()
    assert len(rows) == 1
    assert rows[0].action == "read"


def test_endpoint_ignores_inactive_medications(client, db, user, auth):
    yesterday = dt.date.today() - dt.timedelta(days=1)
    db.add(Medication(user_id=user.id, name="Warfarin", active_to=yesterday))
    db.flush()
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Broccoli"], "nutriments": {}},
    )
    body = r.json()
    assert not any(x["kind"] == "drug_interaction" for x in body["reasons"])
    assert body["medications"] == []  # inactive med not even listed


def test_endpoint_accepts_serving_size_g(client, db, user, auth):
    _add_vault(db, user, conditions=["Hypertension"])
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={
            "ingredients": ["Wheat flour"],
            "nutriments": {"sodium_mg_100g": 1200},
            "serving_size_g": 50,
        },
    )
    assert r.status_code == 200, r.text
    ceil = next(x for x in r.json()["reasons"] if x["kind"] == "condition_ceiling")
    assert "serving" in ceil["detail"]


@pytest.mark.parametrize("bad", [0, -5, 5001])
def test_endpoint_rejects_nonsense_serving_size_g(client, db, user, auth, bad):
    r = client.post(
        "/api/v1/scan/verdict",
        headers=auth,
        json={"ingredients": ["Oats"], "nutriments": {}, "serving_size_g": bad},
    )
    assert r.status_code == 422


def test_endpoint_requires_auth(client):
    r = client.post("/api/v1/scan/verdict", json={"ingredients": ["salt"]})
    assert r.status_code == 401
