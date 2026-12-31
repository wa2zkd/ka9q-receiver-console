import struct
import unittest

from spectrum import (
    BASEBAND_POWER, BIN_BYTE_DATA, BIN_COUNT, BIN_HZ, BIN_TOTAL, COMMAND_TAG, DEMOD_TYPE, HIGH_EDGE,
    LOW_EDGE, NOISE_DENSITY, OUTPUT_SAMPRATE, OUTPUT_SSRC, PRESET, RADIO_FREQUENCY, RESOLUTION_BW,
    SHIFT_FREQUENCY, SPECTRUM_BASE, SPECTRUM_STEP, command, meter_status, passband, spectrum_bins,
    spectrum_bin_hz, status_fields,
)


def status(*entries):
    packet = bytearray([0])
    for field, value in entries:
        size = len(value)
        header = bytes([size]) if size < 128 else b"\x82" + size.to_bytes(2, "big")
        packet.extend(bytes([field]) + header + value)
    return bytes(packet) + b"\0"


class SpectrumTests(unittest.TestCase):
    def test_decodes_a_complete_spectrum2_reply(self):
        packet = status(
            (DEMOD_TYPE, b"\x04"), (RADIO_FREQUENCY, struct.pack("!d", 8912000)),
            (RESOLUTION_BW, struct.pack("!f", BIN_HZ)), (BIN_COUNT, BIN_TOTAL.to_bytes(2, "big")),
            (SPECTRUM_BASE, struct.pack("!f", -160)), (SPECTRUM_STEP, struct.pack("!f", 0.5)),
            (BIN_BYTE_DATA, bytes([30, 70]) * (BIN_TOTAL // 2)),
        )
        fields = status_fields(packet)
        self.assertEqual(spectrum_bins(fields, 8912000), [-145, -125] * (BIN_TOTAL // 2))
        self.assertIsNone(spectrum_bins(fields, 8912100))
        self.assertEqual(status_fields(packet[:-80]), {})

    def test_passband_uses_confirmed_radiod_edges_and_shift(self):
        fields = status_fields(status(
            (DEMOD_TYPE, b"\0"), (PRESET, b"cwl"), (RADIO_FREQUENCY, struct.pack("!d", 8912000)),
            (LOW_EDGE, struct.pack("!f", -400)), (HIGH_EDGE, struct.pack("!f", 150)),
            (SHIFT_FREQUENCY, struct.pack("!d", -650)), (OUTPUT_SAMPRATE, b"\x2e\xe0"),
        ))
        self.assertEqual(passband(fields, 8912000, "cwl"),
                         {"lowHz": -400, "highHz": 150, "shiftHz": -650, "sampleRate": 12000})
        self.assertIsNone(passband(fields, 8912000, "usb"))
        fields.pop(SHIFT_FREQUENCY)
        self.assertIsNone(passband(fields, 8912000, "cwl"))

    def test_meter_uses_power_and_integrates_noise_over_confirmed_passband(self):
        fields = status_fields(status(
            (BASEBAND_POWER, struct.pack("!f", -85)),
            (NOISE_DENSITY, struct.pack("!f", -150)),
        ))
        band = {"lowHz": 200, "highHz": 1200}
        self.assertEqual(meter_status(fields, band), {"powerDbm": -85, "noiseDbm": -120})
        self.assertIsNone(meter_status(fields, None))
        fields.pop(NOISE_DENSITY)
        self.assertEqual(meter_status(fields, band), {"powerDbm": -85, "noiseDbm": None})
        fields[BASEBAND_POWER] = struct.pack("!f", float("-inf"))
        self.assertIsNone(meter_status(fields, band))

    def test_audio_poll_has_no_tuning_or_lifetime_fields(self):
        packet = command(123, 456)
        fields = status_fields(b"\0" + packet[1:])
        self.assertEqual(set(fields), {OUTPUT_SSRC, COMMAND_TAG})

    def test_nfm_passband_and_wider_spectrum(self):
        center = 8912000
        bin_hz = spectrum_bin_hz("nfm")
        self.assertEqual(bin_hz * BIN_TOTAL, 20000)
        poll = status_fields(b"\0" + command(123, 456, center, bin_hz)[1:])
        self.assertEqual(struct.unpack("!f", poll[RESOLUTION_BW]), (bin_hz,))
        fields = status_fields(status(
            (DEMOD_TYPE, b"\x01"), (PRESET, b"nfm"), (RADIO_FREQUENCY, struct.pack("!d", center)),
            (LOW_EDGE, struct.pack("!f", -6250)), (HIGH_EDGE, struct.pack("!f", 6250)),
            (OUTPUT_SAMPRATE, struct.pack("!H", 24000)),
        ))
        self.assertEqual(passband(fields, center, "nfm"),
                         {"lowHz": -6250, "highHz": 6250, "shiftHz": 0, "sampleRate": 24000})


if __name__ == "__main__":
    unittest.main()
