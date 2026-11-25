"""
Lectores de tiendas con Playwright (navegador real, headless).

Cada tienda solo necesita su URL de búsqueda. El extractor es genérico:
  1) lee los productos de los datos estructurados (JSON-LD ItemList/Product),
  2) completa o sustituye con lo que hay en las tarjetas de la página:
     título, enlace, precio actual y precio tachado / PVPR.
Amazon lleva selectores propios porque no publica JSON-LD en la búsqueda.

Prueba rápida:  python stores.py "monitor oled"            (todas las tiendas)
                python stores.py "airpods pro" amazon fnac  (solo esas)
"""

import asyncio
import logging
import random
import re
import sys
from dataclasses import dataclass, field
from urllib.parse import quote_plus

from playwright.async_api import Browser, async_playwright

log = logging.getLogger("stores")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


@dataclass
class Product:
    store: str
    title: str
    url: str
    price: float
    old_price: float | None = None
    image: str = ""

    @property
    def pid(self) -> str:
        """Identificador estable: tienda + URL sin parámetros."""
        return f"{self.store}|{self.url.split('?')[0].rstrip('/')}"

    @property
    def discount(self) -> int:
        if self.old_price and self.old_price > self.price > 0:
            return round(100 * (1 - self.price / self.old_price))
        return 0


@dataclass
class Store:
    key: str
    name: str
    search: str                     # {q} = búsqueda codificada
    wait_for: str | None = None     # selector que indica que ya hay resultados
    cookie_btn: list[str] = field(default_factory=lambda: [
        "#onetrust-accept-btn-handler", "#sp-cc-accept", "#didomi-notice-agree-button",
        "button#pwa-consent-layer-accept-all-button", "[data-testid='uc-accept-all-button']",
        "button:has-text('Aceptar todo')", "button:has-text('Aceptar todas')",
        "button:has-text('Aceptar')", "button:has-text('Acepto')"])
    special: str | None = None      # extractor propio


# Probadas el 21/11/2026 desde un navegador normal en España: todas devuelven
# producto + precio, y la mayoría también el precio tachado/PVPR.
# Descartadas: Fnac (403 anti-bot), Carrefour (búsqueda sin URL directa + reto
# Cloudflare), Worten (cerró la venta online peninsular), AliExpress (precios con
# cupón de 0,01 € y descuentos permanentes que no significan nada).
STORES: dict[str, Store] = {s.key: s for s in [
    Store("amazon", "Amazon", "https://www.amazon.es/s?k={q}",
          wait_for="div[data-component-type='s-search-result']", special="amazon"),
    Store("pccomponentes", "PcComponentes", "https://www.pccomponentes.com/search/?query={q}"),
    Store("mediamarkt", "MediaMarkt", "https://www.mediamarkt.es/es/search.html?query={q}"),
    Store("elcorteingles", "El Corte Inglés", "https://www.elcorteingles.es/search-nwx/1/?s={q}"),
    Store("decathlon", "Decathlon", "https://www.decathlon.es/es/search?Ntt={q}"),
    Store("zalando", "Zalando", "https://www.zalando.es/catalogo/?q={q}"),
]}


# ───────────────────── extractor genérico (corre en la página) ─────────────────────

GENERIC_JS = r"""
() => {
  const PRICE_RE = /(?:€\s*)?(\d{1,3}(?:[.\s ]\d{3})*(?:,\d{1,2})|\d+(?:,\d{1,2})?|\d+\.\d{2})\s*€|€\s*(\d{1,3}(?:[.\s ]\d{3})*(?:,\d{1,2})?)/g;
  const toNum = s => {
    s = s.replace(/[\s ]/g, '');
    if (s.includes(',')) s = s.replace(/\./g, '').replace(',', '.');
    const n = parseFloat(s); return isNaN(n) ? null : n;
  };
  const abs = h => { try { return new URL(h, location.href).href.split('#')[0]; } catch { return null; } };
  const OLD_HINT = /(old|before|was|strike|crossed|pvpr|pvp|previous|anterior|original|reference|tachad|list-price|rrp)/i;

  // 1) JSON-LD
  const ld = [];
  const walk = o => {
    if (!o || typeof o !== 'object') return;
    if (Array.isArray(o)) return o.forEach(walk);
    const t = [].concat(o['@type'] || []);
    if (t.includes('Product') && o.name) {
      let off = [].concat(o.offers || [])[0] || {};
      let price = off.price ?? off.lowPrice ?? (off.priceSpecification || {}).price;
      const img = [].concat(o.image || [])[0];
      ld.push({title: o.name, url: abs(o.url || off.url || ''), price: price != null ? parseFloat(String(price).replace(',', '.')) : null,
               old: off.highPrice && off.lowPrice == null ? parseFloat(off.highPrice) : null,
               image: typeof img === 'string' ? img : (img && img.url) || ''});
    }
    if (o.item) walk(o.item);
    for (const k of ['itemListElement', '@graph', 'mainEntity']) if (o[k]) walk(o[k]);
  };
  document.querySelectorAll('script[type="application/ld+json"]').forEach(s => { try { walk(JSON.parse(s.textContent)); } catch {} });

  // 2) tarjetas del DOM: precios por tarjeta (actual + tachado)
  const isStruck = el => {
    for (let e = el, i = 0; e && i < 3; e = e.parentElement, i++) {
      if (['S', 'DEL', 'STRIKE'].includes(e.tagName)) return true;
      const cs = getComputedStyle(e);
      if (cs.textDecorationLine && cs.textDecorationLine.includes('line-through')) return true;
      if (OLD_HINT.test((e.className && e.className.baseVal !== undefined ? e.className.baseVal : e.className) || '') ||
          OLD_HINT.test(e.getAttribute('data-testid') || '')) return true;
    }
    return false;
  };
  const hasPrice = t => { PRICE_RE.lastIndex = 0; return PRICE_RE.test(t || ''); };
  const pricesIn = card => {
    const out = [];
    for (const el of card.querySelectorAll('*')) {
      const t = el.textContent;
      if (!t || t.length > 40 || !hasPrice(t)) continue;
      // el elemento más pequeño que contiene el precio completo
      if ([...el.children].some(c => hasPrice(c.textContent))) continue;
      // cuotas / precio por unidad no son el precio del producto
      const after = (el.nextSibling ? el.nextSibling.textContent : '').slice(0, 15);
      if (/mes|cuota|\/\s*(kg|l|ud|unidad)|por (kg|litro|unidad)/i.test(t) ||
          /^\s*(\/\s*mes|al mes|\/\s*(kg|l|ud|unidad)|por (kg|litro|unidad))/i.test(after)) continue;
      PRICE_RE.lastIndex = 0;
      const m = PRICE_RE.exec(t);
      const v = toNum(m[1] || m[2]);
      if (v && v > 0 && v < 100000) out.push({v, old: isStruck(el)});
    }
    const seen = new Set();
    return out.filter(p => { const k = p.v + '|' + p.old; if (seen.has(k)) return false; seen.add(k); return true; });
  };
  const cardOf = a => {
    // empieza en el propio enlace (muchas tiendas meten toda la tarjeta dentro del <a>)
    for (let e = a, i = 0; e && i < 8; e = e.parentElement, i++) {
      const len = e.innerText ? e.innerText.length : 0;
      if (len > 2500) return null;
      if (/\d\s*€|€\s*\d/.test(e.innerText || '')) {
        // no subir a un contenedor que agrupe varios productos
        const links = new Set([...e.querySelectorAll('a[href]')].map(x => abs(x.getAttribute('href'))));
        if (links.size > 6) return null;
        return e;
      }
    }
    return null;
  };
  const dom = new Map();
  for (const a of document.querySelectorAll('a[href]')) {
    const url = abs(a.getAttribute('href')); if (!url || url === location.href) continue;
    const title = (a.getAttribute('title') || a.getAttribute('aria-label') || a.innerText || '').trim().split('\n').sort((x, y) => y.length - x.length)[0] || '';
    const card = cardOf(a); if (!card) continue;
    const ps = pricesIn(card); if (!ps.length) continue;
    const cur = ps.filter(p => !p.old).map(p => p.v);
    const struck = ps.filter(p => p.old).map(p => p.v);
    const price = cur.length ? Math.min(...cur) : Math.min(...ps.map(p => p.v));
    const others = (struck.length ? struck : cur).filter(v => v > price);
    const old = others.length ? Math.max(...others) : null;
    const img = card.querySelector('img');
    const prev = dom.get(url);
    if (!prev || (title.length > prev.title.length)) dom.set(url, {title, url, price, old, image: img ? (img.currentSrc || img.src || '') : ''});
  }

  // 3) fusionar: JSON-LD manda en título/URL/precio; el DOM aporta el tachado
  const results = [];
  const byPath = u => { try { return new URL(u).pathname.replace(/\/$/, ''); } catch { return u; } };
  const domByPath = new Map([...dom.values()].map(d => [byPath(d.url), d]));
  for (const p of ld) {
    if (!p.url || p.price == null) continue;
    const d = domByPath.get(byPath(p.url));
    let old = p.old || (d && d.old && d.old > p.price ? d.old : null);
    results.push({...p, old, image: p.image || (d && d.image) || ''});
  }
  if (results.length < 3) {
    const have = new Set(results.map(r => byPath(r.url)));
    for (const d of dom.values()) if (!have.has(byPath(d.url)) && d.title.length >= 12) results.push(d);
  }
  return results.slice(0, 40);
}
"""

AMAZON_JS = r"""
() => {
  const toNum = s => { if (!s) return null; s = s.replace(/[^\d,.]/g, ''); if (s.includes(',')) s = s.replace(/\./g, '').replace(',', '.'); const n = parseFloat(s); return isNaN(n) ? null : n; };
  return [...document.querySelectorAll("div[data-component-type='s-search-result'][data-asin]")]
    .filter(c => c.dataset.asin)
    .map(c => {
      const title = (c.querySelector('h2 span') || c.querySelector('h2') || {}).textContent?.trim() || '';
      const price = toNum((c.querySelector('.a-price:not(.a-text-price) .a-offscreen') || {}).textContent);
      const old = toNum((c.querySelector('.a-price.a-text-price .a-offscreen') || {}).textContent);
      const sponsored = !!c.querySelector('.puis-sponsored-label-text, [aria-label*="patrocinad" i]');
      return {title, url: 'https://www.amazon.es/dp/' + c.dataset.asin, price, old: old && old > price ? old : null,
              image: (c.querySelector('img.s-image') || {}).src || '', sponsored};
    })
    .filter(p => p.title && p.price && !p.sponsored);
}
"""


# ───────────────────── motor ─────────────────────

class StoreScanner:
    def __init__(self, headless: bool = True):
        self.headless = headless
        self._pw = None
        self.browser: Browser | None = None
        self.lock = asyncio.Lock()
        self.health: dict[str, str] = {}

    async def start(self):
        if self.browser:
            return
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch(
            headless=self.headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])

    async def close(self):
        if self.browser:
            await self.browser.close()
        if self._pw:
            await self._pw.stop()
        self.browser = self._pw = None

    async def search(self, store: Store, query: str) -> list[Product]:
        await self.start()
        ctx = await self.browser.new_context(
            user_agent=UA, locale="es-ES", timezone_id="Europe/Madrid",
            viewport={"width": 1366, "height": 900},
            extra_http_headers={"Accept-Language": "es-ES,es;q=0.9"})
        await ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        page = await ctx.new_page()
        # menos peso y menos huella: no cargar vídeo ni fuentes
        await page.route(re.compile(r".*\.(mp4|webm|woff2?|ttf)(\?.*)?$"), lambda r: r.abort())
        url = store.search.format(q=quote_plus(query))
        try:
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            status = resp.status if resp else 0
            for sel in store.cookie_btn:
                try:
                    btn = page.locator(sel).first
                    if await btn.is_visible(timeout=400):
                        await btn.click(timeout=1500)
                        break
                except Exception:
                    pass
            if store.wait_for:
                try:
                    await page.wait_for_selector(store.wait_for, timeout=12000)
                except Exception:
                    pass
            else:
                try:
                    await page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
                    pass
            await page.mouse.wheel(0, 2500)      # dispara carga perezosa
            await page.wait_for_timeout(1200)
            raw = await page.evaluate(AMAZON_JS if store.special == "amazon" else GENERIC_JS)
            body = (await page.inner_text("body"))[:3000].lower()
            if not raw:
                blocked = status in (403, 429, 503) or any(w in body for w in (
                    "captcha", "robot", "access denied", "acceso denegado", "unusual traffic",
                    "verifica que eres", "pardon our interruption"))
                self.health[store.key] = f"bloqueado ({status})" if blocked else "sin resultados"
            else:
                self.health[store.key] = f"ok ({len(raw)})"
            # una entrada por producto (sin query string), quedándonos con el precio más bajo
            best: dict[str, Product] = {}
            for r in raw:
                if not r.get("price") or not r.get("url"):
                    continue
                p = Product(store.name, r["title"].strip()[:200], r["url"], float(r["price"]),
                            float(r["old"]) if r.get("old") else None, r.get("image") or "")
                if p.pid not in best or p.price < best[p.pid].price:
                    best[p.pid] = p
            return list(best.values())
        except Exception as e:
            self.health[store.key] = f"error: {type(e).__name__}"
            log.warning("%s falló: %s", store.name, e)
            return []
        finally:
            await ctx.close()

    async def search_many(self, query: str, keys: list[str] | None = None,
                          delay: tuple[float, float] = (1.5, 4.0)) -> list[Product]:
        """Busca en varias tiendas, una detrás de otra (más discreto que en paralelo)."""
        out = []
        async with self.lock:
            for k in keys or list(STORES):
                if k in STORES:
                    out += await self.search(STORES[k], query)
                    await asyncio.sleep(random.uniform(*delay))
        return out


PRODUCT_JS = r"""
() => {
  const toNum = s => { if (s == null) return null; s = String(s).replace(/[^\d,.]/g, '');
    if (s.includes(',')) s = s.replace(/\./g, '').replace(',', '.'); const n = parseFloat(s); return isNaN(n) ? null : n; };
  let out = {title: '', price: null, old: null, image: ''};
  const walk = o => { if (!o || typeof o !== 'object' || out.price) return; if (Array.isArray(o)) return o.forEach(walk);
    const t = [].concat(o['@type'] || []);
    if (t.includes('Product') && o.name) {
      const off = [].concat(o.offers || [])[0] || {};
      const p = off.price ?? off.lowPrice ?? (off.priceSpecification || {}).price;
      if (p != null) { out.title = o.name; out.price = toNum(p);
        const img = [].concat(o.image || [])[0]; out.image = typeof img === 'string' ? img : (img && img.url) || ''; }
    }
    for (const k of ['@graph', 'mainEntity', 'itemListElement', 'item']) if (o[k]) walk(o[k]); };
  document.querySelectorAll('script[type="application/ld+json"]').forEach(s => { try { walk(JSON.parse(s.textContent)); } catch {} });
  // Amazon
  const az = document.querySelector('#productTitle');
  if (az) {
    out.title = az.textContent.trim();
    out.price = toNum((document.querySelector('#corePrice_feature_div .a-offscreen, #corePriceDisplay_desktop_feature_div .a-price:not(.a-text-price) .a-offscreen, .a-price.aok-align-center .a-offscreen') || {}).textContent) || out.price;
    out.old = toNum((document.querySelector('#corePriceDisplay_desktop_feature_div .a-price.a-text-price .a-offscreen, .basisPrice .a-offscreen') || {}).textContent);
    out.image = (document.querySelector('#landingImage') || {}).src || out.image;
  }
  const meta = n => (document.querySelector(`meta[property="${n}"], meta[name="${n}"], meta[itemprop="${n}"]`) || {}).content;
  out.title = out.title || meta('og:title') || document.title;
  out.price = out.price || toNum(meta('product:price:amount') || meta('price') || (document.querySelector('[itemprop=price]') || {}).textContent);
  out.image = out.image || meta('og:image') || '';
  if (!out.old) {
    const s = document.querySelector('s, del, [class*="crossed" i], [class*="old-price" i], [class*="strike" i]');
    const v = s && toNum(s.textContent); if (v && out.price && v > out.price) out.old = v;
  }
  return out;
}
"""

_DOMAINS = {"amazon.": "amazon", "pccomponentes.": "pccomponentes", "mediamarkt.": "mediamarkt",
            "elcorteingles.": "elcorteingles", "decathlon.": "decathlon", "zalando.": "zalando"}


def store_from_url(url: str) -> str:
    host = re.sub(r"^https?://", "", url).split("/")[0].lower()
    for frag, key in _DOMAINS.items():
        if frag in host:
            return STORES[key].name
    return host.replace("www.", "").split(".")[0].capitalize()


def canonical_url(url: str) -> str:
    """Misma forma de URL que usa el rastreo, para cruzar con el histórico."""
    m = re.search(r"amazon\.[a-z.]+/(?:.*/)?(?:dp|gp/product)/([A-Z0-9]{10})", url)
    if m:
        return f"https://www.amazon.es/dp/{m.group(1)}"
    return url.split("#")[0]


async def read_product(scanner: "StoreScanner", url: str) -> Product | None:
    await scanner.start()
    async with scanner.lock:
        ctx = await scanner.browser.new_context(user_agent=UA, locale="es-ES", timezone_id="Europe/Madrid",
                                                viewport={"width": 1366, "height": 900})
        await ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        page = await ctx.new_page()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            for sel in Store("x", "x", "").cookie_btn:
                try:
                    b = page.locator(sel).first
                    if await b.is_visible(timeout=300):
                        await b.click(timeout=1500)
                        break
                except Exception:
                    pass
            try:
                await page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            r = await page.evaluate(PRODUCT_JS)
        except Exception as e:
            log.warning("read_product %s falló: %s", url, e)
            return None
        finally:
            await ctx.close()
    if not r or not r.get("price"):
        return None
    return Product(store_from_url(url), (r["title"] or "").strip()[:200], canonical_url(url),
                   float(r["price"]), float(r["old"]) if r.get("old") else None, r.get("image") or "")


def _n(s: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c)).lower()


def relevant(p: Product, query: str) -> bool:
    """Todas las palabras de la búsqueda (sin tildes) tienen que estar en el título."""
    t = _n(p.title).replace("-", "")
    return all(w.replace("-", "") in t for w in _n(query).split() if len(w) > 1)


_UNITS = re.compile(r"^\d+([.,]\d+)?(gb|tb|mb|mm|cm|m|hz|w|kg|g|ml|l|mah|v|ms|k|p|x|pulgadas|\"|”)?$", re.I)
_STOP = {"de", "del", "la", "el", "los", "las", "con", "para", "y", "en", "por", "a", "un", "una",
         "estudiantes", "oferta", "pack", "nuevo", "nueva", "-", "|"}


def comparison_query(title: str) -> str:
    """Saca una búsqueda corta y precisa de un título largo: los códigos de modelo
    (letras + números) identifican el producto mucho mejor que la descripción."""
    words = [w.strip(".-,") for w in re.findall(r"[0-9A-Za-zÀ-ÿ][\w\-+.]*", title)]
    words = [w for w in words if w]
    spec = re.compile(r"^(\d+[A-Za-z]{1,4}|(ip|usb|wifi|bt|pcie|ddr|hdmi|dp|lpddr)[\w.\-]*)$", re.I)
    idx = [i for i, w in enumerate(words)
           if re.search(r"\d", w) and re.search(r"[A-Za-z]", w) and len(w) >= 4
           and not _UNITS.match(w) and not spec.match(w)]
    idx = list(dict.fromkeys(idx))[:2]
    if idx:
        if len(idx) == 1 and len(words[idx[0]]) < 5 and idx[0] > 0:
            return f"{words[idx[0] - 1]} {words[idx[0]]}"     # p. ej. «GIGABYTE B650»
        return " ".join(words[i] for i in idx)
    return " ".join([w for w in words if _n(w) not in _STOP][:3])


async def _cli():
    logging.basicConfig(level=logging.INFO)
    query = sys.argv[1] if len(sys.argv) > 1 else "monitor oled"
    keys = sys.argv[2:] or None
    sc = StoreScanner(headless="--ver" not in sys.argv)
    try:
        res = await sc.search_many(query, keys, delay=(0.5, 1))
    finally:
        await sc.close()
    res = [p for p in res if relevant(p, query)]
    for p in sorted(res, key=lambda p: p.price):
        d = f"  -{p.discount}% (antes {p.old_price:.2f})" if p.discount else ""
        print(f"{p.price:9.2f} €  {p.store:15} {p.title[:70]}{d}")
    print("\nEstado:", sc.health)


if __name__ == "__main__":
    asyncio.run(_cli())
