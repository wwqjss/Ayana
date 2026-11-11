"""RAM 接入：签名规范、权限表解析、清单外不撞不重试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ayana.db import Database
from ayana.ram import (
    AliyunRpcClient,
    RamAccess,
    RamError,
    canonical_query,
    match_action,
    parse_policy_documents,
    percent_encode,
    sign,
)

AGENT_QLY_POLICY = json.dumps({
    "Version": "1",
    "Statement": [{
        "Effect": "Allow",
        "Action": [
            "swas-open:ListInstances",
            "swas-open:ListInstanceStatus",
            "swas-open:DescribeMonitorData",
            "swas-open:StartInstance",
            "swas-open:StopInstance",
            "swas-open:RebootInstance",
        ],
        "Resource": "*",
    }],
}, ensure_ascii=False)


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


class PolicyParseTests(unittest.TestCase):
    def test_allow_actions_extracted(self):
        parsed = parse_policy_documents([AGENT_QLY_POLICY])
        self.assertIn("swas-open:RebootInstance", parsed["allow"])
        self.assertIn("swas-open:ListInstances", parsed["allow"])
        self.assertFalse(parsed["errors"])

    def test_deny_subtracts_allow(self):
        doc = json.dumps({"Version": "1", "Statement": [
            {"Effect": "Allow", "Action": ["ecs:RebootInstance", "ecs:StartInstance"], "Resource": "*"},
            {"Effect": "Deny", "Action": ["ecs:StartInstance"], "Resource": "*"},
        ]})
        parsed = parse_policy_documents([doc])
        self.assertEqual(parsed["allow"], ["ecs:RebootInstance"])

    def test_invalid_json_reports_error(self):
        parsed = parse_policy_documents(["{not json"])
        self.assertIn("policy[0]", parsed["errors"])

    def test_match_action_wildcard(self):
        self.assertTrue(match_action("swas-open:*", "swas-open:RebootInstance"))
        self.assertTrue(match_action("*", "anything:x"))
        self.assertTrue(match_action("ecs:RebootInstance", "ecs:RebootInstance"))
        self.assertFalse(match_action("swas-open:List*", "swas-open:RebootInstance"))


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
        unsigned = {k: v[0] for k, v in q.items() if k != "Signature"}
        self.assertEqual(q["Signature"], [sign("SECRET", unsigned)])

    def test_denied_maps_without_leaking(self):
        fetch = FakeFetch({"ListInstances": (403, json.dumps(
            {"Code": "Forbidden.RAM", "Message": "no permission"}).encode())})
        with self.assertRaises(RamError) as cm:
            make_client(fetch).request("swas-open", "2020-06-01", "ListInstances")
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

    def access(self, *, allow=(), responses=None):
        fetch = FakeFetch(responses or {"ListInstances": (200, b"{}")})
        client = make_client(fetch)
        ram = RamAccess(client, self.db, allow=tuple(allow))
        return ram, fetch

    def set_policies(self, *texts):
        self.db.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES('ram_policies', ?)",
            (json.dumps(list(texts), ensure_ascii=False),),
        )

    def test_policy_table_drives_capabilities(self):
        ram, _ = self.access()
        self.set_policies(AGENT_QLY_POLICY)
        caps = ram.capabilities()
        self.assertIn("swas-open:RebootInstance", caps["effective_actions"])
        self.assertEqual(caps["policies"], [AGENT_QLY_POLICY])

    def test_policy_table_gates_calls(self):
        ram, fetch = self.access(responses={"RebootInstance": (200, b"{}")})
        self.set_policies(AGENT_QLY_POLICY)
        out = ram.call("swas-open", "RebootInstance", {"InstanceId": "i-1"})
        self.assertTrue(out["ok"])
        with self.assertRaises(RamError) as cm:
            ram.call("ecs", "DescribeInstances", {})
        self.assertEqual(cm.exception.code, "not_in_capabilities")
        self.assertEqual(len(fetch.calls), 1, "清单外不得发请求")

    def test_wildcard_policy_matches_product(self):
        ram, fetch = self.access(responses={"RebootInstance": (200, b"{}")})
        self.set_policies(json.dumps({
            "Version": "1",
            "Statement": [{"Effect": "Allow", "Action": ["swas-open:*"], "Resource": "*"}],
        }))
        self.assertTrue(ram.call("swas-open", "RebootInstance", {})["ok"])
        with self.assertRaises(RamError):
            ram.call("ecs", "DescribeInstances", {})

    def test_readonly_ctx_rejects_write_actions(self):
        ram, _ = self.access(allow=("swas-open:RebootInstance",))
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "RebootInstance", {}, readonly_ctx=True)
        self.assertEqual(cm.exception.code, "readonly_rejects_write")

    def test_readonly_ctx_allows_read_actions(self):
        ram, _ = self.access(responses={"ListInstances": (200, b"{}")})
        self.set_policies(AGENT_QLY_POLICY)
        out = ram.call("swas-open", "ListInstances", {}, readonly_ctx=True)
        self.assertTrue(out["ok"])

    def test_not_configured_is_clean(self):
        ram = RamAccess(None, self.db, enabled=True)
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "ListInstances", {})
        self.assertEqual(cm.exception.code, "not_configured")

    def test_from_config_defaults_disabled_and_reads_secret_keys(self):
        ram = RamAccess.from_config({
            "ram": {"enabled": True, "region": "cn-hangzhou"},
            "ram_access_key_id": "AKID",
            "ram_access_key_secret": "SECRET",
        }, self.db)
        s = ram.settings()
        self.assertTrue(s["enabled"])
        self.assertIsNotNone(ram._get_client())
        self.assertFalse(RamAccess.from_config({}, self.db).settings()["enabled"])

    def test_meta_overrides_cfg_like_settings_page(self):
        ram = RamAccess.from_config({"ram": {"enabled": False}}, self.db)
        self.assertFalse(ram.settings()["enabled"])
        for k, v in (("ram_enabled", "1"), ("ram_policies", json.dumps([AGENT_QLY_POLICY])),
                     ("ram_region", "cn-beijing"), ("ram_access_key_id", "AK2"),
                     ("ram_access_key_secret", "SK2")):
            self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
        s = ram.settings()
        self.assertTrue(s["enabled"])
        self.assertEqual(s["region"], "cn-beijing")
        self.assertIn("swas-open:RebootInstance", ram.effective_actions())


if __name__ == "__main__":
    unittest.main()
