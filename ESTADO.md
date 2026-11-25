# ESTADO · CholloBot
Actualizado: 2026-11-26 00:42 · Antigravity

## Hecho
- Fase 1 (`bf_radar.py`, `config.json`): fuentes aisladas (Chollometro RSS, hilos en directo con `curl_cffi`→`requests`, 10 canales `t.me/s/` con `BeautifulSoup`), vigilancia de salud (aviso único tras 3 fallos), perfiles (`vip`, `ropa` hombre sin mujer/infantil, `suscripciones`, `electronica`, `viajes`, filtro misterio), deduplicación ASIN/AliExpress + similitud de título, botones inline (`Ver oferta` + `Keepa`, sin callbacks en `--once`) y silencio nocturno (`Europe/Madrid` 00:30–08:00, salvo `vip` y errores >= 70 %).
- Fase 2 (`bot.py --once [--dry-run]`, `.github/workflows/chollobot.yml`, `deploy/`, `.gitignore`, `requirements.txt`): persistencia en `data/` con poda > 14 días y rama huérfana `bot-state`, cron `*/10 * * * *` + `workflow_dispatch` (`dry_run`), unit tests (`tests/test_bf_radar.py`, 9/9 OK) y barrido real `--once --dry-run` validado.
- Repo Git inicializado en `C:\Users\david\chollobot` (`.env`, `venv/`, `data/`, `*.db`, `*.log`, `*.lock` ignorados).

## En curso
- Publicación en GitHub privado `chollobot` y activación de Actions: falta instalar y autenticar GitHub CLI (`gh`).

## Siguiente
- Instalar `gh` (`winget install --id GitHub.cli`) y autenticar una vez (`gh auth login`).
- Publicar el repo `C:\Users\david\chollobot` como privado `chollobot`, subir los 2 Secrets (`TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`, desde Settings → Secrets → Actions o vía `gh secret set`) y lanzar `chollobot.yml` (`dry_run=true` y luego `dry_run=false`).

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
