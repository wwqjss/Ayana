"""system_health_ratio：唯一分数 + MAGI 分项拆解。"""
from __future__ import annotations

import unittest

from ayana.health import system_health_ratio


class SystemHealthRatioTest(unittest.TestCase):
    def test_empty_shows_dash(self):
        h = system_health_ratio()
        self.assertIsNone(h["ratio"])
        self.assertEqual(h["label"], "—")
        self.assertEqual(h["total"], 0)
        for s in h["sources"]:
            self.assertEqual(s["state"], "na")

    def test_single_score_not_three(self):
        h = system_health_ratio(
            metric_items=[{"state": "healthy"}] * 12 + [{"state": "unhealthy"}] * 2,
            check_items=[{"state": "ok"}] * 3,
            alert_items=[],
        )
        # 15/17
        self.assertEqual(h["healthy"], 15)
        self.assertEqual(h["total"], 17)
        self.assertAlmostEqual(h["ratio"], round(15 * 100 / 17, 1))
        # 分项加总 = 主分数
        self.assertEqual(sum(s["healthy"] for s in h["sources"]), h["healthy"])
        self.assertEqual(sum(s["total"] for s in h["sources"]), h["total"])

    def test_unknown_not_healthy(self):
        h = system_health_ratio(metric_items=[{"state": "unknown"}, {"state": "collect_error"}, {"state": "healthy"}])
        self.assertEqual(h["healthy"], 1)
        self.assertEqual(h["total"], 3)

    def test_zero_total_source_excluded(self):
        h = system_health_ratio(check_items=[{"state": "ok"}, {"state": "bad"}])
        self.assertEqual(h["total"], 2)
        self.assertEqual(h["healthy"], 1)
        self.assertEqual(h["sources"][2]["state"], "na")

    def test_firing_alerts_drag_score(self):
        h = system_health_ratio(
            metric_items=[{"state": "healthy"}] * 5,
            alert_items=[{"state": "unhealthy"}] * 2,
        )
        self.assertEqual(h["healthy"], 5)
        self.assertEqual(h["total"], 7)
        self.assertLess(h["ratio"], 100)
        self.assertEqual(h["sources"][2]["healthy"], 0)
        self.assertEqual(h["sources"][2]["total"], 2)

    def test_full_green(self):
        h = system_health_ratio(
            metric_items=[{"state": "healthy"}],
            check_items=[{"state": "ok"}],
        )
        self.assertEqual(h["ratio"], 100.0)
        self.assertEqual(h["label"], "100%")
        self.assertEqual(h["color"], "ok")

    def test_host_basic_resources_enter_the_score(self):
        h = system_health_ratio(host_items=[{"state": "ok"}] * 7)
        self.assertEqual(h["healthy"], 7)
        self.assertEqual(h["total"], 7)
        self.assertEqual(h["label"], "100%")
        metrics = next(s for s in h["sources"] if s["key"] == "metrics")
        self.assertEqual((metrics["healthy"], metrics["total"]), (7, 7))
        self.assertEqual(sum(s["healthy"] for s in h["sources"]), h["healthy"])
        self.assertEqual(sum(s["total"] for s in h["sources"]), h["total"])

    def test_host_warn_bad_partial_and_collect_error_count_but_not_healthy(self):
        h = system_health_ratio(host_items=[
            {"state": "ok"}, {"state": "warn"}, {"state": "bad"},
            {"state": "partial_no_data"}, {"state": "collect_error"},
        ])
        self.assertEqual(h["healthy"], 1)
        self.assertEqual(h["total"], 5)

    def test_unobserved_hosts_stay_out_of_the_denominator(self):
        h = system_health_ratio(host_items=[
            {"state": "ok"}, {"state": "no_data"}, {"state": "not_configured"}, {"state": "not_enabled"},
        ])
        self.assertEqual(h["healthy"], 1)
        self.assertEqual(h["total"], 1)
        self.assertEqual(h["ratio"], 100.0)

    def test_hosts_mix_with_monitor_items_and_alerts(self):
        h = system_health_ratio(
            metric_items=[{"state": "healthy"}, {"state": "unhealthy"}],
            host_items=[{"state": "ok"}, {"state": "bad"}, {"state": "no_data"}],
            alert_items=[{"state": "unhealthy"}],
        )
        # metrics 2/4（探测 1/2 + 主机 1/2）+ alerts 0/1
        self.assertEqual(h["healthy"], 2)
        self.assertEqual(h["total"], 5)
        self.assertEqual(sum(s["healthy"] for s in h["sources"]), h["healthy"])
        self.assertEqual(sum(s["total"] for s in h["sources"]), h["total"])


if __name__ == "__main__":
    unittest.main()
