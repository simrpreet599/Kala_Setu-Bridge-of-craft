"""Sign-in PIN, lockout, admin PIN reset, and the same-origin (CSRF) check."""
import sqlite3
import time

import pytest

from db import init_db

PHONE, PIN = "9876543210", "482913"


def _db(app):
    return sqlite3.connect(app.config["DATABASE"])


def _signed_in(c):
    return c.get("/products").status_code == 200


def _login(c, phone=PHONE, pin=PIN):
    return c.post("/login", data={"phone": phone, "pin": pin})


# ------------------------------------------------------------------ PIN at registration
@pytest.mark.parametrize("pin", ["", "123", "1234567", "12ab", "abcd", "12 345 6", "1.234"])
def test_registration_refuses_a_bad_pin(client, app, pin):
    client.post("/register", data={"name": "Asha", "phone": PHONE, "pin": pin, "consent": "1"})
    assert not _signed_in(client)
    assert _db(app).execute("SELECT COUNT(*) FROM artisans").fetchone()[0] == 0


def test_pin_is_stored_hashed_never_in_plain_text(artisan, app):
    h = _db(app).execute("SELECT pin_hash FROM artisans").fetchone()[0]
    assert h and PIN not in h and ":" in h                     # e.g. "scrypt:32768:8:1$salt$hash"


def test_devanagari_digits_work_as_pin_and_phone(client, app):
    client.post("/register", data={"name": "Asha", "phone": "९८७६५४३२१०", "pin": "१२३४", "consent": "1"})
    assert _signed_in(client)
    c = app.test_client()
    _login(c, phone=PHONE, pin="1234")                         # typed with ordinary digits later
    assert _signed_in(c)


# ------------------------------------------------------------------ lockout
def test_five_wrong_pins_lock_that_number_even_for_the_right_pin(artisan, app):
    c = app.test_client()
    for _ in range(5):
        _login(c, pin="000000")
    _login(c, pin=PIN)
    assert not _signed_in(c)
    other = app.test_client()                                  # a different number is not affected
    other.post("/register", data={"name": "B", "phone": "9123456780", "pin": "5555", "consent": "1"})
    assert _signed_in(other)


def test_lockout_expires_and_a_good_login_resets_the_count(artisan, app, monkeypatch):
    c = app.test_client()
    for _ in range(5):
        _login(c, pin="000000")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 16 * 60)
    _login(c, pin=PIN)
    assert _signed_in(c)
    c2 = app.test_client()
    for _ in range(4):                                         # count was cleared by the good login: 4 misses do not lock
        _login(c2, pin="000000")
    _login(c2, pin=PIN)
    assert _signed_in(c2)


def test_unknown_numbers_can_be_throttled_too(app):
    c = app.test_client()
    for _ in range(6):
        _login(c, phone="9000000001", pin="1111")
    assert not _signed_in(c)


# ------------------------------------------------------------------ accounts made before PINs existed
def test_old_account_without_a_pin_cannot_sign_in_until_reset(app):
    con = _db(app)
    con.execute("INSERT INTO artisans(name,phone,consent,pin_hash) VALUES('Old',?,1,NULL)", ("9111111111",))
    con.commit()
    c = app.test_client()
    for pin in ("", "0000", "123456"):
        _login(c, phone="9111111111", pin=pin)
        assert not _signed_in(c)
    app.config["ADMIN_KEY"] = "secret"
    assert c.post("/admin/artisans/reset-pin", data={"key": "secret", "phone": "9111111111", "pin": "654321"}).status_code == 200
    _login(c, phone="9111111111", pin="654321")
    assert _signed_in(c)


def test_database_made_before_pins_gets_the_column_added(tmp_path):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE artisans(id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT UNIQUE NOT NULL, consent INTEGER NOT NULL DEFAULT 0)")
    con.execute("INSERT INTO artisans(name,phone,consent) VALUES('Old','9222222222',1)")
    con.commit()
    con.close()
    init_db(path)
    con = sqlite3.connect(path)
    assert "pin_hash" in {r[1] for r in con.execute("PRAGMA table_info(artisans)")}
    assert con.execute("SELECT name FROM artisans").fetchone()[0] == "Old"      # existing rows survive


# ------------------------------------------------------------------ admin PIN reset
def test_admin_pin_reset_needs_the_key_and_a_valid_pin(artisan, app):
    c = app.test_client()
    form = {"phone": PHONE, "pin": "246810"}
    assert c.post("/admin/artisans/reset-pin", data={**form, "key": "anything"}).status_code == 403     # no key configured
    app.config["ADMIN_KEY"] = "secret"
    assert c.post("/admin/artisans/reset-pin", data={**form, "key": "wrong"}).status_code == 403
    assert c.post("/admin/artisans/reset-pin", data={**form, "key": "wrong-ключ"}).status_code == 403
    assert c.post("/admin/artisans/reset-pin", data=form).status_code == 403
    assert c.post("/admin/artisans/reset-pin", data={"key": "secret", "phone": PHONE, "pin": "12"}).status_code == 400
    assert c.post("/admin/artisans/reset-pin", data={"key": "secret", "phone": "9000000000", "pin": "246810"}).status_code == 404
    _login(c)
    assert _signed_in(c)                                       # nothing above changed the real PIN


def test_admin_pin_reset_replaces_the_pin_and_clears_a_lockout(artisan, app):
    app.config["ADMIN_KEY"] = "secret"
    c = app.test_client()
    for _ in range(5):
        _login(c, pin="000000")
    assert c.post("/admin/artisans/reset-pin", data={"key": "secret", "phone": PHONE, "pin": "246810"}).status_code == 200
    _login(c, pin=PIN)
    assert not _signed_in(c)                                   # old PIN is dead
    _login(c, pin="246810")
    assert _signed_in(c)


# ------------------------------------------------------------------ same-origin (CSRF) check
@pytest.mark.parametrize("hdr", [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Referer": "https://evil.example/page"}])
def test_cross_site_posts_are_refused(artisan, hdr):
    assert artisan.post("/api/price", json={"material_cost": 500, "labour_hours": 3}, headers=hdr).status_code == 403
    assert artisan.post("/comparables", data={"category": "textile", "price": "900"}, headers=hdr).status_code == 403
    assert artisan.post("/login", data={"phone": PHONE, "pin": PIN}, headers=hdr).status_code == 403


def test_cross_site_post_does_not_change_anything(artisan, app):
    artisan.post("/comparables", data={"category": "textile", "price": "900"}, headers={"Origin": "https://evil.example"})
    assert _db(app).execute("SELECT COUNT(*) FROM comparables").fetchone()[0] == 0


@pytest.mark.parametrize("hdr", [{"Origin": "http://localhost"}, {"Referer": "http://localhost/comparables"}, {}])
def test_same_site_and_header_less_posts_still_work(artisan, hdr):
    assert artisan.post("/api/price", json={"material_cost": 500, "labour_hours": 3}, headers=hdr).status_code == 200


def test_get_requests_are_never_blocked_by_the_origin_check(artisan):
    assert artisan.get("/products", headers={"Origin": "https://evil.example"}).status_code == 200
