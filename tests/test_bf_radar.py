"""Pruebas unitarias de CholloBot (Fase 1 + Fase 2)."""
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
        self.assertTrue(bf_radar.is_duplicate(o2, vistos))   # mismo ASIN + mismo precio -> duplicado
        self.assertFalse(bf_radar.is_duplicate(o3, vistos))  # mismo ASIN + precio distinto -> pasa

        # Respaldo por similitud de título en tienda sin ASIN
        s1 = bf_radar.Offer(id="a", title="Zapatillas Nike Giannis Immortality 4 Baloncesto", url="https://nike.com/a", source="tg:a", price=49.0)
        s2 = bf_radar.Offer(id="b", title="Zapatillas Nike Giannis Immortality 4 Baloncesto!", url="https://zalando.es/b", source="rss:b", price=49.0)
        bf_radar.mark_seen(s1, vistos)
        self.assertTrue(bf_radar.is_duplicate(s2, vistos))

    def test_filtro_ropa_descarta_onlblush_mujer_y_acepta_vaqueros_hombre(self):
        mujer = bf_radar.Offer(
            id="m1",
            title="ONLY ONLBLUSH Vaqueros Flared Tiro Alto Mujer -55%",
            url="https://www.amazon.es/dp/B000000001",
            source="tg:tuschollos",
            price=19.99,
            discount=55,
        )
        p_mujer, _ = bf_radar.classify_offer(mujer, self.cfg)
        self.assertIsNone(p_mujer)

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
        p_barata, _ = bf_radar.classify_offer(marca_barata, self.cfg)
        self.assertEqual(p_barata, "ropa")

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

    def test_botones_inline_once_vs_interactivo(self):
        offer = bf_radar.Offer(
            id="b1", title="PS5", url="https://www.amazon.es/dp/B09G9FPHY6",
            final_url="https://www.amazon.es/dp/B09G9FPHY6", asin="B09G9FPHY6", source="rss", profile="vip",
        )
        kb_once = bf_radar.build_inline_keyboard(offer, interactive=False)
        self.assertEqual(len(kb_once["inline_keyboard"]), 1)
        self.assertEqual(len(kb_once["inline_keyboard"][0]), 2)
        self.assertIn("keepa.com/#!product/9-B09G9FPHY6", kb_once["inline_keyboard"][0][1]["url"])

        kb_int = bf_radar.build_inline_keyboard(offer, interactive=True)
        self.assertEqual(len(kb_int["inline_keyboard"]), 2)
        self.assertIn("callback_data", kb_int["inline_keyboard"][1][0])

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

        # Canal sin vista previa -> lista vacía sin excepción
        self.assertEqual(bf_radar.parse_telegram_html("<html><body>Sin preview</body></html>", "privado"), [])

    def test_salud_fuentes_3_fallos_y_recuperacion(self):
        salud: dict = {}
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", False, "timeout")[0], False)
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", False, "timeout")[0], False)
        alert3, msg3 = bf_radar.update_source_health(salud, "tg:a", False, "timeout")
        self.assertTrue(alert3)
        self.assertIn("3 fallos seguidos", msg3)
        # 4º fallo no repite
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", False, "timeout")[0], False)
        # Recuperación resetea
        self.assertEqual(bf_radar.update_source_health(salud, "tg:a", True)[0], False)
        self.assertEqual(salud["tg:a"]["fails"], 0)

    def test_ejecucion_once_y_dry_run(self):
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
                    "chollometro_directo": ["<URL_HILO_DIRECTO>"],
                    "telegram_channels": [],
                },
            }
            cfg_path.write_text(json.dumps(cfg_min), encoding="utf-8")

            enviados = []
            with mock.patch.object(bf_radar, "fetch_html", return_value=rss_sample), \
                 mock.patch.object(bf_radar, "resolve_telegram_credentials", return_value=("tok", "123")), \
                 mock.patch.object(bf_radar, "send_telegram_message", side_effect=lambda *a, **kw: enviados.append((a, kw)) or True):
                # 1) --dry-run no envía ni crea JSONs
                r_dry = bf_radar.run_once(dry_run=True, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(r_dry["selected"], 1)
                self.assertEqual(r_dry["sent"], 0)
                self.assertEqual(len(enviados), 0)
                self.assertFalse((data_dir / "estado_vistos.json").exists())

                # 2) --once envía 1 alerta y guarda data/*.json
                r_real = bf_radar.run_once(dry_run=False, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(r_real["sent"], 1)
                self.assertEqual(len(enviados), 1)
                self.assertTrue((data_dir / "estado_vistos.json").exists())
                self.assertTrue((data_dir / "historico.json").exists())
                self.assertTrue((data_dir / "salud_fuentes.json").exists())

                # 3) Segunda pasada deduplica y no vuelve a enviar
                r_dup = bf_radar.run_once(dry_run=False, data_dir=data_dir, config_path=cfg_path)
                self.assertEqual(r_dup["sent"], 0)


if __name__ == "__main__":
    unittest.main()
