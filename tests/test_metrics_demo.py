import re
import sqlite3
from seed_demo import seed_artisan


def test_demo_artisan_is_not_counted_in_metrics(app, client):
    seed_artisan(app.config["DATABASE"])
    assert sqlite3.connect(app.config["DATABASE"]).execute("SELECT COUNT(*) FROM products").fetchone()[0] == 3    # demo products exist ...
    stats = re.findall(r'<div class="stat"[^>]*>(.*?)</div>([^<]*)', client.get("/metrics").get_data(as_text=True))
    counted = {label: value for value, label in stats}
    assert counted["Artisans registered"] == "0" and counted["Listings published"] == "0" and counted["Buyer enquiries"] == "0"   # ... but not counted
    assert client.get("/c/1").status_code == 200
