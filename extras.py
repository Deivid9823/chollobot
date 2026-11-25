"""
Extras de CholloBot:
  - detalles de un chollo de Chollometro (texto completo + códigos de cupón)
  - resumen de recopilaciones con Groq (opcional, si hay GROQ_API_KEY)
  - bloqueo de instancia única
"""

import html
import json
import logging
import os
import re
import sys

import httpx

log = logging.getLogger("chollobot")

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept-Language": "es-ES,es;q=0.9"}

_CODE_RE = re.compile(
    r"(?:cup[oó]n|c[oó]digo|code|voucher)\s*(?:descuento\s*)?[:\-]?\s*[\"«“']?([A-Z0-9][A-Z0-9_\-]{3,19})\b")
_NOT_CODES = {"BLACK", "FRIDAY", "GRATIS", "ENVIO", "PRIME", "AMAZON", "HTTPS", "HTTP", "PARA", "CON"}

RECOPILACION_RE = re.compile(r"recopila|mega ?recop|selecci[oó]n|cupones|c[oó]digos|black friday", re.I)


def _strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>|</li>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t ]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n", s).strip()


def extract_codes(text: str, voucher: str = "") -> list[str]:
    codes = []
    if voucher:
        codes.append(voucher.strip())
    for m in _CODE_RE.finditer(text or ""):
        c = m.group(1)
        if c.upper() in _NOT_CODES or c.isdigit() or not re.search(r"[A-Z]", c):
            continue
        if c not in codes:
            codes.append(c)
    return codes[:5]


async def deal_details(link: str, client: httpx.AsyncClient | None = None) -> dict:
    """Abre la página del chollo y devuelve {'text': ..., 'codes': [...]}."""
    own = client is None
    client = client or httpx.AsyncClient(headers=UA, timeout=15, follow_redirects=True)
    try:
        r = await client.get(link)
        r.raise_for_status()
        page = r.text
    except Exception as e:
        log.info("No pude abrir el chollo %s: %s", link, e)
        return {"text": "", "codes": []}
    finally:
        if own:
            await client.aclose()

    text = ""
    m = re.search(r'"preparedHtmlDescription":"((?:[^"\\]|\\.)*)"', page)
    if m:
        try:
            text = _strip_html(json.loads('"' + m.group(1) + '"'))
        except Exception:
            text = ""
    voucher = ""
    v = re.search(r'"voucherCode":"((?:[^"\\]|\\.)*)"', page)
    if v:
        try:
            voucher = json.loads('"' + v.group(1) + '"')
        except Exception:
            voucher = ""
    return {"text": text[:8000], "codes": extract_codes(text, voucher)}


# ───────────────────── Groq (opcional) ─────────────────────

GROQ_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
GUSTOS = os.getenv(
    "GUSTOS",
    "Prioriza: ropa deportiva y streetwear (Nike, adidas, Carhartt, Converse, New Balance), "
    "tecnología, audiovisual y gadgets (auriculares, monitores, cámaras, portátiles), gaming "
    "(Nintendo Switch), suscripciones de streaming y deporte, y hogar práctico. "
    "Descarta: artículos infantiles, maquillaje, tocadores y relleno genérico.")


async def groq_pick(title: str, text: str) -> str | None:
    """Resume una recopilación quedándose con lo que encaja con los gustos de David."""
    if not GROQ_KEY or len(text) < 200:
        return None
    prompt = (f"Esta es una recopilación de ofertas de Chollometro titulada «{title}».\n\n"
              f"{text[:6000]}\n\n{GUSTOS}\n"
              "Devuelve como máximo 4 líneas, una por producto recomendado, con el formato "
              "«• Producto — precio (motivo en 4 palabras)». Usa solo productos y precios que "
              "aparezcan en el texto; si nada encaja, responde exactamente NADA.")
    try:
        async with httpx.AsyncClient(timeout=25) as c:
            r = await c.post("https://api.groq.com/openai/v1/chat/completions",
                             headers={"Authorization": f"Bearer {GROQ_KEY}"},
                             json={"model": GROQ_MODEL, "temperature": 0.2, "max_tokens": 300,
                                   "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            out = r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.warning("Groq falló: %s", e)
        return None
    return None if out.upper().startswith("NADA") else out[:600]


# ───────────────────── instancia única ─────────────────────

_lock_handle = None


def acquire_single_instance(path: str = "chollobot.lock") -> bool:
    """True si somos la única instancia. El bloqueo lo libera el SO al morir el proceso."""
    global _lock_handle
    try:
        _lock_handle = open(path, "a+")
        if sys.platform == "win32":
            import msvcrt
            _lock_handle.seek(0)
            msvcrt.locking(_lock_handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(_lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
