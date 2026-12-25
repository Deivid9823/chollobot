"""Mando de CholloBot por Telegram: órdenes, botones, lo que se silencia y los dos resúmenes diarios.

Solo biblioteca estándar: en GitHub corre antes de instalar nada (`python3 mando.py`) y así contesta en segundos.
El estado vive en data/ajustes.json y data/pendientes.json (rama bot-state, PÚBLICA: nunca guardar ahí chat_id ni tokens).
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MADRID = ZoneInfo("Europe/Madrid")
log = logging.getLogger("chollobot.mando")

MENU = [
    ("busco", "Buscar algo: /busco aspiradora 100-200"),
    ("comprado", "Ya lo tengo: /comprado monitor"),
    ("silenciar", "No avisar de algo: /silenciar zapatillas"),
    ("activar", "Volver a avisar: /activar zapatillas"),
    ("resumen", "Ver ahora lo que hay en cola"),
    ("pausa", "Parar los avisos: /pausa 3d"),
    ("reanudar", "Volver a recibir avisos"),
    ("ajustes", "Ver búsquedas y silenciados"),
    ("ayuda", "Cómo se usa"),
]
AYUDA = (
    "<b>Qué puedes pedirme</b>\n"
    "/busco aspiradora 100-200 · te aviso al momento si sale en ese precio\n"
    "/comprado monitor · dejo de buscarlo y no te aviso de más\n"
    "/silenciar zapatillas · nada de eso (o <code>/silenciar zapatillas 7d</code>)\n"
    "/activar zapatillas · lo contrario\n"
    "/resumen · lo que hay en cola, ahora\n"
    "/pausa 3d · sin avisos 3 días (<code>12h</code>, o sin nada hasta /reanudar)\n"
    "/ajustes · lo que tengo apuntado\n\n"
    "Si en un resumen hay algo que no te interesa, contesta con los números: <code>3 7</code>."
)
GRUPOS = [
    ("vip", "⭐ Prioritario"), ("ropa", "👕 Ropa"), ("electronica", "💻 Electrónica"),
    ("suscripciones", "🎟️ Suscripciones"), ("viajes", "✈️ Viajes"),
]
VACIAS = set("a al con de del el en la las lo los para por que un una unos unas y o mi".split())


# ───────────────────────── texto ─────────────────────────

def norm(text: str) -> str:
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", s).strip()


def has_term(text_norm: str, term: str) -> bool:
    t = norm(term)
    if not t:
        return False
    if re.fullmatch(r"[a-z0-9]{1,8}", t):
        return re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text_norm) is not None
    return t in text_norm


def tiene_palabra(texto_norm: str, palabra: str) -> bool:
    """Palabra entera, en singular o plural."""
    p = norm(palabra)
    raiz = p[:-2] if p.endswith("es") and len(p) > 5 else p[:-1] if p.endswith("s") and len(p) > 3 else p
    formas = {p, raiz, raiz + "s", raiz + "es"}
    return any(re.search(rf"(?<![a-z0-9]){re.escape(f)}(?![a-z0-9])", texto_norm) for f in formas)


def coincide(texto: str, busqueda: str) -> bool:
    palabras = [w for w in norm(busqueda).split() if w not in VACIAS]
    t = norm(texto)
    return bool(palabras) and all(tiene_palabra(t, w) for w in palabras)


def euros(p: float | None) -> str:
    if p is None:
        return "—"
    if p == 0:
        return "GRATIS"
    return f"{p:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".").replace(",00 €", " €")


def titulo_limpio(titulo: str, largo: int = 75) -> str:
    t = re.sub(r"^\s*\[[^\]]+\]\s*", "", titulo or "")  # [SÚPER HISTÓRICO]
    t = re.sub(r"^[\W_]*(?:(?:chollazo|chollito|chollo|oferton|ofertón|ofertaza|preciazo|oferta|rebaja|descuento)(?:\s+amazon)?\b[\s:!¡-]*)?", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip() or (titulo or "").strip()
    return t if len(t) <= largo else t[:largo].rsplit(" ", 1)[0].rstrip(" .,;:-") + "…"


def huella(producto: str) -> str:
    return hashlib.sha1(producto.encode()).hexdigest()[:12]


# ───────────────────────── estado ─────────────────────────

def leer(ruta: Path, defecto: Any) -> Any:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(defecto)


def guardar(ruta: Path, datos: Any) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    tmp = ruta.with_suffix(".tmp")
    tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, ruta)


def leer_ajustes(data: Path) -> dict[str, Any]:
    base = {"offset": 0, "busco": [], "monitor": None, "silenciados": {}, "descartados": {}, "pausa": None, "resumen": None, "ultimo": []}
    return {**base, **leer(data / "ajustes.json", {})}


def _vigente(hasta: str | None, ahora: datetime) -> bool:
    return not hasta or datetime.fromisoformat(hasta) > ahora


def en_pausa(aj: dict[str, Any], ahora: datetime) -> bool:
    return aj.get("pausa") is not None and (aj["pausa"] == "" or datetime.fromisoformat(aj["pausa"]) > ahora)


def silenciados(aj: dict[str, Any], ahora: datetime) -> list[str]:
    return [t for t, hasta in aj["silenciados"].items() if _vigente(hasta, ahora)]


def esta_silenciado(texto: str, tipos: list[str], aj: dict[str, Any], ahora: datetime) -> bool:
    """Por palabras del título («zapatillas adidas») o por tipo entero («ropa», «juegos», «viajes»)."""
    tipos = [norm(t).rstrip("s") for t in tipos]
    return any(norm(s).rstrip("s") in tipos or coincide(texto, s) for s in silenciados(aj, ahora))


def aplicar(cfg: dict[str, Any], aj: dict[str, Any]) -> dict[str, Any]:
    """config.json con lo que David ha cambiado desde Telegram."""
    cfg = copy.deepcopy(cfg)
    busco = cfg.setdefault("busco", {})
    busco["lista"] = list(aj["busco"])
    if aj["monitor"] == "comprado":
        busco.pop("monitor", None)
    elif aj["monitor"] and busco.get("monitor"):
        busco["monitor"]["precio"] = aj["monitor"]
    return cfg


# ───────────────────────── resumen de las 14:00 y las 21:00 ─────────────────────────

def ultima_hora_de_resumen(ahora: datetime, horas: list[str]) -> datetime:
    local = ahora.astimezone(MADRID)
    marcas = []
    for dia in (0, 1):
        for h in horas:
            hh, mm = (int(x) for x in h.split(":"))
            marcas.append((local - timedelta(days=dia)).replace(hour=hh, minute=mm, second=0, microsecond=0))
    return max(m for m in marcas if m <= local)


def toca_resumen(aj: dict[str, Any], cfg: dict[str, Any], ahora: datetime) -> bool:
    if not aj["resumen"]:  # primera vez: empieza a contar desde ahora
        aj["resumen"] = ahora.isoformat(timespec="seconds")
        return False
    return not en_pausa(aj, ahora) and datetime.fromisoformat(aj["resumen"]) < ultima_hora_de_resumen(ahora, cfg["resumen"]["horas"])


def nota(o: dict[str, Any]) -> float:
    motivos = " ".join(o.get("motivos", []))
    base = o.get("descuento") or 0
    base += min(o.get("temperatura") or 0, 1000) / 15
    return (
        (base or 35)  # sin descuento anunciado: ha entrado por precio bajo para lo que es
        + (25 if "Mínimo histórico" in motivos else 0)
        + (25 if o.get("antes") else 0)
        + (15 if o.get("perfil") == "vip" else 0)
    )


def limpiar_pendientes(pend: list[dict[str, Any]], aj: dict[str, Any], ahora: datetime) -> list[dict[str, Any]]:
    limite = ahora - timedelta(hours=24)
    return [
        o for o in pend
        if datetime.fromisoformat(o["ts"]) >= limite and o["h"] not in aj["descartados"]
        and not esta_silenciado(o["titulo"], o.get("tipos", [o["perfil"]]), aj, ahora)
    ]


def montar_resumen(pend: list[dict[str, Any]], cfg: dict[str, Any], ahora: datetime) -> tuple[list[str], list[list[str]]]:
    """Bloques de texto HTML (cada uno, un grupo) y la lista numerada para poder contestar «3 7»."""
    tope, por_grupo = int(cfg["resumen"]["maximo"]), int(cfg["resumen"]["maximo_por_grupo"])
    elegidas, cuenta = [], {}
    for o in sorted(pend, key=nota, reverse=True):
        if len(elegidas) < tope and cuenta.get(o["perfil"], 0) < por_grupo:
            elegidas.append(o)
            cuenta[o["perfil"]] = cuenta.get(o["perfil"], 0) + 1
    fuera = len(pend) - len(elegidas)
    n = len(elegidas)
    bloques = [f"🗞️ <b>Resumen de las {ahora.astimezone(MADRID):%H:%M}</b> · {n} oferta{'s' if n != 1 else ''}, lo mejor primero"]
    ultimo: list[list[str]] = []
    otros = [(p, p.capitalize()) for p in cuenta if p not in dict(GRUPOS)]
    for perfil, rotulo in GRUPOS + otros:
        lineas = []
        for o in (x for x in elegidas if x["perfil"] == perfil):
            titulo = titulo_limpio(o["titulo"])
            ultimo.append([o["h"], titulo])
            datos = [f"<b>{euros(o['precio'])}</b>" + (f" (-{o['descuento']} %)" if o.get("descuento") else "")]
            if o.get("antes"):
                datos.append(f"📉 lo viste a {euros(o['antes'])}")
            datos += [escape(m.lower()) for m in o.get("motivos", []) if m == "Mínimo histórico" or m.startswith("Mira si")]
            if (o.get("temperatura") or 0) >= 200:
                datos.append(f"{o['temperatura']}°")
            lineas.append(f"{len(ultimo)}. <a href=\"{escape(o['enlace'], quote=True)}\">{escape(titulo)}</a>\n{' · '.join(datos)}")
        if lineas:
            bloques.append(f"<b>{rotulo}</b>\n" + "\n".join(lineas))
    pie = f"{fuera} más flojas que me salto. " if fuera > 1 else "1 más floja que me salto. " if fuera else ""
    bloques.append(f"<i>{pie}¿Algo no te interesa? Contéstame con los números: 3 7</i>")
    return bloques, ultimo


# ───────────────────────── Telegram ─────────────────────────

class Telegram:
    def __init__(self, token: str, chat: str):
        self.token, self.chat = token.strip(), str(chat).strip()

    def api(self, metodo: str, **datos: Any) -> Any:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{metodo}", json.dumps(datos).encode(), {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)["result"]

    def enviar(self, texto: str, teclado: list | None = None, callado: bool = False) -> None:
        extra = {"reply_markup": {"inline_keyboard": teclado}} if teclado else {}
        self.api("sendMessage", chat_id=self.chat, text=texto, parse_mode="HTML", disable_notification=callado,
                 link_preview_options={"is_disabled": True}, **extra)

    def enviar_bloques(self, bloques: list[str], callado: bool = False) -> None:
        """Todo en un mensaje; si Telegram lo rechaza por largo, un mensaje por bloque."""
        try:
            self.enviar("\n\n".join(bloques), callado=callado)
        except urllib.error.HTTPError as e:
            if e.code != 400:
                raise
            for b in bloques:
                self.enviar(b, callado=True)


def enviar_resumen(tg: Any, aj: dict[str, Any], cfg: dict[str, Any], pend: list[dict[str, Any]], ahora: datetime) -> int:
    """Envía la cola y la vacía. Si el envío falla, la cola se queda para el siguiente barrido."""
    pend[:] = limpiar_pendientes(pend, aj, ahora)
    if pend:
        bloques, ultimo = montar_resumen(pend, cfg, ahora)
        tg.enviar_bloques(bloques)
        aj["ultimo"] = ultimo
    enviadas = len(aj["ultimo"]) if pend else 0
    aj["resumen"] = ahora.isoformat(timespec="seconds")
    pend.clear()
    return enviadas


# ───────────────────────── órdenes y botones ─────────────────────────

def _separar_precio(texto: str) -> tuple[str, list[int] | None]:
    """«aspiradora 100-200» → rango; «hasta 150» o «150€» → tope; «iphone 17» → el 17 es del nombre."""
    t = texto.strip()
    for patron in (r"\s*(\d+)\s*(?:€|euros)?\s*[-–]\s*(\d+)\s*(?:€|euros)?$", r"\s*(?:de|entre)\s+(\d+)\s*(?:€|euros)?\s*(?:a|y)\s*(\d+)\s*(?:€|euros)?$"):
        if m := re.search(patron, t, re.I):
            return t[: m.start()].strip(), sorted((int(m[1]), int(m[2])))
    if m := re.search(r"\s*(?:(?:hasta|m[aá]ximo|max|menos de|por)\s+(\d+)\s*(?:€|euros)?|(\d+)\s*(?:€|euros))$", t, re.I):
        return t[: m.start()].strip(), [0, int(m[1] or m[2])]
    return t, None


def _separar_plazo(texto: str) -> tuple[str, timedelta | None]:
    if m := re.search(r"\s*\b(\d{1,3})\s*(h|horas?|d|d[ií]as?)?$", texto.strip(), re.I):
        n = int(m[1])
        return texto.strip()[: m.start()].strip(), timedelta(days=n) if (m[2] or "h").lower().startswith("d") else timedelta(hours=n)
    return texto.strip(), None


def _fecha(d: datetime) -> str:
    return f"{d.astimezone(MADRID):%d/%m a las %H:%M}"


def _rango(precio: list[int] | None) -> str:
    if not precio:
        return "a cualquier precio"
    return f"hasta {precio[1]} €" if not precio[0] else f"de {precio[0]} a {precio[1]} €"


def _es_monitor(nombre: str) -> bool:
    return norm(nombre) in ("monitor", "monitores")


def ver_ajustes(aj: dict[str, Any], cfg: dict[str, Any], pend: list, ahora: datetime) -> tuple[str, list]:
    lineas, teclado = ["<b>Te aviso al momento de</b>"], []
    mon = aplicar(cfg, aj)["busco"].get("monitor")
    if mon:
        lineas.append(f"• Monitor {_rango(mon['precio'])}")
        teclado.append([{"text": "✅ Ya tengo monitor", "callback_data": "com:monitor"}])
    if cfg["busco"].get("talla_calzado"):
        lineas.append(f"• Calzado con la talla {cfg['busco']['talla_calzado']} confirmada")
    lineas.append("• Errores de precio")
    for b in aj["busco"]:
        lineas.append(f"• {escape(b['texto'].capitalize())} {_rango(b['precio'])}")
        teclado.append([{"text": f"✅ Ya tengo {b['texto']}"[:60], "callback_data": f"com:{b['texto']}"}])
    sil = silenciados(aj, ahora)
    if sil:
        lineas.append("\n<b>Silenciado</b>")
        for s in sil:
            hasta = aj["silenciados"][s]
            lineas.append(f"• {escape(s)}" + (f" hasta el {_fecha(datetime.fromisoformat(hasta))}" if hasta else ""))
            teclado.append([{"text": f"🔔 Volver a avisar de {s}"[:60], "callback_data": f"act:{s}"}])
    horas = " y a las ".join(cfg["resumen"]["horas"])
    lineas.append(f"\nEl resto, en el resumen de las {horas}. En cola: {len(limpiar_pendientes(pend, aj, ahora))}.")
    if en_pausa(aj, ahora):
        lineas.append("⏸️ En pausa" + (f" hasta el {_fecha(datetime.fromisoformat(aj['pausa']))}" if aj["pausa"] else "") + ". /reanudar")
    return "\n".join(lineas), teclado


def _comprado(nombre: str, aj: dict[str, Any], ahora: datetime) -> str:
    if _es_monitor(nombre):
        aj["monitor"] = "comprado"
        nombre = "monitor"
    aj["busco"] = [b for b in aj["busco"] if not (coincide(b["texto"], nombre) or coincide(nombre, b["texto"]))]
    aj["silenciados"][nombre] = (ahora + timedelta(days=90)).isoformat(timespec="seconds")
    return f"✅ Apuntado. Dejo de buscar <b>{escape(nombre)}</b> y no te aviso de más en 90 días. Para deshacerlo: /activar {escape(nombre)}"


def _activar(nombre: str, aj: dict[str, Any]) -> str:
    quitados = [s for s in aj["silenciados"] if norm(s) == norm(nombre) or coincide(s, nombre)]
    for s in quitados:
        del aj["silenciados"][s]
    if _es_monitor(nombre):
        aj["monitor"] = None
    return f"🔔 Vuelvo a avisarte de <b>{escape(nombre)}</b>." if quitados else f"No tenía silenciado «{escape(nombre)}». Mira /ajustes."


def opciones_de_silencio(titulo: str, cfg: dict[str, Any]) -> list[dict[str, str]]:
    """Botones «menos de esto» para un producto: su marca y su tipo de prenda."""
    t, ropa = norm(titulo), cfg.get("rebajas", {}).get("ropa", {})
    marca = next((m for m in ropa.get("marcas", []) if has_term(t, m)), None)
    prenda = next((p for p in ropa.get("topes", {}) if tiene_palabra(t, p)), None)
    return [{"text": f"🔕 Nada de {x}"[:40], "callback_data": f"sil:{x}"[:60]} for x in (marca, prenda) if x]


def orden(texto: str, aj: dict[str, Any], cfg: dict[str, Any], pend: list, ahora: datetime) -> tuple[str, list | None]:
    """Contesta a un mensaje. Devuelve (respuesta, botones); respuesta «RESUMEN» = enviar la cola."""
    texto = texto.strip()
    if re.fullmatch(r"\d{1,2}(?:[\s,.y]+\d{1,2})*", texto):
        elegidos = [aj["ultimo"][int(n) - 1] for n in re.findall(r"\d+", texto) if 0 < int(n) <= len(aj["ultimo"])]
        if not elegidos:
            return "No encuentro esos números en el último resumen.", None
        botones: list[dict[str, str]] = []
        for h, titulo in elegidos:
            aj["descartados"][h] = ahora.isoformat(timespec="seconds")
            botones += [b for b in opciones_de_silencio(titulo, cfg) if b not in botones]
        return "🚫 Fuera, no vuelven:\n" + "\n".join(f"• {escape(t)}" for _, t in elegidos), [[b] for b in botones[:6]] or None

    partes = texto.lstrip("/").split(None, 1)
    cmd = norm(partes[0]).split("@")[0] if partes else ""
    resto = partes[1].strip() if len(partes) > 1 else ""

    if cmd in ("ajustes", "estado") or (cmd == "busco" and not resto):
        return ver_ajustes(aj, cfg, pend, ahora)
    if cmd == "busco":
        nombre, precio = _separar_precio(resto)
        nombre = nombre[:30].strip()  # cabe en los 64 bytes de un botón
        if not [w for w in norm(nombre).split() if w not in VACIAS]:
            return "Dime también el qué: <code>/busco aspiradora 100-200</code>", None
        for s in [s for s in aj["silenciados"] if coincide(nombre, s)]:
            del aj["silenciados"][s]
        if _es_monitor(nombre):
            if not precio:
                return "¿Entre qué precios? Por ejemplo: <code>/busco monitor 70-120</code>", None
            aj["monitor"] = precio
        else:
            if len(aj["busco"]) >= 15 and norm(nombre) not in [norm(b["texto"]) for b in aj["busco"]]:
                return "Ya tengo 15 búsquedas. Quita alguna en /ajustes.", None
            aj["busco"] = [b for b in aj["busco"] if norm(b["texto"]) != norm(nombre)] + [{"texto": nombre, "precio": precio}]
        aviso = "" if precio and precio[0] else "\nSi te llegan fundas o recambios, pon un mínimo: <code>/busco " + escape(nombre) + " 100-200</code>"
        return f"🔎 Hecho. Te aviso al momento si sale <b>{escape(nombre)}</b> {_rango(precio)}.{aviso}", None
    if cmd == "comprado":
        return (_comprado(resto[:30], aj, ahora), None) if resto else ("¿El qué? <code>/comprado monitor</code>", None)
    if cmd == "silenciar":
        nombre, plazo = _separar_plazo(resto) if re.search(r"\d\s*(h|horas?|d|d[ií]as?)$", resto, re.I) else (resto, None)
        if not [w for w in norm(nombre).split() if w not in VACIAS]:
            return "¿El qué? <code>/silenciar zapatillas</code>", None
        aj["silenciados"][nombre[:30]] = (ahora + plazo).isoformat(timespec="seconds") if plazo else None
        cuando = f"hasta el {_fecha(ahora + plazo)}" if plazo else "hasta que me digas /activar " + escape(nombre)
        return f"🔕 Nada de <b>{escape(nombre)}</b> {cuando}.", None
    if cmd == "activar":
        return (_activar(resto, aj), None) if resto else ("¿El qué? <code>/activar zapatillas</code>", None)
    if cmd == "pausa":
        _, plazo = _separar_plazo(resto)
        aj["pausa"] = (ahora + plazo).isoformat(timespec="seconds") if plazo else ""
        return f"⏸️ Sin avisos {'hasta el ' + _fecha(ahora + plazo) if plazo else 'hasta que me digas /reanudar'}.", None
    if cmd == "reanudar":
        aj["pausa"] = None
        return "▶️ Vuelvo a avisarte.", None
    if cmd == "resumen":
        return ("RESUMEN", None) if limpiar_pendientes(pend, aj, ahora) else ("No hay nada nuevo en cola.", None)
    if cmd in ("ayuda", "start", "help"):
        return AYUDA, None
    return "No te he entendido.\n\n" + AYUDA, None


def boton(datos: str, titulo: str, teclado: list, aj: dict[str, Any], cfg: dict[str, Any], ahora: datetime) -> tuple[str, list]:
    """Pulsación de un botón: (texto del aviso emergente, teclado nuevo del mensaje)."""
    tipo, _, valor = datos.partition(":")
    enlaces = [fila for fila in teclado if all("url" in b for b in fila)]
    if tipo == "no":
        aj["descartados"][valor] = ahora.isoformat(timespec="seconds")
        return "Fuera, no vuelve", enlaces + [[{"text": "🚫 Descartado", "callback_data": "ok:"}]] + [[b] for b in opciones_de_silencio(titulo, cfg)]
    if tipo == "sil":
        aj["silenciados"][valor] = None
        deshacer = {"text": f"🔔 Deshacer: nada de {valor}"[:60], "callback_data": f"act:{valor}"}
        return f"Nada de {valor}", [[deshacer] if f[0].get("callback_data") == datos else f for f in teclado]
    if tipo == "act":
        _activar(valor, aj)
        return f"Vuelvo a avisarte de {valor}", [f for f in teclado if f[0].get("callback_data") != datos]
    if tipo == "com":
        _comprado(valor, aj, ahora)
        return f"Dejo de buscar {valor}", [f for f in teclado if f[0].get("callback_data") != datos]
    return "", teclado


def atender(tg: Any, data: Path, cfg: dict[str, Any], ahora: datetime) -> int:
    """Lee los mensajes nuevos de David, los contesta y guarda los cambios. Devuelve cuántos ha atendido."""
    aj, pend = leer_ajustes(data), leer(data / "pendientes.json", [])
    hechos = 0
    if aj.get("menu") != len(MENU):
        tg.api("setMyCommands", commands=[{"command": c, "description": d} for c, d in MENU])
        aj["menu"] = len(MENU)
        guardar(data / "ajustes.json", aj)
    for _ in range(10):
        nuevos = _mensajes(tg, aj["offset"])
        if not nuevos:
            break
        for u in nuevos:
            aj["offset"] = u["update_id"] + 1
            try:
                hechos += _atender_uno(tg, u, data, aj, cfg, pend, ahora)
            except Exception as e:  # una orden rara no puede bloquear las demás
                log.warning("Orden sin atender: %s", type(e).__name__)
        guardar(data / "ajustes.json", aj)
        guardar(data / "pendientes.json", pend)
    return hechos


def _mensajes(tg: Any, offset: int) -> list[dict[str, Any]]:
    for intento in range(3):
        try:
            return tg.api("getUpdates", offset=offset, timeout=0, allowed_updates=["message", "callback_query"])
        except urllib.error.HTTPError as e:
            if e.code != 409 or intento == 2:  # 409: el Worker estaba escuchando a la vez
                raise
            time.sleep(2)
    return []


def _atender_uno(tg: Any, u: dict[str, Any], data: Path, aj: dict, cfg: dict, pend: list, ahora: datetime) -> int:
    if cb := u.get("callback_query"):
        msg = cb.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != tg.chat:
            return 0
        cuerpo = msg.get("caption") or msg.get("text") or ""
        titulo = next((ln for ln in cuerpo.splitlines() if ln.startswith("🛍️")), cuerpo[:200])
        teclado = msg.get("reply_markup", {}).get("inline_keyboard", [])
        aviso, nuevo = boton(cb.get("data", ""), titulo, teclado, aj, cfg, ahora)
        try:
            tg.api("answerCallbackQuery", callback_query_id=cb["id"], text=aviso)
        except urllib.error.HTTPError:
            pass  # Telegram solo deja contestar unos segundos; el botón cambia igualmente
        if nuevo != teclado:
            tg.api("editMessageReplyMarkup", chat_id=tg.chat, message_id=msg["message_id"], reply_markup={"inline_keyboard": nuevo})
        return 1
    msg = u.get("message") or {}
    if str(msg.get("chat", {}).get("id")) != tg.chat or not msg.get("text"):
        return 0
    respuesta, teclado = orden(msg["text"], aj, cfg, pend, ahora)
    if respuesta == "RESUMEN":
        enviar_resumen(tg, aj, cfg, pend, ahora)
    else:
        tg.enviar(respuesta, teclado)
    return 1


def main() -> int:
    logging.basicConfig(format="%(levelname)s %(message)s", level=logging.INFO)
    tg = Telegram(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])
    cfg = json.loads((BASE_DIR / "config.json").read_text(encoding="utf-8"))
    antes = leer_ajustes(DATA_DIR)
    hechos = atender(tg, DATA_DIR, cfg, datetime.now(timezone.utc))
    cambios = leer_ajustes(DATA_DIR) != antes
    print(f"Órdenes atendidas: {hechos}")
    if salida := os.environ.get("GITHUB_OUTPUT"):
        with open(salida, "a", encoding="utf-8") as f:
            f.write(f"cambios={'true' if cambios else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
