import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from console import Receiver


class PassbandTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.receiver = Receiver({"radio": "radio.example", "radiod_config": None},
                                 Path(directory.name) / "channel-bank.json", demo=True)
        self.receiver.demo = False
        self.receiver.bank[0].update(active=True, updated=time.time())
        self.receiver.spectrum = Mock()
        self.receiver.spectrum.snapshot.return_value = {"passband": {"lowHz": 50.0, "highHz": 3000.0}}
        self.receiver.command = Mock(return_value=12)

    def test_keeps_original_edges_across_changes_and_restores_them(self):
        set_band = self.receiver.set_passband
        first = set_band(0, 8912000, "usb", [-700, 2800])
        self.assertEqual(first["passbandOverride"], (-700, 2800))
        second = set_band(0, 8912000, "usb", [-5000, 5000])
        self.assertEqual(second["passbandOverride"], (-5000, 5000))
        self.assertEqual(second["sidebandOriginal"], (50.0, 3000.0))
        original = set_band(0, 8912000, "usb", None)
        self.assertNotIn("passbandOverride", original)
        self.assertNotIn("sidebandOriginal", original)
        self.receiver.spectrum.snapshot.assert_called_once()
        self.receiver.command.assert_called_with(0, 8912000, "usb", apply=False, edges=(50.0, 3000.0))

    def test_rejects_wrong_tuning_and_invalid_offsets_before_radio_commands(self):
        for edges in ([800, 10], [-5001, 5000], [9, 9], [False, 20], ["-50", 50]):
            with self.subTest(edges=edges), self.assertRaises(ValueError):
                self.receiver.set_passband(0, 8912000, "usb", edges)
        with self.assertRaises(ValueError):
            self.receiver.set_passband(0, 8912000, "lsb", [-2800, 100])
        with self.assertRaises(ValueError):
            self.receiver.set_passband(1, 11387000, "usb", [100, 2800])
        self.receiver.command.assert_not_called()
        self.receiver.spectrum.snapshot.assert_not_called()

    def test_nfm_edges_can_use_the_wider_spectrum(self):
        self.receiver.bank[0]["mode"] = "nfm"
        self.receiver.spectrum.snapshot.return_value = {"passband": {"lowHz": -6250.0, "highHz": 6250.0}}
        result = self.receiver.set_passband(0, 8912000, "nfm", [-6150, 6500])
        self.assertEqual(result["passbandOverride"], (-6150, 6500))
        self.receiver.command.assert_called_with(0, 8912000, "nfm", apply=False, edges=(-6150, 6500))

    def test_failed_change_leaves_the_confirmed_edges_in_state(self):
        applied = self.receiver.set_passband(0, 8912000, "usb", [100, 2600])
        self.receiver.command.side_effect = RuntimeError("Radiod did not confirm the requested passband.")
        with self.assertRaises(RuntimeError):
            self.receiver.set_passband(0, 8912000, "usb", None)
        self.assertEqual(self.receiver.bank[0], applied)
