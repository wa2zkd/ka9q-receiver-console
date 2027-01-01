import base64
import ipaddress
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path

from console import ConsoleServer, MONITOR_GROUP, Receiver
from wan_access import WanListenerSlot, WanProxy, load_wan_access, write_credentials


class WanAccessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        radio_config = self.work / "radiod.conf"
        radio_config.write_text("[MONITOR]\ndata = monitor.local\nfreq = 8912k\n")
        self.receiver = Receiver({
            "radio": "hf.example",
            "radiod_config": str(radio_config),
            "monitor_lan": {"interface": "127.0.0.1/32", "port": 8090},
            "read_only_groups": ["radio:HFDL"],
        }, self.work / "bank.json", demo=True)

    def start_server(self, **options):
        server = ConsoleServer(("127.0.0.1", 0), self.receiver, [], threading.BoundedSemaphore(4), **options)
        server.hosts.add(f"127.0.0.1:{server.server_port}")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server.server_port

    def request(self, port, path, *, context=None, source=None, headers=None, payload=None):
        if context:
            client = HTTPSConnection("127.0.0.1", port, timeout=4, context=context)
        else:
            client = HTTPConnection("127.0.0.1", port, timeout=4, source_address=source)
        try:
            data = json.dumps(payload) if payload is not None else None
            client.request("POST" if payload is not None else "GET", path, data, headers or {})
            response = client.getresponse()
            return response.status, response.getheader("WWW-Authenticate"), response.read()
        finally:
            client.close()

    def test_lan_needs_no_password_and_blocks_an_outside_peer(self):
        subnet = (ipaddress.IPv4Network("127.0.0.1/32"),)
        port = self.start_server(lan_access_networks=subnet)
        self.assertEqual(self.request(port, "/api/status")[0], 200)
        self.assertEqual(self.request(port, "/api/status", source=("127.0.0.2", 0),
                                      headers={"X-Forwarded-For": "127.0.0.1"})[0], 403)

    def test_proxy_accepts_only_its_peer_and_original_https_origin(self):
        proxy_ip = ipaddress.IPv4Address("127.0.0.2")
        subnet = (ipaddress.IPv4Network("127.0.0.0/8"),)
        public_host = "www.example.net:8443"
        proxy = WanProxy(proxy_ip, (public_host,), subnet)
        port = self.start_server(wan_proxy=proxy, lan_access_networks=subnet)
        edit = {"action": "tune", "frequency": "8912", "mode": "usb"}
        headers = {"Host": public_host, "Origin": f"https://{public_host}", "Content-Type": "application/json"}
        self.assertEqual(self.request(port, "/api/status")[0], 200)
        self.assertEqual(self.request(port, "/api/status", headers={"Host": public_host,
                                      "X-Forwarded-For": str(proxy_ip)})[0], 403)
        source = (str(proxy_ip), 0)
        self.assertEqual(self.request(port, "/api/status", source=source, headers=headers)[0], 200)
        link = {**headers, "Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
        self.assertEqual(self.request(port, "/", source=source, headers=link)[0], 200)
        self.assertEqual(self.request(port, "/api/status", source=source, headers=link)[0], 403)
        self.assertEqual(self.request(port, "/api/channels/1", source=source,
                                      headers={**headers, "Origin": f"http://{public_host}"}, payload=edit)[0], 403)
        self.assertEqual(self.request(port, "/api/channels/1", source=source, headers=headers, payload=edit)[0], 200)
        self.assertEqual(self.request(port, "/api/channels/1", source=source, headers=headers,
                                      payload=dict(edit, source=MONITOR_GROUP))[0], 403)

    def test_trusted_apache_can_grant_monitor_tuning_like_the_editable_lan_listener(self):
        proxy_ip = ipaddress.IPv4Address("127.0.0.2")
        subnet = (ipaddress.IPv4Network("127.0.0.0/8"),)
        public = "www.example.net:8443"
        port = self.start_server(wan_proxy=WanProxy(proxy_ip, (public,), subnet, True), lan_access_networks=subnet)
        source = (str(proxy_ip), 0)
        headers = {"Host": public, "Origin": f"https://{public}", "Content-Type": "application/json"}
        status, _, body = self.request(port, "/api/status", source=source, headers=headers)
        self.assertEqual(status, 200)
        monitor = next(group for group in json.loads(body)["groups"] if group["id"] == MONITOR_GROUP)
        self.assertFalse(monitor["readOnly"])
        edit = {"action": "tune", "frequency": "8912", "mode": "usb", "source": MONITOR_GROUP}
        self.assertEqual(self.request(port, "/api/channels/1", source=source, headers=headers, payload=edit)[0], 200)
        self.assertEqual(self.request(port, "/api/channels/1", headers=headers, payload=edit)[0], 403)
        self.assertEqual(self.request(port, "/api/channels/1", source=source, headers=headers,
                                      payload=dict(edit, source="radio:HFDL"))[0], 403)

    def test_single_wan_listener_can_play_both_radios_and_releases_its_slot(self):
        proxy_ip = ipaddress.IPv4Address("127.0.0.2")
        subnet = (ipaddress.IPv4Network("127.0.0.0/8"),)
        public = "www.example.net:8443"
        fobos = Receiver({"radio": "fobos.local"}, self.work / "fobos.json", demo=True)
        slot = WanListenerSlot()
        port = self.start_server(wan_proxy=WanProxy(proxy_ip, (public,), subnet), wan_listener=slot,
                                 lan_access_networks=subnet, secondary=fobos)
        monitor_port = self.start_server(lan_monitor_network=subnet[0], secondary=fobos)
        self.addCleanup(fobos.done.set)
        self.addCleanup(self.receiver.done.set)
        source = (str(proxy_ip), 0)
        browser_a = {"Host": public, "X-KA9Q-Listener": "1" * 32}
        browser_b = {"Host": public, "X-KA9Q-Listener": "2" * 32}
        lan_status = json.loads(self.request(port, "/api/status")[2])
        self.assertFalse(lan_status["wanListenerLimited"])
        self.assertFalse(lan_status["wanUserActive"])
        self.assertTrue(json.loads(self.request(port, "/api/status", source=source,
                                               headers=browser_b)[2])["wanListenerLimited"])

        def audio_connection(path, peer=None, headers=None):
            client = HTTPConnection("127.0.0.1", port, timeout=3, source_address=peer)
            client.request("GET", path, headers=headers or {})
            response = client.getresponse()
            return client, response

        streams = [
            audio_connection("/api/audio", source, browser_a),
            audio_connection("/secondary/api/audio", source, browser_a),
            audio_connection("/api/audio"),
        ]
        try:
            self.assertEqual([response.status for _, response in streams], [200, 200, 200])
            for listener, path in ((port, "/api/status"), (monitor_port, "/secondary/api/status")):
                self.assertTrue(json.loads(self.request(listener, path)[2])["wanUserActive"])
            self.assertTrue(json.loads(self.request(port, "/api/status", source=source,
                                                  headers=browser_b)[2])["wanUserActive"])
            self.assertEqual(self.request(port, "/api/audio", source=source, headers=browser_b)[0], 409)
            self.assertEqual(self.request(port, "/api/decoder/freedv/1", source=source, payload={},
                                          headers=dict(browser_b, Origin=f"https://{public}"))[0], 409)
            for client, response in streams[:2]:
                response.close()
                client.close()
            deadline = time.monotonic() + 3
            while json.loads(self.request(port, "/api/status")[2])["wanUserActive"]:
                self.assertLess(time.monotonic(), deadline, "WAN activity did not clear after closing the streams")
                time.sleep(0.1)
        finally:
            for client, response in streams:
                response.close()
                client.close()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            client, response = audio_connection("/api/audio", source, browser_b)
            status = response.status
            response.close()
            client.close()
            if status == 200:
                break
            time.sleep(0.1)
        self.assertEqual(status, 200)

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL is needed to create a test certificate.")
    def test_wan_https_requires_credentials_on_the_page_and_apis(self):
        file = self.work / "wan-users.json"
        password = "fixture password only"
        write_credentials(file, "listener", password)
        self.assertNotIn(password, file.read_text())
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        certificate, key = self.work / "cert.pem", self.work / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(key), "-out", str(certificate)], capture_output=True, check=True)
        config = {
            "allowed_hosts": ["receiver.example.net:8443"], "lan_networks": ["192.168.1.0/24"],
            "credentials_file": file.name, "certificate": certificate.name, "private_key": key.name,
        }
        file.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "0600"):
            load_wan_access(config, self.work, (8089, 8090))
        file.chmod(0o600)
        wan = load_wan_access(config, self.work, (8089, 8090))
        context = ssl.create_default_context(cafile=str(certificate))
        port = self.start_server(wan_access=wan)
        for path in ("/", "/console.js", "/api/status", "/api/audio", "/api/channels.csv",
                     "/api/spectrum/1", "/secondary/api/status", "/secondary/api/audio"):
            with self.subTest(path=path):
                status, challenge, _ = self.request(port, path, context=context)
                self.assertEqual(status, 401)
                self.assertTrue(challenge.startswith("Basic "))
        valid = base64.b64encode(("listener:" + password).encode()).decode()
        self.assertEqual(self.request(port, "/api/status", context=context,
                                      headers={"Authorization": "Basic bGlzdGVuZXI6d3Jvbmc="})[0], 401)
        headers = {"Authorization": "Basic " + valid}
        status, _, data = self.request(port, "/api/status", context=context, headers=headers)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(data)["lanMonitor"])
        origin = f"https://127.0.0.1:{port}"
        edit = {"action": "tune", "frequency": "8912", "mode": "usb"}
        post_headers = {"Origin": origin, "Content-Type": "application/json"}
        self.assertEqual(self.request(port, "/api/channels/1", context=context,
                                      headers=post_headers, payload=edit)[0], 401)
        self.assertEqual(self.request(port, "/api/decoder/hfdl/1", context=context,
                                      headers=post_headers, payload={})[0], 401)
        self.assertEqual(self.request(port, "/api/channels/1", context=context, payload=edit,
                                      headers={**headers, **post_headers, "Origin": origin.replace("https", "http")})[0],
                         403)
        self.assertEqual(self.request(port, "/api/channels/1", context=context, payload=edit,
                                      headers={**headers, **post_headers})[0], 200)
        self.assertEqual(self.request(port, "/api/channels/1", context=context,
                                      headers={**headers, **post_headers}, payload=dict(edit, source=MONITOR_GROUP))[0],
                         403)


if __name__ == "__main__":
    unittest.main()
