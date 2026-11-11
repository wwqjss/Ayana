"""RAM 接入：签名规范、权限表解析、多账户条目与调用门。"""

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

    def entry(self, name, *, policies=(), assets=(), enabled=True, region="cn-hangzhou"):
        return {
            "name": name, "enabled": enabled, "region": region,
            "access_key_id": "AKID", "access_key_secret": "SECRET",
            "policies": list(policies), "assets": list(assets),
        }

    def access(self, *entries, responses=None):
        fetch = FakeFetch(responses or {"ListInstances": (200, b"{}")})
        client = make_client(fetch)
        ram = RamAccess(client, self.db, connections=list(entries))
        return ram, fetch

    def set_meta_connections(self, entries):
        self.db.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES('ram_connections', ?)",
            (json.dumps(entries, ensure_ascii=False),),
        )

    def test_policy_table_drives_per_connection_capabilities(self):
        ram, _ = self.access(self.entry("主账号-香港", policies=[AGENT_QLY_POLICY], assets=["sora"]))
        caps = ram.capabilities()
        self.assertEqual(len(caps["connections"]), 1)
        conn = caps["connections"][0]
        self.assertEqual(conn["name"], "主账号-香港")
        self.assertEqual(conn["assets"], ["sora"])
        self.assertIn("swas-open:RebootInstance", conn["effective_actions"])

    def test_pick_by_name_by_asset_and_default(self):
        ram, _ = self.access(
            self.entry("A-杭州", policies=[AGENT_QLY_POLICY], assets=["kanata"], enabled=False),
            self.entry("B-香港", policies=[AGENT_QLY_POLICY], assets=["sora"]),
        )
        self.assertEqual(ram.pick(connection="B-香港")["name"], "B-香港")
        self.assertEqual(ram.pick(asset_id="sora")["name"], "B-香港")
        self.assertEqual(ram.pick()["name"], "B-香港")  # 默认取第一个启用的
        with self.assertRaises(RamError) as cm:
            ram.pick(connection="不存在")
        self.assertEqual(cm.exception.code, "connection_not_found")
        with self.assertRaises(RamError) as cm:
            ram.pick(asset_id="未绑定")
        self.assertEqual(cm.exception.code, "asset_unbound")

    def test_gate_is_per_connection(self):
        only_ecs = json.dumps({"Version": "1", "Statement": [
            {"Effect": "Allow", "Action": ["ecs:DescribeInstances"], "Resource": "*"}]})
        ram, fetch = self.access(
            self.entry("ecs 账户", policies=[only_ecs]),
            self.entry("swas 账户", policies=[AGENT_QLY_POLICY]),
        )
        self.assertTrue(ram.call("ecs", "DescribeInstances", {}, connection="ecs 账户")["ok"])
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "RebootInstance", {}, connection="ecs 账户")
        self.assertEqual(cm.exception.code, "not_in_capabilities")
        self.assertTrue(ram.call("swas-open", "RebootInstance", {},
                                 connection="swas 账户", readonly_ctx=False)["ok"])
        self.assertEqual(len(fetch.calls), 2, "清单外不得发请求")

    def test_asset_id_resolves_bound_connection(self):
        only_ecs = json.dumps({"Version": "1", "Statement": [
            {"Effect": "Allow", "Action": ["ecs:DescribeInstances"], "Resource": "*"}]})
        ram, _ = self.access(
            self.entry("ecs 账户", policies=[only_ecs], assets=["kanata"]),
            self.entry("swas 账户", policies=[AGENT_QLY_POLICY], assets=["sora"]),
        )
        out = ram.call("swas-open", "ListInstances", {}, asset_id="sora")
        self.assertEqual(out["connection"], "swas 账户")

    def test_readonly_ctx_rejects_write_actions(self):
        ram, _ = self.access(self.entry("t", policies=[AGENT_QLY_POLICY]))
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "RebootInstance", {}, readonly_ctx=True)
        self.assertEqual(cm.exception.code, "readonly_rejects_write")

    def test_readonly_ctx_allows_read_actions(self):
        ram, _ = self.access(self.entry("t", policies=[AGENT_QLY_POLICY]))
        self.assertTrue(ram.call("swas-open", "ListInstances", {}, readonly_ctx=True)["ok"])

    def test_not_configured_is_clean(self):
        ram = RamAccess(None, self.db)
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "ListInstances", {})
        self.assertEqual(cm.exception.code, "not_configured")

    def test_meta_connections_read_from_settings_page(self):
        ram = RamAccess.from_config({}, self.db)
        self.set_meta_connections([
            self.entry("主账号-香港", policies=[AGENT_QLY_POLICY], assets=["sora"]),
        ])
        conns = ram.connections()
        self.assertEqual(conns[0]["name"], "主账号-香港")
        self.assertIn("swas-open:RebootInstance", conns[0]["allow"])
        self.assertEqual(ram.pick(asset_id="sora")["name"], "主账号-香港")

    def test_legacy_flat_keys_migrate_to_default_entry(self):
        for k, v in (("ram_enabled", "1"), ("ram_region", "cn-beijing"),
                     ("ram_policies", json.dumps([AGENT_QLY_POLICY])),
                     ("ram_access_key_id", "AK2"), ("ram_access_key_secret", "SK2")):
            self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (k, v))
        ram = RamAccess.from_config({}, self.db)
        conns = ram.connections()
        self.assertEqual(len(conns), 1)
        self.assertEqual(conns[0]["name"], "默认")
        self.assertTrue(conns[0]["enabled"])
        self.assertEqual(conns[0]["region"], "cn-beijing")
        self.assertIn("swas-open:RebootInstance", conns[0]["allow"])


if __name__ == "__main__":
    unittest.main()
