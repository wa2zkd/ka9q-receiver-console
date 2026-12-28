import json
import tempfile
import threading
import unittest
from functools import partial
from http.client import HTTPConnection
from pathlib import Path

from console import ConsoleServer, MONITOR_GROUP, Receiver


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
        self.config = {"radio": "radio.example", "radiod_config": str(radio_config)}
        self.state_path = Path(root.name) / "channel-bank.json"

    def start_console(self, receiver, network=None):
        server = ConsoleServer(("127.0.0.1", 0), receiver, [], threading.BoundedSemaphore(4),
                               lan_monitor_network=network)
        self.addCleanup(server.server_close)
        _, port = server.server_address
        server.hosts.add(f"127.0.0.1:{port}")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return partial(self.request, port)

    def request(self, port, path, payload=None, source_address=None):
        client = HTTPConnection("127.0.0.1", port, timeout=2, source_address=source_address)
        try:
            if payload is None:
                client.request("GET", path)
            else:
                client.request("POST", path, json.dumps(payload),
                               {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"})
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_locks_group_changes_and_keeps_other_sources_editable(self):
        config = dict(self.config, read_only_groups=["radio:HFDL", MONITOR_GROUP])
        receiver = Receiver(config, self.state_path, demo=True)
        receiver.monitor[0].update(hz=12345000, mode="lsb", active=True)
        request = self.start_console(receiver)
        for source in ("radio:HFDL", MONITOR_GROUP):
            for action in ("tune", "reset", "passband", "release", "agc", "sample-rate"):
                with self.subTest(source=source, action=action):
                    status, body = request("/api/channels/1", {
                        "source": source, "action": action, "frequency": "8000", "mode": "usb",
                        "wide": True, "agc": {"profile": "slow"},
                    })
                    self.assertEqual((status, body), (403, {"error": "This channel group is read-only."}))
            status, _ = request("/api/channel-names", {"source": source, "channel": 1, "name": "Changed"})
            self.assertEqual(status, 403)

        status, tuning = request("/api/channels/1", {"action": "tune", "frequency": "8000", "mode": "usb"})
        self.assertEqual((status, tuning["hz"]), (200, 8000000))
        status, _ = request("/api/channel-names", {"source": "radio:Utility", "channel": 1, "name": "Utility"})
        self.assertEqual(status, 200)

        status, state = request("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual({group["id"]: group["readOnly"] for group in state["groups"]},
                         {"radio:HFDL": True, MONITOR_GROUP: True, "radio:Utility": False})
        self.assertEqual(state["monitor"][0]["hz"], 12345000)
        self.assertEqual(state["monitor"][0]["mode"], "lsb")
        self.assertEqual(state["names"], {"radio:Utility": {"1": "Utility"}})

    def test_only_the_lan_tuning_address_can_change_monitor(self):
        config = dict(self.config, read_only_groups=["radio:HFDL"],
                      monitor_lan={"interface": "127.0.0.1/32", "port": 8090})
        receiver = Receiver(config, self.state_path, demo=True)
        shared = self.start_console(receiver)
        lan = self.start_console(receiver, receiver.monitor_lan[0].network)
        change = {"source": MONITOR_GROUP, "action": "tune", "frequency": "8000", "mode": "usb"}

        for action in ("tune", "reset", "passband", "agc", "sample-rate"):
            status, body = shared("/api/channels/1", dict(change, action=action, edges=[50, 2500],
                                                       agc={"profile": "slow"}, sampleRate=48000))
            self.assertEqual((status, body), (403, {"error": "This channel group is read-only."}))
        self.assertEqual(shared("/api/channel-names", {"source": MONITOR_GROUP, "channel": 1, "name": "Edited"})[0],
                         403)
        self.assertEqual(lan("/api/channels/1", change, source_address=("127.0.0.2", 0))[0], 403)
        self.assertEqual(lan("/api/channels/1", dict(change, source="radio:HFDL"))[0], 403)
        self.assertEqual(lan("/api/channels/1", change)[0], 200)

        for request, editor in ((shared, False), (lan, True)):
            status, state = request("/api/status")
            self.assertEqual(status, 200)
            self.assertEqual(state["lanMonitor"], editor)
            groups = {group["id"]: group["readOnly"] for group in state["groups"]}
            self.assertTrue(groups["radio:HFDL"])
            self.assertEqual(groups[MONITOR_GROUP], not editor)
            self.assertEqual(state["monitor"][0]["hz"], 8000000)
