"""Persisted dashboard definitions shared by Web and MCP. Rendering never runs commands."""
from __future__ import annotations

import asyncio
import json
import math
from .db import new_id, now
from .monitor import RANGES

METRICS = {"cpu": "CPU 使用率", "memory": "内存使用率", "disk": "磁盘使用率", "swap": "Swap 使用率",
           "load1": "负载 1m", "load5": "负载 5m", "load15": "负载 15m", "disk_read": "磁盘读",
           "disk_write": "磁盘写", "net_rx": "网络接收", "net_tx": "网络发送"}
KINDS = {"stat", "trend", "status", "table"}
FIELDS = {"id", "revision", "title", "scope", "kind", "source", "metric_keys", "check_id", "query", "unit", "thresholds", "order", "width", "enabled"}


class PanelError(ValueError):
    pass


def seed_defaults(conn):
    """Migration-only initialization. Viewing a dashboard never writes state."""
    if conn.execute("SELECT 1 FROM agent_settings WHERE key='dashboard_seeded'").fetchone():
        return
    presets = [("CPU 使用率", ["cpu"]), ("内存使用率", ["memory"]), ("磁盘使用率", ["disk"]),
               ("负载 1/5/15", ["load1", "load5", "load15"]), ("磁盘读写", ["disk_read", "disk_write"]),
               ("网络收发", ["net_rx", "net_tx"]), ("Swap 使用率", ["swap"])]
    for index, (title, keys) in enumerate(presets):
        config = {"title": title, "scope": "global", "kind": "trend", "source": "metric", "metric_keys": keys,
                  "order": index*10, "width": 1, "enabled": True, "unit": "", "thresholds": {}}
        conn.execute("INSERT INTO dashboard_panels(id,scope,config_json,created_at,updated_at,updated_by) VALUES(?,?,?,?,?,'system')",
                     (new_id("panel"), "global", json.dumps(config, ensure_ascii=False), now(), now()))
    conn.execute("INSERT INTO agent_settings(key,value,updated_at,updated_by) VALUES('dashboard_seeded','1',?,'system')", (now(),))


class Dashboards:
    def __init__(self, db, prom=None):
        self.db, self.prom = db, prom

    def validate(self, data):
        if not isinstance(data, dict) or set(data)-FIELDS:
            raise PanelError("面板字段不正确")
        title, scope = data.get("title", ""), data.get("scope", "global")
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
            raise PanelError("名称需为 1–80 字")
        if not isinstance(scope, str) or (scope != "global" and not scope.startswith("asset:")):
            raise PanelError("请选择全局或主机范围")
        if scope != "global" and not self.db.query_one("SELECT 1 FROM assets WHERE id=?", (scope[6:],)):
            raise PanelError("主机不存在")
        kind, source = data.get("kind", "trend"), data.get("source", "metric")
        if not isinstance(kind,str) or not isinstance(source,str) or kind not in KINDS or source not in {"metric", "check", "promql"}:
            raise PanelError("不支持的面板类型或来源")
        keys = data.get("metric_keys", [])
        if not isinstance(keys, list) or len(keys)>6 or any(not isinstance(key,str) or key not in METRICS for key in keys):
            raise PanelError("请选择有效指标，最多六项")
        if source == "metric" and not keys:
            raise PanelError("至少选择一个指标")
        check_id, query = data.get("check_id", ""), data.get("query", "")
        if not isinstance(check_id, str) or not isinstance(query, str) or len(query)>2000:
            raise PanelError("检查或查询格式不正确")
        if source == "check":
            check = self.db.query_one("SELECT asset_id FROM checks WHERE id=?", (check_id,))
            if not check or scope != "asset:"+check["asset_id"]:
                raise PanelError("检查面板必须属于检查所在的主机")
        if source == "promql" and not query.strip():
            raise PanelError("请填写 PromQL 查询")
        thresholds = data.get("thresholds", {})
        if not isinstance(thresholds,dict) or set(thresholds)-{"warn","bad"}:
            raise PanelError("阈值格式不正确")
        if any(type(v) not in (int,float) or not math.isfinite(v) for v in thresholds.values()):
            raise PanelError("阈值必须为有限数值")
        if "warn" in thresholds and "bad" in thresholds and thresholds["warn"]>thresholds["bad"]:
            raise PanelError("严重阈值不能小于警告阈值")
        order, width, enabled = data.get("order",0), data.get("width",1), data.get("enabled",True)
        if type(order) is not int or not -10000<=order<=10000 or type(width) is not int or width not in (1,2,3) or type(enabled) is not bool:
            raise PanelError("顺序、宽度或显示开关不正确")
        unit = data.get("unit", "")
        if not isinstance(unit,str) or len(unit)>20:
            raise PanelError("单位最多 20 字")
        return {"title":title.strip(),"scope":scope,"kind":kind,"source":source,"metric_keys":keys,
                "check_id":check_id,"query":query.strip(),"unit":unit,"thresholds":thresholds,"order":order,"width":width,"enabled":enabled}

    def list(self, asset_id=""):
        rows = self.db.query("SELECT * FROM dashboard_panels WHERE deleted_at=0" + (" AND scope IN ('global',?)" if asset_id else ""),
                             ("asset:"+asset_id,) if asset_id else ())
        panels = [{**json.loads(r["config_json"]),"id":r["id"],"revision":r["revision"]} for r in rows]
        return sorted(panels,key=lambda panel:(panel["order"],panel["id"]))

    def upsert(self, data, *, actor):
        config = self.validate(data)
        if "id" in data and (not isinstance(data["id"],str) or not data["id"]):
            raise PanelError("面板编号不正确")
        if "revision" in data and (type(data["revision"]) is not int or data["revision"]<1):
            raise PanelError("面板版本不正确")
        pid = data.get("id") or new_id("panel")
        with self.db.tx() as conn:
            if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT * FROM dashboard_panels WHERE id=?",(pid,)).fetchone()
            if data.get("id") and not old: raise PanelError("面板不存在")
            if old and (old["deleted_at"] or data.get("revision") != old["revision"]):
                raise PanelError("面板已被修改或删除，请重新读取后保存")
            if not old and conn.execute("SELECT COUNT(*) FROM dashboard_panels WHERE deleted_at=0").fetchone()[0]>=100:
                raise PanelError("最多保存 100 个面板")
            revision = old["revision"]+1 if old else 1
            conn.execute("INSERT INTO dashboard_panels(id,scope,config_json,revision,created_at,updated_at,updated_by) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET scope=excluded.scope,config_json=excluded.config_json,revision=excluded.revision,updated_at=excluded.updated_at,updated_by=excluded.updated_by",
                         (pid,config["scope"],json.dumps(config,ensure_ascii=False),revision,now(),now(),actor))
            self.db.audit("actor",actor,"dashboard_saved",detail={"panel_id":pid,"revision":revision})
        return {"ok":True,"panel":{**config,"id":pid,"revision":revision}}

    def remove(self, pid, *, revision, actor):
        if not isinstance(pid,str) or type(revision) is not int:
            raise PanelError("面板编号或版本不正确")
        with self.db.tx() as conn:
            if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT * FROM dashboard_panels WHERE id=?",(pid,)).fetchone()
            if not old: raise PanelError("面板不存在")
            if old["deleted_at"]: return {"ok":True,"removed":True}
            if old["revision"] != revision: raise PanelError("面板已被修改，请刷新后重试")
            conn.execute("UPDATE dashboard_panels SET deleted_at=?,updated_at=?,revision=revision+1,updated_by=? WHERE id=?",(now(),now(),actor,pid))
            self.db.audit("actor",actor,"dashboard_removed",detail={"panel_id":pid})
        return {"ok":True,"removed":True}

    async def evaluate(self, panel, *, asset_id, history=None, range_key="1h"):
        config = self.validate({k:v for k,v in panel.items() if k in FIELDS})
        scope = config["scope"]
        if scope != "global" and scope != "asset:"+asset_id:
            raise PanelError("面板不属于当前主机")
        values, rows = [], []
        try:
            if config["source"] == "metric":
                values = [dict((history or {}).get("metrics",{}).get(key) or {"key":key,"label":METRICS[key],"value":None,"state":"no_data","points":[]}) for key in config["metric_keys"]]
            elif config["source"] == "check":
                from .business import native_check_items
                check = self.db.query_one("SELECT * FROM checks WHERE id=? AND asset_id=?",(config["check_id"],asset_id))
                item = native_check_items([dict(check)])[0] if check else {}
                state = item.get("state","no_data")
                values = [{"key":config["check_id"],"label":config["title"],"state":state,"value":1 if state=="ok" else 0 if state in ("bad","fail") else None,"points":[]}]
            else:
                if not self.prom: raise ValueError("no_prometheus")
                asset = self.db.query_one("SELECT prom_asset FROM assets WHERE id=?",(asset_id,))
                label_value = json.dumps((asset["prom_asset"] if asset else "") or asset_id,ensure_ascii=False)[1:-1]
                expr = config["query"].replace("$asset",label_value)
                result = await asyncio.wait_for(self.prom.query(expr),timeout=8)
                samples = result.get("result",[])
                if len(samples)>20: raise PanelError("序列超过 20 条，请缩小查询范围")
                duration, step = RANGES.get(range_key,RANGES["1h"])
                raw = await asyncio.wait_for(self.prom.query_range_raw(expr,start=now()-duration,end=now(),step=max(step,duration/300)),timeout=8) if config["kind"]=="trend" else []
                if len(raw)>6020: raise PanelError("数据点过多，请缩小查询范围")
                for index,sample in enumerate(samples):
                    value=sample.get("value")
                    value=value if type(value) in (int,float) and math.isfinite(value) else None
                    labels=sample.get("metric") or {}
                    label=" · ".join(f"{k}={v}" for k,v in sorted(labels.items()) if k!="__name__") or config["title"]
                    points=[{"t":p["sample_at"],"v":p["value"]} for p in raw if p.get("metric")==labels and type(p.get("value")) in (int,float) and math.isfinite(p["value"])][-301:]
                    values.append({"key":str(index),"label":label[:160],"value":value,"state":"ok" if value is not None else "no_data","points":points})
                    rows.append({"label":label[:160],"value":value})
            for value in values:
                if config["unit"]: value["unit"]=config["unit"]
                v=value.get("value")
                if v is not None and value.get("state") not in ("no_data","not_enabled","disabled"):
                    if config["thresholds"] and config["source"] != "check": value["state"]="ok"
                    for key,state in (("warn","warn"),("bad","bad")):
                        if key in config["thresholds"] and v>=config["thresholds"][key]: value["state"]=state
            return {"ok":True,"panel":panel,"series":values,"rows":rows or [{"label":v.get("label"),"value":v.get("value")} for v in values]}
        except PanelError:
            raise
        except Exception:
            return {"ok":False,"panel":panel,"series":[],"rows":[],"state":"collect_error","message":"数据暂不可用，请检查数据来源或查询。"}

    async def render(self, asset_id, history, range_key):
        panels = [p for p in self.list(asset_id) if p["enabled"]]
        semaphore=asyncio.Semaphore(4)
        async def one(panel):
            async with semaphore:
                try: return await self.evaluate(panel,asset_id=asset_id,history=history,range_key=range_key)
                except PanelError as error: return {"ok":False,"panel":panel,"series":[],"message":str(error)}
        return await asyncio.gather(*(one(panel) for panel in panels))
