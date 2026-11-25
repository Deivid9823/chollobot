"""
CholloBot — alertas de ofertas destacadas (Chollometro) con filtros por perfil.

Fuente: feeds RSS de Chollometro, que agregan ofertas de todas las tiendas
(Amazon, PcComponentes, MediaMarkt, Nike, Miravia...) con la "temperatura"
que les da la comunidad. Más grados = oferta más destacada.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

# Modo barrido único (--once / --dry-run): sin polling, sin Playwright y sin exigir SQLite
if __name__ == "__main__" and "--once" in sys.argv[1:]:
    import bf_radar
    sys.exit(bf_radar.cli(sys.argv[1:]))

import httpx
from dotenv import load_dotenv
from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup,
                      LinkPreviewOptions, Update)
from telegram.constants import ParseMode
from telegram.ext import (Application, ApplicationHandlerStop,
                          CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

from stores import (STORES, Product, StoreScanner, comparison_query, read_product, relevant,
                    store_from_url)
import extras
import visual

load_dotenv()

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.environ["TELEGRAM_TOKEN"]
_allowed_raw = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("ALLOWED_CHAT_IDS", "")
ALLOWED = {int(x) for x in _allowed_raw.replace(" ", "").split(",") if x}
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "300"))
MAX_PER_POLL = int(os.getenv("MAX_PER_POLL", "15"))
ESCAPARATE_HORAS = [int(h) for h in os.getenv("ESCAPARATE_HORAS", "10,21").split(",") if h.strip()]
DB_PATH = os.getenv("DB_PATH", "chollobot.db")
TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Madrid"))

# Rastreo directo en tiendas
STORE_POLL_SECONDS = int(os.getenv("STORE_POLL_SECONDS", "1800"))
MAX_QUERIES = int(os.getenv("MAX_QUERIES", "20"))
ENABLED_STORES = [k for k in os.getenv("ENABLED_STORES", ",".join(STORES)).replace(" ", "").split(",")
                  if k in STORES]
SCANNER = StoreScanner(headless=os.getenv("HEADLESS", "1") != "0")

# rss/hot dejó de existir (redirige con <meta refresh> a rss/subiendo)
FEEDS = {
    "subiendo": "https://www.chollometro.com/rss/subiendo",
    "nuevos": "https://www.chollometro.com/rss/nuevos",
}

# Black Friday: del 27/11 al 30/11 (incluidos) tus palabras clave se rastrean cada 15 min
BF_START = datetime.fromisoformat(os.getenv("BF_START", "2026-11-27")).date()
BF_END = datetime.fromisoformat(os.getenv("BF_END", "2026-11-30")).date()
STORE_TICK = 900                      # el rastreo de tiendas «late» cada 15 min
ERROR_PCT = int(os.getenv("ERROR_PCT", "65"))          # ≥65 % bajo la referencia = error de precio
STORE_MSG_BUDGET = int(os.getenv("STORE_MSG_BUDGET", "8"))
CROSS_PER_CYCLE = int(os.getenv("CROSS_PER_CYCLE", "4"))
RESUMEN_HORA = os.getenv("RESUMEN_HORA", "08:30")
NS = {"pepper": "http://www.pepper.com/rss", "media": "http://search.yahoo.com/mrss/"}
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) CholloBot/1.0"}

CATEGORIES = [
    "Electrónica", "Gaming", "Informática", "Moda y accesorios",
    "Deportes y aire libre", "Hogar, vivienda y oficina", "Jardín y bricolaje",
    "Salud y belleza", "Juguetes, familia e hijos", "Supermercado y alimentación",
    "Cine, libros, cultura y ocio", "Viajes", "Coche y moto", "Telefonía",
]

DEFAULT_FILTERS = {
    "min_temp": 100, "min_price": None, "max_price": None,
    "cats": [], "stores": [], "keywords": [], "exclude": [],
    "min_disc": 25,
    "kw_chollo": False,   # True = las palabras clave también filtran Chollometro
}

import sys
if sys.stderr is None:   # arrancado con pythonw (sin ventana): log a fichero
    logging.basicConfig(filename="chollobot.log", encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
else:
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("chollobot")
logging.getLogger("httpx").setLevel(logging.WARNING)


# ───────────────────────── utilidades ─────────────────────────

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def parse_price(raw: str | None) -> float | None:
    if not raw:
        return None
    if "gratis" in raw.lower():
        return 0.0
    m = re.search(r"[\d.,]+", raw)
    if not m:
        return None
    num = m.group(0)
    if "," in num:
        num = num.replace(".", "").replace(",", ".")
    try:
        return float(num)
    except ValueError:
        return None


def fmt_price(p: float | None) -> str:
    if p is None:
        return "—"
    if p == 0:
        return "GRATIS"
    return f"{p:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def split_list(text: str) -> list[str]:
    return [t.strip() for t in text.split(",") if t.strip()]


# ───────────────────────── modelo y parser ─────────────────────────

@dataclass
class Deal:
    id: str
    title: str
    temp: int
    price: float | None
    merchant: str
    category: str
    link: str
    image: str


def parse_feed(xml_text: str) -> list[Deal]:
    deals = []
    root = ET.fromstring(xml_text)
    for item in root.iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        m = re.match(r"^\s*(-?\d+)\s*°\s*-\s*(.*)$", raw_title, re.S)
        temp, title = (int(m.group(1)), m.group(2).strip()) if m else (0, raw_title)
        link = (item.findtext("link") or "").strip()
        did = re.search(r"-(\d+)/?$", link)
        merchant_el = item.find("pepper:merchant", NS)
        img_el = item.find("media:content", NS)
        price = parse_price(merchant_el.get("price") if merchant_el is not None else None)
        if price is None and "gratis" in norm(title):
            price = 0.0
        deals.append(Deal(
            id=did.group(1) if did else link,
            title=title,
            temp=temp,
            price=price,
            merchant=(merchant_el.get("name") if merchant_el is not None else "") or "",
            category=(item.findtext("category") or "").strip(),
            link=link,
            image=img_el.get("url") if img_el is not None else "",
        ))
    return deals


# riesgo o incumplir condiciones del servicio: fuera en todos los perfiles
GLOBAL_EXCLUDE = ["cuenta compartida", "perfil compartido", "compartir cuenta", "cuentas compartidas"]


def matches(d: Deal, f: dict) -> bool:
    if d.temp < (f.get("min_temp") or 0):
        return False
    lo, hi = f.get("min_price"), f.get("max_price")
    if lo is not None or hi is not None:
        if d.price is None:
            return False
        if lo is not None and d.price < lo:
            return False
        if hi is not None and d.price > hi:
            return False
    if f.get("cats") and not any(norm(c) == norm(d.category) for c in f["cats"]):
        return False
    if f.get("stores") and not any(norm(s) in norm(d.merchant) for s in f["stores"]):
        return False
    title = norm(d.title)
    if f.get("kw_chollo") and f.get("keywords") and \
            not any(all(w in title for w in norm(k).split()) for k in f["keywords"]):
        return False
    if any(norm(x) in title for x in f.get("exclude", [])):
        return False
    if any(x in title for x in GLOBAL_EXCLUDE):
        return False
    return True


# ───────────────────────── base de datos ─────────────────────────

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
    chat_id INTEGER PRIMARY KEY, profile TEXT NOT NULL DEFAULT 'general',
    paused INTEGER NOT NULL DEFAULT 0, quiet_from INTEGER, quiet_to INTEGER);
CREATE TABLE IF NOT EXISTS profiles(
    chat_id INTEGER, name TEXT, filters TEXT NOT NULL, PRIMARY KEY(chat_id, name));
CREATE TABLE IF NOT EXISTS deals(
    id TEXT PRIMARY KEY, title TEXT, temp INTEGER, max_temp INTEGER, price REAL,
    merchant TEXT, category TEXT, link TEXT, image TEXT, first_seen TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS sent(chat_id INTEGER, deal_id TEXT, PRIMARY KEY(chat_id, deal_id));
CREATE TABLE IF NOT EXISTS prices(
    pid TEXT, store TEXT, title TEXT, url TEXT, price REAL, old_price REAL, ts TEXT);
CREATE INDEX IF NOT EXISTS prices_pid ON prices(pid);
CREATE TABLE IF NOT EXISTS store_sent(
    chat_id INTEGER, pid TEXT, price REAL, PRIMARY KEY(chat_id, pid));
CREATE TABLE IF NOT EXISTS titles(k TEXT PRIMARY KEY, title TEXT);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS pending(
    chat_id INTEGER, ts TEXT, score REAL, title TEXT, price TEXT, store TEXT,
    link TEXT, image TEXT, badge TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS cross_cache(q TEXT PRIMARY KEY, ts TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS model_sent(chat_id INTEGER, k TEXT, price REAL, ts TEXT, PRIMARY KEY(chat_id, k));
""")
db.commit()

# Migración v2: antes el mínimo por defecto era 300° y las palabras clave filtraban
# también Chollometro. Ahora: 100° y las palabras clave solo para el rastreo de tiendas.
if not db.execute("SELECT 1 FROM meta WHERE k='v2'").fetchone():
    for r in db.execute("SELECT chat_id, name, filters FROM profiles").fetchall():
        f = json.loads(r["filters"])
        if f.get("min_temp") == 300:
            f["min_temp"] = 100
        f.setdefault("kw_chollo", False)
        db.execute("UPDATE profiles SET filters=? WHERE chat_id=? AND name=?",
                   (json.dumps(f, ensure_ascii=False), r["chat_id"], r["name"]))
    db.execute("INSERT INTO meta VALUES('v2','1')")
    db.commit()


def ensure_user(chat_id: int) -> bool:
    """Crea el usuario si no existe. Devuelve True si es nuevo."""
    if db.execute("SELECT 1 FROM users WHERE chat_id=?", (chat_id,)).fetchone():
        return False
    db.execute("INSERT INTO users(chat_id, quiet_from, quiet_to) VALUES(?, 0, 8)", (chat_id,))
    db.execute("INSERT INTO profiles VALUES(?, 'general', ?)", (chat_id, json.dumps(DEFAULT_FILTERS)))
    db.commit()
    enable_radar(chat_id)
    enable_subs(chat_id)
    return True


def get_user(chat_id: int) -> sqlite3.Row:
    return db.execute("SELECT * FROM users WHERE chat_id=?", (chat_id,)).fetchone()


def get_filters(chat_id: int) -> dict:
    u = get_user(chat_id)
    row = db.execute("SELECT filters FROM profiles WHERE chat_id=? AND name=?",
                     (chat_id, u["profile"])).fetchone()
    return {**DEFAULT_FILTERS, **json.loads(row["filters"])}


def all_profiles(chat_id: int) -> list[tuple[str, dict]]:
    """Todos los perfiles del usuario: todos avisan a la vez."""
    return [(r["name"], {**DEFAULT_FILTERS, **json.loads(r["filters"])})
            for r in db.execute("SELECT name, filters FROM profiles WHERE chat_id=? ORDER BY name",
                                (chat_id,))]


def save_filters(chat_id: int, f: dict):
    u = get_user(chat_id)
    db.execute("UPDATE profiles SET filters=? WHERE chat_id=? AND name=?",
               (json.dumps(f, ensure_ascii=False), chat_id, u["profile"]))
    db.commit()


def upsert_deals(deals: list[Deal]):
    now = datetime.now(TZ).isoformat()
    for d in deals:
        db.execute("""
            INSERT INTO deals VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET temp=excluded.temp,
                max_temp=MAX(deals.max_temp, excluded.temp), price=excluded.price,
                title=excluded.title, last_seen=excluded.last_seen""",
            (d.id, d.title, d.temp, d.temp, d.price, d.merchant, d.category,
             d.link, d.image, now, now))
    db.commit()


def recent_deals(hours: int = 48) -> list[Deal]:
    since = (datetime.now(TZ) - timedelta(hours=hours)).isoformat()
    rows = db.execute("SELECT * FROM deals WHERE last_seen>=? ORDER BY temp DESC", (since,))
    return [Deal(r["id"], r["title"], r["temp"], r["price"], r["merchant"],
                 r["category"], r["link"], r["image"]) for r in rows]


def mark_sent(chat_id: int, ids: list[str]):
    db.executemany("INSERT OR IGNORE INTO sent VALUES(?,?)", [(chat_id, i) for i in ids])
    db.commit()


def was_sent(chat_id: int, deal_id: str) -> bool:
    return db.execute("SELECT 1 FROM sent WHERE chat_id=? AND deal_id=?",
                      (chat_id, deal_id)).fetchone() is not None


# ── histórico de precios de tiendas ──

@dataclass
class Seen:
    """Lo que sabíamos de un producto ANTES de este rastreo."""
    n: int
    min_price: float | None
    max_price: float | None


def record_prices(products: list[Product]) -> dict[str, Seen]:
    """Guarda los precios y devuelve el histórico previo de cada producto."""
    now = datetime.now(TZ).isoformat()
    before = {}
    for p in products:
        if p.pid in before:
            continue
        r = db.execute("SELECT COUNT(*) n, MIN(price) lo, MAX(price) hi FROM prices WHERE pid=?",
                       (p.pid,)).fetchone()
        before[p.pid] = Seen(r["n"], r["lo"], r["hi"])
        db.execute("INSERT INTO prices VALUES(?,?,?,?,?,?,?)",
                   (p.pid, p.store, p.title, p.url, p.price, p.old_price, now))
    db.commit()
    return before


def title_key(title: str) -> str:
    k = hashlib.sha1(title.encode()).hexdigest()[:12]
    db.execute("INSERT OR IGNORE INTO titles VALUES(?,?)", (k, title))
    db.commit()
    return k


def real_discount(p: Product, seen: Seen) -> int:
    """Descuento que nos creemos: el anunciado por la tienda o la bajada respecto
    al precio más alto que hemos visto nosotros, el mayor de los dos."""
    ours = round(100 * (1 - p.price / seen.max_price)) if seen.n and seen.max_price else 0
    return max(p.discount, ours)


def store_tags(p: Product, seen: Seen) -> list[str]:
    tags = []
    if not seen.n:
        tags.append("🆕 Primera vez que lo rastreo")
    elif p.price < seen.min_price:
        tags.append(f"📉 Mínimo desde que lo sigo (antes {fmt_price(seen.min_price)})")
    elif p.discount and p.price >= seen.min_price:
        tags.append(f"⚠️ Ya estuvo a {fmt_price(seen.min_price)}: el «descuento» no es nuevo")
    return tags


# ── análisis de una lectura de tienda: ¿descuento real, inflado o error de precio? ──

@dataclass
class Verdict:
    kind: str                  # error | minimo | real | verificada | inflada | caro | sin_historial
    signal: str                # para la tarjeta: error/fuerte/compra/vigilar/noverif/neutral
    disc: int                  # descuento creíble (el que se usa para filtrar)
    store_disc: int            # el que anuncia la tienda (tachado)
    n: int                     # lecturas previas nuestras
    avg: float | None = None
    min_prev: float | None = None
    min_date: str | None = None
    hist: list | None = None
    cross: list | None = None  # [(tienda, precio)] mismo modelo en otras tiendas


def prev_readings(pid: str) -> list[tuple[float, str]]:
    """Lecturas anteriores (sin la que se acaba de guardar en este rastreo)."""
    rows = db.execute("SELECT price, ts FROM prices WHERE pid=? ORDER BY ts", (pid,)).fetchall()
    return [(r["price"], r["ts"]) for r in rows[:-1]]


def analyze(p: Product, cross: list[tuple[str, float]] | None = None) -> Verdict:
    prev = prev_readings(p.pid)
    n = len(prev)
    store_disc = p.discount
    prices = [x for x, _ in prev]
    hist = prices + [p.price]
    avg = sum(prices) / n if n >= 2 else None
    min_prev = min(prices) if prices else None
    min_date = None
    if min_prev is not None:
        ts = next(t for x, t in prev if x == min_prev)
        min_date = datetime.fromisoformat(ts).strftime("%d/%m")
    others = sorted(x for st, x in (cross or []) if norm(st) != norm(p.store))
    ref = avg or (others[len(others) // 2] if others else None)
    v = Verdict("sin_historial", "noverif", store_disc, store_disc, n, avg, min_prev, min_date, hist, cross)

    if ref and p.price <= ref * (1 - ERROR_PCT / 100):
        v.kind, v.signal, v.disc = "error", "error", round(100 * (1 - p.price / ref))
    elif n >= 2:
        real = round(100 * (1 - p.price / avg))
        v.disc = max(real, 0)
        if store_disc >= 25 and real < 10:
            v.kind, v.signal = "inflada", "neutral"
        elif min_prev and p.price < min_prev * 0.99:
            v.kind, v.signal = "minimo", ("fuerte" if real >= 30 else "compra")
        else:
            v.kind, v.signal = "real", ("compra" if real >= 30 else "vigilar")
    elif others:
        cheapest = others[0]
        if p.price > cheapest * 1.03:
            v.kind, v.signal = "caro", "neutral"
        elif p.price <= cheapest * 0.97:
            gap = round(100 * (1 - p.price / cheapest))
            v.kind = "verificada"
            v.signal = "fuerte" if gap >= 15 and store_disc >= 40 else "compra"
        else:
            v.kind, v.signal = "sin_historial", "vigilar"
    return v


def verdict_lines(p: Product, v: Verdict) -> list[str]:
    out = []
    if v.kind == "error":
        out.append(f"🚨 {v.disc}% por debajo de su precio de referencia. Suele durar minutos.")
    if v.kind == "inflada":
        out.append(f"⚠️ Rebaja inflada: la tienda dice -{v.store_disc}%, pero respecto a su media real es -{max(v.disc, 0)}%.")
    if v.kind == "caro":
        out.append("⚠️ Más barato en otra tienda (ver abajo).")
    if v.avg:
        out.append(f"📊 Media real {fmt_price(v.avg)} · mínimo {fmt_price(v.min_prev)} ({v.min_date}) · {v.n + 1} lecturas")
    elif v.kind in ("sin_historial",) and not v.cross:
        out.append(f"🆕 Sin historial: el -{v.store_disc}% es lo que dice la tienda, no está verificado.")
    if v.cross:
        others = [(st, x) for st, x in v.cross if norm(st) != norm(p.store)]
        if others:
            out.append("🔁 Otras tiendas: " + ", ".join(f"{st} {fmt_price(x)}" for st, x in sorted(others, key=lambda t: t[1])[:4]))
    return out


# ───────────────────────── mensajes ─────────────────────────

def deal_text(d: Deal) -> str:
    fire = "🔥🔥🔥" if d.temp >= 1000 else "🔥🔥" if d.temp >= 500 else "🔥"
    return (f"{fire} <b>{d.temp}°</b> · <b>{fmt_price(d.price)}</b> · {escape(d.merchant or '¿?')}\n"
            f"{escape(d.title)}\n"
            f"<i>{escape(d.category)}</i>")


def deal_keyboard(d: Deal) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 Ver oferta", url=d.link),
         InlineKeyboardButton("🔍 Comparar tiendas", callback_data=f"cmp:{title_key(d.title)}")],
        [InlineKeyboardButton("🚫 Ocultar tienda", callback_data=f"hide:{d.merchant[:40]}")],
    ])


def product_text(p: Product, seen: Seen, disc: int) -> str:
    old = f" <s>{fmt_price(p.old_price)}</s>" if p.old_price else ""
    tags = "\n".join(store_tags(p, seen))
    return (f"🏬 <b>-{disc}%</b> · <b>{fmt_price(p.price)}</b>{old} · {escape(p.store)}\n"
            f"{escape(p.title)}" + (f"\n<i>{escape(tags)}</i>" if tags else ""))


def product_keyboard(p: Product) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 Ver en tienda", url=p.url),
         InlineKeyboardButton("🔍 Comparar tiendas", callback_data=f"cmp:{title_key(p.title)}")],
        [InlineKeyboardButton("🚫 Ocultar tienda", callback_data=f"hide:{p.store[:40]}")],
    ])


def _ribbon_hot(temp: int) -> tuple[str, str]:
    if temp >= 500:
        return "CHOLLAZO", "🔥"
    if temp >= 200:
        return "PRECIAZO", "🎯"
    return "OFERTA", "💸"


def _seen_at() -> str:
    return datetime.now(TZ).strftime("Visto a las %H:%M del %d/%m")


def is_promo(d: Deal, profiles: list[str]) -> bool:
    return "suscripciones" in profiles or norm(d.category) in ("sector servicios",)


def _duration(title: str) -> str:
    m = re.search(r"(\d+)\s*(mes(?:es)?|a[nñ]os?|semanas?|d[ií]as)", title, re.I)
    return f"{m.group(1)} {m.group(2).lower()}" if m else ""


def deal_caption(d: Deal, profiles: list[str], extra: dict | None = None) -> str:
    extra = extra or {}
    rib, emo = _ribbon_hot(d.temp)
    if is_promo(d, profiles):
        dur = _duration(d.title)
        head = f"🎟️ <b>PROMO / SUSCRIPCIÓN</b> · {d.temp}°" + (f" · {escape(dur)}" if dur else "")
    else:
        head = f"{emo} <b>{rib}</b> · {d.temp}° en Chollometro"
    prof = f"\n🎯 Perfil: {escape(', '.join(profiles))}" if profiles else ""
    codes = extra.get("codes") or []
    codes_txt = ("\n🏷️ Cupón: " + "  ".join(f"<code>{escape(c)}</code>" for c in codes)
                 + " <i>(toca para copiar)</i>") if codes else ""
    pick = extra.get("pick")
    pick_txt = f"\n\n🤖 <b>Para ti en esta recopilación:</b>\n{escape(pick)}" if pick else ""
    return (f"{head}\n\n"
            f"🛍️ <b>{escape(d.title[:280])}</b>\n\n"
            f"💶 <b>{fmt_price(d.price)}</b> · 🏬 {escape(d.merchant or '¿?')}"
            f"{' · 📂 ' + escape(d.category) if d.category else ''}{codes_txt}{pick_txt}{prof}\n\n"
            f"<i>{_seen_at()}. El precio puede cambiar.</i>")


def _signal_hot(temp: int) -> str:
    return "fuerte" if temp >= 800 else "compra" if temp >= 300 else "vigilar" if temp >= 100 else "neutral"


async def deal_image(d: Deal, profiles: list[str] | None = None, extra: dict | None = None) -> bytes | None:
    if d.price is None:
        return None
    profiles = profiles or []
    codes = (extra or {}).get("codes") or []
    third = ("Cupón", codes[0]) if codes else ("Perfil", ", ".join(profiles) if profiles else "—")
    try:
        return await visual.radar_card(
            image_url=d.image, title=d.title, price=fmt_price(d.price), store=d.merchant or "",
            signal="promo" if is_promo(d, profiles) else _signal_hot(d.temp), temp=d.temp,
            source="vía Chollometro",
            stats=[("Temperatura", f"{d.temp}°"), ("Categoría", d.category or "—"), third])
    except Exception as e:
        log.warning("Tarjeta falló: %s", e)
        return None


def price_history(pid: str, limit: int = 40) -> list[float]:
    rows = db.execute("SELECT price FROM prices WHERE pid=? ORDER BY ts DESC LIMIT ?", (pid, limit)).fetchall()
    return [r["price"] for r in reversed(rows)]


def product_caption(p: Product, v: Verdict, profiles: list[str]) -> str:
    head = {"error": "🚨 <b>ERROR DE PRECIO</b>", "minimo": "📉 <b>MÍNIMO HISTÓRICO</b>",
            "verificada": "✅ <b>MEJOR PRECIO ENTRE TIENDAS</b>", "inflada": "🎭 <b>REBAJA INFLADA</b>",
            "caro": "↔️ <b>HAY ALGO MÁS BARATO</b>"}.get(
        v.kind, "🎯 <b>PRECIAZO</b>" if v.disc >= 40 else "💸 <b>BAJADA</b>")
    prof = f"\n🎯 Perfil: {escape(', '.join(profiles))}" if profiles else ""
    lines = "\n".join(escape(x) for x in verdict_lines(p, v))
    return (f"{head} · -{v.disc}% en {escape(p.store)}\n\n"
            f"🛍️ <b>{escape(p.title[:280])}</b>\n\n"
            f"💶 <b>{fmt_price(p.price)}</b>" + (f"  <s>{fmt_price(p.old_price)}</s>" if p.old_price else "") + "\n"
            + (f"\n{lines}\n" if lines else "")
            + f"{prof}\n\n<i>{_seen_at()}. El precio puede cambiar.</i>")


async def product_image(p: Product, v: Verdict, profiles: list[str] | None = None) -> bytes | None:
    old = p.old_price
    compare = None
    if v.cross:
        rows = {norm(st): (st, x) for st, x in v.cross}
        rows[norm(p.store)] = (p.store, p.price)
        compare = [(st, fmt_price(x), norm(st) == norm(p.store))
                   for st, x in sorted(rows.values(), key=lambda t: t[1])]
    show_pct = v.store_disc if v.signal == "noverif" else v.disc
    try:
        return await visual.radar_card(
            image_url=p.image, title=p.title, price=fmt_price(p.price), store=p.store,
            signal=v.signal, change_pct=float(show_pct) if show_pct else None,
            old_price=fmt_price(old) if old else "", history=v.hist if (v.hist and len(v.hist) >= 3) else None,
            compare=compare,
            source="rastreo propio" + (f" · {profiles[0]}" if profiles else ""),
            stats=[("Media real", fmt_price(v.avg) if v.avg else "—"),
                   ("Mín. visto", f"{fmt_price(v.min_prev)}" if v.min_prev else "—"),
                   ("Lecturas", str(v.n + 1))])
    except Exception as e:
        log.warning("Tarjeta falló: %s", e)
        return None


async def send_card(bot, chat_id: int, image: bytes | None, caption: str, kb, silent=False,
                    fallback_preview: str = ""):
    if image:
        try:
            return await bot.send_photo(chat_id, photo=image, caption=caption[:1024],
                                        parse_mode=ParseMode.HTML, reply_markup=kb,
                                        disable_notification=silent)
        except Exception as e:
            log.warning("send_photo falló (%s), mando texto", e)
    return await bot.send_message(
        chat_id, caption, parse_mode=ParseMode.HTML, reply_markup=kb, disable_notification=silent,
        link_preview_options=LinkPreviewOptions(url=fallback_preview, prefer_small_media=True)
        if fallback_preview else LinkPreviewOptions(is_disabled=True))


def filters_text(chat_id: int) -> str:
    u, f = get_user(chat_id), get_filters(chat_id)
    lo = fmt_price(f["min_price"]) if f["min_price"] is not None else "—"
    hi = fmt_price(f["max_price"]) if f["max_price"] is not None else "—"
    quiet = (f"{u['quiet_from']:02d}:00–{u['quiet_to']:02d}:00"
             if u["quiet_from"] is not None else "desactivado")
    j = lambda xs: escape(", ".join(xs)) if xs else "todas"
    n = len(all_profiles(chat_id))
    return (f"<b>Editando perfil:</b> {escape(u['profile'])}{'  ⏸ PAUSADO' if u['paused'] else ''}\n"
            f"<i>Avisan los {n} perfiles a la vez (/perfiles)</i>\n\n"
            f"🌡 Temperatura mínima: <b>{f['min_temp']}°</b>\n"
            f"💶 Precio: {lo} → {hi}\n"
            f"📂 Categorías: {j(f['cats'])}\n"
            f"🏬 Tiendas: {j(f['stores'])}\n"
            f"🔎 Palabras clave (rastreo en tiendas): {escape(', '.join(f['keywords'])) if f['keywords'] else 'ninguna'}\n"
            f"   ↳ filtran también Chollometro: {'sí' if f.get('kw_chollo') else 'no'} (/kw_chollometro)\n"
            f"🏷 Descuento mínimo en tiendas: <b>{f['min_disc']}%</b>\n"
            f"🚫 Excluir: {escape(', '.join(f['exclude'])) if f['exclude'] else 'nada'}\n"
            f"🙈 Tiendas ocultas: {escape(', '.join(f.get('hidden_stores', []))) or 'ninguna'}"
            f"{'  (/mostrar_tiendas)' if f.get('hidden_stores') else ''}\n"
            f"🌙 Silencio: {quiet}")


def cats_keyboard(f: dict) -> InlineKeyboardMarkup:
    sel = {norm(c) for c in f["cats"]}
    rows, row = [], []
    for i, c in enumerate(CATEGORIES):
        row.append(InlineKeyboardButton(("✅ " if norm(c) in sel else "") + c, callback_data=f"cat:{i}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("🧹 Todas", callback_data="cat:clear"),
                 InlineKeyboardButton("✔️ Listo", callback_data="cat:done")])
    return InlineKeyboardMarkup(rows)


HELP = """<b>CholloBot</b> — ofertas destacadas de dos fuentes:
• <b>Chollometro</b>: lo más votado de cualquier tienda.
• <b>Rastreo propio</b> en Amazon, PcComponentes, MediaMarkt, El Corte Inglés, Decathlon y Zalando, buscando tus palabras clave y guardando el histórico de precios para detectar descuentos inflados.

<b>Ver ofertas</b>
/top [N] — las N mejores de Chollometro ahora mismo con tus filtros
/escaparate — imagen con lo mejor de las últimas 24 h (<code>/escaparate todo</code> sin filtros)
/comparar airpods pro 2 — busca ya en todas las tiendas y ordena por precio
/check &lt;enlace&gt; — ¿merece la pena? Historial, media y otras tiendas (o pega el enlace sin más)
/filtros — ver los filtros activos
/tiendas — estado del rastreo en cada tienda

<b>Filtros (del perfil activo)</b>
/kw monitor oled, ps5 — lo que se rastrea en las tiendas (<code>/kw nada</code>)
/kw_chollometro — que esas palabras filtren también Chollometro (por defecto no)
/suscripciones — promos de streaming, deporte, gaming y apps (activo por defecto; <code>off</code> lo quita)
/radar_amplio — ofertas fuertes de las 6 tiendas sin poner palabras (activo por defecto; <code>/radar_amplio off</code> lo quita)
/descuento 30 — descuento mínimo para avisarte de las tiendas
/temp 400 — temperatura mínima en Chollometro
/precio 20 300 — rango de precio (usa <code>-</code> para no limitar)
/cat — elegir categorías con botones
/tienda Amazon, PcComponentes — solo esas tiendas (<code>/tienda todas</code>)
/excluir reacondicionado, funda — descartar (<code>/excluir nada</code>)
🚫 en una alerta oculta esa tienda · /mostrar_tiendas las recupera

<b>Perfiles</b>
<i>Todos tus perfiles avisan a la vez; cada alerta dice de cuál viene.</i>
/perfil gaming — editar ese perfil (lo crea copiando el actual si no existe)
/perfiles — lista de perfiles
/borrar_perfil gaming

<b>Control</b>
/pausa · /reanudar
/silencio 0 8 — de 0:00 a 8:00 llegan sin sonido (<code>/silencio off</code>)"""


# ───────────────────────── comandos ─────────────────────────

def allowed(update: Update) -> bool:
    return not ALLOWED or update.effective_chat.id in ALLOWED


async def reply(update: Update, text: str, **kw):
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML,
        link_preview_options=LinkPreviewOptions(is_disabled=True), **kw)


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    cid = update.effective_chat.id
    if ensure_user(cid):
        # no inundar con lo que ya está publicado
        mark_sent(cid, [d.id for d in recent_deals()])
    await reply(update, HELP)
    await reply(update, filters_text(cid))


async def cmd_help(update, ctx):
    await reply(update, HELP)


async def cmd_filtros(update, ctx):
    ensure_user(update.effective_chat.id)
    await reply(update, filters_text(update.effective_chat.id))


async def cmd_temp(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if not ctx.args or not ctx.args[0].lstrip("-").isdigit():
        return await reply(update, "Uso: <code>/temp 400</code>")
    f = get_filters(cid)
    f["min_temp"] = int(ctx.args[0])
    save_filters(cid, f)
    await reply(update, f"🌡 Temperatura mínima: <b>{f['min_temp']}°</b>")


async def cmd_precio(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if len(ctx.args) != 2:
        return await reply(update, "Uso: <code>/precio 20 300</code> · <code>/precio - 150</code> · <code>/precio - -</code>")
    vals = [None if a == "-" else parse_price(a) for a in ctx.args]
    f = get_filters(cid)
    f["min_price"], f["max_price"] = vals
    save_filters(cid, f)
    await reply(update, filters_text(cid))


async def _set_list(update, ctx, key: str, clear_words: set, usage: str):
    cid = update.effective_chat.id
    ensure_user(cid)
    text = " ".join(ctx.args)
    if not text:
        return await reply(update, usage)
    f = get_filters(cid)
    f[key] = [] if norm(text) in clear_words else split_list(text)
    save_filters(cid, f)
    await reply(update, filters_text(cid))


async def cmd_tienda(update, ctx):
    await _set_list(update, ctx, "stores", {"todas", "limpiar"},
                    "Uso: <code>/tienda Amazon, PcComponentes</code> · <code>/tienda todas</code>")


async def cmd_kw(update, ctx):
    await _set_list(update, ctx, "keywords", {"nada", "limpiar"},
                    "Uso: <code>/kw monitor oled, ps5, airpods</code> · <code>/kw nada</code>")


async def cmd_excluir(update, ctx):
    await _set_list(update, ctx, "exclude", {"nada", "limpiar"},
                    "Uso: <code>/excluir reacondicionado, funda</code> · <code>/excluir nada</code>")


async def cmd_cat(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    await reply(update, "Elige categorías (ninguna marcada = todas):",
                reply_markup=cats_keyboard(get_filters(cid)))


async def cmd_top(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    n = min(int(ctx.args[0]), 15) if ctx.args and ctx.args[0].isdigit() else 5
    profs = all_profiles(cid)
    top = []
    for d in recent_deals():
        hit = [name for name, f in profs if passes(d, f)]
        if hit:
            top.append((d, hit))
        if len(top) >= n:
            break
    if not top:
        return await reply(update, "Nada con tus filtros ahora mismo. Prueba a bajar /temp o ampliar /precio.")
    for d, hit in top:
        await send_card(ctx.bot, cid, await deal_image(d, hit), deal_caption(d, hit), deal_keyboard(d),
                        fallback_preview=d.image or d.link)
    mark_sent(cid, [d.id for d, _ in top])


async def cmd_escaparate(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    todo = bool(ctx.args) and norm(ctx.args[0]) == "todo"
    await update.effective_message.reply_text("🖼 Preparando el escaparate…")
    if not await send_escaparate(ctx.bot, cid, 9, everything=todo):
        await reply(update, "Aún no hay ofertas guardadas de las últimas 24 h. Espera unos minutos.")


async def cmd_kw_chollo(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    f = get_filters(cid)
    if ctx.args and norm(ctx.args[0]) in ("on", "si", "sí"):
        f["kw_chollo"] = True
    elif ctx.args and norm(ctx.args[0]) in ("off", "no"):
        f["kw_chollo"] = False
    else:
        f["kw_chollo"] = not f.get("kw_chollo")
    save_filters(cid, f)
    await reply(update, ("🔎 Las palabras clave <b>también filtran Chollometro</b> en este perfil."
                         if f["kw_chollo"] else
                         "🔎 Las palabras clave <b>solo</b> se usan para rastrear tiendas. "
                         "De Chollometro te llega todo lo que pase tus otros filtros."))


RADAR_TERMS = ["auriculares", "portatil", "monitor", "smartwatch", "tablet", "movil",
               "television", "robot aspirador", "freidora de aire", "zapatillas", "chaqueta", "consola"]


def radar_filters() -> dict:
    return {**DEFAULT_FILTERS, "keywords": RADAR_TERMS, "min_disc": 35, "min_temp": 100000,
            "exclude": ["funda", "protector", "cable", "reacondicionado"]}


def enable_radar(cid: int, force: bool = False) -> bool:
    """Crea el perfil «radar» si no existe. Sin force, respeta a quien lo quitó a mano."""
    if not force and db.execute("SELECT 1 FROM meta WHERE k=?", (f"radar_off:{cid}",)).fetchone():
        return False
    if db.execute("SELECT 1 FROM profiles WHERE chat_id=? AND name='radar'", (cid,)).fetchone():
        return False
    db.execute("INSERT INTO profiles VALUES(?, 'radar', ?)", (cid, json.dumps(radar_filters(), ensure_ascii=False)))
    db.execute("DELETE FROM meta WHERE k=?", (f"radar_off:{cid}",))
    db.commit()
    return True


SUBS_TERMS = ["movistar", "dazn", "euroleague", "disney", "skyshowtime", "hbo max", "prime video",
              "filmin", "netflix", "spotify", "youtube premium", "apple tv", "switch online", "eshop",
              "tarjeta regalo nintendo", "game pass", "playstation plus", "ps plus", "perplexity",
              "github", "revolut", "cashback", "suscripcion", "meses gratis", "mes gratis"]
SUBS_EXCLUDE = ["cuenta compartida", "perfil compartido", "compartir cuenta", "7 dias gratis",
                "prueba de 7 dias", "solo fibra"]


def subs_filters() -> dict:
    return {**DEFAULT_FILTERS, "keywords": SUBS_TERMS, "kw_chollo": True, "solo_chollo": True,
            "min_temp": 30, "exclude": SUBS_EXCLUDE}


def enable_subs(cid: int, force: bool = False) -> bool:
    if not force and db.execute("SELECT 1 FROM meta WHERE k=?", (f"subs_off:{cid}",)).fetchone():
        return False
    if db.execute("SELECT 1 FROM profiles WHERE chat_id=? AND name='suscripciones'", (cid,)).fetchone():
        return False
    db.execute("INSERT INTO profiles VALUES(?, 'suscripciones', ?)",
               (cid, json.dumps(subs_filters(), ensure_ascii=False)))
    db.execute("DELETE FROM meta WHERE k=?", (f"subs_off:{cid}",))
    db.commit()
    return True


async def cmd_suscripciones(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if ctx.args and norm(ctx.args[0]) in ("off", "no"):
        if get_user(cid)["profile"] == "suscripciones":
            db.execute("UPDATE users SET profile='general' WHERE chat_id=?", (cid,))
        db.execute("DELETE FROM profiles WHERE chat_id=? AND name='suscripciones'", (cid,))
        db.execute("INSERT OR REPLACE INTO meta VALUES(?, '1')", (f"subs_off:{cid}",))
        db.commit()
        return await reply(update, "🎟️ Perfil de suscripciones desactivado.")
    enable_subs(cid, force=True)
    await reply(update, "🎟️ <b>Suscripciones activado.</b>\n"
                "Te aviso desde 30° en Chollometro de: " + escape(", ".join(SUBS_TERMS)) +
                ".\nDescarto cuentas compartidas y pruebas de 7 días. Para tocarlo: "
                "<code>/perfil suscripciones</code> y luego /kw o /excluir. Para quitarlo: "
                "<code>/suscripciones off</code>.")


async def cmd_radar_amplio(update, ctx):
    """Crea/quita el perfil «radar»: busca categorías genéricas en todas las tiendas
    y solo avisa de descuentos fuertes."""
    cid = update.effective_chat.id
    ensure_user(cid)
    arg = norm(ctx.args[0]) if ctx.args else "on"
    if arg in ("off", "no"):
        if get_user(cid)["profile"] == "radar":
            db.execute("UPDATE users SET profile='general' WHERE chat_id=?", (cid,))
        db.execute("DELETE FROM profiles WHERE chat_id=? AND name='radar'", (cid,))
        db.execute("INSERT OR REPLACE INTO meta VALUES(?, '1')", (f"radar_off:{cid}",))
        db.commit()
        return await reply(update, "📡 Radar amplio desactivado.")
    enable_radar(cid, force=True)
    await reply(update, "📡 <b>Radar amplio activado.</b>\n"
                "Cada 30 min busco en las 6 tiendas: " + escape(", ".join(RADAR_TERMS)) +
                ".\nSolo te aviso con descuentos de <b>-35%</b> o más (sin fundas ni cables). "
                "Para tocarlo: <code>/perfil radar</code> y luego /descuento, /kw o /excluir. "
                "Para quitarlo: <code>/radar_amplio off</code>.")


async def cmd_perfil(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if not ctx.args:
        return await reply(update, "Uso: <code>/perfil gaming</code>")
    name = norm(ctx.args[0])
    exists = db.execute("SELECT 1 FROM profiles WHERE chat_id=? AND name=?", (cid, name)).fetchone()
    if not exists:
        db.execute("INSERT INTO profiles VALUES(?,?,?)",
                   (cid, name, json.dumps(get_filters(cid), ensure_ascii=False)))
    db.execute("UPDATE users SET profile=? WHERE chat_id=?", (name, cid))
    db.commit()
    msg = "Perfil creado (copia del anterior). Ahora editas este." if not exists else "Ahora editas este perfil."
    await reply(update, f"{msg}\n\n{filters_text(cid)}")


async def cmd_perfiles(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    active = get_user(cid)["profile"]
    names = [r["name"] for r in db.execute("SELECT name FROM profiles WHERE chat_id=? ORDER BY name", (cid,))]
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(("▶️ " if n == active else "") + n,
                                                     callback_data=f"prof:{n}")] for n in names])
    await reply(update, "Tus perfiles (todos avisan a la vez). Toca uno para editarlo:", reply_markup=kb)


async def cmd_borrar_perfil(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if not ctx.args:
        return await reply(update, "Uso: <code>/borrar_perfil gaming</code>")
    name = norm(ctx.args[0])
    if name == get_user(cid)["profile"]:
        return await reply(update, "No puedes borrar el perfil que estás editando. Cambia antes con /perfil.")
    db.execute("DELETE FROM profiles WHERE chat_id=? AND name=?", (cid, name))
    db.commit()
    await reply(update, f"Perfil <b>{escape(name)}</b> borrado.")


async def cmd_pausa(update, ctx):
    ensure_user(update.effective_chat.id)
    db.execute("UPDATE users SET paused=1 WHERE chat_id=?", (update.effective_chat.id,))
    db.commit()
    await reply(update, "⏸ Alertas pausadas. /reanudar para volver.")


async def cmd_reanudar(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    db.execute("UPDATE users SET paused=0 WHERE chat_id=?", (cid,))
    db.commit()
    mark_sent(cid, [d.id for d in recent_deals()])  # no soltar todo lo acumulado
    await reply(update, "▶️ Alertas activas.")


async def cmd_silencio(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if ctx.args and ctx.args[0].lower() == "off":
        db.execute("UPDATE users SET quiet_from=NULL, quiet_to=NULL WHERE chat_id=?", (cid,))
    elif len(ctx.args) == 2 and all(a.isdigit() and 0 <= int(a) <= 23 for a in ctx.args):
        db.execute("UPDATE users SET quiet_from=?, quiet_to=? WHERE chat_id=?",
                   (int(ctx.args[0]), int(ctx.args[1]), cid))
    else:
        return await reply(update, "Uso: <code>/silencio 0 8</code> · <code>/silencio off</code>")
    db.commit()
    await reply(update, filters_text(cid))


async def cmd_descuento(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    if not ctx.args or not ctx.args[0].rstrip("%").isdigit():
        return await reply(update, "Uso: <code>/descuento 30</code>")
    f = get_filters(cid)
    f["min_disc"] = max(0, min(95, int(ctx.args[0].rstrip("%"))))
    save_filters(cid, f)
    await reply(update, f"🏷 Te aviso de tiendas a partir de <b>-{f['min_disc']}%</b>.")


async def compare(update: Update, query: str):
    """Busca `query` en todas las tiendas activas y responde con las más baratas."""
    msg = await update.effective_message.reply_text(
        f"🔍 Buscando «{query}» en {len(ENABLED_STORES)} tiendas… (≈1 min)")
    found = await SCANNER.search_many(query, ENABLED_STORES, delay=(0.3, 0.8))
    found = [p for p in found if relevant(p, query)]
    seen = record_prices(found)
    if not found:
        return await msg.edit_text(f"No he encontrado «{query}» en las tiendas. "
                                   f"Prueba con menos palabras: <code>/comparar …</code>",
                                   parse_mode=ParseMode.HTML)
    found.sort(key=lambda p: p.price)
    lines = [f"<b>«{escape(query)}»</b> — de más barato a más caro\n"]
    for i, p in enumerate(found[:10]):
        s = seen[p.pid]
        flag = " 📉" if s.n and p.price < s.min_price else ""
        old = f" <s>{fmt_price(p.old_price)}</s>" if p.old_price else ""
        medal = "🥇 " if i == 0 else ""
        lines.append(f"{medal}<b>{fmt_price(p.price)}</b>{old} · {escape(p.store)}{flag}\n"
                     f"<a href=\"{escape(p.url)}\">{escape(p.title[:90])}</a>")
    stores_hit = sorted({p.store for p in found})
    lines.append(f"\n<i>Encontrado en: {escape(', '.join(stores_hit))}</i>")
    await msg.edit_text("\n".join(lines), parse_mode=ParseMode.HTML,
                        link_preview_options=LinkPreviewOptions(is_disabled=True))


async def cmd_comparar(update, ctx):
    ensure_user(update.effective_chat.id)
    q = " ".join(ctx.args).strip()
    if not q:
        return await reply(update, "Uso: <code>/comparar airpods pro 2</code>")
    await compare(update, q)


async def cmd_tiendas(update, ctx):
    lines = ["<b>Rastreo en tiendas</b>"]
    for k in STORES:
        st = "✅" if k in ENABLED_STORES else "⏸"
        h = SCANNER.health.get(k, "aún sin rastrear")
        lines.append(f"{st} {escape(STORES[k].name)} — {escape(h)}")
    lines.append("\nRadar amplio cada 30 min. Tus palabras clave: cada 30 min "
                 "(cada 15 min en Black Friday, del 27/11 al 30/11).")
    lines.append("🟢 <b>Modo Black Friday activo</b>" if bf_mode() else "Modo normal.")
    await reply(update, "\n".join(lines))


def bf_mode(now: datetime | None = None) -> bool:
    d = (now or datetime.now(TZ)).date()
    return BF_START <= d <= BF_END


def model_key(p: Product) -> str:
    """Mismo modelo aunque cambie color/talla/URL: códigos de modelo del título."""
    return norm(comparison_query(p.title)) or norm(p.title)[:40]


async def cross_check(p: Product) -> list[tuple[str, float]]:
    """Busca el mismo modelo en las otras tiendas (con caché de 12 h)."""
    q = comparison_query(p.title)
    if not q:
        return []
    row = db.execute("SELECT ts, data FROM cross_cache WHERE q=?", (norm(q),)).fetchone()
    if row and datetime.fromisoformat(row["ts"]) > datetime.now(TZ) - timedelta(hours=12):
        data = json.loads(row["data"])
    else:
        others = [k for k in ENABLED_STORES if norm(STORES[k].name) != norm(p.store)]
        found = [x for x in await SCANNER.search_many(q, others, delay=(0.8, 1.6)) if relevant(x, q)]
        best: dict[str, float] = {}
        for x in found:
            best[x.store] = min(best.get(x.store, x.price), x.price)
        data = sorted(best.items(), key=lambda t: t[1])
        db.execute("INSERT OR REPLACE INTO cross_cache VALUES(?,?,?)",
                   (norm(q), datetime.now(TZ).isoformat(), json.dumps(data)))
        db.commit()
    return [(st, x) for st, x in data] + [(p.store, p.price)]


async def send_group(bot, cid: int, kw: str, items: list, quiet: bool):
    """3+ ofertas de la misma búsqueda en un rastreo → un solo mensaje."""
    items = items[:9]
    if quiet:
        for _, p, v, _names in items:
            hold(cid, v.disc, p.title, fmt_price(p.price), p.store, p.url, p.image, f"-{v.disc}%", "tienda")
        return
    cards = [visual.Card(title=p.title, price=fmt_price(p.price), store=p.store,
                         badge=f"-{v.disc}%" + ("" if v.kind not in ("sin_historial",) else "*"),
                         badge_color=visual.DEAL, old_price=fmt_price(p.old_price) if p.old_price else "",
                         image=p.image) for _, p, v, _n in items]
    img = await visual.render(cards, f"Radar · {kw}")
    lines = []
    for i, (_, p, v, _n) in enumerate(items, 1):
        tag = {"minimo": " 📉mín", "verificada": " ✅", "error": " 🚨"}.get(v.kind, " *" if v.kind == "sin_historial" else "")
        lines.append(f"{i}. <a href=\"{escape(p.url)}\">{escape(p.title[:50])}</a>\n"
                     f"    <b>{fmt_price(p.price)}</b> -{v.disc}% · {escape(p.store)}{tag}")
    cap = (f"📡 <b>Radar · {escape(kw)}</b> — {len(items)} bajadas\n\n" + "\n".join(lines) +
           "\n\n<i>* sin historial: descuento según la tienda</i>")
    while len(cap) > 1024 and lines:
        lines.pop()
        cap = (f"📡 <b>Radar · {escape(kw)}</b> — {len(items)} bajadas\n\n" + "\n".join(lines) +
               "\n\n<i>* sin historial · lista completa en la imagen</i>")
    await bot.send_photo(cid, photo=img, caption=cap, parse_mode=ParseMode.HTML)


async def send_product(bot, cid: int, p: Product, v: Verdict, names: list[str], quiet: bool):
    loud = v.kind == "error"
    if quiet and not loud:
        hold(cid, v.disc, p.title, fmt_price(p.price), p.store, p.url, p.image, f"-{v.disc}%", "tienda")
        return
    img = await product_image(p, v, names)
    await send_card(bot, cid, img, product_caption(p, v, names), product_keyboard(p), False, p.image or p.url)


async def store_poll(ctx: ContextTypes.DEFAULT_TYPE):
    tick = ctx.bot_data.get("store_tick", 0)
    ctx.bot_data["store_tick"] = tick + 1
    full = tick % 2 == 0                  # cada 30 min: todo; en medio solo en Black Friday
    if not full and not bf_mode():
        return
    users = db.execute("SELECT * FROM users WHERE paused=0").fetchall()
    profs = {u["chat_id"]: all_profiles(u["chat_id"]) for u in users}
    kw_profiles: dict[str, set] = {}
    for ps in profs.values():
        for name, f in ps:
            if f.get("solo_chollo"):
                continue
            if not full and name == "radar":   # el radar amplio sigue cada 30 min
                continue
            for k in f["keywords"]:
                kw_profiles.setdefault(k, set()).add(name)
    keywords = list(kw_profiles)[:MAX_QUERIES]
    if not keywords:
        return
    found_by_kw = {}
    for kw in keywords:
        found = [p for p in await SCANNER.search_many(kw, ENABLED_STORES) if relevant(p, kw)]
        record_prices(found)
        found_by_kw[kw] = found

    crosses_left = CROSS_PER_CYCLE
    for u in users:
        cid = u["chat_id"]
        quiet = in_quiet(u)
        groups: dict[str, dict] = {}           # kw -> model_key -> (disc, p, v, names)
        for kw, found in found_by_kw.items():
            for name, f in profs[cid]:
                if kw not in f["keywords"] or f.get("solo_chollo"):
                    continue
                for p in found:
                    if f["stores"] and not any(norm(x) in norm(p.store) for x in f["stores"]):
                        continue
                    if any(norm(h) == norm(p.store) for h in f.get("hidden_stores", [])):
                        continue
                    if f["min_price"] is not None and p.price < f["min_price"]:
                        continue
                    if f["max_price"] is not None and p.price > f["max_price"]:
                        continue
                    if any(norm(x) in norm(p.title) for x in f["exclude"]):
                        continue
                    if max(p.discount, 0) < f["min_disc"] and len(prev_readings(p.pid)) < 2:
                        continue              # sin historial y la tienda ni siquiera anuncia rebaja
                    v = analyze(p)
                    if v.kind in ("inflada", "caro"):
                        continue
                    if v.kind != "error" and v.disc < f["min_disc"]:
                        continue
                    k = model_key(p)
                    g = groups.setdefault(kw, {})
                    if k in g and g[k][1].price <= p.price:
                        g[k][3].append(name)
                        continue
                    g[k] = (v.disc, p, v, [name])

        budget = STORE_MSG_BUDGET
        order = sorted(groups.items(), key=lambda kv: -max(x[0] for x in kv[1].values()))
        for kw, g in order:
            fresh = []
            for disc, p, v, names in g.values():
                last = db.execute("SELECT price, ts FROM model_sent WHERE chat_id=? AND k=?",
                                  (cid, model_key(p))).fetchone()
                if last and p.price >= last["price"] * 0.97 and \
                        datetime.fromisoformat(last["ts"]) > datetime.now(TZ) - timedelta(hours=48):
                    continue                    # ya avisado hace poco y no ha bajado más
                fresh.append((disc, p, v, sorted(set(names))))
            if not fresh:
                continue
            fresh.sort(key=lambda x: x[0], reverse=True)
            # sin historial: cruzar con otras tiendas los candidatos más fuertes antes de decir COMPRA
            for i, (disc, p, v, names) in enumerate(fresh[:2]):
                if v.kind == "sin_historial" and crosses_left > 0:
                    crosses_left -= 1
                    try:
                        cross = await cross_check(p)
                        nv = analyze(p, cross)
                        fresh[i] = (nv.disc, p, nv, names)
                    except Exception as e:
                        log.warning("Cruce de %s falló: %s", p.title[:40], e)
            fresh = [x for x in fresh if x[2].kind not in ("inflada", "caro")]
            errors = [x for x in fresh if x[2].kind == "error"]
            rest = [x for x in fresh if x[2].kind != "error"]
            try:
                for disc, p, v, names in errors:            # siempre, con sonido, sin agrupar
                    await send_product(ctx.bot, cid, p, v, names, quiet)
                if len(rest) >= 3 and budget > 0:
                    await send_group(ctx.bot, cid, kw, rest, quiet)
                    budget -= 1
                else:
                    for disc, p, v, names in rest:
                        if budget <= 0:
                            break
                        await send_product(ctx.bot, cid, p, v, names, quiet)
                        budget -= 1
                for disc, p, v, names in fresh:
                    db.execute("INSERT OR REPLACE INTO model_sent VALUES(?,?,?,?)",
                               (cid, model_key(p), p.price, datetime.now(TZ).isoformat()))
                    db.execute("INSERT OR REPLACE INTO store_sent VALUES(?,?,?)", (cid, p.pid, p.price))
                db.commit()
            except Exception as e:
                log.warning("Envío tienda a %s falló: %s", cid, e)
    log.info("Rastreo tiendas (%s%s): %d búsquedas · %s", "completo" if full else "rápido",
             " · BLACK FRIDAY" if bf_mode() else "", len(keywords), SCANNER.health)


URL_RE = re.compile(r"https?://[^\s<>]+")


async def check_url(update: Update, url: str):
    msg = await update.effective_message.reply_text(
        f"🔎 Analizando {store_from_url(url)}: leo el precio y lo busco en las demás tiendas (≈1 min)…")
    p = await read_product(SCANNER, url)
    if not p:
        return await msg.edit_text("No he podido leer el precio de ese enlace (puede que la tienda me "
                                   "bloquee o que no sea una ficha de producto).")
    record_prices([p])
    try:
        cross = await cross_check(p)
    except Exception:
        cross = [(p.store, p.price)]
    v = analyze(p, cross)
    veredicto = {
        "error": "🟢 <b>Cómpralo ya</b>: precio anormalmente bajo.",
        "minimo": "🟢 <b>Buen momento</b>: es el mínimo desde que lo sigo.",
        "verificada": "🟢 <b>Buen precio</b>: es la tienda más barata ahora mismo.",
        "real": "🟡 <b>Rebaja real</b>, pero no es su mínimo. Si no tienes prisa, espera.",
        "inflada": "🔴 <b>No</b>: el descuento está inflado respecto a su precio habitual.",
        "caro": "🔴 <b>No aquí</b>: está más barato en otra tienda.",
        "sin_historial": "🟡 <b>Sin historial</b> todavía: lo sigo desde ahora y te sirve la comparación.",
    }[v.kind]
    img = await product_image(p, v)
    cap = veredicto + "\n\n" + product_caption(p, v, [])
    await msg.delete()
    await send_card(update.get_bot(), update.effective_chat.id, img, cap, product_keyboard(p),
                    fallback_preview=p.url)


async def cmd_check(update, ctx):
    ensure_user(update.effective_chat.id)
    m = URL_RE.search(" ".join(ctx.args))
    if not m:
        return await reply(update, "Uso: <code>/check https://www.amazon.es/dp/...</code> "
                                   "(o pégame el enlace sin más)")
    await check_url(update, m.group(0))


async def on_text(update, ctx):
    text = update.effective_message.text or ""
    m = URL_RE.search(text)
    if m:
        ensure_user(update.effective_chat.id)
        await check_url(update, m.group(0))


async def cmd_mostrar_tiendas(update, ctx):
    cid = update.effective_chat.id
    ensure_user(cid)
    f = get_filters(cid)
    f["hidden_stores"] = []
    save_filters(cid, f)
    await reply(update, filters_text(cid))


async def guard(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Si hay ALLOWED_CHAT_IDS, ignora a cualquiera que no esté en la lista."""
    if update.effective_chat and not allowed(update):
        if update.effective_message and update.effective_message.text == "/start":
            await reply(update, f"Bot privado. Tu chat_id es <code>{update.effective_chat.id}</code>.")
        raise ApplicationHandlerStop


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    cid = q.message.chat.id
    ensure_user(cid)
    kind, _, val = q.data.partition(":")

    if kind == "cat":
        f = get_filters(cid)
        if val == "done":
            await q.answer("Guardado")
            return await q.edit_message_text(filters_text(cid), parse_mode=ParseMode.HTML)
        if val == "clear":
            f["cats"] = []
        else:
            c = CATEGORIES[int(val)]
            f["cats"] = ([x for x in f["cats"] if norm(x) != norm(c)]
                         if any(norm(x) == norm(c) for x in f["cats"]) else f["cats"] + [c])
        save_filters(cid, f)
        await q.answer()
        return await q.edit_message_reply_markup(cats_keyboard(f))

    if kind == "prof":
        db.execute("UPDATE users SET profile=? WHERE chat_id=?", (val, cid))
        db.commit()
        await q.answer(f"Perfil {val}")
        return await q.edit_message_text(filters_text(cid), parse_mode=ParseMode.HTML)

    if kind == "cmp":
        row = db.execute("SELECT title FROM titles WHERE k=?", (val,)).fetchone()
        if not row:
            return await q.answer("No encuentro ese producto, usa /comparar")
        await q.answer("Buscando en las tiendas…")
        return await compare(update, comparison_query(row["title"]))

    if kind == "hide" and val:
        f = get_filters(cid)
        f.setdefault("hidden_stores", [])
        if val not in f["hidden_stores"]:
            f["hidden_stores"].append(val)
        save_filters(cid, f)
        return await q.answer(f"{val} oculta en el perfil actual")


# ───────────────────────── sondeo periódico ─────────────────────────

async def fetch_all() -> list[Deal]:
    found: dict[str, Deal] = {}
    async with httpx.AsyncClient(headers=HEADERS, timeout=20, follow_redirects=True) as client:
        for name, url in FEEDS.items():
            try:
                r = await client.get(url)
                r.raise_for_status()
                text = r.text
                m = re.search(r"http-equiv=\"refresh\"[^>]*url='([^']+)'", text)
                if m:                                   # redirección por <meta refresh>
                    log.warning("Feed %s redirige a %s", name, m.group(1))
                    r = await client.get(m.group(1))
                    text = r.text
                for d in parse_feed(text):
                    if d.id not in found or d.temp > found[d.id].temp:
                        found[d.id] = d
            except Exception as e:
                log.warning("Feed %s falló: %s", name, e)
    return list(found.values())


def in_quiet(u: sqlite3.Row) -> bool:
    a, b = u["quiet_from"], u["quiet_to"]
    if a is None or b is None:
        return False
    h = datetime.now(TZ).hour
    return a <= h < b if a < b else (h >= a or h < b)


def passes(d: Deal, f: dict) -> bool:
    hidden = f.get("hidden_stores", [])
    return matches(d, f) and not any(norm(h) == norm(d.merchant) for h in hidden)


# ── entrega: de noche se guarda para el resumen de la mañana (salvo errores de precio) ──

def hold(cid: int, score: float, title: str, price: str, store: str, link: str, image: str,
         badge: str, kind: str):
    db.execute("INSERT INTO pending VALUES(?,?,?,?,?,?,?,?,?,?)",
               (cid, datetime.now(TZ).isoformat(), score, title, price, store, link, image, badge, kind))
    db.commit()


async def resumen_job(ctx: ContextTypes.DEFAULT_TYPE):
    for u in db.execute("SELECT chat_id FROM users").fetchall():
        cid = u["chat_id"]
        rows = db.execute("SELECT * FROM pending WHERE chat_id=? ORDER BY score DESC", (cid,)).fetchall()
        if not rows:
            continue
        top = rows[:12]
        cards = [visual.Card(title=r["title"], price=r["price"], store=r["store"], badge=r["badge"],
                             badge_color=visual.DEAL if r["kind"] == "tienda" else visual.HOT,
                             image=r["image"]) for r in top]
        try:
            img = await visual.render(cards, "Mientras dormías")
            links = "\n".join(f"{i}. <a href=\"{escape(r['link'])}\">{escape(r['title'][:55])}</a> · <b>{escape(r['price'])}</b>"
                              for i, r in enumerate(top, 1))
            more = f"\n\n<i>+{len(rows) - len(top)} más esta noche.</i>" if len(rows) > len(top) else ""
            await ctx.bot.send_photo(cid, photo=img, parse_mode=ParseMode.HTML,
                                     caption=(f"☀️ <b>Resumen de la noche</b> · {len(rows)} ofertas\n\n" + links + more)[:1024])
            db.execute("DELETE FROM pending WHERE chat_id=?", (cid,))
            db.commit()
        except Exception as e:
            log.warning("Resumen a %s falló: %s", cid, e)


async def poll(ctx: ContextTypes.DEFAULT_TYPE):
    deals = await fetch_all()
    if not deals:
        return
    upsert_deals(deals)
    deals.sort(key=lambda d: d.temp, reverse=True)
    users = db.execute("SELECT * FROM users WHERE paused=0").fetchall()
    # v3: al cambiar de feed no te mando de golpe todo lo que ya estaba publicado
    if not db.execute("SELECT 1 FROM meta WHERE k='v3_feeds'").fetchone():
        for u in users:
            mark_sent(u["chat_id"], [d.id for d in deals])
        db.execute("INSERT INTO meta VALUES('v3_feeds','1')")
        db.commit()
        log.info("Feeds nuevos: %d ofertas existentes marcadas como vistas", len(deals))
        return
    async with httpx.AsyncClient(headers=extras.UA, timeout=15, follow_redirects=True) as web:
        details: dict[str, dict] = {}
        for u in users:
            cid = u["chat_id"]
            profs = all_profiles(cid)
            new = []
            for d in deals:
                if was_sent(cid, d.id):
                    continue
                hit = [name for name, f in profs if passes(d, f)]
                if hit:
                    new.append((d, hit))
                if len(new) >= MAX_PER_POLL:
                    break
            quiet = in_quiet(u)
            for d, hit in new:
                try:
                    if quiet:
                        hold(cid, d.temp, d.title, fmt_price(d.price), d.merchant or "", d.link,
                             d.image, f"{d.temp}°", "chollo")
                        mark_sent(cid, [d.id])
                        continue
                    if d.id not in details:
                        ex = await extras.deal_details(d.link, web)
                        if extras.RECOPILACION_RE.search(d.title):
                            ex["pick"] = await extras.groq_pick(d.title, ex.get("text", ""))
                        details[d.id] = ex
                    ex = details[d.id]
                    img = await deal_image(d, hit, ex)
                    await send_card(ctx.bot, cid, img, deal_caption(d, hit, ex), deal_keyboard(d),
                                    False, d.image or d.link)
                    mark_sent(cid, [d.id])
                except Exception as e:
                    log.warning("Envío a %s falló: %s", cid, e)
    log.info("Sondeo: %d ofertas en feeds", len(deals))


async def send_escaparate(bot, cid: int, n: int = 9, everything: bool = False):
    profs = all_profiles(cid)
    pool = [d for d in recent_deals(24) if d.price is not None and
            (everything or any(passes(d, f) for _, f in profs))][:n]
    if not pool:
        return False
    cards = [visual.Card(title=d.title, price=fmt_price(d.price), store=d.merchant or "",
                         badge=f"{d.temp}°", badge_color=visual.HOT, image=d.image) for d in pool]
    img = await visual.render(cards, "Lo mejor de las últimas 24 h")
    links = "\n".join(f"{i}. <a href=\"{escape(d.link)}\">{escape(d.title[:60])}</a> · <b>{fmt_price(d.price)}</b>"
                      for i, d in enumerate(pool, 1))
    await bot.send_photo(cid, photo=img, caption=("🛍️ <b>Escaparate</b>\n\n" + links)[:1024],
                         parse_mode=ParseMode.HTML)
    return True


async def escaparate_job(ctx: ContextTypes.DEFAULT_TYPE):
    for u in db.execute("SELECT chat_id FROM users WHERE paused=0").fetchall():
        try:
            await send_escaparate(ctx.bot, u["chat_id"])
        except Exception as e:
            log.warning("Escaparate a %s falló: %s", u["chat_id"], e)


async def post_init(app: Application):
    for r in db.execute("SELECT chat_id FROM users").fetchall():
        if enable_radar(r["chat_id"]):
            log.info("Radar amplio activado por defecto para %s", r["chat_id"])
        if enable_subs(r["chat_id"]):
            log.info("Suscripciones activado por defecto para %s", r["chat_id"])
    await app.bot.set_my_commands([
        BotCommand("top", "Mejores ofertas ahora con tus filtros"),
        BotCommand("escaparate", "Imagen con lo mejor de 24 h"),
        BotCommand("check", "¿Merece la pena? Pega un enlace de producto"),
        BotCommand("radar_amplio", "Ofertas fuertes de todas las tiendas sin palabras clave"),
        BotCommand("suscripciones", "Promos de streaming, deporte, gaming y apps"),
        BotCommand("kw_chollometro", "Palabras clave también en Chollometro"),
        BotCommand("filtros", "Ver filtros activos"),
        BotCommand("temp", "Temperatura mínima"),
        BotCommand("precio", "Rango de precio"),
        BotCommand("cat", "Elegir categorías"),
        BotCommand("comparar", "Buscar un producto en todas las tiendas"),
        BotCommand("kw", "Palabras clave (lo que se rastrea en tiendas)"),
        BotCommand("descuento", "Descuento mínimo en tiendas"),
        BotCommand("tiendas", "Estado del rastreo en tiendas"),
        BotCommand("tienda", "Filtrar tiendas"),
        BotCommand("excluir", "Palabras a descartar"),
        BotCommand("perfil", "Cambiar/crear perfil"),
        BotCommand("perfiles", "Lista de perfiles"),
        BotCommand("pausa", "Pausar alertas"),
        BotCommand("reanudar", "Reanudar alertas"),
        BotCommand("silencio", "Horas sin sonido"),
        BotCommand("ayuda", "Ayuda"),
    ])


async def post_shutdown(app: Application):
    await SCANNER.close()


def main():
    if not extras.acquire_single_instance():
        log.error("Ya hay otro CholloBot en marcha en este PC: salgo para no chocar con Telegram.")
        return
    app = (Application.builder().token(TOKEN).post_init(post_init).post_shutdown(post_shutdown)
           .concurrent_updates(True).build())
    handlers = {
        "start": cmd_start, "ayuda": cmd_help, "help": cmd_help, "filtros": cmd_filtros,
        "temp": cmd_temp, "precio": cmd_precio, "tienda": cmd_tienda, "kw": cmd_kw,
        "excluir": cmd_excluir, "cat": cmd_cat, "top": cmd_top, "perfil": cmd_perfil,
        "perfiles": cmd_perfiles, "borrar_perfil": cmd_borrar_perfil, "pausa": cmd_pausa,
        "reanudar": cmd_reanudar, "silencio": cmd_silencio,
        "mostrar_tiendas": cmd_mostrar_tiendas, "descuento": cmd_descuento,
        "comparar": cmd_comparar, "tiendas": cmd_tiendas,
        "escaparate": cmd_escaparate, "kw_chollometro": cmd_kw_chollo,
        "radar_amplio": cmd_radar_amplio, "suscripciones": cmd_suscripciones, "check": cmd_check,
    }
    app.add_handler(TypeHandler(Update, guard), group=-1)
    for name, fn in handlers.items():
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.job_queue.run_repeating(poll, interval=POLL_SECONDS, first=5)
    app.job_queue.run_repeating(store_poll, interval=STORE_TICK, first=60)
    from datetime import time as dtime
    rh, rm = (int(x) for x in RESUMEN_HORA.split(":"))
    app.job_queue.run_daily(resumen_job, time=dtime(rh, rm, tzinfo=TZ))
    for h in ESCAPARATE_HORAS:
        app.job_queue.run_daily(escaparate_job, time=dtime(h, 0, tzinfo=TZ))
    log.info("CholloBot arrancado (Chollometro cada %ds, tiendas cada 30 min%s: %s · Groq %s)",
             POLL_SECONDS, " / 15 min en Black Friday", ", ".join(ENABLED_STORES),
             "activo" if extras.GROQ_KEY else "sin clave")
    app.run_polling()


if __name__ == "__main__":
    main()
