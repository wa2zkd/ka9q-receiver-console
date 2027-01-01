"""On-demand KA9Q spectrum snapshots and confirmed receiver passbands."""

import ipaddress
import math
import queue
import secrets
import socket
import struct
import threading
import time

# KA9Q command/status protocol (docs/ka9q-api.md and src/status.h).
STATUS_PORT = 5006
COMMAND_TAG, BIN_BYTE_DATA, SPECTRUM_BASE = 1, 9, 11
OUTPUT_SSRC, OUTPUT_SAMPRATE, RADIO_FREQUENCY = 18, 20, 33
INPUT_SAMPRATE, FIRST_LO_FREQUENCY, FE_LOW_EDGE, FE_HIGH_EDGE = 10, 34, 100, 101
SHIFT_FREQUENCY, LOW_EDGE, HIGH_EDGE, DEMOD_TYPE = 36, 39, 40, 48
BASEBAND_POWER, NOISE_DENSITY = 46, 47
OUTPUT_CHANNELS, RTP_PT, OUTPUT_ENCODING = 49, 105, 107
AGC_ENABLE, HEADROOM, AGC_HANGTIME, AGC_RECOVERY_RATE, AGC_THRESHOLD, GAIN = 62, 63, 64, 65, 67, 68
PRESET, RESOLUTION_BW, BIN_COUNT, BIN_DATA = 85, 93, 94, 96
SPECTRUM_STEP, LIFETIME = 115, 117
LINEAR_DEMOD, FM_DEMOD, WFM_DEMOD, SPECT_DEMOD, SPECT2_DEMOD = 0, 1, 2, 3, 4
IDLE_DEMOD = 5
S16BE = 2  # KA9Q's enum encoding in src/rtp.h
BIN_HZ = 25
BIN_TOTAL = 400
SPECTRUM_LEASE = 100  # About two seconds at the normal 20 ms radio block size.
RESPONSE_TIMEOUT = 0.85
AUDIO_POLL_INTERVAL = 0.18
LINKED_STATUS_INTERVAL = 4
AGC_FIELDS = {"gain": GAIN, "headroom": HEADROOM, "threshold": AGC_THRESHOLD,
              "hang": AGC_HANGTIME, "recovery": AGC_RECOVERY_RATE}


def status_fields(packet):
    """Read a complete status datagram, including variable-length TLV headers."""
    if not packet or packet[0] != 0:
        return {}
    fields = {}
    index = 1
    while index < len(packet):
        field = packet[index]
        index += 1
        if field == 0:
            return fields
        if index == len(packet):
            break
        size = packet[index]
        index += 1
        if size >= 128:
            size_bytes = size & 127
            if not 1 <= size_bytes <= 4 or index + size_bytes > len(packet):
                break
            size = int.from_bytes(packet[index:index + size_bytes], "big")
            index += size_bytes
        if index + size > len(packet):
            break
        fields[field] = packet[index:index + size]
        index += size
    return {}


def integer(fields, field):
    value = fields.get(field)
    return int.from_bytes(value, "big") if value is not None and len(value) <= 8 else None


def floating(fields, field, fmt="!f"):
    value = fields.get(field)
    size = struct.calcsize(fmt)
    if value is None or len(value) > size:
        return None
    result, = struct.unpack(fmt, value.rjust(size, b"\0"))
    return result if math.isfinite(result) else None


def spectrum_bin_hz(mode):
    return {"nfm": 2 * BIN_HZ, "wfm": 1000}.get(mode, BIN_HZ)


def command(ssrc, tag, frequency=None, bin_hz=BIN_HZ, agc=None, lifetime=None, center_hz=None):
    packet = bytearray([1])

    def add(field, value):
        packet.extend((field, len(value)))
        packet.extend(value)

    add(OUTPUT_SSRC, struct.pack("!I", ssrc))
    add(COMMAND_TAG, struct.pack("!I", tag))
    if center_hz is not None:
        # SSRC 0 is read-only. An idle, leased channel processes the command without producing audio.
        add(DEMOD_TYPE, bytes([IDLE_DEMOD]))
        add(RADIO_FREQUENCY, struct.pack("!d", 0))
        add(FIRST_LO_FREQUENCY, struct.pack("!d", center_hz))
    if frequency is not None:
        add(DEMOD_TYPE, bytes([SPECT2_DEMOD]))
        add(RADIO_FREQUENCY, struct.pack("!d", frequency))
        add(BIN_COUNT, struct.pack("!H", BIN_TOTAL))
        add(RESOLUTION_BW, struct.pack("!f", bin_hz))
        if lifetime is None:
            lifetime = SPECTRUM_LEASE
    if lifetime is not None:
        add(LIFETIME, struct.pack("!H", lifetime).lstrip(b"\0"))
    if agc is not None:
        add(AGC_ENABLE, bytes([agc["enabled"]]))
        for name, field in AGC_FIELDS.items():
            if name in agc and (name != "gain" or not agc["enabled"]):
                add(field, struct.pack("!f", agc[name]))
    packet.append(0)
    return packet


def spectrum_bins(fields, frequency, bin_hz=BIN_HZ):
    if (floating(fields, RADIO_FREQUENCY, "!d") != frequency
            or floating(fields, RESOLUTION_BW) != bin_hz
            or integer(fields, BIN_COUNT) != BIN_TOTAL):
        return None
    demod = integer(fields, DEMOD_TYPE)
    if demod == SPECT2_DEMOD:
        base, step = floating(fields, SPECTRUM_BASE), floating(fields, SPECTRUM_STEP)
        bins = fields.get(BIN_BYTE_DATA, b"")
        if base is not None and step is not None and step > 0 and len(bins) == BIN_TOTAL:
            return [round(base + step * value, 2) for value in bins]
    elif demod == SPECT_DEMOD:
        data = fields.get(BIN_DATA, b"")
        if len(data) == 4 * BIN_TOTAL:
            # Legacy float powers arrive in DC-first order.
            values = struct.unpack(f"!{BIN_TOTAL}f", data)
            half = BIN_TOTAL // 2
            return [round(10 * math.log10(value), 2) if math.isfinite(value) and value > 0 else -150
                    for value in values[half:] + values[:half]]
    return None


def passband(fields, frequency, mode, linked=False):
    preset = fields.get(PRESET, b"").lower()
    demod = {"nfm": FM_DEMOD, "wfm": WFM_DEMOD}.get(mode, LINEAR_DEMOD)
    if (floating(fields, RADIO_FREQUENCY, "!d") != frequency or integer(fields, DEMOD_TYPE) != demod
            or (preset != mode.encode("ascii") and (preset or not linked))):
        return None
    low = floating(fields, LOW_EDGE)
    high = floating(fields, HIGH_EDGE)
    shift = floating(fields, SHIFT_FREQUENCY, "!d")
    rate = integer(fields, OUTPUT_SAMPRATE)
    if low is None or high is None or low >= high or not rate:
        return None
    if shift is None and mode in {"cwu", "cwl"}:
        return None
    return {"lowHz": low, "highHz": high, "shiftHz": shift or 0, "sampleRate": rate}


def broadcast_pcm_format(fields, frequency):
    if (floating(fields, RADIO_FREQUENCY, "!d") != frequency or integer(fields, DEMOD_TYPE) != WFM_DEMOD
            or integer(fields, OUTPUT_SAMPRATE) != 48000 or integer(fields, OUTPUT_ENCODING) != S16BE):
        return None
    payload_type = integer(fields, RTP_PT)
    channels = integer(fields, OUTPUT_CHANNELS)
    if payload_type is not None and 0 <= payload_type <= 127 and channels in (1, 2):
        return payload_type, channels
    return None


def meter_status(fields, band):
    """Match ka9q-web's meter inputs using radiod's dB and dB/Hz status."""
    power = floating(fields, BASEBAND_POWER)
    if not band or power is None:
        return None
    density = floating(fields, NOISE_DENSITY)
    bandwidth = band["highHz"] - band["lowHz"]
    return {"powerDbm": power,
            "noiseDbm": None if density is None else density + 10 * math.log10(bandwidth)}


def agc_status(fields):
    enabled = integer(fields, AGC_ENABLE)
    if integer(fields, DEMOD_TYPE) != LINEAR_DEMOD or enabled not in (0, 1):
        return None
    settings = {"enabled": bool(enabled)}
    for name, field in AGC_FIELDS.items():
        value = floating(fields, field)
        if value is not None:
            settings[name] = value
    return settings


class RadioSpectrum:
    """Bound concurrent snapshots and reuse a small number of leased spectrum SSRCs."""

    def __init__(self, radio, max_views=4):
        self.radio = radio
        self.lock = threading.Lock()
        self.last_discovery = -math.inf
        self.linked_status = {}
        self.slots = queue.Queue(max_views)
        base = 2_000_000_000 + 4 * secrets.randbelow(50_000_000)
        for index in range(max_views):
            self.slots.put_nowait(base + index)

    def frontend_status(self, center_hz=None):
        """Read the RF front end, optionally sending one center-frequency command."""
        address = socket.gethostbyname(self.radio)
        if not ipaddress.IPv4Address(address).is_multicast:
            raise RuntimeError("RF presets need an IPv4 radiod status group.")
        group = (address, STATUS_PORT)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as status, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            status.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            status.bind(group)
            status.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                              socket.inet_aton(address) + socket.inet_aton("0.0.0.0"))
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            if center_hz is not None:
                ssrc = 1_900_000_000 + secrets.randbelow(50_000_000)
                sender.sendto(command(ssrc, secrets.randbits(32), lifetime=100, center_hz=center_hz), group)
            poll = command(0, 0)
            deadline = time.monotonic() + (2 if center_hz is not None else RESPONSE_TIMEOUT)
            while (remaining := deadline - time.monotonic()) > 0:
                sender.sendto(poll, group)
                retry = time.monotonic() + min(remaining, AUDIO_POLL_INTERVAL)
                while (remaining := retry - time.monotonic()) > 0:
                    status.settimeout(remaining)
                    try:
                        fields = status_fields(status.recv(4096))
                    except socket.timeout:
                        break
                    if integer(fields, OUTPUT_SSRC) != 0:
                        continue
                    center = floating(fields, FIRST_LO_FREQUENCY, "!d")
                    rate = integer(fields, INPUT_SAMPRATE)
                    low, high = floating(fields, FE_LOW_EDGE), floating(fields, FE_HIGH_EDGE)
                    if center is None or not rate or low is None or high is None or low >= high:
                        continue
                    if center_hz is None or abs(center - center_hz) <= 1500:
                        return center, rate, low, high
        raise RuntimeError("Radiod did not confirm the RF front end." if center_hz is None
                           else "Radiod did not confirm the requested center frequency.")

    def snapshot(self, frequency, mode, audio_ssrc, linked=False, include_spectrum=True):
        try:
            spectrum_ssrc = self.slots.get_nowait()
        except queue.Empty:
            raise RuntimeError("Spectrum is busy. Waiting for a free view.") from None
        try:
            return self.poll(frequency, mode, audio_ssrc, spectrum_ssrc if include_spectrum else None, linked)
        finally:
            self.slots.put_nowait(spectrum_ssrc)

    def broadcast_audio_format(self, frequency, audio_ssrc):
        return self.poll(frequency, "wfm", audio_ssrc, None, False).get("pcmFormat")

    def set_agc(self, frequency, mode, audio_ssrc, settings):
        try:
            actual = self.poll(frequency, mode, audio_ssrc, None, False, agc=settings)["agc"]
        except OSError:
            raise RuntimeError("Could not connect to radiod to set AGC.") from None
        if not actual or actual["enabled"] != settings["enabled"]:
            raise RuntimeError("Radiod did not confirm the requested AGC state.")
        # radiod reports hang, threshold, and recovery only while AGC is enabled.
        fields = ("headroom", "threshold", "hang", "recovery") if actual["enabled"] else ("headroom", "gain")
        for field in fields:
            if field in settings and (field not in actual or abs(actual[field] - settings[field]) > 0.05):
                raise RuntimeError(f"Radiod did not confirm the requested AGC {field}.")

    def poll(self, frequency, mode, audio_ssrc, spectrum_ssrc, linked, agc=None):
        address = socket.gethostbyname(self.radio)
        if not ipaddress.IPv4Address(address).is_multicast:
            raise RuntimeError("Spectrum needs an IPv4 radiod status group.")
        group = (address, STATUS_PORT)
        spectrum_tag = secrets.randbits(32)
        audio_tag = secrets.randbits(32)
        powers = band = confirmed_agc = meter = pcm_format = None
        bin_hz = spectrum_bin_hz(mode)
        include_spectrum = spectrum_ssrc is not None
        discover = False
        if linked and audio_ssrc is not None:
            now = time.monotonic()
            with self.lock:
                if now - self.last_discovery >= LINKED_STATUS_INTERVAL:
                    self.linked_status.clear()
                    self.last_discovery = now
                    discover = True
                cached = self.linked_status.get(audio_ssrc, {})
                band = passband(cached, frequency, mode, linked=True)
                meter = meter_status(cached, band)
        if not include_spectrum and linked and not discover:
            return {"centerHz": frequency, "mode": mode, "passband": band, "agc": None, "meter": meter}
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as status, \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            status.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            status.bind(group)
            status.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                              socket.inet_aton(address) + socket.inet_aton("0.0.0.0"))
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            spectrum_command = None
            if include_spectrum:
                spectrum_command = command(spectrum_ssrc, spectrum_tag, frequency, bin_hz)
                sender.sendto(spectrum_command, group)
            # Poll known manual/override tuners directly. A direct poll for a
            # missing linked SSRC can instantiate it, so discover linked channels instead.
            audio_poll = None if linked else command(audio_ssrc, audio_tag, agc=agc)
            next_audio_poll = 0
            if discover:
                sender.sendto(command(0xffffffff, audio_tag), group)
            retries = 2
            needs_band = audio_ssrc is not None
            deadline = time.monotonic() + RESPONSE_TIMEOUT
            while (include_spectrum and powers is None) or (needs_band and band is None) or discover:
                now = time.monotonic()
                if now >= deadline:
                    break
                wake = deadline
                if audio_poll is not None and band is None:
                    # radiod drops a poll if a tuning or squelch command is queued for the same channel.
                    if now >= next_audio_poll:
                        sender.sendto(audio_poll, group)
                        next_audio_poll = now + AUDIO_POLL_INTERVAL
                    wake = min(wake, next_audio_poll)
                status.settimeout(wake - now)
                try:
                    packet = status.recv(4096)
                except socket.timeout:
                    continue
                fields = status_fields(packet)
                ssrc, tag = integer(fields, OUTPUT_SSRC), integer(fields, COMMAND_TAG)
                if spectrum_command and ssrc == spectrum_ssrc and tag == spectrum_tag:
                    powers = spectrum_bins(fields, frequency, bin_hz) or powers
                    # The first reply after starting the pseudo-demodulator can have no bins.
                    if powers is None and retries:
                        retries -= 1
                        sender.sendto(spectrum_command, group)
                elif not linked and ssrc == audio_ssrc and tag == audio_tag:
                    if mode == "wfm":
                        pcm_format = broadcast_pcm_format(fields, frequency)
                    matched_band = passband(fields, frequency, mode)
                    if matched_band:
                        band = matched_band
                        confirmed_agc = agc_status(fields)
                        meter = meter_status(fields, band)
                elif linked and ssrc and integer(fields, DEMOD_TYPE) in (LINEAR_DEMOD, FM_DEMOD, WFM_DEMOD):
                    if discover:
                        with self.lock:
                            self.linked_status[ssrc] = fields
                    if ssrc == audio_ssrc:
                        matched_band = passband(fields, frequency, mode, linked=True)
                        if matched_band:
                            band = matched_band
                            meter = meter_status(fields, band)
        if include_spectrum and powers is None:
            raise RuntimeError("Waiting for live spectrum from the radio.")
        result = {"centerHz": frequency, "mode": mode, "binHz": bin_hz, "powers": powers,
                  "passband": band, "agc": confirmed_agc, "meter": meter}
        if pcm_format is not None:
            result["pcmFormat"] = pcm_format
        return result
