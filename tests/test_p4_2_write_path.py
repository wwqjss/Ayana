"""P4.2：统一写路径、分类防绕过、未知结果。"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.db import Database, now  # noqa: E402
from ayana.mcp_tools import OpsContext, OpsTools  # noqa: E402
from ayana.msgentry import classify_shell_command  # noqa: E402
from ayana.ntsafe import NTResult  # noqa: E402
from ayana.session_bridge import SessionBridge  # noqa: E402


def make_db():
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    db = Database(Path(tmp.name) / "t.db")
    return tmp, db


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.result = NTResult(ok=True, output="ok", returncode=0, mode="exec")

    async def exec_shell(self, asset_id, command, timeout=None, *, channel="write"):
        self.calls.append((asset_id, command, channel))
        return self.result


class TestClassifyShell(unittest.TestCase):
    def test_nginx_diagnostics_and_harmless_output_redirection(self):
        for cmd in (
            "nginx -v",
            "nginx -V 2>&1",
            "systemctl is-active nginx 2>&1",
            "ss -lntp 2>/dev/null | head -30",
            "ss -lntp 2>/dev/null | head -n 30",
            "which nginx; nginx -v 2>&1; systemctl is-active nginx 2>&1; ss -lntp 2>/dev/null | head -30",
        ):
            with self.subTest(command=cmd):
                self.assertEqual(classify_shell_command(cmd), "read")

    def test_diagnostic_chain_validates_every_command_and_redirection(self):
        for cmd in (
            "which nginx; touch /tmp/x",
            "which nginx; some_custom_tool --do",
            "which nginx; nginx -s reload 2>&1",
            "which nginx; systemctl restart nginx 2>&1",
            "which nginx; ss -K 2>/dev/null",
            "ss -lntp 2>/dev/null | tee /tmp/x",
            "ss -lntp 2>/dev/null | head -30 /etc/passwd",
            "systemctl is-active nginx 2>/tmp/output",
            "systemctl is-active nginx 2>>/tmp/output",
            "systemctl is-active nginx 2>&3",
            "systemctl is-active nginx 3>&1",
            "systemctl is-active nginx </etc/passwd",
            "nginx -v $(touch /tmp/x) 2>&1",
            "nginx -v `touch /tmp/x` 2>&1",
            "which nginx & touch /tmp/x",
            "which nginx\ntouch /tmp/x",
            "ss -lntp 2>/dev/null | head -30;",
            "ss -lntp 2>/dev/null | head -30; date -s 2026-01-01",
        ):
            with self.subTest(command=cmd):
                self.assertNotEqual(classify_shell_command(cmd), "read")

    def test_reads(self):
        for cmd in (
            "uptime",
            "df -h",
            "systemctl status frps",
            "systemctl is-active frps",
            "journalctl -u frps -n 20",
            "ss -lnt",
            "cat /etc/os-release",
        ):
            self.assertEqual(classify_shell_command(cmd), "read", cmd)

    def test_writes(self):
        for cmd in (
            "systemctl restart frps",
            "systemctl stop frps",
            "rm -rf /tmp/x",
            "chmod 644 /etc/hosts",
            "echo hi > /tmp/x",
            "cat f >> /tmp/x",
            "sed -i s/a/b/ /etc/conf",
            "docker restart nginx",
            "kill 123",
            "sudo systemctl reload nginx",
        ):
            self.assertEqual(classify_shell_command(cmd), "write", cmd)

    def test_unknown_defaults_not_read(self):
        self.assertEqual(classify_shell_command("some_custom_tool --do"), "unknown")
        self.assertEqual(classify_shell_command(""), "unknown")

    def test_pipe_cannot_smuggle_write_as_read(self):
        # 管道/重定向结构 → write/unknown，不得当 read
        cls = classify_shell_command("cat /etc/passwd | tee /tmp/x")
        self.assertIn(cls, ("write", "unknown"))
        cls2 = classify_shell_command("ls; rm -rf /")
        self.assertIn(cls2, ("write", "unknown"))

    def test_mutation_args_on_read_looking_programs_are_not_read(self):
        # 程序名在历史读白名单里，不代表任意参数都只读：
        # date --set / curl -X DELETE / ip link set 必须挡住（GPTAstra 复现项）。
        for cmd in (
            "date --set=2026-01-01",
            "date -s 2026-01-01",
            "curl -q -X DELETE http://example.com/x",
            "curl -q -X POST http://example.com/x",
            "curl -q -T /etc/passwd http://example.com/x",
            "ip link set eth0 down",
            "ip addr add 10.0.0.1/24 dev eth0",
            "ip route add default via 10.0.0.1",
            "ip addr del 10.0.0.1/24 dev eth0",
            "ip netns exec default reboot",
            "wget http://example.com/x -O /tmp/x",
            "ifconfig eth0 down",
            "ifconfig eth0 10.0.0.1",
        ):
            with self.subTest(command=cmd):
                self.assertNotEqual(classify_shell_command(cmd), "read")

    def test_read_forms_of_same_programs_still_read(self):
        for cmd in (
            "date",
            "date -u",
            "date --iso-8601=seconds",
            "curl -q -fsS https://example.com/health",
            "curl -q -I https://example.com/health",
            "ip addr show",
            "ip link show",
            "ip route show",
            "ip route get 1.1.1.1",
            "ip -s link show",
            "ifconfig",
            "ifconfig -a",
        ):
            with self.subTest(command=cmd):
                self.assertEqual(classify_shell_command(cmd), "read", cmd)


class TestMcpControlledWrite(unittest.TestCase):
    def setUp(self):
        self.tmp, self.db = make_db()
        # 本组用例验证写路径机制（claim/审计/幂等）；默认自主执行，审批由会话档位决定
        self.transport = FakeTransport()
        self.bridge = SessionBridge(self.db)
        self.tools = OpsTools(
            OpsContext(
                transport=self.transport,
                prom=MagicMock(),
                incidents=MagicMock(),
                knowledge=MagicMock(),
                db=self.db,
                session_bridge=self.bridge,
            )
        )

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_read_channel_rejects_write_command(self):
        with self.assertRaises(Exception) as cm:
            asyncio.run(
                self.tools.call(
                    "host.exec",
                    {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "read"},
                )
            )
        self.assertIn("classified=write", str(cm.exception))
        self.assertEqual(getattr(cm.exception, "code", ""), "write_not_allowed_on_read_channel")
        self.assertEqual(self.transport.calls, [])

    def test_read_channel_allows_read_command(self):
        out = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "uptime", "channel": "read"},
            )
        )
        self.assertTrue(out["ok"])
        self.assertEqual(out.get("classified"), "read")

    def test_read_channel_accepts_nginx_diagnostic_chain(self):
        command = "which nginx; nginx -v 2>&1; systemctl is-active nginx 2>&1; ss -lntp 2>/dev/null | head -30"
        out = asyncio.run(self.tools.call("host.exec", {"asset_id": "romi", "command": command, "channel": "read"}))
        self.assertTrue(out["ok"])
        self.assertEqual(out["classified"], "read")
        self.assertEqual(self.transport.calls, [("romi", command, "read")])

    def test_automatic_readonly_still_rejects_compound_diagnostics(self):
        self.tools.ctx.readonly = True
        command = "which nginx; nginx -v 2>&1; systemctl is-active nginx 2>&1; ss -lntp 2>/dev/null | head -30"
        with self.assertRaises(Exception) as cm:
            asyncio.run(self.tools.call("host.exec", {"asset_id": "romi", "command": command, "channel": "read"}))
        self.assertEqual(getattr(cm.exception, "code", ""), "readonly_mode_rejects_write")
        self.assertEqual(self.transport.calls, [])

    def test_write_goes_through_claim_and_audit(self):
        out = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        self.assertTrue(out["ok"])
        self.assertEqual(out.get("exec_state"), "success")
        self.assertTrue(out.get("action_key"))
        self.assertTrue(self.bridge.is_write_done("_mcp_", out["action_key"]))
        # 二次相同写被幂等拦住
        out2 = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        self.assertFalse(out2["ok"])
        self.assertEqual(out2.get("error"), "idempotent_block")

    def test_unknown_result_not_done(self):
        self.transport.result = NTResult(
            ok=False, output="timeout", returncode=-1, timed_out=True
        )
        out = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        self.assertEqual(out.get("exec_state"), "unknown")
        key = out.get("action_key")
        self.assertFalse(self.bridge.is_write_done("_mcp_", key))
        # unknown 不可自动重放
        again = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        self.assertFalse(again["ok"])
        self.assertEqual(again.get("error"), "idempotent_block")

    def test_audit_written_for_writes(self):
        asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        row = self.db.query_one(
            "SELECT * FROM audit_log WHERE entry='mcp_host_exec_write'"
        )
        self.assertIsNotNone(row)

    def test_different_command_different_key(self):
        a = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        b = asyncio.run(
            self.tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl reload frps", "channel": "write"},
            )
        )
        self.assertTrue(a["ok"] and b["ok"])
        self.assertNotEqual(a["action_key"], b["action_key"])

    def test_per_action_approval_is_retired(self):
        # PERM-06：逐动作人工审批已删除；写直接走审计+unknown
        from ayana.duty_session import DutySessionManager

        duty = DutySessionManager(self.db)
        sid = duty.create(origin="manual")["session_id"]
        duty.set_runtime_state(sid, "idle")
        self.db.execute(
            "UPDATE duty_sessions SET access_mode='readwrite', approval_mode='manual' WHERE id=?",
            (sid,),
        )
        tools = self.tools._with_authority(sid)
        out = asyncio.run(
            tools.call(
                "host.exec",
                {"asset_id": "nerv", "command": "systemctl restart frps", "channel": "write"},
            )
        )
        self.assertNotEqual(out.get("error"), "approval_required")
        self.assertTrue(self.transport.calls)
        self.assertTrue(out.get("action_key"))


class TestReadChannelCannotSmuggleWrites(unittest.TestCase):
    """读通道不得绕过写管控：分类兜底收紧 + 最终派发点会话状态检查。"""

    def setUp(self):
        self.tmp, self.db = make_db()
        self.transport = FakeTransport()
        self.bridge = SessionBridge(self.db)
        self.tools = OpsTools(
            OpsContext(
                transport=self.transport,
                prom=MagicMock(),
                incidents=MagicMock(),
                knowledge=MagicMock(),
                db=self.db,
                session_bridge=self.bridge,
            )
        )

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_read_channel_rejects_mutation_looking_commands(self):
        for cmd in (
            "ip link set eth0 down",
            "curl -q -X DELETE http://example.com/x",
            "date --set=2026-01-01",
            "wget http://example.com/x -O /tmp/x",
        ):
            with self.subTest(command=cmd):
                with self.assertRaises(Exception) as cm:
                    asyncio.run(
                        self.tools.call(
                            "host.exec",
                            {"asset_id": "nerv", "command": cmd, "channel": "read"},
                        )
                    )
                self.assertEqual(getattr(cm.exception, "code", ""), "write_not_allowed_on_read_channel")
        self.assertEqual(self.transport.calls, [])

    def test_paused_session_blocks_read_dispatch(self):
        from ayana.duty_session import DutySessionManager

        duty = DutySessionManager(self.db)
        sid = duty.create(origin="manual")["session_id"]
        duty.set_runtime_state(sid, "idle")
        self.db.execute("UPDATE duty_sessions SET paused_at=? WHERE id=?", (now(), sid))
        tools = self.tools._with_authority(sid)
        with self.assertRaises(Exception) as cm:
            asyncio.run(
                tools.call(
                    "host.exec",
                    {"asset_id": "nerv", "command": "uptime", "channel": "read"},
                )
            )
        self.assertEqual(getattr(cm.exception, "code", ""), "session_paused")
        self.assertEqual(self.transport.calls, [])

    def test_ram_query_rejects_write_action(self):
        self.tools.ctx.ram = MagicMock()
        with self.assertRaises(Exception) as cm:
            asyncio.run(
                self.tools.call(
                    "ram.query",
                    {"product": "ecs", "action": "RebootInstance", "connection": "main",
                     "params": {"InstanceId": "i-1"}},
                )
            )
        self.assertEqual(getattr(cm.exception, "code", ""), "ram_query_rejects_write")
        self.tools.ctx.ram.call.assert_not_called()

    def test_ram_query_allows_read_action(self):
        fake = MagicMock()
        fake.call.return_value = {"ok": True, "action": "ecs:ListInstances", "data": {}}
        self.tools.ctx.ram = fake
        out = asyncio.run(
            self.tools.call(
                "ram.query",
                {"product": "ecs", "action": "ListInstances", "connection": "main"},
            )
        )
        self.assertTrue(out["ok"])
        self.assertTrue(fake.call.call_args.kwargs.get("readonly_ctx"))

    def test_paused_session_blocks_ram_query(self):
        from ayana.duty_session import DutySessionManager

        duty = DutySessionManager(self.db)
        sid = duty.create(origin="manual")["session_id"]
        duty.set_runtime_state(sid, "idle")
        self.db.execute("UPDATE duty_sessions SET paused_at=? WHERE id=?", (now(), sid))
        self.tools.ctx.ram = MagicMock()
        tools = self.tools._with_authority(sid)
        with self.assertRaises(Exception) as cm:
            asyncio.run(
                tools.call(
                    "ram.query",
                    {"product": "ecs", "action": "ListInstances", "connection": "main"},
                )
            )
        self.assertEqual(getattr(cm.exception, "code", ""), "session_paused")
        self.tools.ctx.ram.call.assert_not_called()


class TestCloudWriteResourceIdentity(unittest.TestCase):
    """云写操作必须带资源标识，unknown 保护按资源拦截后续变更。"""

    def setUp(self):
        self.tmp, self.db = make_db()
        from ayana.duty_session import DutySessionManager
        self.duty = DutySessionManager(self.db)
        self.sid = self.duty.create(origin="manual")["session_id"]
        self.duty.set_runtime_state(self.sid, "idle")
        self.bridge = SessionBridge(self.db, duty=self.duty)
        self.incident = "_session:" + self.sid

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _ram_tools(self, ram):
        ctx = OpsContext(
            transport=MagicMock(), prom=MagicMock(), incidents=MagicMock(),
            knowledge=MagicMock(), db=self.db, session_bridge=self.bridge, ram=ram,
        )
        ctx.authority_session_id = self.sid
        ctx.mcp_incident_scope = self.incident
        return OpsTools(ctx)

    def test_ram_exec_records_resource_target(self):
        fake = MagicMock()
        fake.call.return_value = {"ok": True, "action": "ecs:RebootInstance", "connection": "main",
                                   "data": {"RequestId": "req-1"}}
        tools = self._ram_tools(fake)
        out = asyncio.run(tools._managed_mutation(
            "ram.exec",
            {"product": "ecs", "action": "RebootInstance", "connection": "main",
             "params": {"InstanceId": "i-1", "RegionId": "cn-hangzhou"}},
            tools.ram_exec,
        ))
        self.assertTrue(out["ok"])
        row = dict(self.db.query_one("SELECT * FROM session_write_ops"))
        self.assertEqual(row["status"], "done")
        self.assertIn("ram:main:ecs:cn-hangzhou:InstanceId=i-1", row["target"])
        import json
        op = json.loads(row["operation_json"])
        self.assertIn("arguments", op)
        self.assertEqual(op["resource_target"], row["target"])

    def test_unknown_cloud_write_blocks_same_resource(self):
        # 第一次重启响应丢失 → unknown；同一实例的停止必须被拦下（GPTAstra 复现项）。
        fake = MagicMock()
        fake.call.side_effect = ConnectionError("response lost")
        tools = self._ram_tools(fake)
        args1 = {"product": "ecs", "action": "RebootInstance", "connection": "main",
                 "params": {"InstanceId": "i-1", "RegionId": "cn-hangzhou"}}
        with self.assertRaises(ConnectionError):
            asyncio.run(tools._managed_mutation("ram.exec", args1, tools.ram_exec))
        row = dict(self.db.query_one("SELECT * FROM session_write_ops"))
        self.assertEqual(row["status"], "unknown")
        self.assertIn("InstanceId=i-1", row["target"])

        fake.call.side_effect = None
        fake.call.return_value = {"ok": True, "data": {}}
        args2 = {"product": "ecs", "action": "StopInstance", "connection": "main",
                 "params": {"InstanceId": "i-1", "RegionId": "cn-hangzhou"}}
        out = asyncio.run(tools._managed_mutation("ram.exec", args2, tools.ram_exec))
        self.assertFalse(out["ok"])
        self.assertEqual(out["error"], "idempotent_block")
        self.assertTrue(out["detail"].get("unknown") or out["detail"].get("in_flight"))

    def test_pre_dispatch_failure_is_not_unknown(self):
        # 本地校验失败（连接不存在）确定未派发，不得进入 unknown 保护（GPTAstra 复现项）。
        from ayana.ram import RamError
        fake = MagicMock()
        fake.call.side_effect = RamError("connection_not_found", "连接不存在")
        tools = self._ram_tools(fake)
        args = {"product": "ecs", "action": "RebootInstance", "connection": "ghost",
                "params": {"InstanceId": "i-1"}}
        with self.assertRaises(Exception) as cm:
            asyncio.run(tools._managed_mutation("ram.exec", args, tools.ram_exec))
        self.assertEqual(getattr(cm.exception, "code", ""), "connection_not_found")
        self.assertTrue(getattr(cm.exception, "dispatch_not_started", False))
        row = dict(self.db.query_one("SELECT * FROM session_write_ops"))
        self.assertEqual(row["status"], "released")


if __name__ == "__main__":
    unittest.main()
