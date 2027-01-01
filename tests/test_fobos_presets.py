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

    def test_retune_accepts_50_msps_and_respects_reported_filter_edges(self):
        with patch.object(self.fobos, "demo", False), patch.object(
            self.fobos.spectrum, "frontend_status",
            side_effect=[(98_000_000, 50_000_000, -23_500_000, 23_500_000),
                         (100_000_000, 50_000_000, -23_500_000, 18_500_000)],
        ) as frontend:
            result = self.fobos.set_fobos_preset("Upper FM")
        self.assertEqual([call.args for call in frontend.call_args_list], [(), (100_000_000,)])
        self.assertEqual(result["fobosFrontend"]["sampleRate"], 50_000_000)
        self.assertEqual(result["frequencyLimitsHz"], (80_000_000, 118_250_000))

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

    def test_50_msps_full_fm_and_uhf_air_bands(self):
        config = {"radio": "fobos.local", "modes": ["am", "nfm", "wfm"], "fobos_band_tuner": True,
                  "frequency_limits_hz": [92_000_000, 108_000_000]}
        radio = Receiver(config, self.fobos.state_file, demo=True)
        bands_at_20 = radio.status()["fobosFrontend"]["presets"]
        self.assertIn("FM 88–104", bands_at_20)
        self.assertIn("FM 92–108", bands_at_20)
        for unavailable in ("FM 88–108", "UHF Air 243–283"):
            self.assertNotIn(unavailable, bands_at_20)
            with self.assertRaises(ValueError):
                radio.set_fobos_preset(unavailable)

        for center in (96_000_000, 100_000_000):
            radio.fobos_frontend = (center, 50_000_000, -23_500_000, 23_500_000)
            state = radio.status()
            self.assertEqual(state["fobosFrontend"]["selected"], "FM 88–108")
            self.assertEqual(state["frequencyLimitsHz"], (88_000_000, 108_000_000))
            fm_bands = [name for name in state["fobosFrontend"]["presets"] if name.startswith("FM ")]
            self.assertEqual(fm_bands, ["FM 88–108"])

        state = radio.set_fobos_preset("FM 88–108")
        self.assertEqual(state["fobosFrontend"]["centerHz"], 98_000_000)
        self.assertEqual(state["fobosFrontend"]["fixedMode"], "wfm")
        self.assertEqual(state["fobosFrontend"]["frequencyStepHz"], 100_000)
        for index, hz in enumerate((88_000_000, 88_100_000, 96_500_000, 100_300_000, 107_900_000, 108_000_000)):
            self.assertTrue(radio.tune(index, hz, "wfm")["active"])
        self.assertTrue(all(row["active"] for row in radio.status()["channels"]))
        with self.assertRaisesRegex(ValueError, "100 kHz"):
            radio.tune(0, 88_050_000, "wfm")

        state = radio.set_fobos_preset("UHF Air 243–283")
        self.assertEqual(state["fobosFrontend"]["centerHz"], 263_000_000)
        self.assertEqual(state["frequencyLimitsHz"], (243_000_000, 283_000_000))
        self.assertEqual(state["fobosFrontend"]["fixedMode"], "am")
        self.assertEqual(state["fobosFrontend"]["frequencyStepHz"], 25_000)
        for index, hz in enumerate((243_000_000, 257_800_000, 255_400_000, 282_800_000)):
            self.assertEqual(radio.tune(index, hz, "am")["hz"], hz)
        with self.assertRaisesRegex(ValueError, "25 kHz"):
            radio.tune(0, 243_010_000, "am")
        with self.assertRaisesRegex(ValueError, "uses AM"):
            radio.tune(0, 243_000_000, "nfm")

    def test_fixed_band_modes_and_frequency_choices_are_enforced(self):
        config = {"radio": "fobos.local", "radiod_config": None, "modes": ["am", "nfm", "wfm"],
                  "frequency_limits_hz": [92_000_000, 108_000_000], "fobos_band_tuner": True}
        radio = Receiver(config, self.fobos.state_file, demo=True)
        cases = [
            ("Air 118–134", 121_525_000, "am", 25_000, "25 kHz"),
            ("Air 122–136.975", 136_975_000, "am", 25_000, "25 kHz"),
            ("FM 88–104", 88_100_000, "wfm", 100_000, "100 kHz"),
            ("FM 92–108", 107_900_000, "wfm", 100_000, "100 kHz"),
            ("NWS 162.400–162.550", 162_525_000, "nfm", None, "NOAA Weather Radio"),
        ]
        for band, hz, mode, step, rejection in cases:
            with self.subTest(band=band):
                frontend = radio.set_fobos_preset(band)["fobosFrontend"]
                self.assertEqual(frontend["fixedMode"], mode)
                self.assertEqual(frontend.get("frequencyStepHz"), step)
                invalid_hz = hz - 1
                if step is None:
                    self.assertEqual(frontend["frequencyChoicesHz"], tuple(range(162_400_000, 162_550_001, 25_000)))
                else:
                    self.assertNotIn("frequencyChoicesHz", frontend)
                before = radio.tune(0, hz, mode)
                with self.assertRaisesRegex(ValueError, rejection):
                    radio.tune(0, invalid_hz, mode)
                with self.assertRaisesRegex(ValueError, f"uses {mode.upper()}"):
                    radio.tune(0, hz, "nfm" if mode != "nfm" else "am")
                self.assertEqual(radio.bank[0], before)

        # Existing presets can contain values saved before a band's restrictions.
        radio.bank[1].update(hz=162_430_000, mode="am", active=True)
        old = radio.set_fobos_preset("NWS 162.400–162.550")["channels"][1]
        self.assertEqual((old["hz"], old["mode"], old["active"]), (162_430_000, "am", False))

        frontend = radio.set_fobos_preset("2 m 144–148")["fobosFrontend"]
        self.assertNotIn("fixedMode", frontend)
        self.assertNotIn("frequencyStepHz", frontend)
        self.assertEqual(radio.tune(0, 146_512_500, "am")["hz"], 146_512_500)

    def test_any_frequency_recenters_and_updates_the_shared_tuning_range(self):
        config = {"radio": "fobos.local", "modes": ["am", "nfm", "wfm"], "fobos_band_tuner": True,
                  "frequency_limits_hz": [92_000_000, 108_000_000]}
        radio = Receiver(config, self.fobos.state_file, demo=True)
        radio.fobos_frontend = (98_000_000, 50_000_000, -23_500_000, 23_500_000)
        state = radio.set_fobos_preset("Any frequency")
        frontend = state["fobosFrontend"]
        self.assertEqual(frontend["selected"], "Any frequency")
        self.assertEqual(frontend["frequencyEntryLimitsHz"], (30_000_000, 6_020_000_000))
        self.assertEqual(state["frequencyLimitsHz"], (78_000_000, 118_000_000))
        self.assertNotIn("fixedMode", frontend)
        self.assertNotIn("frequencyStepHz", frontend)
        radio.tune(0, 95_500_000, "wfm")
        radio.tune(1, 115_000_000, "am")
        self.assertEqual(radio.status()["fobosFrontend"]["centerHz"], 98_000_000)

        radio.tune(2, radio.frequency_hz("126000"), "am")
        state = radio.status()
        self.assertEqual(state["fobosFrontend"]["selected"], "Any frequency")
        self.assertEqual(state["fobosFrontend"]["centerHz"], 126_000_000)
        self.assertEqual(state["frequencyLimitsHz"], (106_000_000, 146_000_000))
        self.assertEqual([row["active"] for row in state["channels"][:3]], [False, True, True])
        self.assertEqual(state["channels"][0]["hz"], 95_500_000)
        with self.assertRaises(ValueError):
            radio.frequency_hz("6020000.001")
        with self.assertRaises(ValueError):
            radio.tune(0, 29_999_999, "am")
        self.assertEqual(radio.status()["fobosFrontend"]["centerHz"], 126_000_000)

        for frequency, center, bounds in (
            (6_020_000_000, 6_000_000_000, (5_980_000_000, 6_020_000_000)),
            (30_000_000, 50_000_000, (30_000_000, 70_000_000)),
        ):
            self.assertTrue(radio.tune(0, frequency, "nfm")["active"])
            self.assertEqual(radio.status()["fobosFrontend"]["centerHz"], center)
            self.assertEqual(radio.tuning_limits(), bounds)
        state = radio.set_fobos_preset("FM 88–108")
        self.assertEqual(state["fobosFrontend"]["selected"], "FM 88–108")
        self.assertEqual(state["frequencyLimitsHz"], (88_000_000, 108_000_000))
        self.assertNotIn("frequencyEntryLimitsHz", state["fobosFrontend"])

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
