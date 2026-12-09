"""Unified settings backend contracts; no production, SSH or model requests."""
from __future__ import annotations
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from ayana.db import Database
from ayana.prom import PromClient, PromError
from ayana.web import SESSION_COOKIE, WebApp


class SettingsApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(ignore_cleanup_errors=True);self.addCleanup(self.tmp.cleanup)
        self.db=Database(Path(self.tmp.name)/'web.db');self.addCleanup(self.db.close)
        self.session={'username':'admin','user_id':1,'is_admin':True,'csrf_token':'csrf','must_change_password':False}
        self.auth=SimpleNamespace(get_session=lambda sid,**kw:self.session if sid=='valid' else None,totp_enabled=lambda username:True)
        self.app=WebApp(self.db,self.auth,None,None,static_dir=Path(self.tmp.name),version='0.8.0')

    def req(self,body=None,*,method='POST',csrf='csrf',origin='',authenticated=True,path='/api/settings/global'):
        return SimpleNamespace(json=AsyncMock(return_value=body),cookies={SESSION_COOKIE:'valid' if authenticated else ''},remote='',method=method,
                               headers={'X-CSRF-Token':csrf,'Origin':origin,'Host':'ayana.test'},rel_url=SimpleNamespace(path=path,query={}))

    async def test_private_endpoints_require_auth_and_admin(self):
        handlers=(self.app.api_settings_global_get,self.app.api_settings_global_post)
        for handler in handlers:
            with self.assertRaises(web.HTTPUnauthorized):await handler(self.req({},authenticated=False))
        self.session['is_admin']=False
        for handler in handlers:
            with self.assertRaises(web.HTTPForbidden):await handler(self.req({}))
        self.assertEqual(self.db.query_one('SELECT count(*) n FROM config_versions')['n'],0)

    async def test_write_endpoints_keep_csrf_and_origin_checks(self):
        for handler in (self.app.api_settings_global_post,):
            for kwargs in ({'csrf':''},{'origin':'https://evil.test'}):
                with self.assertRaises(web.HTTPForbidden):await handler(self.req({},**kwargs))

    async def test_forced_password_change_cannot_access_settings(self):
        self.session['must_change_password']=True
        with self.assertRaises(web.HTTPForbidden):await self.app.api_settings_global_get(self.req(method='GET'))

    async def test_global_settings_only_expose_prometheus_and_alertmanager(self):
        self.app.prom=PromClient('http://unused')
        self.app.prom._get=AsyncMock(return_value={'status':'success','data':{'resultType':'scalar','result':[1234.5,'1']}})
        response=await self.app.api_settings_global_get(self.req(method='GET'))
        data=json.loads(response.text)
        self.assertEqual(set(data),{'ok','prometheus_url','alertmanager_url','prometheus_ok','prometheus_error'})
        saved=json.loads((await self.app.api_settings_global_post(self.req({'prometheus_url':'http://prom.test:9090','alertmanager_url':'http://am.test:9093'}))).text)
        self.assertTrue(saved['ok'])
        self.assertEqual(saved['prometheus_url'],'http://prom.test:9090')
        self.assertEqual(saved['alertmanager_url'],'http://am.test:9093')
        self.assertTrue(saved['prometheus_ok'])
        for key in saved:
            self.assertFalse(key.startswith('llm'))
        self.assertEqual(self.db.query_one("SELECT value FROM meta WHERE key='prometheus_url'")['value'],'http://prom.test:9090')

    async def test_global_settings_reject_bad_url(self):
        response=await self.app.api_settings_global_post(self.req({'prometheus_url':'ftp://nope'}))
        self.assertEqual(response.status,400)

    async def test_malformed_fields_and_extra_paths_are_rejected(self):
        for body in ([],None,'bad'):
            self.assertEqual((await self.app.api_settings_global_post(self.req(body))).status,400)
        req=self.req({});req.json.side_effect=ValueError('private-key bad JSON')
        response=await self.app.api_settings_global_post(req);self.assertNotIn('private-key',response.text)

    async def test_me_only_adds_boolean_two_factor_state(self):
        response=await self.app.api_me(self.req(method='GET',path='/api/me'))
        data=json.loads(response.text)
        self.assertIs(data['user']['totp_enabled'],True)
        self.assertNotIn('secret',response.text)

    async def test_actual_scalar_query_marks_global_connection_available(self):
        self.app.prom=PromClient('http://unused')
        self.app.prom._get=AsyncMock(return_value={'status':'success','data':{'resultType':'scalar','result':[1234.5,'1']}})
        response=await self.app.api_settings_global_get(self.req(method='GET',path='/api/settings/global'))
        data=json.loads(response.text)
        self.assertTrue(data['prometheus_ok'])
        self.assertEqual(data['prometheus_error'],'')

    async def test_probe_never_returns_raw_exception(self):
        self.app.prom=SimpleNamespace(query=AsyncMock(side_effect=AttributeError("dummy-secret float has no get")))
        ok,message=await self.app._probe_prometheus()
        self.assertFalse(ok);self.assertNotIn('dummy-secret',message);self.assertNotIn('AttributeError',message)


class PromInstantQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_scalar_health_expression_is_a_valid_sample(self):
        client=PromClient('http://unused')
        client._get=AsyncMock(return_value={'status':'success','data':{'resultType':'scalar','result':[1234.5,'1']}})
        result=await client.query('1')
        self.assertEqual(result['result'],[{'metric':{},'value':1.0}])

    async def test_vector_contract_is_preserved(self):
        client=PromClient('http://unused')
        client._get=AsyncMock(return_value={'status':'success','data':{'resultType':'vector','result':[{'metric':{'job':'node'},'value':[1,'2']} ]}})
        self.assertEqual((await client.query('up'))['result'],[{'metric':{'job':'node'},'value':2.0}])

    async def test_malformed_scalar_vector_and_string_fail_cleanly(self):
        client=PromClient('http://unused')
        for data in ({'resultType':'scalar','result':[1]}, {'resultType':'scalar','result':[1,'wrong']}, {'resultType':'vector','result':[1]}, {'resultType':'string','result':[1,'text']}, []):
            client._get=AsyncMock(return_value={'status':'success','data':data})
            with self.subTest(data=data),self.assertRaises(PromError):await client.query('1')


if __name__=='__main__':unittest.main()
