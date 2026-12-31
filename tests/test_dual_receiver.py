import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from console import ConsoleServer, Receiver


class DualReceiverTests(unittest.TestCase):
    def test_routes_each_bank_and_enforces_its_frequency_range(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            primary = Receiver({"radio": "hf.local", "radiod_config": None}, path / "hf.json", demo=True)
            fobos = Receiver(
                {"radio": "fobos.local", "radiod_config": None, "modes": ["nfm", "wfm"],
                 "frequency_limits_hz": [96_350_000, 103_650_000], "default_frequency_hz": 100_000_000},
                path / "fobos.json", demo=True,
            )
            with ConsoleServer(("127.0.0.1", 0), primary, [], threading.BoundedSemaphore(4), secondary=fobos) as server:
                host = f"127.0.0.1:{server.server_port}"
                server.hosts.add(host)
                base = f"http://{host}"
                thread = threading.Thread(target=server.serve_forever)
                thread.start()

                def tune(api, frequency, mode):
                    payload = json.dumps({"action": "tune", "frequency": frequency, "mode": mode}).encode()
                    request = urllib.request.Request(base + api + "/channels/1", payload,
                                                     {"Origin": base, "Content-Type": "application/json"})
                    with urllib.request.urlopen(request, timeout=2) as response:
                        return json.load(response)

                try:
                    self.assertEqual(tune("/api", "7010", "usb")["hz"], 7_010_000)
                    self.assertEqual(tune("/secondary/api", "96500", "wfm")["hz"], 96_500_000)
                    for api, hz, mode in [("/api", "96500", "usb"), ("/secondary/api", "7010", "nfm")]:
                        with self.assertRaises(urllib.error.HTTPError) as error:
                            tune(api, hz, mode)
                        self.assertEqual(error.exception.code, 400)
                    with urllib.request.urlopen(base + "/api/status", timeout=2) as response:
                        status = json.load(response)
                    self.assertEqual(status["channels"][0]["mode"], "usb")
                    self.assertEqual(status["secondary"]["channels"][0]["mode"], "wfm")
                    self.assertEqual(status["secondary"]["modeRates"]["wfm"], 48000)
                finally:
                    server.shutdown()
                    thread.join()


if __name__ == "__main__":
    unittest.main()
