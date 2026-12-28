"""Safe name reconciliation on cloned panels; never change the test host."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

script = Path(__file__).resolve().parents[1] / "scripts/panel-hostname.py"
spec = importlib.util.spec_from_file_location("panel_hostname", script)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class HostnameTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "thermostat-state.json"
        self.hosts = self.root / "hosts"
        self.static = self.root / "hostname"
        self.original = "127.0.0.1 localhost\n127.0.1.1 LivingroomClimate other-alias # local\n192.168.1.20 myserver\n"
        self.hosts.write_text(self.original)
        self.static.write_text("LivingroomClimate\n")
        self.run = Mock()
        self.write = Mock(side_effect=lambda path, text: path.write_text(text))

    def set_name(self, name):
        self.state.write_text(json.dumps({"thermostat": {"name": name}}))

    def reconcile(self, current="LivingroomClimate"):
        return host.reconcile(self.state, self.hosts, self.static, gethostname=lambda: current, run=self.run, write=self.write)

    def test_cloned_hostname_follows_saved_display_name(self):
        self.set_name("Bedroom Climate Controller")
        self.assertTrue(self.reconcile())
        self.run.assert_called_once_with(
            ["/usr/bin/hostnamectl", "set-hostname", "bedroom-climate-controller", "--static", "--transient"],
            check=True, capture_output=True, timeout=15)
        self.assertEqual(self.hosts.read_text(), self.original.replace("LivingroomClimate", "bedroom-climate-controller"))
        self.static.write_text("bedroom-climate-controller\n")
        self.run.reset_mock()
        self.write.reset_mock()
        self.assertFalse(self.reconcile("bedroom-climate-controller"))
        self.run.assert_not_called()
        self.write.assert_not_called()
        self.set_name("Bedroom Nest")
        self.assertTrue(self.reconcile("bedroom-climate-controller"))
        self.assertIn("127.0.1.1 bedroom-nest other-alias", self.hosts.read_text())

    def test_invalid_factory_and_unreadable_state_do_not_write(self):
        for name in ("IHA Thermostat", "!!!", "", "localhost", None):
            self.set_name(name)
            self.assertFalse(self.reconcile())
        self.state.write_text("{invalid")
        self.assertFalse(self.reconcile())
        self.run.assert_not_called()
        self.write.assert_not_called()

    def test_safe_slug_and_only_hostname_loopback_is_changed(self):
        self.assertEqual(host.hostname_for_name("  Bedroom / Näst ; `once` "), "bedroom-nast-once")
        self.assertLessEqual(len(host.hostname_for_name("a"*100)), 63)
        text = "127.0.0.1 localhost\n192.168.1.22 LivingroomClimate\n"
        self.assertEqual(host.updated_hosts(text, "LivingroomClimate", "bedroom"), text+"127.0.1.1\tbedroom\n")

    def test_failed_rename_rolls_back_hosts(self):
        self.set_name("Bedroom Nest")
        self.run.side_effect = subprocess.CalledProcessError(1, "hostnamectl")
        with self.assertRaises(subprocess.CalledProcessError):
            self.reconcile()
        self.assertEqual(self.hosts.read_text(), self.original)
