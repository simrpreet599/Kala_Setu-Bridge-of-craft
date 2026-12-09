"""KalaSetu automated tests.  Run from the repo root:  python -m pytest -q"""
import io
import os

import pytest

from services import cataloger, matching, pricing

# ------------------------------------------------------------------ registration & sign-in


def test_register_creates_account_and_signs_in(client):
    r = client.post("/register", data={"name": "Asha", "phone": "9876543210", "pin": "4829", "consent": "1", "state": "Punjab", "craft": "pottery"})
    assert r.status_code == 302
    assert client.get("/products").status_code == 200          # login-protected page is now reachable


@pytest.mark.parametrize("data", [
    {"name": "Asha", "phone": "9876543210", "pin": "4829"},                  # consent missing
    {"name": "Asha", "phone": "12345", "pin": "4829", "consent": "1"},       # phone too short
    {"name": "  ", "phone": "9876543210", "pin": "4829", "consent": "1"},    # blank name
    {"name": "Asha", "phone": "9876543210", "consent": "1"},                 # no PIN
])
def test_register_validation_rejects_bad_input(client, data):
    client.post("/register", data=data)
    assert client.get("/products").status_code != 200          # still signed out


def test_duplicate_phone_is_rejected(artisan, app):
    other = app.test_client()
    other.post("/register", data={"name": "Someone Else", "phone": "9876543210", "pin": "7777", "consent": "1"})
    assert other.get("/products").status_code != 200


def test_login_needs_the_right_number_and_pin(artisan, app):
    c = app.test_client()
    for data in ({"phone": "9000000000", "pin": "482913"},      # unknown number
                 {"phone": "9876543210"},                       # number alone is no longer enough
                 {"phone": "9876543210", "pin": ""},
                 {"phone": "9876543210", "pin": "000000"}):     # wrong PIN
        c.post("/login", data=data)
        assert c.get("/products").status_code != 200
    c.post("/login", data={"phone": "9876543210", "pin": "482913"})
    assert c.get("/products").status_code == 200


# ------------------------------------------------------------------ image upload & enhancement


def test_enhance_requires_login(client, photo_bytes):
    r = client.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "pot.png")})
    assert r.status_code == 401


def test_enhance_rejects_unsupported_file_type(artisan, photo_bytes):
    # A perfectly valid image with the wrong extension must still be refused by the type check.
    r = artisan.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "notes.txt")})
    assert r.status_code == 400
    assert "JPG, PNG or WebP" in r.get_json()["error"]


def test_enhance_rejects_corrupt_image(artisan):
    r = artisan.post("/api/enhance", data={"photo": (io.BytesIO(b"not really a jpeg"), "fake.jpg")})
    assert r.status_code == 400


def test_enhance_accepts_valid_photo(artisan, app, photo_bytes):
    r = artisan.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "pot.png"), "bg": "white"})
    assert r.status_code == 200
    j = r.get_json()
    assert os.path.exists(os.path.join(app.config["UPLOAD_DIR"], j["enhanced"]))
    assert "background_removed" in j and "warnings" in j


# ------------------------------------------------------------------ multilingual cataloguing


def test_catalog_extracts_english_attributes():
    f = cataloger.extract("red cotton saree 6 metre, material cost 800 rupees, price 3500")
    assert (f["item"], f["category"], f["material"], f["color"]) == ("saree", "textile", "cotton", "red")
    assert f["material_cost"] == 800 and f["asking_price"] == 3500


def test_catalog_extracts_hindi_attributes():
    f = cataloger.extract("नीली सूती साड़ी हाथ से बुनी 6 मीटर")
    assert (f["item"], f["material"], f["color"]) == ("saree", "cotton", "blue")


@pytest.mark.parametrize("text", [
    "ਲਾਲ ਮਿੱਟੀ ਦਾ ਘੜਾ",          # Punjabi
    "લાલ માટીનું માટલું",          # Gujarati
    "লাল মাটির হাঁড়ি",           # Bengali
    "சிவப்பு மண் பானை",          # Tamil
    "ఎరుపు మట్టి కుండ",           # Telugu
])
def test_catalog_recognises_a_red_clay_pot_in_each_language(text):
    f = cataloger.extract(text)
    assert (f["item"], f["category"], f["material"], f["color"]) == ("pot", "pottery", "clay", "red")


def test_catalog_converts_days_to_hours_with_flag():
    f = cataloger.extract("2 दिन लगे")
    assert f["labour_hours"] == 12 and f["hours_from_days_assumption"] is True


def test_catalog_api_reports_missing_details(artisan):
    j = artisan.post("/api/catalog", json={"text": "red cotton saree"}).get_json()
    assert j["fields"]["item"] == "saree"
    assert j["listing"]["missing"]                              # price info was not given
    assert j["listing"]["title_en"] and j["listing"]["desc_hi"]


# ------------------------------------------------------------------ pricing assistant


def test_cost_plus_formula_matches_report():
    # Report section 6.14: LC = 3x100 = 300, DC = 800, CF = 880, TP = 1056
    r = pricing.suggest(500, 3, [])
    assert (r["labour_cost"], r["direct_cost"], r["cost_floor"]) == (300, 800, 880)
    assert r["retail"]["suggested"] == 1056


def test_no_comparables_gives_cost_only_estimate_with_warning():
    r = pricing.suggest(500, 3, [])
    assert r["comparables"] is None
    assert any("No comparable" in n for n in r["notes"])
    assert r["confidence"] == "Low"


def test_comparable_percentile_band():
    comps = [{"price": p, "verified": 1, "is_demo": 0} for p in (100, 200, 300, 400, 500)]   # only verified rows count (B3)
    band = pricing.suggest(10, 1, comps)["comparables"]
    assert (band["low"], band["median"], band["high"], band["n"]) == (200, 300, 400, 5)


def test_demo_comparables_are_flagged_and_never_raise_confidence():
    comps = [{"price": p, "verified": 0, "is_demo": 1} for p in (500, 600, 700, 800)]
    r = pricing.suggest(100, 1, comps)
    assert r["confidence"] == "Low"
    assert any("DEMO" in n for n in r["notes"])


def test_suggested_price_never_below_cost_floor():
    comps = [{"price": 50, "verified": 1, "is_demo": 0}] * 12
    r = pricing.suggest(500, 3, comps)
    assert r["retail"]["suggested"] >= r["cost_floor"]


def test_price_api_returns_breakdown(artisan):
    j = artisan.post("/api/price", json={"material_cost": 500, "labour_hours": 3, "item": "saree"}).get_json()
    assert j["cost_floor"] == 880 and j["retail"]["suggested"] == 1056


# ------------------------------------------------------------------ buyer matching & channels


def test_buyer_ranking_scores_category_region_and_verification():
    product, artisan = {"category": "textile"}, {"state": "Punjab"}
    buyers = [
        {"name": "A", "categories": "textile", "regions": "Gujarat", "verified": 0},          # category only      -> 3
        {"name": "B", "categories": "textile", "regions": "Punjab", "verified": 0},          # + region           -> 5
        {"name": "C", "categories": "textile", "regions": "All India", "verified": 1},       # + region + verified -> 6
        {"name": "D", "categories": "pottery", "regions": "All India", "verified": 1},       # wrong category      -> excluded
    ]
    ranked = matching.rank_buyers(product, artisan, buyers)
    assert [(b["name"], b["score"]) for b in ranked] == [("C", 6), ("B", 5), ("A", 3)]
    assert "Verified buyer" in ranked[0]["reasons"]


def test_channels_file_is_complete_and_filters_by_category():
    allch = matching.channels_for(None)
    assert len(allch) == 6
    for c in allch:
        assert {"name", "type", "url", "categories", "why", "typically_needed", "note"} <= set(c)
        assert c["url"].startswith("https://")
    assert all("carpet_rug" in c["categories"] for c in matching.channels_for("carpet_rug"))


# ------------------------------------------------------------------ products, public pages, enquiries


def _publish(client, **extra):
    body = {"title_en": "Red clay pot", "desc_en": "Handmade clay pot.", "item": "pot", "category": "pottery",
            "price": {"low": 300, "high": 500, "set": 450, "label": "Suggested", "confidence": "Low"}}
    body.update(extra)
    return client.post("/api/products", json=body)


def test_publish_requires_title_and_description(artisan):
    assert artisan.post("/api/products", json={"title_en": "Only title"}).status_code == 400


def test_publish_requires_login(client):
    assert _publish(client).status_code == 401


def test_published_product_has_public_page(artisan, app):
    pid = _publish(artisan).get_json()["id"]
    r = app.test_client().get(f"/p/{pid}")                      # a different, signed-out visitor
    assert r.status_code == 200 and b"Red clay pot" in r.data


def test_public_catalogue_page_lists_artisan_products(artisan, app):
    _publish(artisan)
    r = app.test_client().get("/c/1")
    assert r.status_code == 200 and b"Red clay pot" in r.data


def test_enquiry_is_stored_and_shown_to_artisan(artisan, app):
    pid = _publish(artisan).get_json()["id"]
    visitor = app.test_client()
    visitor.post(f"/p/{pid}/enquire", data={"buyer_name": "Ravi", "buyer_contact": "ravi@example.com", "message": "50 pieces?", "quantity": "50"})
    assert b"Ravi" in artisan.get("/enquiries").data


def test_enquiry_without_contact_is_not_stored(artisan, app):
    pid = _publish(artisan).get_json()["id"]
    app.test_client().post(f"/p/{pid}/enquire", data={"buyer_name": "Ravi", "buyer_contact": ""})
    assert b"Ravi" not in artisan.get("/enquiries").data


def test_enquiry_for_missing_product_returns_404(client):
    assert client.post("/p/999/enquire", data={"buyer_name": "A", "buyer_contact": "b"}).status_code == 404


def test_buyer_registration_is_saved_as_unverified(artisan):
    artisan.post("/buyers/register", data={"name": "Meera", "contact": "meera@example.com", "categories": "pottery", "regions": "All India"})
    _publish(artisan)
    page = artisan.get("/buyers").data
    assert b"Meera" in page and b"nverified" in page


# ------------------------------------------------------------------ every page loads


@pytest.mark.parametrize("path", ["/", "/products", "/products/new", "/enquiries", "/comparables", "/metrics",
                                  "/buyers", "/buyers/register", "/channels"])
def test_pages_load(artisan, path):
    assert artisan.get(path).status_code == 200
