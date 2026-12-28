import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from console import Receiver, SLOTS, load_sample_rate


class SampleRateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "channel-bank.json"
        self.receiver = Receiver({"radio": "radio.example", "radiod_config": None}, self.state, demo=True)
        self.receiver.demo = False
        self.receiver.command = Mock(return_value=18)
        self.receiver.bank[0].update(active=True, updated=time.time())

    def test_manual_rate_is_confirmed_and_saved_per_slot(self):
        row = self.receiver.set_sample_rate(0, 8912000, "usb", 48000)
        self.receiver.command.assert_called_once_with(0, 8912000, "usb", apply=False, sample_rate=48000)
        self.assertEqual(row["sampleRate"], 48000)
        saved = json.loads(self.state.read_text())
        restored = {"mode": "usb"}
        load_sample_rate(restored, saved[0])
        self.assertEqual(restored["sampleRate"], 48000)
        self.assertNotIn("sampleRate", saved[1])

        self.receiver.command.side_effect = RuntimeError("No confirmation")
        with self.assertRaises(RuntimeError):
            self.receiver.set_sample_rate(0, 8912000, "usb", None)
        self.assertEqual(self.receiver.bank[0]["sampleRate"], 48000)
        self.assertIsNone(self.receiver.bank[0]["updated"])
        self.assertEqual(json.loads(self.state.read_text()), saved)

    def test_default_and_nfm_limits(self):
        self.receiver.set_sample_rate(0, 8912000, "usb", 12000)
        row = self.receiver.tune(0, 8912000, "nfm")
        self.assertNotIn("sampleRate", row)
        self.receiver.command.reset_mock()
        for rate in (12000, "24000", 24000.0, True, 96000):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                self.receiver.set_sample_rate(0, 8912000, "nfm", rate)
        self.receiver.command.assert_not_called()
        self.receiver.set_sample_rate(0, 8912000, "nfm", 48000)
        row = self.receiver.set_sample_rate(0, 8912000, "nfm", None)
        self.receiver.command.assert_called_with(0, 8912000, "nfm", apply=False, sample_rate=24000)
        self.assertNotIn("sampleRate", row)

    def test_monitor_rate_is_independent_and_cleared_on_reset(self):
        self.receiver.monitor[0].update(hz=10000000, active=True, updated=time.time())
        self.receiver.set_sample_rate(SLOTS, 10000000, "usb", 24000)
        self.assertEqual(self.receiver.monitor_tuning(0), (10000000, "usb", 24000))
        saved = json.loads(self.receiver.monitor_file.read_text())
        self.assertEqual(saved[0]["sampleRate"], 24000)
        self.assertNotIn("sampleRate", self.receiver.bank[0])
        self.receiver.reset_monitor(SLOTS)
        self.assertNotIn("sampleRate", json.loads(self.receiver.monitor_file.read_text())[0])

    def test_standby_rate_can_be_saved_before_tuning(self):
        row = self.receiver.set_sample_rate(5, None, "usb", 48000)
        self.assertFalse(row["active"])
        self.assertEqual(row["sampleRate"], 48000)
        self.receiver.command.assert_not_called()
        self.assertEqual(json.loads(self.state.read_text())[5]["sampleRate"], 48000)
        self.assertEqual(self.receiver.tune(5, 8912000, "usb")["sampleRate"], 48000)
