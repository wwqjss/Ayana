"""KANATA 升级兼容：required_checks 走配置；通用验证能力保留。"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana import health, verify_profiles
from ayana.business import prometheus_checks


class ConfigInjectionTests(unittest.TestCase):
    def tearDown(self):
        health.apply_required_checks({})

    def test_required_checks_from_config(self):
        cfg = {
            "host-a": [
                {
                    "object": "web",
                    "metric": "probe_success",
                    "selector": {"asset": "host-a", "service": "web"},
                    "freshness_sec": 90,
                }
            ]
        }
        out = health.apply_required_checks(cfg)
        self.assertIn("host-a", out)
        self.assertEqual(out["host-a"][0]["object"], "web")
        self.assertEqual(health.REQUIRED_CHECKS["host-a"][0]["freshness_sec"], 90)

    def test_required_checks_ignores_garbage(self):
        out = health.apply_required_checks({"x": "not-a-list", "y": [{"no": 1}]})
        # {"no":1} 仍有 object 空串，被保留但不报错；非法类型丢弃
        self.assertNotIn("x", out)

    def test_prometheus_checks_uses_injected_requirements(self):
        health.apply_required_checks(
            {
                "host-a": [
                    {
                        "object": "web",
                        "metric": "probe_success",
                        "selector": {"asset": "host-a", "service": "web"},
                        "freshness_sec": 120,
                    }
                ]
            }
        )

        class EmptyProm:
            async def query_range_vector(self, *a, **k):
                return []

        async def run():
            return await prometheus_checks(EmptyProm(), {"id": "host-a", "prom_asset": "host-a"})

        items, _ = asyncio.run(run())
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], "web")
        self.assertTrue(items[0]["required"])
        self.assertEqual(items[0]["source"], "prometheus")


class GenericCapabilityTests(unittest.TestCase):
    def test_service_restart_has_generic_profile(self):
        p = verify_profiles.profile_for_action(
            capability="service.restart", asset_id="any-host", object_id="any-svc"
        )
        self.assertIsNotNone(p)
        self.assertEqual(p.id, "svc.recover")
        self.assertEqual(p.expect, "up")

    def test_service_stop_profile(self):
        p = verify_profiles.profile_for_action(capability="service.stop")
        self.assertEqual(p.id, "svc.stop")

    def test_unknown_capability_still_blocked(self):
        self.assertIsNone(
            verify_profiles.profile_for_action(capability="shell.interactive")
        )

    def test_no_personal_asset_in_profiles(self):
        for prof in verify_profiles.PROFILES.values():
            blob = (prof.id + prof.name + str(prof.checks)).lower()
            for tok in ("nerv", "sora", "kanata", "frps", "hysteria"):
                self.assertNotIn(tok, blob)


if __name__ == "__main__":
    unittest.main()
