"""Pruebas del mando por Telegram: órdenes, botones, resúmenes, bajadas de precio y chollos falsos."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bf_radar  # noqa: E402
import mando  # noqa: E402

AHORA = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)  # 11:00 en Madrid
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


def oferta(titulo, precio=None, **k):
    return bf_radar.Offer(id=k.pop("id", titulo), title=titulo, url=k.pop("url", "https://x.es"), source="tg:c", price=precio, **k)


def ficha(n, **k):
    return {"h": f"h{n}", "ts": AHORA.isoformat(), "titulo": f"Producto {n}", "precio": 10.0 + n, "antes": None, "descuento": n, "temperatura": 0,
            "perfil": "electronica", "tipos": ["electronica"], "motivos": [], "enlace": "https://x.es/?a=1&b=2", **k}


class FalsoTelegram:
    chat = "77"

    def __init__(self, updates=()):
        self.updates, self.llamadas = list(updates), []

    def api(self, metodo, **d):
        self.llamadas.append((metodo, d))
        if metodo == "getUpdates":
            return [u for u in self.updates if u["update_id"] >= d["offset"]]
        return {}

    enviar, enviar_bloques = mando.Telegram.enviar, mando.Telegram.enviar_bloques

    def textos(self):
        return [d["text"] for m, d in self.llamadas if m == "sendMessage"]


def mensaje(n, texto, chat=77):
    return {"update_id": n, "message": {"chat": {"id": chat}, "text": texto}}


class TestOrdenes(unittest.TestCase):
    def setUp(self):
        self.aj = mando.leer_ajustes(Path("/no-existe"))
        self.pend = []

    def di(self, texto):
        return mando.orden(texto, self.aj, CFG, self.pend, AHORA)[0]

    def test_busco_entiende_precio_y_nombre(self):
        for texto, nombre, precio in (
            ("/busco aspiradora 100-200", "aspiradora", [100, 200]), ("busco Aspiradora Dyson 200 - 100 €", "Aspiradora Dyson", [100, 200]),
            ("/busco cafetera hasta 80", "cafetera", [0, 80]), ("/busco cafetera 80€", "cafetera", [0, 80]),
            ("/busco switch 2 de 200 a 350", "switch 2", [200, 350]), ("/busco iphone 17", "iphone 17", None),
        ):
            self.aj["busco"] = []
            self.di(texto)
            self.assertEqual(self.aj["busco"], [{"texto": nombre, "precio": precio}], texto)

    def test_busco_llega_al_momento_y_solo_en_su_precio(self):
        self.di("/busco aspiradora 100-200")
        cfg = mando.aplicar(CFG, self.aj)
        for titulo, precio, perfil in (("Aspiradora Dyson V8", 199.0, "busco"), ("Pack aspiradoras de mano", 100.0, "busco"), ("Filtro para aspiradora", 9.0, None),
                                       ("Aspiradora Dyson V15", 450.0, None), ("Robot de cocina", 150.0, None)):
            o = oferta(titulo, precio)
            o.profile, o.reasons = bf_radar.classify_offer(o, cfg)
            self.assertEqual(o.profile, perfil, titulo)
            self.assertEqual(bf_radar.es_urgente(o), perfil == "busco", titulo)

    def test_monitor_se_cambia_se_compra_y_se_recupera(self):
        def perfil(precio):
            return bf_radar.classify_offer(oferta('Monitor 27" QHD 180 Hz', precio), mando.aplicar(CFG, self.aj))[0]
        self.assertEqual((perfil(100.0), perfil(150.0)), ("electronica", None))
        self.di("/busco monitor 130-160")
        self.assertEqual((perfil(100.0), perfil(150.0)), (None, "electronica"))
        self.di("/comprado monitor")
        self.assertTrue(mando.esta_silenciado('Monitor 27" QHD', ["electronica"], self.aj, AHORA))
        self.assertFalse(mando.esta_silenciado('Monitor 27" QHD', ["electronica"], self.aj, AHORA + timedelta(days=91)))
        self.di("/activar monitor")
        self.assertEqual((self.aj["silenciados"], perfil(100.0)), ({}, "electronica"))

    def test_silenciar_por_palabra_por_tipo_y_con_plazo(self):
        self.di("/silenciar zapatillas adidas")
        self.di("/silenciar juegos")
        self.di("/silenciar ropa 7d")
        s = lambda t, tipos, cuando=AHORA: mando.esta_silenciado(t, tipos, self.aj, cuando)  # noqa: E731
        self.assertTrue(s("Zapatilla running Adidas Duramo", ["x"]))
        self.assertFalse(s("Zapatillas Puma Club", ["x"]))
        self.assertTrue(s("Code Vein II", ["vip", "juegos"]))
        self.assertTrue(s("Sudadera Puma", ["ropa"]))
        self.assertFalse(s("Sudadera Puma", ["ropa"], AHORA + timedelta(days=8)))

    def test_pausa_y_reanudar(self):
        self.di("/pausa 3d")
        self.assertTrue(mando.en_pausa(self.aj, AHORA + timedelta(days=2)))
        self.assertFalse(mando.en_pausa(self.aj, AHORA + timedelta(days=4)))
        self.di("/pausa")
        self.assertTrue(mando.en_pausa(self.aj, AHORA + timedelta(days=400)))
        self.di("/reanudar")
        self.assertFalse(mando.en_pausa(self.aj, AHORA))

    def test_numeros_del_resumen_descartan(self):
        self.aj["ultimo"] = [["ha", "Sudadera Puma King"], ["hb", "Ratón"], ["hc", "Cable"]]
        texto, botones = mando.orden("1 3", self.aj, CFG, [], AHORA)
        self.assertEqual(set(self.aj["descartados"]), {"ha", "hc"})
        self.assertIn("Sudadera Puma King", texto)
        self.assertEqual([b[0]["callback_data"] for b in botones], ["sil:puma", "sil:sudadera"])
        self.assertIn("No encuentro", self.di("9"))

    def test_todo_boton_cabe_en_64_bytes_y_se_escapa_el_html(self):
        self.di("/busco ñandú ñoño ñañá ñuñú ñeñé ñiñí áéíóú 10-20")
        self.di("/silenciar <b>ñandú ñoño ñañá ñuñú ñeñé ñiñí")
        texto, teclado = mando.ver_ajustes(self.aj, CFG, [], AHORA)
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for f in teclado for b in f))
        self.assertIn("&lt;b&gt;", texto)
        for f in list(teclado):  # y cada botón deshace lo suyo
            mando.boton(f[0]["callback_data"], "", teclado, self.aj, CFG, AHORA)
        self.assertEqual((self.aj["busco"], self.aj["monitor"]), ([], "comprado"))

    def test_boton_no_me_interesa_ofrece_silenciar_y_deshacer(self):
        teclado = [[{"text": "Ver", "url": "https://x.es"}], [{"text": "🚫 No me interesa", "callback_data": "no:abc"}]]
        aviso, t1 = mando.boton("no:abc", "🛍️ Zapatillas Skechers Uno", teclado, self.aj, CFG, AHORA)
        self.assertIn("abc", self.aj["descartados"])
        self.assertEqual([f[0].get("callback_data") for f in t1], [None, "ok:", "sil:skechers", "sil:zapatillas"])
        _, t2 = mando.boton("sil:skechers", "", t1, self.aj, CFG, AHORA)
        self.assertEqual((list(self.aj["silenciados"]), t2[2][0]["callback_data"]), (["skechers"], "act:skechers"))
        mando.boton("act:skechers", "", t2, self.aj, CFG, AHORA)
        self.assertEqual(self.aj["silenciados"], {})


class TestAtender(unittest.TestCase):
    def test_contesta_a_david_ignora_a_otros_y_no_repite(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            tg = FalsoTelegram([mensaje(5, "/busco aspiradora 100-200"), mensaje(6, "/pausa", chat=5), mensaje(7, "/ajustes")])
            self.assertEqual(mando.atender(tg, data, CFG, AHORA), 2)
            aj = mando.leer_ajustes(data)
            self.assertEqual((aj["offset"], aj["pausa"], len(aj["busco"])), (8, None, 1))
            self.assertIn("Aspiradora de 100 a 200 €", tg.textos()[-1])
            self.assertEqual(mando.atender(tg, data, CFG, AHORA), 0)
            self.assertNotIn("77", (data / "ajustes.json").read_text())  # la rama es pública: sin chat_id

    def test_una_orden_que_falla_no_bloquea_la_siguiente(self):
        with tempfile.TemporaryDirectory() as tmp:
            tg = FalsoTelegram([mensaje(1, "/ajustes"), mensaje(2, "/pausa")])
            with mock.patch.object(mando, "ver_ajustes", side_effect=RuntimeError):
                mando.atender(tg, Path(tmp), CFG, AHORA)
            self.assertEqual(mando.leer_ajustes(Path(tmp))["pausa"], "")

    def test_resumen_a_mano_vacia_la_cola(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            mando.guardar(data / "pendientes.json", [ficha(1), ficha(2)])
            tg = FalsoTelegram([mensaje(1, "/resumen"), mensaje(2, "/resumen")])
            mando.atender(tg, data, CFG, AHORA)
            self.assertIn("2 ofertas", tg.textos()[0])
            self.assertIn("nada nuevo", tg.textos()[1])
            self.assertEqual(mando.leer(data / "pendientes.json", None), [])


class TestResumen(unittest.TestCase):
    def test_toca_a_las_14_y_a_las_21_una_vez(self):
        aj = mando.leer_ajustes(Path("/no-existe"))
        dia = lambda h, m: datetime(2026, 12, 28, h, m, tzinfo=mando.MADRID)  # noqa: E731
        self.assertFalse(mando.toca_resumen(aj, CFG, dia(11, 0)))  # primera vez: solo empieza a contar
        self.assertFalse(mando.toca_resumen(aj, CFG, dia(13, 59)))
        self.assertTrue(mando.toca_resumen(aj, CFG, dia(14, 1)))
        aj["resumen"] = dia(14, 1).isoformat()
        self.assertFalse(mando.toca_resumen(aj, CFG, dia(20, 31)))
        self.assertTrue(mando.toca_resumen(aj, CFG, dia(23, 0)))  # si el de las 21:00 se retrasó, sale en cuanto pueda
        aj["pausa"] = ""
        self.assertFalse(mando.toca_resumen(aj, CFG, dia(23, 0)))

    def test_lo_mejor_primero_con_topes_y_enlaces_validos(self):
        pend = [ficha(n) for n in range(1, 13)] + [ficha(20 + n, perfil="ropa", descuento=60, motivos=["Botas", "Mira si queda la 46"]) for n in range(3)]
        pend.append(ficha(99, titulo="[SÚPER HISTÓRICO] Altavoz <Xiaomi> & más", descuento=5, antes=40.0, precio=20.0, motivos=["Mínimo histórico"]))
        bloques, ultimo = mando.montar_resumen(pend, CFG, AHORA)
        texto = "\n".join(bloques)
        self.assertEqual(len(ultimo), 11)  # 3 de ropa y 8 de electrónica como mucho
        self.assertIn("5 más flojas", texto)
        self.assertLess(texto.index("👕 Ropa"), texto.index("💻 Electrónica"))
        self.assertEqual(ultimo[3][0], "h99")  # la que ha bajado, delante de las demás de su grupo
        self.assertIn("Altavoz &lt;Xiaomi&gt; &amp; más", texto)
        self.assertIn("📉 lo viste a 40 €", texto)
        self.assertIn("mira si queda la 46", texto)
        self.assertIn('href="https://x.es/?a=1&amp;b=2"', texto)

    def test_la_cola_caduca_y_respeta_lo_silenciado(self):
        aj = mando.leer_ajustes(Path("/no-existe"))
        aj["descartados"]["h2"] = AHORA.isoformat()
        aj["silenciados"]["juegos"] = None
        pend = [ficha(1), ficha(2), ficha(3, ts=(AHORA - timedelta(hours=25)).isoformat()), ficha(4, tipos=["vip", "juegos"])]
        self.assertEqual([o["h"] for o in mando.limpiar_pendientes(pend, aj, AHORA)], ["h1"])

    def test_si_telegram_falla_la_cola_no_se_pierde(self):
        class Roto(FalsoTelegram):
            def enviar_bloques(self, *a, **k):
                raise OSError
        aj, pend = mando.leer_ajustes(Path("/no-existe")), [ficha(1)]
        with self.assertRaises(OSError):
            mando.enviar_resumen(Roto(), aj, CFG, pend, AHORA)
        self.assertEqual((len(pend), aj["resumen"]), (1, None))


class TestRepetidosYFalsos(unittest.TestCase):
    def test_solo_reavisa_si_baja_un_10_por_ciento(self):
        v = {}
        amz = dict(canonical_id="B0XIAOMI01")
        bf_radar.mark_seen(oferta("Monitor gaming Xiaomi G27i 2026", 119.0, **amz), v)
        for precio, repetida in ((119.0, True), (125.0, True), (110.0, True), (99.0, False)):
            o = oferta("Monitor Xiaomi", precio, **amz)
            self.assertEqual(bf_radar.is_duplicate(o, v), repetida, precio)
        self.assertEqual(o.antes, 119.0)
        self.assertIn("lo viste a 119,00 €", bf_radar.format_alert(o))
        bf_radar.mark_seen(o, v)
        self.assertTrue(bf_radar.is_duplicate(oferta("Monitor Xiaomi", 99.0, **amz), v))

    def test_mismo_producto_y_precio_en_otro_canal(self):
        v = {}
        bf_radar.mark_seen(oferta("CHOLLITO ALTAVOZ XIAOMI SOUND POCKET 5W", 15.31), v)
        self.assertTrue(bf_radar.is_duplicate(oferta("Altavoz Xiaomi Sound Pocket 5W. Diseño de bolsillo portátil", 15.31, canonical_id="B0ALTAVOZ1"), v))
        self.assertFalse(bf_radar.is_duplicate(oferta("Altavoz JBL Go 4 rojo", 15.31), v))
        bf_radar.mark_seen(oferta("CHOLLAZO ZAPATILLAS ADIDAS", 32.5, canonical_id="B0OWNTHEGA"), v)
        otras = oferta("CHOLLAZO ZAPATILLAS ADIDAS", 22.0, canonical_id="B0VLCOURT1")  # otro modelo con el mismo reclamo
        self.assertEqual((bf_radar.is_duplicate(otras, v), otras.antes), (False, None))

    def test_migra_el_formato_anterior(self):
        v = {"keys": {"B0AAAAAAAA|50.00": "2026-12-20T10:00:00+00:00", "B0AAAAAAAA|40.00": "2026-12-21T10:00:00+00:00", "id:tg:x/1|na": "2026-12-21T10:00:00+00:00"},
             "titles": {"auriculares sony wh ch720n": "2026-12-21T10:00:00+00:00"}}
        bf_radar.migrar_vistos(v)
        self.assertEqual((v["productos"]["B0AAAAAAAA"], "keys" in v), ({"p": None, "t": "", "ts": "2026-12-21T10:00:00+00:00"}, False))
        visto = lambda precio: bf_radar.is_duplicate(oferta("Ratón", precio, canonical_id="B0AAAAAAAA"), v)  # noqa: E731
        self.assertEqual([visto(30.0), visto(29.0), visto(26.0)], [True, True, False])  # el primer precio fiable es el de hoy
        self.assertTrue(bf_radar.is_duplicate(oferta("Auriculares Sony WH CH720N", 60.0), v))
        bf_radar.migrar_vistos(v)  # la segunda vez no toca nada
        self.assertEqual(len(v["productos"]), 2)

    def test_chollo_falso_de_chollosconaura(self):
        doc = ("<div>🚨 <br/>Anunciado: −57 %. ¿Chollo? No.<br/>Sony WH-CH720N Auriculares Inalámbricos hoy: 64,90 €.<br/>"
               "Su precio medio real: 66,85 € → rebaja real del 3 %.<br/>El 17 dic ya costaba 64,90 €.</div>")
        falsos = {t: {"p": p} for t, p in bf_radar.chollos_falsos(doc).items()}
        self.assertEqual(falsos, {"sony wh-ch720n auriculares inalambricos": {"p": 64.9}})
        self.assertTrue(bf_radar.es_falso(oferta("Auriculares Sony WH-CH720N", 65.0), falsos))
        self.assertFalse(bf_radar.es_falso(oferta("Auriculares Sony WH-CH720N", 45.0), falsos))  # ahora sí ha bajado
        self.assertFalse(bf_radar.es_falso(oferta("Auriculares inalámbricos JBL Tune", 65.0), falsos))
        self.assertFalse(bf_radar.es_falso(oferta("Auriculares inalámbricos Oppo Bluetooth", 24.0), {"auriculares inalambricos bluetooth": {"p": 23.99}}))

    def test_urgente(self):
        for motivos, urgente in ((["Monitor en tu presupuesto"], True), (["Zapatillas", "Talla 46 disponible"], True), (["Consolas VIP", "Error de precio"], True),
                                 (["Zapatillas", "Mira si queda la 46"], False), (["Consolas VIP", "Mínimo histórico"], False), (["Pantalón hombre", "Tallas L/XL"], False)):
            self.assertEqual(bf_radar.es_urgente(oferta("x", 1.0, reasons=motivos)), urgente, motivos)
        self.assertIsNone(bf_radar.ERROR_PRECIO_RE.search("alerta de chollo (y no, no es error de precio)"))


class TestFiltros(unittest.TestCase):
    def test_juegos_que_no_dicen_la_consola_y_ropa_de_mujer(self):
        perfil = lambda o: bf_radar.classify_offer(o, CFG, now=AHORA)  # noqa: E731
        rayman = dict(category="Gaming", merchant="Nintendo eShop", text="11,99€ - Nintendo eShop LA AVENTURA QUE DIO ORIGEN A TODO")
        self.assertIsNone(perfil(oferta("Rayman: 30th Anniversary Edition", 11.99, temp=231, **rayman))[0])
        self.assertIsNotNone(perfil(oferta("Rayman: 30th Anniversary Edition", 11.99, temp=231, discount=60, **rayman))[0])
        self.assertIsNotNone(perfil(oferta("GRATIS. Pinlody (Microsoft Store, PC)", temp=309, category="Gaming"))[0])
        self.assertIsNotNone(perfil(oferta("Silla gaming Corsair", 99.0, temp=400, category="Gaming", merchant="Amazon"))[0])
        self.assertIsNone(perfil(oferta("NIKE W Ld-1000 SneakerMujer", 50.0, discount=60))[0])

    def test_un_70_por_ciento_no_es_un_error_de_precio(self):
        o = oferta("Alfombrilla de ratón Konix", 2.72, discount=73)
        o.profile, o.reasons = bf_radar.classify_offer(o, CFG)
        self.assertEqual((o.profile, bf_radar.es_urgente(o)), ("electronica", False))

    def test_titulos_del_resumen(self):
        for crudo, limpio in (("[SENSACIONAL] Zapatillas adidas VL Court", "Zapatillas adidas VL Court"), ("🔥 CHOLLAZO PUMA SUDADERA", "PUMA SUDADERA"),
                              ("Chollo Amazon! Soporte doble", "Soporte doble"), ("Rebaja! Monitor Lenovo", "Monitor Lenovo")):
            self.assertEqual(mando.titulo_limpio(crudo), limpio)


class TestBarrido(unittest.TestCase):
    def test_urgente_al_momento_y_el_resto_a_la_cola_y_al_resumen(self):
        item = '<item><title>{t}</title><link>https://www.amazon.es/dp/{a}</link><category>Electrónica</category><pepper:merchant name="Amazon" price="{p}"/></item>'
        rss = '<rss version="2.0" xmlns:pepper="http://www.pepper.com/rss"><channel>' + "".join(item.format(t=t, a=a, p=p) for t, a, p in (
            ("300° - Monitor LG 27 pulgadas Full HD", "B000000001", "99,00 €"), ("250° - Teclado Logitech K380 -45%", "B000000002", "25,00 €"),
        )) + "</channel></rss>"
        with tempfile.TemporaryDirectory() as tmp:
            data, cfg_path = Path(tmp) / "data", Path(tmp) / "config.json"
            cfg_path.write_text(json.dumps({**CFG, "sources": {"chollometro_rss": ["https://x/rss/nuevos"]}}), encoding="utf-8")
            enviados, tg = [], FalsoTelegram()
            with mock.patch.object(bf_radar, "fetch_html", return_value=rss), mock.patch.object(bf_radar, "generate_card_image", return_value=None), \
                 mock.patch.object(bf_radar, "resolve_telegram_credentials", return_value=("tok", "77")), mock.patch.object(mando, "Telegram", return_value=tg), \
                 mock.patch.object(bf_radar, "send_telegram_alert", side_effect=lambda *a, **k: enviados.append(a[2]) or True):
                barre = lambda h, m: bf_radar.run_once(data_dir=data, config_path=cfg_path, now=datetime(2026, 12, 28, h, m, tzinfo=mando.MADRID))  # noqa: E731
                r1 = barre(13, 31)
                self.assertEqual((r1["sent"], r1["en_cola"], r1["resumen"]), (1, 1, 0))
                self.assertIn("Monitor LG", enviados[0])
                r2 = barre(14, 1)
                self.assertEqual((r2["sent"], r2["en_cola"], r2["resumen"]), (0, 0, 1))
                self.assertIn("Teclado Logitech K380", tg.textos()[0])
                self.assertEqual(mando.leer(data / "pendientes.json", None), [])
                self.assertEqual(barre(14, 31)["resumen"], 0)


if __name__ == "__main__":
    unittest.main()
