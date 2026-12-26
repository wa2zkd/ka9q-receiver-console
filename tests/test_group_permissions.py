import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

from console import Handler, MONITOR_GROUP, Receiver


class GroupPermissionsTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        radio_config = Path(root.name) / "radiod.conf"
        radio_config.write_text(
            "[HFDL]\ndata = hfdl.local\nfreq = 8912k\n"
            "[MONITOR]\ndata = monitor.local\nfreq = 10000k\n"
            "[Utility]\ndata = utility.local\nfreq = 5000k\n"
        )
        receiver = Receiver({
            "radio": "radio.example", "radiod_config": str(radio_config),
            "read_only_groups": ["radio:HFDL", MONITOR_GROUP],
        }, Path(root.name) / "channel-bank.json", demo=True)
        receiver.monitor[0].update(hz=12345000, mode="lsb", active=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        server.receiver = receiver
        _, port = server.server_address
        self.host = f"127.0.0.1:{port}"
        server.hosts = {self.host}
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.client = HTTPConnection("127.0.0.1", port, timeout=2)
        self.addCleanup(self.client.close)

    def request(self, path, payload=None):
        if payload is None:
            self.client.request("GET", path)
        else:
            self.client.request("POST", path, json.dumps(payload),
                                {"Origin": f"http://{self.host}", "Content-Type": "application/json"})
        response = self.client.getresponse()
        return response.status, json.loads(response.read())

    def test_locks_group_changes_and_keeps_other_sources_editable(self):
        for source in ("radio:HFDL", MONITOR_GROUP):
            for action in ("tune", "reset", "passband", "release"):
                with self.subTest(source=source, action=action):
                    status, body = self.request("/api/channels/1", {
                        "source": source, "action": action, "frequency": "8000", "mode": "usb", "wide": True,
                    })
                    self.assertEqual((status, body), (403, {"error": "This channel group is read-only."}))
            status, _ = self.request("/api/channel-names", {"source": source, "channel": 1, "name": "Changed"})
            self.assertEqual(status, 403)

        status, tuning = self.request("/api/channels/1", {"action": "tune", "frequency": "8000", "mode": "usb"})
        self.assertEqual((status, tuning["hz"]), (200, 8000000))
        status, _ = self.request("/api/channel-names", {"source": "radio:Utility", "channel": 1, "name": "Utility"})
        self.assertEqual(status, 200)

        status, state = self.request("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual({group["id"]: group["readOnly"] for group in state["groups"]},
                         {"radio:HFDL": True, MONITOR_GROUP: True, "radio:Utility": False})
        self.assertEqual(state["monitor"][0]["hz"], 12345000)
        self.assertEqual(state["monitor"][0]["mode"], "lsb")
        self.assertEqual(state["names"], {"radio:Utility": {"1": "Utility"}})
