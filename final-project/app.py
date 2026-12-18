"""
MercyMed Staff CMS: a custom AI harness around the real MercyMed website.

  python app.py --offline   rules only, no AI key needed (0 tokens)
  python app.py             live AI through the Antigravity SDK (free key first, paid backup)

How it edits the REAL site:
  - The team site files stay untouched on disk.
  - Approved content is stored in Supabase (SUPABASE_URL + SUPABASE_KEY),
    or in the local cms_data.json when those are missing or --offline is used.
  - When a browser asks for js/data.js, this server sends the original file plus a
    short "overlay" that applies approved Hours, Team, Services, FAQ, and Promo.
  - Staff open /cms.html (or any page with ?cms=1): the real page opens beside the CMS panel.
  - Nothing is saved until a human clicks Approve & Save. The AI only edits the Preview draft.
"""

import asyncio
import concurrent.futures
import copy
import json
import os
import re
import sys
import threading
import time
import urllib.request
from datetime import date
from urllib.parse import urlparse
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR / "cms_data.json"
OFFLINE_MODE = "--offline" in sys.argv


# ---------- 1. Settings from .env / environment (never written in code) ----------

def load_dotenv():
    """Read KEY=value lines from .env in this folder or the folder above."""
    for env_path in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
        if not env_path.exists():
            continue
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key, val = key.strip(), val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


load_dotenv()

# Dual-key setup: always try FREE key (3.1 flash-lite) first; fall back to PAID key (2.5 flash-lite) only if free fails.
FREE_KEY = (os.environ.get("GEMINI_API_FREE") or os.environ.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API") or "").strip()
PAID_KEY = (os.environ.get("GEMINI_API_PAID") or "").strip()
FREE_MODEL = os.environ.get("GEMINI_MODEL_FREE", "gemini-3.1-flash-lite").strip()
PAID_MODEL = os.environ.get("GEMINI_MODEL_PAID", "gemini-2.5-flash-lite").strip()

AI_TIMEOUT = 40  # seconds per attempt
CMS_PASSWORD = os.environ.get("CMS_PASSWORD", "").strip()

# Cost protection so the paid key can never drain money
MAX_PAID_CALLS_PER_DAY = int(os.environ.get("MAX_PAID_CALLS", "30"))
MAX_AI_CALLS_PER_MIN = int(os.environ.get("MAX_AI_CALLS_PER_MIN", "8"))

_ai_lock = threading.Lock()
_ai_timestamps = []
_paid_usage = {"day": date.today().isoformat(), "count": 0}


def has_ai_key():
    return bool(FREE_KEY or PAID_KEY) and not OFFLINE_MODE


def paid_calls_remaining():
    today = date.today().isoformat()
    if _paid_usage["day"] != today:
        _paid_usage["day"] = today
        _paid_usage["count"] = 0
    return max(0, MAX_PAID_CALLS_PER_DAY - _paid_usage["count"])


def check_rate_limit():
    """Allow at most MAX_AI_CALLS_PER_MIN calls per 60 seconds."""
    now = time.time()
    while _ai_timestamps and now - _ai_timestamps[0] > 60:
        _ai_timestamps.pop(0)
    if len(_ai_timestamps) >= MAX_AI_CALLS_PER_MIN:
        return False
    _ai_timestamps.append(now)
    return True


# ---------- 2. Defaults & storage ----------

DEFAULT_HOURS = [
    {"label": {"en": "Clinic", "ru": "Клиника", "ky": "Клиника"}, "open": "09:00", "close": "", "closed": False},
    {"label": {"en": "Lab tests, Mon–Fri", "ru": "Анализы, пн–пт", "ky": "Анализдер, дш–жм"}, "open": "08:00", "close": "12:00", "closed": False},
]

LANGS = ("en", "ru", "ky")
DOCTOR_LANGS = {"ru", "ky", "en", "de", "fr", "zh", "tr", "uz", "kk", "ko"}

DAY_NAMES = {
    "monday": ("Monday", "Понедельник", "Дүйшөмбү"),
    "tuesday": ("Tuesday", "Вторник", "Шейшемби"),
    "wednesday": ("Wednesday", "Среда", "Шаршемби"),
    "thursday": ("Thursday", "Четверг", "Бейшемби"),
    "friday": ("Friday", "Пятница", "Жума"),
    "saturday": ("Saturday", "Суббота", "Ишемби"),
    "sunday": ("Sunday", "Воскресенье", "Жекшемби"),
    "holidays": ("Holidays", "Праздники", "Майрам күндөрү"),
}


# Supabase = permanent cloud database (one row in table cms_state, id='mercymed').
# Missing keys or --offline -> fall back to the local cms_data.json file.
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/").removesuffix("/rest/v1")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()
USE_SUPABASE = bool(SUPABASE_URL and SUPABASE_KEY) and not OFFLINE_MODE
ROW_ID = "mercymed"
_saved_cache = None  # last content read from Supabase, so pages load fast


def supabase_request(method, query="", body=None):
    """Call Supabase's REST API for table cms_state (Python built-in urllib, no extra package)."""
    req = urllib.request.Request(
        f"{SUPABASE_URL}/rest/v1/cms_state{query}",
        method=method,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={
            "apikey": SUPABASE_KEY,
            "Content-Type": "application/json",
            "Prefer": "resolution=merge-duplicates",  # POST = insert, or update if the row exists
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        text = resp.read().decode("utf-8")
    return json.loads(text) if text else None


def load_saved():
    """Approved content, or {} when staff never saved (the site shows its original data)."""
    global _saved_cache
    if USE_SUPABASE:
        if _saved_cache is None:
            try:
                rows = supabase_request("GET", f"?id=eq.{ROW_ID}&select=data")
                _saved_cache = rows[0]["data"] if rows else {}
            except Exception as exc:
                print(f"  Supabase load failed: {exc}")
                return {}
        return copy.deepcopy(_saved_cache)
    if not DATA_FILE.exists():
        return {}
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}


def write_saved(content):
    """Write approved content. ONLY called from /api/save after a person clicks Approve & Save."""
    global _saved_cache
    if USE_SUPABASE:
        supabase_request("POST", "", {"id": ROW_ID, "data": content})
        _saved_cache = copy.deepcopy(content)
        return
    DATA_FILE.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def delete_saved():
    """Forget all approved content (Restore button)."""
    global _saved_cache
    if USE_SUPABASE:
        supabase_request("DELETE", f"?id=eq.{ROW_ID}")
        _saved_cache = {}
        return
    if DATA_FILE.exists():
        DATA_FILE.unlink()


# ---------- 3. Validators (fixed code, 0 AI tokens; AI tools use them too) ----------

TIME_RE = re.compile(r"^(\d{1,2})[:.](\d{2})$")


def check_time(value, allow_empty=False):
    """Return (clean 'HH:MM', None) or (None, error). Blocks fake times like 27:00."""
    text = str(value or "").strip()
    if not text and allow_empty:
        return "", None
    if not text:
        return None, "Time is missing. Use 24-hour HH:MM, for example 09:00."
    match = TIME_RE.match(text)
    if not match:
        return None, f"Blocked fake time '{text}'. Use 24-hour HH:MM, for example 09:00."
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None, f"Blocked fake time '{text}'. Hours go 00–23, minutes 00–59."
    return f"{hour:02d}:{minute:02d}", None


def check_price_som(value):
    """Return (int_or_None, error). Empty is allowed; non-empty must be a positive integer 1..500000."""
    if value in (None, "", 0, "0") and str(value or "").strip() == "":
        return None, None
    raw = str(value).strip().replace(",", "").replace(" ", "")
    if not re.match(r"^-?\d+$", raw):
        return None, f"Blocked invalid price '{value}'. Enter a positive whole number in som (e.g. 1750)."
    num = int(raw)
    if num <= 0 or num > 500000:
        return None, f"Blocked invalid price '{value}'. Price must be between 1 and 500,000 som."
    return num, None


def format_price(num):
    """Format a positive integer som amount into {en, ru, ky} strings matching MercyMed's site."""
    spaced = f"{num:,}".replace(",", " ")
    return {"en": f"from {num:,} som", "ru": f"от {spaced} сом", "ky": f"{spaced} сомдон"}


def extract_price_som(svc):
    """Read numeric som price from either price_som or formatted price dict."""
    if svc.get("price_som") not in (None, ""):
        return svc.get("price_som")
    price = svc.get("price")
    if isinstance(price, dict):
        text = str(price.get("en") or price.get("ru") or "")
        digits = re.sub(r"[^\d]", "", text)
        if digits:
            return int(digits)
    return ""


def find_html(value):
    """Return an error if any text contains < or > (blocks <script> and other HTML)."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            err = find_html(item)
            if err:
                return err
        return None
    if isinstance(value, str) and ("<" in value or ">" in value):
        return f"Blocked unsafe text '{value[:40]}'. HTML like <script> is not allowed."
    return None


def tri(value, fallback=""):
    """Make a {en, ru, ky} text dict. Empty languages copy English."""
    value = value if isinstance(value, dict) else {"en": str(value or "")}
    en = str(value.get("en") or fallback).strip()
    return {lang: (str(value.get(lang) or "").strip() or en) for lang in LANGS}


def slug(text, fallback="item"):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40] or fallback


def clean_hours_row(row):
    if not isinstance(row, dict):
        return None, "Invalid hours row."
    if find_html(row):
        return None, find_html(row)
    label = tri(row.get("label"))
    if not label["en"]:
        return None, "Every hours row needs a name, for example 'Saturday'."
    if len(label["en"]) > 60:
        return None, "Hours row name is too long (max 60 letters)."
    if row.get("closed"):
        return {"label": label, "open": "", "close": "", "closed": True}, None
    open_t, err = check_time(row.get("open"))
    if err:
        return None, f"{label['en']}: {err}"
    close_t, err = check_time(row.get("close"), allow_empty=True)
    if err:
        return None, f"{label['en']}: {err}"
    if close_t and close_t <= open_t:
        return None, f"{label['en']}: closing time {close_t} must be later than opening time {open_t}."
    return {"label": label, "open": open_t, "close": close_t, "closed": False}, None


def clean_doctor(doc):
    if not isinstance(doc, dict):
        return None, "Invalid team card."
    if find_html(doc):
        return None, find_html(doc)
    name = tri(doc.get("name"))
    role = tri(doc.get("role"))
    if not name["en"]:
        return None, "Every team card needs a name."
    if not role["en"]:
        return None, f"{name['en']}: please add a role, for example 'Pediatrician'."
    if len(name["en"]) > 80 or len(role["en"]) > 120:
        return None, f"{name['en']}: name or role is too long."
    given_id = str(doc.get("id") or "")
    card = {"id": slug(name["en"] if not given_id or given_id.startswith("new-") else given_id, "doctor"), "name": name, "role": role}

    langs = doc.get("langs") or []
    if isinstance(langs, str):
        langs = re.split(r"[,\s/]+", langs)
    langs = [str(l).strip().lower() for l in langs if str(l).strip()]
    bad = [l for l in langs if l not in DOCTOR_LANGS]
    if bad:
        return None, f"{name['en']}: unknown language code '{bad[0]}'. Use codes like ru, ky, en, de."
    card["langs"] = list(dict.fromkeys(langs))

    bio = doc.get("bio")
    if bio and (isinstance(bio, dict) and any(str(v).strip() for v in bio.values()) or isinstance(bio, str) and bio.strip()):
        card["bio"] = tri(bio)
        if len(card["bio"]["en"]) > 600:
            return None, f"{name['en']}: bio is too long (max 600 letters)."

    years = doc.get("years")
    if years not in (None, "", 0, "0"):
        try:
            years = int(years)
        except (TypeError, ValueError):
            return None, f"{name['en']}: years of experience must be a number."
        if years < 0 or years > 60:
            return None, f"{name['en']}: years of experience must be 0–60."
        card["years"] = years

    photo = str(doc.get("photo") or "").strip()
    if photo:
        if not re.match(r"^img/team/[\w.-]+\.(webp|png|jpe?g)$", photo) or not (BASE_DIR / photo).exists():
            return None, f"{name['en']}: photo '{photo}' was not found in img/team/."
        card["photo"] = photo

    services = doc.get("services") or []
    card["services"] = [s for s in services if isinstance(s, str) and re.match(r"^[a-z0-9-]{1,30}$", s)]
    card["intl"] = bool(doc.get("intl"))
    for key in ("rating", "reviews"):
        if isinstance(doc.get(key), (int, float)):
            card[key] = doc[key]
    return card, None


def clean_service(svc):
    """Validate one service item -> (service, error). Blocks empty title/desc and non-positive prices."""
    if not isinstance(svc, dict):
        return None, "Invalid service item."
    if find_html(svc):
        return None, find_html(svc)
    en_pair = svc.get("en") if isinstance(svc.get("en"), list) else ["", ""]
    title_en = str(en_pair[0] if len(en_pair) > 0 else "").strip()
    desc_en = str(en_pair[1] if len(en_pair) > 1 else "").strip()
    if not title_en:
        return None, "Every service needs an English title."
    if not desc_en:
        return None, f"{title_en}: please add a short description."
    if len(title_en) > 90 or len(desc_en) > 400:
        return None, f"{title_en}: title or description is too long."

    given_id = str(svc.get("id") or "")
    out = {
        "id": slug(title_en if not given_id or given_id.startswith("new-") else given_id, "service"),
        "book": bool(svc.get("book", True)),
        "icon": str(svc.get("icon") or "shield")[:24],
    }
    for lang in LANGS:
        pair = svc.get(lang) if isinstance(svc.get(lang), list) else []
        t = str(pair[0] if len(pair) > 0 else "").strip() or title_en
        d = str(pair[1] if len(pair) > 1 else "").strip() or desc_en
        out[lang] = [t, d]

    aud = svc.get("audience")
    if aud and (isinstance(aud, dict) and any(str(v).strip() for v in aud.values()) or isinstance(aud, str) and aud.strip()):
        out["audience"] = tri(aud)

    raw_price = svc.get("price_som") if "price_som" in svc else extract_price_som(svc)
    if raw_price not in (None, ""):
        price_num, err = check_price_som(raw_price)
        if err:
            return None, f"{title_en}: {err}"
        if price_num is not None:
            out["price"] = format_price(price_num)
    return out, None


def clean_faq_item(item):
    """Validate one FAQ entry -> (faq_item, error)."""
    if not isinstance(item, dict):
        return None, "Invalid FAQ item."
    if find_html(item):
        return None, find_html(item)
    en_pair = item.get("en") if isinstance(item.get("en"), list) else ["", ""]
    q_en = str(en_pair[0] if len(en_pair) > 0 else "").strip()
    a_en = str(en_pair[1] if len(en_pair) > 1 else "").strip()
    if not q_en:
        return None, "Every FAQ needs a question (English)."
    if not a_en:
        return None, f"FAQ '{q_en[:30]}': please add an answer."
    if len(q_en) > 180 or len(a_en) > 800:
        return None, "FAQ question or answer is too long."
    out = {}
    for lang in LANGS:
        pair = item.get(lang) if isinstance(item.get(lang), list) else []
        q = str(pair[0] if len(pair) > 0 else "").strip() or q_en
        a = str(pair[1] if len(pair) > 1 else "").strip() or a_en
        out[lang] = [q, a]
    return out, None


def clean_contact(c):
    """Validate clinic contact details & base consultation price -> (contact, error)."""
    if not isinstance(c, dict):
        return None, "Invalid contact info."
    if find_html(c):
        return None, find_html(c)
    phone = str(c.get("phone") or "").strip()
    if not phone or len(phone) > 40 or not re.search(r"\d{6,}", re.sub(r"\D", "", phone)):
        return None, f"Blocked invalid phone '{phone}'. Include a valid phone number."
    wa = re.sub(r"\D", "", str(c.get("whatsapp") or phone))
    if len(wa) < 8 or len(wa) > 16:
        return None, "WhatsApp number must have 8–16 digits (e.g. 996770231813)."
    email = str(c.get("email") or "").strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email) or len(email) > 100:
        return None, f"Blocked invalid email '{email}'."
    ig = str(c.get("instagram") or "mercymed.kg").strip().lstrip("@")[:60]
    gis = str(c.get("gis") or "https://2gis.kg/bishkek/firm/70000001080819179").strip()
    if re.match(r"^(javascript|data|vbscript):", gis, re.I):
        return None, "Blocked unsafe 2GIS link."
    addr = tri(c.get("address"))
    addr_full = tri(c.get("addressFull") or addr)
    if not addr["en"]:
        return None, "Clinic address (English) is required."
    out = {
        "phone": phone,
        "whatsapp": wa,
        "email": email,
        "instagram": ig,
        "gis": gis,
        "address": addr,
        "addressFull": addr_full,
    }
    raw_p = c.get("price_som") if "price_som" in c else extract_price_som(c)
    if raw_p not in (None, ""):
        p_num, err = check_price_som(raw_p)
        if err:
            return None, f"Consultation price: {err}"
        if p_num is not None:
            out["price"] = format_price(p_num)
    return out, None


def clean_news_item(n):
    """Validate one clinic news card -> (news_item, error)."""
    if not isinstance(n, dict):
        return None, "Invalid news item."
    if find_html(n):
        return None, find_html(n)
    en_pair = n.get("en") if isinstance(n.get("en"), list) else ["", ""]
    t_en = str(en_pair[0] if len(en_pair) > 0 else "").strip()
    b_en = str(en_pair[1] if len(en_pair) > 1 else "").strip()
    if not t_en or not b_en:
        return None, "Every news card needs a title and text (English)."
    dt = str(n.get("date") or date.today().isoformat()).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", dt):
        return None, f"Blocked invalid date '{dt}'. Use YYYY-MM-DD."
    given_id = str(n.get("id") or "")
    out = {"id": slug(t_en if not given_id or given_id.startswith("new-") else given_id, "news"), "date": dt}
    img = str(n.get("image") or "").strip()
    if img and re.match(r"^img/[\w./-]+\.(webp|png|jpe?g)$", img) and (BASE_DIR / img).exists():
        out["image"] = img
    else:
        out["icon"] = str(n.get("icon") or "news")[:24]
    for lang in LANGS:
        pair = n.get(lang) if isinstance(n.get(lang), list) else []
        out[lang] = [str(pair[0] if len(pair) > 0 else "").strip() or t_en, str(pair[1] if len(pair) > 1 else "").strip() or b_en]
    return out, None


def clean_plan_item(p):
    """Validate one Organisations / B2B check-up card -> (plan, error)."""
    if not isinstance(p, dict):
        return None, "Invalid organisation plan."
    if find_html(p):
        return None, find_html(p)
    en_pair = p.get("en") if isinstance(p.get("en"), list) else ["", ""]
    t_en = str(en_pair[0] if len(en_pair) > 0 else "").strip()
    b_en = str(en_pair[1] if len(en_pair) > 1 else "").strip()
    if not t_en or not b_en:
        return None, "Every organisation card needs a title and description (English)."
    out = {"icon": str(p.get("icon") or "building")[:24]}
    for lang in LANGS:
        pair = p.get(lang) if isinstance(p.get(lang), list) else []
        out[lang] = [str(pair[0] if len(pair) > 0 else "").strip() or t_en, str(pair[1] if len(pair) > 1 else "").strip() or b_en]
    return out, None


def clean_promo(promo):
    """Validate the top announcement/promo banner -> (promo, error)."""
    if not isinstance(promo, dict):
        return None, "Invalid promo banner."
    if find_html(promo):
        return None, find_html(promo)
    enabled = bool(promo.get("enabled", True))
    link = str(promo.get("link") or "services.html").strip()
    if re.match(r"^(javascript|data|vbscript):", link, re.I):
        return None, f"Blocked unsafe link '{link}'."
    if len(link) > 200:
        return None, "Promo link is too long."
    en_pair = promo.get("en") if isinstance(promo.get("en"), list) else ["", ""]
    text_en = str(en_pair[0] if len(en_pair) > 0 else "").strip()
    cta_en = str(en_pair[1] if len(en_pair) > 1 else "").strip() or "Details"
    if enabled and not text_en:
        return None, "Active announcement banner needs text (or turn it Off)."
    if len(text_en) > 180 or len(cta_en) > 40:
        return None, "Announcement text or button label is too long."
    out = {"enabled": enabled, "link": link}
    for lang in LANGS:
        pair = promo.get(lang) if isinstance(promo.get(lang), list) else []
        t = str(pair[0] if len(pair) > 0 else "").strip() or text_en
        c = str(pair[1] if len(pair) > 1 else "").strip() or cta_en
        out[lang] = [t, c]
    return out, None


def clean_content(payload):
    """Validate all 5 sections before saving -> (content, error)."""
    if not isinstance(payload, dict):
        return None, "Invalid request."
    hours_in, doctors_in = payload.get("hours"), payload.get("doctors")
    if not isinstance(hours_in, list) or not isinstance(doctors_in, list):
        return None, "Invalid request: hours and doctors must be lists."
    if not hours_in:
        return None, "Keep at least one opening-hours row."
    if len(hours_in) > 12 or len(doctors_in) > 40:
        return None, "Too many rows."

    hours, doctors, doc_ids = [], [], set()
    for row in hours_in:
        clean, err = clean_hours_row(row)
        if err:
            return None, err
        hours.append(clean)
    for doc in doctors_in:
        clean, err = clean_doctor(doc)
        if err:
            return None, err
        base, n = clean["id"], 2
        while clean["id"] in doc_ids:
            clean["id"], n = f"{base}-{n}", n + 1
        doc_ids.add(clean["id"])
        doctors.append(clean)

    out = {"hours": hours, "doctors": doctors}

    if isinstance(payload.get("services"), list):
        if len(payload["services"]) > 30:
            return None, "Too many services (max 30)."
        services, svc_ids = [], set()
        for svc in payload["services"]:
            clean, err = clean_service(svc)
            if err:
                return None, err
            base, n = clean["id"], 2
            while clean["id"] in svc_ids:
                clean["id"], n = f"{base}-{n}", n + 1
            svc_ids.add(clean["id"])
            services.append(clean)
        out["services"] = services

    if isinstance(payload.get("faq"), list):
        if len(payload["faq"]) > 30:
            return None, "Too many FAQ items (max 30)."
        faq = []
        for item in payload["faq"]:
            clean, err = clean_faq_item(item)
            if err:
                return None, err
            faq.append(clean)
        out["faq"] = faq

    if isinstance(payload.get("promo"), dict):
        clean, err = clean_promo(payload["promo"])
        if err:
            return None, err
        out["promo"] = clean

    if isinstance(payload.get("contact"), dict):
        clean, err = clean_contact(payload["contact"])
        if err:
            return None, err
        out["contact"] = clean

    if isinstance(payload.get("news"), list):
        if len(payload["news"]) > 20:
            return None, "Too many news items (max 20)."
        news_list, n_ids = [], set()
        for item in payload["news"]:
            clean, err = clean_news_item(item)
            if err:
                return None, err
            base, k = clean["id"], 2
            while clean["id"] in n_ids:
                clean["id"], k = f"{base}-{k}", k + 1
            n_ids.add(clean["id"])
            news_list.append(clean)
        out["news"] = news_list

    if isinstance(payload.get("plans"), list):
        if len(payload["plans"]) > 12:
            return None, "Too many organisation cards (max 12)."
        plans_list = []
        for item in payload["plans"]:
            clean, err = clean_plan_item(item)
            if err:
                return None, err
            plans_list.append(clean)
        out["plans"] = plans_list

    return out, None


def hours_texts(rows):
    """Build the two texts the site shows: short (top bar) and full (contact page)."""
    word_closed = {"en": "closed", "ru": "выходной", "ky": "дем алыш"}
    short = {"en": "Open from {t}", "ru": "Открываемся в {t}", "ky": "Саат {t}дө ачылабыз"}
    first = next((r for r in rows if not r["closed"]), None)
    result_short, result_full = {}, {}
    for lang in LANGS:
        lines = []
        for r in rows:
            if r["closed"]:
                t = word_closed[lang]
            elif r["close"]:
                t = f"{r['open']}–{r['close']}"
            else:
                t = {"en": f"from {r['open']}", "ru": f"с {r['open']}", "ky": f"{r['open']}дөн"}[lang]
            lines.append(f"{r['label'][lang]}: {t}")
        result_full[lang] = "\n".join(lines)
        result_short[lang] = short[lang].format(t=first["open"]) if first else word_closed[lang].capitalize()
    return result_short, result_full


# ---------- 4. Safe AI tools: ONLY change the in-memory Preview draft ----------

def find_hours_row(draft, label):
    want = label.strip().lower()
    for i, row in enumerate(draft["hours"]):
        if row["label"]["en"].lower() == want:
            return i
    for i, row in enumerate(draft["hours"]):
        if want in row["label"]["en"].lower() or row["label"]["en"].lower() in want:
            return i
    return None


def find_doctor(draft, name):
    want = name.strip().lower().replace("dr. ", "").replace("dr ", "")
    for i, d in enumerate(draft["doctors"]):
        names = [d["id"]] + [str(v).lower() for v in d["name"].values()]
        if any(want == n.lower() for n in names):
            return i
    for i, d in enumerate(draft["doctors"]):
        if any(want and want in str(v).lower() for v in d["name"].values()):
            return i
    return None


def find_service(draft, title):
    want = title.strip().lower()
    for i, s in enumerate(draft.get("services") or []):
        names = [s.get("id", "")] + [str(s.get(l, [""])[0]).lower() for l in LANGS]
        if any(want == n for n in names):
            return i
    for i, s in enumerate(draft.get("services") or []):
        if any(want and want in str(s.get(l, [""])[0]).lower() for l in LANGS):
            return i
    return None


def find_faq(draft, question):
    want = question.strip().lower()
    for i, f in enumerate(draft.get("faq") or []):
        if any(want and want in str(f.get(l, [""])[0]).lower() for l in LANGS):
            return i
    return None


def make_tools(draft, changes):
    """The agent's hands. Every tool validates its input and edits ONLY `draft`."""

    def read_cms_data() -> str:
        """Read a compact summary of all 5 sections in the current Preview draft (read-only)."""
        summary = {
            "hours": draft["hours"],
            "contact": draft.get("contact"),
            "doctors": [{"id": d["id"], "name": d["name"]["en"], "role": d["role"]["en"]} for d in draft["doctors"]],
            "services": [{"id": s["id"], "title": s["en"][0], "price": s.get("price", {}).get("en", "")} for s in (draft.get("services") or [])],
            "faq": [f["en"][0] for f in (draft.get("faq") or [])],
            "news": [{"id": n["id"], "date": n["date"], "title": n["en"][0]} for n in (draft.get("news") or [])],
            "plans": [p["en"][0] for p in (draft.get("plans") or [])],
            "promo": draft.get("promo"),
        }
        return json.dumps(summary, ensure_ascii=False)

    def edit_hours(action: str, label_en: str, open_time: str = "", close_time: str = "",
                   label_ru: str = "", label_ky: str = "") -> str:
        """Change the clinic's opening hours in the Preview (never saves).

        Args:
            action: 'set' (change or add a row), 'close' (mark closed) or 'remove' (delete row).
            label_en: Row name in English, e.g. 'Saturday', 'Clinic', 'Lab tests, Mon–Fri'.
            open_time: Opening time, 24-hour HH:MM, e.g. '10:00'.
            close_time: Closing time, 24-hour HH:MM, e.g. '14:00'. Empty = 'from open_time'.
            label_ru: Row name in Russian.
            label_ky: Row name in Kyrgyz.
        """
        act = action.strip().lower()
        if not label_en.strip():
            return "ERROR: label_en is required."
        index = find_hours_row(draft, label_en)
        if act == "remove":
            if index is None:
                return f"ERROR: there is no hours row called '{label_en}'."
            if len(draft["hours"]) == 1:
                return "ERROR: keep at least one hours row."
            removed = draft["hours"].pop(index)
            changes.append(f"Removed hours row '{removed['label']['en']}'")
            return f"Preview OK: removed '{removed['label']['en']}'."
        known = DAY_NAMES.get(label_en.strip().lower())
        old_label = draft["hours"][index]["label"] if index is not None else None
        label = old_label or {
            "en": known[0] if known else label_en.strip(),
            "ru": label_ru or (known[1] if known else ""),
            "ky": label_ky or (known[2] if known else ""),
        }
        row, err = clean_hours_row({"label": label, "open": open_time, "close": close_time, "closed": act == "close"})
        if err:
            return f"ERROR: {err}"
        when = "closed" if row["closed"] else (f"{row['open']}–{row['close']}" if row["close"] else f"from {row['open']}")
        if index is None:
            draft["hours"].append(row)
            changes.append(f"Added hours row '{row['label']['en']}': {when}")
        else:
            draft["hours"][index] = row
            changes.append(f"'{row['label']['en']}' hours: {when}")
        return f"Preview OK: {row['label']['en']} {when}."

    def edit_team_card(action: str, name_en: str, new_name_en: str = "", name_ru: str = "", name_ky: str = "",
                       role_en: str = "", role_ru: str = "", role_ky: str = "",
                       bio_en: str = "", bio_ru: str = "", bio_ky: str = "",
                       langs: str = "", years: int = -1) -> str:
        """Add, edit or remove a doctor's team card in the Preview (never saves).

        Args:
            action: 'add', 'edit' or 'remove'.
            name_en: Doctor's name in English.
            new_name_en: Only when renaming.
            name_ru: Name in Russian.
            name_ky: Name in Kyrgyz.
            role_en: Role/specialty in English, e.g. 'Dentist'.
            role_ru: Role in Russian.
            role_ky: Role in Kyrgyz.
            bio_en: Optional bio in English.
            bio_ru: Bio in Russian.
            bio_ky: Bio in Kyrgyz.
            langs: Spoken language codes, e.g. 'ky, ru, en'.
            years: Years of experience, or -1 to leave unchanged.
        """
        act = action.strip().lower()
        if not name_en.strip():
            return "ERROR: name_en is required."
        index = find_doctor(draft, name_en)
        if act == "remove":
            if index is None:
                return f"ERROR: there is no team card for '{name_en}'."
            removed = draft["doctors"].pop(index)
            changes.append(f"Removed team card: {removed['name']['en']}")
            return f"Preview OK: removed {removed['name']['en']}."
        if act == "edit" and index is None:
            return f"ERROR: there is no team card for '{name_en}'. Use action 'add' for a new doctor."
        if act == "add" and index is not None:
            return f"ERROR: {draft['doctors'][index]['name']['en']} already has a card. Use action 'edit'."
        card = copy.deepcopy(draft["doctors"][index]) if index is not None else {"id": slug(name_en, "doctor"), "name": {}, "role": {}, "langs": []}
        for field, values in (("name", (new_name_en or (name_en if index is None else ""), name_ru, name_ky)),
                              ("role", (role_en, role_ru, role_ky)), ("bio", (bio_en, bio_ru, bio_ky))):
            current = dict(card.get(field) or {})
            for lang, value in zip(LANGS, values):
                if value.strip():
                    current[lang] = value.strip()
            if current:
                card[field] = current
        if langs.strip():
            card["langs"] = langs
        if years >= 0:
            card["years"] = years
        clean, err = clean_doctor(card)
        if err:
            return f"ERROR: {err}"
        if index is None:
            draft["doctors"].append(clean)
            changes.append(f"Added team card: {clean['name']['en']} ({clean['role']['en']})")
            return f"Preview OK: added {clean['name']['en']} ({clean['role']['en']})."
        draft["doctors"][index] = clean
        changes.append(f"Updated team card: {clean['name']['en']}")
        return f"Preview OK: updated {clean['name']['en']}."

    def edit_service(action: str, title_en: str, new_title_en: str = "", title_ru: str = "", title_ky: str = "",
                     desc_en: str = "", desc_ru: str = "", desc_ky: str = "",
                     price_som: str = "", audience_en: str = "", audience_ru: str = "", audience_ky: str = "") -> str:
        """Add, edit or remove a clinic service & price in the Preview (never saves).

        Args:
            action: 'add', 'edit' or 'remove'.
            title_en: Service title in English (for edit/remove: existing title, e.g. 'Pediatrics').
            new_title_en: Only when renaming.
            title_ru: Title in Russian.
            title_ky: Title in Kyrgyz.
            desc_en: Short description in English.
            desc_ru: Description in Russian.
            desc_ky: Description in Kyrgyz.
            price_som: Optional starting price in som as a positive integer string, e.g. '2000'.
            audience_en: Who it is for in English, e.g. 'Children and adults'.
            audience_ru: Audience in Russian.
            audience_ky: Audience in Kyrgyz.
        """
        act = action.strip().lower()
        if not title_en.strip():
            return "ERROR: title_en is required."
        services = draft.setdefault("services", [])
        index = find_service(draft, title_en)
        if act == "remove":
            if index is None:
                return f"ERROR: there is no service called '{title_en}'."
            removed = services.pop(index)
            changes.append(f"Removed service: {removed['en'][0]}")
            return f"Preview OK: removed service '{removed['en'][0]}'."
        if act == "edit" and index is None:
            return f"ERROR: there is no service called '{title_en}'. Use action 'add' for a new service."
        if act == "add" and index is not None:
            return f"ERROR: '{services[index]['en'][0]}' already exists. Use action 'edit'."

        item = copy.deepcopy(services[index]) if index is not None else {"id": slug(title_en, "service"), "book": True, "icon": "shield"}
        for lang, t_val, d_val in (
            ("en", new_title_en or (title_en if index is None else ""), desc_en),
            ("ru", title_ru, desc_ru),
            ("ky", title_ky, desc_ky),
        ):
            cur = list(item.get(lang) or ["", ""])
            while len(cur) < 2:
                cur.append("")
            if t_val.strip():
                cur[0] = t_val.strip()
            if d_val.strip():
                cur[1] = d_val.strip()
            item[lang] = cur
        if audience_en.strip() or audience_ru.strip() or audience_ky.strip():
            cur_aud = dict(item.get("audience") or {})
            for lang, val in zip(LANGS, (audience_en, audience_ru, audience_ky)):
                if val.strip():
                    cur_aud[lang] = val.strip()
            item["audience"] = cur_aud
        if str(price_som).strip():
            item["price_som"] = str(price_som).strip()

        clean, err = clean_service(item)
        if err:
            return f"ERROR: {err}"
        price_note = f" ({clean['price']['en']})" if clean.get("price") else ""
        if index is None:
            services.append(clean)
            changes.append(f"Added service: {clean['en'][0]}{price_note}")
            return f"Preview OK: added service '{clean['en'][0]}'{price_note}."
        services[index] = clean
        changes.append(f"Updated service: {clean['en'][0]}{price_note}")
        return f"Preview OK: updated service '{clean['en'][0]}'{price_note}."

    def edit_faq(action: str, question_en: str, new_question_en: str = "", question_ru: str = "", question_ky: str = "",
                 answer_en: str = "", answer_ru: str = "", answer_ky: str = "") -> str:
        """Add, edit or remove an FAQ item in the Preview (never saves).

        Args:
            action: 'add', 'edit' or 'remove'.
            question_en: Question in English (for edit/remove: keyword or existing question).
            new_question_en: Only when changing the question wording.
            question_ru: Question in Russian.
            question_ky: Question in Kyrgyz.
            answer_en: Answer in English.
            answer_ru: Answer in Russian.
            answer_ky: Answer in Kyrgyz.
        """
        act = action.strip().lower()
        if not question_en.strip():
            return "ERROR: question_en is required."
        faq_list = draft.setdefault("faq", [])
        index = find_faq(draft, question_en)
        if act == "remove":
            if index is None:
                return f"ERROR: no FAQ matching '{question_en}'."
            removed = faq_list.pop(index)
            changes.append(f"Removed FAQ: {removed['en'][0]}")
            return f"Preview OK: removed FAQ '{removed['en'][0]}'."
        if act == "edit" and index is None:
            return f"ERROR: no FAQ matching '{question_en}'. Use action 'add' for a new FAQ."

        item = copy.deepcopy(faq_list[index]) if (act == "edit" and index is not None) else {}
        for lang, q_val, a_val in (
            ("en", new_question_en or (question_en if act == "add" else ""), answer_en),
            ("ru", question_ru, answer_ru),
            ("ky", question_ky, answer_ky),
        ):
            cur = list(item.get(lang) or ["", ""])
            while len(cur) < 2:
                cur.append("")
            if q_val.strip():
                cur[0] = q_val.strip()
            if a_val.strip():
                cur[1] = a_val.strip()
            item[lang] = cur

        clean, err = clean_faq_item(item)
        if err:
            return f"ERROR: {err}"
        if act == "add" or index is None:
            faq_list.append(clean)
            changes.append(f"Added FAQ: {clean['en'][0]}")
            return f"Preview OK: added FAQ '{clean['en'][0]}'."
        faq_list[index] = clean
        changes.append(f"Updated FAQ: {clean['en'][0]}")
        return f"Preview OK: updated FAQ '{clean['en'][0]}'."

    def edit_promo(action: str, text_en: str = "", text_ru: str = "", text_ky: str = "",
                   cta_en: str = "", cta_ru: str = "", cta_ky: str = "", link: str = "") -> str:
        """Update, enable, or disable the clinic's top announcement/promo banner in the Preview (never saves).

        Args:
            action: 'set' (update text/link & enable), 'enable' (turn on), or 'disable' (hide banner).
            text_en: Announcement text in English.
            text_ru: Announcement text in Russian.
            text_ky: Announcement text in Kyrgyz.
            cta_en: Button label in English, e.g. 'Details' or 'Book now'.
            cta_ru: Button label in Russian.
            cta_ky: Button label in Kyrgyz.
            link: Safe link, e.g. 'services.html#lab' or 'booking.html'.
        """
        act = action.strip().lower()
        promo = copy.deepcopy(draft.get("promo") or {"enabled": True, "link": "services.html", "en": ["", "Details"], "ru": ["", "Подробнее"], "ky": ["", "Толугураак"]})
        if act == "disable":
            promo["enabled"] = False
            draft["promo"] = promo
            changes.append("Announcement banner turned OFF")
            return "Preview OK: announcement banner hidden."
        if act == "enable":
            promo["enabled"] = True
        else:
            promo["enabled"] = True
            if link.strip():
                promo["link"] = link.strip()
            for lang, t_val, c_val in (("en", text_en, cta_en), ("ru", text_ru, cta_ru), ("ky", text_ky, cta_ky)):
                cur = list(promo.get(lang) or ["", ""])
                while len(cur) < 2:
                    cur.append("")
                if t_val.strip():
                    cur[0] = t_val.strip()
                if c_val.strip():
                    cur[1] = c_val.strip()
                promo[lang] = cur
        clean, err = clean_promo(promo)
        if err:
            return f"ERROR: {err}"
        draft["promo"] = clean
        changes.append(f"Announcement: {clean['en'][0]}" if clean["enabled"] else "Announcement turned OFF")
        return f"Preview OK: announcement updated ({clean['en'][0]})."

    def edit_contact(phone: str = "", whatsapp: str = "", email: str = "", instagram: str = "",
                     address_en: str = "", address_ru: str = "", address_ky: str = "",
                     address_full_en: str = "", address_full_ru: str = "", address_full_ky: str = "",
                     price_som: str = "") -> str:
        """Update clinic phone, WhatsApp, email, Instagram, address, or base consultation price in Preview."""
        cur = copy.deepcopy(draft.get("contact") or {})
        if phone.strip():
            cur["phone"] = phone.strip()
        if whatsapp.strip():
            cur["whatsapp"] = whatsapp.strip()
        if email.strip():
            cur["email"] = email.strip()
        if instagram.strip():
            cur["instagram"] = instagram.strip()
        if price_som.strip():
            cur["price_som"] = price_som.strip()
        for key, vals in (("address", (address_en, address_ru, address_ky)), ("addressFull", (address_full_en, address_full_ru, address_full_ky))):
            d = dict(cur.get(key) or {})
            for l, v in zip(LANGS, vals):
                if v.strip():
                    d[l] = v.strip()
            if d:
                cur[key] = d
        clean, err = clean_contact(cur)
        if err:
            return f"ERROR: {err}"
        draft["contact"] = clean
        changes.append("Updated clinic contact info")
        return "Preview OK: updated clinic contact info."

    def edit_news(action: str, title_en: str, text_en: str = "", date_str: str = "",
                  title_ru: str = "", text_ru: str = "", title_ky: str = "", text_ky: str = "") -> str:
        """Add, edit, or remove a clinic news/update card on the Home page in Preview ('add', 'edit', 'remove')."""
        act = action.strip().lower()
        news_list = draft.setdefault("news", [])
        want = title_en.strip().lower()
        idx = next((i for i, n in enumerate(news_list) if want and want in n["en"][0].lower()), None)
        if act == "remove":
            if idx is None:
                return f"ERROR: no news item matching '{title_en}'."
            rem = news_list.pop(idx)
            changes.append(f"Removed news: {rem['en'][0]}")
            return f"Preview OK: removed news '{rem['en'][0]}'."
        item = copy.deepcopy(news_list[idx]) if (act == "edit" and idx is not None) else {"date": date_str or date.today().isoformat(), "icon": "news"}
        if date_str.strip():
            item["date"] = date_str.strip()
        for l, t_v, b_v in (("en", title_en if act == "add" or idx is None else "", text_en), ("ru", title_ru, text_ru), ("ky", title_ky, text_ky)):
            cur = list(item.get(l) or ["", ""])
            while len(cur) < 2:
                cur.append("")
            if t_v.strip():
                cur[0] = t_v.strip()
            if b_v.strip():
                cur[1] = b_v.strip()
            item[l] = cur
        clean, err = clean_news_item(item)
        if err:
            return f"ERROR: {err}"
        if act == "add" or idx is None:
            news_list.insert(0, clean)
            changes.append(f"Added news: {clean['en'][0]}")
            return f"Preview OK: added news '{clean['en'][0]}'."
        news_list[idx] = clean
        changes.append(f"Updated news: {clean['en'][0]}")
        return f"Preview OK: updated news '{clean['en'][0]}'."

    def edit_plan(action: str, title_en: str, text_en: str = "",
                  title_ru: str = "", text_ru: str = "", title_ky: str = "", text_ky: str = "") -> str:
        """Add, edit, or remove an Organisations B2B card ('add', 'edit', 'remove')."""
        act = action.strip().lower()
        plans_list = draft.setdefault("plans", [])
        want = title_en.strip().lower()
        idx = next((i for i, p in enumerate(plans_list) if want and want in p["en"][0].lower()), None)
        if act == "remove":
            if idx is None:
                return f"ERROR: no organisation card matching '{title_en}'."
            rem = plans_list.pop(idx)
            changes.append(f"Removed organisation card: {rem['en'][0]}")
            return f"Preview OK: removed '{rem['en'][0]}'."
        item = copy.deepcopy(plans_list[idx]) if (act == "edit" and idx is not None) else {"icon": "building"}
        for l, t_v, b_v in (("en", title_en if act == "add" or idx is None else "", text_en), ("ru", title_ru, text_ru), ("ky", title_ky, text_ky)):
            cur = list(item.get(l) or ["", ""])
            while len(cur) < 2:
                cur.append("")
            if t_v.strip():
                cur[0] = t_v.strip()
            if b_v.strip():
                cur[1] = b_v.strip()
            item[l] = cur
        clean, err = clean_plan_item(item)
        if err:
            return f"ERROR: {err}"
        if act == "add" or idx is None:
            plans_list.append(clean)
            changes.append(f"Added organisation card: {clean['en'][0]}")
            return f"Preview OK: added '{clean['en'][0]}'."
        plans_list[idx] = clean
        changes.append(f"Updated organisation card: {clean['en'][0]}")
        return f"Preview OK: updated '{clean['en'][0]}'."

    return [read_cms_data, edit_hours, edit_contact, edit_team_card, edit_service, edit_faq, edit_news, edit_plan, edit_promo]


SYSTEM_PROMPT = """You are the MercyMed clinic's Staff CMS assistant (outpatient clinic in Bishkek).
Staff write in English, Russian, or Kyrgyz — or paste rough WhatsApp notes that update several sections at once.
You can edit EIGHT sections across the entire website, ONLY through your safe tools:
1. Opening hours -> edit_hours
2. Contact info (phone, WhatsApp, email, Instagram, address, base price) -> edit_contact
3. Doctor team cards -> edit_team_card
4. Services & prices -> edit_service
5. Frequently asked questions -> edit_faq
6. Clinic news & updates -> edit_news
7. Organisations / corporate check-ups -> edit_plan
8. Top announcement/promo banner -> edit_promo

Rules:
- Call read_cms_data first when you need existing names, titles, or questions.
- You may call multiple tools in one turn if staff ask to change several sections at once.
- Never invent values when a tool returns ERROR (e.g. fake time 27:00 or negative price -500): report what was blocked and ask for a valid value.
- Always fill Russian and Kyrgyz versions for new/edited text (natural wording, Cyrillic names).
- Never invent medical facts, degrees, or prices not given by staff.
- Your changes are only a Preview. End with: "Check the preview, then click Approve & Save."
- Reply in the staff member's language in 1-2 short sentences."""


def _run_sdk_once(api_key, model, prompt_text, draft, changes):
    """Run one Antigravity SDK attempt with a specific key and model."""
    from google.antigravity import Agent, AgentBehavior, CapabilitiesConfig, LocalAgentConfig

    async def chat():
        config = LocalAgentConfig(
            model=model,
            system_instructions=SYSTEM_PROMPT,
            tools=make_tools(draft, changes),
            # Harness safety: ONLY our 6 safe tools; no built-in file, shell, web, or sub-agent tools.
            capabilities=CapabilitiesConfig(enabled_tools=[], enable_subagents=False, agent_behavior=AgentBehavior.MINIMAL),
            save_dir=str(BASE_DIR / ".agent"),
        )
        async with Agent(config) as agent:
            response = await agent.chat(prompt_text)
            return (await response.text()).strip()

    old_key = os.environ.get("GEMINI_API_KEY")
    os.environ["GEMINI_API_KEY"] = api_key
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, chat()).result(timeout=AI_TIMEOUT)
    finally:
        if old_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old_key


def run_live_agent(prompt_text, draft, changes):
    """Try FREE key (gemini-3.1-flash-lite) first; fall back to PAID key (gemini-2.5-flash-lite) with daily cap."""
    attempts = []
    if FREE_KEY:
        attempts.append(("free", FREE_KEY, FREE_MODEL))
    if PAID_KEY:
        attempts.append(("paid", PAID_KEY, PAID_MODEL))

    last_error = None
    with _ai_lock:
        for tier, api_key, model in attempts:
            if tier == "paid" and paid_calls_remaining() <= 0:
                raise RuntimeError(
                    "Free AI is busy right now and today's paid backup budget limit has been reached. "
                    "Edit directly in the panel (0 AI tokens) or try again tomorrow."
                )
            before = copy.deepcopy(draft)
            try:
                reply = _run_sdk_once(api_key, model, prompt_text, draft, changes)
                if tier == "paid":
                    _paid_usage["count"] += 1
                return reply, model, tier
            except Exception as exc:
                last_error = exc
                draft.clear()
                draft.update(before)
                changes.clear()

    raise RuntimeError(f"AI is not reachable right now ({type(last_error).__name__}). Try again, or edit by hand (0 tokens).")


def run_offline_agent(prompt_text, draft, changes):
    """No AI: fixed rules call the SAME safe tools (0 tokens). Used with --offline or without a key."""
    _, edit_hours, edit_contact, edit_team_card, edit_service, edit_faq, edit_news, edit_plan, edit_promo = make_tools(draft, changes)
    results = []
    day = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|holidays)"
    splitter = r"\n|;|\s+\band\b(?=\s+(?:set|add|remove|delete|close|hide|disable|turn\s+off|promo|banner|announcement|faq|monday|tuesday|wednesday|thursday|friday|saturday|sunday|holidays)\b)"
    for part in [p.strip() for p in re.split(splitter, prompt_text, flags=re.I) if p.strip()]:
        # Contact phone / email
        m = re.search(r"\b(?:set\s+)?phone\s+(?:to\s+)?(\+?[\d\s\-()]{7,})\b", part, re.I)
        if m:
            results.append(edit_contact(phone=m.group(1).strip()))
            continue
        m = re.search(r"\b(?:set\s+)?email\s+(?:to\s+)?(\S+@\S+)\b", part, re.I)
        if m:
            results.append(edit_contact(email=m.group(1).strip()))
            continue
        # Promo
        if re.search(r"\b(hide|disable|turn off)\b.*\b(promo|banner|announcement)\b", part, re.I):
            results.append(edit_promo("disable"))
            continue
        m = re.search(r"\b(?:promo|announcement|banner)\s*[:\-]\s*(.+)$", part, re.I)
        if m:
            results.append(edit_promo("set", text_en=m.group(1).strip()))
            continue
        # FAQ
        m = re.search(r"\b(?:add\s+)?faq\s*[:\-]\s*([^?]+\?)\s*(.+)$", part, re.I)
        if m:
            results.append(edit_faq("add", question_en=m.group(1).strip(), answer_en=m.group(2).strip()))
            continue
        # Service price edit or add
        m = re.search(r"\b(?:set\s+)?(.+?)\s+price\s+(?:to\s+)?(-?\d+)\b", part, re.I)
        if m:
            results.append(edit_service("edit", title_en=m.group(1).strip(), price_som=m.group(2)))
            continue
        m = re.search(r"\badd\s+service\s+(.+?)\s+for\s+(-?\d+)\s*(?:som|kgs)?\b", part, re.I)
        if m:
            results.append(edit_service("add", title_en=m.group(1).strip(), desc_en=f"{m.group(1).strip()} consultation at MercyMed.", price_som=m.group(2)))
            continue
        # Team card
        m = re.search(r"(?:remove|delete)\s+(?:dr\.?\s*)?([^\d,]+?)\s*(?:card)?$", part, re.I)
        if m and not re.search(day, part, re.I):
            results.append(edit_team_card("remove", m.group(1)))
            continue
        m = re.search(r"\badd\s+(?:dr\.?\s*)?(.+?)\s+as\s+(?:an?\s+)?(.+)$", part, re.I)
        if m:
            results.append(edit_team_card("add", "Dr. " + m.group(1).strip(), role_en=m.group(2).strip(" .").capitalize()))
            continue
        # Opening hours
        m = re.search(day + r".*?(\d{1,2}[:.]\d{2})\s*(?:to|-|–|до)\s*(\d{1,2}[:.]\d{2})", part, re.I)
        if m:
            results.append(edit_hours("set", m.group(1), m.group(2), m.group(3)))
            continue
        m = re.search(r"(close|remove|delete)\s+(?:on\s+)?" + day, part, re.I)
        if m:
            results.append(edit_hours("close" if m.group(1).lower() == "close" else "remove", m.group(2)))
            continue
        results.append(f"ERROR: offline mode did not understand '{part}'.")
    if not results:
        results.append("ERROR: please type a request.")
    return " ".join(results)


# ---------- 5. Web server ----------

app = Flask(__name__)
PRIVATE_FILES = {"app.py", "requirements.txt", "cms_data.json", "README.md"}


def password_ok():
    return not CMS_PASSWORD or request.headers.get("X-CMS-Password", "") == CMS_PASSWORD


def current_hours():
    return load_saved().get("hours") or copy.deepcopy(DEFAULT_HOURS)


@app.get("/js/data.js")
def data_js():
    """The site's own data.js + approved CMS content overlaid on top (team files stay untouched)."""
    source = (BASE_DIR / "js" / "data.js").read_text(encoding="utf-8")
    saved = load_saved()
    if saved:
        overlay = {}
        if saved.get("hours"):
            short, full = hours_texts(saved["hours"])
            overlay["hours"] = short
            overlay["hoursFull"] = full
        if saved.get("doctors") is not None:
            overlay["doctors"] = saved["doctors"]
        if saved.get("services") is not None:
            overlay["services"] = saved["services"]
        if saved.get("faq") is not None:
            overlay["faq"] = saved["faq"]
        if saved.get("promo") is not None:
            overlay["promo"] = saved["promo"]
        if saved.get("contact") is not None:
            overlay["contact"] = saved["contact"]
        if saved.get("news") is not None:
            overlay["news"] = saved["news"]
        if saved.get("plans") is not None:
            overlay["plans"] = saved["plans"]
        if overlay:
            source += (
                "\n\n// ---- Approved in MercyMed Staff CMS (added by app.py) ----\n"
                "(function (cms) {\n"
                "  if (cms.contact) { Object.assign(CLINIC, cms.contact); }\n"
                "  if (cms.hours) { CLINIC.hours = cms.hours; CLINIC.hoursFull = cms.hoursFull; }\n"
                "  if (cms.doctors) {\n"
                "    cms.doctors.forEach(function (d) { if (d.photo === undefined) d.photo = ''; });\n"
                "    DOCTORS.splice(0, DOCTORS.length, ...cms.doctors);\n"
                "  }\n"
                "  if (cms.services) { SERVICES.splice(0, SERVICES.length, ...cms.services); }\n"
                "  if (cms.faq) { FAQ.splice(0, FAQ.length, ...cms.faq); }\n"
                "  if (cms.news) { NEWS.splice(0, NEWS.length, ...cms.news); }\n"
                "  if (cms.plans) { PLANS.splice(0, PLANS.length, ...cms.plans); }\n"
                "  if (cms.promo) { Object.assign(PROMO, cms.promo); }\n"
                f"}})({json.dumps(overlay, ensure_ascii=False)});\n"
            )
    return Response(source, mimetype="application/javascript", headers={"Cache-Control": "no-store"})


@app.get("/css/styles.css")
def site_styles():
    """Serve styles.css untouched for visitors; in staff mode (?cms=1), scope @media width & vw to .mmcms-canvas."""
    source = (BASE_DIR / "css" / "styles.css").read_text(encoding="utf-8")
    if request.args.get("cms") == "1":
        adapted = re.sub(r"@media\s*(\([^)]*width[^)]*\))", r"@container \1", source)
        adapted = adapted.replace(":root {", ":root, #mmcmsSite {")
        adapted = re.sub(r"(\d+(?:\.\d+)?)vw\b", r"\1cqw", adapted)
        # High-contrast dark/orange resize cursor + hide the browser's textarea resize grip
        resizer_svg = (
            "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24'%3E"
            "%3Cpath d='M12 4v16' stroke='%23F7941D' stroke-width='2.5' stroke-linecap='round'/%3E"
            "%3Cpath d='M8 8l-4 4 4 4M16 8l4 4-4 4' fill='none' stroke='%233A3B3D' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/%3E"
            "%3C/svg%3E"
        )
        source = (
            "html { scrollbar-gutter: auto; }\n"
            "@media (min-width: 761px) {\n"
            "  .mmcms-canvas { container-type: inline-size; transform: translateZ(0); overflow: hidden; }\n"
            "  .mmcms-site { scrollbar-width: none; }\n"
            "  .mmcms-site::-webkit-scrollbar { display: none; }\n"
            "}\n"
            "@media (max-width: 760px) {\n"
            "  .mmcms-canvas { container-type: inline-size; }\n"
            "  body.mmcms-on.mmcms-editing, .mmcms-editing .mmcms, .mmcms-panel { height: 100dvh; }\n"
            "  .mmcms-modal { height: 100dvh; margin-top: -100dvh; }\n"
            "}\n"
            f".mmcms-resizer, body.mmcms-dragging {{ cursor: url(\"{resizer_svg}\") 12 12, ew-resize; user-select: none; }}\n"
            ".mmcms textarea { resize: none; }\n"
            ".mmcms-scroll::-webkit-scrollbar { width: 6px; }\n"
            ".mmcms-fab-btn { pointer-events: auto; }\n"
            + adapted
        )
    return Response(source, mimetype="text/css", headers={"Cache-Control": "no-store"})


def panel_html():
    text = (BASE_DIR / "cms.html").read_text(encoding="utf-8")
    start, end = text.index("<!-- PANEL START -->"), text.index("<!-- PANEL END -->")
    return text[start:end]


def serve_page(filename):
    page = BASE_DIR / filename
    if not page.is_file():
        return "Not Found", 404
    flag = request.args.get("cms")
    if flag == "0":
        clean_path = "/" if request.path in ("/", "/index.html") else request.path.removesuffix(".html")
        resp = redirect(clean_path)
        resp.delete_cookie("mm_cms")
        return resp
    html = page.read_text(encoding="utf-8")
    # Staff mode: ?cms=1, or the mm_cms cookie while clicking links INSIDE the site.
    # A link typed or pasted in the address bar (no same-site Referer) always shows the normal visitor site.
    from_inside = urlparse(request.headers.get("Referer", "")).netloc == request.host
    staff = flag == "1" or (request.cookies.get("mm_cms") == "1" and from_inside)
    if staff:
        html = html.replace('href="css/styles.css"', 'href="css/styles.css?cms=1"', 1)
        html = html.replace("</head>", '  <link rel="stylesheet" href="cms.css">\n</head>', 1)
        html = html.replace("</body>", panel_html() + "</body>", 1)
    response = Response(html, mimetype="text/html", headers={"Cache-Control": "no-store"})
    if flag == "1":
        response.set_cookie("mm_cms", "1", samesite="Lax")
    return response


@app.get("/")
def home():
    return serve_page("index.html")


@app.get("/health")
def health():
    return jsonify({"ok": True, "mode": "live" if has_ai_key() else "offline", "storage": "supabase" if USE_SUPABASE else "file"})


@app.get("/cms")
@app.get("/cms/")
@app.get("/cms.html")
def open_cms():
    return redirect("/?cms=1")


@app.get("/api/content")
def api_content():
    saved = load_saved()
    return jsonify({
        "hours": current_hours(),
        "hasSaved": bool(saved),
        "mode": "live" if has_ai_key() else "offline",
        "freeModel": FREE_MODEL if FREE_KEY else "",
        "paidModel": PAID_MODEL if PAID_KEY else "",
        "paidRemaining": paid_calls_remaining() if PAID_KEY else 0,
        "paidLimit": MAX_PAID_CALLS_PER_DAY,
        "needsPassword": bool(CMS_PASSWORD),
        "photos": sorted(f"img/team/{p.name}" for p in (BASE_DIR / "img" / "team").glob("*.webp") if not p.name.endswith("-200.webp")),
    })


@app.post("/api/login")
def api_login():
    return jsonify({"ok": password_ok()}), (200 if password_ok() else 401)


@app.post("/api/save")
def api_save():
    """Human-only gate: called ONLY when staff click Approve & Save."""
    if not password_ok():
        return jsonify({"ok": False, "error": "Wrong staff password."}), 401
    clean, err = clean_content(request.get_json(silent=True))
    if err:
        return jsonify({"ok": False, "error": err}), 400
    try:
        write_saved(clean)
    except Exception as exc:
        print(f"  Save failed: {exc}")
        return jsonify({"ok": False, "error": "Could not reach the database. Nothing was saved, please try again."}), 503
    return jsonify({"ok": True, "content": clean})


@app.post("/api/restore")
def api_restore():
    """Forget all CMS edits: the site shows the team's original data again."""
    if not password_ok():
        return jsonify({"ok": False, "error": "Wrong staff password."}), 401
    try:
        delete_saved()
    except Exception as exc:
        print(f"  Restore failed: {exc}")
        return jsonify({"ok": False, "error": "Could not reach the database. Nothing was changed, please try again."}), 503
    return jsonify({"ok": True})


@app.post("/api/ai")
def api_ai():
    if not password_ok():
        return jsonify({"ok": False, "error": "Wrong staff password."}), 401
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt", "")).strip()[:800]
    if not prompt:
        return jsonify({"ok": False, "error": "Please type a request first."}), 400
    draft, err = clean_content(body.get("draft"))
    if err:
        return jsonify({"ok": False, "error": "Fix the form first: " + err}), 400
    changes = []
    if not has_ai_key():
        reply = run_offline_agent(prompt, draft, changes)
        return jsonify({"ok": "ERROR" not in reply, "reply": reply, "draft": draft, "changes": changes, "mode": "offline"})
    if not check_rate_limit():
        return jsonify({"ok": False, "error": "Too many AI requests in one minute. Wait a few seconds or edit directly (0 tokens)."}), 429
    try:
        reply, model, tier = run_live_agent(prompt, draft, changes)
    except RuntimeError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    return jsonify({
        "ok": True,
        "reply": reply,
        "draft": draft,
        "changes": changes,
        "mode": "live",
        "model": model,
        "tier": tier,
        "paidRemaining": paid_calls_remaining() if PAID_KEY else 0,
        "paidLimit": MAX_PAID_CALLS_PER_DAY,
    })


@app.get("/<path:filename>")
def static_files(filename):
    clean = filename.rstrip("/")
    if not clean:
        return serve_page("index.html")
    name = Path(clean).name
    if name in PRIVATE_FILES or any(part.startswith(".") for part in Path(clean).parts):
        return "Not Found", 404
    if clean.endswith(".html"):
        if (BASE_DIR / clean).is_file():
            target = "/" if clean == "index.html" else "/" + clean[:-5]
            qs = request.query_string.decode("utf-8")
            return redirect(f"{target}?{qs}" if qs else target, code=302)
        return "Not Found", 404
    if not (BASE_DIR / clean).is_file() and (BASE_DIR / f"{clean}.html").is_file():
        return serve_page(f"{clean}.html")
    if not (BASE_DIR / clean).is_file():
        return "Not Found", 404
    return send_from_directory(BASE_DIR, clean)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    if has_ai_key():
        parts = []
        if FREE_KEY:
            parts.append(f"FREE={FREE_MODEL}")
        if PAID_KEY:
            parts.append(f"PAID_BACKUP={PAID_MODEL} (cap {MAX_PAID_CALLS_PER_DAY}/day)")
        mode = f"LIVE AI via Antigravity SDK ({' -> '.join(parts)})"
    else:
        mode = "OFFLINE (rules only, 0 tokens)"
    print(f"\n  MercyMed Staff CMS  [{mode}]")
    print("  Storage:   " + ("Supabase table cms_state (permanent)" if USE_SUPABASE else "local cms_data.json"))
    print(f"  Website:   http://127.0.0.1:{port}/")
    print(f"  Staff CMS: http://127.0.0.1:{port}/cms\n")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
