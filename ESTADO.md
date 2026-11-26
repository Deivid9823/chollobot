# ESTADO · CholloBot
Actualizado: 2026-11-26 11:28 · Antigravity

## Hecho
- Fase 1 y 2 (`bf_radar.py`, `bot.py --once [--dry-run]`, `config.json`, `.github/workflows/chollobot.yml`, `deploy/`): rastreo 24/7 en GitHub Actions cada 10 min con estado en rama huérfana `bot-state`.
- Recuperada interfaz visual original en `--once` (`bf_radar.py`): tarjeta Pillow `visual.radar_card` (`sendPhoto`, extracción de imagen de RSS/Telegram, termómetro `0°–1000°+` y cajas `Temperatura`/`Categoría`/`Perfil`), pie `"Visto a las HH:MM del DD/MM. El precio puede cambiar."`, botones URL (`Ver oferta`, `Keepa`, `Comparar tiendas`) y nivel `WARNING` para logs de `httpx`.
- Corregido parser de precios frente a importes de rebaja/cupón (`"con 45 € de descuento"`), extracción de ASIN de Amazon desde enlaces de Chollometro (`/visit/threadmain/<id>`) y lista negra en `electronica` (`play store`, `app store`, `plugin`, `vst`, `xbox`, `recopilación ofertas`).
- Tests unitarios en verde (`12/12 OK`) y `CholloBot.vbs` eliminado de `shell:startup`.

## En curso

## Siguiente
- Tras Cyber Monday (1 dic), bajar cron en `.github/workflows/chollobot.yml` a `*/30 * * * *` (~1.440 min/mes) o migrar a Oracle con `deploy/instalar_oracle.sh`.

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
