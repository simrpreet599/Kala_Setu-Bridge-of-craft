"""Load DEMO data so the prototype can be shown without real buyers or market prices.
Everything inserted here is flagged is_demo=1 and labelled DEMO in the UI. It is NOT market data."""
import sqlite3, sys, os, json, secrets, uuid
from db import init_db
from werkzeug.security import generate_password_hash

DEMO_PHONE = "9000000000"      # fixed so the seed can find and replace its own demo artisan; not a real number


def seed(path):
  init_db(path)
  con = sqlite3.connect(path)
  con.execute("DELETE FROM comparables WHERE is_demo=1"); con.execute("DELETE FROM buyers WHERE is_demo=1")
  ranges = {"textile": (900, 4200), "embroidery": (1200, 5200), "pottery": (120, 650), "wood": (350, 2400), "metal": (500, 3200),
            "bamboo_cane": (180, 900), "leather": (600, 1800), "jewellery": (400, 2600), "painting_print": (700, 3800), "carpet_rug": (1500, 9000)}
  import random
  rnd = random.Random(7)
  for cat, (lo, hi) in ranges.items():
      for i in range(8):
          con.execute("INSERT INTO comparables(category,description,price,source_url,observed_on,verified,is_demo) VALUES(?,?,?,?,?,0,1)",
                      (cat, "DEMO illustrative listing", round(rnd.uniform(lo, hi), -1), "", "demo", ))
  demo_buyers = [("Demo Retailer A", "Demo Boutique (fictional)", "Retailer", "textile,embroidery,painting_print", "All India", "5 pieces"),
                 ("Demo Exporter B", "Demo Exports (fictional)", "Exporter", "carpet_rug,textile,wood,metal", "Punjab,Gujarat,Rajasthan", "50 pieces"),
                 ("Demo Institutional C", "Demo State Emporium (fictional)", "Institutional", "pottery,bamboo_cane,wood,leather,jewellery", "All India", "20 pieces")]
  for n, o, t, c, r, m in demo_buyers:
      con.execute("INSERT INTO buyers(name,org,buyer_type,categories,regions,min_order,contact,verified,is_demo) VALUES(?,?,?,?,?,?,?,0,1)", (n, o, t, c, r, m, "demo@example.invalid"))
  con.commit(); con.close()
  seed_artisan(path)
  print("Demo data loaded (flagged is_demo=1).")


def _draw(kind, path):
    """Draw a plain illustrative product picture (NOT a real photo) on a mid-grey cloth so the enhancer has something to cut out."""
    import numpy as np, cv2
    h = w = 900
    img = np.full((h, w, 3), (150, 158, 160), np.uint8)
    cv2.randn(img, (150, 158, 160), (6, 6, 6))
    if kind == "pottery":      # terracotta pot
        cv2.ellipse(img, (450, 560), (230, 250), 0, 0, 360, (60, 100, 175), -1)
        cv2.rectangle(img, (340, 250), (560, 340), (60, 100, 175), -1)
        cv2.ellipse(img, (450, 250), (110, 28), 0, 0, 360, (45, 80, 150), -1)
        cv2.ellipse(img, (450, 250), (82, 18), 0, 0, 360, (25, 40, 70), -1)
        for y in (480, 560, 640):
            cv2.ellipse(img, (450, y), (225, 16), 0, 0, 180, (30, 55, 110), 5)
    elif kind == "textile":    # folded striped cloth
        cv2.rectangle(img, (180, 230), (720, 670), (40, 60, 170), -1)
        for i, x in enumerate(range(180, 720, 54)):
            cv2.rectangle(img, (x, 230), (x + 27, 670), (50, 190, 230) if i % 2 else (30, 40, 120), -1)
        for y in range(230, 670, 44):
            cv2.line(img, (180, y), (720, y), (20, 30, 90), 3)
    else:                      # wooden bowl
        cv2.ellipse(img, (450, 470), (300, 120), 0, 0, 180, (45, 85, 130), -1)
        cv2.ellipse(img, (450, 470), (300, 70), 0, 0, 360, (70, 120, 170), -1)
        cv2.ellipse(img, (450, 470), (250, 48), 0, 0, 360, (35, 65, 105), -1)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    cv2.imwrite(path, img)


DEMO_PRODUCTS = [
    dict(kind="pottery", title_en="Hand-painted terracotta water pot", title_hi="हाथ से बना टेराकोटा घड़ा", item="pot", category="pottery",
         desc_en="DEMO listing. Wheel-thrown terracotta pot with incised bands, sun-dried and kiln-fired. Illustrative picture, not a real product.",
         desc_hi="डेमो लिस्टिंग। चाक पर बना टेराकोटा घड़ा। यह केवल उदाहरण की तस्वीर है।",
         material="terracotta clay", color="red", technique="wheel-thrown", dimensions="30 cm", low=450, high=650, price=550),
    dict(kind="textile", title_en="Handwoven striped cotton stole", title_hi="हाथ से बुना धारीदार सूती स्टोल", item="stole", category="textile",
         desc_en="DEMO listing. Soft handwoven cotton stole with blue and yellow stripes. Illustrative picture, not a real product.",
         desc_hi="डेमो लिस्टिंग। नीले और पीले रंग की धारियों वाला सूती स्टोल। यह केवल उदाहरण की तस्वीर है।",
         material="cotton", color="blue", technique="handloom", dimensions="2 meter", low=1200, high=1900, price=1500),
    dict(kind="wood", title_en="Carved sheesham wood bowl", title_hi="नक्काशीदार शीशम की कटोरी", item="wood_item", category="wood",
         desc_en="DEMO listing. Turned and polished sheesham wood bowl. Illustrative picture, not a real product.",
         desc_hi="डेमो लिस्टिंग। शीशम की लकड़ी की कटोरी। यह केवल उदाहरण की तस्वीर है।",
         material="sheesham wood", color="brown", technique="wood turning", dimensions="25 cm", low=700, high=1100, price=900),
]


def seed_artisan(path):
    """Create (or recreate) one DEMO artisan with three products and photos, so a freshly woken free Render service always has
    something to show. Pictures are drawn, then passed through the real enhancer. Set DEMO_PIN to sign in as this artisan."""
    from services import imaging
    upload_dir = os.path.join(os.path.dirname(path), "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    con = sqlite3.connect(path)
    old = con.execute("SELECT id FROM artisans WHERE phone=?", (DEMO_PHONE,)).fetchone()
    if old:
        for (a, b) in con.execute("SELECT original_image, enhanced_image FROM products WHERE artisan_id=?", (old[0],)).fetchall():
            for fn in (a, b):
                if fn and os.path.exists(os.path.join(upload_dir, fn)):
                    os.remove(os.path.join(upload_dir, fn))
        con.execute("DELETE FROM enquiries WHERE product_id IN (SELECT id FROM products WHERE artisan_id=?)", (old[0],))
        con.execute("DELETE FROM products WHERE artisan_id=?", (old[0],))
        con.execute("DELETE FROM artisans WHERE id=?", (old[0],))
    pin = os.environ.get("DEMO_PIN") or secrets.token_hex(8)      # no DEMO_PIN set means nobody can sign in as the demo artisan
    cur = con.execute("INSERT INTO artisans(name,phone,language,state,district,craft,group_name,consent,pin_hash) VALUES(?,?,?,?,?,?,?,1,?)",
                      ("Demo Artisan (fictional)", DEMO_PHONE, "hi-IN", "Punjab", "Patiala", "pottery", "Demo Craft Group",
                       generate_password_hash(pin, method="scrypt")))
    aid = cur.lastrowid
    first_pid = None
    for p in DEMO_PRODUCTS:
        uid = uuid.uuid4().hex
        src, dst = f"{uid}_orig.png", f"{uid}_enh.jpg"
        _draw(p["kind"], os.path.join(upload_dir, src))
        res = imaging.enhance(os.path.join(upload_dir, src), os.path.join(upload_dir, dst), "white")
        c = con.execute("""INSERT INTO products(artisan_id,title_en,title_hi,desc_en,desc_hi,category,item,material,color,technique,dimensions,
            original_image,enhanced_image,metrics_json,price_low,price_high,price_set,price_label,price_confidence,session_seconds)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (aid, p["title_en"], p["title_hi"], p["desc_en"], p["desc_hi"], p["category"], p["item"], p["material"], p["color"],
                         p["technique"], p["dimensions"], src, dst, json.dumps({"before": res["before"], "after": res["after"]}),
                         p["low"], p["high"], p["price"], "DEMO price band (illustrative)", "demo", 0))
        first_pid = first_pid or c.lastrowid
    con.execute("INSERT INTO enquiries(product_id,buyer_name,buyer_contact,message,quantity) VALUES(?,?,?,?,?)",
                (first_pid, "Demo Buyer (fictional)", "demo@example.invalid", "DEMO enquiry: is this available in a larger size?", "2"))
    con.commit(); con.close()


if __name__ == "__main__":
    seed(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "instance")), "kalasetu.db"))
