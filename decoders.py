"""Private radiod input and native decoder workers for the Decoder panel."""

import array
import base64
import math
import os
import re
import secrets
import selectors
import shutil
import socket
import struct
import subprocess
import time
from contextlib import suppress
from pathlib import Path

from spectrum import STATUS_PORT, command

FREEDV_EDGES = {"usb": (800, 2200), "lsb": (-2200, -800)}
DECODER_LEASE = 750
INPUT_TIMEOUT = 10
PIPE_LIMIT = 4096
KA9Q_WEB_SETTINGS = Path("/etc/radio/ka9q-web-status.conf")


def ka9q_web_hfdl_decoder():
    """Read only ka9q-web's decoder path without sourcing its environment."""
    path = os.environ.get("KA9Q_HFDL_DECODER")
    if path is not None:
        return path
    with suppress(OSError, UnicodeError):
        for line in KA9Q_WEB_SETTINGS.read_text().splitlines():
            name, separator, value = line.partition("=")
            if separator and name.strip() == "KA9Q_HFDL_DECODER":
                path = value.strip()
                if len(path) >= 2 and path[0] == path[-1] and path[0] in ("'", '"'):
                    path = path[1:-1]
    return path if path is not None else shutil.which("dumphfdl")


def decoder_programs(config):
    bundled = Path(__file__).with_name("freedv-receive")
    return {
        "hfdl": config["hfdl_decoder"] if "hfdl_decoder" in config else ka9q_web_hfdl_decoder(),
        "freedv": config.get("freedv_decoder", str(bundled)),
    }


def decoder_available(program):
    return isinstance(program, str) and os.path.isabs(program) and os.path.isfile(program) and os.access(program, os.X_OK)


def freedv_edges(low, high, sideband):
    if not (re.fullmatch(r"-?[0-9]{1,4}", low) and re.fullmatch(r"-?[0-9]{1,4}", high)):
        raise ValueError("Enter two whole-number FreeDV edges in Hz.")
    edges = int(low), int(high)
    minimum, maximum = (-4000, 0) if sideband == "lsb" else (0, 4000)
    if not minimum <= edges[0] < edges[1] <= maximum:
        raise ValueError(f"Choose ordered FreeDV {sideband.upper()} edges between {minimum} and {maximum} Hz.")
    return edges


def freedv_event(line):
    if line.startswith("A "):
        pcm = bytes.fromhex(line[2:])
        if pcm and len(pcm) <= 640 and len(pcm) % 2 == 0:
            return {"type": "audio", "pcm": base64.b64encode(pcm).decode("ascii")}
    elif line.startswith("S "):
        _, sync, snr, offset = line.split()
        snr, offset = float(snr), float(offset)
        if sync in ("0", "1") and math.isfinite(snr) and math.isfinite(offset):
            return {"type": "signal", "sync": sync == "1", "snr": snr, "offset": offset}
    raise ValueError("Invalid FreeDV decoder output.")


class DecoderStream:
    def __init__(self, config, kind, program, hz, mode, edges=None):
        self.config = config
        self.kind = kind
        self.program = program
        self.hz = hz
        self.edges = edges
        self.ssrc = 0xA0000000 | secrets.randbits(29)
        self.rate = 12000 if kind == "hfdl" else 8000
        self.channels = 2 if kind == "hfdl" else 1
        self.mode = mode
        self.frequency = f"{hz // 1000}.{hz % 1000:03}"

    def process_args(self):
        if self.kind == "hfdl":
            return [self.program, "--iq-file", "-", "--sample-format", "CS16", "--sample-rate", str(self.rate),
                    "--read-buffer-size", "9600", "--centerfreq", self.frequency, self.frequency]
        return [self.program]

    def tune(self):
        frequency = f"{self.hz // 1000}k{self.hz % 1000:03}"
        args = [self.config["tune"], "--radio", self.config["radio"], "--locale", "C", "--ssrc", str(self.ssrc),
                "--frequency", frequency, "--mode", self.mode, "--destination", self.config["audio_group"],
                "--channels", str(self.channels), "--samprate", str(self.rate), "--encoding", "s16be",
                "--lifetime", str(DECODER_LEASE)]
        if self.kind == "freedv":
            args.extend((f"--low={self.edges[0]}", f"--high={self.edges[1]}"))
        try:
            result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError("Radiod did not confirm the private decoder channel.") from None
        reply = result.stdout.replace(",", "")
        lines = set(reply.splitlines())
        required = {f"Frequency {self.hz}.000 Hz", f"Preset {self.mode}", f"Sample rate {self.rate} Hz",
                    f"Channels {self.channels}", "Encoding s16be",
                    f"Destination socket: {self.config['audio_group']}:5004"}
        if not required <= lines:
            raise RuntimeError("Radiod did not confirm the requested decoder format.")
        if self.kind == "freedv":
            match = re.search(r"^Passband (-?\d+(?:\.\d+)?) Hz to (-?\d+(?:\.\d+)?) Hz", reply, re.M)
            if not match or any(abs(float(value) - edge) > 0.06 for value, edge in zip(match.groups(), self.edges)):
                raise RuntimeError("Radiod did not confirm the requested FreeDV passband.")

    def lease(self, sender, address, blocks):
        packet = command(self.ssrc, secrets.randbits(32), lifetime=blocks)
        sender.sendto(packet, (address, STATUS_PORT))

    def events(self, receiver_done, still_tuned, join_group, parse_packet):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as iq, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            join_group(iq, {"multicast": self.config["audio_group"]}, "127.0.0.1", 0)
            address = socket.gethostbyname(self.config["radio"])
            sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            with subprocess.Popen(self.process_args(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as process:
                try:
                    os.set_blocking(process.stdin.fileno(), False)
                    self.tune()
                    yield {"type": "status", "text": "Waiting for decoder samples from radiod…"}
                    yield from self.read_events(process, iq, sender, address, receiver_done, still_tuned, parse_packet)
                finally:
                    with suppress(OSError):
                        self.lease(sender, address, 1)
                    if process.poll() is None:
                        with suppress(ProcessLookupError):
                            process.kill()

    def read_events(self, process, iq, sender, address, receiver_done, still_tuned, parse_packet):
        previous_sequence = None
        next_timestamp = None
        output = b""
        last_input = next_status = next_lease = time.monotonic()
        need_status = True
        with selectors.DefaultSelector() as ready:
            ready.register(iq, selectors.EVENT_READ)
            ready.register(process.stdout, selectors.EVENT_READ)
            while not receiver_done.is_set():
                for key, _ in ready.select(0.25):
                    if key.fileobj is iq:
                        data, source = iq.recvfrom(8192)
                        packet = parse_packet(data) if source[0] == "127.0.0.1" else None
                        if not packet or packet[0] != self.ssrc:
                            continue
                        _, sequence, pcm = packet
                        if len(pcm) % (self.channels * 2):
                            continue
                        if previous_sequence is not None and not 0 < (sequence - previous_sequence) % 65536 < 32768:
                            continue
                        previous_sequence = sequence
                        words = array.array("h")
                        words.frombytes(pcm)
                        words.byteswap()
                        payload = words.tobytes()
                        if self.kind == "freedv":
                            timestamp = struct.unpack_from("!I", data, 4)[0]
                            gap = 0 if next_timestamp is None else (timestamp - next_timestamp) & 0xffffffff
                            if gap >= 0x80000000 or len(payload) + 2 > PIPE_LIMIT:
                                continue
                            # Match the web worker: bridge a small packet gap with silence,
                            # and reset the RADE receiver after a discontinuity.
                            reset = (gap > self.rate // 10 or 2 * gap + len(payload) + 2 > PIPE_LIMIT or
                                     time.monotonic() - last_input >= 1.5)
                            if not reset:
                                payload = bytes(2 * gap) + payload
                            header = len(payload) // 2 | (0x8000 if reset else 0)
                            payload = struct.pack("!H", header) + payload
                            next_timestamp = (timestamp + len(words)) & 0xffffffff
                        try:
                            os.write(process.stdin.fileno(), payload)
                        except BlockingIOError:
                            continue
                        last_input = time.monotonic()
                        if need_status:
                            need_status = False
                            yield {"type": "status", "text": "Receiving I/Q. Waiting for HFDL frames." if self.kind == "hfdl"
                                   else f"Receiving {self.mode.upper()} audio. Searching for RADE V2."}
                    else:
                        chunk = os.read(process.stdout.fileno(), 4096)
                        if not chunk:
                            raise RuntimeError("The decoder exited. See the receiver service log.")
                        if self.kind == "hfdl":
                            text = re.sub(r"[^\x20-\x7e\n\r\t]", "?", chunk.decode("ascii", errors="replace"))
                            yield {"type": "text", "text": text}
                        else:
                            *lines, output = (output + chunk).split(b"\n")
                            if len(output) > 4096:
                                raise RuntimeError("The FreeDV helper sent an invalid frame.")
                            for line in lines:
                                try:
                                    yield freedv_event(line.decode("ascii"))
                                except ValueError:
                                    raise RuntimeError("The FreeDV helper sent an invalid frame.") from None
                now = time.monotonic()
                if now - last_input >= INPUT_TIMEOUT:
                    raise RuntimeError("No usable radiod samples arrived for this decoder.")
                if now >= next_status:
                    if not still_tuned():
                        if self.kind == "freedv":
                            yield {"type": "retuned"}
                        return
                    yield {"type": "keepalive"}
                    next_status = now + 1
                if now >= next_lease:
                    self.lease(sender, address, DECODER_LEASE)
                    next_lease = now + 3
