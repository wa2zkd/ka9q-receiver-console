import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch

from console import ConsoleServer, MONITOR_GROUP, Receiver, read_channels_csv


class ChannelCsvTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "bank.json"
        config_path = self.state.with_name("radio.conf")
        config_path.write_text("[MONITOR]\ndata = monitor.local\nfreq = 8912k\n")
        config = {"radio": "radio.example", "radiod_config": str(config_path),
                  "monitor_lan": {"interface": "127.0.0.1/32", "port": 8090}}
        self.receiver = Receiver(config, self.state, demo=True)
        self.receiver.demo = False
        self.receiver.command = Mock(return_value=10)
        self.receiver.spectrum = Mock()
        self.receiver.spectrum.snapshot.return_value = {"passband": {"lowHz": 50, "highHz": 3000}}

    def test_round_trip_restores_manual_agc_and_custom_passband(self):
        csv = (
            "channel,frequency_khz,mode,agc_profile,agc_enabled,agc_gain_db,agc_headroom_dbfs,"
            "agc_threshold_db,agc_hang_seconds,agc_recovery_db_per_second,passband_low_hz,passband_high_hz\n"
            "1,8912.125,USB,manual,false,24.5,-18,-13,1.2,8,-300,2775\n"
        )
        result = self.receiver.import_channels_csv("", csv)
        self.assertEqual(result["imported"], [1])
        self.assertFalse(result["rows"][0]["active"])
        self.assertEqual(result["rows"][1]["hz"], 11387000)
        self.assertEqual(read_channels_csv(self.receiver.export_channels_csv(""))[1], read_channels_csv(csv)[1])
        preset = json.loads(self.state.read_text())[0]
        self.assertEqual(preset["agc"]["gain"], 24.5)
        self.assertEqual(preset["passbandOverride"], [-300, 2775])

        tuned = self.receiver.tune(0, 8912125, "usb")
        self.assertEqual(tuned["passbandOverride"], (-300, 2775))
        self.assertEqual(tuned["sidebandOriginal"], (50, 3000))
        self.receiver.command.assert_called_with(0, 8912125, "usb", apply=False, edges=(-300, 2775))
        self.receiver.set_passband(0, 8912125, "usb", None)
        self.receiver.command.assert_called_with(0, 8912125, "usb", apply=False, edges=(50, 3000))
        self.assertNotIn("passbandOverride", json.loads(self.state.read_text())[0])

    def test_invalid_rows_and_failed_save_leave_channel_bank_intact(self):
        before = [dict(row) for row in self.receiver.bank]
        for csv in (
            "channel,frequency_khz,mode\n1,9000,usb\n2,9001,invalid\n",
            "channel,frequency_khz,mode\n1,9000,usb\n1,9001,usb\n",
            "channel,frequency_khz,mode,passband_low_hz\n1,9000,usb,100\n",
            "channel,frequency_khz,mode,agc_profile,agc_enabled\n1,9000,usb,slow,false\n",
        ):
            with self.subTest(csv=csv), self.assertRaises(ValueError):
                self.receiver.import_channels_csv("", csv)
        with patch.object(self.receiver, "save", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.receiver.import_channels_csv("", "channel,frequency_khz,mode\n1,9000,usb\n")
        self.assertEqual(self.receiver.bank, before)
        self.assertFalse(self.state.exists())

    def test_read_only_monitor_can_export_but_only_lan_can_import(self):
        data = b"channel,frequency_khz,mode,passband_low_hz,passband_high_hz\n1,8900,lsb,-2700,-50\n"
        self.assertFalse(self.receiver.monitor_file.exists())
        for editor in (False, True):
            network = self.receiver.monitor_lan[0].network if editor else None
            with ConsoleServer(("127.0.0.1", 0), self.receiver, [], threading.BoundedSemaphore(4),
                               lan_monitor_network=network) as server:
                port = server.server_address[1]
                host = f"127.0.0.1:{port}"
                server.hosts.add(host)
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                path = "/api/channels.csv?source=radio%3AMONITOR"
                try:
                    client = HTTPConnection("127.0.0.1", port, timeout=2)
                    self.addCleanup(client.close)
                    client.request("POST", path, data, {"Origin": f"http://{host}", "Content-Type": "text/csv"})
                    response = client.getresponse()
                    response.read()
                    self.assertEqual(response.status, 200 if editor else 403)
                    client.request("GET", path)
                    response = client.getresponse()
                    content = response.read().decode()
                    self.assertEqual(response.status, 200)
                    self.assertEqual("8900,lsb" in content, editor)
                finally:
                    server.shutdown()
                    thread.join(2)
        saved = json.loads(self.receiver.monitor_file.read_text())[0]
        self.assertEqual(saved, {"hz": 8900000, "mode": "lsb", "passbandOverride": [-2700, -50]})
        self.assertTrue(self.receiver.monitor[0]["active"])
        with self.assertRaises(ValueError):
            self.receiver.import_channels_csv(MONITOR_GROUP, "channel,frequency_khz,mode\n2,9000,usb\n", True)
