"""Backfill per-100 g nutrition for the everyday-food dataset via USDA
FoodData Central — OFFLINE BATCH ONLY, same "run it, commit the output" shape
as ``load_risk_tables.py`` / ``load_food_catalog.py``. Never called at
runtime; Phase 4.4 scoring only ever reads the ``food_catalog`` table this
feeds, not this script.

Two gaps this closes:
  * ``indian_food.csv`` (home dishes) carries no nutrition data at all.
  * ``packaged_foods_india.csv`` has a full panel EXCEPT potassium.

Method: split each item's ingredient text the same way ``ingredient_risk.py``
does at runtime (``split_ingredient_text`` / ``clean_ingredient``, so the
tokens line up with what scoring already resolves), look each unique cleaned
token up against USDA's generic Foundation / SR Legacy foods (unbranded — the
only USDA data with any real hope of matching a bare ingredient name; Indian
branded products aren't in USDA's Branded database), and cache the per-100 g
result keyed by the ingredient token. This script's only job is producing that
cache (``usda_ingredient_nutrients.csv``); ``load_food_catalog.py`` does the
actual per-item averaging at load time.

This is an ESTIMATE: no ingredient quantities/ratios are known, so the
downstream average is an unweighted mean across whichever ingredients
resolved, not a recipe calculation. Good enough for a ceiling check, not a
substitute for a lab-tested nutrition panel.

Resumable: any ingredient already in the output CSV (a hit OR a confirmed
miss) is skipped on a re-run, so an interrupted run costs nothing to restart,
and adding new dataset rows later only fetches what's new. Progress is
flushed to disk periodically for the same reason.

Usage (from backend/, venv active, USDA_FDC_API_KEY set in .env):
    python -m scripts.enrich_food_catalog_nutrition                    # all
    python -m scripts.enrich_food_catalog_nutrition --source dishes    # indian_food.csv only
    python -m scripts.enrich_food_catalog_nutrition --source packaged  # packaged_foods_india.csv only
    python -m scripts.enrich_food_catalog_nutrition --limit 20         # smoke test
"""

from __future__ import annotations

import argparse
import csv
import re
import os
import sys
import time

import httpx

from app.core.config import settings
from app.services.ingredient_risk import _BENIGN, clean_ingredient, split_ingredient_text

_OUT_COLUMNS = [
    "ingredient",
    "fdc_id",
    "fdc_description",
    "data_type",
    "energy_kcal_100g",
    "protein_g_100g",
    "fat_g_100g",
    "saturated_fat_g_100g",
    "carbohydrates_g_100g",
    "sugars_g_100g",
    "fiber_g_100g",
    "sodium_mg_100g",
    "potassium_mg_100g",
]

# USDA nutrientNumber -> our per-100g key. Keyed by NUMBER, not name — several
# nutrients share a name across unit variants (e.g. "Energy" exists as both
# nutrientNumber 208/KCAL and 268/kJ; only 208 is what we want).
_NUTRIENT_NUMBER_MAP = {
    "208": "energy_kcal_100g",
    "203": "protein_g_100g",
    "204": "fat_g_100g",
    "606": "saturated_fat_g_100g",
    "205": "carbohydrates_g_100g",
    "269": "sugars_g_100g",
    "291": "fiber_g_100g",
    "307": "sodium_mg_100g",
    "306": "potassium_mg_100g",
}

_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
_PACE_SECONDS = 2.0  # ~1800/hour — comfortably under USDA's 1,000/hour default
_FLUSH_EVERY = 20

# Indian ingredient terms USDA's search either can't find or ranks a bad top
# hit for (e.g. "maida flour" top-hits "Arrowroot flour"; "yogurt" alone
# top-hits "Tofu yogurt") — hand-checked substitute QUERIES (not answers) for
# the highest-frequency offenders in the dataset. Anything not listed here
# still goes through USDA's own search unmodified.
_QUERY_ALIASES = {
    "maida flour": "wheat flour, white, all-purpose",
    "maida": "wheat flour, white, all-purpose",
    "atta": "wheat flour, whole wheat",
    "wheat flour": "wheat flour, whole-grain",
    "urad dal": "pigeon peas, mature seeds, raw",  # no exact USDA match — nearest dal proxy
    "chana dal": "chickpeas, mature seeds, raw",
    "moong dal": "mung beans, mature seeds, raw",
    "jaggery": "sugars, brown",
    "gur": "sugars, brown",
    "yogurt": "yogurt, plain, whole milk",
    "curd": "yogurt, plain, whole milk",
    "dahi": "yogurt, plain, whole milk",
    "chhena": "cheese, fresh, queso fresco",  # fresh unaged unsalted cheese — closest proxy
    "paneer": "cheese, fresh, queso fresco",
    "cottage cheese": "cheese, cottage, lowfat",
    "grated coconut": "coconut, raw",
    "coconut": "coconut, raw",
    "milk": "milk, whole, 3.25% milkfat, with added vitamin d",
    "milk powder": "milk, dry, nonfat, regular",
    "carrot": "carrots, raw",
    "carrots": "carrots, raw",
    "flour": "wheat flour, white, all-purpose",  # bare/ambiguous — default to the common case
    "plain flour": "wheat flour, white, all-purpose",
    "refined flour": "wheat flour, white, all-purpose",
    "rice": "rice, white, long-grain, regular, raw",
}


def _load_existing(out_path: str) -> dict[str, dict]:
    if not os.path.exists(out_path):
        return {}
    with open(out_path, encoding="utf-8", newline="") as f:
        return {row["ingredient"]: row for row in csv.DictReader(f)}


def _unique_ingredients(data_dir: str, source: str) -> list[str]:
    files: list[tuple[str, str]] = []
    if source in ("all", "dishes"):
        files.append((os.path.join(data_dir, "indian_food.csv"), "ingredients"))
    if source in ("all", "packaged"):
        files.append((os.path.join(data_dir, "packaged_foods_india.csv"), "Ingredients"))

    seen: dict[str, None] = {}
    for path, col in files:
        if not os.path.exists(path):
            raise RuntimeError(f"missing CSV: {path}")
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                for seg in split_ingredient_text(row.get(col, "")):
                    c = clean_ingredient(seg)
                    # skip the same benign/negligible tokens ingredient_risk.py
                    # itself never bothers tagging (water, salt, plain spices,
                    # …) — near-zero nutrition impact, and several of them
                    # (e.g. bare "water") return nonsense USDA matches anyway.
                    if c and len(c) >= 3 and c not in _BENIGN:
                        seen.setdefault(c, None)
    return list(seen)


def _empty_row(ingredient: str) -> dict:
    row = dict.fromkeys(_OUT_COLUMNS, "")
    row["ingredient"] = ingredient
    return row


_STOPWORDS = {"and", "the", "with", "raw", "dry", "mature", "seeds", "whole", "grain", "plain",
              "hard", "made", "unsalted", "free", "firm", "soft"}
_WORD_RE = re.compile(r"[a-z]+")


def _shares_a_word(query: str, description: str) -> bool:
    """A crude relevance guard: reject a top hit that shares no significant
    word with the query at all (e.g. bare 'maida flour' top-hitting 'Arrowroot
    flour' with no alias applied). Not a real semantic check — just enough to
    stop the obviously-wrong matches from silently entering the dataset.
    Substring rather than exact match so a plural ('carrots' vs 'Carrot,
    dehydrated') doesn't get rejected as unrelated."""
    qwords = {w for w in _WORD_RE.findall(query.lower()) if len(w) >= 4} - _STOPWORDS
    if not qwords:
        return True  # nothing meaningful to compare — don't block on it
    dwords = _WORD_RE.findall(description.lower())
    return any(qw in dw or dw in qw for qw in qwords for dw in dwords)


def _lookup(client: httpx.Client, api_key: str, ingredient: str) -> dict:
    row = _empty_row(ingredient)
    query = _QUERY_ALIASES.get(ingredient, ingredient)
    try:
        r = client.get(
            _SEARCH_URL,
            params={
                "api_key": api_key,
                "query": query,
                "pageSize": 1,
                "dataType": "Foundation,SR Legacy",
            },
            timeout=15,
        )
    except httpx.HTTPError as exc:
        print(f"  ! {ingredient!r}: {exc.__class__.__name__}", file=sys.stderr)
        return row

    if r.status_code == 429:
        print("  ! rate limited — backing off 60s", file=sys.stderr)
        time.sleep(60)
        return _lookup(client, api_key, ingredient)
    if r.status_code != 200:
        print(f"  ! {ingredient!r}: HTTP {r.status_code}", file=sys.stderr)
        return row

    foods = (r.json() or {}).get("foods") or []
    if not foods:
        return row  # confirmed miss — cached so a re-run doesn't re-ask

    food = foods[0]
    description = food.get("description") or ""
    if not _shares_a_word(query, description):
        row["fdc_description"] = f"REJECTED (no relevance): {description}"
        return row  # cached as a miss, not a wrong answer

    row["fdc_id"] = str(food.get("fdcId") or "")
    row["fdc_description"] = description
    row["data_type"] = food.get("dataType") or ""
    for n in food.get("foodNutrients", []):
        key = _NUTRIENT_NUMBER_MAP.get(str(n.get("nutrientNumber")))
        val = n.get("value")
        if key and row.get(key) == "" and val is not None:
            row[key] = round(float(val), 2)
    return row


def _write(out_path: str, rows_by_ingredient: dict[str, dict]) -> None:
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_OUT_COLUMNS)
        w.writeheader()
        for ing in sorted(rows_by_ingredient):
            w.writerow(rows_by_ingredient[ing])
    os.replace(tmp, out_path)


def run(data_dir: str, out_path: str, source: str, limit: int | None) -> dict[str, int]:
    api_key = settings.usda_fdc_api_key
    if not api_key:
        raise RuntimeError("USDA_FDC_API_KEY is not set")

    rows = _load_existing(out_path)
    todo = [i for i in _unique_ingredients(data_dir, source) if i not in rows]
    if limit:
        todo = todo[:limit]

    print(f"{len(rows)} already cached, {len(todo)} to fetch", flush=True)
    fetched = 0
    with httpx.Client() as client:
        for i, ingredient in enumerate(todo, 1):
            rows[ingredient] = _lookup(client, api_key, ingredient)
            fetched += 1
            hit = "hit " + rows[ingredient]["fdc_description"] if rows[ingredient]["fdc_id"] else "miss"
            print(f"  [{i}/{len(todo)}] {ingredient!r} -> {hit}", flush=True)
            if i % _FLUSH_EVERY == 0:
                _write(out_path, rows)
            time.sleep(_PACE_SECONDS)
    _write(out_path, rows)

    matched = sum(1 for r in rows.values() if r.get("fdc_id"))
    return {"total": len(rows), "matched": matched, "fetched_this_run": fetched}


def main(argv: list[str] | None = None) -> int:
    data_dir_default = os.path.dirname(settings.risk_data_path)  # .../dataset
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default=data_dir_default)
    ap.add_argument("--out", default=None)
    ap.add_argument("--source", choices=["all", "dishes", "packaged"], default="all")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(argv)

    out_path = args.out or os.path.join(
        settings.risk_data_path, "usda_ingredient_nutrients.csv"
    )
    try:
        counts = run(args.data_dir, out_path, args.source, args.limit)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print(
        f"done: {counts['matched']}/{counts['total']} ingredients matched "
        f"({counts['fetched_this_run']} fetched this run) -> {out_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
