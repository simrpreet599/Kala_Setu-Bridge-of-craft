"""KalaSetu - AI-assisted cataloging and market-linkage MVP for artisans (Flask + SQLite)."""
from __future__ import annotations
import hmac, json, math, os, re, secrets, time, unicodedata, uuid
from datetime import datetime
from collections import deque
from functools import wraps
from urllib.parse import urlparse
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from flask import (Flask, abort, flash, jsonify, redirect, render_template, request, send_from_directory, session, url_for)
from db import close_db, get_db, init_db
from services import cataloger, imaging, lexicon as L, matching, pricing

BASE = os.path.dirname(os.path.abspath(__file__))
STATES = ["Andhra Pradesh", "Assam", "Bihar", "Chhattisgarh", "Gujarat", "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala",
          "Madhya Pradesh", "Maharashtra", "Manipur", "Odisha", "Punjab", "Rajasthan", "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh",
          "Uttarakhand", "West Bengal", "Jammu & Kashmir", "Other"]
UI = {  # minimal bilingual UI (English / Hindi)
    "en": {"home": "Home", "add": "Add product", "mine": "My products", "enq": "Enquiries", "buyers": "Find buyers", "channels": "Official channels",
           "logout": "Sign out", "tagline": "From craft to catalogue to customer."},
    "hi": {"home": "होम", "add": "उत्पाद जोड़ें", "mine": "मेरे उत्पाद", "enq": "पूछताछ", "buyers": "खरीदार खोजें", "channels": "सरकारी / आधिकारिक माध्यम",
           "logout": "साइन आउट", "tagline": "शिल्प से कैटलॉग, कैटलॉग से ग्राहक तक।"},
}


PIN_RE = re.compile(r"[0-9]{4,6}")
DUMMY_PIN_HASH = generate_password_hash("000000")     # checked for unknown numbers so sign-in takes the same time either way
LOGIN_MAX_FAILS, LOGIN_WINDOW = 5, 15 * 60            # 5 wrong PINs for one number locks that number for 15 minutes


def ascii_digits(v):
    """Turn Devanagari / Bengali / other Unicode digits into 0-9 (Hindi keyboards often type them)."""
    out = []
    for ch in v or "":
        try:
            out.append(str(unicodedata.digit(ch)) if ch.isdigit() else ch)
        except ValueError:
            out.append(ch)
    return "".join(out)


def clean_phone(v):
    return re.sub(r"\D", "", ascii_digits(v))[-10:]


# ---------------------------------------------------------------------- input validation
class BadInput(ValueError):
    """A request field is missing, the wrong type or out of range. Returned to the caller as a 400 JSON error."""


def num(v, label, lo=0.0, hi=10_000_000.0, default=None):
    """Return v as a finite float within [lo, hi]. Empty/None gives `default`. Raises BadInput otherwise."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise BadInput(f"{label}: please enter a number.")
    try:
        x = float(v.replace(",", "").replace("₹", "").strip()) if isinstance(v, str) else float(v)
    except ValueError:
        raise BadInput(f"{label}: please enter numbers only.") from None
    if not math.isfinite(x) or x < lo or x > hi:
        raise BadInput(f"{label} must be between {lo:g} and {hi:,.0f}.")
    return x


def text(v, label, max_len=300, required=False):
    """Return v as a stripped string (empty gives None). Raises BadInput for non-text or over-long values."""
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise BadInput(f"{label} must be text.")
    v = v.strip()
    if required and not v:
        raise BadInput(f"{label} is required.")
    if len(v) > max_len:
        raise BadInput(f"{label} is too long (maximum {max_len} characters).")
    return v or None


def clean_source_url(v, label="Source link"):
    """Empty is allowed (the row just cannot be verified later). Otherwise it must be a plain http(s) link."""
    v = text(v, label, 300)
    if not v:
        return ""
    try:
        u = urlparse(v)
    except ValueError:
        u = None
    if u is None or u.scheme not in ("http", "https") or not u.netloc or re.search(r"\s", v):
        raise BadInput(f"{label} must be a web link starting with http:// or https://.")
    return v


def clean_date(v, label="Date observed"):
    """Empty is allowed. Otherwise it must be a real calendar date written YYYY-MM-DD."""
    v = text(v, label, 20)
    if not v:
        return ""
    try:
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        raise BadInput(f"{label} must be a real date (YYYY-MM-DD).") from None
    return v


def json_body():
    """The JSON request body if it is an object, otherwise an empty dict (a list or garbage must not crash a route)."""
    d = request.get_json(force=True, silent=True)
    return d if isinstance(d, dict) else {}


CATALOG_TEXT_FIELDS = ("item", "category", "material", "color", "technique", "dimensions")
CATALOG_NUM_FIELDS = ("material_cost", "asking_price", "labour_hours")


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_path=os.path.join(BASE, "instance"))
    data_dir = os.environ.get("DATA_DIR", app.instance_path)  # set DATA_DIR to a persistent disk when deployed
    os.makedirs(data_dir, exist_ok=True)
    app.config.update(DATABASE=os.path.join(data_dir, "kalasetu.db"), UPLOAD_DIR=os.path.join(data_dir, "uploads"),
                      MAX_CONTENT_LENGTH=12 * 1024 * 1024, ADMIN_KEY=os.environ.get("KALASETU_ADMIN_KEY", ""),
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")), PIN_HASH_METHOD="scrypt")
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)
    if os.environ.get("RENDER") and not test_config:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)   # behind Render's proxy: see the real client IP (needed for rate limits)
    if os.environ.get("SECRET_KEY"):
        app.secret_key = os.environ["SECRET_KEY"]
    else:
        keyfile = os.path.join(data_dir, "secret.key")
        if not os.path.exists(keyfile):
            with open(keyfile, "w") as fh:
                fh.write(secrets.token_hex(32))
        with open(keyfile) as fh:
            app.secret_key = fh.read()
    if test_config:
        app.config.update(test_config)
    app.config.setdefault("SMALL_BODY_LIMIT", 64 * 1024)        # every POST except the photo upload
    app.config.setdefault("ENHANCE_PER_HOUR", 20)               # photo improvements per artisan per hour
    app.config.setdefault("PERIODIC_CLEANUP", not test_config)
    app.config.setdefault("CLEANUP_INTERVAL", 3600)             # seconds between background clean-ups
    app.config.setdefault("RATE_LIMIT", not test_config)
    init_db(app.config["DATABASE"])
    if os.environ.get("SEED_DEMO") == "1" and not test_config:
        from seed_demo import seed
        seed(app.config["DATABASE"])
    if not test_config:
        from cleanup import clean
        try:
            clean(app.config["DATABASE"], app.config["UPLOAD_DIR"])  # drop orphan/original photos and old log rows (see cleanup.py)
        except Exception:                                            # e.g. a full disk: the app must still boot so it can recover
            app.logger.exception("startup cleanup failed")
    app.teardown_appcontext(close_db)

    @app.errorhandler(BadInput)
    def bad_input(e):
        return jsonify(error=str(e)), 400

    @app.errorhandler(413)
    def too_large(e):
        if request.endpoint != "api_enhance":
            return jsonify(error="That request is too large."), 413
        mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
        return jsonify(error=f"That file is too large (the limit is {mb} MB). Please choose a smaller photo."), 413

    @app.before_request
    def small_bodies():
        """Only the photo upload may be big. Every other POST is a few fields, so a huge body is refused before it is read."""
        if request.method == "POST" and request.endpoint != "api_enhance":
            limit = app.config["SMALL_BODY_LIMIT"]
            if (request.content_length or 0) > limit:
                abort(413)
            try:
                request.max_content_length = limit      # also stops bodies that do not declare a length (Flask 3.1+)
            except AttributeError:
                pass

    cleanup_state = {"last": time.time()}

    @app.before_request
    def periodic_cleanup():
        """Run the clean-up about once an hour, so a long-running (paid) instance does not pile up orphan photos and log rows."""
        if app.config["PERIODIC_CLEANUP"] and time.time() - cleanup_state["last"] >= app.config["CLEANUP_INTERVAL"]:
            cleanup_state["last"] = time.time()
            try:
                from cleanup import clean
                clean(app.config["DATABASE"], app.config["UPLOAD_DIR"], vacuum=False)   # no VACUUM: it needs spare disk and locks the database
            except Exception:
                app.logger.exception("periodic cleanup failed")

    hits: dict[str, deque] = {}

    def throttled(bucket, limit, window=600):
        """True if this client address already made `limit` requests to `bucket` in the last `window` seconds."""
        if not app.config["RATE_LIMIT"]:
            return False
        now = time.time()
        if len(hits) > 5000:                          # keep memory bounded if someone sprays addresses
            for k in [k for k, q in hits.items() if not q or now - q[-1] > window]:
                hits.pop(k, None)
        q = hits.setdefault(f"{bucket}:{request.remote_addr}", deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False

    TOO_MANY = ("Too many requests. Please wait a few minutes and try again.", 429)

    @app.before_request
    def same_origin_only():
        """CSRF defence: a state-changing request that names another site as its origin is refused.
        Browsers always send Origin (or at least Referer) on cross-site form posts; curl and tests send neither and pass."""
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            src = request.headers.get("Origin") or request.headers.get("Referer")
            if src and urlparse(src).netloc != request.host:
                abort(403)

    failed_logins: dict[str, list[float]] = {}       # phone -> times of recent wrong PINs (per process; Render runs 1 worker)

    def recent_failures(phone):
        now = time.time()
        if len(failed_logins) > 5000:                # keep memory bounded if someone sprays random numbers
            for k in [k for k, v in failed_logins.items() if not v or now - v[-1] >= LOGIN_WINDOW]:
                failed_logins.pop(k, None)
        recent = [t for t in failed_logins.get(phone, []) if now - t < LOGIN_WINDOW]
        if recent:
            failed_logins[phone] = recent
        else:
            failed_logins.pop(phone, None)
        return recent

    # ---------------------------------------------------------------- helpers
    def admin_ok():
        """True only if an admin key is configured AND the posted key matches it (constant-time, any characters)."""
        want = app.config["ADMIN_KEY"]
        got = request.form.get("key", "")
        return bool(want) and hmac.compare_digest(got.encode("utf-8"), want.encode("utf-8"))

    def current_artisan():
        if "aid" not in session:
            return None
        return get_db().execute("SELECT * FROM artisans WHERE id=?", (session["aid"],)).fetchone()

    def login_required(fn):
        @wraps(fn)
        def wrap(*a, **k):
            if not current_artisan():
                if request.path.startswith("/api/"):
                    return jsonify(error="Please sign in first."), 401
                return redirect(url_for("index"))
            return fn(*a, **k)
        return wrap

    def resolve_category(d, me=None):
        item, cat = d.get("item"), d.get("category")
        if isinstance(item, str) and item in L.ITEMS:
            return L.ITEMS[item][3]
        if isinstance(cat, str) and cat in L.CATEGORIES:
            return cat
        who = me or current_artisan()
        return who["craft"] if who else None

    def log(kind, detail="", aid=None):
        get_db().execute("INSERT INTO events(artisan_id,kind,detail) VALUES(?,?,?)", (aid or session.get("aid"), kind, detail))
        get_db().commit()

    @app.context_processor
    def inject():
        ui = session.get("ui", "en")
        return {"T": UI[ui], "ui": ui, "me": current_artisan(), "CATS": L.CATEGORIES}

    @app.template_filter("inr")
    def inr(v):
        try:
            x = float(v)
        except (TypeError, ValueError):
            return ""
        return "₹{:,.0f}".format(x) if math.isfinite(x) else ""

    # ---------------------------------------------------------------- auth / pages
    @app.get("/")
    def index():
        me = current_artisan()
        if not me:
            return render_template("index.html", states=STATES, langs=L.SPEECH_LANGS, form=session.pop("reg_form", {}))
        db = get_db()
        n_p = db.execute("SELECT COUNT(*) FROM products WHERE artisan_id=?", (me["id"],)).fetchone()[0]
        n_e = db.execute("SELECT COUNT(*) FROM enquiries e JOIN products p ON p.id=e.product_id WHERE p.artisan_id=?", (me["id"],)).fetchone()[0]
        return render_template("dashboard.html", n_p=n_p, n_e=n_e)

    @app.get("/ui/<lang>")
    def set_ui(lang):
        session["ui"] = "hi" if lang == "hi" else "en"
        return redirect(request.referrer or url_for("index"))

    @app.post("/register")
    def register():
        if throttled("register", 10):
            return TOO_MANY
        f = request.form
        phone = clean_phone(f.get("phone", ""))
        pin = ascii_digits(f.get("pin", "")).strip()
        # keep what was typed (never the PIN) so a validation message does not wipe the whole form
        session["reg_form"] = {k: f.get(k, "")[:100] for k in ("name", "phone", "state", "district", "craft", "group_name", "language")}
        try:
            name = text(f.get("name"), "Name", 100)
            state, district = text(f.get("state"), "State", 100), text(f.get("district"), "District", 100) or ""
            craft, group_name = text(f.get("craft"), "Craft", 100), text(f.get("group_name"), "Group name", 100) or ""
            language = text(f.get("language"), "Language", 20) or "hi-IN"
        except BadInput as e:
            flash(str(e))
            return redirect(url_for("index"))
        if not name or len(phone) != 10 or not f.get("consent"):
            flash("Please enter your name, a 10-digit mobile number and tick the consent box.")
            return redirect(url_for("index"))
        if not PIN_RE.fullmatch(pin):
            flash("Please choose a PIN of 4 to 6 digits. You will need it to sign in.")
            return redirect(url_for("index"))
        db = get_db()
        if db.execute("SELECT 1 FROM artisans WHERE phone=?", (phone,)).fetchone():
            flash("This number is already registered. Please sign in.")
            return redirect(url_for("index"))
        cur = db.execute("INSERT INTO artisans(name,phone,language,state,district,craft,group_name,consent,pin_hash) VALUES(?,?,?,?,?,?,?,1,?)",
                         (name, phone, language, state, district, craft, group_name,
                          generate_password_hash(pin, method=app.config["PIN_HASH_METHOD"])))
        db.commit()
        session.pop("reg_form", None)
        session["aid"] = cur.lastrowid
        log("register")
        return redirect(url_for("index"))

    @app.post("/login")
    def login():
        # Phone number + PIN, with a lockout after repeated wrong PINs. This is NOT OTP verification: anyone who learns both the
        # number and the PIN can sign in. A production version should confirm the number by OTP through an SMS provider.
        phone, pin = clean_phone(request.form.get("phone", "")), ascii_digits(request.form.get("pin", "")).strip()
        if len(recent_failures(phone)) >= LOGIN_MAX_FAILS:
            flash("Too many wrong attempts. Please wait 15 minutes and try again.")
            return redirect(url_for("index"))
        a = get_db().execute("SELECT id, pin_hash FROM artisans WHERE phone=?", (phone,)).fetchone()
        stored = a["pin_hash"] if a and a["pin_hash"] else None
        good = check_password_hash(stored or DUMMY_PIN_HASH, pin) and stored is not None
        if not good:
            failed_logins.setdefault(phone, []).append(time.time())
            flash("Mobile number or PIN is not correct. Forgot your PIN? Ask the KalaSetu team to reset it.")
        else:
            failed_logins.pop(phone, None)
            session["aid"] = a["id"]
        return redirect(url_for("index"))

    @app.get("/logout")
    def logout():
        session.pop("aid", None)
        return redirect(url_for("index"))

    # ---------------------------------------------------------------- product wizard APIs
    @app.get("/products/new")
    @login_required
    def new_product():
        opts = {"items": {k: v[0] for k, v in L.ITEMS.items()}, "materials": {k: v[0] for k, v in L.MATERIALS.items()},
                "colors": {k: v[0] for k, v in L.COLORS.items()}, "techniques": {k: v[0] for k, v in L.TECHNIQUES.items()}}
        return render_template("new_product.html", opts=opts, langs=L.SPEECH_LANGS)

    @app.post("/api/enhance")
    @login_required
    def api_enhance():
        file = request.files.get("photo")
        if not file or not file.filename:
            return jsonify(error="Please choose a photo."), 400
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
            return jsonify(error="Use a JPG, PNG or WebP photo."), 400
        n = get_db().execute("SELECT COUNT(*) FROM events WHERE artisan_id=? AND kind='enhance' AND created_at > datetime('now','-1 hour')",
                             (session["aid"],)).fetchone()[0]
        if n >= app.config["ENHANCE_PER_HOUR"]:
            return jsonify(error="Too many photos in the last hour. Please try again a little later."), 429
        uid = uuid.uuid4().hex
        src, dst = f"{uid}_orig{ext}", f"{uid}_enh.jpg"
        sp, dp = os.path.join(app.config["UPLOAD_DIR"], src), os.path.join(app.config["UPLOAD_DIR"], dst)
        file.save(sp)
        try:
            res = imaging.enhance(sp, dp, request.form.get("bg", "white"))
        except Exception:
            os.remove(sp)
            return jsonify(error="That file could not be read as a photo. Please try another."), 400
        log("enhance", json.dumps({"bg_removed": res["background_removed"], "warnings": len(res["warnings"])}))
        return jsonify(original=src, enhanced=dst, original_url=url_for("uploads", fn=src), enhanced_url=url_for("uploads", fn=dst), **res)

    @app.post("/api/catalog")
    @login_required
    def api_catalog():
        d = json_body()
        said = text(d.get("text"), "Text", 3000)
        facts = cataloger.extract(said) if said else {}
        raw = d.get("fields")
        if raw is not None and not isinstance(raw, dict):
            raise BadInput("Fields must be an object.")
        raw = raw or {}
        for k in CATALOG_TEXT_FIELDS:                      # unknown field names are ignored on purpose
            v = text(raw.get(k), k.capitalize(), 200)
            if v:
                facts[k] = v
        for k in CATALOG_NUM_FIELDS:
            v = num(raw.get(k), k.replace("_", " ").capitalize())
            if v is not None:
                facts[k] = v
        facts["story"] = text(d.get("story"), "Story", 1000) or ""
        me = current_artisan()
        listing = cataloger.build_listing(facts, dict(me))
        if d.get("polish"):
            listing = cataloger.llm_polish(listing, facts)
        log("catalog", listing["method"])
        return jsonify(fields=facts, listing=listing)

    @app.post("/api/price")
    @login_required
    def api_price():
        d = json_body()
        mc = num(d.get("material_cost"), "Material cost", 0, 10_000_000, 0.0)
        hrs = num(d.get("labour_hours"), "Hours of work", 0, 10_000, 0.0)
        rate = num(d.get("labour_rate"), "Labour rate", 0, 10_000)
        margin = num(d.get("margin_pct"), "Profit margin", 0, 500)
        overhead = num(d.get("overhead_pct"), "Overhead", 0, 200)
        if mc == 0 and hrs == 0:
            return jsonify(error="Enter material cost and/or hours of work."), 400
        rows = get_db().execute("SELECT price,verified,is_demo FROM comparables WHERE category=? AND (verified=1 OR is_demo=1)", (resolve_category(d),)).fetchall()
        res = pricing.suggest(mc, hrs, [dict(r) for r in rows], labour_rate=rate, margin_pct=margin, overhead_pct=overhead)
        log("price", res["confidence"])
        return jsonify(res)

    @app.post("/api/products")
    @login_required
    def api_publish():
        d = json_body()
        me = current_artisan()
        title_en = text(d.get("title_en"), "Title", 200, required=True)
        desc_en = text(d.get("desc_en"), "Description", 3000, required=True)
        title_hi = text(d.get("title_hi"), "Hindi title", 200)
        desc_hi = text(d.get("desc_hi"), "Hindi description", 3000)
        a = {k: text(d.get(k), k.capitalize(), 200) for k in CATALOG_TEXT_FIELDS}
        for k in ("enhanced_image", "original_image"):
            v = d.get(k) or ""
            if v and (not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{32}_(orig\.\w+|enh\.jpg)", v)
                      or not os.path.exists(os.path.join(app.config["UPLOAD_DIR"], v))):
                return jsonify(error="Invalid image reference."), 400
        pr = d.get("price") or {}
        if not isinstance(pr, dict):
            raise BadInput("Price must be an object.")
        p_low, p_high = num(pr.get("low"), "Lowest price"), num(pr.get("high"), "Highest price")
        p_set = num(pr.get("set"), "Price") or None            # 0 or blank means "no price set"
        p_label, p_conf = text(pr.get("label"), "Price label", 200), text(pr.get("confidence"), "Confidence", 50)
        secs = num(d.get("session_seconds"), "Session time", 0, 86_400)
        metrics = d.get("metrics") or {}
        if not isinstance(metrics, dict):
            raise BadInput("Metrics must be an object.")
        metrics_json = json.dumps(metrics)
        if len(metrics_json) > 5000:
            raise BadInput("Metrics are too large.")
        db = get_db()
        cur = db.execute("""INSERT INTO products(artisan_id,title_en,title_hi,desc_en,desc_hi,category,item,material,color,technique,dimensions,
            original_image,enhanced_image,metrics_json,price_low,price_high,price_set,price_label,price_confidence,session_seconds)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (me["id"], title_en, title_hi, desc_en, desc_hi, resolve_category({"item": a["item"], "category": a["category"]}, me),
                          a["item"], a["material"], a["color"], a["technique"], a["dimensions"], None,
                          d.get("enhanced_image") or None, metrics_json, p_low, p_high, p_set, p_label, p_conf, secs))
        db.commit()
        if d.get("original_image"):                      # no page shows the original, so free the space now (not at the next restart)
            try:
                os.remove(os.path.join(app.config["UPLOAD_DIR"], d["original_image"]))
            except OSError:
                pass
        log("publish", str(cur.lastrowid))
        return jsonify(id=cur.lastrowid, url=url_for("product_public", pid=cur.lastrowid))

    # ---------------------------------------------------------------- listings
    @app.get("/uploads/<fn>")
    def uploads(fn):
        return send_from_directory(app.config["UPLOAD_DIR"], fn)

    @app.get("/products")
    @login_required
    def products():
        rows = get_db().execute("SELECT * FROM products WHERE artisan_id=? ORDER BY id DESC", (session["aid"],)).fetchall()
        return render_template("products.html", rows=rows)

    @app.get("/p/<int:pid>")
    def product_public(pid):
        db = get_db()
        p = db.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone() or abort(404)
        a = db.execute("SELECT name,state,district,craft,group_name FROM artisans WHERE id=?", (p["artisan_id"],)).fetchone()
        return render_template("product_public.html", p=p, a=a)

    @app.post("/p/<int:pid>/enquire")
    def enquire(pid):
        if throttled("enquire", 20):
            return TOO_MANY
        db = get_db()
        db.execute("SELECT 1 FROM products WHERE id=?", (pid,)).fetchone() or abort(404)
        f = request.form
        if not f.get("buyer_name", "").strip() or not f.get("buyer_contact", "").strip():
            flash("Please add your name and a phone/email so the artisan can reply.")
            return redirect(url_for("product_public", pid=pid))
        db.execute("INSERT INTO enquiries(product_id,buyer_name,buyer_contact,message,quantity) VALUES(?,?,?,?,?)",
                   (pid, f["buyer_name"].strip()[:100], f["buyer_contact"].strip()[:100], f.get("message", "")[:1000], f.get("quantity", "")[:50]))
        db.commit()
        log("enquiry", str(pid), aid=0)
        flash("Thank you! Your enquiry was sent to the artisan.")
        return redirect(url_for("product_public", pid=pid))

    @app.get("/c/<int:aid>")
    def catalog_public(aid):
        db = get_db()
        a = db.execute("SELECT id,name,state,district,craft,group_name FROM artisans WHERE id=?", (aid,)).fetchone() or abort(404)
        rows = db.execute("SELECT * FROM products WHERE artisan_id=? AND status='published' ORDER BY id DESC", (aid,)).fetchall()
        return render_template("catalog_public.html", a=a, rows=rows)

    @app.get("/enquiries")
    @login_required
    def enquiries():
        rows = get_db().execute("""SELECT e.*, p.title_en FROM enquiries e JOIN products p ON p.id=e.product_id
                                   WHERE p.artisan_id=? ORDER BY e.id DESC""", (session["aid"],)).fetchall()
        return render_template("enquiries.html", rows=rows)

    # ---------------------------------------------------------------- market linkage
    @app.get("/buyers")
    @login_required
    def buyers():
        db = get_db()
        me = dict(current_artisan())
        prods = db.execute("SELECT * FROM products WHERE artisan_id=? ORDER BY id DESC", (me["id"],)).fetchall()
        pid = request.args.get("product", type=int) or (prods[0]["id"] if prods else None)
        sel = next((p for p in prods if p["id"] == pid), None)
        ranked, chans = [], matching.channels_for(None)
        if sel:
            allb = [dict(b) for b in db.execute("SELECT * FROM buyers").fetchall()]
            ranked = matching.rank_buyers(dict(sel), me, allb)
            chans = matching.channels_for(sel["category"])
        return render_template("buyers.html", prods=prods, sel=sel, ranked=ranked, chans=chans, me=me)

    @app.route("/buyers/register", methods=["GET", "POST"])
    def buyer_register():
        if request.method == "POST":
            if throttled("buyer_register", 10):
                return TOO_MANY
            f = request.form
            try:
                name, contact = text(f.get("name"), "Name", 100), text(f.get("contact"), "Contact", 100)
                org, btype = text(f.get("org"), "Organisation", 150) or "", text(f.get("buyer_type"), "Buyer type", 50)
                regions = text(f.get("regions", "All India"), "Regions", 200) or ""
                min_order = text(f.get("min_order"), "Minimum order", 50) or ""
                cats = f.getlist("categories")
                if len(cats) > 30:
                    raise BadInput("Too many categories selected.")
                cats = [text(c, "Category", 50) or "" for c in cats]
            except BadInput as e:
                flash(str(e))
                return redirect(url_for("buyer_register"))
            if not name or not contact:
                flash("Name and contact are required.")
                return redirect(url_for("buyer_register"))
            db = get_db()
            db.execute("INSERT INTO buyers(name,org,buyer_type,categories,regions,min_order,contact,verified,is_demo) VALUES(?,?,?,?,?,?,?,0,0)",
                       (name, org, btype, ",".join(cats), regions, min_order, contact))
            db.commit()
            flash("Registered. Your profile is shown as 'Unverified' until the KalaSetu team checks it.")
            return redirect(url_for("buyer_register"))
        return render_template("buyer_register.html")

    @app.route("/channels")
    def channels():
        return render_template("channels.html", chans=matching.channels_for(request.args.get("category")))

    @app.post("/admin/buyers/<int:bid>/verify")
    def admin_verify(bid):
        if not admin_ok():
            abort(403)
        db = get_db()
        db.execute("UPDATE buyers SET verified=1-verified WHERE id=?", (bid,))
        db.commit()
        return jsonify(ok=True)

    @app.post("/admin/artisans/reset-pin")
    def admin_reset_pin():
        """Set a new PIN for an artisan who forgot it, or who registered before PINs existed. Needs KALASETU_ADMIN_KEY."""
        if not admin_ok():
            abort(403)
        phone, pin = clean_phone(request.form.get("phone", "")), ascii_digits(request.form.get("pin", "")).strip()
        if not PIN_RE.fullmatch(pin):
            return jsonify(error="PIN must be 4 to 6 digits."), 400
        db = get_db()
        if db.execute("UPDATE artisans SET pin_hash=? WHERE phone=?", (generate_password_hash(pin, method=app.config["PIN_HASH_METHOD"]), phone)).rowcount == 0:
            abort(404)
        db.commit()
        failed_logins.pop(phone, None)
        return jsonify(ok=True)

    # ---------------------------------------------------------------- comparables + metrics
    @app.route("/comparables", methods=["GET", "POST"])
    @login_required
    def comparables():
        db = get_db()
        if request.method == "POST":
            f = request.form
            try:
                category = f.get("category", "")
                if category not in L.CATEGORIES:
                    raise BadInput("Choose a category from the list.")
                price = num(f.get("price"), "Listed price", 0, 10_000_000)
                if price is None or price < 1:
                    raise BadInput("Listed price must be at least ₹1.")
                desc = text(f.get("description"), "Description", 200) or ""
                url = clean_source_url(f.get("source_url"))
                seen = clean_date(f.get("observed_on"))
            except BadInput as e:
                flash(str(e))
                return redirect(url_for("comparables"))
            db.execute("INSERT INTO comparables(category,description,price,source_url,observed_on,verified,is_demo) VALUES(?,?,?,?,?,0,0)",
                       (category, desc, price, url, seen))
            db.commit()
            flash("Added. It is UNVERIFIED and is not used in pricing until the team checks the source link.")
            return redirect(url_for("comparables"))
        rows = db.execute("SELECT * FROM comparables ORDER BY id DESC LIMIT 100").fetchall()
        return render_template("comparables.html", rows=rows)

    @app.post("/admin/comparables/<int:cid>/verify")
    def admin_verify_comparable(cid):
        if not admin_ok():
            abort(403)
        db = get_db()
        row = db.execute("SELECT source_url FROM comparables WHERE id=?", (cid,)).fetchone() or abort(404)
        want = 0 if request.form.get("verified") == "0" else 1       # verified=0 withdraws a verification
        if want and not (row["source_url"] or "").strip():
            return jsonify(error="A comparable needs a source link before it can be verified."), 400
        db.execute("UPDATE comparables SET verified=? WHERE id=?", (want, cid))
        db.commit()
        return jsonify(ok=True, verified=want)

    @app.get("/metrics")
    def metrics():
        db = get_db()
        q = lambda s: db.execute(s).fetchone()[0]
        from seed_demo import DEMO_PHONE                      # the fictional demo artisan must not inflate the real numbers
        real = f"artisan_id NOT IN (SELECT id FROM artisans WHERE phone='{DEMO_PHONE}')"
        m = {"artisans": q(f"SELECT COUNT(*) FROM artisans WHERE phone!='{DEMO_PHONE}'"), "listings": q(f"SELECT COUNT(*) FROM products WHERE {real}"),
             "enquiries": q(f"SELECT COUNT(*) FROM enquiries WHERE product_id IN (SELECT id FROM products WHERE {real})"),
             "avg_minutes": q(f"SELECT ROUND(AVG(session_seconds)/60.0,1) FROM products WHERE session_seconds>0 AND {real}"),
             "with_enh": q(f"SELECT COUNT(*) FROM products WHERE enhanced_image IS NOT NULL AND enhanced_image!='' AND {real}"),
             "priced": q(f"SELECT COUNT(*) FROM products WHERE price_set IS NOT NULL AND {real}"),
             "active_artisans": q(f"SELECT COUNT(DISTINCT artisan_id) FROM products WHERE {real}"),
             "buyers_total": q("SELECT COUNT(*) FROM buyers WHERE is_demo=0"), "buyers_verified": q("SELECT COUNT(*) FROM buyers WHERE verified=1 AND is_demo=0")}
        return render_template("metrics.html", m=m)

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=bool(os.environ.get("FLASK_DEBUG")))
