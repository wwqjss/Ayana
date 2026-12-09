"""面板持久化、预览与 Web 路由（只读渲染，不执行任何命令）。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

from ayana.auth import AuthService
from ayana.db import Database, now
from ayana.dashboards import Dashboards, PanelError
from ayana.incidents import IncidentService
from ayana.monitor import HostMonitor
from ayana.web import SESSION_COOKIE, WebApp


class DashboardUnitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "unit.db")
        self.addCleanup(self.db.close)
        self.db.execute(
            "INSERT INTO assets(id,display_name,read_alias,write_alias,prom_asset,created_at,updated_at)"
            " VALUES('host','Host','host','host','HostAlias',1,1)"
        )

    def panel(self, **changes):
        return {"title": "CPU", "scope": "asset:host", "kind": "trend", "source": "metric",
                "metric_keys": ["cpu"], **changes}

    async def test_panel_crud_persists_and_deletion_never_resurrects_defaults(self):
        panels = Dashboards(self.db)
        defaults = panels.list("host")
        saved = panels.upsert(self.panel(), actor="web")["panel"]
        self.assertEqual(saved, next(p for p in panels.list("host") if p["id"] == saved["id"]))
        current = saved
        edited = panels.upsert({**current, "title": "Edited"}, actor="web")["panel"]
        with self.assertRaises(PanelError):
            panels.upsert(current, actor="stale")
        for p in [*defaults, edited]:
            panels.remove(p["id"], revision=p["revision"], actor="test")
        self.assertEqual(Dashboards(self.db).list("host"), [])

    async def test_panel_preview_preserves_missing_values_and_overrides_metric_thresholds(self):
        panels = Dashboards(self.db)
        missing = await panels.evaluate(self.panel(), asset_id="host")
        self.assertIsNone(missing["series"][0]["value"])
        history = {"metrics": {"cpu": {"key": "cpu", "value": 90, "state": "bad", "points": []}}}
        result = await panels.evaluate(self.panel(thresholds={"warn": 95, "bad": 99}),
                                       asset_id="host", history=history)
        self.assertEqual(result["series"][0]["state"], "ok")
        self.assertEqual(history["metrics"]["cpu"]["state"], "bad")
        for args in ({"kind": []}, {"source": {}}, {"thresholds": {"warn": float("nan")}},
                     {"scope": "asset:missing"}, {"enabled": 1}):
            with self.subTest(args=args), self.assertRaises(PanelError):
                panels.upsert(self.panel(**args), actor="test")

    async def test_custom_promql_escapes_label_and_caps_series(self):
        label = 'rack:"one"'
        self.db.execute("UPDATE assets SET prom_asset=? WHERE id='host'", (label,))
        prom = SimpleNamespace(query=AsyncMock(return_value={"result": [{"metric": {}, "value": 3}]}))
        panel = self.panel(source="promql", kind="stat", query='up{asset="$asset"}', unit="items")
        result = await Dashboards(self.db, prom).evaluate(panel, asset_id="host")
        prom.query.assert_awaited_once_with("up{asset=" + json.dumps(label) + "}")
        self.assertEqual(result["series"][0]["value"], 3)
        self.assertEqual(result["series"][0]["unit"], "items")
        prom.query.return_value = {"result": [{"metric": {}, "value": 0}] * 21}
        with self.assertRaises(PanelError):
            await Dashboards(self.db, prom).evaluate(panel, asset_id="host")


class DashboardWebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "web.db")
        self.addCleanup(self.db.close)
        self.auth = AuthService(self.db, pepper="test", session_ttl=3600, max_failed=5, lockout=60)
        for username, admin in (("operator", True), ("viewer", False)):
            self.auth.create_user(username, "test-password", is_admin=admin)
        self.admin = self.auth.login("operator", "test-password")
        self.viewer = self.auth.login("viewer", "test-password")
        self.db.execute(
            "INSERT INTO assets(id,display_name,read_alias,write_alias,prom_asset,created_at,updated_at)"
            " VALUES('host','Host','host','host','HostAlias',1,1)"
        )
        self.stamp = now()
        sample = {"metric": {}, "value": 42.5, "sample_at": self.stamp}
        self.prom = SimpleNamespace(query=AsyncMock(return_value={"result": [sample]}),
                                    query_range_raw=AsyncMock(return_value=[sample]))
        self.app = WebApp(self.db, self.auth, None, IncidentService(self.db), self.prom,
                          static_dir=Path(self.temp.name), host_monitor=HostMonitor(self.prom))
        self.client = TestClient(TestServer(self.app.build()))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    def panel(self, **changes):
        return {"title": "CPU", "scope": "asset:host", "kind": "trend", "source": "metric",
                "metric_keys": ["cpu"], **changes}

    async def request(self, method, path, session=None, *, csrf=True, **kwargs):
        if session:
            kwargs["cookies"] = {SESSION_COOKIE: session["session_id"]}
            if csrf:
                kwargs["headers"] = {"X-CSRF-Token": session["csrf_token"]}
        return await self.client.request(method, path, **kwargs)

    async def test_metric_preview_uses_monitor_data_and_does_not_save(self):
        before = Dashboards(self.db).list("host")
        response = await self.request("POST", "/api/dashboard/preview", self.viewer,
                                      json={"asset_id": "host", "panel": self.panel(), "range": "6h"})
        self.assertEqual(response.status, 200, await response.text())
        result = await response.json()
        self.assertTrue(result["ok"])
        self.assertEqual(result["series"][0]["value"], 42.5)
        self.assertEqual(result["series"][0]["points"], [{"t": self.stamp, "v": 42.5}])
        queries = self.prom.query_range_raw.await_args_list
        self.assertTrue(queries)
        self.assertTrue(all("HostAlias" in call.args[0] for call in queries))
        self.assertEqual(queries[0].kwargs["step"], 300)
        self.assertEqual(Dashboards(self.db).list("host"), before)

    async def test_save_read_conflict_and_remove_share_persisted_revisions(self):
        response = await self.request("POST", "/api/dashboard/panels", self.admin, json=self.panel())
        self.assertEqual(response.status, 200, await response.text())
        original = (await response.json())["panel"]
        response = await self.request("POST", "/api/dashboard/panels", self.admin,
                                      json={**original, "title": "CPU 更新", "width": 2})
        self.assertEqual(response.status, 200, await response.text())
        edited = (await response.json())["panel"]
        self.assertEqual(edited["revision"], original["revision"] + 1)
        response = await self.request("GET", "/api/dashboard/panels?asset_id=host", self.viewer)
        self.assertIn(edited, (await response.json())["panels"])
        for method, path, body in (
            ("POST", "/api/dashboard/panels", original),
            ("DELETE", "/api/dashboard/panels/" + original["id"], {"revision": original["revision"]}),
        ):
            response = await self.request(method, path, self.admin, json=body)
            self.assertEqual(response.status, 400, await response.text())
        response = await self.request("DELETE", "/api/dashboard/panels/" + edited["id"], self.admin,
                                      json={"revision": edited["revision"]})
        self.assertEqual(response.status, 200, await response.text())
        response = await self.request("GET", "/api/dashboard/panels?asset_id=host", self.viewer)
        self.assertNotIn(edited["id"], [p["id"] for p in (await response.json())["panels"]])
        self.assertEqual(self.db.query_one("SELECT COUNT(*) FROM audit_log WHERE entry='dashboard_saved'")[0], 2)

    async def test_routes_enforce_auth_admin_and_csrf_before_mutation(self):
        original = Dashboards(self.db).list("host")
        routes = (
            ("GET", "/api/dashboard/panels", None),
            ("POST", "/api/dashboard/preview", {"asset_id": "host", "panel": self.panel()}),
            ("POST", "/api/dashboard/panels", self.panel()),
            ("DELETE", "/api/dashboard/panels/" + original[0]["id"], {"revision": original[0]["revision"]}),
        )
        for method, path, body in routes:
            with self.subTest(method=method, path=path):
                response = await self.request(method, path, json=body)
                self.assertEqual(response.status, 401, await response.text())
                if method != "GET":
                    response = await self.request(method, path, self.admin, csrf=False, json=body)
                    self.assertEqual(response.status, 403, await response.text())
                if method in ("POST", "DELETE") and path != "/api/dashboard/preview":
                    response = await self.request(method, path, self.viewer, json=body)
                    self.assertEqual(response.status, 403, await response.text())
        self.assertEqual(Dashboards(self.db).list("host"), original)
        self.prom.query.assert_not_awaited()

    async def test_preview_unavailable_data_and_invalid_inputs_are_explicit(self):
        from ayana.prom import PromError
        self.prom.query_range_raw.side_effect = PromError("cannot connect")
        response = await self.request("POST", "/api/dashboard/preview", self.viewer,
                                      json={"asset_id": "host", "panel": self.panel()})
        self.assertEqual(response.status, 200, await response.text())
        series = (await response.json())["series"][0]
        self.assertIsNone(series["value"])
        self.assertEqual(series["state"], "not_configured")
        for body in ([], {"asset_id": "missing", "panel": self.panel()},
                     {"asset_id": "host", "panel": self.panel(metric_keys=["unknown"])}):
            response = await self.request("POST", "/api/dashboard/preview", self.viewer, json=body)
            self.assertEqual(response.status, 400, await response.text())


if __name__ == "__main__":
    unittest.main()
