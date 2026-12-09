import os, sqlite3, time
from cleanup import clean


def test_cleanup_removes_only_unused_data(app, tmp_path):
    db, up = app.config["DATABASE"], app.config["UPLOAD_DIR"]
    a, b = "a" * 32 + "_orig.png", "a" * 32 + "_enh.jpg"
    old_orphan, new_orphan = "b" * 32 + "_enh.jpg", "c" * 32 + "_enh.jpg"
    for fn in (a, b, old_orphan, new_orphan):
        open(os.path.join(up, fn), "wb").write(b"x" * 1000)
    old = time.time() - 48 * 3600
    for fn in (a, b, old_orphan):
        os.utime(os.path.join(up, fn), (old, old))
    con = sqlite3.connect(db)
    con.execute("INSERT INTO products(artisan_id,title_en,original_image,enhanced_image) VALUES(1,'t',?,?)", (a, b))
    con.execute("INSERT INTO events(kind,created_at) VALUES('old','2020-01-01 00:00:00')")
    con.execute("INSERT INTO events(kind) VALUES('new')")
    con.commit(); con.close()
    r = clean(db, up)
    left = set(os.listdir(up))
    assert b in left and new_orphan in left              # published enhanced photo and a fresh, possibly in-use upload stay
    assert a not in left and old_orphan not in left      # published original and a stale orphan go
    assert r["events"] == 1 and r["originals"] == 1 and r["orphans"] == 1
    assert sqlite3.connect(db).execute("SELECT original_image FROM products").fetchone()[0] is None
