import ipaddress
import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from console import FOBOS_BANDS, ConsoleServer, Receiver
from spectrum import (DEMOD_TYPE, FIRST_LO_FREQUENCY, IDLE_DEMOD, INPUT_SAMPRATE, LIFETIME,
                      OUTPUT_SAMPRATE, command, floating, integer, status_fields)
from wan_access import WanProxy


class FobosPresetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        self.primary = Receiver({"radio": "hf.local", "radiod_config": None}, path / "primary.json", demo=True)
        self.fobos = Receiver(
            {"radio": "fobos.local", "radiod_config": None, "modes": ["wfm"],
             "frequency_limits_hz": [90_000_000, 106_000_000],
             "fobos_presets": {"Lower FM": 98_000_000, "Upper FM": 100_000_000}},
            path / "fobos.json", demo=True,
        )

    def test_retune_validates_the_rf_rate_and_preserves_channel_settings(self):
        self.fobos.tune(0, 90_100_000, "wfm")
        self.fobos.tune(1, 95_500_000, "wfm")
        with patch.object(self.fobos, "demo", False), patch.object(
            self.fobos.spectrum, "frontend_status",
            side_effect=[(98_000_001, 20_000_000, -9_400_000, 9_400_000),
                         (100_000_002, 20_000_000, -9_400_000, 9_400_000)],
        ) as frontend:
            result = self.fobos.set_fobos_preset("Upper FM")
        self.assertEqual([call.args for call in frontend.call_args_list], [(), (100_000_000,)])
        self.assertEqual(result["fobosFrontend"]["sampleRate"], 20_000_000)
        self.assertEqual(result["frequencyLimitsHz"], (92_000_000, 108_000_000))
        self.assertFalse(result["channels"][0]["active"])
        self.assertEqual(result["channels"][0]["hz"], 90_100_000)
        self.assertTrue(result["channels"][1]["active"])
        self.assertFalse(self.primary.status()["fobosFrontend"])
        self.assertEqual(self.fobos.tune(2, 107_900_000, "wfm")["hz"], 107_900_000)
        with self.assertRaises(ValueError):
            self.fobos.tune(0, 90_100_000, "wfm")

    def test_refuses_to_send_a_retune_at_a_different_hardware_rate(self):
        with patch.object(self.fobos, "demo", False), patch.object(
            self.fobos.spectrum, "frontend_status", return_value=(98_000_000, 16_000_000, -7_520_000, 7_520_000)
        ) as frontend:
            with self.assertRaisesRegex(RuntimeError, "20 MS/s"):
                self.fobos.set_fobos_preset("Upper FM")
        frontend.assert_called_once_with()

    def test_rf_command_only_changes_the_center_using_a_leased_idle_channel(self):
        packet = command(1234, 42, lifetime=100, center_hz=100_000_000)
        fields = status_fields(b"\0" + packet[1:])
        self.assertEqual(integer(fields, DEMOD_TYPE), IDLE_DEMOD)
        self.assertEqual(integer(fields, LIFETIME), 100)
        self.assertEqual(floating(fields, FIRST_LO_FREQUENCY, "!d"), 100_000_000)
        self.assertNotIn(INPUT_SAMPRATE, fields)
        self.assertNotIn(OUTPUT_SAMPRATE, fields)

    def test_band_bank_keeps_full_band_coverage_with_20_msps(self):
        config = {"radio": "fobos.local", "radiod_config": None, "modes": ["am", "nfm", "wfm"],
                  "frequency_limits_hz": [92_000_000, 108_000_000], "fobos_band_tuner": True}
        radio = Receiver(config, self.fobos.state_file, demo=True)
        self.assertEqual(len(radio.status()["channels"]), 6)
        self.assertEqual(radio.monitor_channel_count(), 0)
        self.assertTrue(radio.status()["fobosFrontend"]["connected"])
        with patch.object(radio, "demo", False):
            self.assertFalse(radio.status()["fobosFrontend"]["connected"])
        for name, (center, low, high, mode) in FOBOS_BANDS.items():
            with self.subTest(band=name):
                state = radio.set_fobos_preset(name)
                self.assertEqual(state["frequencyLimitsHz"], (round(low * 1e6), round(high * 1e6)))
                self.assertEqual(state["fobosFrontend"]["centerHz"], round(center * 1e6))
                self.assertEqual(state["fobosFrontend"]["sampleRate"], 20_000_000)
                self.assertEqual(state["fobosFrontend"]["bands"][name], mode)
        radio.set_fobos_preset("Air 118–134")
        for index in range(6):
            self.assertTrue(radio.tune(index, 121_500_000 + index * 25_000, "am")["active"])
        radio.release(1)
        self.assertEqual([row["active"] for row in radio.status()["channels"]],
                         [True, False, True, True, True, True])
        new_state = radio.set_fobos_preset("NWS 162.400–162.550")
        self.assertFalse(any(row["active"] for row in new_state["channels"]))
        self.assertEqual(new_state["channels"][5]["hz"], 121_625_000)
        with self.assertRaises(ValueError):
            radio.frequency_hz("121500")
        self.assertTrue(radio.tune(0, 162_550_000, "nfm")["active"])

    def test_same_origin_wan_proxy_can_apply_presets(self):
        public = "www.example.net:8443"
        proxy_ip = ipaddress.IPv4Address("127.0.0.2")
        networks = (ipaddress.IPv4Network("127.0.0.0/8"),)
        proxy = WanProxy(proxy_ip, (public,), networks)
        with ConsoleServer(("127.0.0.1", 0), self.primary, [], threading.BoundedSemaphore(4),
                           secondary=self.fobos, lan_access_networks=networks, wan_proxy=proxy) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                path = "/secondary/api/fobos-preset"
                headers = {"Host": public, "Origin": f"https://{public}", "Content-Type": "application/json"}
                body = json.dumps({"preset": "Upper FM"})

                def post(peer, origin):
                    client = HTTPConnection("127.0.0.1", server.server_port, timeout=4, source_address=(peer, 0))
                    try:
                        client.request("POST", path, body, dict(headers, Origin=origin))
                        response = client.getresponse()
                        return response.status, json.loads(response.read())
                    finally:
                        client.close()

                self.assertEqual(post("127.0.0.1", f"https://{public}")[0], 403)
                self.assertEqual(post(str(proxy_ip), "https://elsewhere.example")[0], 403)
                status, result = post(str(proxy_ip), f"https://{public}")
                self.assertEqual(status, 200)
                self.assertEqual(result["fobosFrontend"]["selected"], "Upper FM")
            finally:
                server.shutdown()
                thread.join(2)
