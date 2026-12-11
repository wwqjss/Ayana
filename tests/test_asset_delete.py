"""删除即真删：未登记/已删除资产的告警不进事件（asset_busy → 可强制删除）。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ayana.alertmanager import AlertIngest
from ayana.db import Database, now
from ayana.incidents import IncidentService
from ayana.notify import Notifier


def make_asset(db, aid):
    db.execute(
        "INSERT INTO assets(id,display_name,read_alias,write_alias,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?)",
        (aid, aid, aid, aid + "-exec", now(), now()),
    )


def am_payload(asset, *, status="firing", alertname="TargetDown"):
    return {
        "alerts": [{
            "status": status,
            "labels": {"alertname": alertname, "asset": asset, "service": "web", "severity": "warning"},
            "startsAt": "2026-01-01T00:00:00Z",
        }]
    }


class AssetRegistrationGateTests(unittest.TestCase):
    """只有登记在册的主机才产生事件。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(str(Path(self.tmp.name) / "t.db"))
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.close)
        self.inc = IncidentService(self.db)
        self.notifier = Notifier(self.db)
        self.ingest = AlertIngest(self.db, incidents=self.inc, notifier=self.notifier)

    def test_registered_asset_alerts(self):
        make_asset(self.db, "host-a")
        self.ingest.ingest_webhook(am_payload("host-a"))
        rows = self.db.query("SELECT * FROM incidents")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["asset_id"], "host-a")

    def test_unregistered_asset_creates_no_incident(self):
        self.ingest.ingest_webhook(am_payload("ghost"))
        self.assertEqual(self.db.query("SELECT * FROM incidents"), [])
        self.assertEqual(self.db.query("SELECT * FROM notification_outbox"), [])

    def test_deleted_asset_stays_silent(self):
        make_asset(self.db, "host-a")
        self.db.execute("DELETE FROM assets WHERE id='host-a'")
        self.ingest.ingest_webhook(am_payload("host-a"))
        self.assertEqual(self.db.query("SELECT * FROM incidents"), [])

    def test_reregistered_asset_alerts_again(self):
        make_asset(self.db, "host-a")
        self.db.execute("DELETE FROM assets WHERE id='host-a'")
        make_asset(self.db, "host-a")
        self.ingest.ingest_webhook(am_payload("host-a"))
        self.assertEqual(len(self.db.query("SELECT * FROM incidents")), 1)


class AssetDeleteApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.close)
        self.incidents = IncidentService(self.db)
        from ayana.web import WebApp

        prom = SimpleNamespace(targets=self.empty_targets, base_url="")
        self.app = WebApp(self.db, None, self.incidents, prom, static_dir=Path(self.tmp.name))
        self.app._require_auth = lambda req: {"username": "root", "is_admin": True}
        self.app._check_csrf = lambda *args: None
        self.sess = {"username": "root", "is_admin": True}

    async def empty_targets(self):
        return []

    def request(self, *, query=None, body=None):
        payload = body if body is not None else {}

        async def empty_body():
            return payload

        return SimpleNamespace(
            match_info={"asset_id": "host-a"},
            rel_url=SimpleNamespace(query=query or {}),
            headers={},
            json=empty_body,
        )

    def _seed(self, *, open_incidents=1):
        make_asset(self.db, "host-a")
        self.db.execute("INSERT INTO objects(id,asset_id,kind,name,created_at) VALUES('o1','host-a','service','web',?)", (now(),))
        for i in range(open_incidents):
            self.db.execute(
                "INSERT INTO incidents(id,title,asset_id,status,stage,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (f"inc{i}", "t", "host-a", "open", "pending", now(), now()),
            )

    async def test_delete_refused_when_open_incidents(self):
        self._seed(open_incidents=2)
        res = await self.app.api_asset_delete(self.request())
        self.assertEqual(res.status, 409)
        data = json.loads(res.body)
        self.assertEqual(data["error"], "asset_busy")
        self.assertEqual(data["open_incidents"], 2)
        self.assertIn("未关闭事件", data["hint"])
        self.assertIsNotNone(self.db.query_one("SELECT 1 FROM assets WHERE id='host-a'"))

    async def test_force_delete_closes_incidents_and_removes_asset(self):
        self._seed(open_incidents=2)
        res = await self.app.api_asset_delete(self.request(query={"force": "1"}))
        self.assertEqual(res.status, 200)
        data = json.loads(res.body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["closed_incidents"], 2)
        self.assertIsNone(self.db.query_one("SELECT 1 FROM assets WHERE id='host-a'"))
        self.assertEqual(self.db.query("SELECT * FROM objects WHERE asset_id='host-a'"), [])
        for i in range(2):
            inc = self.db.query_one(f"SELECT * FROM incidents WHERE id='inc{i}'")
            self.assertEqual(inc["status"], "closed")
            self.assertEqual(inc["outcome"], "closed_unverified")
        # 删除即真删：同名告警不再产生事件，无需墓碑
        self.assertEqual(self.db.query("SELECT value FROM meta WHERE key='deleted_assets'"), [])

    async def test_force_via_body(self):
        self._seed(open_incidents=1)
        res = await self.app.api_asset_delete(self.request(body={"force": True}))
        self.assertEqual(res.status, 200)
        self.assertIsNone(self.db.query_one("SELECT 1 FROM assets WHERE id='host-a'"))

    async def test_delete_without_open_incidents_works(self):
        self._seed(open_incidents=0)
        res = await self.app.api_asset_delete(self.request())
        self.assertEqual(res.status, 200)
        self.assertIsNone(self.db.query_one("SELECT 1 FROM assets WHERE id='host-a'"))

    async def test_delete_missing_asset404(self):
        res = await self.app.api_asset_delete(self.request())
        self.assertEqual(res.status, 404)


if __name__ == "__main__":
    unittest.main()
