"""Optional HTTPS listener and file-based credentials for WAN access."""

import argparse
import base64
import binascii
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import ssl
import stat
import sys
import tempfile
import threading
from pathlib import Path
from typing import NamedTuple

PBKDF2_ROUNDS = 600_000
CHALLENGE = 'Basic realm="KA9Q Receiver Console", charset="UTF-8"'
USER_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
HOST_NAME = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
PRIVATE_LANS = tuple(ipaddress.IPv4Network(item) for item in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password, salt, PBKDF2_ROUNDS)


def write_credentials(path, username, password):
    if not USER_NAME.fullmatch(username):
        raise ValueError("Use 1–64 letters, digits, dots, underscores, or hyphens for the WAN username.")
    encoded = password.encode("utf-8")
    if not encoded or len(encoded) > 1024 or any(byte < 32 or byte == 127 for byte in encoded):
        raise ValueError("Enter a nonempty WAN password without control characters.")
    salt = secrets.token_bytes(16)
    record = {"username": username, "salt": salt.hex(), "password_hash": password_hash(encoded, salt).hex()}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as staged:
        try:
            json.dump(record, staged)
            staged.write("\n")
            staged.close()
            os.replace(staged.name, path)
        finally:
            Path(staged.name).unlink(missing_ok=True)


class WanCredentials:
    def __init__(self, path):
        try:
            with path.open("rb") as file:
                mode = os.fstat(file.fileno()).st_mode
                if not stat.S_ISREG(mode) or mode & 0o077:
                    raise ValueError("The WAN credentials file must be private. Set its permissions to 0600.")
                raw = file.read(4097)
        except OSError as error:
            raise ValueError(f"Could not open the WAN credentials file {path}.") from error
        try:
            if not raw or len(raw) > 4096:
                raise ValueError("Unexpected credentials file size.")
            record = json.loads(raw)
            username = record["username"]
            salt = bytes.fromhex(record["salt"])
            digest = bytes.fromhex(record["password_hash"])
            if not USER_NAME.fullmatch(username) or len(salt) != 16 or len(digest) != 32:
                raise ValueError("Unexpected credentials file entry.")
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("Invalid WAN credentials file. Create it with wan_access.py.") from error
        self.username = username.encode("ascii")
        self.salt = salt
        self.digest = digest
        self.cache_key = secrets.token_bytes(32)
        self.cached = b""
        self.check_slot = threading.Lock()

    def accepts(self, header):
        if not header or len(header) > 2048:
            return False
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "basic":
            return False
        try:
            supplied = base64.b64decode(token, validate=True)
        except (binascii.Error, ValueError):
            return False
        username, separator, password = supplied.partition(b":")
        if not separator or not 1 <= len(password) <= 1024 or not hmac.compare_digest(username, self.username):
            return False
        # The browser sends the same credential with audio, status, and control requests.
        # Cache a keyed fingerprint of the successful credential for this process.
        fingerprint = hmac.digest(self.cache_key, supplied, "sha256")
        if hmac.compare_digest(fingerprint, self.cached):
            return True
        if not self.check_slot.acquire(blocking=False):
            return False
        try:
            if not hmac.compare_digest(fingerprint, self.cached):
                if not hmac.compare_digest(password_hash(password, self.salt), self.digest):
                    return False
                self.cached = fingerprint
            return True
        finally:
            self.check_slot.release()


class WanAccess(NamedTuple):
    address: tuple
    hosts: tuple
    lan_networks: tuple
    credentials: WanCredentials
    tls: ssl.SSLContext


class WanProxy(NamedTuple):
    peer: ipaddress.IPv4Address
    hosts: tuple
    lan_networks: tuple
    allow_monitor_tuning: bool = False


class WanListenerSlot:
    """Let one browser hold all its audio streams under one WAN listener slot."""

    def __init__(self):
        self.lock = threading.Lock()
        self.browser = None
        self.streams = 0

    def acquire(self, browser):
        with self.lock:
            if self.browser is not None and self.browser != browser:
                return False
            self.browser = browser
            self.streams += 1
            return True

    def release(self):
        with self.lock:
            self.streams -= 1
            if not self.streams:
                self.browser = None


def wan_network_settings(options, label):
    hosts = options.get("allowed_hosts")
    if not isinstance(hosts, list) or not hosts or any(
        not isinstance(host, str) or not HOST_NAME.fullmatch(host) for host in hosts
    ):
        raise ValueError(f"List the public hostname and external port in {label}.allowed_hosts.")
    networks = options.get("lan_networks")
    if not isinstance(networks, list) or any(not isinstance(net, str) or "/" not in net for net in networks):
        raise ValueError(f"List your private IPv4 subnets in {label}.lan_networks.")
    lan_networks = tuple(ipaddress.IPv4Network(net) for net in networks)
    if any(not any(net.subnet_of(private) for private in PRIVATE_LANS) for net in lan_networks):
        raise ValueError(f"{label} requires private IPv4 LAN subnets.")
    return tuple(hosts), (ipaddress.IPv4Network("127.0.0.1/32"), *lan_networks)


def load_wan_proxy(options):
    if options is None:
        return None
    if not isinstance(options, dict) or not isinstance(options.get("address"), str):
        raise ValueError("Set wan_proxy.address to the Apache server's LAN IPv4 address.")
    hosts, lan_networks = wan_network_settings(options, "wan_proxy")
    peer = ipaddress.IPv4Address(options["address"])
    if not any(peer in subnet for subnet in lan_networks):
        raise ValueError("The Apache proxy must be in a configured LAN subnet.")
    allow_monitor_tuning = options.get("allow_monitor_tuning", False)
    if type(allow_monitor_tuning) is not bool:
        raise ValueError("Set wan_proxy.allow_monitor_tuning to true or false.")
    return WanProxy(peer, hosts, lan_networks, allow_monitor_tuning)


def load_wan_access(options, config_dir, reserved_ports):
    if options is None:
        return None
    if not isinstance(options, dict):
        raise ValueError("wan_access must be a configuration object.")
    port = options.get("port", 8443)
    if type(port) is not int or not 1 <= port <= 65535 or port in reserved_ports:
        raise ValueError("Choose a separate TCP port for wan_access.port.")
    bind = str(ipaddress.IPv4Address(options.get("bind", "0.0.0.0")))
    hosts, lan_networks = wan_network_settings(options, "wan_access")
    paths = {}
    for key in ("credentials_file", "certificate", "private_key"):
        value = options.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"Set wan_access.{key} to its file path.")
        paths[key] = config_dir / Path(value).expanduser()
    credentials = WanCredentials(paths["credentials_file"])
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(paths["certificate"], paths["private_key"], password="")
    return WanAccess((bind, port), hosts, lan_networks, credentials, tls)


def main():
    parser = argparse.ArgumentParser(description="Create or replace a local Receiver Console WAN credentials file.")
    parser.add_argument("file", type=Path)
    parser.add_argument("username")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("Run this command in a terminal to enter the password privately.")
    password = getpass.getpass("WAN password: ")
    if password != getpass.getpass("Confirm password: "):
        parser.error("Passwords do not match.")
    try:
        write_credentials(args.file.expanduser(), args.username, password)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print("WAN credentials saved. Restart the console to load them.")


if __name__ == "__main__":
    main()
