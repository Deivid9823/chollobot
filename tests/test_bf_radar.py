"""Pruebas unitarias de CholloBot (Fase 1 + Fase 2 + Tarjeta visual / Precios / ASIN Chollometro)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bf_radar  # noqa: E402


class TestCholloBot(unittest.TestCase):
    def setUp(self):
        self.cfg = bf_radar.load_config(ROOT / "config.json")

    def test_deduplicacion_asin_con_acortadores(self):
        o1 = bf_radar.Offer(id="1", title="Xiaomi Watch S3", url="https://amzn.to/3abcXYZ", source="tg:tuschollos", price=99.0)
        o2 = bf_radar.Offer(id="2", title="Xiaomi Watch S3 Negro", url="https://btz.es/oferta99", source="rss:nuevos", price=99.0)
        o3 = bf_radar.Offer(id="3", title="Xiaomi Watch S3 bajada", url="https://amzlink.to/az123", source="tg:koimoroo", price=89.0)

        with mock.patch.object(bf_radar, "resolve_url", return_value="https://www.amazon.es/dp/B09G9FPHY6?tag=test"):
            bf_radar.enrich_offer_url(o1)
            bf_radar.enrich_offer_url(o2)
            bf_radar.enrich_offer_url(o3)

        self.assertEqual(o1.asin, "B09G9FPHY6")
        self.assertEqual(o1.canonical_id, "asin:B09G9FPHY6")

        vistos: dict = {"keys": {}, "titles": {}}
        self.assertFalse(bf_radar.is_duplicate(o1, vistos))
        bf_radar.mark_seen(o1, vistos)
        self.assertTrue(bf_radar.is_duplicate(o2, vistos))
        self.assertFalse(bf_radar.is_duplicate(o3, vistos))

        s1 = bf_radar.Offer(id="a", title="Zapatillas Nike Giannis Immortality 4 Baloncesto", url="https://nike.com/a", source="tg:a", price=49.0)
        s2 = bf_radar.Offer(id="b", title="Zapatillas Nike Giannis Immortality 4 Baloncesto!", url="https://zalando.es/b", source="rss:b", price=49.0)
        bf_radar.mark_seen(s1, vistos)
        self.assertTrue(bf_radar.is_duplicate(s2, vistos))

    def test_titulo_salta_los_reclamos_de_los_canales(self):
        def titulo(*lineas):
            cuerpo = "<br/>".join(lineas)
            doc = (f'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="c/1">'
                   f'<div class="tgme_widget_message_text">{cuerpo} <a href="https://x.es/1">x</a></div></div></div>')
            return bf_radar.parse_telegram_html(doc, "c")[0].title
        self.assertEqual(titulo("🔥 ¡SÚPER OFERTA! 🔥", "Monitor LG 27 pulgadas a 99 €"), "Monitor LG 27 pulgadas a 99 €")
        self.assertEqual(titulo("PRECIO MÍNIMO HISTÓRICO", "Zapatillas Nike"), "Zapatillas Nike")
        self.assertEqual(titulo("Chollazo mini PC", "Ryzen 7"), "Chollazo mini PC")
        self.assertEqual(titulo("Precio Nintendo Switch 2", "399 €"), "Precio Nintendo Switch 2")

    def test_juegos_solo_con_buen_descuento_o_muy_votados(self):
        def perfil(titulo, **k):
            return bf_radar.classify_offer(bf_radar.Offer(id="1", title=titulo, url="https://x.es", source="t", price=30.0, **k), self.cfg)[0]
        for flojo in (dict(discount=30), dict(discount=49), dict(temp=250), dict(text="Mínimo histórico"), dict(category="Gaming", temp=300)):
            self.assertIsNone(perfil("Code Vein II PS5", **flojo), flojo)
            self.assertIsNone(perfil("Zero to Dance Hero (Nintendo Switch)", **flojo), flojo)
        for bueno in (dict(discount=50), dict(temp=500), dict(text="error de precio")):
            self.assertEqual(perfil("Code Vein II PS5", **bueno), "vip", bueno)

    def test_consolas_mandos_y_juegos_favoritos_siguen_como_antes(self):
        for titulo in ("Consola Nintendo Switch 2", "PS5 Slim 1TB", "Mando DualSense PS5", "NBA 2K27 PS5", "Split Fiction PS5",
                       "Mario Kart World Switch 2", "Saldo PSN 50 € PS5", "SSD 2TB compatible PS5"):
            o = bf_radar.Offer(id="1", title=titulo, url="https://x.es", source="t", price=40.0, discount=25)
            self.assertFalse(bf_radar.es_juego(o, self.cfg), titulo)
            self.assertEqual(bf_radar.classify_offer(o, self.cfg)[0], "vip", titulo)

    def test_un_switch_de_red_no_es_un_juego(self):
        o = bf_radar.Offer(id="1", title="Switch TP-Link TL-SG116P 16 puertos Gigabit PoE", url="https://x.es", source="t", price=60.0, discount=36, category="Informática")
        self.assertFalse(bf_radar.es_juego(o, self.cfg))
        self.assertIsNotNone(bf_radar.classify_offer(o, self.cfg)[0])

    def test_precio_de_oferta_y_no_el_de_antes(self):
        for texto, precio in (
            ("Sudadera PUMA KING ❌ Antes: 85,00€ 💰 Oferta 29,99€ (-65% 🔥 )", 29.99),
            ("Otros números a 41,93€!!! ❌ Antes: 60,00€ 💰 Oferta 33,10€ (-45%)", 33.10),
            ("Botas Geox por 49,99 € (PVP 161,90 €) en Spartoo", 49.99),
            ("PVP: 161,90 € y ahora 49,99 €", 49.99),
            ("Juego por 9,99 € en PlayStation Store (antes 39,99 €)", 9.99),
            ("Monitor Koorui por 89,99€", 89.99),
            ("Televisor TCL por 1.065,18 €", 1065.18),
            ("TCL a 1.299€ (antes: 1.899€)", 1299.0),
            ("PRECIO: 16.34€ ❌ (Antes: 23.01€)", 16.34),
            ("Precio oficial ➡️ 999 € ✅ Precio oferta ➡️ 694,50 €", 694.50),
        ):
            self.assertEqual(bf_radar.parse_price_from_text(texto), precio, texto)

    def test_chollazo_no_es_minimo_historico(self):
        o = bf_radar.Offer(id="1", title="CHOLLAZO TELEVISOR QNED", url="https://x.es", source="t", price=399.0)
        self.assertIsNone(bf_radar.classify_offer(o, self.cfg)[0])
        o.text = "Mínimo histórico"
        self.assertEqual(bf_radar.classify_offer(o, self.cfg)[0], "electronica")

    def test_rebajas_ropa_de_marca_y_monitores_hasta_la_fecha(self):
        en, fuera = datetime(2027, 1, 31, 12, tzinfo=ZoneInfo("Europe/Madrid")), datetime(2027, 2, 1, 12, tzinfo=ZoneInfo("Europe/Madrid"))

        def perfil(titulo, now=en, **k):
            return bf_radar.classify_offer(bf_radar.Offer(id="1", title=titulo, url="https://x.es", source="t", **k), self.cfg, now=now)[0]
        ropa = (("Sudadera PUMA con capucha", dict(price=27.99)), ("Zapatillas adidas Runfalcon", dict(price=70.0, discount=50)),
                ("Chaqueta Helly Hansen", dict(price=87.7, text="mínimo histórico")), ("Abrigo sin marca", dict(price=50.0, temp=250)))
        for titulo, k in ropa:
            self.assertEqual(perfil(titulo, **k), "ropa", titulo)
            self.assertIsNone(perfil(titulo, now=fuera, **k), titulo)
        for titulo, k in (("Sudadera RESYLA MEN", dict(price=14.69, discount=60)), ("Zapatillas adidas mujer", dict(price=30.0, discount=60)),
                          ("Joma Chaqueta Urban IV 7 y 8 años", dict(price=18.99)), ("Zapatillas Nike", dict(price=79.99, discount=10))):
            self.assertIsNone(perfil(titulo, **k), titulo)

    def test_monitores_solo_en_el_presupuesto(self):
        def perfil(titulo, **k):
            return bf_radar.classify_offer(bf_radar.Offer(id="1", title=titulo, url="https://x.es", source="t", **k), self.cfg)[0]
        for titulo, precio in (('Monitor gaming Philips 23.8" Full-HD 260 Hz, compatible Xbox', 89.91), ('Monitor 27" QHD 200 Hz', 119.0), ("El monitor gaming KOORUI G2711V", 70.0)):
            self.assertEqual(perfil(titulo, price=precio), "electronica", titulo)
        for titulo, k in (('Monitor 27" QHD 180 Hz', dict(price=149.0, discount=60)), ('Monitor LG 27" 4K', dict(price=300.0, temp=900)), ('Monitor 19" 60 Hz', dict(price=45.0, discount=50)),
                          ("Monitor táctil para coche 10 pulgadas", dict(price=80.0, discount=30)), ("Monitor de bebé 5 pulgadas", dict(price=80.0, discount=30))):
            self.assertIsNone(perfil(titulo, **k), titulo)
        self.assertEqual(perfil('Monitor OLED 27" 240 Hz', price=150.0, text="error de precio"), "electronica")
        sin = {**self.cfg, "busco": {}}
        for desc, esperado in ((10, None), (40, "electronica")):
            o = bf_radar.Offer(id="1", title='Monitor 27" QHD', url="https://x.es", source="t", price=300.0, discount=desc)
            self.assertEqual(bf_radar.classify_offer(o, sin)[0], esperado)

    def test_talla_46(self):
        for texto, hay in (
            ("Disponibles en muchos números del 41⅓ al 49⅓ (41⅓, 42, 42⅔, 44⅔, 45⅓, 48 y 49⅓). Antes: 80,00€", False),
            ("Zapatillas unisex tallas varias de la 40 a la 52.5 | 44,97€", True),
            ("Tallas- 38, 38.5, 39 | 49,99€", False), ("Tallas 44, 45 y 46", True), ("Tallas 42, 43 y 44 , y del 41 al 48,5", True),
            ("Core Black, 40 2/3 EU ✨ para hombre", False), ("Tan Durabuck, 45 EU · Muchos números y colores disponibles", None),
            ("Zapatillas adidas, 46 EU", True), ("Zapatillas Puma por 34,9€ · Precio del 23/12/2026", None), ("Zapatillas Munich por 46€", None),
            ("Zapatilla Strutter https://x.es/a-29-94-bajo-su-media-de-43-49", None),
        ):
            self.assertIs(bf_radar.tiene_talla(texto, 46), hay, texto)

    def test_la_talla_se_dice_en_el_aviso(self):
        def clasifica(texto):
            o = bf_radar.Offer(id="1", title="Zapatillas adidas Runfalcon hombre", url="https://x.es", source="t", price=30.0, text=texto)
            return bf_radar.classify_offer(o, self.cfg, now=datetime(2027, 1, 2, tzinfo=ZoneInfo("Europe/Madrid")))
        self.assertIn("Talla 46 disponible", clasifica("Tallas del 40 al 47")[1])
        self.assertIn("Mira si queda la 46", clasifica("")[1])
        self.assertIsNone(clasifica("Tallas 39, 40 y 41")[0])

    def test_chollosconaura_titulo_descuento_y_falsos_chollos(self):
        doc = ('<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="c/1"><div class="tgme_widget_message_text">'
               '🤯<br/>¡Chollazo!<br/>30,50 €<br/>(−45 % bajo lo habitual)<br/>Reebok Nano X5<br/>Categoría: zapatillas para hombre <a href="https://x.es/1">x</a></div></div></div>')
        o = bf_radar.parse_telegram_html(doc, "c")[0]
        self.assertEqual((o.title, o.price, o.discount), ("Reebok Nano X5", 30.5, 45))
        self.assertEqual(bf_radar.classify_offer(o, self.cfg, now=datetime(2027, 1, 2, tzinfo=ZoneInfo("Europe/Madrid")))[0], "ropa")
        falso = bf_radar.Offer(id="2", title="Anunciado: −52 %. ¿Chollo? No.", url="https://x.es", source="t", price=23.99, discount=52, text="Auriculares inalámbricos")
        self.assertIsNone(bf_radar.classify_offer(falso, self.cfg)[0])

    def test_portatil_de_512_gb_no_es_un_vaquero_ni_un_juguete_electronica(self):
        def perfil(titulo, **k):
            return bf_radar.classify_offer(bf_radar.Offer(id="1", title=titulo, url="https://x.es", source="t", discount=50, **k), self.cfg)[0]
        self.assertEqual(perfil("Portátil CHUWI CoreBook (i5, 16/512 GB)", price=418.0), "electronica")
        self.assertEqual(perfil("Levi's 512 Slim Taper", price=39.0), "ropa")
        self.assertIsNone(perfil("Juego de viaje Ratón Ratonera", price=4.48))
        self.assertIsNone(perfil("Barbie Fashionistas", price=6.99, text="x" * 230 + " tablet"))

    def test_canal_parado_o_sin_mensajes_cuenta_como_fallo(self):
        ahora = datetime(2026, 12, 25, 12, tzinfo=ZoneInfo("UTC"))
        self.assertIn("01/04/2026", bf_radar.canal_parado('<time datetime="2026-04-01T11:57:00+00:00">', ahora))
        self.assertEqual(bf_radar.canal_parado('<time class="t" datetime="2026-12-24T11:57:00+00:00">', ahora), "")
        self.assertEqual(bf_radar.canal_parado("", ahora), "")

    def test_id_de_amazon_en_enlaces_de_ofertitas(self):
        self.assertEqual(bf_radar.extract_canonical_id("https://www.ofertitas.es/tienda/?asin=B0BZWN35ZN&o=tg")[0], "B0BZWN35ZN")

    def test_ofertas_para_el_briefing_guarda_48_horas(self):
        ahora = datetime(2026, 12, 25, 12, 0, tzinfo=ZoneInfo("UTC"))
        viejas = [{"ts": "2026-12-23T11:00:00+00:00", "titulo": "vieja"}, {"ts": "2026-12-24T11:00:00+00:00", "titulo": "ayer"}]
        o = bf_radar.Offer(id="1", title="Monitor", url="https://a.es", final_url="https://b.es", source="tg:x", price=99.0, discount=45, profile="electronica")
        res = bf_radar.apuntar_oferta(o, viejas, ahora)
        self.assertEqual([x["titulo"] for x in res], ["ayer", "Monitor"])
        self.assertEqual((res[1]["precio"], res[1]["descuento"], res[1]["enlace"]), (99.0, 45, "https://b.es"))

    def test_asin_desde_chollometro_amazon(self):
        cm = bf_radar.Offer(
            id="cm:2090594",
            title="Logitech MX Keys S",
            url="https://www.chollometro.com/ofertas/logitech-mx-keys-s-2090594",
            source="rss:subiendo",
            merchant="Amazon",
            price=69.99,
            temp=350,
        )
        with mock.patch.object(bf_radar, "_follow_redirect", return_value="https://www.amazon.es/dp/B0FPNFD29W?tag=pepperugc-21"):
            bf_radar.enrich_offer_url(cm)
        self.assertEqual(cm.asin, "B0FPNFD29W")
        self.assertEqual(cm.canonical_id, "asin:B0FPNFD29W")
        kb = bf_radar.build_inline_keyboard(cm, interactive=False)
        self.assertTrue(any("keepa.com/#!product/9-B0FPNFD29W" in b["url"] for row in kb["inline_keyboard"] for b in row))

    def test_parser_precio_ignora_euros_de_descuento_ahorro_cupon(self):
        self.assertIsNone(
            bf_radar.parse_price_from_text("Auriculares Sony WH-1000XM4C con 45 € de descuento. No es un error.")
        )
        self.assertEqual(
            bf_radar.parse_price_from_text("Auriculares Sony WH-1000XM4C por 179,99 € con 45 € de descuento"),
            179.99,
        )
        self.assertEqual(
            bf_radar.parse_price_from_text("Cupón de 20€ y ahorro de 30 €: se queda en 89,90 €"),
            89.90,
        )
        self.assertIsNone(bf_radar.parse_price_from_text("Llévatelo con 15€ menos aplicando cupón"))

    def test_blacklist_electronica_filtra_vst_xbox_apps_recopilacion(self):
        for ruido in (
            "Plugin Vst - VIRTUAL PIANIST VOGUE ¡GRATIS!",
            "Super Bomberman Collection – Xbox Series X",
            "My English Grammar Test / Recopilación Ofertas Minecraft",
            "Juego gratis en Play Store por tiempo limitado",
            "App gratis en App Store para iPad",
        ):
            o = bf_radar.Offer(id="r", title=ruido, url="https://example.com", source="rss:nuevos", category="Electrónica", temp=350, discount=50)
            self.assertIsNone(bf_radar.classify_offer(o, self.cfg)[0], f"Debería descartar: {ruido}")

    def test_filtro_ropa_descarta_onlblush_mujer_y_acepta_vaqueros_hombre(self):
        mujer = bf_radar.Offer(
            id="m1",
            title="ONLY ONLBLUSH Vaqueros Flared Tiro Alto Mujer -55%",
            url="https://www.amazon.es/dp/B000000001",
            source="tg:tuschollos",
            price=19.99,
            discount=55,
        )
        self.assertIsNone(bf_radar.classify_offer(mujer, self.cfg)[0])

        hombre = bf_radar.Offer(
            id="h1",
            title="Levi's 501 Original Fit Vaqueros Hombre W34 L32 -50%",
            url="https://www.amazon.es/dp/B000000002",
            source="rss:subiendo",
            price=39.99,
            discount=50,
        )
        p_hombre, reasons = bf_radar.classify_offer(hombre, self.cfg)
        self.assertEqual(p_hombre, "ropa")
        self.assertTrue(any("W34" in r for r in reasons))

        marca_barata = bf_radar.Offer(
            id="h2",
            title="Jack & Jones Pantalón Chino Hombre Talla L",
            url="https://www.amazon.es/dp/B000000003",
            source="tg:chollos_espana",
            price=24.99,
            discount=30,
        )
        self.assertEqual(bf_radar.classify_offer(marca_barata, self.cfg)[0], "ropa")

    def test_deteccion_vip_smartwatch_consolas_y_audio_semi_inear(self):
        reloj_ok = bf_radar.Offer(
            id="v1", title="Amazfit Active 2 Smartwatch Redondo 5ATM -30%",
            url="https://www.amazon.es/dp/B000000010", source="rss:subiendo", price=99.0, discount=30,
        )
        self.assertEqual(bf_radar.classify_offer(reloj_ok, self.cfg)[0], "vip")

        reloj_caro = bf_radar.Offer(
            id="v2", title="Amazfit GTR 4 Smartwatch 5ATM -30%",
            url="https://www.amazon.es/dp/B000000011", source="rss:subiendo", price=169.0, discount=30,
        )
        self.assertNotEqual(bf_radar.classify_offer(reloj_caro, self.cfg)[0], "vip")

        audio_ok = bf_radar.Offer(
            id="v3", title="Xiaomi Redmi Buds Active auriculares semi in-ear -30%",
            url="https://www.amazon.es/dp/B000000012", source="tg:tuschollos", price=12.99, discount=30,
        )
        self.assertEqual(bf_radar.classify_offer(audio_ok, self.cfg)[0], "vip")

        audio_inear = bf_radar.Offer(
            id="v4", title="FreeBuds 5i auriculares in-ear con almohadillas de silicona -40%",
            url="https://www.amazon.es/dp/B000000013", source="tg:tuschollos", price=49.0, discount=40,
        )
        self.assertIsNone(bf_radar.classify_offer(audio_inear, self.cfg)[0])

        consola = bf_radar.Offer(
            id="v5", title="Tarjeta saldo eShop Nintendo 50€ -26%",
            url="https://example.com/eshop", source="rss:nuevos", price=37.0, discount=26,
        )
        self.assertEqual(bf_radar.classify_offer(consola, self.cfg)[0], "vip")

    def test_posts_misterio(self):
        bad = bf_radar.Offer(
            id="x1", title="¿Adivinas qué es? Chollazo -40%",
            url="https://tienda.example.com/x", source="tg:koimoroo", discount=40,
        )
        self.assertIsNone(bf_radar.classify_offer(bad, self.cfg)[0])

        ok = bf_radar.Offer(
            id="x2", title="¿Adivinas qué es? Auriculares AirPods semi in-ear -55%",
            url="https://www.amazon.es/dp/B09G9FPHY6", final_url="https://www.amazon.es/dp/B09G9FPHY6",
            asin="B09G9FPHY6", source="tg:koimoroo", discount=55, price=89.0,
        )
        self.assertEqual(bf_radar.classify_offer(ok, self.cfg)[0], "vip")

    def test_modo_nocturno_madrid(self):
        mad = ZoneInfo("Europe/Madrid")
        noche = datetime(2026, 11, 27, 2, 15, tzinfo=mad)
        dia = datetime(2026, 11, 27, 11, 0, tzinfo=mad)
        borde = datetime(2026, 11, 27, 0, 29, tzinfo=mad)

        self.assertTrue(bf_radar.should_silence("ropa", 50, now=noche, config=self.cfg))
        self.assertFalse(bf_radar.should_silence("ropa", 50, now=dia, config=self.cfg))
        self.assertFalse(bf_radar.should_silence("ropa", 50, now=borde, config=self.cfg))
        self.assertFalse(bf_radar.should_silence("vip", 25, now=noche, config=self.cfg))
        self.assertFalse(bf_radar.should_silence("electronica", 75, now=noche, config=self.cfg))

    def test_tarjeta_pillow_caption_y_botones_url_en_once(self):
        offer = bf_radar.Offer(
            id="b1", title="PS5 Slim Consola", url="https://www.amazon.es/dp/B09G9FPHY6",
            final_url="https://www.amazon.es/dp/B09G9FPHY6", asin="B09G9FPHY6",
            source="rss:subiendo", merchant="Amazon", category="Gaming",
            price=399.0, temp=620, profile="vip",
        )
        # Botones en --once: Ver oferta + Keepa + Comparar tiendas (todos URL, sin callbacks)
        kb_once = bf_radar.build_inline_keyboard(offer, interactive=False)
        all_btns = [b for row in kb_once["inline_keyboard"] for b in row]
        texts = [b["text"] for b in all_btns]
        self.assertIn("🛒 Ver oferta", texts)
        self.assertIn("📊 Keepa", texts)
        self.assertIn("🔍 Comparar tiendas", texts)
        self.assertTrue(all("url" in b and "callback_data" not in b for b in all_btns))

        # Caption incluye pie original
        cap = bf_radar.format_alert(offer, now=datetime(2026, 11, 26, 1, 5, tzinfo=ZoneInfo("Europe/Madrid")))
        self.assertIn("Visto a las 01:05 del 26/11. El precio puede cambiar.", cap)

        # Imagen JPEG generada con Pillow (visual.radar_card)
        img = bf_radar.generate_card_image(offer)
        self.assertIsNotNone(img)
        self.assertTrue(img.startswith(b"\xff\xd8\xff"))  # cabecera JPEG

    def test_parser_telegram_ignora_reply_y_sin_preview(self):
        html_ok = """
        <div class="tgme_widget_message_wrap">
          <div class="tgme_widget_message" data-post="tuschollos/123">
            <a class="tgme_widget_message_reply">Texto citado antiguo -90% 1€</a>
            <div class="tgme_widget_message_text">
              Amazfit Active 2 por solo 95€ (-35%)
              <a href="https://amzn.to/abc">Comprar</a>
            </div>
          </div>
        </div>
        """
        offers = bf_radar.parse_telegram_html(html_ok, "tuschollos")
        self.assertEqual(len(offers), 1)
        self.assertNotIn("citado", offers[0].text)
        self.assertEqual(offers[0].price, 95.0)
        self.assertEqual(offers[0].discount, 35)
        self.assertEqual(offers[0].url, "https://amzn.to/abc")
        self.assertEqual(bf_radar.parse_telegram_html("<html><body>Sin preview</body></html>", "privado"), [])

    def test_salud_fuentes_3_fallos_y_recuperacion(self):
        salud: dict = {}
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", False, "timeout")[0], False)
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", False, "timeout")[0], False)
        alert3, msg3 = bf_radar.update_source_health(salud, "tg:a", False, "timeout")
        self.assertTrue(alert3)
        self.assertIn("3 fallos seguidos", msg3)
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", False, "timeout")[0], False)
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", True)[0], False)
        self.assertEqual(salud["tg:a"]["fails"], 0)

    def test_ejecucion_once_y_dry_run_con_send_photo(self):
        rss_sample = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:pepper="http://www.pepper.com/rss">
          <channel>
            <item>
              <title>420° - Amazfit Active 2 Smartwatch 5ATM -35%</title>
              <link>https://www.amazon.es/dp/B09G9FPHY6</link>
              <category>Electrónica</category>
              <description>Oferta flash 89,99 €</description>
              <pepper:merchant name="Amazon" price="89,99 €"/>
            </item>
          </channel>
        </rss>"""

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            cfg_path = Path(tmp) / "config.json"
            cfg_min = {
                **self.cfg,
                "sources": {
                    "chollometro_rss": ["https://www.chollometro.com/rss/subiendo"],
                    "chollometro_directo": [],
                    "telegram_channels": [],
                },
            }
            cfg_path.write_text(json.dumps(cfg_min), encoding="utf-8")

            enviados = []
            with mock.patch.object(bf_radar, "fetch_html", return_value=rss_sample), \
                 mock.patch.object(bf_radar, "resolve_telegram_credentials", return_value=("tok", "123")), \
                 mock.patch.object(bf_radar, "send_telegram_alert", side_effect=lambda *a, **kw: enviados.append((a, kw)) or True):
                r_dry = bf_radar.run_once(dry_run=True, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(r_dry["selected"], 1)
                self.assertEqual(r_dry["cards_generated"], 1)
                self.assertEqual(r_dry["sent"], 0)
                self.assertFalse((data_dir / "estado_vistos.json").exists())

                r_real = bf_radar.run_once(dry_run=False, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(r_real["sent"], 1)
                self.assertIsNotNone(enviados[0][1]["image_bytes"])
                self.assertTrue((data_dir / "estado_vistos.json").exists())

                r_dup = bf_radar.run_once(dry_run=False, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(r_dup["sent"], 0)

    def test_parser_directo_prepared_html_description_y_dedup_hash(self):
        inner = (
            '⭐ <strong>13883º </strong>'
            '<a href="https://www.chollometro.com/ofertas/movistar-plus-2085248">Movistar Plus+: 2 € durante 2 meses → 2€</a><br />'
            '⭐ <strong>7785º </strong>'
            '<a href="https://www.chollometro.com/ofertas/switch2-zelda-2070404">Switch 2 Zelda -30% → 49,99€</a><br />'
        )
        page = f'<script>window.__DATA__={{"preparedHtmlDescription":{json.dumps(inner)}}};</script>'
        seen: dict = {}
        offers1, hashes1 = bf_radar.parse_directo_html(page, "https://www.chollometro.com/ofertas/directo-2089312", seen)
        self.assertEqual(len(offers1), 2)
        self.assertEqual(offers1[0].temp, 13883)
        self.assertEqual(offers1[0].price, 2.0)
        self.assertEqual(offers1[1].id, "cm:2070404")
        for h in hashes1:
            seen[h] = "2026-11-26T10:00:00+00:00"
        offers2, hashes2 = bf_radar.parse_directo_html(page, "https://www.chollometro.com/ofertas/directo-2089312", seen)
        self.assertEqual(len(offers2), 0)
        self.assertEqual(len(hashes2), 0)

    def test_caption_seguro_html_bajo_1000_y_aislamiento_por_oferta(self):
        largo = bf_radar.Offer(
            id="l1",
            title="A" * 1200 + " <script>&",
            url="https://www.amazon.es/dp/B09G9FPHY6",
            source="rss:subiendo",
            merchant="Amazon",
            category="Electrónica",
            price=99.0,
            temp=500,
            profile="vip",
            reasons=["Motivo " * 40],
        )
        cap = bf_radar.format_alert(largo, max_len=1000)
        self.assertLessEqual(len(cap), 1000)
        self.assertEqual(cap.count("<b>"), cap.count("</b>"))
        self.assertEqual(cap.count("<i>"), cap.count("</i>"))
        self.assertIn("El precio puede cambiar.</i>", cap)

        # Fallback sendPhoto -> sendMessage si sendPhoto falla
        with mock.patch.object(bf_radar.requests, "post") as m_post:
            resp_ok = mock.MagicMock()
            resp_ok.raise_for_status.return_value = None
            m_post.side_effect = [RuntimeError("photo 400"), resp_ok]
            ok = bf_radar.send_telegram_alert("tok", "123", cap, image_bytes=b"\xff\xd8\xff")
            self.assertTrue(ok)
            self.assertEqual(m_post.call_count, 2)
            self.assertIn("/sendPhoto", m_post.call_args_list[0].args[0])
            self.assertIn("/sendMessage", m_post.call_args_list[1].args[0])

        # Una oferta defectuosa no impide enviar el resto ni guardar estado
        rss_two = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0" xmlns:pepper="http://www.pepper.com/rss">
          <channel>
            <item>
              <title>600° - Amazfit Active 2 Smartwatch 5ATM -35%</title>
              <link>https://www.amazon.es/dp/B000000001</link>
              <category>Electrónica</category>
              <pepper:merchant name="Amazon" price="99,00 €"/>
            </item>
            <item>
              <title>500° - Xiaomi Watch S3 Smartwatch 5ATM -35%</title>
              <link>https://www.amazon.es/dp/B000000002</link>
              <category>Electrónica</category>
              <pepper:merchant name="Amazon" price="89,00 €"/>
            </item>
          </channel>
        </rss>"""
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            cfg_path = Path(tmp) / "config.json"
            cfg_min = {**self.cfg, "sources": {"chollometro_rss": ["https://www.chollometro.com/rss/subiendo"], "chollometro_directo": [], "telegram_channels": []}}
            cfg_path.write_text(json.dumps(cfg_min), encoding="utf-8")
            with mock.patch.object(bf_radar, "fetch_html", return_value=rss_two), \
                 mock.patch.object(bf_radar, "resolve_telegram_credentials", return_value=("tok", "123")), \
                 mock.patch.object(bf_radar, "generate_card_image", return_value=b"\xff\xd8\xff"), \
                 mock.patch.object(bf_radar, "send_telegram_alert", side_effect=[RuntimeError("fallo oferta 1"), True]):
                res = bf_radar.run_once(dry_run=False, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(res["selected"], 2)
                self.assertEqual(res["sent"], 1)
                self.assertTrue((data_dir / "estado_vistos.json").exists())


if __name__ == "__main__":
    unittest.main()
