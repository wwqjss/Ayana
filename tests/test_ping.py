"""命令帮助烟测（不导入 aiohttp 依赖）。"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestHelp(unittest.TestCase):
    def test_bot_has_single_alert_query(self):
        src = (ROOT / "ayana" / "wecom_bot.py").read_text(encoding="utf-8")
        self.assertIn("/alert", src)
        for cmd in ("/ping", "/status", "/asset", "/incident", "/health", "/help"):
            self.assertNotIn(f'"{cmd}"', src)

    def test_msgentry_only_accepts_alert_command(self):
        from ayana.wecom_bot import ALERT_CMDS, parse_entry

        entry = parse_entry("@Ayana /alert")
        self.assertEqual((entry.kind, entry.slash_cmd), ("slash", "/alert"))
        self.assertEqual(parse_entry("@Ayana /告警").slash_cmd, "/告警")
        for text in ("@Ayana -c host id", "@Ayana 随便聊聊", "紧急呼叫 救命"):
            self.assertEqual(parse_entry(text).kind, "unknown")
        # 未知斜杠命令解析为 slash，由 dispatch 统一回用法提示
        self.assertEqual(parse_entry("@Ayana /status").kind, "slash")
        self.assertNotIn(parse_entry("@Ayana /status").slash_cmd, ALERT_CMDS)

    def test_no_public_send_route_in_web(self):
        src = (ROOT / "ayana" / "web.py").read_text(encoding="utf-8")
        self.assertNotIn('add_post("/send"', src)


if __name__ == "__main__":
    unittest.main()
