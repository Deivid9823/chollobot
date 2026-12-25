"""
Motor Black Friday 24/7 para CholloBot (--once / --dry-run y reutilizable en modo interactivo).

- Fuentes configurables en config.json (aisladas en try/except):
  1) Chollometro RSS (subiendo / nuevos)
  2) Hilos en directo de Chollometro ("Black Friday en DIRECTO") con curl_cffi -> requests
  3) Canales públicos de Telegram (https://t.me/s/<canal>) con BeautifulSoup
- Vigilancia de salud (aviso único tras 3 fallos seguidos hasta recuperación)
- Perfiles: vip, ropa (pantalones hombre), suscripciones, electronica (con blacklist), viajes + filtro misterio
- Deduplicación canónica (acortadores y enlaces Amazon de Chollometro -> ASIN/AliExpress + precio; respaldo por título)
- Tarjeta visual original en Pillow (visual.radar_card con termómetro 0°–1000°+ y cajas Temperatura/Categoría/Perfil)
- Lo urgente llega al momento; el resto, en dos resúmenes al día. Órdenes, botones y silenciados: mando.py
- Persistencia en data/ (estado_vistos, historico, salud_fuentes, ofertas, ajustes y pendientes .json) con poda > 14 días
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html import escape, unescape
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

import mando
import visual
from mando import has_term, norm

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
logging.getLogger("httpx").setLevel(logging.WARNING)

GLOBAL_EXCLUDE = (
    "¿chollo? no", "cuenta compartida", "perfil compartido", "compartir cuenta", "cuentas compartidas",
)
MYSTERY_RE = re.compile(
    r"adivinas?\s+qu[eé]\s+es|producto\s+sorpresa|chollo\s+misterio|oferta\s+misterio", re.I
)
NUM = r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d{1,4}(?:[.,]\d{1,2})?)"  # 1.065,18 · 29,99 · 23.01
PRICE_RE = re.compile(rf"{NUM}\s*€|€\s*{NUM}")
DISC_PRICE_BEFORE_RE = re.compile(
    r"\b(?:descuento|dto|ahorro|ahorra|ahorras|menos|cupon|rebaja)(?:\s+(?:de|del|en|por|adicional))?\s*$"
)
DISC_PRICE_AFTER_RE = re.compile(
    r"^(?:de\s+|del\s+|en\s+|por\s+)?(?:descuento|dto\b|ahorro|menos|cupon|rebaja)\b"
)
DISC_RE = re.compile(
    r"(?:-\s*(\d{1,2})\s*%|(\d{1,2})\s*%\s*(?:de\s+)?(?:dto|descuento|menos|off|rebaja)|descuento:\s*(\d{1,2})\s*%|baj[ao]\s+un\s+(\d{1,2})\s*%)",
    re.I,
)
ASIN_RE = re.compile(
    r"(?:amazon\.[a-z.]+/(?:[^?\s]*/)?(?:dp|gp/product|gp/aw/d|exec/obidos/asin)/|keepa\.com/#!product/\d+-)([A-Z0-9]{10})(?:[/?#&]|$)",
    re.I,
)
ALI_RE = re.compile(r"aliexpress\.[^/\s]+/item/(\d+)\.html", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"'()]+")
IMG_EXT_RE = re.compile(r"\.(?:jpg|jpeg|png|webp|gif)(?:\?|$)", re.I)
BG_IMG_RE = re.compile(r"background-image\s*:\s*url\(['\"]?(https?://[^'\")]+)['\"]?\)", re.I)
CHOLLOMETRO_OFFER_ID_RE = re.compile(r"chollometro\.com/ofertas/[^?\s]*-(\d+)/?(?:[?#]|$)", re.I)
# «❌ Antes: 85,00€ 💰 Oferta 29,99€»: el primero es el precio viejo.
PRICE_OLD_RE = re.compile(r"\b(?:antes|pvpr?|p\.v\.p\.?|precio (?:anterior|original|habitual|recomendado|oficial|mediano))\s*:?\s*(?:de\s*)?$")
PRICE_NOW_RE = re.compile(rf"\b(?:oferta|ahora)[^\w\-]{{0,6}}{NUM}\s*€", re.I)
MIN_HIST_RE = re.compile(r"m[ií]nimo\s+hist[oó]rico|precio\s+m[ií]nimo|error\s+de\s+precio", re.I)

# Primera línea que solo es un reclamo («¡SÚPER OFERTA!»): el producto viene en la siguiente.
RECLAMO_RE = re.compile(
    r"\W*(?:(?:super|mega|ultra|nueva|gran|increible|brutal|top|solo|hoy|flash|nuevo|vuelve|de|el|la|en|minimo|historico|precio|error|oferta|bajadon)\W+)*"
    r"(?:oferta|ofertas|oferton|chollo|chollazo|preciazo|bajada|bajadon|descuentazo|minimo|historico|precio|flash|hoy|amazon|aliexpress|miravia)\W*"
)

SOLO_PRECIO_RE = re.compile(r"[\W\d]*(?:bajo lo habitual|de descuento|dto|menos)?\W*")  # «199 €», «(−45 % bajo lo habitual)»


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
    image: str = ""
    text: str = ""
    final_url: str = ""
    asin: str = ""
    canonical_id: str = ""
    profile: str = ""
    reasons: list[str] = field(default_factory=list)
    antes: float | None = None  # precio al que David ya lo vio, si ahora ha bajado


# ───────────────────────── utilidades y persistencia ─────────────────────────

def fmt_price(p: float | None) -> str:
    if p is None:
        return "—"
    if p == 0:
        return "GRATIS"
    return f"{p:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def _is_discount_amount_context(text: str, start: int, end: int) -> bool:
    raw_before = text[max(0, start - 35):start]
    if raw_before.rstrip().endswith("-"):
        return True
    before = norm(raw_before)
    after = norm(text[end:min(len(text), end + 35)])
    if DISC_PRICE_BEFORE_RE.search(before) or PRICE_OLD_RE.search(before):
        return True
    if DISC_PRICE_AFTER_RE.search(after):
        return True
    return False


def _numero(raw: str) -> float:
    if "," in raw or re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        raw = raw.replace(".", "").replace(",", ".")
    return float(raw)


def parse_price_from_text(text: str) -> float | None:
    if not text:
        return None
    if re.search(r"\bgratis\b", text, re.I) and not re.search(r"env[ií]o\s+gratis", text, re.I):
        return 0.0
    ahora = PRICE_NOW_RE.search(text) if re.search(r"\bantes\b|precio oficial", text, re.I) else None
    if ahora:
        return _numero(ahora.group(1))
    for m in PRICE_RE.finditer(text):
        if _is_discount_amount_context(text, m.start(), m.end()):
            continue
        raw = (m.group(1) or m.group(2) or "").strip()
        try:
            val = _numero(raw)
            if 0 <= val < 50000:
                return val
        except ValueError:
            continue
    return None


def parse_discount_from_text(text: str) -> int:
    if not text:
        return 0
    best = 0
    for m in DISC_RE.finditer(text.replace("−", "-")):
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


# ───────────────────────── HTTP, acortadores y ASIN Chollometro ─────────────────────────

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


def _follow_redirect(url: str, timeout: float = 3.5) -> str:
    try:
        r = requests.get(url, headers=BROWSER_HEADERS, allow_redirects=True, timeout=timeout, stream=True)
        final = r.url or url
        r.close()
        return final
    except Exception:
        return url


def resolve_url(url: str, timeout: float = 4.0, shorteners: list[str] | None = None) -> str:
    if not url or not is_shortener(url, shorteners):
        return url
    try:
        r = requests.head(url, headers=BROWSER_HEADERS, allow_redirects=True, timeout=timeout)
        if r.url and r.url != url and not is_shortener(r.url, shorteners):
            return r.url
        return _follow_redirect(url, timeout=timeout)
    except Exception:
        return url


def resolve_chollometro_outbound(url: str, timeout: float = 3.5) -> str:
    """Resuelve el enlace de salida de una oferta de Chollometro (/ofertas/...-ID o /visit/...)."""
    if not url:
        return url
    if "chollometro.com/visit/" in url.lower():
        return _follow_redirect(url, timeout=timeout)
    m = CHOLLOMETRO_OFFER_ID_RE.search(url)
    if m:
        visit_url = f"https://www.chollometro.com/visit/threadmain/{m.group(1)}"
        resolved = _follow_redirect(visit_url, timeout=timeout)
        if resolved and "chollometro.com" not in resolved.lower():
            return resolved
    return url


def extract_canonical_id(url: str) -> tuple[str, str]:
    """Devuelve (asin, canonical_id) donde canonical_id es 'asin:<ASIN>' o 'ali:<ID>' o ''."""
    if not url:
        return "", ""
    m = ASIN_RE.search(url) or re.search(r"[?&]asin=([A-Z0-9]{10})(?:&|$)", url, re.I)  # ofertitas.es/tienda/?asin=…
    if m:
        asin = m.group(1).upper()
        return asin, f"asin:{asin}"
    m_ali = ALI_RE.search(url)
    if m_ali:
        return "", f"ali:{m_ali.group(1)}"
    return "", ""


def enrich_offer_url(offer: Offer, timeout: float = 4.0, shorteners: list[str] | None = None) -> Offer:
    final = resolve_url(offer.url, timeout=timeout, shorteners=shorteners)
    is_amz_hint = "amazon" in norm(f"{offer.merchant} {offer.title}")
    if is_amz_hint and "chollometro.com/" in final.lower():
        outbound = resolve_chollometro_outbound(final, timeout=min(timeout, 3.5))
        if outbound and outbound != final:
            final = outbound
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
        img_el = item.find("media:content", NS)
        merchant = (merchant_el.get("name") if merchant_el is not None else "") or ""
        image = (img_el.get("url") if img_el is not None else "") or ""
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
            image=image,
            text=desc[:800],
        ))
    return offers


def _directo_offer_from_fragment(
    frag_html: str, page_url: str, seen_hashes: dict[str, Any]
) -> tuple[Offer | None, str | None]:
    soup = BeautifulSoup(frag_html, "html.parser")
    txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    if len(txt) < 15:
        return None, None
    a = soup.find("a", href=True)
    if not a:
        return None, None
    href = (a.get("href") or "").strip()
    if not href or href.startswith("#") or href.startswith("javascript:"):
        return None, None
    if href.startswith("/"):
        parsed = urlparse(page_url)
        href = f"{parsed.scheme}://{parsed.netloc}{href}"
    link_txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
    title = link_txt if len(link_txt) >= 10 else txt
    title = re.sub(r"\s*→\s*[\d.,]+\s*€.*$", "", title).strip()[:180]
    m_temp = re.search(r"\b(\d{1,6})\s*[°º]", txt)
    temp = int(m_temp.group(1)) if m_temp else 0
    price = parse_price_from_text(txt)
    disc = parse_discount_from_text(txt)
    if price is None and disc == 0 and temp == 0:
        return None, None
    img = soup.find("img", src=True)
    image = img["src"].strip() if img else ""
    h = hashlib.sha256(f"{norm(title)}|{href}".encode("utf-8")).hexdigest()[:16]
    if h in seen_hashes:
        return None, None
    did_m = CHOLLOMETRO_OFFER_ID_RE.search(href)
    oid = f"cm:{did_m.group(1)}" if did_m else f"directo:{h}"
    return (
        Offer(
            id=oid,
            title=title,
            url=href,
            source="directo:chollometro",
            price=price,
            discount=disc,
            temp=temp,
            image=image,
            text=txt[:600],
        ),
        h,
    )


def parse_directo_html(html_text: str, page_url: str, seen_hashes: dict[str, Any]) -> tuple[list[Offer], list[str]]:
    offers: list[Offer] = []
    new_hashes: list[str] = []
    local_seen = set(seen_hashes.keys())

    # 1) Chollometro incrusta el cuerpo del megapost en JSON ("preparedHtmlDescription") separado por <br />
    prep_matches = re.findall(r'"preparedHtmlDescription":"((?:[^"\\]|\\.)*)"', html_text)
    if prep_matches:
        for raw_json_str in prep_matches:
            try:
                decoded = json.loads('"' + raw_json_str + '"')
            except ValueError:
                continue
            for seg in re.split(r"<br\s*/?>|</p>|</li>", decoded, flags=re.I):
                offer, h = _directo_offer_from_fragment(seg, page_url, seen_hashes)
                if offer and h and h not in local_seen:
                    local_seen.add(h)
                    new_hashes.append(h)
                    offers.append(offer)
        if offers or prep_matches:
            return offers, new_hashes

    # 2) Respaldo HTML plano (bloques article / li / p)
    soup = BeautifulSoup(html_text, "html.parser")
    blocks = soup.select("article, .commentList-item, .threadUpdate, .userHtml li, .userHtml p")
    if not blocks:
        blocks = soup.find_all(["li", "p"])

    for blk in blocks:
        offer, h = _directo_offer_from_fragment(str(blk), page_url, seen_hashes)
        if offer and h and h not in local_seen:
            local_seen.add(h)
            new_hashes.append(h)
            offers.append(offer)
    return offers, new_hashes


def canal_parado(html_text: str, now: datetime, dias: int = 10) -> str:
    fechas = [datetime.fromisoformat(x) for x in re.findall(r'<time[^>]*datetime="([^"]+)"', html_text)]
    ultimo = max(fechas) if fechas else now
    return f"sin mensajes desde el {ultimo:%d/%m/%Y}" if (now - ultimo).days >= dias else ""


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

        image = ""
        photo_wrap = msg.select_one(".tgme_widget_message_photo_wrap[style]")
        if photo_wrap:
            m_bg = BG_IMG_RE.search(photo_wrap.get("style") or "")
            if m_bg:
                image = m_bg.group(1)

        links: list[str] = []
        for a in msg.select("a[href]"):
            href = unescape((a.get("href") or "").strip())
            if not href.startswith("http") or "t.me/" in href.lower():
                continue
            if IMG_EXT_RE.search(href):
                if not image:
                    image = href
                continue
            links.append(href)
        if not links:
            links = [
                u for u in URL_RE.findall(txt)
                if "t.me/" not in u.lower() and not IMG_EXT_RE.search(u)
            ]
        post_id = msg.get("data-post") or f"{channel}/{hashlib.sha1(txt.encode()).hexdigest()[:10]}"
        url = links[0] if links else f"https://t.me/{post_id}"

        lines = [ln.strip() for ln in text_el.get_text("\n").splitlines() if len(re.findall(r"[A-Za-z0-9ÁÉÍÓÚÑáéíóúñ]", ln)) >= 4]
        title = next((ln for ln in lines if not RECLAMO_RE.fullmatch(norm(ln)) and not SOLO_PRECIO_RE.fullmatch(norm(ln))), txt)[:180]
        offers.append(Offer(
            id=f"tg:{post_id}",
            title=title,
            url=url,
            source=f"tg:{channel}",
            price=parse_price_from_text(txt),
            discount=parse_discount_from_text(txt),
            image=image,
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


def rebajas_activas(config: dict[str, Any], now: datetime | None = None) -> bool:
    hasta = config.get("rebajas", {}).get("hasta", "")
    return bool(hasta) and (now or datetime.now(ZoneInfo("Europe/Madrid"))).date().isoformat() <= hasta


def titulo_y_categoria(offer: Offer) -> str:
    m = re.search(r"categor[ií]a:\s*([\w ]{3,60})", offer.text, re.I)  # ChollosConAura: «Reebok Nano X5 · Categoría: zapatillas»
    return norm(f"{offer.title} {m.group(1) if m else ''}")


def prenda_de_rebajas(offer: Offer, config: dict[str, Any], minimo: bool) -> str | None:
    """Ropa de hombre que no son pantalones: marca conocida con buen descuento o por debajo del tope de esa prenda."""
    reb = config.get("rebajas", {}).get("ropa", {})
    titulo, t = titulo_y_categoria(offer), norm(f"{offer.title} {offer.text}")
    prenda = next((p for p in reb.get("topes", {}) if any(has_term(titulo, v) for v in (p, p + "s", p.removesuffix("s")))), None)
    malas = [*config.get("profiles", {}).get("ropa", {}).get("blacklist", []), *reb.get("excluir", [])]
    if not prenda or any(has_term(t, x) for x in malas) or "mujer" in titulo or re.search(r"\d\s*(?:y|a|-|/)\s*\d+\s*anos", t):
        return None
    if offer.temp >= int(reb.get("min_temp", 200)):
        return prenda
    if not any(has_term(t, m) for m in reb.get("marcas", [])):
        return None
    barata = offer.price is not None and 0 < offer.price <= float(reb["topes"][prenda])
    return prenda if minimo or barata or offer.discount >= int(reb.get("min_discount", 45)) else None


def es_monitor(offer: Offer, config: dict[str, Any]) -> bool:
    """Monitor de ordenador: ni de coche, ni de bebé, ni un reloj con «monitor de sueño»."""
    titulo, t = norm(offer.title), norm(f"{offer.title} {offer.text}")
    if not (has_term(titulo, "monitor") or has_term(titulo, "monitores")):
        return False
    if any(has_term(titulo, x) for x in config.get("busco", {}).get("monitor", {}).get("excluir", [])):
        return False
    return bool(re.search(r"\d\s*(?:hz|pulgadas|\")|full.?hd|\bfhd\b|qhd|uhd|\b4k\b|oled|monitor gaming|gaming monitor", t))


TALLA = r"(?<![\d.,/])(3[4-9]|4\d|5[0-3])(?![\d/]|[.,]\d|\s*(?:€|%))"


def tiene_talla(texto: str, talla: int) -> bool | None:
    """¿Queda esa talla de calzado, según el mensaje? None si no lo dice."""
    t = re.sub(r"\s?[⅓⅔½]|\s[12]/[23]\b", "", URL_RE.sub(" ", texto))          # 41⅓ · 40 2/3
    t = norm(re.sub(r"\b(\d{2})[.,]5\b(?!\s*€)", r"\1", t))    # 44.5
    listas = [m.group(0) for m in re.finditer(rf"{TALLA}(?:\s*(?:,|/|-|\by\b|\be\b|\bo\b)\s*(?:y\s+)?{TALLA})+", t)]
    if any(str(talla) in re.findall(r"\d+", x) for x in listas):
        return True
    rangos = re.finditer(rf"\b(?:del?|desde)\s+(?:la\s+|el\s+)?{TALLA}\s*(?:eu\s*)?(?:a|al|hasta)\s+(?:la\s+|el\s+)?{TALLA}(\s*\()?", t)
    # «del 41 al 49 (41, 42, 45, 48 y 49)»: vale la lista, no el rango
    rangos = [(int(m.group(1)), int(m.group(2))) for m in rangos if not (m.group(3) and listas)]
    if any(a <= talla <= b for a, b in rangos):
        return True
    if listas or rangos:
        return False
    una = re.search(rf"{TALLA}\s*eu\b|\b(?:talla|numero)\s+{TALLA}", t)
    if not una:
        return None
    if str(talla) in una.groups():
        return True
    return None if re.search(r"(?:otr[oa]s|vari[oa]s|much[oa]s)\s+(?:numeros|tallas)|numeros y colores", t) else False


def es_juego(offer: Offer, config: dict[str, Any]) -> bool:
    """Un videojuego cualquiera de consola: ni consolas, mandos o saldo, ni los juegos que David sigue por su nombre."""
    profs = config.get("profiles", {})
    juegos = profs.get("juegos", {})
    t = norm(offer.title)
    en = t
    if norm(offer.category) in ("gaming", "videojuegos"):  # «Rayman: 30th Anniversary» no dice la consola en el título
        en = norm(f"{offer.title} {offer.merchant} {offer.text[:160]}")
    if not any(has_term(en, p) for p in juegos.get("plataformas", []) + (juegos.get("tiendas", []) if en != t else [])):
        return False
    otros = [*juegos.get("no_son_juegos", []), *juegos.get("favoritos", []), *profs.get("electronica", {}).get("keywords", [])]
    return not any(has_term(t, x) for x in otros)


def classify_offer(
    offer: Offer, config: dict[str, Any], historico: dict[str, Any] | None = None, now: datetime | None = None,
) -> tuple[str | None, list[str]]:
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

    hist_entry = (historico or {}).get(offer.canonical_id) if offer.canonical_id else None
    hist_min = hist_entry.get("min_price") if isinstance(hist_entry, dict) else None
    is_hist_low = bool(
        MIN_HIST_RE.search(full)
        or (hist_min is not None and offer.price is not None and offer.price < float(hist_min) * 0.99)
    )
    price_err_pct = int(config.get("night_quiet", {}).get("price_error_pct", 70))
    is_price_error = offer.discount >= price_err_pct or "error de precio" in t

    profs = config.get("profiles", {})

    # 0) Lo que David busca con medida: sus /busco, el monitor por presupuesto y el calzado de su talla
    busco = config.get("busco", {})
    for b in busco.get("lista", []):
        if mando.coincide(offer.title, b["texto"]) and (not b["precio"] or (offer.price is not None and b["precio"][0] <= offer.price <= b["precio"][1])):
            return "busco", [f"Lo que buscas: {b['texto']}"] + (["Mínimo histórico"] if is_hist_low else [])
    if busco.get("monitor") and es_monitor(offer, config):
        bajo, alto = busco["monitor"]["precio"]
        if offer.price is not None and bajo <= offer.price <= alto:
            return "electronica", ["Monitor en tu presupuesto"] + (["Mínimo histórico"] if is_hist_low else [])
        if not is_price_error or offer.price is None:
            return None, []
    talla, aviso_talla = busco.get("talla_calzado"), []
    if talla and any(has_term(titulo_y_categoria(offer), x) for x in busco.get("calzado", [])):
        hay = tiene_talla(f"{offer.title} · {offer.text}", int(talla))
        if hay is False:
            return None, []
        aviso_talla = [f"Talla {talla} disponible" if hay else f"Mira si queda la {talla}"]

    # 0b) Juegos de consola: eran 3 de cada 10 avisos. Que el canal diga «mínimo histórico» no basta.
    if es_juego(offer, config):
        juegos = profs.get("juegos", {})
        if not (is_price_error or offer.discount >= int(juegos.get("min_discount", 50)) or offer.temp >= int(juegos.get("min_temp", 500)) or has_term(norm(offer.title), "gratis")):
            return None, []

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
        if is_hist_low:
            reasons.append("Mínimo histórico")
        return "vip", reasons + aviso_talla

    # 2) Ropa (pantalones hombre, lista negra estricta mujer/infantil)
    ropa = profs.get("ropa", {})
    if not aviso_talla and any(has_term(t, kw) for kw in ropa.get("keywords", [])):  # unas zapatillas no son un pantalón
        if not any(has_term(t, bad) for bad in ropa.get("blacklist", [])):
            # 501, 511… solo son vaqueros junto a Levi's: «16/512 GB» es un portátil
            is_trouser = any(has_term(t, tw) for tw in ropa.get("trouser_terms", []) if not tw.isdigit() or "levi" in t)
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

    # 2b) Hasta que acaben las rebajas: el resto de la ropa
    if rebajas_activas(config, now):
        prenda = prenda_de_rebajas(offer, config, is_hist_low or is_price_error)
        if prenda:
            return "ropa", [prenda.capitalize()] + aviso_talla + (["Mínimo histórico"] if is_hist_low else [])

    # 3) Suscripciones digitales (título para evitar falsos positivos por "envío con Prime")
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

    # 5) Electrónica (con blacklist propia + exclusión in-ear en auriculares)
    elec = profs.get("electronica", {})
    if any(has_term(t, bad) for bad in elec.get("blacklist", [])):
        return None, []
    # Título y principio del mensaje: más abajo solo hay compatibilidades («para Xiaomi, Switch, tablet…»)
    cabeza = norm(f"{offer.title} {offer.text[:220]}")
    if any(has_term(cabeza, kw) for kw in elec.get("keywords", [])) or norm(offer.category) in ("electronica", "informatica", "gaming", "telefonia"):
        if "auriculares" in t or "buds" in t or "airpods" in t:
            if _is_audio_blacklisted(t, vip.get("audio_blacklist", [])):
                return None, []
        if offer.discount >= int(elec.get("min_discount", 35)) or is_hist_low or is_price_error or offer.temp >= int(elec.get("min_temp", 200)):
            r = ["Electrónica"]
            if is_hist_low:
                r.append("Mínimo histórico")
            return "electronica", r

    return None, []


# ───────────────────────── deduplicación ─────────────────────────

GANCHOS = set("chollo chollazo chollito oferta oferton preciazo rebaja descuento amazon super historico sensacional minimo precio euros".split())
BAJA_DE_VERDAD = 0.9  # se vuelve a avisar de un producto si cuesta al menos un 10 % menos


def producto_id(offer: Offer) -> str:
    return offer.canonical_id or f"id:{offer.id}"


def _palabras(titulo_norm: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{2,}", titulo_norm) if w not in GANCHOS and w not in mando.VACIAS and not w.isdigit()}


def _mismo_precio(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= 0.01 * max(a, b)


def _producto_visto(offer: Offer, productos: dict[str, Any], sim: float) -> dict[str, Any] | None:
    pid = producto_id(offer)
    if pid in productos:
        return productos[pid]
    nt = norm(offer.title)
    mias = _palabras(nt)
    for otro, p in productos.items():
        t2 = p.get("t") or ""
        if not t2:
            continue
        suyas = _palabras(t2)
        comunes, menor = len(mias & suyas), min(len(mias), len(suyas)) or 1
        # Mismo precio y casi las mismas palabras: es el mismo producto en otro canal
        if _mismo_precio(offer.price, p.get("p")) and (comunes >= 3 and comunes / menor >= 0.6 or comunes >= 2 and comunes == menor):
            return p
        # Mismo título: solo si ninguno de los dos lleva identificador propio y el título dice qué modelo es
        if not (offer.canonical_id and not otro.startswith("id:")) and len(nt) >= 12:
            parecido = difflib.SequenceMatcher(None, nt, t2)
            if parecido.quick_ratio() >= sim and parecido.ratio() >= sim and (len(mias) >= 4 or offer.price is None or not p.get("p")):
                return p
    return None


def migrar_vistos(vistos: dict[str, Any]) -> None:
    """Formato anterior al 25/12/2026: claves «producto|precio» → un registro por producto, sin precio.

    El precio no se hereda: hasta ese día, en algunos canales se guardaba el de antes de la rebaja y daría bajadas falsas.
    """
    productos = vistos.setdefault("productos", {})
    for clave, ts in vistos.pop("keys", {}).items():
        pid = clave.rpartition("|")[0]
        productos[pid] = {"p": None, "t": "", "ts": max(ts, productos.get(pid, {}).get("ts", ""))}


def is_duplicate(offer: Offer, vistos: dict[str, Any], sim_threshold: float = 0.84) -> bool:
    """¿Ya se avisó? Si ha bajado un 10 % o más, no cuenta como repetida y apunta el precio anterior en offer.antes."""
    previo = _producto_visto(offer, vistos.setdefault("productos", {}), sim_threshold)
    if previo is None:
        nt = norm(offer.title)  # títulos guardados con el formato anterior: caducan solos en 14 días
        return not offer.canonical_id and len(nt) >= 12 and any(
            difflib.SequenceMatcher(None, nt, t).ratio() >= sim_threshold for t in vistos.get("titles", {})
        )
    if previo.get("p") and offer.price is not None and offer.price <= previo["p"] * BAJA_DE_VERDAD:
        offer.antes = previo["p"]
        return False
    if previo.get("p") is None:
        previo["p"] = offer.price  # desde aquí ya se puede saber si baja
    return True


# «Anunciado: −52 %. ¿Chollo? No. <producto> hoy: 23,99 €. Su precio medio real: 24,52 €» (ChollosConAura, uno al día)
FALSO_RE = re.compile(rf"¿Chollo\?\s*No\.\s*(.{{4,120}}?)\s+hoy:\s*{NUM}\s*€", re.I | re.S)


GENERICAS = set("auriculares inalambricos bluetooth zapatillas zapatos botas hombre mujer unisex pantalones jeans camiseta sudadera "
                "chaqueta cargador cable raton teclado reloj inteligente smartwatch altavoz portatil robot aspirador aceite".split())


def chollos_falsos(html_text: str) -> dict[str, float]:
    texto = BeautifulSoup(html_text, "html.parser").get_text(" ") if "¿Chollo?" in html_text else ""
    return {norm(m.group(1)): _numero(m.group(2)) for m in FALSO_RE.finditer(texto)}


def es_falso(offer: Offer, falsos: dict[str, Any]) -> bool:
    """El mismo producto, a un precio parecido, que otro canal ha comprobado que no está rebajado."""
    mias = _palabras(norm(offer.title))
    for titulo, f in falsos.items():
        suyas = _palabras(titulo)
        comunes = len(mias & suyas)
        if not (mias & suyas) - GENERICAS:
            continue  # «Auriculares inalámbricos Bluetooth» puede ser cualquiera: hace falta la marca o el modelo
        if comunes >= 2 and comunes / (min(len(mias), len(suyas)) or 1) >= 0.6 and offer.price and abs(offer.price - f["p"]) <= 0.1 * f["p"]:
            return True
    return False


ERROR_PRECIO_RE = re.compile(r"(?<!no es )(?<!no es un )error de precio")


def es_urgente(offer: Offer) -> bool:
    """Lo que llega al momento; el resto espera al resumen."""
    return any(
        r in ("Monitor en tu presupuesto", "Error de precio") or r.startswith("Lo que buscas") or (r.startswith("Talla ") and r.endswith("disponible"))
        for r in offer.reasons
    )


def tipos_de(offer: Offer, config: dict[str, Any]) -> list[str]:
    return [offer.profile] + (["juegos"] if es_juego(offer, config) else [])


def a_la_cola(offer: Offer, tipos: list[str], now: datetime) -> dict[str, Any]:
    return {
        "h": mando.huella(producto_id(offer)), "ts": now.isoformat(timespec="seconds"), "titulo": offer.title[:160], "precio": offer.price,
        "antes": offer.antes, "descuento": offer.discount, "temperatura": offer.temp, "perfil": offer.profile, "tipos": tipos,
        "motivos": offer.reasons, "enlace": offer.final_url or offer.url,
    }


def apuntar_oferta(offer: Offer, ofertas: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Avisos de las últimas 48 h con descuento y enlace: de aquí saca el briefing diario las mejores ofertas."""
    limite = (now - timedelta(hours=48)).isoformat(timespec="seconds")
    return [o for o in ofertas if o.get("ts", "") >= limite] + [{
        "ts": now.isoformat(timespec="seconds"),
        "titulo": offer.title[:120],
        "precio": offer.price,
        "descuento": offer.discount,
        "temperatura": offer.temp,
        "perfil": offer.profile,
        "enlace": offer.final_url or offer.url,
    }]


def mark_seen(offer: Offer, vistos: dict[str, Any], now: datetime | None = None) -> None:
    productos = vistos.setdefault("productos", {})
    previo = _producto_visto(offer, productos, 0.84)
    if previo is not None and offer.price is not None:
        previo["p"] = offer.price
    ts = (now or datetime.now(ZoneInfo("UTC"))).isoformat(timespec="seconds")
    productos[producto_id(offer)] = {"p": offer.price, "t": norm(offer.title)[:140], "ts": ts}


def update_historico(offer: Offer, historico: dict[str, Any], now: datetime | None = None) -> None:
    if not offer.canonical_id or offer.price is None:
        return
    ts = (now or datetime.now(ZoneInfo("UTC"))).isoformat(timespec="seconds")
    cur = historico.get(offer.canonical_id)
    if not isinstance(cur, dict) or offer.price < float(cur.get("min_price", 1e9)):
        historico[offer.canonical_id] = {"min_price": offer.price, "ts": ts, "title": offer.title[:100]}
    else:
        cur["ts"] = ts


# ───────────────────────── modo noche, tarjeta visual y Telegram ─────────────────────────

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


def comparison_search_url(title: str) -> str:
    clean = re.sub(r"-\s*\d{1,2}\s*%", " ", title or "")
    clean = PRICE_RE.sub(" ", clean)
    words = [w for w in re.findall(r"[0-9A-Za-zÀ-ÿ][\w\-+.]*", clean) if len(w) > 1]
    q = " ".join(words[:8]) or (title or "oferta")[:60]
    return f"https://www.google.com/search?tbm=shop&hl=es&gl=es&q={quote_plus(q)}"


def build_inline_keyboard(offer: Offer) -> dict[str, Any]:
    url = offer.final_url or offer.url
    row1 = [{"text": "🛒 Ver oferta", "url": url}]
    if offer.asin:
        row1.append({"text": "📊 Keepa", "url": f"https://keepa.com/#!product/9-{offer.asin}"})
    row2 = [{"text": "🔍 Comparar tiendas", "url": comparison_search_url(offer.title)}]
    rows = [row1, row2]
    rows.append([{"text": "🚫 No me interesa", "callback_data": f"no:{mando.huella(producto_id(offer))}"}])
    return {"inline_keyboard": rows}


def _signal_for_offer(offer: Offer) -> str:
    if offer.profile == "suscripciones":
        return "promo"
    if offer.discount >= 70:
        return "error"
    if offer.temp >= 800 or offer.profile == "vip" or offer.discount >= 50:
        return "fuerte"
    if offer.temp >= 300 or offer.discount >= 35:
        return "compra"
    if offer.temp >= 100 or offer.discount >= 25:
        return "vigilar"
    return "neutral"


def generate_card_image(offer: Offer) -> bytes | None:
    """Genera la tarjeta visual original con termómetro 0°–1000°+ y cajas usando visual.radar_card (Pillow)."""
    store = offer.merchant or ("Chollometro" if offer.source.startswith(("rss:", "directo:")) else "Telegram")
    source_lbl = (
        "vía Chollometro"
        if offer.source.startswith(("rss:", "directo:"))
        else f"vía Telegram ({offer.source.removeprefix('tg:')})"
    )
    temp_for_bar = offer.temp if offer.source.startswith("rss:") else (offer.discount * 10 if offer.discount else 150)
    change_pct = float(offer.discount) if (not offer.temp and offer.discount) else None
    temp_stat = f"{offer.temp}°" if offer.temp else (f"-{offer.discount}%" if offer.discount else "—")
    cat_stat = offer.category or offer.source.removeprefix("tg:")
    stats = [
        ("Temperatura", temp_stat),
        ("Categoría", cat_stat[:22] or "—"),
        ("Perfil", offer.profile or "—"),
    ]
    try:
        return asyncio.run(
            visual.radar_card(
                image_url=offer.image,
                title=offer.title,
                price=fmt_price(offer.price),
                store=store,
                signal=_signal_for_offer(offer),
                change_pct=change_pct,
                temp=temp_for_bar,
                source=source_lbl,
                stats=stats,
            )
        )
    except Exception as e:
        log.warning("Error generando tarjeta Pillow para %s: %s", offer.id, e)
        return None


def format_alert(offer: Offer, now: datetime | None = None, max_len: int = 1000) -> str:
    """Construye caption HTML válido garantizado <= max_len (evita cortar etiquetas <b>/<i> en sendPhoto)."""
    tz = ZoneInfo("Europe/Madrid")
    seen_at = (now or datetime.now(tz)).astimezone(tz).strftime("Visto a las %H:%M del %d/%m")

    if offer.temp >= 500 or offer.discount >= 50:
        rib, emo = "CHOLLAZO", "🔥"
    elif offer.temp >= 200 or offer.discount >= 35:
        rib, emo = "PRECIAZO", "🎯"
    else:
        rib, emo = "OFERTA", "💸"

    origin = f"{offer.temp}° en Chollometro" if offer.temp else escape(offer.source)
    if offer.profile == "suscripciones":
        head = f"🎟️ <b>PROMO / SUSCRIPCIÓN</b> · {origin}"
    elif offer.profile == "busco":
        head = f"🔎 <b>LO QUE BUSCAS</b> · {origin}"
    elif offer.profile == "vip":
        head = f"⭐ <b>VIP · {rib}</b> · {origin}"
    else:
        head = f"{emo} <b>{rib}</b> · {origin}"

    disc_txt = f" (-{offer.discount}%)" if offer.discount else ""
    cat_txt = f" · 📂 {escape(offer.category[:60])}" if offer.category else ""
    reasons_raw = ", ".join(offer.reasons)[:160]
    why_txt = f" ({escape(reasons_raw)})" if reasons_raw else ""
    prof_txt = f"\n🎯 Perfil: {escape(offer.profile)}{why_txt}" if offer.profile else ""
    footer = f"<i>{seen_at}. El precio puede cambiar.</i>"
    antes_txt = f"\n📉 <b>Ha bajado:</b> lo viste a {fmt_price(offer.antes)}" if offer.antes else ""
    prof_txt = antes_txt + prof_txt
    meta = f"💶 <b>{fmt_price(offer.price)}</b>{disc_txt} · 🏬 {escape((offer.merchant or '¿?')[:50])}{cat_txt}{prof_txt}"

    title_raw = (offer.title or "").strip()[:280]
    while True:
        body = f"{head}\n\n🛍️ <b>{escape(title_raw)}</b>\n\n{meta}\n\n{footer}"
        if len(body) <= max_len or len(title_raw) <= 40:
            break
        title_raw = title_raw[: max(40, len(title_raw) - 40)].rstrip() + "…"
    if len(body) > max_len:
        body = f"{head}\n\n🛍️ <b>{escape(title_raw[:120])}</b>\n\n💶 <b>{fmt_price(offer.price)}</b>{disc_txt}\n\n{footer}"
    return body[:max_len]


def send_telegram_message(
    token: str, chat_id: str, text: str, reply_markup: dict[str, Any] | None = None,
    disable_notification: bool = False, parse_mode: str | None = "HTML",
) -> bool:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text[:4096],
        "disable_web_page_preview": False,
        "disable_notification": disable_notification,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if reply_markup:
        payload["reply_markup"] = reply_markup
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json=payload,
        timeout=15,
    )
    r.raise_for_status()
    return True


def send_telegram_alert(
    token: str,
    chat_id: str,
    caption: str,
    image_bytes: bytes | None = None,
    reply_markup: dict[str, Any] | None = None,
    disable_notification: bool = False,
) -> bool:
    if image_bytes:
        data: dict[str, Any] = {
            "chat_id": chat_id,
            "caption": caption[:1000],
            "parse_mode": "HTML",
            "disable_notification": "true" if disable_notification else "false",
        }
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data=data,
                files={"photo": ("radar.jpg", image_bytes, "image/jpeg")},
                timeout=20,
            )
            r.raise_for_status()
            return True
        except Exception as e:
            log.warning("sendPhoto falló (%s), fallback a sendMessage", e)
    try:
        return send_telegram_message(
            token, chat_id, caption, reply_markup=reply_markup, disable_notification=disable_notification, parse_mode="HTML"
        )
    except Exception as e:
        log.warning("sendMessage HTML falló (%s), reintento texto plano", e)
        plain = re.sub(r"<[^>]+>", "", caption)
        return send_telegram_message(
            token, chat_id, plain, reply_markup=reply_markup, disable_notification=disable_notification, parse_mode=None
        )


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
    data_dir: Path = DATA_DIR,
    config_path: Path = CONFIG_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    ajustes = mando.leer_ajustes(data_dir)
    cfg = mando.aplicar(load_config(config_path), ajustes)
    pendientes = mando.leer(data_dir / "pendientes.json", [])
    retention = int(cfg.get("retention_days", 14))
    max_alerts = int(cfg.get("max_alerts_per_run", 15))
    short_timeout = float(cfg.get("shortener_timeout_sec", 4.0))
    shorteners = cfg.get("shorteners", [])
    fail_threshold = int(cfg.get("health", {}).get("fail_threshold", 3))
    now_utc = now or datetime.now(ZoneInfo("UTC"))

    vistos_path = data_dir / "estado_vistos.json"
    hist_path = data_dir / "historico.json"
    salud_path = data_dir / "salud_fuentes.json"

    vistos = read_json(vistos_path, {"productos": {}, "titles": {}, "directo_hashes": {}})
    formato_viejo = "keys" in vistos
    migrar_vistos(vistos)
    vistos["productos"] = prune_old_entries(vistos["productos"], retention, now_utc)
    vistos["falsos"] = prune_old_entries(vistos.get("falsos", {}), retention, now_utc)
    vistos["titles"] = prune_old_entries(vistos.get("titles", {}), retention, now_utc)
    vistos["directo_hashes"] = prune_old_entries(vistos.get("directo_hashes", {}), retention, now_utc)
    historico = {} if formato_viejo else prune_old_entries(read_json(hist_path, {}), retention, now_utc)
    salud = read_json(salud_path, {})
    ofertas = read_json(data_dir / "ofertas.json", [])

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
            found = parse_telegram_html(html_txt, ch)
            raw_offers.extend(found)
            for titulo, precio in chollos_falsos(html_txt).items():
                vistos["falsos"].setdefault(titulo, {"p": precio, "ts": now_utc.isoformat(timespec="seconds")})
            parado = canal_parado(html_txt, now_utc) if found else "no tiene mensajes públicos"
            should_alert, msg = update_source_health(salud, sid, not parado, parado, fail_threshold, now_utc)
            if should_alert:
                health_alerts.append(msg)
        except Exception as e:
            log.warning("Fuente %s falló: %s", sid, e)
            should_alert, msg = update_source_health(salud, sid, False, str(e), fail_threshold, now_utc)
            if should_alert:
                health_alerts.append(msg)

    matched: list[Offer] = []
    falsas = 0
    for offer in raw_offers:
        try:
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
            if ERROR_PRECIO_RE.search(norm(f"{offer.title} {offer.text}")):
                offer.reasons.append("Error de precio")
            if mando.huella(producto_id(offer)) in ajustes["descartados"]:
                continue
            if profile != "busco" and mando.esta_silenciado(titulo_y_categoria(offer), tipos_de(offer, cfg), ajustes, now_utc):
                continue
            if is_duplicate(offer, vistos):
                continue
            if es_falso(offer, vistos["falsos"]):
                falsas += 1
                continue
            matched.append(offer)
        except Exception as e:
            log.warning("Error procesando oferta %s: %s", getattr(offer, "id", "?"), e)

    # Lo urgente llega al momento; el resto espera al resumen de las 14:00 o las 21:00. En pausa, todo a la cola.
    parado = mando.en_pausa(ajustes, now_utc)
    to_send = [] if parado else [o for o in matched if es_urgente(o)][:max_alerts]
    en_cola = 0
    for offer in matched:
        if offer in to_send or (es_urgente(offer) and not parado) or is_duplicate(offer, vistos):
            continue
        ficha = a_la_cola(offer, tipos_de(offer, cfg), now_utc)
        pendientes = [p for p in pendientes if p["h"] != ficha["h"]] + [ficha]
        mark_seen(offer, vistos, now_utc)
        update_historico(offer, historico, now_utc)
        ofertas = apuntar_oferta(offer, ofertas, now_utc)
        en_cola += 1
        if dry_run:
            log.info("[DRY-RUN] a la cola (%s) %s | %s | %s", offer.profile, offer.title[:70], fmt_price(offer.price), ", ".join(offer.reasons))

    sent_count = 0
    cards_ok = 0
    for offer in to_send:
        try:
            if is_duplicate(offer, vistos):
                continue
            silent = should_silence(offer.profile, offer.discount, now=now_utc, config=cfg)
            kb = build_inline_keyboard(offer)
            caption = format_alert(offer, now=now_utc)
            card_bytes = generate_card_image(offer)
            if card_bytes:
                cards_ok += 1
            if dry_run:
                log.info(
                    "[DRY-RUN] (%s, silent=%s, card=%dB, asin=%s) %s | %s",
                    offer.profile, silent, len(card_bytes or b""), offer.asin or "-",
                    offer.title[:70], offer.final_url or offer.url,
                )
            else:
                send_telegram_alert(
                    token, chat_id, caption, image_bytes=card_bytes, reply_markup=kb, disable_notification=silent
                )
                sent_count += 1
            mark_seen(offer, vistos, now_utc)
            update_historico(offer, historico, now_utc)
            ofertas = apuntar_oferta(offer, ofertas, now_utc)
        except Exception as e:
            log.warning("Error enviando alerta %s (se continúa con el resto): %s", offer.id, e)

    for hmsg in health_alerts:
        if dry_run:
            log.info("[DRY-RUN] Aviso salud: %s", hmsg)
        else:
            try:
                send_telegram_message(token, chat_id, hmsg, disable_notification=True)
            except Exception as e:
                log.warning("Error enviando aviso de salud: %s", e)

    resumidas = 0
    if mando.toca_resumen(ajustes, cfg, now_utc) and not dry_run:
        try:
            resumidas = mando.enviar_resumen(mando.Telegram(token, chat_id), ajustes, cfg, pendientes, now_utc)
        except Exception as e:
            log.warning("Resumen sin enviar, se reintenta en el siguiente barrido: %s", type(e).__name__)

    if not dry_run:
        mando.guardar(data_dir / "ajustes.json", ajustes)
        mando.guardar(data_dir / "pendientes.json", mando.limpiar_pendientes(pendientes, ajustes, now_utc))
        write_json(vistos_path, vistos)
        write_json(hist_path, historico)
        write_json(salud_path, salud)
        write_json(data_dir / "ofertas.json", ofertas)

    summary = {
        "raw": len(raw_offers),
        "matched": len(matched),
        "selected": len(to_send),
        "cards_generated": cards_ok,
        "sent": sent_count,
        "en_cola": en_cola,
        "resumen": resumidas,
        "falsas": falsas,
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
    res = run_once(dry_run=args.dry_run)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(cli())
