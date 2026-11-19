"""首页 Agent 六态：只认任务/动作/工单事实，remote_status 不算在跑。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ayana.agent_state import compute_agent_state
from ayana.db import Database, now


class AgentStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.addCleanup(self.db.close)

    def state(self, **kwargs):
        return compute_agent_state(self.db, **kwargs)

    def add_incident(self, inc_id="inc1", *, need_human=0, reason="", status="open"):
        t = now()
        self.db.execute(
            "INSERT INTO incidents(id,title,asset_id,object_id,status,stage,need_human,"
            " need_human_reason,generation,created_at,updated_at)"
            " VALUES(?,?,'a','o',?,'pending',?,?,1,?,?)",
            (inc_id, "t", status, need_human, reason, t, t),
        )

    def add_session(self, sid="s1", *, status="open", remote_status="none"):
        t = now()
        self.db.execute(
            "INSERT INTO duty_sessions(id,title,origin,status,remote_status,created_at,updated_at,last_activity_at)"
            " VALUES(?, 't', 'auto', ?, ?, ?, ?, ?)",
            (sid, status, remote_status, t, t, t),
        )

    def test_idle_by_default(self):
        self.assertEqual(self.state()["state"], "idle")

    def test_disabled_when_autonomy_off(self):
        self.add_incident(need_human=1, reason="recovery_evidence_timeout")
        st = self.state(autonomy_enabled=False)
        self.assertEqual(st["state"], "disabled")
        self.assertEqual(st["cls"], "dim")

    def test_running_job_marks_executing(self):
        self.add_incident()
        self.db.execute(
            "INSERT INTO investigation_jobs(incident_id,generation,status) VALUES('inc1',1,'running')"
        )
        st = self.state()
        self.assertEqual(st["state"], "running")
        self.assertEqual(st["cls"], "info")

    def test_proposed_action_marks_awaiting_approval(self):
        self.add_incident()
        t = now()
        self.db.execute(
            "INSERT INTO actions(id,incident_id,asset_id,object_id,capability,state,created_at)"
            " VALUES('act1','inc1','a','o','service.restart','proposed',?)",
            (t,),
        )
        st = self.state()
        self.assertEqual(st["state"], "awaiting_approval")
        self.assertEqual(st["cls"], "warn")

    def test_need_human_marks_blocked(self):
        self.add_incident(need_human=1, reason="recovery_evidence_timeout")
        st = self.state()
        self.assertEqual(st["state"], "blocked")
        self.assertEqual(st["cls"], "block")

    def test_unknown_write_result_marks_blocked(self):
        t = now()
        self.db.execute(
            "INSERT INTO session_write_ops(id,incident_id,action_key,status,created_at,updated_at)"
            " VALUES('w1','inc1','k','unknown',?,?)",
            (t, t),
        )
        self.assertEqual(self.state()["state"], "blocked")

    def test_broken_runtime_marks_faulted(self):
        self.add_session(remote_status="error")
        self.assertEqual(self.state()["state"], "faulted")

    def test_stale_error_history_does_not_fake_fault(self):
        # 久未活动且无未结工单的遗留 error 状态不算现行异常
        self.add_session(remote_status="error")
        self.db.execute(
            "UPDATE duty_sessions SET last_activity_at=? WHERE id='s1'",
            (now() - 30 * 86400,),
        )
        self.assertEqual(self.state()["state"], "idle")

    def test_released_session_with_stale_active_is_not_running(self):
        # 回归：视图已释放、remote_status 停在 active 不得判执行中
        self.add_session(remote_status="active")
        self.db.execute(
            "INSERT INTO agent_runtime_bindings(session_id,released_at)"
            " VALUES('s1', ?)",
            (now(),),
        )
        self.assertEqual(self.state()["state"], "idle")

    def test_precedence_disabled_faulted_approval_blocked_running(self):
        self.add_incident(need_human=1, reason="recovery_evidence_timeout")
        self.db.execute(
            "INSERT INTO investigation_jobs(incident_id,generation,status) VALUES('inc1',1,'running')"
        )
        self.assertEqual(self.state()["state"], "blocked")  # blocked > running
        t = now()
        self.db.execute(
            "INSERT INTO actions(id,incident_id,asset_id,object_id,capability,state,created_at)"
            " VALUES('act1','inc1','a','o','x','proposed',?)",
            (t,),
        )
        self.assertEqual(self.state()["state"], "awaiting_approval")  # approval > blocked
        self.add_session(remote_status="error")
        self.assertEqual(self.state()["state"], "faulted")  # faulted > approval
        self.assertEqual(self.state(autonomy_enabled=False)["state"], "disabled")  # disabled 优先


if __name__ == "__main__":
    unittest.main()
