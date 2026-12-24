"""Read existing radiod channel groups for passive browser listening."""

import configparser
import re
from pathlib import Path


def radio_number(token, guess=False):
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([km]?)(\d*)", token.strip().lower())
    if not match:
        raise ValueError(f"Unsupported radiod number: {token}")
    whole, suffix, digits = match.groups()
    value = float(whole)
    if digits:
        value += float(f"0.{digits}")
    if suffix:
        return round(value * {"k": 1000, "m": 1_000_000}[suffix])
    if guess and value < 100000:
        value *= 1_000_000 if value < 500 else 1000
    return round(value)


def ini_file(path):
    config = configparser.ConfigParser(interpolation=None, strict=False, inline_comment_prefixes=("#", ";"))
    config.read_string(Path(path).read_text().replace("\\\n", " "))
    return config


def read_groups(config):
    path = config.get("radiod_config", "/etc/radio/radiod@rx888-web.conf")
    groups = []
    if path and Path(path).is_file():
        try:
            radio = ini_file(path)
            presets_path = config.get("presets", "/usr/local/share/ka9q-radio/presets.conf")
            presets = ini_file(presets_path) if Path(presets_path).is_file() else {}
            defaults = dict(radio["global"]) if radio.has_section("global") else {}
            occupied = set()
            for section in radio.sections():
                if section.lower() == "global" or "device" in radio[section]:
                    continue
                settings = {**defaults, **dict(radio[section])}
                if settings.get("disable", "no").lower() in {"yes", "true", "1", "on"}:
                    continue
                frequencies = set()
                excluded = set()
                for suffix in [""] + [str(i) for i in range(10)]:
                    for base, target in (("freq", frequencies), ("except", excluded)):
                        for token in radio[section].get(base + suffix, "").strip('"').split():
                            try:
                                target.add(radio_number(token, guess=True))
                            except ValueError:
                                continue
                if not frequencies:
                    continue
                mode = settings.get("mode", "usb").strip('"').lower()
                preset = presets[mode] if mode in presets else {}
                try:
                    rate = radio_number(radio[section].get("samprate", preset.get("samprate", settings.get("samprate", "12k"))))
                except ValueError:
                    rate = 0
                encoding = settings.get("encoding", "s16be").strip('"').lower()
                mono = radio[section].get("mono", preset.get("mono", settings.get("mono", "yes")))
                count = 2 if mono.lower() in {"no", "off", "false", "0"} else 1
                streams = []
                for hz in sorted(frequencies - excluded):
                    ssrc = round(hz / 1000)
                    while ssrc in occupied:
                        ssrc += 1
                    occupied.add(ssrc)
                    streams.append({"hz": hz, "ssrc": ssrc})
                if (streams and settings.get("data") and rate in (12000, 24000, 48000)
                        and encoding in {"s16be", "s16le"} and mode not in {"iq", "spectrum", "spectrum2"}):
                    groups.append({"id": "radio:" + section, "name": section, "multicast": settings["data"].strip('"'),
                                   "interface": "127.0.0.1" if settings.get("ttl", "0") == "0" else "0.0.0.0",
                                   "mode": mode, "rate": rate, "encoding": encoding, "channels": count, "streams": streams})
        except (OSError, configparser.Error) as exc:
            print(f"Could not read radiod channel groups: {exc}", flush=True)
    for item in config.get("groups", []):
        if not isinstance(item, dict) or not item.get("name") or not item.get("multicast"):
            continue
        group = {"mode": "usb", "rate": 12000, "encoding": "s16be", "channels": 1, **item}
        streams = group.get("streams", [])
        if (group["rate"] not in (12000, 24000, 48000) or group["encoding"] not in {"s16le", "s16be"}
                or group["channels"] not in (1, 2) or not isinstance(streams, list)):
            continue
        group["streams"] = [row for row in streams if isinstance(row, dict) and type(row.get("hz")) is int
                            and type(row.get("ssrc")) is int and 0 < row["ssrc"] < 2 ** 32]
        if group["streams"]:
            group["id"] = "extra:" + group["name"]
            groups.append(group)
    return groups
