"""RAM 接入：签名规范、能力探测校准、清单外不撞不重试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ayana.db import Database
from ayana.ram import (
    READ_PROBE_ACTIONS,
    AliyunRpcClient,
    RamAccess,
    RamError,
    canonical_query,
    percent_encode,
    sign,
)


class SignTests(unittest.TestCase):
    def test_percent_encode_rfc3986(self):
        self.assertEqual(percent_encode("aZ09-_.~"), "aZ09-_.~")
        self.assertEqual(percent_encode("a b/c"), "a%20b%2Fc")
        self.assertEqual(percent_encode("中"), "%E4%B8%AD")

    def test_canonical_query_sorts(self):
        self.assertEqual(canonical_query({"B": 2, "A": 1}), "A=1&B=2")

    def test_signature_matches_reference_vector(self):
        # 基准：GET&%2F&A%3D1%26B%3D2 + HMAC-SHA1("secret&")
        self.assertEqual(
            sign("secret", {"A": 1, "B": 2}),
            "6uqsZywQ/ZmSryttW5zFodXqrBo=",
        )


class FakeFetch:
    def __init__(self, responses):
        self.responses = responses  # action -> (status, body) 或异常
        self.calls = []

    def __call__(self, url: str):
        self.calls.append(url)
        action = parse_qs(urlsplit(url).query).get("Action", [""])[0]
        r = self.responses.get(action, (200, b"{}"))
        if isinstance(r, Exception):
            raise r
        return r


def make_client(fetch):
    return AliyunRpcClient("AKID", "SECRET", region="cn-hangzhou", fetch=fetch)


class ClientTests(unittest.TestCase):
    def test_build_url_signs_and_includes_common_params(self):
        client = make_client(FakeFetch({}))
        url = client.build_url("ecs", "2014-05-26", "DescribeInstances", {"PageSize": 1})
        q = parse_qs(urlsplit(url).query)
        for key in ("Format", "Version", "AccessKeyId", "SignatureNonce", "Timestamp", "Signature", "RegionId"):
            self.assertTrue(q.get(key), key)
        self.assertEqual(q["Action"], ["DescribeInstances"])
        self.assertEqual(q["RegionId"], ["cn-hangzhou"])
        # 签名可复算
        unsigned = {k: v[0] for k, v in q.items() if k != "Signature"}
        self.assertEqual(q["Signature"], [sign("SECRET", unsigned)])

    def test_denied_maps_without_leaking(self):
        fetch = FakeFetch({"DescribeInstances": (403, json.dumps(
            {"Code": "Forbidden.RAM", "Message": "no permission"}).encode())})
        with self.assertRaises(RamError) as cm:
            make_client(fetch).request("ecs", "2014-05-26", "DescribeInstances")
        self.assertEqual(cm.exception.code, "denied")

    def test_auth_and_network_classes(self):
        fetch = FakeFetch({
            "A": (400, json.dumps({"Code": "SignatureDoesNotMatch"}).encode()),
            "B": OSError("boom"),
        })
        client = make_client(fetch)
        with self.assertRaises(RamError) as cm:
            client.request("ecs", "2014-05-26", "A")
        self.assertEqual(cm.exception.code, "auth_failed")
        with self.assertRaises(RamError) as cm:
            client.request("ecs", "2014-05-26", "B")
        self.assertEqual(cm.exception.code, "network")


class RamAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.addCleanup(self.db.close)

    def access(self, *, allow=(), responses=None, readonly=False):
        fetch = FakeFetch(responses or {"DescribeInstances": (200, b"{}")})
        client = make_client(fetch)
        ram = RamAccess(client, self.db, note="仅 ECS 只读+重启", allow=tuple(allow))
        return ram, fetch

    def test_probe_calibrates_capabilities(self):
        def resp(action):
            return (200, b"{}") if action == "DescribeInstances" else (
                403, json.dumps({"Code": "Forbidden"}).encode())
        responses = {a.action: resp(a.action) for a in READ_PROBE_ACTIONS}
        ram, fetch = self.access(responses=responses)
        result = ram.probe()
        self.assertEqual(result["allowed"], ["ecs:DescribeInstances"])
        self.assertIn("ecs:DescribeDisks", result["denied"])
        caps = ram.capabilities()
        self.assertEqual(caps["effective_actions"], ["ecs:DescribeInstances"])
        self.assertEqual(caps["note"], "仅 ECS 只读+重启")
        self.assertGreater(caps["probe"]["probed_at"], 0)

    def test_declared_allow_wins_and_gates(self):
        ram, fetch = self.access(allow=("ecs:RebootInstance",),
                                 responses={"RebootInstance": (200, b'{"ok":1}')})
        out = ram.call("ecs", "RebootInstance", {"InstanceId": "i-1"})
        self.assertTrue(out["ok"])
        self.assertEqual(len(fetch.calls), 1)
        with self.assertRaises(RamError) as cm:
            ram.call("ecs", "DescribeInstances", {})
        self.assertEqual(cm.exception.code, "not_in_capabilities")
        self.assertEqual(len(fetch.calls), 1, "清单外不得发请求")

    def test_readonly_ctx_rejects_non_probe_actions(self):
        ram, _ = self.access(allow=("ecs:RebootInstance",),
                             responses={"RebootInstance": (200, b"{}")})
        with self.assertRaises(RamError) as cm:
            ram.call("ecs", "RebootInstance", {}, readonly_ctx=True)
        self.assertEqual(cm.exception.code, "readonly_rejects_write")

    def test_probe_listed_read_allowed_in_readonly_ctx(self):
        responses = {a.action: (200, b"{}") for a in READ_PROBE_ACTIONS}
        ram, _ = self.access(responses=responses)
        ram.probe()
        out = ram.call("ecs", "DescribeInstances", {}, readonly_ctx=True)
        self.assertTrue(out["ok"])

    def test_not_configured_is_clean(self):
        ram = RamAccess(None, self.db, enabled=True)
        with self.assertRaises(RamError) as cm:
            ram.call("ecs", "DescribeInstances", {})
        self.assertEqual(cm.exception.code, "not_configured")

    def test_from_config_reads_flat_secret_keys(self):
        ram = RamAccess.from_config({
            "ram": {"enabled": True, "region": "cn-hangzhou", "note": "n"},
            "ram_access_key_id": "AKID",
            "ram_access_key_secret": "SECRET",
        }, self.db)
        s = ram.settings()
        self.assertEqual(s["note"], "n")
        self.assertEqual(s["access_key_id"], "AKID")
        self.assertIsNotNone(ram._get_client())
        self.assertFalse(RamAccess.from_config({"ram": {"enabled": False}}, self.db).settings()["enabled"])

    def test_meta_overrides_cfg_like_settings_page(self):
        # Web 设置页写 meta，运行态覆盖 config.json（与 llm_* 同优先级）
        ram = RamAccess.from_config({"ram": {"enabled": False, "note": "cfg-note"}}, self.db)
        self.assertFalse(ram.settings()["enabled"])
        for k, v in (("ram_enabled", "1"), ("ram_note", "从设置页写入"),
                     ("ram_allow", '["ecs:RebootInstance"]'), ("ram_region", "cn-beijing"),
                     ("ram_access_key_id", "AK2"), ("ram_access_key_secret", "SK2")):
            self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
        s = ram.settings()
        self.assertTrue(s["enabled"])
        self.assertEqual(s["note"], "从设置页写入")
        self.assertEqual(s["allow"], ("ecs:RebootInstance",))
        self.assertEqual(s["region"], "cn-beijing")
        self.assertEqual(ram.effective_actions(), ["ecs:RebootInstance"])


if __name__ == "__main__":
    unittest.main()
