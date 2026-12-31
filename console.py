#!/usr/bin/env python3
"""Receive-only KA9Q channel bank and LAN audio multiplexer."""

import argparse
import array
import csv
import ipaddress
import io
import json
import math
import os
import queue
import re
import secrets
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack, closing, suppress
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from decoders import DecoderStream, FREEDV_EDGES, decoder_available, decoder_programs, freedv_edges
from groups import read_groups
from spectrum import BIN_TOTAL, RadioSpectrum, spectrum_bin_hz

WEB = Path(__file__).resolve().parent / "web"
MODES = {"usb": 12000, "lsb": 12000, "am": 12000, "sam": 12000,
         "cwu": 12000, "cwl": 12000, "nfm": 24000, "wfm": 48000}
SAMPLE_RATES = (12000, 24000, 48000)
DEFAULT_MODES = tuple(mode for mode in MODES if mode != "wfm")
AGC_MODES = set(DEFAULT_MODES) - {"nfm"}
HF_LIMITS = (100_000, 30_000_000)
AGC_SPEEDS = {"slow": (1.5, 6), "med": (1.1, 20), "fast": (0.2, 50)}
AGC_LIMITS = {"gain": (-120, 120), "headroom": (-120, 0), "threshold": (-120, 0),
              "hang": (0, 60), "recovery": (0, 120)}
STARTERS = (8912, 11387, 13276, 17919, 21931)
SLOTS = 16
MONITOR_GROUP = "radio:MONITOR"
LIFETIME = 1200
HEADER = struct.Struct("!BHH")
GROUP_HEADER = struct.Struct("!IHH")
WIDE_SIDEBANDS = (-5000, 5000)
CSV_AGC_FIELDS = {"agc_gain_db": "gain", "agc_headroom_dbfs": "headroom", "agc_threshold_db": "threshold",
                  "agc_hang_seconds": "hang", "agc_recovery_db_per_second": "recovery"}
CSV_COLUMNS = ("channel", "frequency_khz", "mode", "agc_profile", "agc_enabled", *CSV_AGC_FIELDS,
               "passband_low_hz", "passband_high_hz")
MAX_CHANNEL_CSV_BYTES = 64 * 1024


def write_state(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        try:
            json.dump(data, temp)
            temp.close()
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def frequency_hz(value, limits=HF_LIMITS):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,7}(?:\.\d{1,3})?", value):
        raise ValueError("Enter the frequency in kHz, with up to three decimal places.")
    try:
        result = int(Decimal(value) * 1000)
    except InvalidOperation:
        raise ValueError("Enter a valid frequency in kHz.") from None
    if not limits[0] <= result <= limits[1]:
        low, high = (f"{edge / 1000:,.3f}".rstrip("0").rstrip(".") for edge in limits)
        raise ValueError(f"Choose a frequency from {low} to {high} kHz.")
    return result


def agc_options(data, previous=None):
    if not isinstance(data, dict) or not isinstance(data.get("profile"), str):
        raise ValueError("Choose an AGC profile.")
    profile = data["profile"]
    settings = {key: value for key, value in (previous or {}).items() if key in AGC_LIMITS and key != "gain"}
    if profile in AGC_SPEEDS:
        hang, recovery = AGC_SPEEDS[profile]
        settings.update(enabled=True, hang=hang, recovery=recovery)
        fields = ("headroom", "threshold")
    elif profile == "manual" and type(data.get("enabled")) is bool:
        enabled = data["enabled"]
        settings["enabled"] = enabled
        fields = ("headroom", "threshold", "hang", "recovery") if enabled else tuple(AGC_LIMITS)
        if not enabled and "gain" not in data:
            raise ValueError("Enter a gain when AGC is off.")
    else:
        raise ValueError("Choose SLOW, MED, FAST, or manual AGC with On or Off.")
    for field in fields:
        if field in data:
            value = data[field]
            low, high = AGC_LIMITS[field]
            if type(value) not in (int, float) or not low <= value <= high:
                label = {"hang": "hang time", "recovery": "recovery rate"}.get(field, field)
                raise ValueError(f"Enter an AGC {label} from {low} to {high}.")
            settings[field] = value
    return dict(settings, profile=profile)


def load_agc(slot, saved):
    if "agc" in saved:
        with suppress(ValueError):
            slot["agc"] = agc_options(saved["agc"])


def load_sample_rate(slot, saved):
    rate = saved.get("sampleRate")
    if type(rate) is int and rate in SAMPLE_RATES and rate >= MODES[slot["mode"]]:
        slot["sampleRate"] = rate


def passband_edges(mode, edges):
    if mode == "wfm":
        raise ValueError("Passband tuning is unavailable in wide FM.")
    limit = BIN_TOTAL * spectrum_bin_hz(mode) // 2
    if (not isinstance(edges, (list, tuple)) or len(edges) != 2
            or any(type(edge) is not int for edge in edges)
            or not -limit <= edges[0] < edges[1] <= limit):
        raise ValueError(f"Choose two ordered passband edges from −{limit} to +{limit} Hz.")
    return tuple(edges)


def load_passband(slot, saved):
    if "passbandOverride" in saved:
        with suppress(ValueError):
            slot["passbandOverride"] = passband_edges(slot["mode"], saved["passbandOverride"])


def encode_channels_csv(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for row in rows:
        hz, mode = row["hz"], row["mode"]
        if hz is None:
            continue
        fields = {"channel": row["id"], "frequency_khz": f"{Decimal(hz) / 1000:f}", "mode": mode}
        if mode in AGC_MODES and (agc := row.get("agc")):
            fields.update(agc_profile=agc["profile"], agc_enabled="true" if agc["enabled"] else "false")
            fields.update({column: agc[key] for column, key in CSV_AGC_FIELDS.items() if key in agc})
        if "passbandOverride" in row:
            fields["passband_low_hz"], fields["passband_high_hz"] = row["passbandOverride"]
        writer.writerow(fields)
    return output.getvalue()


def read_channels_csv(text, limits=HF_LIMITS, modes=DEFAULT_MODES):
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    channels = {}
    try:
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not {"channel", "frequency_khz", "mode"} <= set(headers):
            raise ValueError("CSV needs unique channel, frequency_khz, and mode columns.")
        if set(headers) - set(CSV_COLUMNS):
            raise ValueError("Use the column names from Export CSV.")
        for row in reader:
            try:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("The number of values must match the CSV header.")
                fields = {column: row.get(column, "").strip() for column in CSV_COLUMNS}
                if not any(fields.values()):
                    continue
                channel = int(fields["channel"])
                if not 1 <= channel <= SLOTS or channel in channels:
                    raise ValueError(f"Use unique channel numbers from 1 through {SLOTS}.")
                mode = fields["mode"].lower().replace("-", "")
                if mode not in modes:
                    raise ValueError("Select a supported receive mode.")
                settings = {"hz": frequency_hz(fields["frequency_khz"], limits), "mode": mode}
                profile, enabled = fields["agc_profile"].lower(), fields["agc_enabled"].lower()
                values = {key: float(fields[column]) for column, key in CSV_AGC_FIELDS.items() if fields[column]}
                if profile or enabled or values:
                    if mode not in AGC_MODES:
                        raise ValueError("AGC settings are unavailable in FM modes.")
                    if enabled and enabled not in ("true", "false", "on", "off", "1", "0"):
                        raise ValueError("AGC enabled must be true or false.")
                    active = enabled in ("true", "on", "1")
                    agc = agc_options(dict(values, profile=profile, **({"enabled": active} if enabled else {})))
                    if (enabled and agc["enabled"] != active
                            or any(agc.get(key) != value for key, value in values.items())):
                        raise ValueError("The AGC values do not match the selected profile.")
                    settings["agc"] = agc
                low, high = fields["passband_low_hz"], fields["passband_high_hz"]
                if low or high:
                    if not low or not high:
                        raise ValueError("Enter both passband edges or leave both blank.")
                    settings["passbandOverride"] = passband_edges(mode, (int(low), int(high)))
                channels[channel] = settings
            except ValueError as exc:
                raise ValueError(f"CSV line {reader.line_num}: {exc}") from None
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV near line {reader.line_num}: {exc}") from None
    if not channels:
        raise ValueError("The CSV has no channels to import.")
    return channels


def rtp_pcm(packet):
    """Return SSRC, sequence number, and PCM from an RTP version 2 packet."""
    if len(packet) < 12 or packet[0] >> 6 != 2:
        return None
    offset = 12 + 4 * (packet[0] & 15)
    if packet[0] & 16:
        if len(packet) < offset + 4:
            return None
        offset += 4 + 4 * int.from_bytes(packet[offset + 2:offset + 4], "big")
    end = len(packet)
    if packet[0] & 32:
        if not packet[-1]:
            return None
        end -= packet[-1]
    if not 0 < end - offset <= 4096 or (end - offset) % 2:
        return None
    return int.from_bytes(packet[8:12], "big"), int.from_bytes(packet[2:4], "big"), packet[offset:end]


class Receiver:
    def __init__(self, config, state_file, demo=False):
        self.config = config
        limits = config.get("frequency_limits_hz", HF_LIMITS)
        if (not isinstance(limits, (list, tuple)) or len(limits) != 2
                or any(type(edge) is not int for edge in limits) or not 5_000 <= limits[0] < limits[1] <= 2_000_000_000):
            raise ValueError("frequency_limits_hz must contain increasing minimum and maximum frequencies.")
        self.frequency_limits = tuple(limits)
        modes = config.get("modes", DEFAULT_MODES)
        if (not isinstance(modes, (list, tuple)) or not modes
                or any(not isinstance(mode, str) or mode not in MODES for mode in modes)
                or len(set(modes)) != len(modes)):
            raise ValueError("modes must list unique receive modes supported by the console.")
        self.modes = tuple(modes)
        initial_mode = self.modes[0]
        initial_hz = config.get("default_frequency_hz")
        if initial_hz is not None and not self.accepts_frequency(initial_hz):
            raise ValueError("default_frequency_hz must be inside this receiver's frequency range.")
        read_only_groups = config.get("read_only_groups", [])
        if not isinstance(read_only_groups, list) or any(
            not isinstance(source, str) or not re.fullmatch(r"(?:radio|extra):.+", source)
            for source in read_only_groups
        ):
            raise ValueError("read_only_groups must be a list of radio: or extra: group IDs.")
        self.read_only_groups = frozenset(read_only_groups)
        self.monitor_lan = None
        lan = config.get("monitor_lan")
        if lan is not None:
            if not isinstance(lan, dict) or not isinstance(lan.get("interface"), str) or "/" not in lan["interface"]:
                raise ValueError("monitor_lan.interface must be a private IPv4 address with its LAN prefix.")
            interface = ipaddress.IPv4Interface(lan["interface"])
            if interface.ip.is_unspecified or not interface.network.is_private:
                raise ValueError("monitor_lan.interface must be a private IPv4 address with its LAN prefix.")
            port = lan.get("port")
            if type(port) is not int or not 1 <= port <= 65535 or port == config.get("port"):
                raise ValueError("monitor_lan.port must be a different TCP port from the main console.")
            self.monitor_lan = (interface, port)
        self.state_file = state_file
        self.monitor_file = state_file.with_name(state_file.stem + ".monitor.json")
        self.names_file = state_file.with_name(state_file.stem + ".names.json")
        self.demo = demo
        self.done = threading.Event()
        self.lock = threading.RLock()
        self.slot_locks = [threading.Lock() for _ in range(2 * SLOTS)]
        self.clients = set()
        self.monitor_clients = set()
        self.decoder_programs = decoder_programs(config)
        self.decoder_slots = threading.BoundedSemaphore(4)
        self.ssrc_base = 1_500_000_000 + 32 * secrets.randbelow(10_000_000)
        self.spectrum = RadioSpectrum(config["radio"])
        self.groups = read_groups(config)
        self.next_group_scan = time.monotonic() + 3
        self.last_command = [0.0] * (2 * SLOTS)
        starters = [hz * 1000 for hz in STARTERS if self.accepts_frequency(hz * 1000)]
        if initial_hz is not None:
            starters = [initial_hz]
        self.bank = [{"id": i + 1, "hz": starters[i] if i < len(starters) else None,
                      "mode": initial_mode, "active": False, "snr": None, "updated": None}
                     for i in range(SLOTS)]
        self.monitor = [dict(row, hz=None) for row in self.bank]
        self.tuners = self.bank + self.monitor
        self.hidden_presets = []
        self.names = {}
        if self.names_file.is_file() and not demo:
            try:
                saved_names = json.loads(self.names_file.read_text())
                if not isinstance(saved_names, dict) or not all(isinstance(rows, dict) for rows in saved_names.values()):
                    raise ValueError("Expected names grouped by source.")
                self.names = saved_names
            except (OSError, ValueError) as exc:
                print(f"Could not read channel names: {exc}", flush=True)
        if state_file.is_file() and not demo:
            saved = json.loads(state_file.read_text())
            self.hidden_presets = saved[SLOTS:]
            for slot, row in zip(self.bank, saved):
                hz, mode = row.get("hz"), row.get("mode")
                if hz is None or self.accepts_frequency(hz):
                    slot["hz"] = hz
                if mode in self.modes:
                    slot["mode"] = mode
                load_agc(slot, row)
                load_sample_rate(slot, row)
                load_passband(slot, row)
        if self.monitor_file.is_file() and not demo:
            for slot, saved in zip(self.monitor, json.loads(self.monitor_file.read_text())):
                hz, mode = saved.get("hz"), saved.get("mode")
                if self.accepts_frequency(hz) and mode in self.modes:
                    slot.update(hz=hz, mode=mode, active=True)
                    load_agc(slot, saved)
                    load_sample_rate(slot, saved)
                    load_passband(slot, saved)
        if not demo:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.sock.bind((config["audio_group"], 5004))
                self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                     socket.inet_aton(config["audio_group"]) + socket.inet_aton("127.0.0.1"))
                self.sock.settimeout(0.4)
            except OSError:
                self.sock.close()
                raise
            threading.Thread(target=self.receive, daemon=True).start()
            threading.Thread(target=self.renew, daemon=True).start()

    def accepts_frequency(self, hz):
        return type(hz) is int and self.frequency_limits[0] <= hz <= self.frequency_limits[1]

    def frequency_hz(self, value):
        return frequency_hz(value, self.frequency_limits)

    def group_is_read_only(self, source, lan_monitor=False):
        return source in self.read_only_groups or (
            source == MONITOR_GROUP and self.monitor_lan is not None and not lan_monitor
        )

    def status(self, lan_monitor=False):
        with self.lock:
            if time.monotonic() >= self.next_group_scan:
                self.groups = read_groups(self.config)
                self.next_group_scan = time.monotonic() + 3
            groups = [dict(group, readOnly=self.group_is_read_only(group["id"], lan_monitor)) for group in self.groups]
            return {"demo": self.demo, "radio": self.config["radio"], "modes": self.modes,
                    "receiverName": self.config.get("receiver_name", self.config["radio"]),
                    "frequencyLimitsHz": self.frequency_limits, "sampleRates": SAMPLE_RATES,
                    "modeRates": {mode: MODES[mode] for mode in self.modes},
                    "decoders": {name: decoder_available(path) for name, path in self.decoder_programs.items()},
                    "channels": [dict(row) for row in self.bank], "groups": groups,
                    "monitor": [dict(row) for row in self.monitor], "names": self.names, "lanMonitor": lan_monitor}

    def save(self, monitor=False):
        if self.demo:
            return
        path = self.monitor_file if monitor else self.state_file
        rows = self.monitor if monitor else self.bank
        presets = []
        for row in rows:
            preset = {"hz": row["hz"], "mode": row["mode"]}
            if "agc" in row:
                preset["agc"] = row["agc"]
            if "sampleRate" in row:
                preset["sampleRate"] = row["sampleRate"]
            if "passbandOverride" in row:
                preset["passbandOverride"] = row["passbandOverride"]
            presets.append(preset)
        if not monitor:
            presets.extend(self.hidden_presets)
        write_state(path, presets)

    def export_channels_csv(self, source):
        with self.lock:
            if not source:
                rows = self.bank
            elif source == MONITOR_GROUP:
                rows = self.monitor[:self.monitor_channel_count()]
            else:
                raise ValueError("Choose Manual tuners or MONITOR to export channels.")
            return encode_channels_csv(rows)

    def import_channels_csv(self, source, text, lan_monitor=False):
        if self.group_is_read_only(source, lan_monitor) or source not in ("", MONITOR_GROUP):
            raise PermissionError("This channel group is read-only.")
        channels = read_channels_csv(text, self.frequency_limits, self.modes)
        monitor = source == MONITOR_GROUP
        start = SLOTS if monitor else 0
        indices = [start + number - 1 for number in sorted(channels)]
        with ExitStack() as stack:
            for index in indices:
                stack.enter_context(self.slot_locks[index])
            with self.lock:
                if monitor and max(channels) > self.monitor_channel_count():
                    raise ValueError("The CSV contains a slot that is unavailable in MONITOR.")
                previous = [dict(self.tuners[index]) for index in indices]
                for index in indices:
                    row = self.tuners[index]
                    row.pop("agc", None)
                    row.pop("sidebandOriginal", None)
                    row.pop("passbandOverride", None)
                    row.update(channels[index - start + 1], active=monitor or row["active"], snr=None, updated=None)
                    if row.get("sampleRate", MODES[row["mode"]]) < MODES[row["mode"]]:
                        row.pop("sampleRate")
                try:
                    self.save(monitor=monitor)
                except OSError:
                    for index, snapshot in zip(indices, previous):
                        self.tuners[index].clear()
                        self.tuners[index].update(snapshot)
                    raise
                for index in indices:
                    self.last_command[index] = 0.0
                return {"imported": sorted(channels), "rows": [dict(row) for row in (self.monitor if monitor else self.bank)]}

    def rename_channel(self, source, channel, name):
        if not isinstance(source, str) or type(channel) is not int or not isinstance(name, str):
            raise ValueError("Expected a channel name and source.")
        name = name.strip()
        if len(name) > 10 or (name and not name.isprintable()):
            raise ValueError("Use up to 10 printable characters for the channel name.")

        with self.lock:
            count = len(self.bank)
            if source:
                group = next((item for item in self.groups if item["id"] == source), None)
                count = len(group["streams"]) if group else 0
            if not 1 <= channel <= count:
                raise ValueError("This channel is unavailable in the selected source.")
            key = str(channel)
            names = self.names.copy()
            rows = names.get(source, {}).copy()
            if name:
                rows[key] = name
            else:
                rows.pop(key, None)
            if rows:
                names[source] = rows
            else:
                names.pop(source, None)
            if not self.demo:
                write_state(self.names_file, names)
            self.names = names
        return {"name": name}

    def command(self, index, hz, mode, apply, edges=None, sample_rate=None):
        self.last_command[index] = time.monotonic()
        if self.demo:
            return None
        options = [self.config["tune"], "--radio", self.config["radio"], "--locale", "C",
                   "--ssrc", str(self.ssrc_base + index)]
        rate = sample_rate or max(MODES[mode], self.tuners[index].get("sampleRate", 0))
        if apply:
            options.extend(["--frequency", f"{hz // 1000}k{hz % 1000:03}", "--mode", mode,
                            "--destination", self.config["audio_group"], "--channels", "1",
                            "--encoding", "s16le", "--lifetime", str(LIFETIME)])
        if apply or sample_rate is not None:
            options.extend(("--samprate", str(rate)))
        if edges is not None:
            options.extend((f"--low={edges[0]}", f"--high={edges[1]}"))
        try:
            result = subprocess.run(options, capture_output=True, text=True, timeout=2.5, check=True)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("No tuning confirmation from radiod. Check the radio connection.") from None
        reply = result.stdout.replace(",", "")
        expected = [rf"^Frequency {hz}\.000 Hz$", rf"^Preset {mode}$", rf"^Sample rate {rate} Hz$",
                    "^Channels 1$", "^Encoding s16le$",
                    rf"^Destination socket: {re.escape(self.config['audio_group'])}:5004$"]
        if not all(re.search(pattern, reply, re.M) for pattern in expected):
            raise RuntimeError("Radiod did not confirm the requested frequency, mode, and PCM format.")
        if edges is not None:
            match = re.search(r"^Passband (-?\d+(?:\.\d+)?) Hz to (-?\d+(?:\.\d+)?) Hz", reply, re.M)
            if not match or any(abs(float(value) - edge) > 0.06 for value, edge in zip(match.groups(), edges)):
                raise RuntimeError("Radiod did not confirm the requested passband.")
        if apply and mode in {"nfm", "wfm"}:
            self.open_native_fm_squelch(index)
        if apply and mode in AGC_MODES and (settings := self.tuners[index].get("agc")):
            self.spectrum.set_agc(hz, mode, self.ssrc_base + index, settings)
        match = re.search(r"^SNR (\S+) dB$", reply, re.M)
        snr = float(match[1]) if match else math.nan
        return -99.0 if snr == -math.inf else snr if math.isfinite(snr) else None

    def open_native_fm_squelch(self, index):
        # Public KA9Q status.h TLVs: OUTPUT_SSRC=18, SQUELCH_OPEN=83,
        # SQUELCH_CLOSE=84. A finite -1000 dB converts to zero in radiod's
        # float power thresholds. The browser can then gate or monitor the PCM.
        ssrc = struct.pack("!I", self.ssrc_base + index)
        threshold = struct.pack("!f", -1000.0)
        packet = b"\x01" + bytes((18, 4)) + ssrc + bytes((83, 4)) + threshold + bytes((84, 4)) + threshold + b"\0"
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                sender.sendto(packet, (self.config["radio"], 5006))
        except OSError:
            raise RuntimeError("Could not open the native FM gate on this channel.") from None

    def tune(self, index, hz, mode):
        if mode not in self.modes or not self.accepts_frequency(hz):
            raise ValueError("Choose a frequency and mode supported by this receiver.")
        with self.slot_locks[index]:
            with self.lock:
                row = self.tuners[index]
                previous = dict(row)
                row.update(active=False, snr=None, updated=None)
                edges = row.get("passbandOverride") if row["mode"] == mode else None
                original = row.get("sidebandOriginal") if edges is not None else None
            try:
                snr, original = self.apply_tuning(index, hz, mode, edges, original)
                with self.lock:
                    row.update(hz=hz, mode=mode, active=True, snr=snr, updated=time.time())
                    if row.get("sampleRate", MODES[mode]) < MODES[mode]:
                        row.pop("sampleRate")
                    if edges is None:
                        row.pop("sidebandOriginal", None)
                        row.pop("passbandOverride", None)
                    elif original is not None:
                        row["sidebandOriginal"] = original
                    self.save(monitor=index >= SLOTS)
                    return dict(row)
            except (OSError, RuntimeError):
                with self.lock:
                    row.clear()
                    row.update(previous, snr=None, updated=None)
                    self.last_command[index] = 0.0
                raise

    def confirmed_passband(self, index, hz, mode):
        frame = self.spectrum.snapshot(hz, mode, self.ssrc_base + index, include_spectrum=False)
        band = frame["passband"]
        if not band:
            raise RuntimeError("The receiver has not confirmed this channel’s passband.")
        return band["lowHz"], band["highHz"]

    def apply_tuning(self, index, hz, mode, edges, original):
        if edges is None or original is not None or self.demo:
            return self.command(index, hz, mode, apply=True, edges=edges), original
        # Apply the mode first so Restore original can recover its real radiod edges.
        self.command(index, hz, mode, apply=True)
        original = self.confirmed_passband(index, hz, mode)
        return self.command(index, hz, mode, apply=False, edges=edges), original

    def set_passband(self, index, hz, mode, edges):
        if self.demo:
            raise ValueError("The live passband cannot be changed in demo mode.")
        if mode not in self.modes or mode == "wfm":
            raise ValueError("Passband tuning is unavailable in this receive mode.")
        if edges is not None:
            edges = passband_edges(mode, edges)
        with self.slot_locks[index]:
            with self.lock:
                row = self.tuners[index]
                if not row["active"] or (row["hz"], row["mode"]) != (hz, mode):
                    raise ValueError("Tune or save this channel first.")
                if not row["updated"] or time.time() - row["updated"] > 7:
                    raise RuntimeError("Waiting for the radio to confirm tuning.")
                original = row.get("sidebandOriginal")
                if edges == row.get("passbandOverride"):
                    return dict(row)
                previous = dict(row)
            if original is None:
                original = self.confirmed_passband(index, hz, mode)
            applied = original if edges is None else edges
            snr = self.command(index, hz, mode, apply=False, edges=applied)
            with self.lock:
                row.update(snr=snr, updated=time.time())
                if applied != original:
                    row.update(sidebandOriginal=original, passbandOverride=applied)
                else:
                    row.pop("sidebandOriginal", None)
                    row.pop("passbandOverride", None)
                try:
                    self.save(monitor=index >= SLOTS)
                except OSError:
                    row.clear()
                    row.update(previous, snr=None, updated=None)
                    self.last_command[index] = 0.0
                    raise
                return dict(row)

    def set_agc(self, index, hz, mode, options):
        if self.demo:
            raise ValueError("Live AGC is unavailable in demo mode.")
        if mode not in AGC_MODES:
            raise ValueError("AGC is available in AM, SAM, USB, LSB, CW-U, and CW-L.")
        with self.slot_locks[index]:
            with self.lock:
                row = self.tuners[index]
                if not row["active"] or (row["hz"], row["mode"]) != (hz, mode):
                    raise ValueError("Tune or save this channel first.")
                if not row["updated"] or time.time() - row["updated"] > 7:
                    raise RuntimeError("Waiting for the radio to confirm tuning.")
                previous = row.get("agc")
            settings = agc_options(options, previous)
            try:
                self.spectrum.set_agc(hz, mode, self.ssrc_base + index, settings)
                with self.lock:
                    row["agc"] = settings
                    try:
                        self.save(monitor=index >= SLOTS)
                    except OSError:
                        if previous is None:
                            row.pop("agc", None)
                        else:
                            row["agc"] = previous
                        raise
                    return dict(row)
            except (OSError, RuntimeError):
                # A timed-out command may have reached radiod. Reapply the last saved setup.
                with self.lock:
                    row.update(snr=None, updated=None)
                    self.last_command[index] = 0.0
                raise

    def set_sample_rate(self, index, hz, mode, rate):
        if self.demo:
            raise ValueError("Live sample rate changes are unavailable in demo mode.")
        with self.slot_locks[index]:
            with self.lock:
                row = self.tuners[index]
                if (row["hz"], row["mode"]) != (hz, mode):
                    raise ValueError("This channel’s tuning changed. Try selecting the sample rate again.")
                active = row["active"]
                if index >= SLOTS and not active:
                    raise ValueError("Tune & save this MONITOR channel first.")
                default = MODES[mode]
                if rate is not None and (type(rate) is not int or rate not in SAMPLE_RATES or rate < default):
                    choices = ", ".join(str(choice // 1000) for choice in SAMPLE_RATES if choice >= default)
                    raise ValueError(f"Choose Mode default or a sample rate in kHz from {choices}.")
                if active and (not row["updated"] or time.time() - row["updated"] > 7):
                    raise RuntimeError("Waiting for the radio to confirm tuning.")
                if rate == row.get("sampleRate"):
                    return dict(row)
                previous = dict(row)
                effective_rate = rate or default
                changing = active and effective_rate != row.get("sampleRate", default)
                if changing:
                    # Pause delivery while the demodulator switches PCM rates.
                    row.update(snr=None, updated=None)
            try:
                if changing:
                    snr = self.command(index, hz, mode, apply=False, sample_rate=effective_rate)
                with self.lock:
                    if rate is None:
                        row.pop("sampleRate", None)
                    else:
                        row["sampleRate"] = rate
                    if changing:
                        row.update(snr=snr, updated=time.time())
                    self.save(monitor=index >= SLOTS)
                    return dict(row)
            except (OSError, RuntimeError):
                with self.lock:
                    row.pop("sampleRate", None)
                    row.update(previous, snr=None, updated=None)
                    self.last_command[index] = 0.0
                raise

    def reset_monitor(self, index):
        with self.slot_locks[index], self.lock:
            row = self.tuners[index]
            previous = dict(row)
            row.update(hz=None, mode=self.modes[0], active=False, snr=None, updated=None)
            row.pop("agc", None)
            row.pop("sampleRate", None)
            row.pop("sidebandOriginal", None)
            row.pop("passbandOverride", None)
            try:
                self.save(monitor=True)
            except OSError:
                row.update(previous)
                raise
            return dict(row)

    def monitor_channel_count(self):
        group = next((item for item in self.groups if item["id"] == MONITOR_GROUP), None)
        return min(SLOTS, len(group["streams"])) if group else 0

    def monitor_slot(self, index):
        with self.lock:
            if index >= self.monitor_channel_count():
                raise ValueError("This MONITOR channel is unavailable.")
            return index + SLOTS

    def monitor_tuning(self, index):
        with self.lock:
            row = self.monitor[index]
            return row["hz"], row["mode"], row.get("sampleRate", MODES[row["mode"]])

    def spectrum_target(self, channel, source, for_decoder=False):
        """Resolve an existing audio slot. The browser cannot supply a radio command."""
        index = channel - 1
        with self.lock:
            if not source:
                if not 0 <= index < len(self.bank):
                    raise ValueError("This channel is unavailable.")
                row = self.bank[index]
                audio_ssrc, linked = self.ssrc_base + index, False
            else:
                group = next((item for item in self.groups if item["id"] == source), None)
                if not group or not 0 <= index < len(group["streams"]):
                    raise ValueError("This channel is unavailable.")
                if source == MONITOR_GROUP and index < SLOTS and self.monitor[index]["hz"] is not None:
                    row = self.monitor[index]
                    audio_ssrc, linked = self.ssrc_base + SLOTS + index, False
                else:
                    stream = group["streams"][index]
                    row = {"hz": stream["hz"], "mode": group["mode"], "active": True}
                    # Additional PCM groups may come from a different radio.
                    audio_ssrc = stream["ssrc"] if source.startswith("radio:") else None
                    linked = True
            hz, mode = row["hz"], row["mode"]
            if not row["active"] or type(hz) is not int or hz < 5_000 or hz > max(100_000_000, self.frequency_limits[1]):
                raise ValueError("Tune this channel first." if for_decoder else "Tune this channel to see its RF spectrum.")
            if not for_decoder and mode not in MODES:
                raise ValueError("The spectrum is unavailable in this receive mode.")
            if not linked and (not row["updated"] or time.time() - row["updated"] > 7):
                raise RuntimeError("Waiting for the radio to confirm tuning.")
            return hz, mode, audio_ssrc, linked

    def decoder_target(self, kind, channel, source):
        if source.startswith("extra:"):
            raise ValueError("Native decoding requires a channel on this radiod receiver.")
        hz = self.spectrum_target(channel, source, for_decoder=True)[0]
        minimum = 1_000_000 if kind == "hfdl" else 100_000
        if not minimum <= hz <= 30_000_000:
            raise ValueError(f"Tune between {minimum // 1000} and 30,000 kHz for this decoder.")
        return hz

    def release(self, index):
        with self.slot_locks[index], self.lock:
            self.bank[index].update(active=False, snr=None, updated=None)
            self.bank[index].pop("sidebandOriginal", None)
            return dict(self.bank[index])

    def renew(self):
        while not self.done.wait(0.4):
            for index, row in enumerate(self.tuners):
                if self.done.is_set():
                    break
                if not row["active"] or time.monotonic() - self.last_command[index] < 3.5:
                    continue
                if not self.slot_locks[index].acquire(blocking=False):
                    continue
                try:
                    if row["active"]:
                        hz, mode = row["hz"], row["mode"]
                        original = row.get("sidebandOriginal")
                        apply = row["updated"] is None
                        if not apply:
                            try:
                                snr = self.command(index, hz, mode, apply=False)
                            except RuntimeError:
                                apply = True
                        if apply:
                            snr, original = self.apply_tuning(index, hz, mode, row.get("passbandOverride"), original)
                        with self.lock:
                            row.update(snr=snr, updated=time.time())
                            if original is not None:
                                row["sidebandOriginal"] = original
                except (OSError, RuntimeError):
                    # Preserve the operator's setting and try again. PCM naturally
                    # stops if the radio lease expires during an outage.
                    with self.lock:
                        row.update(snr=None, updated=None)
                finally:
                    self.slot_locks[index].release()

    def receive(self):
        previous = [None] * len(self.tuners)
        while not self.done.is_set():
            try:
                packet, source = self.sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            if source[0] != "127.0.0.1":
                continue
            decoded = rtp_pcm(packet)
            if not decoded:
                continue
            ssrc, sequence, pcm = decoded
            index = ssrc - self.ssrc_base
            if not 0 <= index < len(self.tuners):
                continue
            now = time.monotonic()
            old = previous[index]
            if old and now - old[1] < 0.4 and not 0 < (sequence - old[0]) % 65536 < 32768:
                continue
            previous[index] = (sequence, now)
            with self.lock:
                row = self.tuners[index]
                monitor = index >= SLOTS
                clients = tuple(self.monitor_clients if monitor else self.clients)
                if not row["active"] or not row["updated"] or not clients:
                    continue
                rate = row.get("sampleRate", MODES[row["mode"]])
                tuning = (row["hz"], row["mode"], rate)
            channel = index % SLOTS + 1
            block = (channel, tuning, pcm) if monitor else HEADER.pack(channel, rate, len(pcm)) + pcm
            for client in clients:
                try:
                    client.put_nowait(block)
                except queue.Full:
                    # Skip queued audio for a slow browser instead of growing delay.
                    try:
                        client.get_nowait()
                        client.put_nowait(block)
                    except (queue.Empty, queue.Full):
                        pass
        self.sock.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if len(args) > 1 and str(args[1]) not in {"200", "204"}:
            super().log_message(fmt, *args)

    def send(self, body, kind="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def respond(self, data, status=200):
        self.send(json.dumps(data, allow_nan=False).encode(), status=status)

    def trusted(self, post=False):
        network = self.server.lan_monitor_network
        if network is not None and ipaddress.IPv4Address(self.client_address[0]) not in network:
            return False
        host = self.headers.get("Host")
        site = self.headers.get("Sec-Fetch-Site")
        return (host in self.server.hosts and site not in {"cross-site", "same-site"}
                and (not post or self.headers.get("Origin") == f"http://{host}"))

    def receiver_path(self, path):
        self.receiver = self.server.receiver
        if path.startswith("/secondary/api/"):
            self.receiver = self.server.secondary
            if self.receiver is None:
                self.respond({"error": "The second receiver is unavailable."}, 404)
                return None
            return path.removeprefix("/secondary")
        return path

    def do_GET(self):
        if not self.trusted():
            self.respond({"error": "Open the receiver console at its configured LAN address."}, 403)
            return
        request = urlsplit(self.path)
        path = self.receiver_path(request.path)
        if path is None:
            return
        if path == "/api/status":
            lan = self.server.lan_monitor_network is not None
            status = self.receiver.status(lan)
            if self.receiver is self.server.receiver and self.server.secondary:
                status["secondary"] = self.server.secondary.status(lan)
            self.respond(status)
        elif path == "/api/channels.csv":
            source = parse_qs(request.query).get("source", [""])[0]
            try:
                content = self.receiver.export_channels_csv(source)
            except ValueError as exc:
                self.respond({"error": str(exc)}, 400)
            else:
                self.send(content.encode("utf-8"), "text/csv; charset=utf-8")
        elif path == "/api/audio":
            query = parse_qs(request.query)
            group_id = query.get("group", [None])[0]
            if group_id is None:
                self.audio()
            else:
                full_group = query.get("layout", [""])[0] == "full"
                self.group_audio(group_id, None if full_group else query.get("page", ["0"])[0])
        elif match := re.fullmatch(r"/api/spectrum/([1-9]\d{0,5})", path):
            query = parse_qs(request.query)
            source = query.get("source", [""])[0]
            include_spectrum = query.get("view", [""])[0] != "passband"
            # A browser closes its outstanding request when the NF panel closes.
            with suppress(BrokenPipeError, ConnectionResetError):
                self.spectrum(int(match[1]), source, include_spectrum)
        else:
            asset = {"/": ("index.html", "text/html"), "/console.css": ("console.css", "text/css"),
                     "/console.js": ("console.js", "text/javascript"), "/dsp.js": ("dsp.js", "text/javascript"),
                     "/pcm-recorder.js": ("pcm-recorder.js", "text/javascript"),
                     "/cw-decoder.js": ("cw-decoder.js", "text/javascript"),
                     "/decoder-panel.js": ("decoder-panel.js", "text/javascript"),
                     "/signal-meter.js": ("signal-meter.js", "text/javascript"),
                     "/notch-spectrum.js": ("notch-spectrum.js", "text/javascript")}.get(path)
            if asset:
                self.send((WEB / asset[0]).read_bytes(), asset[1] + "; charset=utf-8")
            elif path == "/favicon.ico":
                self.send(b"", "image/x-icon", 204)
            else:
                self.respond({"error": "Not found."}, 404)

    def spectrum(self, channel, source, include_spectrum):
        receiver = self.receiver
        if receiver.demo:
            self.respond({"error": "Live spectrum is unavailable in demo mode."}, 503)
            return
        try:
            target = receiver.spectrum_target(channel, source)
            frame = receiver.spectrum.snapshot(*target, include_spectrum=include_spectrum)
        except ValueError as exc:
            self.respond({"error": str(exc)}, 400)
        except RuntimeError as exc:
            self.respond({"error": str(exc)}, 503)
        except OSError:
            self.respond({"error": "Could not connect to the radiod spectrum feed."}, 503)
        else:
            self.respond(frame)

    def do_POST(self):
        if not self.trusted(post=True):
            self.respond({"error": "Use the receiver console to control channels."}, 403)
            return
        request = urlsplit(self.path)
        path = self.receiver_path(request.path)
        if path is None:
            return
        if match := re.fullmatch(r"/api/decoder/(hfdl|freedv)/([1-9]\d{0,5})", path):
            self.decoder_audio(match[1], int(match[2]), parse_qs(request.query))
            return
        if path == "/api/channels.csv":
            self.import_channels_csv(parse_qs(request.query).get("source", [""])[0])
            return
        rename = path == "/api/channel-names"
        match = re.fullmatch(r"/api/channels/(\d{1,2})", path)
        if not rename and (not match or not 1 <= int(match[1]) <= SLOTS):
            self.respond({"error": "Channel not found."}, 404)
            return
        try:
            self.connection.settimeout(4)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 512 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a channel command.")
            command = json.loads(self.rfile.read(size))
            if not isinstance(command, dict):
                raise ValueError("Expected a channel command.")
            receiver = self.receiver
            source = command.get("source")
            if isinstance(source, str) and receiver.group_is_read_only(
                source, self.server.lan_monitor_network is not None,
            ):
                self.respond({"error": "This channel group is read-only."}, 403)
                return
            if rename:
                row = receiver.rename_channel(source, command.get("channel"), command.get("name"))
            else:
                index = int(match[1]) - 1
                action = command.get("action")
                if source == MONITOR_GROUP:
                    index = receiver.monitor_slot(index)
                elif source is not None:
                    raise ValueError("This channel group is read-only.")
                if action == "reset" and source == MONITOR_GROUP:
                    row = receiver.reset_monitor(index)
                elif action == "release" and source is None:
                    row = receiver.release(index)
                elif action == "tune" and command.get("mode") in receiver.modes:
                    row = receiver.tune(index, receiver.frequency_hz(command.get("frequency")), command["mode"])
                elif action == "passband":
                    mode = command.get("mode")
                    if "edges" in command:
                        edges = command["edges"]
                    elif mode in ("usb", "lsb") and type(command.get("wide")) is bool:
                        edges = WIDE_SIDEBANDS if command["wide"] else None
                    else:
                        raise ValueError("Choose lower and upper passband edges.")
                    row = receiver.set_passband(index, receiver.frequency_hz(command.get("frequency")), mode, edges)
                elif action == "agc":
                    row = receiver.set_agc(index, receiver.frequency_hz(command.get("frequency")), command.get("mode"),
                                           command.get("agc"))
                elif action == "sample-rate" and {"sampleRate", "frequency"} <= command.keys():
                    frequency = command["frequency"]
                    hz = None if frequency is None else receiver.frequency_hz(frequency)
                    row = receiver.set_sample_rate(index, hz, command.get("mode"), command["sampleRate"])
                else:
                    raise ValueError("Select a supported receive mode.")
        except (TypeError, ValueError) as exc:
            error = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError) else "Expected a channel command."
            self.respond({"error": error}, 400)
        except (RuntimeError, OSError) as exc:
            self.respond({"error": str(exc)}, 503)
        else:
            self.respond(row)

    def import_channels_csv(self, source):
        receiver = self.receiver
        lan_monitor = self.server.lan_monitor_network is not None
        try:
            self.connection.settimeout(4)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_CHANNEL_CSV_BYTES or self.headers.get_content_type() != "text/csv":
                raise ValueError("Choose a CSV file smaller than 64 KiB.")
            data = self.rfile.read(size)
            if len(data) != size:
                raise ValueError("The CSV upload was incomplete.")
            result = receiver.import_channels_csv(source, data.decode("utf-8-sig"), lan_monitor)
        except PermissionError:
            if source not in ("", MONITOR_GROUP) or receiver.group_is_read_only(source, lan_monitor):
                self.respond({"error": "This channel group is read-only."}, 403)
            else:
                self.respond({"error": "The receiver could not save the imported channels."}, 503)
        except UnicodeError:
            self.respond({"error": "Save the CSV as UTF-8 and try again."}, 400)
        except ValueError as exc:
            self.respond({"error": str(exc)}, 400)
        except OSError:
            self.respond({"error": "The receiver could not save the imported channels."}, 503)
        else:
            self.respond(result)

    def decoder_audio(self, kind, channel, query):
        receiver = self.receiver
        program = receiver.decoder_programs[kind]
        if receiver.demo or not decoder_available(program):
            self.respond({"error": "This decoder is unavailable on the receiver host."}, 503)
            return
        source = query.get("source", [""])[0]
        try:
            hz = receiver.decoder_target(kind, channel, source)
            edges = freedv_edges(query.get("low", [str(FREEDV_EDGES[0])])[0],
                                 query.get("high", [str(FREEDV_EDGES[1])])[0])
        except ValueError as exc:
            self.respond({"error": str(exc)}, 400)
            return
        except RuntimeError as exc:
            self.respond({"error": str(exc)}, 503)
            return
        if not receiver.decoder_slots.acquire(blocking=False):
            self.respond({"error": "The receiver already has four active decoder sessions."}, 429)
            return

        def still_tuned():
            try:
                return receiver.decoder_target(kind, channel, source) == hz
            except (ValueError, RuntimeError):
                return False

        def emit(event):
            self.wfile.write(json.dumps(event, allow_nan=False).encode() + b"\n")

        stream = DecoderStream(receiver.config, kind, program, hz, edges)
        try:
            self.close_connection = True
            self.connection.settimeout(4)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            with closing(stream.events(receiver.done, still_tuned, self.join_group, rtp_pcm)) as events:
                try:
                    for event in events:
                        try:
                            emit(event)
                        except OSError:
                            return
                except RuntimeError as exc:
                    emit({"type": "error", "text": str(exc)})
                except OSError as exc:
                    print(f"Decoder input error: {exc}", flush=True)
                    emit({"type": "error", "text": "The decoder input closed. See the receiver service log."})
        except OSError:
            pass
        finally:
            receiver.decoder_slots.release()

    def audio(self):
        receiver = self.receiver
        client = queue.Queue(maxsize=96)
        with receiver.lock:
            accepted = len(receiver.clients) < 4
            if accepted:
                receiver.clients.add(client)
        if not accepted:
            self.respond({"error": "The receiver supports four simultaneous listening browsers."}, 429)
            return
        self.close_connection = True
        self.connection.settimeout(4)
        try:
            self.begin_audio()
            while not receiver.done.is_set():
                try:
                    block = client.get(timeout=0.8)
                except queue.Empty:
                    block = HEADER.pack(0, 0, 0)
                self.wfile.write(block)
        except OSError:
            pass
        finally:
            with receiver.lock:
                receiver.clients.discard(client)

    def begin_audio(self, header=HEADER):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(header.pack(0, 0, 0))

    @staticmethod
    def join_group(source, group, interface, timeout):
        address = socket.gethostbyname(group["multicast"])
        if not ipaddress.IPv4Address(address).is_multicast:
            raise ValueError("The group address is not IPv4 multicast.")
        source.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        source.bind((address, 5004))
        source.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                          socket.inet_aton(address) + socket.inet_aton(interface))
        source.settimeout(timeout)

    def group_audio(self, group_id, page_text):
        receiver = self.receiver
        group = next((item for item in receiver.groups if item["id"] == group_id), None)
        if receiver.demo or group is None:
            self.respond({"error": "Unknown channel group."}, 404)
            return
        if page_text is not None and (not page_text.isascii() or not page_text.isdecimal() or len(page_text) > 4):
            self.respond({"error": "Unknown channel group or page."}, 404)
            return
        start = 0 if page_text is None else int(page_text) * SLOTS
        channels = group["streams"] if page_text is None else group["streams"][start:start + SLOTS]
        header = GROUP_HEADER if page_text is None else HEADER
        if not channels:
            self.respond({"error": "This group page has no channels."}, 404)
            return
        if not self.server.group_slots.acquire(blocking=False):
            self.respond({"error": "The receiver supports four simultaneous group listeners."}, 429)
            return
        monitor = group_id == MONITOR_GROUP and start == 0
        monitor_count = min(len(channels), SLOTS) if monitor else 0
        client = queue.Queue(maxsize=96) if monitor else None
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as source:
                interface = group.get("interface", "127.0.0.1")
                try:
                    self.join_group(source, group, interface, 0.04 if monitor else 0.8)
                    joined = True
                except (OSError, ValueError):
                    if not monitor:
                        self.respond({"error": "Could not join this group's PCM multicast."}, 503)
                        return
                    joined = False
                if monitor:
                    with receiver.lock:
                        receiver.monitor_clients.add(client)
                mapping = {channel["ssrc"]: i + 1 for i, channel in enumerate(channels)}
                self.close_connection = True
                self.connection.settimeout(4)
                self.begin_audio(header)
                last_write = time.monotonic()
                while not receiver.done.is_set():
                    if monitor and self.write_monitor_audio(receiver, client, monitor_count, header, 0 if joined else 0.25):
                        last_write = time.monotonic()
                    try:
                        packet, sender = source.recvfrom(8192) if joined else (b"", ("", 0))
                    except socket.timeout:
                        packet = b""
                        sender = ("", 0)
                    decoded = rtp_pcm(packet)
                    if decoded and (interface != "127.0.0.1" or sender[0] == interface):
                        ssrc, _, pcm = decoded
                        channel = mapping.get(ssrc)
                        if channel is not None and (channel > monitor_count or receiver.monitor_tuning(channel - 1)[0] is None):
                            if group["encoding"] == "s16be" or group["channels"] == 2:
                                data = array.array("h")
                                data.frombytes(pcm)
                                if group["encoding"] == "s16be":
                                    data.byteswap()
                                if group["channels"] == 2:
                                    data = array.array("h", ((a + b) // 2 for a, b in zip(data[::2], data[1::2])))
                                pcm = data.tobytes()
                            self.wfile.write(header.pack(channel, group["rate"], len(pcm)) + pcm)
                            last_write = time.monotonic()
                    if time.monotonic() - last_write > 0.6:
                        self.wfile.write(header.pack(0, 0, 0))
                        last_write = time.monotonic()
        except OSError:
            pass
        finally:
            if monitor:
                with receiver.lock:
                    receiver.monitor_clients.discard(client)
            self.server.group_slots.release()

    def write_monitor_audio(self, receiver, client, count, header, timeout):
        wrote = False
        for _ in range(count * 2):
            try:
                channel, tuning, pcm = client.get(timeout=timeout)
            except queue.Empty:
                break
            timeout = 0
            if channel <= count and tuning == receiver.monitor_tuning(channel - 1):
                self.wfile.write(header.pack(channel, tuning[2], len(pcm)) + pcm)
                wrote = True
        return wrote


class ConsoleServer(ThreadingHTTPServer):
    def __init__(self, address, receiver, hosts, group_slots, lan_monitor_network=None, secondary=None):
        self.receiver = receiver
        self.secondary = secondary
        self.hosts = set(hosts)
        self.group_slots = group_slots
        self.lan_monitor_network = lan_monitor_network
        super().__init__(address, Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--demo", action="store_true", help="preview controls without radio or audio")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    receiver = Receiver(config, Path(config["state_file"]), demo=args.demo)
    secondary = None
    if (extra := config.get("secondary_receiver")) is not None:
        if not isinstance(extra, dict):
            raise ValueError("secondary_receiver must contain the second receiver's settings.")
        for key in ("radio", "audio_group", "frequency_limits_hz"):
            if key not in extra:
                raise ValueError(f"secondary_receiver requires {key}.")
        if (extra["radio"].casefold() == config["radio"].casefold()
                or extra["audio_group"] == config["audio_group"]):
            raise ValueError("The second receiver needs its own status and audio multicast groups.")
        secondary_state = receiver.state_file.with_name(receiver.state_file.stem + ".secondary.json")
        secondary_config = {"tune": config["tune"], "radiod_config": None,
                            "hfdl_decoder": None, "freedv_decoder": None, **extra}
        secondary = Receiver(secondary_config, secondary_state, demo=args.demo)
        if secondary.ssrc_base == receiver.ssrc_base:
            secondary.ssrc_base += 32
    group_slots = threading.BoundedSemaphore(4)
    with ExitStack() as stack:
        server = stack.enter_context(ConsoleServer((config["bind"], config["port"]), receiver,
                                                   config["allowed_hosts"], group_slots, secondary=secondary))
        lan_server = None
        if receiver.monitor_lan is not None:
            interface, port = receiver.monitor_lan
            host = str(interface.ip)
            lan_host = host if port == 80 else f"{host}:{port}"
            lan_server = stack.enter_context(ConsoleServer((host, port), receiver, [lan_host], group_slots,
                                                           lan_monitor_network=interface.network, secondary=secondary))

        def stop_servers():
            if lan_server is not None:
                lan_server.shutdown()
            server.shutdown()

        def shutdown(*_):
            if not receiver.done.is_set():
                receiver.done.set()
                if secondary is not None:
                    secondary.done.set()
                threading.Thread(target=stop_servers, daemon=True).start()

        signal.signal(signal.SIGINT, shutdown)
        signal.signal(signal.SIGTERM, shutdown)
        if lan_server is not None:
            threading.Thread(target=lan_server.serve_forever, daemon=True).start()
            print(f"MONITOR LAN tuning at http://{lan_host}", flush=True)
        print(f"KA9Q receiver console listening at http://{config['bind']}:{config['port']}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
