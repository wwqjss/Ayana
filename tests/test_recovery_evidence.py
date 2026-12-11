"""恢复语义：告警全部 resolved（AM 明确恢复或拉取兜底）即 recovered；人工关闭 ≠ recovered。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.alertmanager import AlertIngest
from ayana.db import Database, now
from ayana.incidents import IncidentService


def make_asset(db, aid):
    """登记资产：未登记资产的告警不进事件。"""
    db.execute(
        "INSERT INTO assets(id,display_name,read_alias,write_alias,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?)",
        (aid, aid, aid, aid + "-exec", now(), now()),
    )


def make_episode(db, inc_id, *, ep_id, status="firing", alertname="TargetDown",
                 asset="host-a", object_id="web", first_seen=None):
    db.execute(
        "INSERT INTO alert_episodes(id, source_id, fingerprint, starts_at_norm, alertname,"
        " asset_id, object_id, status, source_state, source_health, first_seen, last_seen,"
        " labels_json, incident_id)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ep_id, "am", ep_id, first_seen or now(), alertname, asset, object_id,
         status, "observed", "ok", first_seen or now(), now(), "{}", inc_id),
    )


def make_incident(db, inc_id, *, status="open", generation=1):
    db.execute(
        "INSERT INTO incidents(id, title, asset_id, object_id, severity, status, stage,"
        " summary, generation, outcome, created_at, updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (inc_id, "t", "host-a", "web", "warning", status, "pending", "",
         generation, "", now(), now()),
    )


class RecoveryFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        self.inc = IncidentService(self.db)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.close)
        make_asset(self.db, "host-a")

    def _incident(self, inc_id="inc1"):
        return self.db.query_one("SELECT * FROM incidents WHERE id=?", (inc_id,))

    def test_all_resolved_recovers(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved")
        self.inc.on_episode_resolved("ep1")
        inc = self._incident()
        self.assertEqual((inc["status"], inc["outcome"]), ("resolved", "recovered"))
        ev = self.db.query_one(
            "SELECT * FROM events WHERE incident_id='inc1' AND type='incident_resolved'")
        self.assertIsNotNone(ev)
        body = json.loads(ev["payload_json"] or "{}").get("body") or ""
        self.assertIn("已恢复", body)

    def test_still_firing_blocks_recovery(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved")
        make_episode(self.db, "inc1", ep_id="ep2", status="firing", object_id="db")
        self.inc.on_episode_resolved("ep1")
        inc = self._incident()
        self.assertEqual(inc["status"], "open")

    def test_recovery_event_recorded_once_per_generation(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved")
        self.inc.on_episode_resolved("ep1")
        self.inc.on_episode_resolved("ep1")
        n = self.db.query_one(
            "SELECT COUNT(*) AS n FROM events WHERE incident_id='inc1' AND type='incident_resolved'")
        self.assertEqual(int(n["n"]), 1)

    def test_zombie_not_seen_converges_on_explicit_resolve(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved", first_seen=now() - 30)
        make_episode(self.db, "inc1", ep_id="epz", status="firing", first_seen=now() - 60)
        self.db.execute(
            "UPDATE alert_episodes SET source_state='not_seen' WHERE id='epz'")
        self.inc.on_episode_resolved("ep1")
        inc = self._incident()
        self.assertEqual((inc["status"], inc["outcome"]), ("resolved", "recovered"))

    def test_reconcile_recovers_when_nothing_firing(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved")
        res = self.inc.reconcile("inc1")
        self.assertTrue(res["ok"])
        inc = self._incident()
        self.assertEqual((inc["status"], inc["outcome"]), ("resolved", "recovered"))

    def test_reconcile_keeps_open_while_firing(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="firing")
        res = self.inc.reconcile("inc1")
        self.assertEqual(res["status"], "open")

    def test_refire_reopens_with_new_generation(self):
        make_incident(self.db, "inc1", status="resolved", generation=2)
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved")
        ep2 = {"id": "ep2", "asset_id": "host-a", "object_id": "web",
               "alertname": "TargetDown", "labels_json": "{}",
               "problem_family": "", "canonical_object": "",
               "source_state": "observed", "source_health": "ok"}
        self.db.execute(
            "INSERT INTO alert_episodes(id, source_id, fingerprint, starts_at_norm, alertname,"
            " asset_id, object_id, status, source_state, source_health, first_seen, last_seen,"
            " labels_json, incident_id)"
            " VALUES('ep2','am','ep2',?, 'TargetDown','host-a','web','firing','observed','ok',?,?,'{}','')",
            (now(), now(), now()),
        )
        inc_id = self.inc.upsert_from_episode("ep2")
        self.assertEqual(inc_id, "inc1")
        inc = self._incident()
        self.assertEqual(inc["status"], "open")
        self.assertEqual(int(inc["generation"]), 3)

    def test_manual_close_is_not_recovered(self):
        make_incident(self.db, "inc1")
        make_episode(self.db, "inc1", ep_id="ep1", status="firing")
        res = self.inc.close_manual("inc1", "误报")
        self.assertTrue(res["ok"])
        inc = self._incident()
        self.assertEqual((inc["status"], inc["outcome"]), ("closed", "closed_unverified"))

    def test_closed_not_rewritten_to_recovered(self):
        make_incident(self.db, "inc1", status="closed")
        make_episode(self.db, "inc1", ep_id="ep1", status="resolved")
        self.inc.on_episode_resolved("ep1")
        inc = self._incident()
        self.assertEqual(inc["status"], "closed")

    def test_old_generation_resolve_does_not_close_new_failure(self):
        make_incident(self.db, "inc1", generation=2)
        make_episode(self.db, "inc1", ep_id="ep_old", status="resolved",
                     first_seen=now() - 3600)
        self.db.execute(
            "INSERT INTO events(incident_id, at, type, title, payload_json)"
            " VALUES('inc1', ?, 'generation_bumped', 'g', ?)",
            (now() - 100, json.dumps({"generation": 2})),
        )
        self.inc.on_episode_resolved("ep_old")
        inc = self._incident()
        self.assertEqual(inc["status"], "open")


class AbsenceResolveTests(unittest.TestCase):
    """拉取模式兜底：AM 健康且持续缺席 → 判定恢复（与 webhook resolved 同语义）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        self.inc = IncidentService(self.db)
        self.ingest = AlertIngest(self.db, incidents=self.inc, notifier=None)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.close)
        make_asset(self.db, "gw")

    @staticmethod
    def _alert():
        return {
            "status": "active",
            "labels": {"alertname": "NodeDown", "asset": "gw",
                       "instance": "192.168.3.51:9100"},
            "annotations": {},
            "startsAt": "2026-12-08T09:15:10Z",
        }

    def _episode(self):
        return self.db.query_one("SELECT * FROM alert_episodes")

    def _incident(self):
        return self.db.query_one("SELECT * FROM incidents")

    def test_absence_past_grace_resolves_and_recovers(self):
        self.ingest.reconcile([self._alert()], source_ok=True)
        ep = self._episode()
        self.assertEqual(ep["status"], "firing")
        # 模拟 AM 已 5 分钟没再报告它
        self.db.execute("UPDATE alert_episodes SET last_seen=? WHERE id=?",
                        (now() - 300, ep["id"]))
        res = self.ingest.reconcile([], source_ok=True)
        self.assertEqual(res["resolved_by_absence"], 1)
        self.assertEqual((self._episode()["status"], self._episode()["source_state"]),
                         ("resolved", "resolved"))
        inc = self._incident()
        self.assertEqual((inc["status"], inc["outcome"]), ("resolved", "recovered"))
        ev = self.db.query_one(
            "SELECT * FROM events WHERE type='alert_resolved' AND episode_id=?", (ep["id"],))
        self.assertIsNotNone(ev)
        self.assertIn("reconcile_absence", ev["payload_json"])

    def test_absence_within_grace_stays_open(self):
        self.ingest.reconcile([self._alert()], source_ok=True)
        res = self.ingest.reconcile([], source_ok=True)
        self.assertEqual(res["not_seen"], 1)
        self.assertEqual(res["resolved_by_absence"], 0)
        self.assertEqual((self._episode()["status"], self._episode()["source_state"]),
                         ("firing", "not_seen"))
        self.assertEqual(self._incident()["status"], "open")

    def test_unavailable_source_never_resolves(self):
        self.ingest.reconcile([self._alert()], source_ok=True)
        self.db.execute("UPDATE alert_episodes SET last_seen=?", (now() - 300,))
        self.ingest.reconcile([], source_ok=False)
        self.assertEqual(self._episode()["status"], "firing")

    def test_seen_non_firing_state_resolves(self):
        self.ingest.reconcile([self._alert()], source_ok=True)
        resolved = dict(self._alert())
        resolved["status"] = {"state": "resolved"}
        self.ingest.reconcile([resolved], source_ok=True)
        self.assertEqual(self._episode()["status"], "resolved")
        inc = self._incident()
        self.assertEqual((inc["status"], inc["outcome"]), ("resolved", "recovered"))

    def test_quarantine_not_auto_resolved(self):
        self.ingest.reconcile([self._alert()], source_ok=True)
        self.db.execute(
            "UPDATE alert_episodes SET last_seen=?, source_state='quarantine' WHERE id=?",
            (now() - 300, self._episode()["id"]))
        res = self.ingest.reconcile([], source_ok=True)
        self.assertEqual(res["resolved_by_absence"], 0)
        self.assertEqual(self._episode()["status"], "firing")


if __name__ == "__main__":
    unittest.main()
