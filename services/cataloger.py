"""Multilingual Auto-Cataloger.

Pipeline: browser speech-to-text (Web Speech API, regional language) -> rule-based
attribute extraction (services.lexicon) -> bilingual (English + Hindi) listing text
built from verified templates -> list of missing details the artisan should confirm.

Optional: if ANTHROPIC_API_KEY is set, `llm_polish` asks a Claude model to rewrite the
English/Hindi copy more fluently using ONLY the extracted facts. If it is absent or
fails, the deterministic template output is used unchanged.
"""
from __future__ import annotations
import json
import os
import re
import unicodedata
import urllib.request
from . import lexicon as L


def normalise(text: str) -> str:
    out = []
    for ch in unicodedata.normalize("NFC", text):
        if ch.isdigit() and not ch.isascii():
            try:
                out.append(str(unicodedata.digit(ch)))
                continue
            except ValueError:
                pass
        out.append(ch)
    return "".join(out).lower()


def _has(text: str, kw: str) -> bool:
    if kw.isascii() and kw.replace(" ", "").replace("-", "").isalnum():
        return re.search(r"(?<![a-z])" + re.escape(kw) + r"(?![a-z])", text) is not None
    return kw in text


def _first(text: str, table, kw_index: int) -> str | None:
    best, pos = None, 10 ** 9
    for key, row in table.items():
        for kw in row[kw_index]:
            if _has(text, kw):
                p = text.find(kw)
                if p < pos:
                    best, pos = key, p
    return best


def _find_item(text: str):
    """Earliest match; specific items (matka, saree) outrank generic ones (clay, wood)."""
    for generic in (False, True):
        best, pos = None, 10 ** 9
        for key, row in L.ITEMS.items():
            if (key in L.GENERIC_ITEMS) != generic:
                continue
            for kw in row[4]:
                if _has(text, kw):
                    p = text.find(kw)
                    if p < pos:
                        best, pos = key, p
        if best:
            return best
    return None


_NOT_WORD = r"[\w\u0900-\u0DFF]"      # letters, digits and every Indic script block, so a keyword never matches inside a longer word

_NUM_WORDS = {
    # English
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
    # Hindi (1-20 and round tens only; compound numbers such as 25 or 99 are not covered)
    "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पाँच": 5, "पांच": 5, "छह": 6, "छः": 6, "छे": 6, "सात": 7, "आठ": 8, "नौ": 9, "दस": 10,
    "ग्यारह": 11, "बारह": 12, "तेरह": 13, "चौदह": 14, "पंद्रह": 15, "सोलह": 16, "सत्रह": 17, "अठारह": 18, "उन्नीस": 19, "बीस": 20,
    "तीस": 30, "चालीस": 40, "पचास": 50, "साठ": 60, "सत्तर": 70, "अस्सी": 80, "नब्बे": 90,
}
_NUM_MULT = {"hundred": 100, "thousand": 1000, "सौ": 100, "हज़ार": 1000, "हजार": 1000}
_NUM_RUN = re.compile(
    r"(?<!" + _NOT_WORD + r")(?:" + "|".join(sorted(map(re.escape, [*_NUM_WORDS, *_NUM_MULT]), key=len, reverse=True)) + r")"
    r"(?:[\s-]+(?:and\s+)?(?:" + "|".join(sorted(map(re.escape, [*_NUM_WORDS, *_NUM_MULT]), key=len, reverse=True)) + r"))*(?!" + _NOT_WORD + r")")


def spoken_numbers_to_digits(t: str) -> str:
    """'eight hundred' -> '800', 'तीन हज़ार पाँच सौ' -> '3500'. Speech-to-text often spells numbers out instead of using digits."""
    def conv(m):
        total = cur = 0
        for w in re.split(r"[\s-]+", m.group(0)):
            if w == "and":
                continue
            if w in _NUM_MULT:
                if _NUM_MULT[w] == 100:
                    cur = (cur or 1) * 100
                else:
                    total, cur = total + (cur or 1) * 1000, 0
            else:
                cur += _NUM_WORDS[w]
        return f" {total + cur} "
    return _NUM_RUN.sub(conv, t)


def _unit_at(after: str, words) -> int:
    """Length of the keyword that the text STARTS with (longest first, whole word only), else 0.
    Matching from the start means 'मीटर' can never match inside 'सेंटीमीटर', and 'm' never matches 'material'."""
    for w in sorted(words, key=len, reverse=True):
        if after.startswith(w):
            nxt = after[len(w):len(w) + 1]
            if not nxt or not (nxt.isalnum() or unicodedata.category(nxt).startswith("M")):
                return len(w)
    return 0


_DELIM = re.compile(r"[,;।\n]|\.(?!\d)")


def _kind(seg: str, last: bool) -> str | None:
    """'cost' or 'price' for the nearest cost/price keyword in a stretch of text (last one if last, else first one)."""
    def pos(words):
        hits = [m.start() for w in words for m in re.finditer(r"(?<!" + _NOT_WORD + r")" + re.escape(w) + r"(?!" + _NOT_WORD + r")", seg)]
        return (max(hits) if last else min(hits)) if hits else None
    c, p = pos(L.COST_WORDS), pos(L.PRICE_WORDS)
    if c is None and p is None:
        return None
    if p is None:
        return "cost"
    if c is None:
        return "price"
    return "cost" if (c > p if last else c < p) else "price"


_SIZE_SEP = re.compile(r"\s*(?:x|×|by|बाय)\s*(\d+(?:\.\d+)?)")


def _numbers(t: str) -> dict:
    """Read every number together with the unit or keyword right next to it, instead of splitting speech into clauses
    (browser speech-to-text rarely returns commas). A number followed by a day/hour/length word is a duration or size; a number
    next to a currency word (or the nearest cost/price keyword) is money."""
    t = re.sub(r"(?<![a-z])rs\.", "rs", t)                       # 'Rs. 800' must not look like the end of a sentence
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)                # 3,500 -> 3500
    t = spoken_numbers_to_digits(t)
    out = {"price": None, "cost": None, "hours": None, "days": None, "dims": []}
    money = []                                                    # (value, kind-or-None)
    found = list(re.finditer(r"\d+(?:\.\d+)?", t))
    cursor = 0                                                    # end of the last number+unit consumed
    for i, m in enumerate(found):
        if m.start() < cursor:
            continue                                              # second half of '6 x 4', already consumed
        nums, end = [float(m.group(0))], m.end()
        while len(nums) < 3:
            sm = _SIZE_SEP.match(t, end)
            if not sm:
                break
            nums.append(float(sm.group(1)))
            end = sm.end()
        after = t[end:].lstrip()
        gap = len(t[end:]) - len(after)
        nxt = next((f.start() for f in found[i + 1:] if f.start() >= end), len(t))
        before_cur = re.search(r"(?:₹|(?<![a-z])rs|(?<![a-z])inr)\s*$", t[max(0, m.start() - 6):m.start()]) is not None
        n = _unit_at(after, L.CURRENCY_WORDS)
        if n or before_cur:
            unit_end = end + gap + n
            seg_b = _DELIM.split(t[cursor:m.start()])[-1]
            seg_a = _DELIM.split(t[unit_end:nxt])[0]
            money.append((nums[-1], _kind(seg_b, True) or _kind(seg_a, False)))
            cursor = unit_end
            continue
        n = _unit_at(after, L.DAY_WORDS)
        if n and len(nums) == 1:
            out["days"] = out["days"] if out["days"] is not None else nums[0]
            cursor = end + gap + n
            continue
        n = _unit_at(after, L.HOUR_WORDS)
        if n and len(nums) == 1:
            out["hours"] = out["hours"] if out["hours"] is not None else nums[0]
            cursor = end + gap + n
            continue
        for unit, words in L.LENGTH_UNITS.items():
            n = _unit_at(after, words)
            if n:
                out["dims"].append(" x ".join(f"{x:g}" for x in nums) + f" {unit}")
                cursor = end + gap + n
                break
        else:
            kind = _kind(_DELIM.split(t[cursor:m.start()])[-1], True)     # bare number: only a keyword BEFORE it counts
            if kind:
                money.append((nums[-1], kind))
            cursor = end
    for v, kind in money:                                         # explicit cost/price keywords first
        if kind and out[kind] is None:
            out[kind] = v
    for v, kind in money:                                         # then money with no keyword at all: treat as the price
        if not kind and out["price"] is None:
            out["price"] = v
    return out


def extract(text: str) -> dict:
    t = normalise(text)
    t = re.sub(r"(?<![a-z])cost price(?![a-z])", "cost", t)      # "cost price 300" means the cost, not the selling price
    item_key = _find_item(t)
    item = L.ITEMS.get(item_key) if item_key else None
    material = _first(t, L.MATERIALS, 2)
    color = _first(t, L.COLORS, 2)
    technique = _first(t, L.TECHNIQUES, 2)
    category = item[3] if item else None
    if not category and material:
        category = {"clay": "pottery", "wood": "wood", "brass": "metal", "copper": "metal", "bamboo": "bamboo_cane",
                    "cane": "bamboo_cane", "grass": "bamboo_cane", "leather": "leather", "silver": "jewellery"}.get(material, "textile")

    nums = _numbers(t)
    price, material_cost, hours, days, dims = nums["price"], nums["cost"], nums["hours"], nums["days"], nums["dims"]
    if days and not hours:
        hours = days * 6  # assumption: 6 productive hours/day; surfaced to the user as editable
    return {"item": item_key, "category": category, "material": material, "color": color, "technique": technique,
            "dimensions": "; ".join(dims) if dims else None, "asking_price": price, "material_cost": material_cost,
            "labour_hours": hours, "hours_from_days_assumption": bool(days and hours == days * 6)}


def build_listing(f: dict, artisan: dict) -> dict:
    """Deterministic bilingual copy from confirmed fields. Never invents attributes."""
    item = L.ITEMS.get(f.get("item")) if f.get("item") else None
    mat = L.MATERIALS.get(f.get("material")) if f.get("material") else None
    col = L.COLORS.get(f.get("color")) if f.get("color") else None
    tech = L.TECHNIQUES.get(f.get("technique")) if f.get("technique") else L.TECHNIQUES["handmade"]
    name = artisan.get("name") or "the artisan"
    place = ", ".join(x for x in [artisan.get("district"), artisan.get("state")] if x)
    item_en = item[0] if item else "handcrafted product"
    item_hi = item[1] if item else "हस्तशिल्प उत्पाद"

    title_en = " ".join(x for x in [(col[0].title() if col else None), (mat[0].title() if mat and mat[0] not in item_en else None),
                                    item_en.title()] if x)
    title_hi = item_hi + (f" – {col[1]}" if col else "")

    made_from = f" from {mat[0]}" if mat and mat[0] not in item_en else ""
    en = [f"{title_en}.", f"{tech[0].capitalize()}{made_from} by {name}" + (f" in {place}." if place else ".")]
    if f.get("dimensions"):
        en.append(f"Size: {f['dimensions']}.")
    if f.get("story"):
        en.append(f["story"].strip().rstrip(".") + ".")
    if f.get("material") in L.CARE:
        en.append("Care: " + L.CARE[f["material"]][0])
    en.append("Each piece is made by hand, so small natural variations are part of its character.")

    hi = [f"{title_hi}।", f"निर्माण विधि: {tech[1]}। शिल्पकार: {name}" + (f", {place}।" if place else "।")]
    if mat:
        hi.append(f"सामग्री: {mat[1]}।")
    if col:
        hi.append(f"रंग: {col[1]}।")
    if f.get("dimensions"):
        hi.append(f"आकार: {f['dimensions']}।")
    if f.get("material") in L.CARE:
        hi.append("देखभाल: " + L.CARE[f["material"]][1])
    hi.append("हर पीस हाथ से बनता है, इसलिए छोटे प्राकृतिक अंतर इसकी पहचान हैं।")

    tags = [x for x in [item_en, mat[0] if mat else None, col[0] if col else None, "handmade", "artisan made", "made in india"] if x]
    missing = []
    if not f.get("item"): missing.append("What is the product (e.g. saree, pot, basket)?")
    if not f.get("material"): missing.append("What material is it made of?")
    if not f.get("color"): missing.append("What colour is it?")
    if not f.get("dimensions"): missing.append("What are the size or length/width?")
    if not f.get("material_cost") and not f.get("asking_price"): missing.append("Material cost or your asking price (for the price assistant)?")
    return {"title_en": title_en, "title_hi": title_hi, "desc_en": " ".join(en), "desc_hi": " ".join(hi),
            "tags": tags, "missing": missing, "method": "template"}


def llm_polish(listing: dict, facts: dict) -> dict:
    """Optional: polish copy with a Claude model. Uses only supplied facts. Falls back silently."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return listing
    prompt = ("Rewrite this handicraft product listing in fluent, warm, honest English and Hindi. Use ONLY these facts; "
              "do not add materials, claims, awards or origin details not present. Return JSON with keys "
              "title_en,title_hi,desc_en,desc_hi.\nFACTS: " + json.dumps(facts, ensure_ascii=False) +
              "\nDRAFT: " + json.dumps({k: listing[k] for k in ("title_en", "title_hi", "desc_en", "desc_hi")}, ensure_ascii=False))
    body = json.dumps({"model": os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5"), "max_tokens": 1000,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", body, {
        "content-type": "application/json", "x-api-key": key, "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            txt = "".join(b.get("text", "") for b in json.load(r)["content"])
        data = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
        if all(isinstance(data.get(k), str) and data[k] for k in ("title_en", "title_hi", "desc_en", "desc_hi")):
            return {**listing, **{k: data[k] for k in ("title_en", "title_hi", "desc_en", "desc_hi")}, "method": "template+llm"}
    except Exception:
        pass
    return listing
