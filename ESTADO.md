# ESTADO · CholloBot
Actualizado: 2026-11-29 13:45 · Claude

## Hecho
- Fase 1 y 2 (`bf_radar.py`, `bot.py --once [--dry-run]`, `config.json`, `.github/workflows/chollobot.yml`, `deploy/`): rastreo 24/7 en GitHub Actions con estado en rama huérfana `bot-state`.
- Interfaz visual original en `--once`: tarjeta Pillow `visual.radar_card` (`sendPhoto`, termómetro `0°–1000°+` y cajas `Temperatura`/`Categoría`/`Perfil`), pie `"Visto a las HH:MM del DD/MM. El precio puede cambiar."`, botones URL (`Ver oferta`, `Keepa`, `Comparar tiendas`), parser de precios sin falsos positivos en rebajas/cupones y ASIN desde Chollometro (`/visit/threadmain/<id>`).
- Disparador exacto en Cloudflare Workers (`deploy/cf-cron/`, `chollobot-cron.tu-cuenta.workers.dev` con Cron Trigger `*/10 * * * *` + `GH_PAT` configurado) verificado en producción: primer disparo automático `45851504632` en verde (`48s`) con `origin/bot-state` actualizado (`d2e2e32`, `16:41 CET`). Cron nativo de GitHub Actions en respaldo cada 3 h (`17 */3 * * *`).
- Tests en verde (`14/14` Python + `3/3` Worker Node).

## En curso

## Siguiente
- Tras Cyber Monday (1 dic), bajar el cron de `deploy/cf-cron/wrangler.toml` a `*/30 * * * *` y redesplegar (`desplegar.bat`).
- El 2/12, junto con el cron: quitar o cambiar en config.json `chollometro_directo` (hilo de Black Friday, queda viejo)

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
