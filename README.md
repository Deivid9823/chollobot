# CholloBot

Bot de Telegram que mira ofertas cada 30 minutos y te avisa de las que encajan con tus perfiles. Funciona solo, con el PC apagado.

## Cómo funciona hoy

1. **Cloudflare** (`deploy/cf-cron/`) da la señal cada 30 min y lanza el workflow de GitHub `CholloBot 24/7`.
2. **GitHub Actions** ejecuta `python bot.py --once`: lee Chollometro y 14 canales de Telegram, filtra con `config.json`, quita repetidos y te manda las ofertas.
3. **La memoria** (ofertas vistas, precios mínimos, salud de las fuentes) se guarda en la rama `bot-state`.
4. **Respaldo**: GitHub lo intenta también por su cuenta cada 30 min, con retrasos. Si Cloudflare va bien, termina en segundos. Si no, hace él el barrido y te avisa por Telegram a las 3 horas (`vigia.py`).

## Cambiar qué avisos llegan

Todo está en `config.json`; al subirlo a GitHub se aplica en el siguiente barrido.

- `profiles`: palabras, descuento mínimo y exclusiones de cada perfil (`vip`, `ropa`, `suscripciones`, `electronica`, `viajes`).
- `busco`: tu talla de calzado (`talla_calzado`) y el precio de monitor que buscas (`monitor.precio`, mínimo y máximo). El calzado sin tu talla y los monitores fuera de ese precio no llegan. Cuando compres el monitor, borra el bloque `monitor` y vuelven a la regla normal de electrónica (35 % de descuento o 200°).
- `rebajas`: hasta la fecha de `hasta` (31/01/2027) avisa también de ropa de hombre que no sean pantalones: marca de la lista con un 45 % de descuento o por debajo del tope de esa prenda (`topes`), o 200° en Chollometro. Pasada la fecha, vuelve solo a lo de siempre.
- `profiles.juegos`: los juegos de consola solo avisan con un 50 % de descuento (`min_discount`), 500° en Chollometro (`min_temp`) o error de precio. Los de `favoritos` (Mario Kart, NBA 2K, FC…), las consolas y los mandos siguen las reglas de `vip`.
- `max_alerts_per_run`: máximo de avisos por barrido.
- `night_quiet`: de 00:30 a 08:00 llegan sin sonido, salvo los de `vip` y los de -70 % o más.
- `sources.telegram_channels`: canales que se leen.

## Si deja de funcionar

- **Aviso «va a medio gas»**: ha caducado el token de GitHub. En github.com → Settings → Developer settings → Fine-grained tokens → `chollobot-cf-cron` → Regenerate, copia el token y pégalo en `deploy/cf-cron/renovar_token.bat`.
- **Aviso «Salud de fuentes»**: una web o canal lleva 3 fallos seguidos. Los demás siguen.
- **No llega nada**: github.com → repo → Actions → `CholloBot 24/7` → mira el último error.
- Para probar sin enviar nada: Actions → `CholloBot 24/7` → Run workflow → marca «Modo prueba».

## Desarrollo

```bash
pip install -r requirements.txt
python -m unittest discover -s tests
node --test deploy/cf-cron/worker.test.mjs
python bot.py --once --dry-run   # no envía ni guarda nada
```

No ejecutes dos copias con el mismo token de Telegram a la vez.

---

# Modo servidor (alternativa, hoy sin usar)

El mismo bot puede correr siempre encendido, con comandos en Telegram y rastreo propio de tiendas con navegador.

- **Rastreo propio en tiendas**: Amazon, PcComponentes, MediaMarkt, El Corte Inglés, Decathlon y Zalando. Busca tus palabras clave con un navegador real (Playwright), guarda el histórico de precios y te avisa cuando el descuento es real.

Fnac, Carrefour, Worten y AliExpress están descartadas: bloquean, no tienen búsqueda por URL, cerraron la tienda online o meten precios trampa.

### 1. Crear el bot de Telegram

Habla con **@BotFather** → `/newbot` → copia el token. Copia `.env.example` a `.env` y pégalo en `TELEGRAM_TOKEN`.

### 2. Servidor gratis (Oracle Cloud Always Free)

Esta parte la tienes que hacer tú: el alta pide tarjeta (solo para verificar, no cobran).

1. Créate la cuenta en cloud.oracle.com/free y elige región **Madrid** o **Marsella**.
2. Ve a **Compute → Instances → Create instance**:
   - Imagen: **Ubuntu 24.04**.
   - Forma: **VM.Standard.A1.Flex** con 1 OCPU y 6 GB (gratis).
   - En "Add SSH keys" descarga la clave privada.
3. Copia la IP pública de la instancia.

Desde tu PC, en la carpeta donde tengas `chollobot`:

```bash
scp -i clave.key -r chollobot ubuntu@IP:~
ssh -i clave.key ubuntu@IP "cd chollobot && bash setup.sh"
```

`setup.sh` instala Python y Chromium, crea el servicio y lo arranca. A partir de ahí se reinicia solo si se cae o si se reinicia el servidor.

- Ver qué hace: `journalctl -u chollobot -f`
- Reiniciar tras cambiar el `.env`: `sudo systemctl restart chollobot`

**Si alguna tienda bloquea la IP del servidor**, `/tiendas` lo marcará como "bloqueado". Quítala de `ENABLED_STORES` y reinicia el servicio.

### 3. Uso

| Comando | Qué hace |
|---|---|
| `/kw monitor oled, ps5, airpods pro` | Palabras clave. **Es lo que se busca en las tiendas** y también filtra Chollometro |
| `/descuento 30` | Avisos de tiendas a partir de -30 % |
| `/comparar airpods pro 2` | Busca ya en las 6 tiendas y lo ordena por precio |
| `/tiendas` | Estado del rastreo en cada tienda |
| `/top 10` | Las 10 mejores de Chollometro ahora mismo |
| `/temp 400` | Temperatura mínima en Chollometro |
| `/precio - 150` | Hasta 150 € (`-` = sin límite) |
| `/cat` | Categorías de Chollometro, con botones |
| `/tienda Amazon, PcComponentes` | Solo esas tiendas (`/tienda todas`) |
| `/excluir reacondicionado, funda` | Descarta esos títulos |
| `/perfil gaming` · `/perfiles` | Perfiles de filtros, para cambiar según el momento |
| `/pausa` · `/reanudar` · `/silencio 0 8` | Control de avisos |

Cada alerta trae botones para **ver la oferta**, **comparar tiendas** (busca ese mismo modelo en las demás) y **ocultar la tienda**.

#### Cómo decide si un descuento es real

- **-X %**: el mayor entre el descuento que anuncia la tienda y la bajada respecto al precio más alto que el bot ha visto.
- 🆕 **Primera vez que lo rastreo**: todavía no hay histórico, así que solo cuenta el descuento de la tienda.
- 📉 **Mínimo desde que lo sigo**: está más barato que nunca desde que empezó a rastrearlo.
- ⚠️ **Ya estuvo a este precio**: la tienda dice que hay descuento, pero ese precio ya se vio antes. Descuento inflado.

#### Probar las tiendas a mano

```bash
python stores.py "monitor oled"              # todas
python stores.py "nike pegasus" zalando      # solo una
```
