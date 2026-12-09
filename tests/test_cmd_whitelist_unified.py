"""命令白名单对照测试（P0-2）：机器人只读查询命令的语法边界。

探针侧校验已随 SSH 探针退役；此处只保留消息入口使用的
readonly_commands / msgentry 规则，禁止扩大命令执行权限。
"""

from __future__ import annotations

import unittest

from ayana.msgentry import classify_command, parse_entry
from ayana.readonly_commands import (
    readonly_command,
    safe_tokens,
)


class BotReadonlyGrammarTest(unittest.TestCase):
    def test_ss_summary_stays_banned(self):
        self.assertFalse(readonly_command(["ss", "--summary"]))
        self.assertFalse(readonly_command(["ss", "-ltn", "--summary"]))

    def test_ss_kill_filter_stay_banned(self):
        for args in (["-K"], ["-F", "/tmp/x"], ["--kill"], ["--filter", "x"], ["--bpf"]):
            self.assertFalse(readonly_command(["ss", *args]), args)

    def test_ss_query_flags_still_allowed(self):
        self.assertTrue(readonly_command(["ss", "-lnt"]))

    def test_curl_requires_disable_prefix(self):
        self.assertFalse(readonly_command(["curl", "http://example.com"]))
        self.assertFalse(readonly_command(["curl", "-q", "-X", "POST", "http://x"]))

    def test_curl_get_head_only(self):
        self.assertTrue(readonly_command(["curl", "-q", "http://example.com"]))
        self.assertTrue(readonly_command(["curl", "--disable", "-I", "http://example.com"]))
        self.assertFalse(readonly_command(["curl", "-q", "-X", "DELETE", "http://x"]))

    def test_curl_rejects_non_http(self):
        self.assertFalse(readonly_command(["curl", "-q", "file:///etc/passwd"]))
        self.assertFalse(readonly_command(["curl", "-q", "gopher://x"]))

    def test_ping_positive_count_only(self):
        self.assertTrue(readonly_command(["ping", "-c", "3", "example.com"]))
        self.assertFalse(readonly_command(["ping", "-c", "0", "example.com"]))
        self.assertFalse(readonly_command(["ping", "-c", "abc", "example.com"]))

    def test_ps_option_whitelist(self):
        self.assertTrue(readonly_command(["ps", "aux"]))
        self.assertFalse(readonly_command(["ps", "-eo", "pid,cmd"]))

    def test_write_verbs_are_not_readonly(self):
        self.assertFalse(readonly_command(["systemctl", "restart", "nginx"]))
        self.assertFalse(readonly_command(["rm", "-rf", "x"]))

    def test_metachar_tokens_rejected_everywhere(self):
        bad = ["ss;ls", "a|b", "a&&b", "a`id`", "a$(id)"]
        for t in bad:
            self.assertFalse(safe_tokens([t]), t)
            self.assertFalse(readonly_command(["echo", t]))


class MsgentryControlledUsesSafeTokensTest(unittest.TestCase):
    def test_controlled_rejects_metachar(self):
        entry = parse_entry("@Ayana -c web-01 ss -lnt; ls")
        self.assertEqual(entry.kind, "unknown")

    def test_controlled_accepts_clean(self):
        entry = parse_entry("@Ayana -c web-01 ss -lnt")
        self.assertEqual(entry.kind, "controlled")

    def test_classify_write_removed_or_delegates(self):
        # classify_write 为兼容壳；classify_command 是单点
        self.assertEqual(classify_command(["systemctl", "restart", "nginx"]), "write")
        self.assertEqual(classify_command(["systemctl", "status", "nginx"]), "read")
        # rm 是写动词，静态判定为 write（进入 Action 审批，不是直接执行）
        self.assertEqual(classify_command(["rm", "-rf", "x"]), "write")
        self.assertEqual(classify_command(["unknownprog", "x"]), "unknown")


if __name__ == "__main__":
    unittest.main()
