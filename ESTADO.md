# ESTADO · CholloBot
Actualizado: 2026-12-25 16:10 · Claude Code

## Hecho
- Fase 1 y 2 (`bf_radar.py`, `bot.py --once [--dry-run]`, `config.json`, `.github/workflows/chollobot.yml`, `deploy/`): rastreo 24/7 en GitHub Actions con estado en rama huérfana `bot-state`.
- Interfaz visual original en `--once`: tarjeta Pillow `visual.radar_card` (`sendPhoto`, termómetro `0°–1000°+` y cajas `Temperatura`/`Categoría`/`Perfil`), pie `"Visto a las HH:MM del DD/MM. El precio puede cambiar."`, botones URL (`Ver oferta`, `Keepa`, `Comparar tiendas`), parser de precios sin falsos positivos en rebajas/cupones y ASIN desde Chollometro (`/visit/threadmain/<id>`).
- Disparador exacto en Cloudflare Workers (`deploy/cf-cron/`, `chollobot-cron.tu-cuenta.workers.dev` con Cron Trigger cada 30 min + `GH_PAT` configurado) verificado en producción: primer disparo automático `45851504632` en verde (`48s`) con `origin/bot-state` actualizado (`d2e2e32`, `16:41 CET`).
- Fin de la campaña de Black Friday (2/12): el bot pasa a mirar ofertas cada 30 min en vez de cada 10, para no pasarse del límite gratis de GitHub, y deja de seguir el hilo en directo de Black Friday
- 16/12: Worker de Cloudflare desplegado en producción con el horario cada 30 min y copia al día en GitHub
- 25/12: si caduca el token de GitHub, el bot sigue mirando ofertas con el respaldo (menos a menudo) y te avisa por Telegram con el arreglo
- 25/12: los avisos ya no se titulan «¡Súper oferta!» a secas: sale el nombre del producto
- 25/12: guarda descuento y enlace de los avisos de 48 h, para las mejores ofertas del briefing
- 25/12: menos avisos de juegos: solo con un 50 % de descuento, 500° o error de precio; consolas, mandos, FC, NBA 2K y Mario Kart siguen igual
- 25/12: hasta el 31 de enero avisa también de ropa de marca (sudaderas, camisetas, chaquetas, zapatillas…)
- 25/12: al momento solo llega lo urgente (monitor en presupuesto, talla 46 confirmada, errores de precio y lo que pidas); el resto, en dos resúmenes a las 14:00 y a las 21:00
- 25/12: el bot se maneja desde Telegram: buscar, comprado, silenciar, pausa, resumen, ajustes y botón «No me interesa»
- 25/12: un producto ya visto solo vuelve si baja un 10 % o más, y descarta los chollos que ChollosConAura demuestra falsos
- 25/12: calzado solo de la talla 46 (si el aviso no dice las tallas, te pide mirarlo) y monitores solo de 70 a 120 €
- 25/12: 9 canales nuevos (ofertitas, chollistas, nolodejesescapar, compradiccion, ofertos, bdchollos, gangas, chollosandro4all y viajerospiratas) en lugar de 5 que no daban nada; si uno se queda parado 10 días, avisa
- 25/12: arreglado el precio de los avisos de «tuschollos» (salía el de antes de la rebaja) y ya no llama «mínimo histórico» a todo lo que pone «chollazo»
- 25/12: instrucciones al día con cómo funciona ahora

## En curso

## Siguiente
- David, 26/12: renovar el token de GitHub (caduca ese día) con `deploy/cf-cron/renovar_token.bat`
- David: doble clic en `deploy/cf-cron/desplegar.bat` para que conteste en menos de un minuto; hasta entonces, contesta cada 30 min
- Mirar en una semana cuántos avisos al día quedan (eran unos 145)

## No tocar
- `.env` (token de Telegram): nunca leer, imprimir ni commitear.
- No ejecutar dos instancias con el mismo token a la vez.
