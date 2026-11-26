# ESTADO · CholloBot
Actualizado: 2026-11-26 11:57 · Antigravity

## Hecho
- Fase 1 y 2 (`bf_radar.py`, `bot.py --once [--dry-run]`, `config.json`, `.github/workflows/chollobot.yml`, `deploy/`): rastreo 24/7 en GitHub Actions con estado en rama huérfana `bot-state`.
- Interfaz visual original en `--once`: tarjeta Pillow `visual.radar_card` (`sendPhoto`, termómetro `0°–1000°+` y cajas `Temperatura`/`Categoría`/`Perfil`), pie `"Visto a las HH:MM del DD/MM. El precio puede cambiar."`, botones URL (`Ver oferta`, `Keepa`, `Comparar tiendas`), parser de precios sin falsos positivos en rebajas/cupones y ASIN desde Chollometro (`/visit/threadmain/<id>`).
- Diagnóstico y correcciones (26/11):
  - Causa de la pausa desde 06:32 CET: GitHub Actions descartó los ticks `*/10 * * * *` (0 errores de código). Cambiado cron a minutos fuera de pico (`4,19,34,49 * * * *`) con `timeout-minutes: 5`.
  - Corregido `parse_directo_html()` para desempaquetar `preparedHtmlDescription` (`<br />`) del megapost Black Friday en directo (pasó de 0 a ~175 bloques indexados por hash).
  - Blindaje por oferta (`try/except` individual), truncado seguro de caption HTML `<= 1000` chars con fallback `sendPhoto`→`sendMessage`→texto plano, dedup intra-lote, exclusión `airpods pro` y límites de palabra (`tablet` vs `tabletas`).
- Tests unitarios `14/14 OK` y pasada real en GitHub Actions (`45805765796`) en verde (`15/15` alertas con tarjeta enviadas y `bot-state` actualizado).

## En curso

## Siguiente
- Si GitHub Actions vuelve a espaciar el cron en horas punta, valorar disparar `workflow_dispatch` con un cron externo gratuito (Cloudflare Worker / cron-job.org) o migrar a Oracle con `deploy/instalar_oracle.sh`.
- Tras Cyber Monday (1 dic), bajar cron en `.github/workflows/chollobot.yml` a `*/30 * * * *` (~1.440 min/mes).

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
