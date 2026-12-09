"""Monitoring address resolution from asset fields (no network, no SSH)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.web import WebApp


class TestAssetMonitorHost(unittest.TestCase):
    def setUp(self):
        self.app = WebApp.__new__(WebApp)

    def test_monitor_host_then_asset_host_take_precedence(self):
        asset = {"id": "yomi", "monitor_host": " monitor.example ", "host": "asset.example"}
        self.assertEqual(self.app._asset_monitor_host(asset), "monitor.example")
        asset["monitor_host"] = "   "
        self.assertEqual(self.app._asset_monitor_host(asset), "asset.example")

    def test_no_configured_source_returns_empty_host(self):
        self.assertEqual(self.app._asset_monitor_host({"id": "yomi", "host": ""}), "")
        self.assertEqual(self.app._asset_monitor_host({"id": "yomi"}), "")


if __name__ == "__main__":
    unittest.main()
