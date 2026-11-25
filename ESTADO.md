# ESTADO · CholloBot
Actualizado: 2026-11-26 00:53 · Antigravity

## Hecho
- Fase 1 (`bf_radar.py`, `config.json`): fuentes aisladas (Chollometro RSS, hilo en directo Black Friday `2089312` con `curl_cffi`→`requests`, 10 canales `t.me/s/` con `BeautifulSoup`), vigilancia de salud (aviso único tras 3 fallos), perfiles (`vip`, `ropa` hombre sin mujer/infantil, `suscripciones`, `electronica`, `viajes`, filtro misterio), deduplicación ASIN/AliExpress + similitud de título, botones inline (`Ver oferta` + `Keepa`, sin callbacks en `--once`) y silencio nocturno (`Europe/Madrid` 00:30–08:00, salvo `vip` y errores >= 70 %).
- Fase 2 (`bot.py --once [--dry-run]`, `.github/workflows/chollobot.yml`, `deploy/`, `.gitignore`, `requirements.txt`, `tests/test_bf_radar.py` 9/9 OK): persistencia en `data/` con poda > 14 días y rama huérfana `bot-state`.
- Publicado en GitHub privado `https://github.com/Deivid9823/chollobot` con secrets `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`; `chollobot.yml` en verde (`dry_run=true` y `dry_run=false`), rama `bot-state` creada y `CholloBot.vbs` eliminado de `shell:startup`.

## En curso

## Siguiente
- Tras Cyber Monday (1 dic), bajar cron en `.github/workflows/chollobot.yml` a `*/30 * * * *` (~1.440 min/mes) o migrar a Oracle con `deploy/instalar_oracle.sh`.

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez (en Windows no hay proceso local activo).
