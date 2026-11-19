"""Small discovery surface; tool execution always returns to the same registry."""
CATEGORIES = {"observe":"观测查询", "execute":"执行处置", "monitor":"监控与面板", "report":"事件与报告", "knowledge":"知识与规则", "cloud":"云资源"}
SEARCH_SPEC={"name":"tools.search","description":"按分类或关键词查找工具及参数；未指定时返回分类目录。",
    "inputSchema":{"type":"object","properties":{"category":{"type":"string","enum":list(CATEGORIES)},"query":{"type":"string","maxLength":100},"offset":{"type":"integer","minimum":0}},"additionalProperties":False},"annotations":{"readOnlyHint":True}}
CALL_SPEC={"name":"tools.call","description":"调用 tools.search 找到的工具。名称与参数按其定义填写，权限与审计由对应工具执行。",
    "inputSchema":{"type":"object","properties":{"name":{"type":"string"},"arguments":{"type":"object"}},"required":["name","arguments"],"additionalProperties":False},"annotations":{"readOnlyHint":False}}

def category(name):
    if name.startswith("dashboard.") or name.startswith("config."): return "monitor"
    if name.startswith("ram."): return "cloud"
    if name.startswith("knowledge.") or name.startswith("ops."): return "knowledge"
    if name.startswith("incident.") or name.startswith("task."): return "report"
    if name in ("host.exec","session.claim","session.remote"): return "execute"
    return "observe"

def search(specs,args):
    selected=args.get("category","")
    query=str(args.get("query","")).strip().lower()
    if not selected and not query:
        return {"ok":True,"categories":[{"id":key,"label":label,"tools":[s["name"] for s in specs if category(s["name"])==key and not s["name"].startswith("tools.")]} for key,label in CATEGORIES.items()]}
    matches=[s for s in specs if not s["name"].startswith("tools.") and (not selected or category(s["name"])==selected)
             and (not query or query in (s["name"]+" "+s.get("description","")+" "+CATEGORIES[category(s["name"])]).lower())]
    offset=max(0,int(args.get("offset",0)))
    return {"ok":True,"tools":matches[offset:offset+8],"total":len(matches),"next_offset":offset+8 if offset+8<len(matches) else None}

PANEL_FIELDS={
    "id":{"type":"string"},"revision":{"type":"integer","minimum":1},"title":{"type":"string","minLength":1,"maxLength":80},
    "scope":{"type":"string","description":"global 或 asset:主机ID"},"kind":{"type":"string","enum":["stat","trend","status","table"]},
    "source":{"type":"string","enum":["metric","check","promql"]},"metric_keys":{"type":"array","items":{"type":"string"},"maxItems":6},
    "check_id":{"type":"string"},"query":{"type":"string","maxLength":2000,"description":"PromQL；如 up{asset=\"$asset\"}，占位符放在标签字符串内"},
    "unit":{"type":"string","maxLength":20},"thresholds":{"type":"object","properties":{"warn":{"type":"number"},"bad":{"type":"number"}},"additionalProperties":False},
    "order":{"type":"integer","minimum":-10000,"maximum":10000},"width":{"type":"integer","enum":[1,2,3]},"enabled":{"type":"boolean"},
}
PANEL_SCHEMA={"type":"object","properties":PANEL_FIELDS,"required":["title","scope","kind","source"],"additionalProperties":False}
DASHBOARD_SPECS=[
    {"name":"dashboard.list","description":"读取可编辑的资源面板、版本和可选指标。","inputSchema":{"type":"object","properties":{"asset_id":{"type":"string"}},"additionalProperties":False},"annotations":{"readOnlyHint":True}},
    {"name":"dashboard.upsert","description":"保存资源面板；修改时携带 list 返回的 id 和 revision。只改变显示配置。","inputSchema":PANEL_SCHEMA,"annotations":{"readOnlyHint":False}},
    {"name":"dashboard.remove","description":"移除面板，保留监控和告警规则。","inputSchema":{"type":"object","properties":{"id":{"type":"string"},"revision":{"type":"integer"}},"required":["id","revision"],"additionalProperties":False},"annotations":{"readOnlyHint":False}},
    {"name":"dashboard.preview","description":"只读预览面板数据，不保存配置；范围默认1h。","inputSchema":{"type":"object","properties":{"asset_id":{"type":"string"},"panel":PANEL_SCHEMA,"range":{"type":"string","enum":["15m","1h","6h","24h","7d"]}},"required":["asset_id","panel"],"additionalProperties":False},"annotations":{"readOnlyHint":True}},
]
