# ESTADO · CholloBot
Actualizado: 2026-11-26 15:38 · Antigravity

## Hecho
- Fase 1 y 2 (`bf_radar.py`, `bot.py --once [--dry-run]`, `config.json`, `.github/workflows/chollobot.yml`, `deploy/`): rastreo 24/7 en GitHub Actions con estado en rama huérfana `bot-state`.
- Interfaz visual original en `--once`: tarjeta Pillow `visual.radar_card` (`sendPhoto`, termómetro `0°–1000°+` y cajas `Temperatura`/`Categoría`/`Perfil`), pie `"Visto a las HH:MM del DD/MM. El precio puede cambiar."`, botones URL (`Ver oferta`, `Keepa`, `Comparar tiendas`), parser de precios sin falsos positivos en rebajas/cupones y ASIN desde Chollometro (`/visit/threadmain/<id>`).
- Diagnóstico y blindaje (26/11):
  - Verificado `main` y `origin/main` sincronizados sin divergencia; `bot-state` y `bf_radar.py` sin errores. La falta de pasadas automáticas desde las 11:56 CET se debía a que el scheduler `on: schedule` de GitHub Actions no disparó ningún cron en repos privados gratuitos bajo carga.
  - Blindado `chollobot.yml` (`5e7c8f2`): `concurrency` activo, limpieza de worktree + checkout fresco de `origin/bot-state` + reintento con `git rebase -X theirs` antes del push, y reinscripción del workflow (`disable` → `enable`).
  - Verificación real en producción (`45840871772`, 15:38 CET): `success` en `48s` (`sent: 14`, `cards_generated: 14`, `health_alerts: 0`) y `origin/bot-state` actualizado (`a60b9d7`, `15:38:10 CET`).

## En curso

## Siguiente
- Si el cron nativo de GitHub Actions sigue espaciándose varias horas, añadir un disparador externo exacto (Cloudflare Worker Cron Trigger gratuito llamando a `workflow_dispatch` cada 10–15 min) o migrar a Oracle con `deploy/instalar_oracle.sh`.
- Tras Cyber Monday (1 dic), bajar cron en `.github/workflows/chollobot.yml` a `*/30 * * * *`.

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
