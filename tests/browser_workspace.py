"""Optional real-browser workspace checks. All URLs are intercepted; no live service.

Run: python tests/browser_workspace.py [--channel msedge]
Requires Playwright and a local Chromium browser. Screenshots go to a temp folder.
"""
import argparse
import json
import mimetypes
from pathlib import Path
import tempfile
import time
from urllib.parse import urlparse, parse_qs

from playwright.sync_api import sync_playwright, expect

ROOT=Path(__file__).resolve().parents[1]


def main(channel=None):
    out=Path(tempfile.mkdtemp(prefix='ayana-workspace-browser-'))
    stamp=time.time()
    panel={'id':'panel_test','revision':1,'title':'自定义 CPU 趋势','scope':'asset:host','kind':'trend','source':'metric',
           'metric_keys':['cpu'],'check_id':'','query':'','unit':'%','thresholds':{},'width':1,'order':0,'enabled':True}
    panels=[panel]
    metric={'key':'cpu','label':'CPU','value':18.2,'unit':'%','state':'ok','points':[{'t':stamp-60*n,'v':10+n%8} for n in range(60,-1,-1)]}
    asset={'id':'host','asset_id':'host','display_name':'演示主机','health':{'state':'healthy'},'health_dot':{'state':'ok'}}
    attention={'id':'session:removed','title':'停止中的旧任务','session_id':'removed','reasons':['会话已移除，执行结果仍待确认']}
    inc={'id':'inc','title':'host / nginx: TargetDown','asset_id':'host','object_id':'nginx','status':'open','stage':'investigating',
         'created_at':stamp-86400,'updated_at':stamp,'occurrence_started_at':stamp-600,'generation':2}
    seen=[]
    def route(req):
        request=req.request
        url=urlparse(request.url); path=url.path; query=parse_qs(url.query)
        if path=='/' or path.startswith('/static/'):
            file=ROOT/'ayana'/'static'/('index.html' if path=='/' else path.removeprefix('/static/'))
            if file.is_file(): req.fulfill(body=file.read_bytes(),content_type=mimetypes.guess_type(str(file))[0] or 'application/octet-stream')
            else: req.fulfill(status=404,body='')
            return
        seen.append((request.method,path))
        data={'ok':True}
        if path=='/api/me': data.update(user={'username':'admin','is_admin':True},csrf_token='fixture',agent_mode='mimo')
        elif path=='/health': data['version']='test'
        elif path=='/api/assets': data['assets']=[asset]
        elif path=='/api/overview':
            data.update(assets=[asset],open_incidents=[inc],attention_items=[attention],attention_count=1,
                        summary={'label':'存在待关注问题','state':'warn'},monitoring={'label':'正常','state':'ok','total':1,'healthy':1,'failed':0,'unknown':0},
                        agent_state={'label':'受阻','cls':'warn','state':'blocked','detail':'存在待确认执行'},agent_service={'label':'运行服务可用','state':'ok'})
        elif path=='/api/agent/sessions': data['sessions']=[]
        elif path=='/api/agent/attention': data['items']=[attention]
        elif path=='/api/agent/sessions/removed':
            data.update(session={'id':'removed','title':'停止中的旧任务','delete_requested_at':stamp},can_adjudicate=False,events=[],reports=[],
                        pending_write_results=[{'id':'w','target':'host','status':'unknown','created_at':stamp-100}])
        elif path=='/api/monitor/hosts': data['hosts']=[asset]
        elif path=='/api/monitor/host/host':
            data.update(history={'state':'ok','metrics':{'cpu':metric}},overview={'state':'ok'},health=asset['health'],
                        panels=[{'ok':True,'panel':p,'series':[metric],'rows':[{'label':'CPU','value':18.2}]} for p in panels if p['enabled']])
        elif path=='/api/monitor/business/host': data.update(asset=asset,items=[{'id':'check1','asset_id':'host','source':'ayana','name':'Nginx','kind':'service','enabled':True,'state':'ok','last_at':stamp,'last_state':'ok','params':{'unit':'nginx'}}])
        elif path=='/api/dashboard/panels':
            if request.method=='POST':
                saved=request.post_data_json
                old=next((p for p in panels if p['id']==saved.get('id')),None)
                if old: panels.remove(old)
                saved.update(id=saved.get('id') or 'new_panel',revision=(old or {}).get('revision',0)+1)
                panels.append(saved); data['panel']=saved
            else: data.update(panels=panels,metrics={'cpu':'CPU 使用率','memory':'内存使用率'})
        elif path.startswith('/api/dashboard/panels/'):
            panels[:]=[p for p in panels if p['id']!=path.rsplit('/',1)[1]]
            data['removed']=True
        elif path=='/api/dashboard/preview': data.update(panel=request.post_data_json['panel'],series=[metric],rows=[{'label':'CPU','value':18.2}])
        elif path=='/api/loops':
            is_history=query.get('status')==['history']
            data.update(loops=[] if is_history else [inc],total=0 if is_history else 31)
        elif path=='/api/ext/transactions':
            data['transactions']=[{'id':'ext','name':'数据库备份','enabled':True,'last_status':'success','last_report_at':stamp-86400,'last_success_at':stamp-86400,'reporting':{'state':'warn','label':'上报逾期'}}]
        elif path.startswith('/api/assist/'): data={'ok':False}
        req.fulfill(json=data)

    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,**({'channel':channel} if channel else {}))
        page=browser.new_page(viewport={'width':1440,'height':1000},device_scale_factor=1)
        page.route('**/*',route)
        errors=[]; page.on('pageerror',lambda error:errors.append(str(error)))
        page.on('dialog',lambda dialog:dialog.accept())
        page.goto('http://ayana.test/#overview')
        expect(page.locator('.status-pill')).to_have_text('存在待关注问题')
        page.get_by_role('button',name='待处理执行 1').click()
        page.get_by_role('button',name='查看记录',exact=True).click()
        expect(page.locator('#modal-body')).to_contain_text('会话已从列表移除')
        expect(page.locator('#modal-body')).not_to_contain_text('确认已生效')
        page.locator('#modal-close').click()
        page.locator('[data-tab="incidents"]').click()
        expect(page.get_by_role('button',name='下一页')).to_be_enabled()
        expect(page.get_by_role('button',name='上一页')).to_be_disabled()
        page.screenshot(path=out/'incidents.png',full_page=True)
        page.get_by_role('button',name='历史',exact=True).click()
        expect(page.locator('#incidents-list')).to_contain_text('没有匹配的事件')
        page.locator('[data-tab="external"]').click()
        expect(page.locator('#ext-tx-list')).to_contain_text('上报逾期')
        expect(page.locator('#ext-tx-list')).to_contain_text('成功')
        expect(page.locator('#tab-incidents')).to_be_hidden()
        page.screenshot(path=out/'external.png',full_page=True)
        page.locator('[data-tab="monitor"]').click()
        expect(page.locator('#monitor-body')).to_contain_text('自定义 CPU 趋势')
        page.get_by_role('button',name='管理面板').click()
        page.get_by_role('button',name='添加面板',exact=True).click()
        page.locator('#modal-body').get_by_label('名称',exact=True).fill('演示数值')
        page.locator('#modal-body').get_by_label('展示方式').select_option('stat')
        page.get_by_role('button',name='预览',exact=True).click()
        expect(page.locator('#modal-body')).to_contain_text('预览已更新')
        page.screenshot(path=out/'panel-editor.png',full_page=True)
        page.get_by_role('button',name='保存',exact=True).click()
        expect(page.locator('.dashboard-row')).to_have_count(2)
        page.locator('#modal-close').click()
        expect(page.locator('#monitor-body')).to_contain_text('演示数值')
        page.reload()
        expect(page.locator('#monitor-body')).to_contain_text('演示数值')
        page.screenshot(path=out/'panels.png',full_page=True)
        page.get_by_role('button',name='管理面板').click()
        page.locator('.dashboard-row').filter(has_text='演示数值').get_by_role('button',name='移除').click()
        expect(page.locator('.dashboard-row')).to_have_count(1)
        page.locator('#modal-close').click()
        page.set_viewport_size({'width':390,'height':844})
        page.wait_for_function("document.querySelector('#sidebar').getBoundingClientRect().right <= 1")
        page.screenshot(path=out/'mobile.png',full_page=True)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), 'mobile horizontal overflow'
        assert not errors,errors
        assert not any(method!='GET' and path.startswith('/api/agent/') for method,path in seen), 'viewing execution must not mutate native tasks'
        browser.close()
    print('PASS browser: overview, removed execution, pagination, external tasks, panel CRUD/preview/reload, mobile layout')
    print('Screenshots: '+str(out))


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--channel')
    main(parser.parse_args().channel)
