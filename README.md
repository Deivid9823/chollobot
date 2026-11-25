# CholloBot

Bot de Telegram para Black Friday con dos fuentes de ofertas:

- **Chollometro**: lo más votado de cualquier tienda, cada 5 minutos.
- **Rastreo propio en tiendas**: Amazon, PcComponentes, MediaMarkt, El Corte Inglés, Decathlon y Zalando. Busca tus palabras clave con un navegador real (Playwright), guarda el histórico de precios y te avisa cuando el descuento es real.

Fnac, Carrefour, Worten y AliExpress están descartadas: bloquean, no tienen búsqueda por URL, cerraron la tienda online o meten precios trampa.

## 1. Crear el bot de Telegram

Habla con **@BotFather** → `/newbot` → copia el token. Copia `.env.example` a `.env` y pégalo en `TELEGRAM_TOKEN`.

## 2. Servidor gratis (Oracle Cloud Always Free)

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

## 3. Uso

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

### Cómo decide si un descuento es real

- **-X %**: el mayor entre el descuento que anuncia la tienda y la bajada respecto al precio más alto que el bot ha visto.
- 🆕 **Primera vez que lo rastreo**: todavía no hay histórico, así que solo cuenta el descuento de la tienda.
- 📉 **Mínimo desde que lo sigo**: está más barato que nunca desde que empezó a rastrearlo.
- ⚠️ **Ya estuvo a este precio**: la tienda dice que hay descuento, pero ese precio ya se vio antes. Descuento inflado.

Si lo arrancas ya, de aquí al viernes tendrá casi una semana de histórico.

### Probar las tiendas a mano

```bash
python stores.py "monitor oled"              # todas
python stores.py "nike pegasus" zalando      # solo una
```
