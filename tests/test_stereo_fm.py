import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from console import STEREO_STATUS_TIMEOUT, Receiver, broadcast_pcm, mono_pcm
from spectrum import (DEMOD_TYPE, OUTPUT_CHANNELS, OUTPUT_ENCODING, OUTPUT_SAMPRATE, RADIO_FREQUENCY,
                      RTP_PT, S16BE, WFM_DEMOD, broadcast_pcm_format)


class StereoFmTests(unittest.TestCase):
    def test_broadcast_tuner_requests_stereo_and_accepts_mono_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            receiver = Receiver({"radio": "fobos.local", "radiod_config": None, "modes": ["wfm"],
                                 "tune": "tune", "audio_group": "239.255.0.18"},
                                Path(directory) / "bank.json", demo=True)
            receiver.demo = False
            receiver.open_native_fm_squelch = Mock()
            for channels in (1, 2):
                with self.subTest(channels=channels), patch("console.subprocess.run") as run:
                    run.return_value.stdout = ("Frequency 105900000.000 Hz\nPreset wfm\n"
                                              f"Sample rate 48000 Hz\nChannels {channels}\nEncoding s16be\n"
                                              "Destination socket: 239.255.0.18:5004\nSNR 20 dB\n")
                    self.assertEqual(receiver.command(0, 105_900_000, "wfm", apply=True), 20)
                    args = run.call_args.args[0]
                    self.assertEqual(args[args.index("--channels") + 1], "2")
                    self.assertEqual(args[args.index("--encoding") + 1], "s16be")

    def test_stereo_and_mono_rtp_remain_frame_aligned(self):
        stereo = broadcast_pcm(2, struct.pack(">hhhh", 123, -456, -789, 1024))
        self.assertEqual(stereo, struct.pack("<hhhh", 123, -456, -789, 1024))
        self.assertEqual(mono_pcm(stereo), struct.pack("<hh", -167, 117))
        self.assertEqual(broadcast_pcm(1, struct.pack(">hh", 123, -456)),
                         struct.pack("<hhhh", 123, 123, -456, -456))
        self.assertIsNone(broadcast_pcm(2, b"\x00\x01"))

    def test_format_uses_the_payload_type_advertised_by_radiod(self):
        fields = {RADIO_FREQUENCY: struct.pack("!d", 96_500_000), DEMOD_TYPE: bytes([WFM_DEMOD]),
                  OUTPUT_SAMPRATE: struct.pack("!I", 48000), OUTPUT_ENCODING: bytes([S16BE]),
                  OUTPUT_CHANNELS: b"\x02", RTP_PT: bytes([77])}
        self.assertEqual(broadcast_pcm_format(fields, 96_500_000), (77, 2))
        self.assertIsNone(broadcast_pcm_format(fields, 96_700_000))
        fields.update({RTP_PT: bytes([78]), OUTPUT_CHANNELS: b"\x01"})
        self.assertEqual(broadcast_pcm_format(fields, 96_500_000), (78, 1))

    def test_stereo_status_tracks_radiod_packets_without_browser_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            receiver = Receiver({"radio": "fobos.local", "radiod_config": None, "modes": ["wfm"],
                                 "frequency_limits_hz": [88_000_000, 108_000_000]},
                                Path(directory) / "bank.json", demo=True)
            receiver.tune(0, 105_900_000, "wfm")

            def receive(payload_type):
                header = struct.pack("!BBHII", 0x80, payload_type, 1, 0, receiver.ssrc_base)
                receiver.sock = Mock()
                receiver.sock.recvfrom.side_effect = [(header + b"\x00\x01\x00\x02", ("127.0.0.1", 5004)), OSError]
                receiver.receive()

            def detected():
                return receiver.status()["channels"][0]["stereo"]

            self.assertFalse(detected())
            receive(77)
            index, hz, payload_type, formats = receiver.pcm_requests.get_nowait()
            self.assertEqual((index, hz, payload_type), (0, 105_900_000, 77))
            self.assertFalse(detected())
            formats.update({77: 2, 78: 1})
            receive(77)
            self.assertTrue(detected())
            with patch("console.time.monotonic", return_value=time.monotonic() + STEREO_STATUS_TIMEOUT):
                self.assertFalse(detected())
            receive(78)
            self.assertFalse(detected())
            receive(77)
            receiver.tune(0, 106_300_000, "wfm")
            self.assertFalse(detected())
