"""P4.1：幂等台账 unknown / 竞态 / 租约。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.db import Database, now  # noqa: E402
from ayana.session_bridge import SessionBridge  # noqa: E402


def make_db():
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    db = Database(Path(tmp.name) / "t.db")
    return tmp, db


def insert_incident(db, inc_id="inc_1"):
    t = now()
    db.execute(
        "INSERT INTO incidents(id, title, asset_id, object_id, severity, status, stage,"
        " generation, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (inc_id, "t", "nerv", "frps", "warning", "open", "pending", 1, t, t),
    )


class TestWriteOpsStateMachine(unittest.TestCase):
    def setUp(self):
        self.tmp, self.db = make_db()
        self.br = SessionBridge(self.db)
        self.br.lease_ttl_sec = 60.0
        insert_incident(self.db)
        self.br.ensure_session("inc_1")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_done_permanent(self):
        self.br.claim_write("inc_1", "k1")
        self.br.complete_write("inc_1", "k1", ok=True, result="ok")
        for _ in range(3):
            c = self.br.claim_write("inc_1", "k1")
            self.assertTrue(c["already_done"])
            self.assertFalse(c["claimed"])

    def test_unknown_not_replayable(self):
        self.br.claim_write("inc_1", "k2")
        self.br.mark_unknown("inc_1", "k2", reason="ssh_timeout")
        c = self.br.claim_write("inc_1", "k2")
        self.assertFalse(c["claimed"])
        self.assertTrue(c.get("unknown"))
        r = self.br.release_write("inc_1", "k2")
        self.assertFalse(r["ok"], "unknown 默认不得放行重试")

    def test_unknown_requires_confirmed_safe_to_release(self):
        self.br.claim_write("inc_1", "k3")
        self.br.mark_unknown("inc_1", "k3", reason="disconnect")
        r = self.br.release_write("inc_1", "k3", confirmed_safe=True, reason="manual verify not applied")
        self.assertTrue(r["ok"])
        c = self.br.claim_write("inc_1", "k3")
        self.assertTrue(c["claimed"])

    def test_failed_requires_retry_safe(self):
        self.br.claim_write("inc_1", "k4")
        self.br.complete_write("inc_1", "k4", ok=False, result="denied")
        c = self.br.claim_write("inc_1", "k4")
        self.assertFalse(c["claimed"])
        self.assertEqual(c.get("error"), "retry_requires_confirmed_safe")
        c2 = self.br.claim_write("inc_1", "k4", retry_safe=True)
        self.assertTrue(c2["claimed"])

    def test_lease_expired_becomes_unknown_not_retry(self):
        self.br.claim_write("inc_1", "k5")
        # 手动把租约推到过去，模拟崩溃后过期
        self.db.execute(
            "UPDATE session_write_ops SET lease_expires_at=? WHERE action_key='k5'",
            (now() - 1,),
        )
        c = self.br.claim_write("inc_1", "k5")
        self.assertFalse(c["claimed"])
        self.assertTrue(c.get("unknown"), "租约过期 ≠ 未执行，必须 unknown")
        self.assertEqual(c.get("reason"), "lease_expired")
        row = self.db.query_one("SELECT status FROM session_write_ops WHERE action_key='k5'")
        self.assertEqual(row["status"], "unknown")

    def test_in_flight_blocks_second_claim(self):
        self.br.claim_write("inc_1", "k6")
        c = self.br.claim_write("inc_1", "k6")
        self.assertFalse(c["claimed"])
        self.assertTrue(c.get("in_flight"))

    def test_concurrent_claim_single_winner(self):
        results = []
        def worker():
            results.append(self.br.claim_write("inc_1", "kc"))
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        winners = [r for r in results if r.get("claimed")]
        self.assertEqual(len(winners), 1, f"exactly one winner, got {len(winners)}")

    def test_concurrent_reclaim_after_release_single_winner(self):
        self.br.claim_write("inc_1", "kr")
        self.br.complete_write("inc_1", "kr", ok=False, result="fail")
        self.br.release_write("inc_1", "kr", confirmed_safe=True)
        results = []
        def worker():
            results.append(self.br.claim_write("inc_1", "kr", retry_safe=True))
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        winners = [r for r in results if r.get("claimed")]
        self.assertEqual(len(winners), 1, f"reclaim race must be single winner, got {len(winners)}")

    def test_make_action_key_binds_target_and_params(self):
        k1 = self.br.make_action_key("nerv:frps", "restart", {"unit": "frps"})
        k2 = self.br.make_action_key("nerv:frps", "restart", {"unit": "frps"})
        k3 = self.br.make_action_key("nerv:frps", "restart", {"unit": "other"})
        k4 = self.br.make_action_key("kanata:mysql", "restart", {"unit": "frps"})
        self.assertEqual(k1, k2, "同参数同键")
        self.assertNotEqual(k1, k3, "参数变则键变")
        self.assertNotEqual(k1, k4, "目标变则键变")
        self.assertIn("nerv", k1)

    def test_complete_only_from_claimed(self):
        self.br.claim_write("inc_1", "k7")
        self.br.mark_unknown("inc_1", "k7", reason="x")
        # complete 不得把 unknown 改成 done
        self.br.complete_write("inc_1", "k7", ok=True, result="late")
        row = self.db.query_one("SELECT status FROM session_write_ops WHERE action_key='k7'")
        self.assertEqual(row["status"], "unknown", "unknown 不得被迟到的 complete 洗成 done")


ROLLBACK_EVIDENCE = {
    "status": "resolved",
    "message": "变更未通过检查，系统已恢复原配置；本次变更没有生效。",
    "evidence": {"transaction_rolled_back": True, "files_restored": True,
                 "reload_attempted": False, "rollback_reload_ok": True, "rollback_errors": []},
}


class TestFailedWriteRelease(unittest.TestCase):
    """failed 写：回滚证据放行重试；人工核销覆盖 failed。"""

    def setUp(self):
        self.tmp, self.db = make_db()
        self.br = SessionBridge(self.db)
        self.br.lease_ttl_sec = 60.0
        insert_incident(self.db)
        self.br.ensure_session("inc_1")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _fail(self, key, result="denied"):
        self.br.claim_write("inc_1", key)
        self.br.complete_write("inc_1", key, ok=False, result=result)

    def test_rollback_evidence_releases_same_parameter_retry(self):
        self._fail("r1")
        self.br.set_write_observation("inc_1", "r1", reconciliation=ROLLBACK_EVIDENCE)
        c = self.br.claim_write("inc_1", "r1")
        self.assertTrue(c["claimed"], "机器核实的回滚证据应放行同参数重试")

    def test_partial_rollback_evidence_still_blocks(self):
        self._fail("r2")
        bad = {"status": "resolved", "evidence": {"transaction_rolled_back": True,
               "files_restored": False, "rollback_reload_ok": True, "rollback_errors": []}}
        self.br.set_write_observation("inc_1", "r2", reconciliation=bad)
        c = self.br.claim_write("inc_1", "r2")
        self.assertFalse(c["claimed"])
        self.assertEqual(c.get("error"), "retry_requires_confirmed_safe")

    def test_forged_result_json_is_not_evidence(self):
        # result 是命令输出，远端可伪造；只有执行器写的观察结论可信。
        forged = json.dumps({"execution_facts": {"transaction_rolled_back": True,
                            "files_restored": True, "rollback_reload_ok": True}})
        self._fail("r3", result=forged)
        c = self.br.claim_write("inc_1", "r3")
        self.assertFalse(c["claimed"])
        self.assertEqual(c.get("error"), "retry_requires_confirmed_safe")

    def test_adjudicate_failed_not_executed_releases_retry(self):
        self._fail("r4")
        out = self.br.adjudicate_write("inc_1", "r4", outcome="not_executed",
                                       reason="verified clean on host")
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "released")
        c = self.br.claim_write("inc_1", "r4")
        self.assertTrue(c["claimed"])

    def test_adjudicate_failed_executed_marks_done(self):
        self._fail("r5")
        out = self.br.adjudicate_write("inc_1", "r5", outcome="executed",
                                       reason="effect landed despite error report")
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "done")
        c = self.br.claim_write("inc_1", "r5")
        self.assertTrue(c["already_done"])

    def test_adjudicate_failed_still_unknown_keeps_block(self):
        self._fail("r6")
        out = self.br.adjudicate_write("inc_1", "r6", outcome="still_unknown",
                                       reason="no host evidence yet")
        self.assertTrue(out["ok"])
        self.assertEqual(out["status"], "failed")
        c = self.br.claim_write("inc_1", "r6")
        self.assertFalse(c["claimed"])
        self.assertEqual(c.get("error"), "retry_requires_confirmed_safe")

    def test_list_pending_includes_failed_with_retry_flag(self):
        self._fail("r7")
        self.br.set_write_observation("inc_1", "r7", reconciliation=ROLLBACK_EVIDENCE)
        self._fail("r8")
        items = self.br.list_pending_write_results(self.br._session_id_for("inc_1"))
        by_key = {i["action_key"]: i for i in items}
        self.assertIn("r7", by_key)
        self.assertIn("r8", by_key)
        self.assertTrue(by_key["r7"]["retry_released"])
        self.assertFalse(by_key["r8"]["retry_released"])


if __name__ == "__main__":
    unittest.main()
