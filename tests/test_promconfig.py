"""Prometheus 可视化配置管理单测（不触网、不碰生产）。"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.db import Database
from ayana.promconfig import (
    ALERT_TEMPLATES,
    LocalConfigFS,
    PromConfigError,
    PromConfigService,
    build_rule_yaml_from_template,
    dump_simple_yaml,
    ensure_file_sd_job,
    ensure_rule_files_entry,
    parse_simple_yaml,
    safe_rel_path,
    build_prom_config_service,
    _remove_job_block,
    _validate_job_name,
)


SAMPLE_PROM_YML = """\
# 手写配置，必须保留
global:
  scrape_interval: 15s
  evaluation_interval: 15s

rule_files:
  - rules/host.yml

scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ['localhost:9090']

  - job_name: node
    scrape_interval: 30s
    static_configs:
      - targets: ['10.0.0.1:9100']
        labels:
          env: prod
"""


class TestPathsAndYaml(unittest.TestCase):
    def test_safe_rel_path(self):
        self.assertEqual(safe_rel_path("prometheus.yml"), "prometheus.yml")
        self.assertEqual(safe_rel_path("rules/a.yml"), "rules/a.yml")
        with self.assertRaises(PromConfigError):
            safe_rel_path("../etc/passwd")
        with self.assertRaises(PromConfigError):
            safe_rel_path("/etc/prometheus.yml")
        with self.assertRaises(PromConfigError):
            safe_rel_path("a;rm -rf /")

    def test_parse_sample_config(self):
        data = parse_simple_yaml(SAMPLE_PROM_YML)
        self.assertIn("global", data)
        self.assertIn("scrape_configs", data)
        jobs = data["scrape_configs"]
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["job_name"], "prometheus")
        self.assertEqual(jobs[1]["job_name"], "node")
        self.assertEqual(data["rule_files"], ["rules/host.yml"])

    def test_surgical_insert_preserves_comments(self):
        raw = SAMPLE_PROM_YML
        new_raw, changed = ensure_rule_files_entry(raw, "rules/ayana-node-alerts.yml")
        self.assertTrue(changed)
        self.assertIn("# 手写配置，必须保留", new_raw)
        self.assertIn("rules/ayana-node-alerts.yml", new_raw)
        # 幂等
        again, changed2 = ensure_rule_files_entry(new_raw, "rules/ayana-node-alerts.yml")
        self.assertFalse(changed2)
        self.assertEqual(again, new_raw)

    def test_surgical_insert_job(self):
        new_raw, changed = ensure_file_sd_job(SAMPLE_PROM_YML)
        self.assertTrue(changed)
        self.assertIn("job_name: ayana-nodes", new_raw)
        self.assertIn("file_sd/ayana-nodes.json", new_raw)
        self.assertIn("# 手写配置，必须保留", new_raw)
        # 不破坏原 job
        self.assertIn("job_name: node", new_raw)
        again, ch2 = ensure_file_sd_job(new_raw)
        self.assertFalse(ch2)

    def test_dump_and_parse_roundtrip_rule(self):
        tpl = ALERT_TEMPLATES[0]
        text, meta = build_rule_yaml_from_template(tpl, threshold=90, duration="10m", severity="critical")
        data = parse_simple_yaml(text)
        rules = data["groups"][0]["rules"]
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["alert"], "NodeCpuHigh")
        self.assertEqual(rules[0]["for"], "10m")
        self.assertEqual(rules[0]["labels"]["severity"], "critical")
        self.assertIn("90", rules[0]["expr"])


class FakeReloadProm:
    """伪 Prometheus：reload 总是 200。"""

    base_url = "http://127.0.0.1:9090"


class FailReloadProm:
    base_url = "http://127.0.0.1:9090"


class TestPromConfigService(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "prom"
        self.fs = LocalConfigFS(self.base)
        self.db = Database(Path(self.tmp.name) / "t.db")
        self.svc = PromConfigService(
            self.db, self.fs, prom=None, require_promtool=False
        )
        self.svc._try_reload = self._reload_ok
        # 写入样本配置
        asyncio.run(self.fs.write_text("prometheus.yml", SAMPLE_PROM_YML))

    async def _reload_ok(self):
        return {"ok": True, "status": 200}

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_read_config(self):
        data = asyncio.run(self.svc.read_config())
        self.assertTrue(data["ok"])
        self.assertIn("# 手写配置，必须保留", data["raw"])
        self.assertEqual(len(data["jobs"]), 2)
        self.assertIn("rules/host.yml", data["rule_files"])

    def test_add_target_creates_file_sd_and_links(self):
        r = asyncio.run(
            self.svc.add_target(address="10.0.0.5:9100", labels={"asset": "nerv"}, actor="tester")
        )
        self.assertTrue(r["ok"])
        # file_sd 存在
        raw = asyncio.run(self.fs.read_text("file_sd/ayana-nodes.json"))
        items = json.loads(raw)
        self.assertEqual(items[0]["targets"], ["10.0.0.5:9100"])
        self.assertEqual(items[0]["labels"]["asset"], "nerv")
        # prometheus.yml 被外科更新，原文注释仍在
        cfg = asyncio.run(self.fs.read_text("prometheus.yml"))
        self.assertIn("# 手写配置，必须保留", cfg)
        self.assertIn("job_name: ayana-nodes", cfg)
        self.assertIn("rules/ayana-node-alerts.yml", cfg)
        # 重复添加拒绝
        with self.assertRaises(PromConfigError):
            asyncio.run(self.svc.add_target(address="10.0.0.5:9100", actor="tester"))

    def test_update_and_delete_target(self):
        asyncio.run(self.svc.add_target(address="10.0.0.5:9100", labels={"asset": "nerv"}, actor="t"))
        asyncio.run(
            self.svc.update_target(address="10.0.0.5:9100", new_address="10.0.0.6:9100", labels={"asset": "sora"}, actor="t")
        )
        raw = asyncio.run(self.fs.read_text("file_sd/ayana-nodes.json"))
        items = json.loads(raw)
        self.assertEqual(items[0]["targets"], ["10.0.0.6:9100"])
        self.assertEqual(items[0]["labels"]["asset"], "sora")
        asyncio.run(self.svc.delete_target(address="10.0.0.6:9100", actor="t"))
        raw2 = asyncio.run(self.fs.read_text("file_sd/ayana-nodes.json"))
        self.assertEqual(json.loads(raw2), [])

    def test_delete_job_removes_only_that_block(self):
        r = asyncio.run(self.svc.delete_job(job_name="node", actor="t"))
        self.assertTrue(r["ok"])
        self.assertEqual(r["targets"], ["10.0.0.1:9100"])
        cfg = asyncio.run(self.fs.read_text("prometheus.yml"))
        self.assertNotIn("job_name: node", cfg)
        self.assertIn("job_name: prometheus", cfg)
        # 相邻 job、手写注释与其它段落都要原样保留
        self.assertIn("# 手写配置，必须保留", cfg)
        self.assertIn("rules/host.yml", cfg)
        self.assertIn("localhost:9090", cfg)

    def test_delete_job_unknown_is_not_found(self):
        with self.assertRaises(PromConfigError) as ctx:
            asyncio.run(self.svc.delete_job(job_name="nope", actor="t"))
        self.assertEqual(ctx.exception.code, "job_not_found")
        # 失败不得改动配置
        self.assertIn("job_name: node", asyncio.run(self.fs.read_text("prometheus.yml")))

    def test_delete_job_rejects_managed_and_bad_names(self):
        # ayana-nodes 由目标增删托管，整块删除会孤儿化 file_sd
        asyncio.run(self.svc.add_target(address="10.0.0.5:9100", actor="t"))
        with self.assertRaises(PromConfigError) as ctx:
            asyncio.run(self.svc.delete_job(job_name="ayana-nodes", actor="t"))
        self.assertEqual(ctx.exception.code, "job_not_managed")
        for bad in ("", "a b", "a:b", "a#b", "node\n  - job_name: x"):
            with self.assertRaises(PromConfigError):
                asyncio.run(self.svc.delete_job(job_name=bad, actor="t"))

    def test_remove_job_block_keeps_relabel_of_other_jobs(self):
        raw = (
            "scrape_configs:\n"
            "  - job_name: a\n"
            "    relabel_configs:\n"
            "      - target_label: __address__\n"
            "        replacement: 10.0.0.9:9115\n"
            "\n"
            "  - job_name: b\n"
            "    static_configs:\n"
            "      - targets: ['10.0.0.9:9116']\n"
            "\n"
            "  - job_name: c\n"
            "    static_configs:\n"
            "      - targets: ['10.0.0.7:9100']\n"
        )
        new, targets = _remove_job_block(raw, "b")
        self.assertEqual(targets, ["10.0.0.9:9116"])
        self.assertNotIn("job_name: b", new)
        # 别的 job 里出现的同一地址属于 relabel replacement，必须留下
        self.assertIn("replacement: 10.0.0.9:9115", new)
        self.assertIn("job_name: a", new)
        self.assertIn("job_name: c", new)
        self.assertIn("10.0.0.7:9100", new)

    def test_remove_job_block_spares_neighbours(self):
        raw = (
            "scrape_configs:\n"
            "  - job_name: a\n"
            "    x: 1\n"
            "\n"
            "  # 这段注释属于 c\n"
            "  - job_name: c\n"
            "    x: 2\n"
        )
        new, _ = _remove_job_block(raw, "a")
        self.assertIn("# 这段注释属于 c", new)
        self.assertIn("job_name: c", new)
        self.assertNotIn("job_name: a", new)

    def test_bad_target_rejected(self):
        with self.assertRaises(PromConfigError):
            asyncio.run(self.svc.add_target(address="10.0.0.5; rm -rf /", actor="t"))
        with self.assertRaises(PromConfigError):
            asyncio.run(self.svc.add_target(address="10.0.0.5", actor="t"))

    def test_apply_template_and_update(self):
        r = asyncio.run(
            self.svc.apply_template(
                template_id="cpu_high", threshold=90, duration="10m", severity="critical", actor="t"
            )
        )
        self.assertTrue(r["ok"])
        rules = asyncio.run(self.svc.read_rules())
        managed = next(f for f in rules["files"] if f["path"] == "rules/ayana-node-alerts.yml")
        self.assertTrue(managed["editable"])
        alerts = [x["alert"] for g in managed["groups"] for x in g["rules"]]
        self.assertIn("NodeCpuHigh", alerts)
        # 更新阈值/停用
        asyncio.run(
            self.svc.update_rule(
                file_path="rules/ayana-node-alerts.yml",
                alert="NodeCpuHigh",
                enabled=False,
                actor="t",
            )
        )
        rules2 = asyncio.run(self.svc.read_rules())
        managed2 = next(f for f in rules2["files"] if f["path"] == "rules/ayana-node-alerts.yml")
        alerts2 = [x["alert"] for g in managed2["groups"] for x in g["rules"]]
        self.assertNotIn("NodeCpuHigh", alerts2)

    def test_refuse_write_unmanaged_rules(self):
        with self.assertRaises(PromConfigError):
            asyncio.run(
                self.svc.update_rule(
                    file_path="rules/host.yml", alert="Whatever", enabled=False, actor="t"
                )
            )

    def test_list_targets_mixed(self):
        asyncio.run(self.svc.add_target(address="10.0.0.5:9100", labels={"asset": "nerv"}, actor="t"))
        data = asyncio.run(self.svc.list_targets())
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["file_sd_targets"]), 1)
        # 静态目标仍在
        static_addrs = [t["address"] for t in data["config_targets"] if t.get("address")]
        self.assertTrue(any("10.0.0.1:9100" in a for a in static_addrs))

    def test_backup_rollback(self):
        before = asyncio.run(self.fs.read_text("prometheus.yml"))
        asyncio.run(self.svc.add_target(address="10.0.0.5:9100", actor="t"))
        after = asyncio.run(self.fs.read_text("prometheus.yml"))
        self.assertNotEqual(before, after)
        r = asyncio.run(self.svc.rollback_last(path="prometheus.yml", actor="t"))
        self.assertTrue(r["ok"])
        restored = asyncio.run(self.fs.read_text("prometheus.yml"))
        self.assertEqual(restored, before)

    def test_audit_written(self):
        asyncio.run(self.svc.add_target(address="10.0.0.5:9100", actor="tester"))
        rows = self.db.query("SELECT entry, actor_id FROM audit_log WHERE entry LIKE 'promconfig_%'")
        self.assertTrue(any(r["entry"] == "promconfig_target_add" for r in rows))

    def test_overview(self):
        data = asyncio.run(self.svc.overview())
        self.assertIn("fs", data)
        self.assertTrue(data["files"]["prometheus.yml"]["exists"])


class TestBuildService(unittest.TestCase):
    def test_local_mode(self):
        tmp = tempfile.TemporaryDirectory()
        db = None
        try:
            cfg = {"base_dir": tmp.name, "prometheus_config": {"local_dir": "prom"}}
            db = Database(Path(tmp.name) / "x.db")
            svc = build_prom_config_service(db, cfg)
            self.assertEqual(svc.fs.describe()["mode"], "local")
            self.assertIn("prom", svc.fs.describe()["base_dir"])
        finally:
            if db is not None:
                db.close()
            tmp.cleanup()


class TestSecurityFailClosed(unittest.TestCase):
    """审查 P1：校验/重载失败必须失败关闭；路径/监听/规则无损。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "prom"
        self.fs = LocalConfigFS(self.base)
        self.db = Database(Path(self.tmp.name) / "t.db")
        asyncio.run(self.fs.write_text("prometheus.yml", SAMPLE_PROM_YML))

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_promtool_missing_fails_closed(self):
        svc = PromConfigService(self.db, self.fs, require_promtool=True)

        async def _reload_ok():
            return {"ok": True}

        svc._try_reload = _reload_ok
        # 主机可能安装 promtool 或 Docker；模拟所有候选程序缺失，覆盖真实失败关闭分支。
        with patch("ayana.promconfig.asyncio.create_subprocess_exec", new_callable=AsyncMock,
                   side_effect=FileNotFoundError("simulated missing executable")) as spawn:
            with self.assertRaises(PromConfigError) as ctx:
                asyncio.run(svc.add_target(address="10.0.0.5:9100", actor="t"))
        self.assertGreater(spawn.await_count, 0)
        self.assertIn(ctx.exception.code, ("promtool_failed", "promtool_not_found"))
        self.assertIn("promtool_not_found", str(ctx.exception))

    def test_reload_failure_rolls_back(self):
        svc = PromConfigService(self.db, self.fs, require_promtool=False)

        async def _reload_fail():
            return {"ok": False, "status": 403}

        svc._try_reload = _reload_fail
        before = asyncio.run(self.fs.read_text("prometheus.yml"))
        with self.assertRaises(PromConfigError):
            asyncio.run(svc.add_target(address="10.0.0.5:9100", actor="t"))
        after = asyncio.run(self.fs.read_text("prometheus.yml"))
        self.assertEqual(before, after)

    def test_symlink_escape_rejected(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.yml").write_text("password: hunter2")
        link = self.base / "rules"
        self.base.mkdir(exist_ok=True)
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlink not supported")
        with self.assertRaises(PromConfigError):
            asyncio.run(self.fs.read_text("rules/secret.yml"))

    def test_managed_rules_refuse_when_complex(self):
        # 已有复杂规则文件：禁止用模板覆盖
        asyncio.run(self.fs.write_text("rules/ayana-node-alerts.yml", "groups:\n  - name: x\n    rules:\n      - alert: A\n        expr: up\n        labels:\n          x: y\n          z: w\n"))
        # unknown keys → complex? labels are allowed. force unknown key
        asyncio.run(
            self.fs.write_text(
                "rules/ayana-node-alerts.yml",
                "groups:\n  - name: x\n    rules:\n      - alert: A\n        expr: up\n        keep_firing_for: 5m\n",
            )
        )
        svc = PromConfigService(self.db, self.fs, require_promtool=False)

        async def _reload_ok():
            return {"ok": True}

        svc._try_reload = _reload_ok
        with self.assertRaises(PromConfigError):
            asyncio.run(svc.apply_template(template_id="cpu_high", actor="t"))

    def test_secret_redaction(self):
        from ayana.promconfig import _redact_secrets

        s = _redact_secrets("username: u\npassword: hunter2\ntoken: abcdef\n")
        self.assertNotIn("hunter2", s)
        self.assertNotIn("abcdef", s)
        self.assertIn("***", s)

    def test_yaml_multiline_scalar_quoted(self):
        from ayana.promconfig import dump_simple_yaml

        text = dump_simple_yaml({"expr": "up == 0\nsecond_line"})
        self.assertIn('"up == 0\\nsecond_line"', text)


class TestCapabilitiesRegistered(unittest.TestCase):
    def test_prom_caps(self):
        from ayana.capabilities import CAPABILITIES

        for name in (
            "promconfig.read",
            "promconfig.write",
        ):
            self.assertIn(name, CAPABILITIES)


if __name__ == "__main__":
    unittest.main()
