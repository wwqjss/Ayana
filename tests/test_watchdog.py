"""停滞工单巡检安全网：无进展即复核，绿证据自动收尾，无进展退避。"""

from __future__ import annotations

import unittest

from test_recovery_evidence import close_env, make_env

from ayana.db import now
from ayana.incidents import IncidentService
from ayana.watchdog import BACKOFF_FACTOR, FRUITLESS_LIMIT, Watchdog


class RecordingNotifier:
    def __init__(self):
        self.sent = []

    def enqueue(self, *, dedup_key, target, body, channel="qq", channel_id=""):
        self.sent.append({"dedup_key": dedup_key, "target": target, "body": body})
        return True


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp, self.db, self.incidents, self.prom, self.loop = make_env("none")
        self.addCleanup(close_env, self.tmp, self.db)
        self.notifier = RecordingNotifier()
        self.wd = Watchdog(self.db, self.incidents, notifier=self.notifier)

    def review_count(self):
        return self.db.query_one(
            "SELECT COUNT(*) AS n FROM events WHERE incident_id='inc1' AND type='watchdog_review'"
        )["n"]

    def test_fresh_incident_is_not_swept(self):
        self.assertEqual(self.wd.sweep(now_ts=now() + 10), [])
        self.assertEqual(self.review_count(), 0)

    def test_stalled_incident_is_reviewed_and_recovers_on_green_evidence(self):
        self.prom.verdict = "green"
        t = now() + 3700
        self.assertEqual(self.wd.sweep(now_ts=t), ["inc1"])
        inc = self.db.query_one("SELECT status,outcome FROM incidents WHERE id='inc1'")
        self.assertEqual((inc["status"], inc["outcome"]), ("resolved", "recovered"))
        self.assertEqual(self.review_count(), 1)

    def test_need_human_wait_confirm_closes_on_green_evidence(self):
        # 生产场景：timeout 转人工后证据转绿，巡检带证据自动收尾
        self.incidents.set_need_human("inc1", "recovery_evidence_timeout")
        self.prom.verdict = "green"
        self.wd.sweep(now_ts=now() + 3700)
        inc = self.db.query_one("SELECT status,outcome,need_human FROM incidents WHERE id='inc1'")
        self.assertEqual(inc["status"], "resolved")
        self.assertEqual(inc["outcome"], "recovered")

    def test_wait_noise_does_not_reset_staleness(self):
        t0 = now()
        for i in range(5):
            self.db.event(
                "recovery_claim_awaiting_evidence", "等待证据",
                incident_id="inc1", payload={"i": i},
            )
            self.db.execute("UPDATE events SET at=? WHERE id=last_insert_rowid()", (t0 + 3500 + i,))
        self.assertEqual(self.wd.sweep(now_ts=t0 + 3700), ["inc1"])

    def test_fruitless_rounds_backoff_and_notify_once(self):
        t0 = now()
        self.assertEqual(self.wd.sweep(now_ts=t0 + 3700), ["inc1"])  # round 1
        self.assertEqual(self.wd.sweep(now_ts=t0 + 3700 + 3700), ["inc1"])  # round 2
        self.assertEqual(self.wd.sweep(now_ts=t0 + 3700 + 7400), ["inc1"])  # round 3 → 提醒
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertIn("3 轮仍无进展", self.notifier.sent[0]["body"])
        backoff = self.db.query_one(
            "SELECT COUNT(*) AS n FROM events WHERE incident_id='inc1' AND type='watchdog_backoff'"
        )["n"]
        self.assertEqual(backoff, 1)
        # 退避：有效间隔 x4，短于它不再复核
        self.assertEqual(self.wd.sweep(now_ts=t0 + 3700 + 7400 + 3700), [])
        # 退避期满后复核，但不再重复提醒
        self.assertEqual(
            self.wd.sweep(now_ts=t0 + 3700 + 7400 + 3600 * BACKOFF_FACTOR + 100), ["inc1"]
        )
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.review_count(), FRUITLESS_LIMIT + 1)

    def test_interval_configurable(self):
        self.db.execute(
            "INSERT INTO agent_settings(key,value,updated_at,updated_by)"
            " VALUES('watchdog_interval_sec','7200',?,'test')",
            (now(),),
        )
        self.assertEqual(self.wd.interval_sec(), 7200.0)
        t0 = now()
        self.assertEqual(self.wd.sweep(now_ts=t0 + 3700), [])  # 7200 未到
        self.assertEqual(self.wd.sweep(now_ts=t0 + 7300), ["inc1"])
        # 越界值被夹紧
        self.db.execute("UPDATE agent_settings SET value='10' WHERE key='watchdog_interval_sec'")
        self.assertEqual(self.wd.interval_sec(), 300.0)


if __name__ == "__main__":
    unittest.main()
