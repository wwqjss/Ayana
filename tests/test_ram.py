"""RAM 接入：签名规范、权限表解析、多账户条目、连接测试与调用门。"""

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
    run_connection_test,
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


class EndpointTests(unittest.TestCase):
    def registry_fetch(self, payload):
        body = json.dumps({"code": 0, "data": payload}).encode()

        def fetch(url):
            return (200, body) if "endpoints.json" in url else (200, b"{}")
        return fetch

    def test_registry_host_used_when_product_prefix_differs(self):
        # swas-open 的端点主机是 swas.<region>.aliyuncs.com，不能按产品码猜
        fetch = self.registry_fetch({"type": "regional", "endpoints": [
            {"regionId": "cn-hongkong", "public": "swas.cn-hongkong.aliyuncs.com"},
            {"regionId": "cn-hangzhou", "public": "swas.cn-hangzhou.aliyuncs.com"},
        ]})
        client = AliyunRpcClient("AK", "SK", region="cn-hongkong", fetch=fetch)
        self.assertEqual(client.endpoint_host("swas-open"), "swas.cn-hongkong.aliyuncs.com")
        url = client.build_url("swas-open", "2020-06-01", "ListInstances")
        self.assertTrue(url.startswith("https://swas.cn-hongkong.aliyuncs.com/?"), url)

    def test_template_fallback_when_registry_unavailable(self):
        def fetch(url):
            return (500, b"") if "endpoints.json" in url else (200, b"{}")
        client = AliyunRpcClient("AK", "SK", region="cn-beijing", fetch=fetch)
        self.assertEqual(client.endpoint_host("ecs"), "ecs.cn-beijing.aliyuncs.com")

    def test_swas_request_region_controls_host_and_signature(self):
        fetch = self.registry_fetch({"endpoints": [
            {"regionId": "cn-hangzhou", "public": "swas.cn-hangzhou.aliyuncs.com"},
            {"regionId": "cn-hongkong", "public": "swas.cn-hongkong.aliyuncs.com"},
        ]})
        for default_region in ("", "cn-hangzhou"):
            with self.subTest(default_region=default_region):
                client = AliyunRpcClient("AK", "SK", region=default_region, fetch=fetch)
                url = urlsplit(client.build_url("swas-open", "2020-06-01", "ListInstances",
                                                {"RegionId": "cn-hongkong"}))
                self.assertEqual(url.hostname, "swas.cn-hongkong.aliyuncs.com")
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                signature = query.pop("Signature")
                self.assertEqual(query["RegionId"], "cn-hongkong")
                self.assertEqual(signature, sign("SK", query))

    def test_swas_without_registry_can_discover_regions_and_query_instances(self):
        fetch = FakeFetch({"": OSError("registry unavailable")})
        client = AliyunRpcClient("AK", "SK", fetch=fetch)
        discovery = urlsplit(client.build_url("swas-open", "2020-06-01", "ListRegions"))
        self.assertEqual(discovery.hostname, "swas.cn-hangzhou.aliyuncs.com")
        self.assertNotIn("RegionId", parse_qs(discovery.query))
        instances = urlsplit(client.build_url("swas-open", "2020-06-01", "ListInstances",
                                              {"RegionId": "cn-guangzhou"}))
        self.assertEqual(instances.hostname, "swas.cn-guangzhou.aliyuncs.com")

    def test_swas_resource_queries_require_valid_region_before_network(self):
        fetch = FakeFetch({})
        client = AliyunRpcClient("AK", "SK", fetch=fetch)
        for action in ("ListInstances", "ListFirewallRules"):
            with self.subTest(action=action):
                with self.assertRaises(RamError) as cm:
                    client.request("swas-open", "2020-06-01", action)
                self.assertEqual(cm.exception.code, "region_required")
        with self.assertRaises(RamError) as cm:
            client.request("swas-open", "2020-06-01", "ListInstances", {"RegionId": "cn/hangzhou"})
        self.assertEqual(cm.exception.code, "bad_region")
        self.assertFalse(fetch.calls)

    def test_malformed_registry_falls_back_to_swas_endpoint(self):
        for payload in (None, [], {"endpoints": "invalid"},
                        {"endpoint": {"host": "invalid"}},
                        {"endpoints": [{"regionId": "cn-hangzhou", "public": []}]}):
            with self.subTest(payload=payload):
                client = AliyunRpcClient("AK", "SK", region="cn-hangzhou",
                                         fetch=self.registry_fetch(payload))
                self.assertEqual(client.endpoint_host("swas-open"), "swas.cn-hangzhou.aliyuncs.com")

    def test_registry_lookup_cached_per_product_region(self):
        calls = []
        base = self.registry_fetch({"type": "regional", "endpoints": [
            {"regionId": "cn-hangzhou", "public": "swas.cn-hangzhou.aliyuncs.com"}]})

        def fetch(url):
            calls.append(url)
            return base(url)
        client = AliyunRpcClient("AK", "SK", region="cn-hangzhou", fetch=fetch)
        client.build_url("swas-open", "2020-06-01", "A")
        client.build_url("swas-open", "2020-06-01", "B")
        self.assertEqual(len([u for u in calls if "endpoints.json" in u]), 1)


class ConnectionTestTests(unittest.TestCase):
    def base_entry(self, **overrides):
        entry = {
            "name": "主账号-香港", "vendor": "aliyun", "enabled": True,
            "region": "", "note": "轻量机", "assets": ["sora"],
            "access_key_id": "AKID", "access_key_secret": "SECRET",
            "policies": [{"name": "权限表 1", "text": AGENT_QLY_POLICY}],
        }
        entry.update(overrides)
        return entry

    def test_discovers_regions_and_cloud_capabilities(self):
        regions = json.dumps({"Regions": [{"RegionId": "cn-hongkong"}, {"RegionId": "cn-beijing"}]}).encode()
        fetch = FakeFetch({
            "ListRegions": (200, regions),
            "ListInstances": (200, b"{}"),
            "ListInstanceStatus": (403, json.dumps({"Code": "Forbidden"}).encode()),
            "DescribeMonitorData": (200, b"{}"),
        })
        result = run_connection_test(self.base_entry(), fetch=fetch)
        self.assertTrue(result["credential_ok"])
        self.assertEqual(result["regions"], ["cn-hongkong", "cn-beijing"])
        self.assertEqual(result["region_used"], "cn-hongkong")  # 留空默认取发现结果
        probe = next(urlsplit(url) for url in fetch.calls if "Action=ListInstances&" in url)
        self.assertEqual(probe.hostname, "swas.cn-hongkong.aliyuncs.com")
        self.assertEqual(parse_qs(probe.query)["RegionId"], ["cn-hongkong"])
        caps = result["capabilities"]
        self.assertIn("swas-open:ListInstances", caps["allowed"])
        self.assertIn("swas-open:DescribeMonitorData", caps["allowed"])
        self.assertIn("swas-open:ListInstanceStatus", caps["denied"])
        self.assertNotIn("swas-open:RebootInstance", caps["allowed"], "写动作不做能力试探")

    def test_auth_failure_raises(self):
        bad = (400, json.dumps({"Code": "SignatureDoesNotMatch"}).encode())
        fetch = FakeFetch({"ListRegions": bad, "DescribeRegions": bad})
        with self.assertRaises(RamError) as cm:
            run_connection_test(self.base_entry(), fetch=fetch)
        self.assertEqual(cm.exception.code, "auth_failed")

    def test_missing_keys_raises(self):
        with self.assertRaises(RamError) as cm:
            run_connection_test(self.base_entry(access_key_secret=""), fetch=FakeFetch({}))
        self.assertEqual(cm.exception.code, "not_configured")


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

    def test_named_policies_normalize_and_combine(self):
        read_only = json.dumps({"Version": "1", "Statement": [
            {"Effect": "Allow", "Action": ["swas-open:ListInstances"], "Resource": "*"}]})
        ram, _ = self.access(self.entry("t", policies=[
            {"name": "只读面", "text": read_only},
            {"name": "变更面", "text": AGENT_QLY_POLICY},
        ]))
        conn = ram.capabilities()["connections"][0]
        names = [p["name"] for p in conn["policies"]]
        self.assertEqual(names, ["只读面", "变更面"])
        self.assertIn("swas-open:ListInstances", conn["effective_actions"])
        self.assertIn("swas-open:RebootInstance", conn["effective_actions"])

    def test_call_requires_explicit_connection(self):
        ram, fetch = self.access(self.entry("A", policies=[AGENT_QLY_POLICY]))
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "ListInstances", {})
        self.assertEqual(cm.exception.code, "connection_required")
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "ListInstances", {}, connection="不存在")
        self.assertEqual(cm.exception.code, "connection_not_found")
        self.assertEqual(len(fetch.calls), 0)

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
        self.assertTrue(ram.call("swas-open", "RebootInstance", {}, connection="swas 账户")["ok"])
        api_calls = [u for u in fetch.calls if "Action=" in u]
        self.assertEqual(len(api_calls), 2, "清单外不得发请求")

    def test_readonly_ctx_rejects_write_actions(self):
        ram, _ = self.access(self.entry("t", policies=[AGENT_QLY_POLICY]))
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "RebootInstance", {}, connection="t", readonly_ctx=True)
        self.assertEqual(cm.exception.code, "readonly_rejects_write")

    def test_readonly_ctx_allows_read_actions(self):
        ram, _ = self.access(self.entry("t", policies=[AGENT_QLY_POLICY]))
        self.assertTrue(ram.call("swas-open", "ListInstances", {}, connection="t", readonly_ctx=True)["ok"])

    def test_params_cannot_override_action_or_signature_fields(self):
        # 授权检查用 action 参数，签名动作必须一致：params 不得覆盖 Action/版本/签名字段。
        policy = json.dumps({"Statement": [{
            "Effect": "Allow", "Action": ["swas-open:ListInstances"], "Resource": "*",
        }]})
        ram, fetch = self.access(self.entry("t", policies=[policy]))
        for reserved in ("Action", "Version", "AccessKeyId", "Signature", "SignatureNonce", "Timestamp"):
            with self.subTest(param=reserved):
                with self.assertRaises(RamError) as cm:
                    ram.call("swas-open", "ListInstances",
                             {reserved: "StopInstance"}, connection="t", readonly_ctx=True)
                self.assertEqual(cm.exception.code, "reserved_param")
        self.assertEqual([u for u in fetch.calls if "Action=" in u], [])

    def test_signed_action_matches_authorized_action(self):
        policy = json.dumps({"Statement": [{
            "Effect": "Allow", "Action": ["swas-open:ListInstances"], "Resource": "*",
        }]})
        ram, fetch = self.access(self.entry("t", policies=[policy]))
        ram.call("swas-open", "ListInstances", {"InstanceId": "i-1"}, connection="t", readonly_ctx=True)
        from urllib.parse import parse_qs, urlsplit
        action = parse_qs(urlsplit(fetch.calls[-1]).query).get("Action", [""])[0]
        self.assertEqual(action, "ListInstances")

    def test_firewall_query_keeps_product_policy_and_uses_requested_region(self):
        policy = json.dumps({"Statement": [{
            "Effect": "Allow", "Action": ["swas-open:ListFirewallRules"], "Resource": "*",
        }]})
        rules = {"FirewallRules": [{"Port": "443", "RuleProtocol": "TCP"}]}
        ram, fetch = self.access(self.entry("t", policies=[policy]), responses={
            "": OSError("registry unavailable"),
            "ListFirewallRules": (200, json.dumps(rules).encode()),
        })
        result = ram.call("swas-open", "ListFirewallRules",
                          {"RegionId": "cn-hongkong", "InstanceId": "test-instance"},
                          connection="t", readonly_ctx=True)
        self.assertEqual(result["data"], rules)
        self.assertEqual(result["action"], "swas-open:ListFirewallRules")
        url = urlsplit(fetch.calls[-1])
        self.assertEqual(url.hostname, "swas.cn-hongkong.aliyuncs.com")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        signature = query.pop("Signature")
        self.assertEqual(query["RegionId"], "cn-hongkong")
        self.assertEqual(query["InstanceId"], "test-instance")
        self.assertEqual(signature, sign("SECRET", query))
        calls_before = len(fetch.calls)
        with self.assertRaises(RamError) as cm:
            ram.call("swas", "ListFirewallRules", {}, connection="t", readonly_ctx=True)
        self.assertEqual(cm.exception.code, "not_in_capabilities")
        self.assertEqual(len(fetch.calls), calls_before)

    def test_disabled_entry_rejects(self):
        ram, _ = self.access(self.entry("t", policies=[AGENT_QLY_POLICY], enabled=False))
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "ListInstances", {}, connection="t")
        self.assertEqual(cm.exception.code, "not_configured")

    def test_not_configured_is_clean(self):
        ram = RamAccess(None, self.db)
        with self.assertRaises(RamError) as cm:
            ram.call("swas-open", "ListInstances", {}, connection="x")
        self.assertEqual(cm.exception.code, "not_configured")

    def test_meta_connections_read_from_settings_page(self):
        ram = RamAccess.from_config({}, self.db)
        self.set_meta_connections([
            self.entry("主账号-香港", policies=[{"name": "权限表 1", "text": AGENT_QLY_POLICY}], assets=["sora"]),
        ])
        conns = ram.connections()
        self.assertEqual(conns[0]["name"], "主账号-香港")
        self.assertIn("swas-open:RebootInstance", conns[0]["allow"])
        self.assertEqual(ram.pick("主账号-香港")["id"], conns[0]["id"])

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
