"""多消息渠道（企微）：注册、加密、扇出、独立失败（不触网）。"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.db import Database, now
from ayana.notify import Notifier
from ayana.notify_channels import CHANNEL_KINDS, ChannelError, ChannelStore


def json_dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False, default=str)


class TestNotifyChannels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        self.store = ChannelStore(self.db, master_key="test-master-key")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def _wecom(self, name="w", key="K1", **kw):
        url = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={key}"
        return self.store.create(name=name, kind="wecom", secret={"webhook_url": url}, **kw)

    def _aibot(self, name="a", bot="BOT1", sec="SEC1", targets=None, **kw):
        return self.store.create(
            name=name,
            kind="wecom_aibot",
            config={"targets": targets or ["wrh_x"]},
            secret={"bot_id": bot, "secret": sec},
            **kw,
        )

    def test_fresh_install_has_zero_channels(self):
        self.assertEqual(self.store.list_meta(), [])

    def test_wecom_create_encrypts_secret(self):
        ch = self._wecom(key="SECRETKEY123")
        self.assertEqual(ch["kind"], "wecom")
        self.assertTrue(ch["has_secret"])
        dumped = json_dumps(ch)
        self.assertNotIn("SECRETKEY123", dumped)
        self.assertIn("****", dumped)
        raw = self.store.reveal_for_send(ch["id"])
        self.assertEqual(
            raw["secret"]["webhook_url"],
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRETKEY123",
        )

    def test_update_does_not_echo_secret(self):
        ch = self._wecom(key="abc123")
        meta = self.store.get_meta(ch["id"])
        self.assertNotIn("abc123", json_dumps(meta))
        self.store.update(ch["id"], secret={"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xyz"})
        raw = self.store.reveal_for_send(ch["id"])
        self.assertIn("xyz", raw["secret"]["webhook_url"])
        self.store.update(ch["id"], clear_secret=True)
        meta2 = self.store.get_meta(ch["id"])
        self.assertFalse(meta2["has_secret"])

    def test_retired_kinds_rejected(self):
        for kind in ("sms", "qq", "webhook"):
            with self.subTest(kind=kind), self.assertRaises(ChannelError):
                self.store.create(name="x", kind=kind, config={})

    def test_bad_url_rejected(self):
        with self.assertRaises(ChannelError):
            self.store.create(name="x", kind="wecom", config={"url": "ftp://bad"})

    def test_fanout_independent_rows(self):
        self._wecom(name="w1", key="K1")
        self._wecom(name="w2", key="K2")
        n = Notifier(self.db)
        n.set_channel_store(self.store)
        ok = n.enqueue_for_event(1, body="hello")
        self.assertTrue(ok)
        rows = n.outbox_summary()
        self.assertEqual(len(rows), 2)
        self.assertEqual(sorted(r["channel"] for r in rows), ["wecom", "wecom"])
        n.enqueue_for_event(1, body="hello")
        self.assertEqual(len(n.outbox_summary()), 2)

    def test_legacy_enqueue_fans_out_to_enabled_channels(self):
        off = self._wecom(name="off", key="KO")
        self._aibot(name="live", bot="BOT1", sec="SEC1", targets=["wrh_x"])
        n = Notifier(self.db)
        n.set_channel_store(self.store)
        self.store.set_enabled(off["id"], False)
        ok = n.enqueue(dedup_key="agent:esc:inc:1", target="", body="需要你处理")
        self.assertTrue(ok)
        rows = n.outbox_summary()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["channel"], "wecom_aibot")
        self.assertEqual(rows[0]["target"], "wrh_x")
        self.assertTrue(rows[0]["channel_id"])
        self.assertEqual(rows[0]["state"], "pending")

    def test_legacy_enqueue_without_channels_stays_in_ayana(self):
        n = Notifier(self.db)
        ok = n.enqueue(dedup_key="agent:esc:inc:2", target="", body="hi")
        self.assertFalse(ok)
        self.assertEqual(n.outbox_summary(), [])

    def test_one_channel_fail_does_not_block_other(self):
        async def run():
            bad = self._wecom(name="bad", key="KB")
            good = self._wecom(name="good", key="KG")
            n = Notifier(self.db)
            n.set_channel_store(self.store)

            async def fake_send(sec, body):
                if "KB" in str(sec.get("webhook_url") or ""):
                    return False, "http_500:boom"
                return True, ""

            self.store._send_wecom = fake_send  # type: ignore
            n.enqueue_for_event(2, body="evt")
            await n.flush(limit=10)
            rows = n.outbox_summary()
            by_id = {r["channel_id"]: r for r in rows}
            self.assertEqual(by_id[good["id"]]["state"], "sent")
            self.assertIn(by_id[bad["id"]]["state"], ("pending", "failed"))

        asyncio.run(run())

    def test_wecom_kind_and_guide(self):
        from ayana.notify_channels import CHANNEL_GUIDES, list_channel_kinds

        self.assertEqual(CHANNEL_KINDS, ("wecom", "wecom_aibot"))
        guide = CHANNEL_GUIDES["wecom"]
        self.assertTrue(guide.get("steps"))
        self.assertTrue(guide.get("notes"))
        self.assertTrue(any("91770" in (d.get("url") or "") for d in guide.get("docs") or []))
        steps = "\n".join(guide["steps"])
        self.assertIn("群机器人", steps)
        self.assertIn("Webhook", steps)
        self.assertIn("发送测试消息", steps)
        kinds = {k["kind"] for k in list_channel_kinds()}
        self.assertEqual(kinds, {"wecom", "wecom_aibot"})

    def test_wecom_missing_url_rejected(self):
        with self.assertRaises(ChannelError):
            self.store.create(name="x", kind="wecom", config={})

    def test_aibot_requires_creds(self):
        with self.assertRaises(ChannelError):
            self.store.create(name="x", kind="wecom_aibot", config={})

    def test_wecom_send_uses_robot_payload(self):
        secret_url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=K"
        ch = self.store.create(
            name="w",
            kind="wecom",
            secret={"webhook_url": secret_url},
        )

        async def run():
            captured = {}

            async def fake_send(sec, body):
                captured["url"] = sec.get("webhook_url")
                captured["body"] = body
                return True, ""

            self.store._send_wecom = fake_send  # type: ignore
            ok, err = await self.store.send(ch["id"], "hello wecom")
            self.assertTrue(ok)
            self.assertEqual(captured["url"], secret_url)
            self.assertEqual(captured["body"], "hello wecom")

        asyncio.run(run())

    def test_kind_without_guide_rejected(self):
        from ayana.notify_channels import CHANNEL_GUIDES

        self.assertTrue(all(k in CHANNEL_GUIDES for k in CHANNEL_KINDS))

    def test_delete_channel(self):
        ch = self._wecom(name="t", key="KD")
        self.store.delete(ch["id"])
        self.assertIsNone(self.store.get_meta(ch["id"]))

    def test_missing_key_blocks_secret(self):
        bare = ChannelStore(self.db, master_key="")
        with self.assertRaises(ChannelError):
            bare.create(
                name="x",
                kind="wecom",
                secret={"webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k"},
            )


if __name__ == "__main__":
    unittest.main()
