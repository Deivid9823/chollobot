"""Vigía del disparador de CholloBot (solo en el cron de respaldo de GitHub, ver chollobot.yml).

El disparo normal lo hace el Worker de Cloudflare con un token de GitHub que caduca. El respaldo de GitHub se
lanza cada 30 min (con retrasos): si el Worker va bien, termina en segundos; si no, hace él el barrido y avisa.
Sin dependencias: se ejecuta antes de instalar nada.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"
SIN_BARRIDO = timedelta(minutes=40)
SIN_DISPARO = timedelta(hours=3)
ENTRE_AVISOS = timedelta(hours=24)


def _leer(ruta: Path) -> dict:
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _fecha(texto) -> datetime | None:
    try:
        return datetime.fromisoformat(str(texto).replace("Z", "+00:00"))
    except ValueError:
        return None


def toca_barrido(data: Path, ahora: datetime) -> bool:
    fechas = [f for e in _leer(data / "salud_fuentes.json").values() if (f := _fecha(e.get("last_ok")))]
    return not fechas or ahora - max(fechas) > SIN_BARRIDO


def aviso(data: Path, ultimo_disparo: str, ahora: datetime) -> str | None:
    disparo = _fecha(ultimo_disparo)
    if not disparo or ahora - disparo < SIN_DISPARO:
        return None
    avisado = _fecha(_leer(data / "vigia.json").get("avisado"))
    if avisado and ahora - avisado < ENTRE_AVISOS:
        return None
    horas = int((ahora - disparo).total_seconds() // 3600)
    return (
        f"⚠️ <b>CholloBot va a medio gas</b>\n"
        f"El disparador de Cloudflare lleva {horas} h sin funcionar. Lo más probable: ha caducado el token de GitHub.\n"
        f"Sigo mirando ofertas, pero con menos frecuencia.\n"
        f"Arreglo: abre <code>chollobot\\deploy\\cf-cron\\renovar_token.bat</code> en el PC."
    )


def apuntar_aviso(data: Path, ahora: datetime) -> None:
    data.mkdir(exist_ok=True)
    (data / "vigia.json").write_text(json.dumps({"avisado": ahora.isoformat(timespec="seconds")}), encoding="utf-8")


def _telegram(texto: str) -> None:
    token, chat = os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"]
    cuerpo = json.dumps({"chat_id": chat, "text": texto, "parse_mode": "HTML"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", cuerpo, {"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).close()


def main() -> int:
    ahora = datetime.now(timezone.utc)
    texto = aviso(DATA_DIR, os.environ.get("ULTIMO_DISPARO", ""), ahora)
    if texto:
        try:
            _telegram(texto)
            apuntar_aviso(DATA_DIR, ahora)
        except Exception as e:  # sin detalles: la dirección lleva el token
            print(f"No se pudo avisar por Telegram: {type(e).__name__}")
    barrer = toca_barrido(DATA_DIR, ahora) or bool(texto)
    print("Respaldo: hago yo el barrido." if barrer else "El disparador principal va bien: nada que hacer.")
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a", encoding="utf-8") as f:
        f.write(f"barrer={'true' if barrer else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
