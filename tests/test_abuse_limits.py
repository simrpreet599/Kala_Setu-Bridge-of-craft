"""Anonymous and signed-in clients must not be able to fill the disk or database (review issues 1-3)."""
import io, os, sqlite3, time
from app import create_app


def rows(app, sql):
    return sqlite3.connect(app.config["DATABASE"]).execute(sql).fetchall()


# ---- issue 1: field lengths, body size, rate limits
def test_huge_buyer_registration_is_refused_before_it_is_stored(app, client):
    r = client.post("/buyers/register", data={"name": "x" * (5 * 1024 * 1024), "contact": "y" * (5 * 1024 * 1024)})
    assert r.status_code == 413
    assert rows(app, "SELECT COUNT(*) FROM buyers WHERE is_demo=0") == [(0,)]


def test_long_fields_on_buyer_registration_are_rejected_not_stored(app, client):
    r = client.post("/buyers/register", data={"name": "x" * 5000, "contact": "9876543210"}, follow_redirects=True)
    assert b"too long" in r.data
    assert rows(app, "SELECT COUNT(*) FROM buyers WHERE is_demo=0") == [(0,)]


def test_buyer_registration_still_works_normally(app, client):
    client.post("/buyers/register", data={"name": "Meera", "contact": "meera@example.com", "regions": "Punjab", "categories": ["textile", "pottery"]})
    assert rows(app, "SELECT name, contact, categories FROM buyers WHERE is_demo=0") == [("Meera", "meera@example.com", "textile,pottery")]


def test_huge_artisan_registration_is_refused(app, client):
    r = client.post("/register", data={"name": "x" * (5 * 1024 * 1024), "phone": "9876543210", "pin": "1234", "consent": "1"})
    assert r.status_code == 413
    assert rows(app, "SELECT COUNT(*) FROM artisans") == [(0,)]


def test_long_name_on_artisan_registration_is_rejected(app, client):
    r = client.post("/register", data={"name": "x" * 5000, "phone": "9876543210", "pin": "1234", "consent": "1", "state": "Punjab", "craft": "textile"},
                    follow_redirects=True)
    assert b"too long" in r.data
    assert rows(app, "SELECT COUNT(*) FROM artisans") == [(0,)]


def test_only_the_photo_upload_may_have_a_big_body(artisan):
    r = artisan.post("/api/catalog", json={"text": "a pot", "story": "s" * (100 * 1024)})
    assert r.status_code == 413


def test_enquiries_are_rate_limited_per_address(app, artisan):
    artisan.post("/api/products", json={"title_en": "Pot", "desc_en": "A clay pot"})
    app.config["RATE_LIMIT"] = True
    codes = [artisan.post("/p/1/enquire", data={"buyer_name": "B", "buyer_contact": "9999999999"}).status_code for _ in range(25)]
    assert codes[:20] == [302] * 20 and 429 in codes[20:]


def test_registrations_are_rate_limited_per_address(app, client):
    app.config["RATE_LIMIT"] = True
    codes = [client.post("/buyers/register", data={"name": f"B{i}", "contact": "c"}).status_code for i in range(12)]
    assert codes[:10] == [302] * 10 and codes[10:] == [429, 429]


# ---- issue 2: photo quota and originals
def test_photo_improvements_are_limited_per_artisan_per_hour(app, artisan, photo_bytes):
    con = sqlite3.connect(app.config["DATABASE"])
    for _ in range(20):
        con.execute("INSERT INTO events(artisan_id,kind) VALUES(1,'enhance')")
    con.commit(); con.close()
    r = artisan.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "a.png")}, content_type="multipart/form-data")
    assert r.status_code == 429 and "Too many" in r.get_json()["error"]
    assert os.listdir(app.config["UPLOAD_DIR"]) == []


def test_old_enhance_events_do_not_count(app, artisan, photo_bytes):
    con = sqlite3.connect(app.config["DATABASE"])
    for _ in range(20):
        con.execute("INSERT INTO events(artisan_id,kind,created_at) VALUES(1,'enhance',datetime('now','-3 hours'))")
    con.commit(); con.close()
    r = artisan.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "a.png")}, content_type="multipart/form-data")
    assert r.status_code == 200


def test_original_photo_is_deleted_when_the_product_is_published(app, artisan, photo_bytes):
    e = artisan.post("/api/enhance", data={"photo": (io.BytesIO(photo_bytes), "a.png")}, content_type="multipart/form-data").get_json()
    up = app.config["UPLOAD_DIR"]
    assert os.path.exists(os.path.join(up, e["original"]))
    r = artisan.post("/api/products", json={"title_en": "Pot", "desc_en": "Clay pot", "original_image": e["original"], "enhanced_image": e["enhanced"]})
    assert r.status_code == 200
    assert not os.path.exists(os.path.join(up, e["original"]))
    assert os.path.exists(os.path.join(up, e["enhanced"]))
    assert rows(app, "SELECT original_image FROM products") == [(None,)]


# ---- issue 3: clean-up
def test_app_still_boots_when_startup_cleanup_fails(tmp_path, monkeypatch):
    import cleanup
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SEED_DEMO", raising=False)
    monkeypatch.setattr(cleanup, "clean", lambda *a, **k: (_ for _ in ()).throw(OSError("No space left on device")))
    app = create_app()
    assert app.test_client().get("/").status_code == 200


def test_cleanup_survives_a_failing_vacuum(app, monkeypatch):
    import cleanup
    real = sqlite3.connect

    class Con:
        def __init__(self, c): self.c = c
        def execute(self, sql, *a):
            if sql == "VACUUM":
                raise sqlite3.OperationalError("database or disk is full")
            return self.c.execute(sql, *a)
        def __getattr__(self, n): return getattr(self.c, n)

    monkeypatch.setattr(cleanup.sqlite3, "connect", lambda *a, **k: Con(real(*a, **k)))
    r = cleanup.clean(app.config["DATABASE"], app.config["UPLOAD_DIR"])
    assert r["vacuum_failed"] is True


def test_hourly_cleanup_runs_from_requests_without_vacuum(tmp_path, monkeypatch):
    import cleanup
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SEED_DEMO", raising=False)
    app = create_app({"TESTING": True, "PERIODIC_CLEANUP": True, "CLEANUP_INTERVAL": 0.05, "PIN_HASH_METHOD": "pbkdf2:sha256:1000"})
    old = os.path.join(app.config["UPLOAD_DIR"], "d" * 32 + "_enh.jpg")
    open(old, "wb").write(b"x")
    os.utime(old, (time.time() - 48 * 3600,) * 2)
    calls = []
    real = cleanup.clean
    monkeypatch.setattr(cleanup, "clean", lambda *a, **k: (calls.append(k), real(*a, **k))[1])
    c = app.test_client()
    c.get("/")
    time.sleep(0.1)
    c.get("/")
    assert calls and calls[0].get("vacuum") is False
    assert not os.path.exists(old)
