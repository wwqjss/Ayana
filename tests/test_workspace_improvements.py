"""Workspace fixes on isolated SQLite fixtures; no model, host, or notification sends."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer

from ayana.auth import AuthService
from ayana.db import Database, now
from ayana.dashboards import Dashboards, PanelError
from ayana.duty_session import DutySessionManager
from ayana.exttx import ExtTxService
from ayana.fmt import fmt_incident_open, fmt_incident_resolved
from ayana.incidents import IncidentService
from ayana.mcp_tools import OpsContext, OpsTools, McpToolError
from ayana.ops_constraints import OpsConstraints
from ayana.monitor import HostMonitor
from ayana.session_bridge import SessionBridge
from ayana.task_reports import TaskReports, ReportError
from ayana.web import SESSION_COOKIE, WebApp
from ayana.workspace_status import attention_items, monitoring_summary


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name)/"test.db")
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO assets(id,display_name,read_alias,write_alias,created_at,updated_at) VALUES('host','Host','host','host',1,1)")
        self.db.execute("INSERT INTO incidents(id,title,asset_id,object_id,status,generation,created_at,updated_at) VALUES('inc','host / nginx: TargetDown','host','nginx','open',1,1,2)")
        self.duty = DutySessionManager(self.db)
        self.sid = self.duty.create(origin="manual",title="Test")['session_id']
        self.duty.join_incident(self.sid,"inc",generation=1)
        self.db.execute("UPDATE duty_sessions SET remote_session_id='ses_test' WHERE id=?",(self.sid,))
        self.incidents = IncidentService(self.db)
        self.bridge = SessionBridge(self.db,duty=self.duty)
        self.tools = OpsTools(OpsContext(None,None,self.incidents,None,db=self.db,session_bridge=self.bridge,
                                       constraints=OpsConstraints(self.db),managed_context=True))
        self.meta = {"sessionId":"ses_test","turnId":"turn_1","actorId":"ayana"}
        self.web = WebApp(self.db,None,None,self.incidents,None,None,None,static_dir=Path(self.temp.name),duty=self.duty,session_bridge=self.bridge)
        self.web._require_auth = self.web._require_admin = lambda request: {"username":"admin","is_admin":True}
        self.web._visible_asset_ids = lambda user: {"host"}
        self.web._check_csrf = lambda request,user: None

    def request(self, *, body=None, **query):
        return SimpleNamespace(match_info={"sid":self.sid,"inc_id":"inc"},rel_url=SimpleNamespace(query=query),can_read_body=body is not None,json=AsyncMock(return_value=body))

    def write(self, status="unknown", generation=1, key="w"):
        self.db.execute("INSERT INTO session_write_ops(id,incident_id,session_id,action_key,status,target,created_at,updated_at) VALUES(?,'inc',?,?,?,'host',?,?)",(key,self.sid,key,status,now(),now()))
        self.db.audit("agent",self.sid,"mcp_host_exec_write",incident_id="inc",action_id=key,
                      detail={"generation":generation,"session_id":self.sid,"state":status})

    async def call(self,name,args):
        return await self.tools.call(name,args,invocation_context=self.meta)

    def panel(self, **changes):
        return {"title":"CPU","scope":"asset:host","kind":"trend","source":"metric","metric_keys":["cpu"],**changes}

    def recover(self, generation=1):
        self.db.execute("UPDATE incidents SET status='resolved',outcome='recovered',resolved_at=? WHERE id='inc'",(now(),))
        return self.db.event("incident_resolved","已恢复",incident_id="inc",payload={"generation":generation,"evidence":{"generation":generation,"verdict":"green"}})

    async def test_removal_is_immediate_and_unknown_execution_stays_protected(self):
        self.write()
        self.duty.set_runtime_state(self.sid,"running",receipt_status="running")
        abort = AsyncMock(side_effect=RuntimeError("offline"))
        self.web.mimo_serve = SimpleNamespace(client=lambda:SimpleNamespace(abort=abort))
        response = await asyncio.wait_for(self.web.api_agent_session_delete(self.request(body={"stop":True})),0.5)
        self.assertTrue(json.loads(response.body)["removed"])
        abort.assert_not_called()
        self.assertNotIn(self.sid,[s['id'] for s in self.duty.list_sessions()])
        self.assertFalse(self.duty.get(self.sid)["deleted_at"])
        self.assertEqual(self.db.query_one("SELECT status FROM session_write_ops")[0],"unknown")
        await self.duty.retry_delete_stops(SimpleNamespace(abort=abort))
        self.assertTrue(self.duty.get(self.sid)["delete_stop_error"])
        self.assertEqual(len(attention_items(self.db)),1)
        self.assertEqual((await self.web.api_agent_session_detail(self.request())).status,200)
        self.assertFalse(self.duty.tick_deletions())
        self.duty.set_runtime_state(self.sid,"idle",receipt_status="completed")
        self.db.execute("UPDATE session_write_ops SET status='done'")
        self.assertEqual(self.duty.tick_deletions(),[self.sid])
        self.assertEqual(attention_items(self.db),[])
        self.assertIsNotNone(self.db.query_one("SELECT * FROM incidents WHERE id='inc'"))

    async def test_duplicate_removal_keeps_one_audit_and_new_auto_slot(self):
        auto=self.duty.create(origin="auto")['session_id']
        self.duty.set_runtime_state(auto,"running",receipt_status="running")
        for _ in range(2): self.duty.request_delete(auto,actor="admin",stop=True)
        self.assertEqual(self.db.query_one("SELECT COUNT(*) FROM audit_log WHERE entry='agent_session_delete_requested'")[0],1)
        fresh=self.duty.create(origin="auto")['session_id']
        self.assertNotEqual(fresh,auto)
        self.assertNotIn(auto,[s['id'] for s in self.duty.list_sessions()])

    async def test_attention_deduplicates_cleanup_unknown_and_human_for_same_session(self):
        self.write()
        self.duty.request_delete(self.sid,actor="admin",stop=True)
        self.db.execute("UPDATE incidents SET need_human=1 WHERE id='inc'")
        items=attention_items(self.db,asset_ids={"host"})
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['incident_id'],'inc')
        self.assertGreaterEqual(len(items[0]['reasons']),3)
        self.assertEqual(attention_items(self.db,session_visible=lambda s:False,asset_ids=set()),[])

    async def test_unconfirmed_native_task_is_visible_without_a_host_write(self):
        from ayana.agent_state import compute_agent_state
        self.duty.set_runtime_state(self.sid,'unknown',receipt_status='unknown')
        self.assertEqual(compute_agent_state(self.db)['state'],'blocked')
        self.assertEqual([item['session_id'] for item in attention_items(self.db)],[self.sid])
        self.duty.set_runtime_state(self.sid,'idle',receipt_status='completed')
        self.assertEqual(attention_items(self.db),[])

    async def test_panel_crud_persists_and_deletion_never_resurrects_defaults(self):
        panels=Dashboards(self.db)
        defaults=panels.list("host")
        saved=await self.call("dashboard.upsert",self.panel())
        self.assertEqual(saved['panel'],next(p for p in panels.list('host') if p['id']==saved['panel']['id']))
        current=saved['panel']
        edited=panels.upsert({**current,"title":"Edited"},actor="web")['panel']
        with self.assertRaises(PanelError): panels.upsert(current,actor="stale")
        for p in [*defaults,edited]: panels.remove(p['id'],revision=p['revision'],actor="test")
        self.assertEqual(Dashboards(self.db).list('host'),[])
        self.assertEqual(self.db.query_one("SELECT COUNT(*) FROM session_write_ops")[0],0)
        self.assertEqual(self.db.query_one("SELECT COUNT(*) FROM incidents")[0],1)

    async def test_panel_preview_preserves_missing_values_and_overrides_metric_thresholds(self):
        panels=Dashboards(self.db)
        missing=await panels.evaluate(self.panel(),asset_id='host')
        self.assertIsNone(missing['series'][0]['value'])
        history={"metrics":{"cpu":{"key":"cpu","value":90,"state":"bad","points":[]}}}
        result=await panels.evaluate(self.panel(thresholds={"warn":95,"bad":99}),asset_id='host',history=history)
        self.assertEqual(result['series'][0]['state'],'ok')
        self.assertEqual(history['metrics']['cpu']['state'],'bad')
        for args in ({"kind":[]},{"source":{}},{"thresholds":{"warn":float('nan')}},{"scope":"asset:missing"},{"enabled":1}):
            with self.subTest(args=args),self.assertRaises(PanelError): panels.upsert(self.panel(**args),actor='test')

    async def test_lazy_gateway_dispatch_uses_original_permissions_and_validation(self):
        self.assertEqual(len(self.tools.specs(compact=True)),6)
        found=await self.call('tools.search',{'category':'monitor','query':'dashboard'})
        self.assertIn('dashboard.upsert',{t['name'] for t in found['tools']})
        self.assertTrue((await self.call('tools.call',{'name':'dashboard.upsert','arguments':self.panel()}))['ok'])
        with self.assertRaises(McpToolError): await self.call('tools.call',{'name':'tools.call','arguments':{}})
        with self.assertRaises(McpToolError): await self.call('tools.call',{'name':'dashboard.upsert','arguments':self.panel(width='wide')})
        self.tools.ctx.readonly=True
        with self.assertRaises(McpToolError) as caught: await self.call('tools.call',{'name':'dashboard.upsert','arguments':self.panel()})
        self.assertEqual(caught.exception.code,'readonly_mode_rejects_write')
        self.tools.ctx.readonly=False
        self.db.execute("UPDATE duty_sessions SET paused_at=? WHERE id=?",(now(),self.sid))
        with self.assertRaises(McpToolError): await self.call('tools.call',{'name':'dashboard.upsert','arguments':self.panel()})

    async def test_custom_promql_escapes_label_and_caps_series(self):
        label='rack:"one"'
        self.db.execute('UPDATE assets SET prom_asset=? WHERE id=\'host\'',(label,))
        prom=SimpleNamespace(query=AsyncMock(return_value={'result':[{'metric':{},'value':3}]}))
        panel=self.panel(source='promql',kind='stat',query='up{asset="$asset"}',unit='items')
        result=await Dashboards(self.db,prom).evaluate(panel,asset_id='host')
        prom.query.assert_awaited_once_with('up{asset='+json.dumps(label)+'}')
        self.assertEqual(result['series'][0]['value'],3)
        self.assertEqual(result['series'][0]['unit'],'items')
        prom.query.return_value={'result':[{'metric':{},'value':0}]*21}
        with self.assertRaises(PanelError): await Dashboards(self.db,prom).evaluate(panel,asset_id='host')

    async def test_check_panel_respects_freshness_and_removal_keeps_check(self):
        from ayana.checks import CheckService
        checks=CheckService(self.db,None)
        check=checks.create_check(asset_id='host',kind='port',name='HTTPS',params={'protocol':'tcp','port':443})
        panels=Dashboards(self.db)
        panel=panels.upsert(self.panel(source='check',kind='status',check_id=check['id']),actor='test')['panel']
        self.db.execute("UPDATE checks SET last_at=?,last_state='ok' WHERE id=?",(now()-10000,check['id']))
        result=await panels.evaluate(panel,asset_id='host')
        self.assertEqual(result['series'][0]['state'],'stale')
        self.assertIsNone(result['series'][0]['value'])
        self.db.execute("UPDATE checks SET enabled=0,last_at=? WHERE id=?",(now(),check['id']))
        self.assertEqual((await panels.evaluate(panel,asset_id='host'))['series'][0]['state'],'disabled')
        panels.remove(panel['id'],revision=panel['revision'],actor='test')
        self.assertIsNotNone(checks.get_check(check['id']))

    async def test_rule_versions_are_category_specific_and_change_with_bundled_text(self):
        core=await self.call('ops.constraints',{})
        cloud=await self.call('ops.constraints',{'category':'cloud'})
        self.assertNotEqual(core['version'],cloud['version'])
        self.assertTrue((await self.call('ops.constraints',{'category':'cloud','if_version':cloud['version']}))['not_modified'])
        with patch.dict('ayana.ops_constraints.GUIDES',{'cloud':'updated'}):
            self.assertNotIn('not_modified',await self.call('ops.constraints',{'category':'cloud','if_version':cloud['version']}))

    async def test_report_is_idempotent_and_uses_real_write_and_recovery_facts(self):
        self.write('done')
        await self.call('incident.get',{'incident_id':'inc'})
        event=self.recover()
        args={"summary":"已修复并核对","outcome":"completed","evidence_refs":[f'event:{event}','write:w']}
        a=await self.call('task.report',args)
        b=await self.call('task.report',{**args,'summary':'重试'})
        self.assertEqual(a['report_id'],b['report_id'])
        self.assertTrue(a['report']['verified_recovered'])
        self.assertEqual(a['report']['actions_taken'][0]['result'],'done')
        self.assertEqual(self.db.query_one('SELECT COUNT(*) FROM task_reports')[0],1)
        self.assertEqual(self.db.query_one("SELECT COUNT(*) FROM session_events WHERE type='task_report'")[0],1)

    async def test_report_never_converts_model_success_into_recovery(self):
        report=await self.call('task.report',{'summary':'模型声称修复','outcome':'completed'})
        self.assertEqual(report['report']['status'],'partial')
        self.assertFalse(report['report']['verified_recovered'])
        self.assertEqual(self.db.query_one("SELECT status FROM incidents WHERE id='inc'")[0],'open')

    async def test_unknown_write_overrides_recovery_and_report_does_not_unlock(self):
        self.write()
        self.recover()
        report=TaskReports(self.db).submit(self.sid,'trusted',{'summary':'待核对','outcome':'completed'},incident_id='inc',generation=1)
        self.assertEqual(report['report']['status'],'partial')
        self.assertFalse(report['report']['verified_recovered'])
        self.assertEqual(self.db.query_one('SELECT status FROM session_write_ops')[0],'unknown')

    async def test_native_turn_cannot_report_a_new_generation_after_recurrence(self):
        await self.call('tools.search',{})
        self.db.execute("UPDATE incidents SET generation=2 WHERE id='inc'")
        self.db.execute("UPDATE session_incidents SET generation=2 WHERE session_id=?",(self.sid,))
        with self.assertRaises(McpToolError):
            await self.call('task.report',{'incident_id':'inc','generation':2,'summary':'旧任务','outcome':'completed'})
        self.assertEqual(self.db.query_one('SELECT COUNT(*) FROM task_reports')[0],0)

    async def test_report_rejects_old_evidence_and_unknown_fields(self):
        event=self.recover(generation=0)
        for fields in ({'evidence_refs':[f'event:{event}']},{'evidence_refs':['write:missing']},{'verified_recovered':True},{'summary':'  '}):
            with self.subTest(fields=fields),self.assertRaises(ReportError):
                TaskReports(self.db).submit(self.sid,'trusted',{'summary':'test','outcome':'completed',**fields},incident_id='inc',generation=1)

    async def test_event_filters_and_detail_use_recurrence_time(self):
        event=self.db.event('generation_bumped',incident_id='inc',payload={'generation':2})
        self.db.execute('UPDATE events SET at=100 WHERE id=?',(event,))
        self.db.execute("UPDATE incidents SET generation=2,updated_at=200 WHERE id='inc'")
        self.assertEqual(json.loads((await self.web.api_loops(self.request(status='history'))).body)['total'],0)
        data=json.loads((await self.web.api_loops(self.request(status='active',query='nginx',limit='1'))).body)
        self.assertEqual(data['total'],1)
        self.assertEqual(data['loops'][0]['occurrence_started_at'],100)
        self.db.execute("UPDATE incidents SET asset_id='' WHERE id='inc'")
        self.assertEqual((await self.web.api_incident_detail(self.request())).status,200)
        self.web._visible_asset_ids=lambda _:set()
        self.db.execute("UPDATE incidents SET asset_id='host' WHERE id='inc'")
        self.assertEqual((await self.web.api_incident_detail(self.request())).status,403)

    async def test_freshness_is_separate_from_historical_success_and_collector_failure(self):
        service=ExtTxService(self.db)
        tx=service.create_transaction({'event_key':'backup.test','name':'Backup','watch_mode':'heartbeat','expect_interval_sec':600,'grace_sec':60})
        stamp=now()
        service.report({'event_key':'backup.test','run_id':'run1','status':'success'},received_at=stamp)
        row=service.get_transaction(tx['id'])
        self.assertEqual(row['last_status'],'success')
        self.assertEqual(service.reporting_state(row,at=stamp+700)['state'],'warn')
        service.report({'event_key':'backup.test','run_id':'collector1','status':'failure','report_kind':'collector'},received_at=stamp+800)
        row=service.get_transaction(tx['id'])
        self.assertEqual(row['last_status'],'success')
        self.assertIn('采集异常',row['reporting']['label'])

    async def test_notifications_have_one_target_and_current_recovery_wording(self):
        inc={'asset_id':'host','object_id':'nginx','title':'host / nginx: TargetDown','created_at':1,'occurrence_started_at':100,'resolved_at':220}
        opening=fmt_incident_open(inc,refire=True)
        recovered=fmt_incident_resolved(inc)
        self.assertIn('再次告警',opening)
        self.assertIn('服务不可达',opening)
        self.assertNotIn('不可达',recovered)
        self.assertEqual(recovered.count('host'),1)
        self.assertIn('2 分钟 0 秒',recovered)

    async def test_monitoring_unknown_never_counts_as_healthy(self):
        summary=monitoring_summary([{'health_dot':{'state':'ok'}},{'health_dot':{'state':'no_data'}},{'health_dot':{'state':'bad'}}])
        self.assertEqual((summary['healthy'],summary['unknown'],summary['failed']),(1,1,1))
        self.assertEqual(summary['state'],'bad')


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
        self.db.execute("INSERT INTO assets(id,display_name,read_alias,write_alias,prom_asset,created_at,updated_at) VALUES('host','Host','host','host','HostAlias',1,1)")
        self.stamp = now()
        sample = {"metric": {}, "value": 42.5, "sample_at": self.stamp}
        self.prom = SimpleNamespace(query=AsyncMock(return_value={"result": [sample]}),
                                    query_range_raw=AsyncMock(return_value=[sample]))
        self.app = WebApp(self.db, self.auth, None, IncidentService(self.db), None, None, self.prom,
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


if __name__ == '__main__': unittest.main()
