"""
Motor Black Friday 24/7 para CholloBot (--once / --dry-run y reutilizable en modo interactivo).

- Fuentes configurables en config.json (aisladas en try/except):
  1) Chollometro RSS (subiendo / nuevos)
  2) Hilos en directo de Chollometro ("Black Friday en DIRECTO") con curl_cffi -> requests
  3) Canales públicos de Telegram (https://t.me/s/<canal>) con BeautifulSoup
- Vigilancia de salud (aviso único tras 3 fallos seguidos hasta recuperación)
- Perfiles: vip, ropa (pantalones hombre), suscripciones, electronica, viajes + filtro misterio
- Deduplicación canónica (acortadores -> ASIN/AliExpress + precio; respaldo por similitud de título)
- Botones inline (Ver oferta + Keepa; sin callbacks en modo --once) y silencio nocturno Europe/Madrid
- Persistencia centralizada en data/ (estado_vistos.json, historico.json, salud_fuentes.json) con poda > 14 días
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = BASE_DIR / "config.json"

NS = {"pepper": "http://www.pepper.com/rss", "media": "http://search.yahoo.com/mrss/"}
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}

log = logging.getLogger("chollobot.bf")

GLOBAL_EXCLUDE = (
    "cuenta compartida", "perfil compartido", "compartir cuenta", "cuentas compartidas",
)
MYSTERY_RE = re.compile(
    r"adivinas?\s+qu[eé]\s+es|producto\s+sorpresa|chollo\s+misterio|oferta\s+misterio", re.I
)
PRICE_RE = re.compile(r"(?:€\s*)?(\d{1,4}(?:[.,]\d{1,2})?)\s*€|€\s*(\d{1,4}(?:[.,]\d{1,2})?)")
DISC_RE = re.compile(
    r"(?:-\s*(\d{1,2})\s*%|(\d{1,2})\s*%\s*(?:dto|descuento|menos|off|rebaja)|baj[ao]\s+un\s+(\d{1,2})\s*%)",
    re.I,
)
ASIN_RE = re.compile(
    r"(?:amazon\.[a-z.]+/(?:[^?\s]*/)?(?:dp|gp/product|gp/aw/d|exec/obidos/asin)/|keepa\.com/#!product/\d+-)([A-Z0-9]{10})(?:[/?#&]|$)",
    re.I,
)
ALI_RE = re.compile(r"aliexpress\.[^/\s]+/item/(\d+)\.html", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"'()]+")
MIN_HIST_RE = re.compile(r"m[ií]nimo\s+hist[oó]rico|precio\s+m[ií]nimo|error\s+de\s+precio|chollazo", re.I)


@dataclass
class Offer:
    id: str
    title: str
    url: str
    source: str
    price: float | None = None
    discount: int = 0
    temp: int = 0
    merchant: str = ""
    category: str = ""
    text: str = ""
    final_url: str = ""
    asin: str = ""
    canonical_id: str = ""
    profile: str = ""
    reasons: list[str] = field(default_factory=list)


# ───────────────────────── utilidades y persistencia ─────────────────────────

def norm(text: str) -> str:
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", s).strip()


def has_term(text_norm: str, term: str) -> bool:
    t = norm(term)
    if not t:
        return False
    if re.fullmatch(r"[a-z0-9]{1,5}", t):
        return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text_norm) is not None
    return t in text_norm


def parse_price_from_text(text: str) -> float | None:
    if not text:
        return None
    if re.search(r"\bgratis\b", text, re.I):
        return 0.0
    m = PRICE_RE.search(text)
    if not m:
        return None
    raw = (m.group(1) or m.group(2) or "").strip()
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        val = float(raw)
        return val if 0 <= val < 50000 else None
    except ValueError:
        return None


def parse_discount_from_text(text: str) -> int:
    if not text:
        return 0
    best = 0
    for m in DISC_RE.finditer(text):
        for g in m.groups():
            if g and g.isdigit():
                v = int(g)
                if 1 <= v <= 99:
                    best = max(best, v)
    return best


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def prune_old_entries(mapping: dict[str, Any], max_days: int = 14, now: datetime | None = None) -> dict[str, Any]:
    cutoff = (now or datetime.now(ZoneInfo("UTC"))) - timedelta(days=max_days)
    out: dict[str, Any] = {}
    for k, v in mapping.items():
        ts_str = v.get("ts") if isinstance(v, dict) else (v if isinstance(v, str) else None)
        if not ts_str:
            out[k] = v
            continue
        try:
            dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo("UTC"))
            if dt >= cutoff:
                out[k] = v
        except ValueError:
            out[k] = v
    return out


# ───────────────────────── HTTP y acortadores ─────────────────────────

def fetch_html(url: str, timeout: float = 15.0, use_cffi: bool = True) -> str:
    if use_cffi and cffi_requests is not None:
        try:
            r = cffi_requests.get(url, impersonate="chrome", timeout=timeout, headers=BROWSER_HEADERS)
            r.raise_for_status()
            return r.text
        except Exception as e:
            log.debug("curl_cffi falló en %s (%s), fallback a requests", url, e)
    r = requests.get(url, headers=BROWSER_HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.text


def is_shortener(url: str, shorteners: list[str] | None = None) -> bool:
    if not url:
        return False
    low = url.lower()
    hosts = shorteners or [
        "amzn.to", "amzlink.to", "btz.es", "chz.to", "bit.ly", "t.co",
        "tinyurl.com", "cutt.ly", "s.click.aliexpress.com", "a.aliexpress.com",
        "chollometro.com/visit",
    ]
    return any(h in low for h in hosts)


def resolve_url(url: str, timeout: float = 4.0, shorteners: list[str] | None = None) -> str:
    if not url or not is_shortener(url, shorteners):
        return url
    try:
        r = requests.head(url, headers=BROWSER_HEADERS, allow_redirects=True, timeout=timeout)
        if r.url and r.url != url and not is_shortener(r.url, shorteners):
            return r.url
        r2 = requests.get(url, headers=BROWSER_HEADERS, allow_redirects=True, timeout=timeout, stream=True)
        final = r2.url or url
        r2.close()
        return final
    except Exception:
        return url


def extract_canonical_id(url: str) -> tuple[str, str]:
    """Devuelve (asin, canonical_id) donde canonical_id es 'asin:<ASIN>' o 'ali:<ID>' o ''."""
    if not url:
        return "", ""
    m = ASIN_RE.search(url)
    if m:
        asin = m.group(1).upper()
        return asin, f"asin:{asin}"
    m_ali = ALI_RE.search(url)
    if m_ali:
        return "", f"ali:{m_ali.group(1)}"
    return "", ""


def enrich_offer_url(offer: Offer, timeout: float = 4.0, shorteners: list[str] | None = None) -> Offer:
    final = resolve_url(offer.url, timeout=timeout, shorteners=shorteners)
    offer.final_url = final
    asin, cid = extract_canonical_id(final)
    if not cid:
        asin, cid = extract_canonical_id(offer.url)
    offer.asin = asin
    offer.canonical_id = cid
    if asin and not offer.merchant:
        offer.merchant = "Amazon"
    elif cid.startswith("ali:") and not offer.merchant:
        offer.merchant = "AliExpress"
    return offer


# ───────────────────────── fuentes de rastreo ─────────────────────────

def parse_chollometro_rss(xml_text: str, source_name: str = "chollometro_rss") -> list[Offer]:
    offers: list[Offer] = []
    root = ET.fromstring(xml_text)
    for item in root.iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        m = re.match(r"^\s*(-?\d+)\s*°\s*-\s*(.*)$", raw_title, re.S)
        temp, title = (int(m.group(1)), m.group(2).strip()) if m else (0, raw_title)
        link = (item.findtext("link") or "").strip()
        desc = BeautifulSoup(item.findtext("description") or "", "html.parser").get_text(" ", strip=True)
        merchant_el = item.find("pepper:merchant", NS)
        merchant = (merchant_el.get("name") if merchant_el is not None else "") or ""
        price = parse_price_from_text(merchant_el.get("price") if merchant_el is not None else "")
        if price is None:
            price = parse_price_from_text(title) or parse_price_from_text(desc[:250])
        disc = parse_discount_from_text(f"{title} {desc[:300]}")
        did_m = re.search(r"-(\d+)/?$", link)
        oid = f"cm:{did_m.group(1)}" if did_m else f"cm:{hashlib.sha1(link.encode()).hexdigest()[:12]}"
        offers.append(Offer(
            id=oid,
            title=title,
            url=link,
            source=source_name,
            price=price,
            discount=disc,
            temp=temp,
            merchant=merchant,
            category=(item.findtext("category") or "").strip(),
            text=desc[:800],
        ))
    return offers


def parse_directo_html(html_text: str, page_url: str, seen_hashes: dict[str, Any]) -> tuple[list[Offer], list[str]]:
    soup = BeautifulSoup(html_text, "html.parser")
    blocks = soup.select("article, .commentList-item, .threadUpdate, .userHtml li, .userHtml p")
    if not blocks:
        blocks = soup.find_all(["li", "p"])

    offers: list[Offer] = []
    new_hashes: list[str] = []
    for blk in blocks:
        txt = re.sub(r"\s+", " ", blk.get_text(" ", strip=True)).strip()
        if len(txt) < 20:
            continue
        a = blk.find("a", href=True)
        href = a["href"].strip() if a else page_url
        if href.startswith("/"):
            parsed = urlparse(page_url)
            href = f"{parsed.scheme}://{parsed.netloc}{href}"
        price = parse_price_from_text(txt)
        disc = parse_discount_from_text(txt)
        if price is None and disc == 0 and a is None:
            continue
        h = hashlib.sha256(f"{norm(txt[:220])}|{href}".encode("utf-8")).hexdigest()[:16]
        if h in seen_hashes:
            continue
        new_hashes.append(h)
        offers.append(Offer(
            id=f"directo:{h}",
            title=txt[:180],
            url=href,
            source=f"directo:{page_url}",
            price=price,
            discount=disc,
            text=txt[:600],
        ))
    return offers, new_hashes


def parse_telegram_html(html_text: str, channel: str) -> list[Offer]:
    soup = BeautifulSoup(html_text, "html.parser")
    wraps = soup.select(".tgme_widget_message_wrap")
    if not wraps:
        return []  # canal sin vista previa pública: saltar sin error

    offers: list[Offer] = []
    for wrap in wraps:
        msg = wrap.select_one(".tgme_widget_message")
        if not msg:
            continue
        for reply in msg.select(".tgme_widget_message_reply"):
            reply.decompose()
        text_el = msg.select_one(".tgme_widget_message_text")
        if not text_el:
            continue
        txt = re.sub(r"\s+", " ", text_el.get_text(" ", strip=True)).strip()
        if len(txt) < 12:
            continue

        links: list[str] = []
        for a in msg.select("a[href]"):
            href = (a.get("href") or "").strip()
            if (
                href.startswith("http")
                and "t.me/" not in href.lower()
                and not re.search(r"\.(?:jpg|jpeg|png|webp|gif)(?:\?|$)", href, re.I)
            ):
                links.append(href)
        if not links:
            links = [
                u for u in URL_RE.findall(txt)
                if "t.me/" not in u.lower() and not re.search(r"\.(?:jpg|jpeg|png|webp|gif)(?:\?|$)", u, re.I)
            ]
        post_id = msg.get("data-post") or f"{channel}/{hashlib.sha1(txt.encode()).hexdigest()[:10]}"
        url = links[0] if links else f"https://t.me/{post_id}"

        lines = [ln.strip() for ln in text_el.get_text("\n").splitlines() if len(re.findall(r"[A-Za-z0-9ÁÉÍÓÚÑáéíóúñ]", ln)) >= 4]
        title = lines[0][:180] if lines else txt[:180]
        offers.append(Offer(
            id=f"tg:{post_id}",
            title=title,
            url=url,
            source=f"tg:{channel}",
            price=parse_price_from_text(txt),
            discount=parse_discount_from_text(txt),
            text=txt[:900],
        ))
    return offers


# ───────────────────────── salud de fuentes ─────────────────────────

def update_source_health(
    health: dict[str, Any], source_id: str, ok: bool, error: str = "", threshold: int = 3,
    now: datetime | None = None,
) -> tuple[bool, str]:
    ts = (now or datetime.now(ZoneInfo("UTC"))).isoformat(timespec="seconds")
    entry = health.setdefault(source_id, {"fails": 0, "alerted": False, "last_ok": "", "last_error": ""})
    if ok:
        entry["fails"] = 0
        entry["alerted"] = False
        entry["last_ok"] = ts
        entry["last_error"] = ""
        return False, ""
    entry["fails"] = int(entry.get("fails", 0)) + 1
    entry["last_error"] = error[:200]
    if entry["fails"] >= threshold and not entry.get("alerted"):
        entry["alerted"] = True
        msg = (
            f"⚠️ <b>Salud de fuentes · CholloBot</b>\n"
            f"La fuente <code>{escape(source_id)}</code> lleva <b>{entry['fails']} fallos seguidos</b>.\n"
            f"Último error: <code>{escape(entry['last_error'])}</code>\n"
            f"<i>No repetiré este aviso hasta que se recupere.</i>"
        )
        return True, msg
    return False, ""


# ───────────────────────── filtrado y perfiles ─────────────────────────

def _is_audio_blacklisted(text_norm: str, audio_blacklist: list[str]) -> bool:
    cleaned = re.sub(r"semi[\s\-]?in[\s\-]?ear", " ", text_norm)
    return any(has_term(cleaned, bad) for bad in audio_blacklist)


def classify_offer(offer: Offer, config: dict[str, Any], historico: dict[str, Any] | None = None) -> tuple[str | None, list[str]]:
    full = f"{offer.title} {offer.text} {offer.category} {offer.merchant}"
    t = norm(full)
    if any(x in t for x in GLOBAL_EXCLUDE):
        return None, []

    # Posts "misterio": descartar salvo >=50% dto y enlace resolvible a Amazon/Keepa
    if MYSTERY_RE.search(full):
        target = f"{offer.final_url} {offer.url}".lower()
        has_amz_keepa = bool(offer.asin) or "amazon." in target or "keepa.com" in target
        if offer.discount < 50 or not has_amz_keepa:
            return None, []

    # Comprobar mínimo histórico / error de precio
    hist_entry = (historico or {}).get(offer.canonical_id) if offer.canonical_id else None
    hist_min = hist_entry.get("min_price") if isinstance(hist_entry, dict) else None
    is_hist_low = bool(
        MIN_HIST_RE.search(full)
        or (hist_min is not None and offer.price is not None and offer.price < float(hist_min) * 0.99)
    )
    price_err_pct = int(config.get("night_quiet", {}).get("price_error_pct", 70))
    is_price_error = offer.discount >= price_err_pct or "error de precio" in t

    profs = config.get("profiles", {})

    # 1) VIP (prioritario desde >= 25% dto o mínimo/error; nunca silenciado de noche)
    vip = profs.get("vip", {})
    vip_min = int(vip.get("min_discount", 25))
    vip_hit = False
    reasons: list[str] = []

    if any(has_term(t, kw) for kw in vip.get("smartwatches", [])):
        max_p = float(vip.get("smartwatch_max_price", 150.0))
        if offer.price is None or offer.price < max_p:
            vip_hit = True
            reasons.append("Smartwatch VIP < 150€")

    if not vip_hit and any(has_term(t, kw) for kw in vip.get("consolas", [])):
        vip_hit = True
        reasons.append("Consolas VIP")

    if not vip_hit and any(has_term(t, kw) for kw in vip.get("audio_semi_inear", [])):
        if not _is_audio_blacklisted(t, vip.get("audio_blacklist", [])):
            vip_hit = True
            reasons.append("Audio semi in-ear VIP")

    if not vip_hit and any(has_term(t, kw) for kw in vip.get("deporte_grabacion", [])):
        if "microsd" in t and not (has_term(t, "v30") or has_term(t, "a2")):
            pass
        elif ("power bank" in t or "powerbank" in t) and not (has_term(t, "usb-c") or has_term(t, "pd") or has_term(t, "type-c")):
            pass
        else:
            vip_hit = True
            reasons.append("Deporte / grabación VIP")

    if vip_hit and (offer.discount >= vip_min or is_hist_low or is_price_error or offer.temp >= 200):
        if is_price_error:
            reasons.append("Error de precio")
        elif is_hist_low:
            reasons.append("Mínimo histórico")
        return "vip", reasons

    # 2) Ropa (pantalones hombre, lista negra estricta mujer/infantil)
    ropa = profs.get("ropa", {})
    if any(has_term(t, kw) for kw in ropa.get("keywords", [])):
        if not any(has_term(t, bad) for bad in ropa.get("blacklist", [])):
            is_trouser = any(has_term(t, tw) for tw in ropa.get("trouser_terms", []))
            known_brand = any(has_term(t, b) for b in ropa.get("known_brands", []))
            min_d = int(ropa.get("min_discount", 45))
            max_p = float(ropa.get("max_price_known_brand", 35.0))
            ok_price = is_trouser and (
                offer.discount >= min_d
                or is_hist_low
                or is_price_error
                or (known_brand and offer.price is not None and offer.price <= max_p)
            )
            if ok_price:
                r = ["Pantalón hombre"]
                sizes = [s.upper() for s in ropa.get("priority_sizes", []) if has_term(t, s)]
                if sizes:
                    r.append("Tallas " + "/".join(sizes[:3]))
                if is_hist_low:
                    r.append("Mínimo histórico")
                return "ropa", r

    # 3) Suscripciones digitales (buscamos en el título para evitar falsos positivos por "envío con Prime")
    subs = profs.get("suscripciones", {})
    t_title = norm(offer.title)
    if any(has_term(t_title, kw) for kw in subs.get("keywords", [])):
        if not any(has_term(t, ex) for ex in subs.get("exclude", [])):
            if offer.discount >= 20 or is_hist_low or is_price_error or offer.temp >= 30 or offer.price is not None:
                return "suscripciones", ["Suscripción / promo digital"]

    # 4) Viajes (Barcelona/BCN, hoteles o cruceros con descuento relevante)
    viajes = profs.get("viajes", {})
    if any(has_term(t, kw) for kw in viajes.get("keywords", [])) or norm(offer.category) == "viajes":
        has_bcn = has_term(t, "barcelona") or has_term(t, "bcn")
        has_stay = has_term(t, "hotel") or has_term(t, "hoteles") or has_term(t, "crucero") or has_term(t, "cruceros")
        relevant_disc = offer.discount >= int(viajes.get("min_discount", 25)) or offer.temp >= int(viajes.get("min_temp", 150)) or is_price_error
        if (has_bcn and (relevant_disc or offer.price is not None)) or (has_stay and relevant_disc):
            return "viajes", ["Viajes BCN / hoteles / cruceros"]

    # 5) Electrónica (respetando exclusión in-ear en auriculares)
    elec = profs.get("electronica", {})
    if any(has_term(t, kw) for kw in elec.get("keywords", [])) or norm(offer.category) in ("electronica", "informatica", "gaming", "telefonia"):
        if "auriculares" in t or "buds" in t or "airpods" in t:
            if _is_audio_blacklisted(t, vip.get("audio_blacklist", [])):
                return None, []
        if offer.discount >= int(elec.get("min_discount", 35)) or is_hist_low or is_price_error or offer.temp >= int(elec.get("min_temp", 200)):
            r = ["Electrónica"]
            if is_price_error:
                r.append("Error de precio")
            elif is_hist_low:
                r.append("Mínimo histórico")
            return "electronica", r

    return None, []


# ───────────────────────── deduplicación ─────────────────────────

def dedup_key(offer: Offer) -> str:
    price_part = f"{offer.price:.2f}" if offer.price is not None else "na"
    if offer.canonical_id:
        return f"{offer.canonical_id}|{price_part}"
    return f"id:{offer.id}|{price_part}"


def is_duplicate(offer: Offer, vistos: dict[str, Any], sim_threshold: float = 0.84) -> bool:
    keys = vistos.setdefault("keys", {})
    titles = vistos.setdefault("titles", {})
    k = dedup_key(offer)
    if k in keys:
        return True
    if offer.canonical_id:
        return False
    nt = norm(offer.title)
    if len(nt) < 12:
        return False
    for prev_title in titles:
        if difflib.SequenceMatcher(None, nt, prev_title).ratio() >= sim_threshold:
            return True
    return False


def mark_seen(offer: Offer, vistos: dict[str, Any], now: datetime | None = None) -> None:
    ts = (now or datetime.now(ZoneInfo("UTC"))).isoformat(timespec="seconds")
    vistos.setdefault("keys", {})[dedup_key(offer)] = ts
    nt = norm(offer.title)
    if len(nt) >= 12:
        vistos.setdefault("titles", {})[nt] = ts


def update_historico(offer: Offer, historico: dict[str, Any], now: datetime | None = None) -> None:
    if not offer.canonical_id or offer.price is None:
        return
    ts = (now or datetime.now(ZoneInfo("UTC"))).isoformat(timespec="seconds")
    cur = historico.get(offer.canonical_id)
    if not isinstance(cur, dict) or offer.price < float(cur.get("min_price", 1e9)):
        historico[offer.canonical_id] = {"min_price": offer.price, "ts": ts, "title": offer.title[:100]}
    else:
        cur["ts"] = ts


# ───────────────────────── modo noche y formato Telegram ─────────────────────────

def is_night_quiet(now: datetime | None = None, config: dict[str, Any] | None = None) -> bool:
    nq = (config or {}).get("night_quiet", {})
    tz = ZoneInfo(nq.get("tz", "Europe/Madrid"))
    dt = (now or datetime.now(tz)).astimezone(tz)
    sh, sm = (int(x) for x in nq.get("start", "00:30").split(":"))
    eh, em = (int(x) for x in nq.get("end", "08:00").split(":"))
    cur_min = dt.hour * 60 + dt.minute
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min <= end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def should_silence(profile: str, discount: int, now: datetime | None = None, config: dict[str, Any] | None = None) -> bool:
    price_err_pct = int((config or {}).get("night_quiet", {}).get("price_error_pct", 70))
    if profile == "vip" or discount >= price_err_pct:
        return False
    return is_night_quiet(now=now, config=config)


def build_inline_keyboard(offer: Offer, interactive: bool = False) -> dict[str, Any]:
    url = offer.final_url or offer.url
    row1 = [{"text": "🛒 Ver oferta", "url": url}]
    if offer.asin:
        row1.append({"text": "📊 Keepa", "url": f"https://keepa.com/#!product/9-{offer.asin}"})
    rows = [row1]
    if interactive:
        rows.append([
            {"text": "🔇 Silenciar", "callback_data": f"mute:{offer.profile[:20]}"},
            {"text": "⭐ Guardar", "callback_data": f"save:{offer.id[:40]}"},
        ])
    return {"inline_keyboard": rows}


def format_alert(offer: Offer) -> str:
    badges = {
        "vip": "⭐ <b>VIP</b>",
        "ropa": "👖 <b>ROPA HOMBRE</b>",
        "suscripciones": "🎟️ <b>SUSCRIPCIÓN</b>",
        "electronica": "⚡ <b>ELECTRÓNICA</b>",
        "viajes": "✈️ <b>VIAJES</b>",
    }
    head = badges.get(offer.profile, "🔥 <b>CHOLLO</b>")
    meta_parts = []
    if offer.price is not None:
        p_txt = "GRATIS" if offer.price == 0 else f"{offer.price:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")
        meta_parts.append(f"💶 <b>{p_txt}</b>")
    if offer.discount:
        meta_parts.append(f"🏷️ <b>-{offer.discount}%</b>")
    if offer.merchant:
        meta_parts.append(f"🏬 {escape(offer.merchant)}")
    if offer.temp:
        meta_parts.append(f"🔥 {offer.temp}°")
    meta = " · ".join(meta_parts)
    why = f"\n🎯 {escape(' · '.join(offer.reasons))}" if offer.reasons else ""
    return (
        f"{head} · <i>{escape(offer.source)}</i>\n\n"
        f"<b>{escape(offer.title[:260])}</b>\n"
        + (f"{meta}\n" if meta else "")
        + f"{why}"
    ).strip()


def send_telegram_message(
    token: str, chat_id: str, text: str, reply_markup: dict[str, Any] | None = None,
    disable_notification: bool = False,
) -> bool:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text[:4096],
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
        "disable_notification": disable_notification,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json=payload,
        timeout=15,
    )
    r.raise_for_status()
    return True


def resolve_telegram_credentials() -> tuple[str, str]:
    load_dotenv(BASE_DIR / ".env")
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not chat_id:
        allowed = (os.getenv("ALLOWED_CHAT_IDS") or "").replace(" ", "").split(",")
        chat_id = next((x for x in allowed if x), "")
    return token, chat_id


# ───────────────────────── barrido único (--once) ─────────────────────────

def run_once(
    dry_run: bool = False,
    interactive: bool = False,
    data_dir: Path = DATA_DIR,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    retention = int(cfg.get("retention_days", 14))
    max_alerts = int(cfg.get("max_alerts_per_run", 15))
    short_timeout = float(cfg.get("shortener_timeout_sec", 4.0))
    shorteners = cfg.get("shorteners", [])
    fail_threshold = int(cfg.get("health", {}).get("fail_threshold", 3))
    now_utc = now or datetime.now(ZoneInfo("UTC"))

    vistos_path = data_dir / "estado_vistos.json"
    hist_path = data_dir / "historico.json"
    salud_path = data_dir / "salud_fuentes.json"

    vistos = read_json(vistos_path, {"keys": {}, "titles": {}, "directo_hashes": {}})
    vistos["keys"] = prune_old_entries(vistos.get("keys", {}), retention, now_utc)
    vistos["titles"] = prune_old_entries(vistos.get("titles", {}), retention, now_utc)
    vistos["directo_hashes"] = prune_old_entries(vistos.get("directo_hashes", {}), retention, now_utc)
    historico = prune_old_entries(read_json(hist_path, {}), retention, now_utc)
    salud = read_json(salud_path, {})

    token, chat_id = resolve_telegram_credentials()
    if not dry_run and (not token or not chat_id):
        raise RuntimeError("Faltan TELEGRAM_BOT_TOKEN/TELEGRAM_TOKEN o TELEGRAM_CHAT_ID/ALLOWED_CHAT_IDS")

    raw_offers: list[Offer] = []
    health_alerts: list[str] = []
    sources = cfg.get("sources", {})

    # 1) Chollometro RSS
    for url in sources.get("chollometro_rss", []):
        sid = f"rss:{url.rstrip('/').split('/')[-1]}"
        try:
            xml = fetch_html(url, timeout=15.0, use_cffi=False)
            raw_offers.extend(parse_chollometro_rss(xml, sid))
            update_source_health(salud, sid, True, now=now_utc)
        except Exception as e:
            log.warning("Fuente %s falló: %s", sid, e)
            should_alert, msg = update_source_health(salud, sid, False, str(e), fail_threshold, now_utc)
            if should_alert:
                health_alerts.append(msg)

    # 2) Chollometro hilos en directo
    for url in sources.get("chollometro_directo", []):
        if not url or not url.startswith("http"):
            continue
        sid = f"directo:{hashlib.sha1(url.encode()).hexdigest()[:8]}"
        try:
            html_txt = fetch_html(url, timeout=15.0, use_cffi=True)
            found, new_hashes = parse_directo_html(html_txt, url, vistos["directo_hashes"])
            raw_offers.extend(found)
            ts = now_utc.isoformat(timespec="seconds")
            for h in new_hashes:
                vistos["directo_hashes"][h] = ts
            update_source_health(salud, sid, True, now=now_utc)
        except Exception as e:
            log.warning("Fuente %s falló: %s", sid, e)
            should_alert, msg = update_source_health(salud, sid, False, str(e), fail_threshold, now_utc)
            if should_alert:
                health_alerts.append(msg)

    # 3) Canales públicos de Telegram
    for ch in sources.get("telegram_channels", []):
        sid = f"tg:{ch}"
        try:
            html_txt = fetch_html(f"https://t.me/s/{ch}", timeout=12.0, use_cffi=False)
            raw_offers.extend(parse_telegram_html(html_txt, ch))
            update_source_health(salud, sid, True, now=now_utc)
        except Exception as e:
            log.warning("Fuente %s falló: %s", sid, e)
            should_alert, msg = update_source_health(salud, sid, False, str(e), fail_threshold, now_utc)
            if should_alert:
                health_alerts.append(msg)

    matched: list[Offer] = []
    for offer in raw_offers:
        # Extrae ASIN/AliExpress directo sin HTTP; solo resuelve acortadores si es misterio >=50% o si pasa filtro
        asin0, cid0 = extract_canonical_id(offer.url)
        offer.asin, offer.canonical_id = asin0, cid0
        if MYSTERY_RE.search(f"{offer.title} {offer.text}") and offer.discount >= 50 and not cid0:
            enrich_offer_url(offer, timeout=short_timeout, shorteners=shorteners)
        profile, reasons = classify_offer(offer, cfg, historico)
        if not profile:
            continue
        if not offer.final_url:
            enrich_offer_url(offer, timeout=short_timeout, shorteners=shorteners)
        offer.profile = profile
        offer.reasons = reasons
        if is_duplicate(offer, vistos):
            continue
        matched.append(offer)

    # Prioridad: VIP primero, luego mayor descuento y temperatura
    matched.sort(key=lambda o: (0 if o.profile == "vip" else 1, -o.discount, -o.temp))
    to_send = matched[:max_alerts]

    sent_count = 0
    for offer in to_send:
        silent = should_silence(offer.profile, offer.discount, now=now_utc, config=cfg)
        kb = build_inline_keyboard(offer, interactive=interactive)
        text = format_alert(offer)
        if dry_run:
            log.info("[DRY-RUN] (%s, silent=%s) %s | %s", offer.profile, silent, offer.title[:80], offer.final_url or offer.url)
        else:
            try:
                send_telegram_message(token, chat_id, text, reply_markup=kb, disable_notification=silent)
                sent_count += 1
            except Exception as e:
                log.warning("Error enviando alerta %s: %s", offer.id, e)
                continue
        mark_seen(offer, vistos, now_utc)
        update_historico(offer, historico, now_utc)

    for hmsg in health_alerts:
        if dry_run:
            log.info("[DRY-RUN] Aviso salud: %s", hmsg)
        else:
            try:
                send_telegram_message(token, chat_id, hmsg, disable_notification=True)
            except Exception as e:
                log.warning("Error enviando aviso de salud: %s", e)

    if not dry_run:
        write_json(vistos_path, vistos)
        write_json(hist_path, historico)
        write_json(salud_path, salud)

    summary = {
        "raw": len(raw_offers),
        "matched": len(matched),
        "selected": len(to_send),
        "sent": sent_count,
        "health_alerts": len(health_alerts),
        "dry_run": dry_run,
    }
    log.info("Resumen barrido: %s", summary)
    return summary


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CholloBot Black Friday (--once)")
    parser.add_argument("--once", action="store_true", help="Ejecuta un barrido único y sale")
    parser.add_argument("--dry-run", action="store_true", help="No envía a Telegram ni guarda estado")
    args = parser.parse_args(argv)
    logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
    res = run_once(dry_run=args.dry_run, interactive=False)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(cli())
