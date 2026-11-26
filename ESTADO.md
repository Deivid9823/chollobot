# ESTADO · CholloBot
Actualizado: 2026-11-26 16:00 · Antigravity

## Hecho
- Fase 1 y 2 (`bf_radar.py`, `bot.py --once [--dry-run]`, `config.json`, `.github/workflows/chollobot.yml`, `deploy/`): rastreo 24/7 en GitHub Actions con estado en rama huérfana `bot-state`.
- Interfaz visual original en `--once`: tarjeta Pillow `visual.radar_card` (`sendPhoto`, termómetro `0°–1000°+` y cajas `Temperatura`/`Categoría`/`Perfil`), pie `"Visto a las HH:MM del DD/MM. El precio puede cambiar."`, botones URL (`Ver oferta`, `Keepa`, `Comparar tiendas`), parser de precios sin falsos positivos en rebajas/cupones y ASIN desde Chollometro (`/visit/threadmain/<id>`).
- Disparador exacto en Cloudflare Workers (`deploy/cf-cron/`, desplegado en `chollobot-cron.tu-cuenta.workers.dev` con Cron Trigger `*/10 * * * *` → `workflow_dispatch` en `chollobot.yml`, `dry_run=false`); cron nativo de GitHub Actions dejado en respaldo cada 3 h (`17 */3 * * *`).
- Tests en verde (`14/14` Python + `3/3` Worker Node) y pasada real verificada (`45840871772`, `bot-state` `a60b9d7`).

## En curso

## Siguiente
- Crear Fine-grained PAT de GitHub (solo repo `Deivid9823/chollobot`, permiso `Actions: Read and write`) y subirlo con `npx wrangler@4 secret put GH_PAT` desde `deploy/cf-cron/`.
- Tras Cyber Monday (1 dic), bajar el cron de `deploy/cf-cron/wrangler.toml` a `*/30 * * * *` y redesplegar (`desplegar.bat`).

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
