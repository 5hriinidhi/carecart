"""scripts.load_food_catalog — pure CSV-parsing / merge logic, no DB needed.

Covers the USDA-backed nutrition merge added alongside
``scripts/enrich_food_catalog_nutrition.py``: dishes get their whole
nutriments dict from an ingredient-averaged USDA estimate; packaged items only
ever have their missing ``potassium_mg_100g`` filled in from it, never a field
they already carry from their own CSV.
"""

from __future__ import annotations

import csv
import os

import pytest

from scripts import load_food_catalog as L


def _write_csv(path: str, rows: list[dict], fieldnames: list[str]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)


@pytest.fixture
def data_dir(tmp_path):
    d = str(tmp_path)
    os.makedirs(os.path.join(d, "data_prep"), exist_ok=True)
    return d


# ------------------------------------------------------------- _usda_average
def test_usda_average_across_matched_ingredients():
    usda = {
        "banana": {"energy_kcal_100g": 89.0, "potassium_mg_100g": 358.0},
        "oats": {"energy_kcal_100g": 389.0, "potassium_mg_100g": 429.0,
                  "fiber_g_100g": 10.6},
    }
    out = L._usda_average("Banana, Oats, cinnamon", usda)
    # cinnamon has no USDA entry here -> excluded, not treated as zero
    assert out["energy_kcal_100g"] == pytest.approx((89.0 + 389.0) / 2)
    assert out["potassium_mg_100g"] == pytest.approx((358.0 + 429.0) / 2)
    assert out["fiber_g_100g"] == 10.6  # only one ingredient had it -> that value, not halved


def test_usda_average_clamps_physically_impossible_subsets():
    # each key is averaged over a different subset of matched ingredients, so
    # "saturated fat" can come out above "fat" itself — must be clamped, not
    # surfaced as an impossible combination.
    usda = {
        "a": {"fat_g_100g": 10.0},
        "b": {"saturated_fat_g_100g": 60.0},
        "c": {"carbohydrates_g_100g": 5.0},
        "d": {"sugars_g_100g": 40.0},
    }
    out = L._usda_average("a, b, c, d", usda)
    assert out["saturated_fat_g_100g"] <= out["fat_g_100g"]
    assert out["sugars_g_100g"] <= out["carbohydrates_g_100g"]
    assert out["saturated_fat_g_100g"] == out["fat_g_100g"] == 10.0
    assert out["sugars_g_100g"] == out["carbohydrates_g_100g"] == 5.0


def test_usda_average_with_no_matches_is_empty():
    assert L._usda_average("Zorblax extract, mystery powder", {}) == {}


def test_usda_average_handles_none_text():
    assert L._usda_average(None, {"x": {"energy_kcal_100g": 1.0}}) == {}


# ------------------------------------------------------- _load_usda_ingredients
def test_load_usda_ingredients_skips_unmatched_rows(data_dir):
    path = os.path.join(data_dir, "data_prep", "usda_ingredient_nutrients.csv")
    _write_csv(
        path,
        [
            {"ingredient": "banana", "fdc_id": "173944", "fdc_description": "Bananas, raw",
             "data_type": "SR Legacy", "energy_kcal_100g": "89", "protein_g_100g": "",
             "fat_g_100g": "", "saturated_fat_g_100g": "", "carbohydrates_g_100g": "",
             "sugars_g_100g": "", "fiber_g_100g": "", "sodium_mg_100g": "",
             "potassium_mg_100g": "358"},
            {"ingredient": "kewra", "fdc_id": "", "fdc_description": "", "data_type": "",
             "energy_kcal_100g": "", "protein_g_100g": "", "fat_g_100g": "",
             "saturated_fat_g_100g": "", "carbohydrates_g_100g": "", "sugars_g_100g": "",
             "fiber_g_100g": "", "sodium_mg_100g": "", "potassium_mg_100g": ""},
        ],
        L._USDA_NUTRIENT_COLS + ["ingredient", "fdc_id", "fdc_description", "data_type"],
    )
    out = L._load_usda_ingredients(data_dir)
    assert set(out) == {"banana"}  # the confirmed-miss row contributes nothing
    assert out["banana"] == {"energy_kcal_100g": 89.0, "potassium_mg_100g": 358.0}


def test_load_usda_ingredients_missing_file_is_empty_not_an_error(data_dir):
    assert L._load_usda_ingredients(data_dir) == {}


# --------------------------------------------------------------------- _dishes
def test_dishes_get_a_usda_estimated_nutriments_dict(data_dir):
    _write_csv(
        os.path.join(data_dir, "indian_food.csv"),
        [{"name": "Banana oats", "ingredients": "Banana, Oats", "diet": "vegetarian",
          "course": "breakfast", "region": "North"}],
        ["name", "ingredients", "diet", "course", "region"],
    )
    usda = {
        "banana": {"energy_kcal_100g": 89.0},
        "oats": {"energy_kcal_100g": 389.0},
    }
    rows = L._dishes(data_dir, usda)
    assert len(rows) == 1
    assert rows[0]["nutriments"]["energy_kcal_100g"] == pytest.approx(239.0)
    assert rows[0]["kind"] == "dish"


def test_dish_with_no_usda_coverage_keeps_the_old_empty_dict(data_dir):
    _write_csv(
        os.path.join(data_dir, "indian_food.csv"),
        [{"name": "Mystery dish", "ingredients": "Zorblax extract", "diet": "",
          "course": "", "region": ""}],
        ["name", "ingredients", "diet", "course", "region"],
    )
    rows = L._dishes(data_dir, {})
    assert rows[0]["nutriments"] == {}


# ------------------------------------------------------------------- _packaged
def test_packaged_backfills_only_potassium_from_usda(data_dir):
    _write_csv(
        os.path.join(data_dir, "packaged_foods_india.csv"),
        [{"Item name": "Test Biscuit", "Brand_Name": "TestCo", "Category": "BISCUIT",
          "Sub_Category": "", "Ingredients": "Wheat flour, Sugar", "Serving_Size_g": "100",
          "Calories_kcal": "480", "Carbohydrates_g": "70", "Proteins_g": "6",
          "Total_Fat_g": "18", "Saturated_Fat_g": "9", "Trans_Fat_g": "0",
          "Sugar_g": "30", "Sodium_mg": "100", "Dietary_Fiber_g": "2",
          "Cholesterol_mg": "0", "Calcium_mg": "0", "Vitamin": "", "Iron_mg": "0",
          "Price_INR": "", "Source_of_Data": "", "Collection_Date": "",
          "Collected_By": "", "Remarks": ""}],
        ["Item name", "Brand_Name", "Category", "Sub_Category", "Ingredients",
         "Serving_Size_g", "Calories_kcal", "Carbohydrates_g", "Proteins_g",
         "Total_Fat_g", "Saturated_Fat_g", "Trans_Fat_g", "Sugar_g", "Sodium_mg",
         "Dietary_Fiber_g", "Cholesterol_mg", "Calcium_mg", "Vitamin", "Iron_mg",
         "Price_INR", "Source_of_Data", "Collection_Date", "Collected_By", "Remarks"],
    )
    usda = {
        "wheat flour": {"potassium_mg_100g": 130.0, "energy_kcal_100g": 9999.0},
        "sugar": {"potassium_mg_100g": 2.0},
    }
    rows = L._packaged(data_dir, usda)
    nutr = rows[0]["nutriments"]
    # potassium filled in from USDA...
    assert nutr["potassium_mg_100g"] == pytest.approx((130.0 + 2.0) / 2)
    # ...but every CSV-reported value is untouched, including energy — the
    # absurd 9999 USDA energy figure must never leak in over the real one.
    assert nutr["energy_kcal_100g"] == 480.0
    assert nutr["sugars_g_100g"] == 30.0


def test_packaged_without_usda_coverage_just_has_no_potassium(data_dir):
    _write_csv(
        os.path.join(data_dir, "packaged_foods_india.csv"),
        [{"Item name": "Test Biscuit", "Brand_Name": "", "Category": "", "Sub_Category": "",
          "Ingredients": "Water", "Serving_Size_g": "100", "Calories_kcal": "100",
          "Carbohydrates_g": "", "Proteins_g": "", "Total_Fat_g": "", "Saturated_Fat_g": "",
          "Trans_Fat_g": "", "Sugar_g": "", "Sodium_mg": "", "Dietary_Fiber_g": "",
          "Cholesterol_mg": "", "Calcium_mg": "", "Vitamin": "", "Iron_mg": "",
          "Price_INR": "", "Source_of_Data": "", "Collection_Date": "",
          "Collected_By": "", "Remarks": ""}],
        ["Item name", "Brand_Name", "Category", "Sub_Category", "Ingredients",
         "Serving_Size_g", "Calories_kcal", "Carbohydrates_g", "Proteins_g",
         "Total_Fat_g", "Saturated_Fat_g", "Trans_Fat_g", "Sugar_g", "Sodium_mg",
         "Dietary_Fiber_g", "Cholesterol_mg", "Calcium_mg", "Vitamin", "Iron_mg",
         "Price_INR", "Source_of_Data", "Collection_Date", "Collected_By", "Remarks"],
    )
    rows = L._packaged(data_dir, {})
    assert "potassium_mg_100g" not in rows[0]["nutriments"]
