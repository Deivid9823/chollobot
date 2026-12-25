"""Vigía del disparador: el respaldo solo trabaja si el principal falla, y avisa una vez al día."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import vigia  # noqa: E402

AHORA = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def hace(**k) -> str:
    return (AHORA - timedelta(**k)).isoformat(timespec="seconds")


class TestVigia(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)

    def salud(self, *fechas):
        (self.data / "salud_fuentes.json").write_text(json.dumps({f"f{i}": {"last_ok": f} for i, f in enumerate(fechas)}))

    def test_el_respaldo_se_salta_si_hubo_barrido_hace_poco(self):
        self.salud(hace(minutes=25), hace(days=3))
        self.assertFalse(vigia.toca_barrido(self.data, AHORA))

    def test_el_respaldo_barre_si_el_principal_no_llega_o_no_hay_estado(self):
        self.assertTrue(vigia.toca_barrido(self.data, AHORA))
        self.salud(hace(minutes=50))
        self.assertTrue(vigia.toca_barrido(self.data, AHORA))
        self.salud("", None)
        self.assertTrue(vigia.toca_barrido(self.data, AHORA))

    def test_avisa_a_las_tres_horas_y_solo_una_vez_al_dia(self):
        self.assertIsNone(vigia.aviso(self.data, hace(hours=2), AHORA))
        texto = vigia.aviso(self.data, hace(hours=5), AHORA)
        self.assertIn("5 h", texto)
        self.assertIn("renovar_token.bat", texto)
        vigia.apuntar_aviso(self.data, AHORA)
        self.assertIsNone(vigia.aviso(self.data, hace(hours=6), AHORA + timedelta(hours=1)))
        self.assertIsNotNone(vigia.aviso(self.data, hace(hours=5), AHORA + timedelta(hours=25)))

    def test_sin_dato_del_disparador_no_avisa(self):
        self.assertIsNone(vigia.aviso(self.data, "", AHORA))


if __name__ == "__main__":
    unittest.main()
