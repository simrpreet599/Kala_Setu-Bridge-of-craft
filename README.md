# KalaSetu (कलासेतु) — AI-assisted cataloging & market linkage for artisans

Working MVP built for the AICTE | IBM SkillsBuild Machine Learning & Applied AI Internship 2026
(Simarpreet Kaur, NIELIT Ropar, B.Tech CSE).

## Run
```bash
pip install -r requirements-dev.txt     # requirements.txt is what the server installs; the -dev file adds pytest
python seed_demo.py          # optional: DEMO buyers/prices and one DEMO artisan with 3 drawn (not real) products; set DEMO_PIN to sign in as 9000000000
python app.py                # http://localhost:5000   (PORT env var to change)
python -m pytest -q tests    # full automated test suite
```

## Settings (environment variables)
| Variable | What it does |
|---|---|
| `SECRET_KEY` | Signs login cookies. Render generates one for you. |
| `KALASETU_ADMIN_KEY` | Enables the `/admin/...` routes below. Without it they all return 403. |
| `DATA_DIR` | Folder for the database and uploads. Point it at a persistent disk when deployed. |
| `SEED_DEMO=1` | Loads flagged DEMO buyers and comparables on start. |
| `ANTHROPIC_API_KEY` | Optional LLM copy-polish pass (untested without a key; falls back to templates). |

## Admin actions (need `KALASETU_ADMIN_KEY`)
```bash
# verify a comparable price (it must have a source link), or withdraw the verification
curl -X POST https://YOUR-SITE/admin/comparables/1/verify -d key=YOUR_KEY
curl -X POST https://YOUR-SITE/admin/comparables/1/verify -d key=YOUR_KEY -d verified=0
# verify a buyer (toggles on each call)
curl -X POST https://YOUR-SITE/admin/buyers/1/verify -d key=YOUR_KEY
# set a new PIN for an artisan who forgot theirs, or registered before PINs existed
curl -X POST https://YOUR-SITE/admin/artisans/reset-pin -d key=YOUR_KEY -d phone=9876543210 -d pin=482913
```

## What is implemented (and tested)
| Module | What it does | Method |
|---|---|---|
| AI Image Enhancer | Background removal, lighting/white-balance fix, square white/ivory canvas, blur/dark warnings | OpenCV GrabCut + CLAHE (offline, classical CV) |
| Multilingual Auto-Cataloger | Voice (browser Web Speech API) -> attributes -> English + Hindi listing, missing-detail prompts | Rule-based lexicon: Hindi, Punjabi, Gujarati, Bengali, Marathi, Tamil, Telugu + English |
| Pricing Assistant | Cost floor + suggested/wholesale range; labelled "suggested, not verified" | Transparent cost-plus + percentile band of comparables |
| Market Linkage | Ranks registered buyers; lists official channels (GeM, DC Handicrafts, Amazon Karigar, Flipkart Samarth, ONDC, Tribes India) with prep checklists | Explainable scoring; links to official sites |
| Sharing & enquiries | Public catalogue link (WhatsApp share), product page, buyer enquiry form | Flask + SQLite |
| Pilot metrics | Time-to-list, listings, enquiries, verified buyers | `/metrics` |

## Honest limitations
* Speech-to-text depends on the browser (best in Chrome); the cataloger extracts attributes, it does not translate free speech.
* GrabCut works best for one object on a plain background; a deep segmenter (U2-Net) is the planned upgrade.
* No real market prices or buyers ship with the code. Demo rows are flagged DEMO. Only verified (or DEMO) comparables can change a suggested price; user-added rows stay UNVERIFIED and are ignored until an admin verifies their source link.
* Sign-in is mobile number + PIN (stored hashed), with a 15-minute lockout after 5 wrong PINs for a number. It is not OTP: it does not prove the person owns the phone. Add OTP through an SMS provider before real deployment.
* Cross-site form posts are refused by a same-origin check. The lockout counter lives in memory (fine for one worker).
* The free Render plan has no persistent disk: the database and photos reset on every redeploy. See `render.yaml` for the paid-plan disk settings.
* No payments, no automated GeM/marketplace onboarding.
