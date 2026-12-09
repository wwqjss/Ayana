"""HTTP probe registration: real config writes and rollback."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from ayana.access import AccessControl
from ayana.auth import AuthService
from ayana.db import Database
from ayana.promconfig import LocalConfigFS, PromConfigError, PromConfigService, parse_simple_yaml
from ayana.web import SESSION_COOKIE, WebApp


BASE = """# hand-written config and comments must remain byte-for-byte
global:
  scrape_interval: 15s
scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ['localhost:9090']
remote_write:
  - url: http://metrics.example/write
"""
URL = "http://172.16.0.14/"
PROBE = {"exporter": "blackbox:9115", "module": "http_2xx", "job_name": "romi-nginx-blackbox"}
LABELS = {"asset": "ROMI", "service": "nginx"}


class ProbeConfigTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.fs = LocalConfigFS(Path(self.tmp.name) / "prom")
        self.svc = PromConfigService(self.db, self.fs, require_promtool=False)
        self.svc._try_reload = AsyncMock(return_value={"ok": True})

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def seed(self, raw=BASE):
        await self.fs.write_text("prometheus.yml", raw)

    async def add(self, **kwargs):
        args = {"address": URL, "labels": LABELS, "probe": PROBE, "actor": "test"}
        args.update(kwargs)
        return await self.svc.add_target(**args)

    async def test_fixed_probe_job_preserves_existing_raw_and_uses_one_transaction(self):
        await self.seed()
        result = await self.add()
        raw = await self.fs.read_text("prometheus.yml")
        insertion = raw.index("  - job_name: romi-nginx-blackbox")
        end = raw.index("remote_write:")
        self.assertEqual(raw[:insertion] + raw[end:], BASE)
        job = parse_simple_yaml(raw)["scrape_configs"][1]
        self.assertEqual(job["metrics_path"], "/probe")
        self.assertEqual(job["params"], {"module": ["http_2xx"]})
        self.assertEqual(job["static_configs"], [{"targets": [URL], "labels": LABELS}])
        self.assertEqual(job["relabel_configs"], [
            {"source_labels": ["__address__"], "target_label": "__param_target"},
            {"source_labels": ["__param_target"], "target_label": "instance"},
            {"target_label": "__address__", "replacement": "blackbox:9115"},
        ])
        self.assertTrue(result["changed"])
        self.assertEqual(self.svc._txn_seq, 1)
        self.svc._try_reload.assert_awaited_once()
        self.assertFalse(await self.fs.exists("file_sd/ayana-nodes.json"))

    async def test_repeat_is_idempotent_without_reload(self):
        await self.seed()
        await self.add()
        before = await self.fs.read_text("prometheus.yml")
        result = await self.add()
        self.assertFalse(result["changed"])
        self.assertEqual(await self.fs.read_text("prometheus.yml"), before)
        self.svc._try_reload.assert_awaited_once()

    async def test_equivalent_existing_target_reuses_its_job_even_with_another_requested_name(self):
        await self.seed()
        await self.add()
        before = await self.fs.read_text("prometheus.yml")
        for probe in ({"exporter": "blackbox:9115"}, {**PROBE, "job_name": "different-name"}):
            result = await self.add(probe=probe)
            self.assertFalse(result["changed"])
            self.assertEqual(result["job"], PROBE["job_name"])
            self.assertEqual(await self.fs.read_text("prometheus.yml"), before)
        self.svc._try_reload.assert_awaited_once()

    async def test_reuses_equivalent_handwritten_probe_without_rewriting(self):
        handwritten = BASE.replace("remote_write:", """  # existing ROMI job owned by the operator
  - job_name: romi-nginx-blackbox
    scrape_interval: 30s
    metrics_path: /probe
    params:
      module: [http_2xx]
    static_configs:
      - targets: ['http://172.16.0.14/', 'http://172.16.0.14:8081/']
        labels:
          asset: ROMI
          service: nginx
          host: romi.example
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: blackbox:9115
remote_write:""")
        await self.seed(handwritten)
        result = await self.add()
        self.assertFalse(result["changed"])
        self.assertEqual(await self.fs.read_text("prometheus.yml"), handwritten)
        self.svc._try_reload.assert_not_awaited()

    async def test_conflicting_job_is_never_overwritten(self):
        await self.seed()
        await self.add()
        before = await self.fs.read_text("prometheus.yml")
        for args in ({"address": "http://172.16.0.15/"}, {"probe": {**PROBE, "exporter": "other:9115"}},
                     {"labels": {"asset": "OTHER"}}, {"probe": {**PROBE, "module": "http_custom"}}):
            with self.subTest(args=args), self.assertRaises(PromConfigError) as error:
                await self.add(**args)
            self.assertEqual(error.exception.code, "probe_job_conflict")
            self.assertEqual(await self.fs.read_text("prometheus.yml"), before)

    async def test_duplicate_named_jobs_and_duplicate_scrape_keys_fail_closed(self):
        await self.seed()
        await self.add()
        raw = await self.fs.read_text("prometheus.yml")
        duplicate = "  - job_name: romi-nginx-blackbox\n    static_configs: []\n"
        for invalid in (raw.replace("remote_write:", duplicate + "remote_write:"), raw + "scrape_configs: []\n"):
            await self.seed(invalid)
            with self.assertRaises(PromConfigError):
                await self.add()
            self.assertEqual(await self.fs.read_text("prometheus.yml"), invalid)

    async def test_defaults_are_stable_and_node_target_semantics_stay_separate(self):
        await self.seed()
        result = await self.add(probe={"exporter": "blackbox:9115"})
        repeat = await self.add(probe={"exporter": "blackbox:9115"})
        self.assertEqual(result["job"], repeat["job"])
        self.assertFalse(repeat["changed"])
        node = await self.svc.add_target(address="172.16.0.14:9100", labels={"asset": "ROMI"})
        self.assertTrue(node["ok"])
        self.assertIn("172.16.0.14:9100", await self.fs.read_text("file_sd/ayana-nodes.json"))
        with self.assertRaises(PromConfigError):
            await self.svc.add_target(address=URL)

    async def test_invalid_inputs_do_not_touch_configuration(self):
        await self.seed()
        cases = [
            {"address": u} for u in ("file:///etc/passwd", "http://u:p@host/", "http://host/#fragment",
                                      "http://host/\nnext", "http://host/\rnext", "http://host/\x00", "http://host:0/",
                                      "http://host:65536/", "http:///path", "http://a\\b/")
        ]
        cases += [{"probe": {**PROBE, "exporter": e}} for e in (
            "http://blackbox:9115", "blackbox", "blackbox:0", "blackbox:65536", "a:9115/path",
            "u:p@host:9115", "blackbox:9115\n", "a:9115?x=y", "a:9115#x", "a:9115;id",
        )]
        cases += [{"probe": {**PROBE, "module": "http_2xx\nanything"}}, {"probe": {**PROBE, "job_name": "x\njob"}},
                  {"probe": {**PROBE, "relabel_configs": []}}, {"probe": []},
                  {"labels": {"__param_target": "http://other/"}}, {"labels": {"job": "other"}},
                  {"labels": {"instance": "other"}}]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(PromConfigError):
                await self.add(**args)
            self.assertEqual(await self.fs.read_text("prometheus.yml"), BASE)
        self.svc._try_reload.assert_not_awaited()

    async def test_query_and_ipv6_are_encoded_as_yaml_data(self):
        await self.seed()
        address = "https://[fd00::1]:8443/health?x=1&y=a:b"
        await self.add(address=address, probe={**PROBE, "exporter": "[fd00::2]:9115"})
        job = parse_simple_yaml(await self.fs.read_text("prometheus.yml"))["scrape_configs"][1]
        self.assertEqual(job["static_configs"][0]["targets"], [address])
        self.assertEqual(job["relabel_configs"][-1]["replacement"], "[fd00::2]:9115")

    async def test_promtool_failure_restores_original_and_reports_failure(self):
        await self.seed()
        self.svc.require_promtool = True
        self.svc._run_promtool_check = AsyncMock(return_value={"ok": False, "error": "invalid config"})
        with self.assertRaises(PromConfigError) as error:
            await self.add()
        self.assertEqual(error.exception.code, "promtool_failed")
        self.assertEqual(await self.fs.read_text("prometheus.yml"), BASE)
        self.assertEqual(self.svc._txn_seq, 0)

    async def test_reload_failure_restores_original_and_reports_failure(self):
        await self.seed()
        self.svc._try_reload = AsyncMock(side_effect=[{"ok": False, "status": 403}, {"ok": True}])
        with self.assertRaises(PromConfigError) as error:
            await self.add()
        self.assertEqual(error.exception.code, "reload_failed")
        self.assertEqual(await self.fs.read_text("prometheus.yml"), BASE)
        self.assertEqual(self.svc._try_reload.await_count, 2)

    async def test_missing_config_and_unsupported_layouts_fail_closed(self):
        with self.assertRaises(PromConfigError):
            await self.add()
        for raw in ("scrape_configs: [{job_name: existing}]\n", "scrape_configs: &jobs\n  - job_name: x\n"):
            await self.seed(raw)
            with self.assertRaises(PromConfigError):
                await self.add()
            self.assertEqual(await self.fs.read_text("prometheus.yml"), raw)
        self.svc._try_reload.assert_not_awaited()

    async def test_empty_and_unindented_scrape_lists(self):
        for raw in ("global: {}\n", "scrape_configs: [] # empty\nremote_write:\n  - url: http://metrics.example/write\n", "scrape_configs:\n- job_name: existing\n  static_configs: []\n"):
            with self.subTest(raw=raw):
                await self.seed(raw)
                await self.add()
                jobs = parse_simple_yaml(await self.fs.read_text("prometheus.yml"))["scrape_configs"]
                self.assertEqual(jobs[-1]["job_name"], PROBE["job_name"])

    async def test_concurrent_probe_additions_preserve_both_jobs(self):
        await self.seed()
        await asyncio.gather(self.add(), self.add(address="http://172.16.0.14:8081/", probe={**PROBE, "job_name": "other-probe"}))
        jobs = parse_simple_yaml(await self.fs.read_text("prometheus.yml"))["scrape_configs"]
        self.assertEqual({j["job_name"] for j in jobs}, {"prometheus", "romi-nginx-blackbox", "other-probe"})


class ProbeWebApiTests(unittest.IsolatedAsyncioTestCase):
    """POST /api/promconfig/targets 透传 probe 参数（界面上加域名的通道）。"""

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "web.db")
        self.fs = LocalConfigFS(Path(self.tmp.name) / "prom")
        self.svc = PromConfigService(self.db, self.fs, require_promtool=False)
        self.svc._try_reload = AsyncMock(return_value={"ok": True})
        await self.fs.write_text("prometheus.yml", BASE)
        self.auth = AuthService(self.db, pepper="test", session_ttl=3600, max_failed=5, lockout=60)
        self.auth.create_user("admin", "test-password", is_admin=True)
        self.login = self.auth.login("admin", "test-password")
        self.app = WebApp(self.db, self.auth, AccessControl(self.db), None, None,
                          static_dir=Path(self.tmp.name), promconfig=self.svc)

    async def asyncTearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def request(self, body):
        async def read_json():
            return body
        return SimpleNamespace(
            cookies={SESSION_COOKIE: self.login["session_id"]},
            headers={"X-CSRF-Token": self.login["csrf_token"]}, remote="", method="POST",
            rel_url=SimpleNamespace(query={}, path="/api/promconfig/targets"), json=read_json, match_info={},
        )

    async def add(self, body):
        response = await self.app.api_promconfig_target_add(self.request(body))
        return response, json.loads(response.body)

    async def test_probe_body_creates_blackbox_job(self):
        response, data = await self.add({
            "address": "https://www.hctdelec.com",
            "labels": {"asset": "e-waf", "service": "www.hctdelec.com"},
            "probe": {"exporter": "101.37.166.214:9115", "module": "http_2xx", "job_name": "site-probe-www"},
        })
        self.assertEqual(response.status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["probe"], {"exporter": "101.37.166.214:9115", "module": "http_2xx"})
        job = parse_simple_yaml(await self.fs.read_text("prometheus.yml"))["scrape_configs"][1]
        self.assertEqual(job["job_name"], "site-probe-www")
        self.assertEqual(job["metrics_path"], "/probe")
        self.assertEqual(job["static_configs"], [{"targets": ["https://www.hctdelec.com"],
                                                  "labels": {"asset": "e-waf", "service": "www.hctdelec.com"}}])
        self.assertEqual(job["relabel_configs"][-1], {"target_label": "__address__",
                                                      "replacement": "101.37.166.214:9115"})

    async def test_body_without_probe_keeps_the_node_target_path(self):
        response, data = await self.add({"address": "10.0.0.5:9100", "labels": {"asset": "web-01"}})
        self.assertEqual(response.status, 200)
        self.assertTrue(data["ok"])
        self.assertNotIn("probe", data)
        raw = await self.fs.read_text("prometheus.yml")
        self.assertNotIn("/probe", raw)
        items = json.loads(await self.fs.read_text("file_sd/ayana-nodes.json"))
        self.assertEqual(items, [{"targets": ["10.0.0.5:9100"], "labels": {"asset": "web-01"}}])

    async def test_invalid_probe_body_is_rejected_without_writing(self):
        before = await self.fs.read_text("prometheus.yml")
        response, data = await self.add({
            "address": "https://www.hctdelec.com",
            "probe": {"exporter": "101.37.166.214:9115", "surprise": "x"},
        })
        self.assertEqual(response.status, 400)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "bad_probe")
        self.assertEqual(await self.fs.read_text("prometheus.yml"), before)


if __name__ == "__main__":
    unittest.main()
