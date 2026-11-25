"""
Escaparate: genera una imagen tipo catálogo (cuadrícula de tarjetas) con las
mejores ofertas, para mandarla como foto por Telegram.
"""

import asyncio
import io
import os
from dataclasses import dataclass
from datetime import datetime

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

COLS, CARD_W, CARD_H, IMG_H, GAP, PAD, HEADER = 3, 400, 540, 300, 22, 34, 120
BG = (14, 15, 18)
CARD = (255, 255, 255)
INK = (24, 24, 27)
MUTED = (113, 113, 122)
HOT = (234, 88, 12)       # naranja Chollometro
DEAL = (22, 163, 74)      # verde descuento
LIME = (190, 242, 100)

_FONT_CANDIDATES = {
    "black": ["ariblk.ttf", "seguibl.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "bold": ["arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "reg": ["arial.ttf", "segoeui.ttf", "DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
}


def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    for name in _FONT_CANDIDATES[kind]:
        for path in (name, os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts", name)):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


@dataclass
class Card:
    title: str
    price: str
    store: str
    badge: str            # "523°" o "-35%"
    badge_color: tuple
    old_price: str = ""
    image: str = ""


async def _fetch(client: httpx.AsyncClient, url: str) -> Image.Image | None:
    if not url:
        return None
    try:
        r = await client.get(url, timeout=10)
        r.raise_for_status()
        return Image.open(io.BytesIO(r.content)).convert("RGB")
    except Exception:
        return None


def _wrap(draw: ImageDraw.ImageDraw, text: str, f, width: int, lines: int) -> list[str]:
    words, out, cur = text.split(), [], ""
    for w in words:
        test = f"{cur} {w}".strip()
        if draw.textlength(test, font=f) <= width:
            cur = test
        else:
            out.append(cur)
            cur = w
            if len(out) == lines:
                break
    if len(out) < lines and cur:
        out.append(cur)
    if len(out) == lines and " ".join(out) != text:
        last = out[-1]
        while last and draw.textlength(last + "…", font=f) > width:
            last = last[:-1]
        out[-1] = last.rstrip() + "…"
    return out


def _rounded(size, radius, color):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius, fill=255)
    return m


async def render(cards: list[Card], title: str = "Escaparate de ofertas") -> bytes:
    cards = cards[:12]
    rows = max(1, -(-len(cards) // COLS))
    W = PAD * 2 + COLS * CARD_W + (COLS - 1) * GAP
    H = HEADER + PAD + rows * CARD_H + (rows - 1) * GAP
    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)

    d.text((PAD, 30), title, font=font("bold", 44), fill=(255, 255, 255))
    d.text((PAD, 84), datetime.now().strftime("%d/%m/%Y · %H:%M") + "  ·  CholloBot",
           font=font("reg", 22), fill=(161, 161, 170))
    d.rectangle((W - PAD - 120, 44, W - PAD, 52), fill=LIME)

    async with httpx.AsyncClient(follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 CholloBot"}) as client:
        imgs = await asyncio.gather(*[_fetch(client, c.image) for c in cards])

    f_badge, f_price = font("bold", 26), font("bold", 40)
    f_old, f_store, f_title = font("reg", 22), font("bold", 20), font("reg", 22)

    for i, (c, im) in enumerate(zip(cards, imgs)):
        x = PAD + (i % COLS) * (CARD_W + GAP)
        y = HEADER + (i // COLS) * (CARD_H + GAP)
        card = Image.new("RGB", (CARD_W, CARD_H), CARD)
        cd = ImageDraw.Draw(card)
        if im:
            im = ImageOps.contain(im, (CARD_W - 40, IMG_H - 30))
            card.paste(im, ((CARD_W - im.width) // 2, 15 + (IMG_H - 30 - im.height) // 2))
        else:
            cd.rectangle((20, 15, CARD_W - 20, IMG_H - 15), fill=(244, 244, 245))
            cd.text((CARD_W // 2, IMG_H // 2), "sin imagen", font=f_old, fill=MUTED, anchor="mm")

        bw = cd.textlength(c.badge, font=f_badge) + 28
        cd.rounded_rectangle((14, 14, 14 + bw, 58), 22, fill=c.badge_color)
        cd.text((14 + bw / 2, 36), c.badge, font=f_badge, fill=(255, 255, 255), anchor="mm")

        ty = IMG_H + 8
        fp = f_price
        for size in (40, 34, 30, 26):
            fp = font("bold", size)
            need = cd.textlength(c.price, font=fp) + (14 + cd.textlength(c.old_price, font=f_old) if c.old_price else 0)
            if need <= CARD_W - 44:
                break
        f_price_used = fp
        cd.text((22, ty + (40 - fp.size) // 2), c.price, font=fp, fill=INK)
        if c.old_price:
            px = 22 + cd.textlength(c.price, font=f_price_used) + 14
            cd.text((px, ty + 14), c.old_price, font=f_old, fill=MUTED)
            ow = cd.textlength(c.old_price, font=f_old)
            cd.line((px, ty + 27, px + ow, ty + 27), fill=MUTED, width=2)
        cd.text((22, ty + 56), c.store.upper()[:28], font=f_store, fill=HOT)
        for j, line in enumerate(_wrap(cd, c.title, f_title, CARD_W - 44, 4)):
            cd.text((22, ty + 88 + j * 30), line, font=f_title, fill=INK)

        canvas.paste(card, (x, y), _rounded(card.size, 22, CARD))

    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=88, optimize=True)
    return buf.getvalue()


# ───────────────────── tarjeta individual por oferta ─────────────────────

THEMES = {
    # (color fuerte, color claro, tinte de fondo)
    "hot":   ((234, 88, 12), (251, 146, 60), (255, 237, 213)),    # Chollometro
    "store": ((109, 40, 217), (139, 92, 246), (237, 233, 254)),   # rastreo en tiendas
    "min":   ((22, 163, 74), (74, 222, 128), (220, 252, 231)),    # mínimo histórico
}


def _gradient(size, c1, c2, horizontal=True):
    w, h = size
    g = Image.new("RGB", size)
    px = g.load()
    n = w if horizontal else h
    for i in range(n):
        t = i / max(1, n - 1)
        col = tuple(int(c1[k] + (c2[k] - c1[k]) * t) for k in range(3))
        if horizontal:
            for y in range(h):
                px[i, y] = col
        else:
            for x in range(w):
                px[x, i] = col
    return g


def _shadow_box(base: Image.Image, box, radius, fill, shadow=(0, 0, 0, 40)):
    x0, y0, x1, y1 = box
    sh = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x0 + 4, y0 + 8, x1 + 4, y1 + 8), radius, fill=shadow)
    from PIL import ImageFilter
    sh = sh.filter(ImageFilter.GaussianBlur(10))
    base.alpha_composite(sh)
    if isinstance(fill, Image.Image):
        m = _rounded((x1 - x0, y1 - y0), radius, None)
        base.paste(fill, (x0, y0), m)
    else:
        ImageDraw.Draw(base).rounded_rectangle(box, radius, fill=fill)


def _fit(draw, text, kind, max_w, start, minimum=20):
    size = start
    while size > minimum:
        f = font(kind, size)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 2
    return font(kind, minimum)


def _bars_icon(d, x, y, color):
    for i, h in enumerate((10, 18, 26)):
        d.rounded_rectangle((x + i * 10, y + 26 - h, x + i * 10 + 6, y + 26), 2, fill=color)


async def deal_card(*, image_url: str, price: str, old_price: str = "", saving: str = "",
                    pct: str = "", store: str = "", theme: str = "hot",
                    left_label: str = "Precio anterior", right_label: str = "Precio actual",
                    temp: str = "", ribbon: str = "") -> bytes:
    """Tarjeta 1000x1080 estilo «precio antes / ahora / ahorro»."""
    strong, light, tint = THEMES.get(theme, THEMES["hot"])
    W, H = 1000, 1080
    # fondo blanco con dos manchas de color suaves
    from PIL import ImageFilter
    bg = Image.new("RGB", (W, H), (255, 255, 255))
    bd = ImageDraw.Draw(bg)
    bd.ellipse((-260, -320, 420, 300), fill=tint)
    bd.ellipse((640, 380, 1260, 980), fill=tint)
    img = bg.filter(ImageFilter.GaussianBlur(50)).convert("RGBA")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((10, 10, W - 10, H - 10), 34, outline=strong, width=8)

    # foto del producto
    async with httpx.AsyncClient(follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 CholloBot"}) as c:
        pic = await _fetch(c, image_url)
    area = (60, 50, W - 60, 560)
    if pic:
        pic = ImageOps.contain(pic, (area[2] - area[0], area[3] - area[1]))
        # quita el blanco puro para que se funda con el fondo
        rgba = pic.convert("RGBA")
        px = rgba.load()
        for yy in range(rgba.height):
            for xx in range(rgba.width):
                r, g, b, a = px[xx, yy]
                if r > 245 and g > 245 and b > 245:
                    px[xx, yy] = (r, g, b, 0)
        img.alpha_composite(rgba, ((W - pic.width) // 2, area[1] + (area[3] - area[1] - pic.height) // 2))
    else:
        d.text((W // 2, 300), "sin imagen", font=font("reg", 34), fill=MUTED, anchor="mm")

    # pastilla de tienda (arriba derecha) y cinta (arriba izquierda)
    if store:
        f = font("bold", 30)
        tw = d.textlength(store, font=f)
        d.rounded_rectangle((W - 60 - tw - 40, 44, W - 60, 96), 26, fill=(24, 24, 27))
        d.text((W - 60 - tw / 2 - 20, 70), store, font=f, fill=(255, 255, 255), anchor="mm")
    if ribbon:
        f = font("bold", 30)
        tw = d.textlength(ribbon, font=f)
        d.rounded_rectangle((52, 44, 52 + tw + 40, 96), 26, fill=strong)
        d.text((72 + tw / 2, 70), ribbon, font=f, fill=(255, 255, 255), anchor="mm")

    # caja izquierda: precio anterior (o temperatura)
    L = (50, 600, 380, 820)
    _shadow_box(img, L, 26, (255, 255, 255, 255))
    d = ImageDraw.Draw(img)
    _bars_icon(d, L[0] + 28, L[1] + 30, strong)
    d.text((L[0] + 72, L[1] + 44), left_label, font=_fit(d, left_label, "bold", 230, 30), fill=INK, anchor="lm")
    left_val = old_price or temp or "—"
    fv = _fit(d, left_val, "black", L[2] - L[0] - 50, 70)
    cy = L[1] + 140
    d.text(((L[0] + L[2]) // 2, cy), left_val, font=fv, fill=(161, 161, 170) if old_price else strong, anchor="mm")
    if old_price:
        tw = d.textlength(left_val, font=fv)
        x0 = (L[0] + L[2]) / 2 - tw / 2 - 8
        d.line((x0, cy + 20, x0 + tw + 16, cy - 6), fill=(220, 38, 38), width=7)

    # caja derecha: precio actual (degradado del tema)
    R = (400, 590, 950, 830)
    grad = _gradient((R[2] - R[0], R[3] - R[1]), light, strong).convert("RGBA")
    _shadow_box(img, R, 30, grad, shadow=strong + (90,))
    d = ImageDraw.Draw(img)
    d.text((R[0] + 46, R[1] + 52), right_label, font=font("bold", 36), fill=(255, 255, 255), anchor="lm")
    fp = _fit(d, price, "black", R[2] - R[0] - 70, 120)
    d.text(((R[0] + R[2]) // 2, R[1] + 150), price, font=fp, fill=(255, 255, 255), anchor="mm")

    # caja de ahorro
    if saving or pct:
        S = (190, 860, 810, 1020)
        _shadow_box(img, S, 28, (255, 255, 255, 255))
        d = ImageDraw.Draw(img)
        # icono etiqueta
        d.rounded_rectangle((S[0] + 40, S[1] + 26, S[0] + 78, S[1] + 56), 6, outline=strong, width=5)
        d.ellipse((S[0] + 64, S[1] + 34, S[0] + 72, S[1] + 42), fill=strong)
        d.text((S[0] + 100, S[1] + 42), "Ahorro", font=font("bold", 34), fill=INK, anchor="lm")
        fpct = font("black", 54)
        pw = d.textlength(pct, font=fpct) + 50 if pct else 0
        px0 = S[2] - 40 - pw
        if saving:
            fs = _fit(d, saving, "black", px0 - (S[0] + 50) - 20, 74)
            d.text((S[0] + 50, S[1] + 112), saving, font=fs, fill=strong, anchor="lm")
        if pct:
            d.rounded_rectangle((px0, S[1] + 76, S[2] - 40, S[1] + 148), 36, fill=tint)
            d.text((px0 + pw / 2, S[1] + 112), pct, font=fpct, fill=strong, anchor="mm")
    elif temp:
        S = (190, 870, 810, 1010)
        _shadow_box(img, S, 28, (255, 255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text(((S[0] + S[2]) // 2, S[1] + 48), "Valorada por la comunidad", font=font("bold", 32),
               fill=MUTED, anchor="mm")
        d.text(((S[0] + S[2]) // 2, S[1] + 100), f"{temp} en Chollometro", font=font("black", 46),
               fill=strong, anchor="mm")

    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=90, optimize=True)
    return buf.getvalue()


# ───────────────────── «Radar»: tarjeta estilo terminal de bolsa ─────────────────────

R_BG = (10, 12, 15)
R_PANEL = (20, 23, 28)
R_GRID = (28, 32, 38)
R_LINE = (44, 49, 57)
R_TXT = (232, 234, 237)
R_DIM = (128, 134, 144)
R_LIME = (181, 242, 61)
R_GREEN = (52, 211, 153)
R_AMBER = (251, 191, 36)
R_RED = (248, 113, 113)

_FONT_CANDIDATES["mono"] = ["consola.ttf", "CascadiaMono.ttf", "DejaVuSansMono.ttf",
                            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]
_FONT_CANDIDATES["monob"] = ["consolab.ttf", "CascadiaMono.ttf", "DejaVuSansMono-Bold.ttf",
                             "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"]

TICKERS = {"amazon": "AMZN", "pccomponentes": "PCC", "mediamarkt": "MMKT",
           "el corte ingles": "ECI", "el corte inglés": "ECI", "decathlon": "DECA",
           "zalando": "ZAL", "aliexpress": "ALI", "miravia": "MIRV", "carrefour": "CRF",
           "fnac": "FNAC", "nike": "NKE", "steam": "STM", "epic games": "EPIC"}

SIGNALS = {  # texto, color
    "fuerte": ("COMPRA FUERTE", R_LIME),
    "compra": ("COMPRA", R_GREEN),
    "vigilar": ("VIGILAR", R_AMBER),
    "neutral": ("NEUTRAL", R_DIM),
    "error": ("ERROR DE PRECIO", (255, 77, 109)),
    "promo": ("PROMO", (96, 165, 250)),
    "noverif": ("SIN VERIFICAR", R_AMBER),
}


def ticker(store: str) -> str:
    s = (store or "").strip().lower()
    if s in TICKERS:
        return TICKERS[s]
    letters = "".join(ch for ch in s.upper() if ch.isalnum())
    return (letters[:4] or "N/D")


def _sparkline(d, box, values, color):
    x0, y0, x1, y1 = box
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    pts = [(x0 + i * (x1 - x0) / max(1, len(values) - 1),
            y1 - (v - lo) / span * (y1 - y0)) for i, v in enumerate(values)]
    # relleno bajo la curva
    poly = pts + [(pts[-1][0], y1), (pts[0][0], y1)]
    d.polygon(poly, fill=color + (38,))
    d.line(pts, fill=color, width=5, joint="curve")
    lx, ly = pts[-1]
    d.ellipse((lx - 10, ly - 10, lx + 10, ly + 10), fill=color)
    return lo, hi


async def radar_card(*, image_url: str, title: str, price: str, store: str,
                     signal: str = "compra", change_pct: float | None = None,
                     old_price: str = "", history: list[float] | None = None,
                     temp: int | None = None, stats: list[tuple[str, str]] | None = None,
                     source: str = "", compare: list[tuple[str, str, bool]] | None = None,
                     note: str = "") -> bytes:
    """compare: [(tienda, precio, es_esta_tienda)] · note: texto si no hay histórico ni comparación."""
    W, H = 1080, 1350
    img = Image.new("RGB", (W, H), R_BG)
    d = ImageDraw.Draw(img, "RGBA")
    sig_txt, sig_col = SIGNALS.get(signal, SIGNALS["compra"])

    # cuadrícula de fondo tipo papel milimetrado
    for gx in range(0, W, 54):
        d.line((gx, 0, gx, H), fill=R_GRID, width=1)
    for gy in range(0, H, 54):
        d.line((0, gy, W, gy), fill=R_GRID, width=1)

    f_mono, f_monob = font("mono", 26), font("monob", 26)

    # barra superior
    d.rectangle((0, 0, W, 78), fill=R_PANEL)
    d.ellipse((40, 27, 64, 51), fill=R_LIME)
    d.text((80, 39), "RADAR DE CHOLLOS", font=font("monob", 30), fill=R_TXT, anchor="lm")
    d.text((W - 40, 39), datetime.now().strftime("%d/%m %H:%M CET"), font=f_mono, fill=R_DIM, anchor="rm")
    d.line((0, 78, W, 78), fill=R_LINE, width=2)

    # fila ticker + señal
    tk = ticker(store)
    f_tk = font("monob", 54)
    d.text((40, 140), tk, font=f_tk, fill=R_TXT, anchor="lm")
    tkw = d.textlength(tk, font=f_tk)
    d.text((40 + tkw + 22, 128), (store or "")[:24], font=font("bold", 28), fill=R_TXT, anchor="lm")
    d.text((40 + tkw + 22, 160), source[:34], font=font("mono", 22), fill=R_DIM, anchor="lm")
    f_sig = font("monob", 30)
    sw = d.textlength(sig_txt, font=f_sig) + 74
    d.rounded_rectangle((W - 40 - sw, 108, W - 40, 172), 14, fill=sig_col + (34,), outline=sig_col, width=3)
    d.polygon([(W - 40 - sw + 24, 152), (W - 40 - sw + 38, 128), (W - 40 - sw + 52, 152)], fill=sig_col)
    d.text((W - 40 - sw + 64, 140), sig_txt, font=f_sig, fill=sig_col, anchor="lm")

    # panel de producto (blanco, para que las fotos de tienda queden limpias)
    P = (40, 200, W - 40, 640)
    d.rounded_rectangle(P, 26, fill=(246, 247, 249))
    async with httpx.AsyncClient(follow_redirects=True,
                                 headers={"User-Agent": "Mozilla/5.0 CholloBot"}) as c:
        pic = await _fetch(c, image_url)
    if pic:
        pic = ImageOps.contain(pic, (P[2] - P[0] - 80, P[3] - P[1] - 60))
        img.paste(pic, ((P[0] + P[2] - pic.width) // 2, (P[1] + P[3] - pic.height) // 2))
    else:
        d.text(((P[0] + P[2]) // 2, (P[1] + P[3]) // 2), "[ sin imagen ]", font=font("mono", 32),
               fill=(160, 160, 160), anchor="mm")
    d = ImageDraw.Draw(img, "RGBA")

    # título
    ft = font("bold", 34)
    for j, line in enumerate(_wrap(d, title, ft, W - 80, 2)):
        d.text((40, 672 + j * 44), line, font=ft, fill=R_TXT)

    # cotización: precio + variación
    y = 790
    d.text((40, y), "PRECIO", font=f_mono, fill=R_DIM)
    fp = _fit(d, price, "black", 560, 118)
    d.text((36, y + 30), price, font=fp, fill=R_LIME)
    if change_pct is not None:
        ch = f"▼ {abs(change_pct):.1f}%".replace(".", ",")
        pc = R_AMBER if signal == "noverif" else sig_col if signal == "error" else R_GREEN
        fc = font("monob", 46)
        cw = d.textlength(ch, font=fc) + 40
        d.rounded_rectangle((W - 40 - cw, y + 44, W - 40, y + 112), 14, fill=pc + (40,))
        d.text((W - 40 - cw / 2, y + 78), ch, font=fc, fill=pc, anchor="mm")
        if signal == "noverif":
            d.text((W - 40 - cw / 2, y + 30), "según tienda", font=font("mono", 20), fill=R_AMBER, anchor="mm")
        if old_price:
            fo = font("mono", 30)
            d.text((W - 40, y + 140), old_price, font=fo, fill=R_DIM, anchor="rm")
            ow = d.textlength(old_price, font=fo)
            d.line((W - 40 - ow - 4, y + 140, W - 36, y + 140), fill=R_RED, width=3)
    elif temp is not None:
        ft2 = font("monob", 46)
        tt = f"{temp}°"
        tw = d.textlength(tt, font=ft2) + 40
        col = R_LIME if temp >= 500 else R_GREEN if temp >= 200 else R_AMBER
        d.rounded_rectangle((W - 40 - tw, y + 44, W - 40, y + 112), 14, fill=col + (40,))
        d.text((W - 40 - tw / 2, y + 78), tt, font=ft2, fill=col, anchor="mm")
        d.text((W - 40, y + 140), "temperatura", font=font("mono", 26), fill=R_DIM, anchor="rm")

    # gráfico: histórico de precio o medidor de temperatura
    G = (40, 975, W - 40, 1150)
    d.rounded_rectangle(G, 18, fill=R_PANEL, outline=R_LINE, width=2)
    if history and len(history) >= 3:
        d.text((G[0] + 24, G[1] + 18), f"HISTÓRICO DE PRECIO · {len(history)} lecturas", font=font("mono", 22), fill=R_DIM)
        lo, hi = _sparkline(d, (G[0] + 30, G[1] + 58, G[2] - 150, G[3] - 22), history, R_LIME)
        fm = font("mono", 24)
        d.text((G[2] - 24, G[1] + 60), f"máx {hi:,.0f}€".replace(",", "."), font=fm, fill=R_DIM, anchor="ra")
        d.text((G[2] - 24, G[3] - 24), f"mín {lo:,.0f}€".replace(",", "."), font=fm, fill=R_DIM, anchor="rd")
    elif temp is not None:
        d.text((G[0] + 24, G[1] + 18), "TERMÓMETRO DE LA COMUNIDAD", font=font("mono", 22), fill=R_DIM)
        bx0, bx1, by = G[0] + 30, G[2] - 30, G[1] + 100
        d.rounded_rectangle((bx0, by - 16, bx1, by + 16), 16, fill=R_LINE)
        frac = max(0.03, min(1.0, temp / 1000))
        grad = _gradient((int((bx1 - bx0) * frac), 32), R_AMBER, R_LIME)
        img.paste(grad, (bx0, by - 16), _rounded(grad.size, 16, None))
        d = ImageDraw.Draw(img, "RGBA")
        for v, lab in ((0, "0°"), (0.2, "200°"), (0.5, "500°"), (1, "1000°+")):
            x = bx0 + (bx1 - bx0) * v
            d.text((x, by + 34), lab, font=font("mono", 22), fill=R_DIM,
                   anchor="la" if v == 0 else "ra" if v == 1 else "ma")
    elif compare:
        d.text((G[0] + 24, G[1] + 18), "MISMO MODELO EN OTRAS TIENDAS", font=font("mono", 22), fill=R_DIM)
        rows = compare[:4]
        colw = (G[2] - G[0] - 48) / 2
        for i, (st, pr, mine) in enumerate(rows):
            cx = G[0] + 24 + (i % 2) * colw
            cy = G[1] + 66 + (i // 2) * 48
            col = R_LIME if mine else R_TXT
            d.text((cx, cy), ("▶ " if mine else "  ") + ticker(st), font=font("monob", 30), fill=col)
            d.text((cx + colw - 30, cy), pr, font=font("mono", 30), fill=col, anchor="ra")
    else:
        d.text(((G[0] + G[2]) // 2, (G[1] + G[3]) // 2 - 16), "Sin historial suficiente",
               font=font("monob", 30), fill=R_AMBER, anchor="mm")
        d.text(((G[0] + G[2]) // 2, (G[1] + G[3]) // 2 + 26), note or "descuento según la tienda · no verificado",
               font=font("mono", 24), fill=R_DIM, anchor="mm")

    # métricas
    stats = (stats or [])[:3]
    if stats:
        cw = (W - 80 - 20 * (len(stats) - 1)) / len(stats)
        for i, (lab, val) in enumerate(stats):
            x0 = 40 + i * (cw + 20)
            d.rounded_rectangle((x0, 1172, x0 + cw, 1290), 16, fill=R_PANEL, outline=R_LINE, width=2)
            d.text((x0 + 22, 1192), lab.upper(), font=font("mono", 22), fill=R_DIM)
            d.text((x0 + 22, 1226), val, font=_fit(d, val, "monob", cw - 44, 40), fill=R_TXT)

    d.text((W // 2, 1322), "señal orientativa · el precio puede cambiar", font=font("mono", 20),
           fill=(80, 86, 96), anchor="mm")

    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=90, optimize=True)
    return buf.getvalue()
