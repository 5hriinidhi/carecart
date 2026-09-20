"""Load the everyday-food dataset for ``GET /foods/search``.

Two sources, one table (``food_catalog``):
  * ``indian_food.csv``            — home dishes (name, ingredients, diet,
                                      course, region; no nutrition of its own)
  * ``packaged_foods_india.csv``   — branded packaged products with a full
                                      nutrition panel EXCEPT potassium,
                                      normalised to per-100 g and keyed like
                                      the Open Food Facts cache

A third, optional input — ``data_prep/usda_ingredient_nutrients.csv``, built
by ``scripts/enrich_food_catalog_nutrition.py`` — fills both gaps: dishes get
their *entire* nutriments dict from it (an unweighted average across whichever
of their ingredients matched a USDA entry — an ESTIMATE, not a lab panel);
packaged items only ever take ``potassium_mg_100g`` from it, since every other
field already has a real, CSV-sourced value. Missing that file is fine — the
loader just runs as it always did, minus potassium and dish nutrition.

Deploy step — run after ``alembic upgrade head`` and whenever the CSVs change.
``TRUNCATE``s ``food_catalog``, so run it with the OWNER credentials, same as
migrations / the other loaders.

    python -m scripts.load_food_catalog            # from backend/, venv active
    python -m scripts.load_food_catalog --data-dir /path/to/dataset
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys

from sqlalchemy import insert, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import FoodCatalog
from app.services.ingredient_risk import clean_ingredient, split_ingredient_text

_DISHES = "indian_food.csv"
_PACKAGED = "packaged_foods_india.csv"
_USDA_INGREDIENTS = "usda_ingredient_nutrients.csv"  # under data_prep/

# packaged CSV column -> per-100 g key (same vocabulary as the OFF product cache)
_NUTRIENT_MAP = {
    "Calories_kcal": "energy_kcal_100g",
    "Total_Fat_g": "fat_g_100g",
    "Saturated_Fat_g": "saturated_fat_g_100g",
    "Carbohydrates_g": "carbohydrates_g_100g",
    "Sugar_g": "sugars_g_100g",
    "Dietary_Fiber_g": "fiber_g_100g",
    "Proteins_g": "protein_g_100g",
    "Sodium_mg": "sodium_mg_100g",
}

# usda_ingredient_nutrients.csv column -> per-100 g key
_USDA_NUTRIENT_COLS = [
    "energy_kcal_100g", "protein_g_100g", "fat_g_100g", "saturated_fat_g_100g",
    "carbohydrates_g_100g", "sugars_g_100g", "fiber_g_100g", "sodium_mg_100g",
    "potassium_mg_100g",
]

_BAD_CHARS = re.compile("[\x00-\x1f\x7f\x80-\x9f�]")


class LoadError(RuntimeError):
    pass


def _clean(s: str | None, *, limit: int = 300) -> str | None:
    v = " ".join(_BAD_CHARS.sub("", s or "").split()).strip(" ,;\"'")
    if not v or v == "-1":
        return None
    return v[:limit]


def _num(s: str | None) -> float | None:
    try:
        v = float(str(s).strip())
    except (TypeError, ValueError):
        return None
    return None if v < 0 else v


def _rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        raise LoadError(f"missing CSV: {path}")
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _load_usda_ingredients(data_dir: str) -> dict[str, dict[str, float]]:
    """``ingredient -> {nutrient_key: value}`` from
    ``enrich_food_catalog_nutrition.py``'s output. Missing entirely, or an
    ingredient with no USDA match (blank columns), is just absent here —
    every caller treats that the same as "no data", not an error."""
    path = os.path.join(data_dir, "data_prep", _USDA_INGREDIENTS)
    if not os.path.exists(path):
        return {}
    out: dict[str, dict[str, float]] = {}
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            vals = {}
            for col in _USDA_NUTRIENT_COLS:
                v = _num(row.get(col))
                if v is not None:
                    vals[col] = v
            if vals:
                out[row["ingredient"]] = vals
    return out


def _usda_average(ingredients_text: str | None, usda: dict[str, dict[str, float]]) -> dict[str, float]:
    """Unweighted per-100 g average across whichever of this item's
    ingredients resolved to a USDA entry — see the module docstring on why
    that's the best available estimate, not a recipe calculation.

    Each nutrient key is averaged over whichever ingredients happened to carry
    that specific field, which can be a *different* subset per key (one
    ingredient's USDA match might report saturated fat but not total fat).
    That can produce a physically impossible combination — a dish where
    "saturated fat" comes out higher than "fat" itself — so the two known
    subset relationships (saturated fat <= fat, sugars <= carbohydrates) are
    clamped afterwards rather than left to surface as-is."""
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for seg in split_ingredient_text(ingredients_text or ""):
        token = clean_ingredient(seg)
        nutr = usda.get(token)
        if not nutr:
            continue
        for key, val in nutr.items():
            sums[key] = sums.get(key, 0.0) + val
            counts[key] = counts.get(key, 0) + 1
    out = {key: round(sums[key] / counts[key], 2) for key in sums}
    for part, whole in (("saturated_fat_g_100g", "fat_g_100g"), ("sugars_g_100g", "carbohydrates_g_100g")):
        if part in out and whole in out and out[part] > out[whole]:
            out[part] = out[whole]
    return out


def _dishes(data_dir: str, usda: dict[str, dict[str, float]]) -> list[dict]:
    out = []
    for r in _rows(os.path.join(data_dir, _DISHES)):
        name = _clean(r.get("name"))
        if not name:
            continue
        ingredients_text = _clean(r.get("ingredients"), limit=1000)
        out.append(
            {
                "name": name,
                "kind": "dish",
                "brand": None,
                "category": _clean(r.get("course"), limit=200),
                "ingredients_text": ingredients_text,
                "diet": _clean(r.get("diet"), limit=40),
                "course": _clean(r.get("course"), limit=60),
                "region": _clean(r.get("region"), limit=60),
                "serving_size": None,
                "nutriments": _usda_average(ingredients_text, usda),
            }
        )
    return out


def _packaged(data_dir: str, usda: dict[str, dict[str, float]]) -> list[dict]:
    out = []
    for r in _rows(os.path.join(data_dir, _PACKAGED)):
        name = _clean(r.get("Item name"))
        if not name:
            continue
        serving = _num(r.get("Serving_Size_g")) or 100.0
        scale = 100.0 / serving if serving else 1.0
        nutr: dict[str, float] = {}
        for col, key in _NUTRIENT_MAP.items():
            v = _num(r.get(col))
            if v is not None:
                nutr[key] = round(v * scale, 2)
        ingredients_text = _clean(r.get("Ingredients"), limit=2000)
        # the CSV has a full panel except potassium — the only field USDA is
        # allowed to contribute here, never overriding a real reported value.
        if "potassium_mg_100g" not in nutr:
            est = _usda_average(ingredients_text, usda).get("potassium_mg_100g")
            if est is not None:
                nutr["potassium_mg_100g"] = est
        cat = " / ".join(
            p for p in (_clean(r.get("Category"), limit=90),
                        _clean(r.get("Sub_Category"), limit=90)) if p
        ) or None
        out.append(
            {
                "name": name,
                "kind": "packaged",
                "brand": _clean(r.get("Brand_Name"), limit=200),
                "category": cat,
                "ingredients_text": ingredients_text,
                "diet": None,
                "course": None,
                "region": None,
                "serving_size": f"{serving:g} g" if serving else None,
                "nutriments": nutr,
            }
        )
    return out


def load(db: Session, data_dir: str) -> dict[str, int]:
    usda = _load_usda_ingredients(data_dir)
    dishes = _dishes(data_dir, usda)
    packaged = _packaged(data_dir, usda)
    db.execute(text("TRUNCATE TABLE food_catalog RESTART IDENTITY"))
    rows = dishes + packaged
    for i in range(0, len(rows), 1000):
        db.execute(insert(FoodCatalog), rows[i : i + 1000])
    db.commit()
    dishes_with_nutrition = sum(1 for d in dishes if d["nutriments"])
    return {
        "dishes": len(dishes),
        "packaged": len(packaged),
        "total": len(rows),
        "dishes_with_nutrition": dishes_with_nutrition,
    }


def main(argv: list[str] | None = None) -> int:
    default_dir = os.path.dirname(settings.risk_data_path)  # .../dataset
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default=default_dir)
    args = ap.parse_args(argv)

    db = SessionLocal()
    try:
        counts = load(db, args.data_dir)
    except LoadError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    print(
        f"loaded {counts['total']} foods into food_catalog "
        f"({counts['dishes']} dishes + {counts['packaged']} packaged) "
        f"from {args.data_dir} — {counts['dishes_with_nutrition']}/{counts['dishes']} "
        "dishes got a USDA-estimated nutrition panel"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
