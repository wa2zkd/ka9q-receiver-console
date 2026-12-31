import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from decoders import DecoderStream, decoder_programs, freedv_edges, freedv_event
from spectrum import LIFETIME, OUTPUT_SSRC, status_fields


class DecoderTests(unittest.TestCase):
    def setUp(self):
        self.config = {"tune": "/usr/local/bin/tune", "radio": "rd.example", "audio_group": "239.255.0.17"}

    def test_hfdl_uses_the_same_iq_format_and_frequency_as_ka9q_web(self):
        decoder = DecoderStream(self.config, "hfdl", "/usr/local/bin/dumphfdl", 8912125, None)
        self.assertEqual(decoder.process_args(), [
            "/usr/local/bin/dumphfdl", "--iq-file", "-", "--sample-format", "CS16", "--sample-rate", "12000",
            "--read-buffer-size", "9600", "--centerfreq", "8912.125", "8912.125",
        ])
        self.assertEqual((decoder.mode, decoder.rate, decoder.channels), ("iq", 12000, 2))

    def test_freedv_tunes_a_private_usb_channel_with_its_own_edges(self):
        decoder = DecoderStream(self.config, "freedv", "/bin/true", 14236000, (800, 2200))
        reply = ("Frequency 14236000.000 Hz\nPreset usb\nSample rate 8000 Hz\n"
                 "Channels 1\nEncoding s16be\nDestination socket: 239.255.0.17:5004\n")
        with patch("decoders.subprocess.run", return_value=subprocess.CompletedProcess([], 0, reply)) as run:
            decoder.tune()
            args = run.call_args.args[0]
        self.assertEqual(args[args.index("--ssrc") + 1], str(decoder.ssrc))
        self.assertEqual(args[args.index("--mode") + 1], "usb")
        self.assertIn("--low=800", args)
        self.assertIn("--high=2200", args)

    def test_decoder_reports_validate_edges_and_decode_speech(self):
        self.assertEqual(freedv_edges("800", "2200"), (800, 2200))
        for low, high in (("-1", "2200"), ("2200", "800"), ("800", "4001"), ("800.5", "2200")):
            with self.subTest(low=low, high=high), self.assertRaises(ValueError):
                freedv_edges(low, high)
        self.assertEqual(freedv_event("S 1 4.23 -2.10"), {"type": "signal", "sync": True, "snr": 4.23, "offset": -2.1})
        self.assertEqual(freedv_event("A ffff0080"), {"type": "audio", "pcm": "//8AgA=="})
        with self.assertRaises(ValueError):
            freedv_event("S 1 nan 0")

    def test_release_lease_targets_only_the_decoder_ssrc(self):
        decoder = DecoderStream(self.config, "hfdl", "/bin/true", 8912000, None)
        with patch("socket.socket") as sender:
            decoder.lease(sender, "239.255.0.10", 1)
            packet, destination = sender.sendto.call_args.args
        self.assertEqual(destination, ("239.255.0.10", 5006))
        fields = status_fields(b"\0" + packet[1:])
        self.assertEqual(int.from_bytes(fields[OUTPUT_SSRC], "big"), decoder.ssrc)
        self.assertEqual(fields[LIFETIME], b"\x01")

    def test_reuses_ka9q_web_hfdl_path_unless_overridden(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / "ka9q-web-status.conf"
            settings.write_text('STATUS=example.local\nKA9Q_HFDL_DECODER="/usr/local/lib/ka9q web/dumphfdl"\n')
            with patch("decoders.KA9Q_WEB_SETTINGS", settings), patch.dict("os.environ", clear=True):
                self.assertEqual(decoder_programs({})["hfdl"], "/usr/local/lib/ka9q web/dumphfdl")
                self.assertEqual(decoder_programs({"hfdl_decoder": "/custom/dumphfdl"})["hfdl"], "/custom/dumphfdl")
                self.assertIsNone(decoder_programs({"hfdl_decoder": None})["hfdl"])
                settings.write_text("KA9Q_HFDL_DECODER=\n")
                self.assertEqual(decoder_programs({})["hfdl"], "")
