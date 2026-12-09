"""B3 - comparable prices: only verified (or labelled DEMO) rows may influence pricing, and the form must be safe."""
import sqlite3

import pytest

PRICE = {"material_cost": 500, "labour_hours": 3, "item": "saree"}      # textile; cost floor 880, suggested 1056 with no data


def _add(client, **kw):
    data = {"category": "textile", "price": "1", "description": "x", "source_url": "https://example.com/a", "observed_on": "2026-11-01"}
    data.update(kw)
    return client.post("/comparables", data=data)


def _db(app):
    return sqlite3.connect(app.config["DATABASE"])


def _price(client):
    return client.post("/api/price", json=PRICE).get_json()


def test_unverified_user_comparables_cannot_move_prices(artisan):
    before = _price(artisan)
    for _ in range(12):
        _add(artisan, price="1")                         # the poisoning attack from the review
    after = _price(artisan)
    assert after["retail"] == before["retail"] and after["comparables"] is None


def test_an_absurd_comparable_is_refused(artisan, app):
    _add(artisan, price="1e30")
    assert _db(app).execute("SELECT COUNT(*) FROM comparables").fetchone()[0] == 0


def test_verified_comparables_are_used(artisan, app):
    app.config["ADMIN_KEY"] = "secret"
    for p in (1000, 1500, 2000, 2500):
        _add(artisan, price=str(p))
    ids = [r[0] for r in _db(app).execute("SELECT id FROM comparables").fetchall()]
    for i in ids:
        assert app.test_client().post(f"/admin/comparables/{i}/verify", data={"key": "secret"}).status_code == 200
    band = _price(artisan)["comparables"]
    assert band["n"] == 4 and band["median"] == 1750


def test_demo_comparables_still_feed_the_band_and_are_flagged(artisan, app):
    con = _db(app)
    con.executemany("INSERT INTO comparables(category,description,price,source_url,observed_on,verified,is_demo) VALUES('textile','DEMO',?,'','demo',0,1)",
                    [(900,), (1200,), (1500,), (1800,)])
    con.commit()
    j = _price(artisan)
    assert j["comparables"]["n"] == 4 and any("DEMO" in n for n in j["notes"])


def test_admin_verify_needs_the_correct_key(artisan, app):
    _add(artisan)
    c = app.test_client()
    assert c.post("/admin/comparables/1/verify", data={"key": "anything"}).status_code == 403    # no key configured
    app.config["ADMIN_KEY"] = "secret"
    assert c.post("/admin/comparables/1/verify", data={"key": "wrong"}).status_code == 403
    assert c.post("/admin/comparables/1/verify", data={"key": "wrong-ключ"}).status_code == 403   # non-ASCII must not crash
    assert c.post("/admin/comparables/1/verify", data={}).status_code == 403
    assert c.post("/admin/comparables/99/verify", data={"key": "secret"}).status_code == 404


def test_cannot_verify_a_row_without_a_source_link(artisan, app):
    app.config["ADMIN_KEY"] = "secret"
    _add(artisan, source_url="")
    r = app.test_client().post("/admin/comparables/1/verify", data={"key": "secret"})
    assert r.status_code == 400 and "source" in r.get_json()["error"].lower()


def test_verification_can_be_withdrawn(artisan, app):
    app.config["ADMIN_KEY"] = "secret"
    _add(artisan, price="1500")
    c = app.test_client()
    c.post("/admin/comparables/1/verify", data={"key": "secret"})
    c.post("/admin/comparables/1/verify", data={"key": "secret", "verified": "0"})
    assert _db(app).execute("SELECT verified FROM comparables").fetchone()[0] == 0


@pytest.mark.parametrize("bad", [
    {"category": "zzz"}, {"category": ""},
    {"price": "nan"}, {"price": "inf"}, {"price": "-50"}, {"price": "0"}, {"price": "1e30"}, {"price": "abc"}, {"price": ""},
    {"source_url": "javascript:alert(1)"}, {"source_url": "ftp://x.example/a"},
    {"observed_on": "not-a-date"}, {"observed_on": "2026-13-45"},
    {"description": "d" * 201},
])
def test_comparable_form_rejects_bad_input_and_stores_nothing(artisan, app, bad):
    r = _add(artisan, **bad)
    assert r.status_code == 302                                           # back to the form with a message, never a crash
    assert _db(app).execute("SELECT COUNT(*) FROM comparables").fetchone()[0] == 0
    assert artisan.get("/comparables").status_code == 200


def test_valid_comparable_is_saved_as_unverified_and_says_so(artisan, app):
    _add(artisan, price="1,500".replace(",", ""))
    page = artisan.get("/comparables").data
    assert b"Unverified" in page and b"not used in pricing" in page
    assert _db(app).execute("SELECT verified, is_demo FROM comparables").fetchone() == (0, 0)


def test_comparables_page_survives_a_bad_category_already_in_the_database(artisan, app):
    con = _db(app)
    con.execute("INSERT INTO comparables(category,price,verified,is_demo) VALUES('zzz',100,0,0)")
    con.commit()
    assert artisan.get("/comparables").status_code == 200
