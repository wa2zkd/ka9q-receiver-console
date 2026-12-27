import json
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from console import Receiver, SLOTS, agc_options, load_agc
from spectrum import (
    AGC_ENABLE, AGC_HANGTIME, COMMAND_TAG, DEMOD_TYPE, GAIN, HEADROOM, OUTPUT_SSRC,
    agc_status, command, status_fields,
)


class AgcTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / "channel-bank.json"
        self.receiver = Receiver({"radio": "radio.example", "radiod_config": None}, self.state, demo=True)
        self.receiver.demo = False
        self.receiver.spectrum = Mock()
        self.receiver.bank[0].update(active=True, updated=time.time())
        self.receiver.bank[1].update(active=True, updated=time.time())

    def test_manual_settings_persist_per_slot_and_preserve_levels_when_switching_to_preset(self):
        settings = {"profile": "manual", "enabled": False, "gain": 24.5, "headroom": -17.5,
                    "threshold": -12, "hang": 0.75, "recovery": 16.5}
        self.receiver.set_agc(0, 8912000, "usb", settings)
        self.receiver.set_agc(1, 11387000, "usb", {"profile": "fast"})
        self.receiver.release(0)
        saved = json.loads(self.state.read_text())
        restored = {}
        load_agc(restored, saved[0])
        self.assertEqual(restored["agc"], settings)
        self.assertEqual(saved[1]["agc"], {"profile": "fast", "enabled": True, "hang": 0.2, "recovery": 50})
        self.assertEqual(agc_options({"profile": "slow"}, settings),
                         {"profile": "slow", "enabled": True, "headroom": -17.5, "threshold": -12,
                          "hang": 1.5, "recovery": 6})

    def test_monitor_default_removes_saved_agc(self):
        self.receiver.monitor[0].update(hz=10000000, active=True, updated=time.time())
        self.receiver.set_agc(SLOTS, 10000000, "usb", {"profile": "med"})
        saved = json.loads(self.receiver.monitor_file.read_text())
        self.assertEqual(saved[0]["agc"]["profile"], "med")
        self.receiver.reset_monitor(SLOTS)
        self.assertNotIn("agc", json.loads(self.receiver.monitor_file.read_text())[0])

    def test_invalid_settings_and_wrong_tuning_are_rejected_before_contacting_radiod(self):
        for settings in (
            {"profile": "manual", "enabled": False}, {"profile": "manual", "enabled": True, "headroom": 1},
            {"profile": "manual", "enabled": True, "hang": float("nan")}, {"profile": "unknown"},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.receiver.set_agc(0, 8912000, "usb", settings)
        for hz, mode in ((8912000, "nfm"), (8913000, "usb")):
            with self.subTest(hz=hz, mode=mode), self.assertRaises(ValueError):
                self.receiver.set_agc(0, hz, mode, {"profile": "slow"})
        self.receiver.spectrum.set_agc.assert_not_called()

    def test_failed_write_preserves_saved_settings_for_radio_recovery(self):
        before = self.receiver.set_agc(0, 8912000, "usb", {"profile": "slow"})["agc"]
        self.receiver.spectrum.set_agc.side_effect = RuntimeError("No confirmation")
        with self.assertRaises(RuntimeError):
            self.receiver.set_agc(0, 8912000, "usb", {"profile": "fast"})
        self.assertEqual(self.receiver.bank[0]["agc"], before)
        self.assertIsNone(self.receiver.bank[0]["updated"])
        self.assertEqual(json.loads(self.state.read_text())[0]["agc"], before)

    def test_native_commands_target_only_the_slot_and_send_gain_only_when_agc_is_off(self):
        on = command(123, 456, agc={"enabled": True, "gain": 25, "hang": 1.5})
        fields = status_fields(b"\0" + on[1:])
        self.assertEqual(set(fields), {OUTPUT_SSRC, COMMAND_TAG, AGC_ENABLE, AGC_HANGTIME})
        off = command(123, 456, agc={"enabled": False, "gain": 24.5, "headroom": -17.5})
        fields = status_fields(b"\0" + off[1:])
        self.assertEqual(set(fields), {OUTPUT_SSRC, COMMAND_TAG, AGC_ENABLE, GAIN, HEADROOM})
        self.assertEqual(struct.unpack("!f", fields[GAIN]), (24.5,))
        self.assertEqual(agc_status({**fields, DEMOD_TYPE: b"\0"}),
                         {"enabled": False, "gain": 24.5, "headroom": -17.5})
