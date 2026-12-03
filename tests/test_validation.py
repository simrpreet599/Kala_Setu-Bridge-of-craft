"""B1 - API input validation.

Bad input must produce a clear 400 JSON error (never a 500 crash), nothing bad may be stored,
and pages must keep working even if an old bad value is already in the database.
"""
import io
import sqlite3

import pytest

NO_UNSAVED = b"Unsaved pot"


def _is_clean_400(r):
    assert r.status_code == 400, r.get_data(as_text=True)[:200]
    assert r.get_json()["error"]


# ------------------------------------------------------------------ /api/price

BAD_PRICE = [
    {"material_cost": "nan", "labour_hours": 3},
    {"material_cost": "inf", "labour_hours": 3},
    {"material_cost": [1], "labour_hours": 3},
    {"material_cost": {"a": 1}, "labour_hours": 3},
    {"material_cost": True, "labour_hours": 1},
    {"material_cost": -5, "labour_hours": 1},
    {"material_cost": 500, "labour_hours": 3, "labour_rate": "abc"},
    {"material_cost": 500, "labour_hours": 3, "labour_rate": -500},
    {"material_cost": 500, "labour_hours": 3, "margin_pct": -100},
    {"material_cost": 500, "labour_hours": 3, "margin_pct": 501},
    {"material_cost": 500, "labour_hours": 3, "overhead_pct": "1e308"},
    {"material_cost": 1e12, "labour_hours": 3},
    {"labour_hours": 20000},
    {},
]


@pytest.mark.parametrize("payload", BAD_PRICE)
def test_price_rejects_bad_numbers(artisan, payload):
    _is_clean_400(artisan.post("/api/price", json=payload))


def test_price_rejects_body_that_is_not_an_object(artisan):
    _is_clean_400(artisan.post("/api/price", json=[1, 2, 3]))
    _is_clean_400(artisan.post("/api/price", data="garbage", content_type="text/plain"))


def test_price_still_accepts_numbers_typed_as_text(artisan):
    j = artisan.post("/api/price", json={"material_cost": "1,200", "labour_hours": "2"}).get_json()
    assert j["cost_floor"] == 1540                       # (1200 + 2x100) x 1.10


def test_price_zero_margin_is_allowed(artisan):
    j = artisan.post("/api/price", json={"material_cost": 500, "labour_hours": 3, "margin_pct": 0}).get_json()
    assert j["retail"]["suggested"] == j["cost_floor"] == 880


def test_price_ignores_unhashable_item_and_category(artisan):
    r = artisan.post("/api/price", json={"material_cost": 500, "labour_hours": 1, "item": ["x"], "category": {"a": 1}})
    assert r.status_code == 200


# ------------------------------------------------------------------ /api/catalog

BAD_CATALOG = [
    {"text": 123},
    {"text": ["a"]},
    {"text": "x" * 3001},
    {"fields": "x"},
    {"fields": ["item"]},
    {"fields": {"item": ["pot"]}},
    {"fields": {"item": {"a": 1}}},
    {"fields": {"dimensions": 5}},
    {"fields": {"material_cost": "nan"}},
    {"fields": {"labour_hours": [1]}},
    {"story": 5},
    {"story": "y" * 1001},
]


@pytest.mark.parametrize("payload", BAD_CATALOG)
def test_catalog_rejects_bad_input(artisan, payload):
    _is_clean_400(artisan.post("/api/catalog", json=payload))


def test_catalog_ignores_unknown_field_names(artisan):
    j = artisan.post("/api/catalog", json={"fields": {"item": "pot", "color": "red", "hack": "<script>x</script>"}}).get_json()
    assert j["fields"]["item"] == "pot" and "hack" not in j["fields"]


def test_catalog_accepts_the_regenerate_payload_the_ui_sends(artisan):
    r = artisan.post("/api/catalog", json={"fields": {"item": "pot", "material": "", "color": "red", "technique": "", "dimensions": ""}, "story": ""})
    assert r.status_code == 200 and r.get_json()["listing"]["title_en"]


def test_catalog_accepts_spoken_text_and_story(artisan):
    r = artisan.post("/api/catalog", json={"text": "red cotton saree 6 metre", "story": "Woven by my family."})
    assert r.status_code == 200 and "Woven by my family" in r.get_json()["listing"]["desc_en"]


# ------------------------------------------------------------------ /api/products

BASE = {"title_en": "Unsaved pot", "desc_en": "Handmade clay pot."}

BAD_PUBLISH = [
    {"price": "notadict"},
    {"price": [1]},
    {"price": {"set": "zzz"}},
    {"price": {"set": -5}},
    {"price": {"set": "nan"}},
    {"price": {"set": 1e12}},
    {"price": {"low": "abc"}},
    {"price": {"label": ["x"]}},
    {"title_en": 123},
    {"title_en": ["a"]},
    {"title_en": "t" * 201},
    {"desc_en": "d" * 3001},
    {"desc_en": {"a": 1}},
    {"item": ["pot"]},
    {"material": {"a": 1}},
    {"enhanced_image": 123},
    {"enhanced_image": ["x"]},
    {"original_image": "../../etc/passwd"},
    {"session_seconds": "abc"},
    {"metrics": "text"},
    {"metrics": {"k": "v" * 6000}},
]


@pytest.mark.parametrize("extra", BAD_PUBLISH)
def test_publish_rejects_bad_input_and_stores_nothing(artisan, extra):
    _is_clean_400(artisan.post("/api/products", json={**BASE, **extra}))
    assert NO_UNSAVED not in artisan.get("/products").data


def test_publish_requires_text_title_and_description(artisan):
    _is_clean_400(artisan.post("/api/products", json={"title_en": "   ", "desc_en": "x"}))
    _is_clean_400(artisan.post("/api/products", json={"title_en": "x"}))
    _is_clean_400(artisan.post("/api/products", json=["not", "an", "object"]))


def test_publish_accepts_the_exact_payload_the_ui_sends(artisan):
    payload = {"title_en": "Red clay pot", "title_hi": "", "desc_en": "Handmade.", "desc_hi": "",
               "item": "pot", "category": None, "material": None, "color": None, "technique": None, "dimensions": None,
               "original_image": None, "enhanced_image": None, "metrics": {},
               "price": {"set": 450, "low": None, "high": None, "label": None, "confidence": None}, "session_seconds": 42}
    assert artisan.post("/api/products", json=payload).status_code == 200


def test_publish_with_a_real_enhanced_photo(artisan, photo_bytes):
    e = artisan.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "pot.png")}).get_json()
    r = artisan.post("/api/products", json={**BASE, "title_en": "Photo pot", "original_image": e["original"], "enhanced_image": e["enhanced"]})
    assert r.status_code == 200


def test_publish_accepts_price_typed_with_comma_and_shows_it(artisan, app):
    pid = artisan.post("/api/products", json={**BASE, "price": {"set": "1,200"}}).get_json()["id"]
    assert "₹1,200".encode() in app.test_client().get(f"/p/{pid}").data


def test_publish_treats_price_zero_as_not_set(artisan, app):
    pid = artisan.post("/api/products", json={**BASE, "price": {"set": 0}}).get_json()["id"]
    page = app.test_client().get(f"/p/{pid}")
    assert page.status_code == 200 and "₹0".encode() not in page.data


# ------------------------------------------------------------------ old bad data must not break pages


@pytest.mark.parametrize("bad", ["zzz", "nan", "inf", ""])
def test_pages_survive_a_bad_price_already_in_the_database(artisan, app, bad):
    pid = artisan.post("/api/products", json={**BASE, "price": {"set": 450}}).get_json()["id"]
    con = sqlite3.connect(app.config["DATABASE"])
    con.execute("UPDATE products SET price_set=?, price_low=?, price_high=?", (bad, bad, bad))
    con.commit()
    con.close()
    visitor = app.test_client()
    assert visitor.get(f"/p/{pid}").status_code == 200
    assert visitor.get("/c/1").status_code == 200
    assert artisan.get("/products").status_code == 200
