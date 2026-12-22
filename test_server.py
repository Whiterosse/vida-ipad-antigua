# -*- coding: utf-8 -*-
"""Pruebas del vigilante del TV. No usan la red ni un TV real:  python -m unittest"""
import contextlib
import io
import unittest
from unittest import mock

import server

MAC = "aa:bb:cc:dd:ee:0f"
ARP_WINDOWS = """
Interfaz: 192.168.1.10 --- 0x9
  Direcci\ufffdn de Internet          Direcci\ufffdn f\ufffdsica      Tipo
  192.168.1.20          aa-bb-cc-dd-ee-0f     din\ufffdmico
  192.168.1.30          11-22-33-44-55-66     din\ufffdmico
"""
ARP_MAC = "? (192.168.1.20) at aa:bb:cc:dd:ee:f on en0 ifscope [ethernet]"


class Base(unittest.TestCase):
    def setUp(self):
        for p in (
            mock.patch.dict(server.CONFIG, {"tv": "192.168.1.5:5555", "tv_mac": MAC}),
            mock.patch.object(server, "_ultima_busqueda", float("-inf")),
            mock.patch.object(server, "_ultima_hora", float("-inf")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            p.__enter__()
            self.addCleanup(p.__exit__, None, None, None)

    def parchar(self, nombre, **kw):
        p = mock.patch.object(server, nombre, **kw)
        self.addCleanup(p.stop)
        return p.start()


class Arp(unittest.TestCase):
    def test_windows_y_macos(self):
        esperado = server.normalizar_mac(MAC)
        self.assertEqual(server.leer_arp(ARP_WINDOWS)["192.168.1.20"], esperado)
        self.assertEqual(server.leer_arp(ARP_MAC)["192.168.1.20"], esperado)  # macOS omite ceros


class Buscar(Base):
    def test_elige_por_mac_y_no_el_primer_adb(self):
        self.parchar("ip_local", return_value="192.168.1.10")
        self.parchar("_puerto_abierto", side_effect=lambda ip, p: ip in ("192.168.1.15", "192.168.1.20"))
        self.parchar("tabla_arp", return_value={"192.168.1.15": "112233445566", "192.168.1.20": "aabbccddee0f"})
        self.assertEqual(server.buscar_tv(), "192.168.1.20:5555")

    def test_sin_mac_no_escanea(self):
        server.CONFIG["tv_mac"] = ""
        sondeo = self.parchar("_puerto_abierto")
        self.assertIsNone(server.buscar_tv())
        sondeo.assert_not_called()


class Revisar(Base):
    def setUp(self):
        super().setUp()
        self.arp = self.parchar("tabla_arp", return_value={})
        self.conectar = self.parchar("conectar_tv", return_value=True)
        self.buscar = self.parchar("buscar_tv", return_value="192.168.1.20:5555")
        self.hora = self.parchar("corregir_hora")

    def test_si_contesta_no_busca(self):
        self.assertTrue(server.revisar_tv())
        self.buscar.assert_not_called()

    def test_cambio_de_ip(self):
        self.conectar.side_effect = [False, True]
        self.assertTrue(server.revisar_tv())
        self.assertEqual(server.CONFIG["tv"], "192.168.1.20:5555")

    def test_ip_reasignada_no_se_conecta_al_otro_aparato(self):
        self.arp.return_value = {"192.168.1.5": "112233445566"}
        self.buscar.return_value = None
        self.assertFalse(server.revisar_tv())
        self.conectar.assert_not_called()

    def test_no_escanea_sin_parar_con_el_tv_apagado(self):
        self.conectar.return_value = False
        self.buscar.return_value = None
        server.revisar_tv()
        server.revisar_tv()
        self.assertEqual(self.buscar.call_count, 1)


class Hora(Base):
    def respuestas(self, hora, auto="1"):
        return self.parchar("_shell_tv", side_effect=lambda o: {
            "date +%s": hora, "settings get global auto_time": auto}.get(o, ""))

    def ordenes_put(self, shell):
        return [c.args[0] for c in shell.call_args_list if " put " in c.args[0]]

    def test_1970_se_corrige_una_vez_y_termina_en_automatica(self):
        shell = self.respuestas("486564")
        self.assertTrue(server.corregir_hora())
        self.assertFalse(server.corregir_hora())  # respeta la espera
        self.assertEqual(len(self.ordenes_put(shell)), 1)
        self.assertTrue(self.ordenes_put(shell)[0].endswith("auto_time 1"))

    def test_no_toca_hora_correcta_manual_ni_tv_mudo(self):
        for hora, auto in (("1797957441", "1"), ("486564", "0"), (None, "1")):
            with self.subTest(hora=hora, auto=auto):
                shell = self.respuestas(hora, auto)
                self.assertFalse(server.corregir_hora())
                self.assertEqual(self.ordenes_put(shell), [])


if __name__ == "__main__":
    unittest.main()
