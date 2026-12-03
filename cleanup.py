"""Remove data nobody can see, so a small disk (Render free/starter) does not fill up.

  1. Orphan uploads: photos from 'Improve photo' that were never published (retries, abandoned sessions), older than 24 h.
  2. Original photos of PUBLISHED products: no page shows them, only the enhanced picture is used.
  3. Old activity-log rows (the events table) beyond 90 days, then VACUUM to give the space back.
Runs at start-up (see create_app) and can be run by hand:  python cleanup.py [data_dir]"""
import os, sys, time, sqlite3


def clean(db_path, upload_dir, max_age_hours=24, keep_event_days=90, drop_originals=True, vacuum=True):
    freed = {"orphans": 0, "originals": 0, "events": 0, "bytes": 0}
    con = sqlite3.connect(db_path)
    try:
        if drop_originals:
            for pid, fn in con.execute("SELECT id, original_image FROM products WHERE original_image IS NOT NULL").fetchall():
                path = os.path.join(upload_dir, fn)
                if os.path.exists(path):
                    freed["bytes"] += os.path.getsize(path)
                    os.remove(path)
                    freed["originals"] += 1
                con.execute("UPDATE products SET original_image=NULL WHERE id=?", (pid,))
        used = {r[0] for r in con.execute("SELECT original_image FROM products UNION SELECT enhanced_image FROM products") if r[0]}
        cutoff = time.time() - max_age_hours * 3600
        for fn in os.listdir(upload_dir):
            path = os.path.join(upload_dir, fn)
            if fn not in used and os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                freed["bytes"] += os.path.getsize(path)
                os.remove(path)
                freed["orphans"] += 1
        freed["events"] = con.execute("DELETE FROM events WHERE created_at < datetime('now', ?)", (f"-{keep_event_days} days",)).rowcount
        con.commit()
        if vacuum:
            try:
                con.execute("VACUUM")            # needs spare disk about the size of the database
            except sqlite3.Error:
                freed["vacuum_failed"] = True    # the deletions above already happened; do not fail the whole run
    finally:
        con.close()
    return freed


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance"))
    r = clean(os.path.join(d, "kalasetu.db"), os.path.join(d, "uploads"))
    print(f"Removed {r['orphans']} orphan uploads, {r['originals']} original photos, {r['events']} old log rows ({r['bytes'] / 1e6:.1f} MB freed).")
