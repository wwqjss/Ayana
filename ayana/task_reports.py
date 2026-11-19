"""Idempotent reports; execution and recovery facts are read from the ledger."""
from __future__ import annotations

import json
from .db import new_id, now

REPORT_SPEC = {
    "name":"task.report", "description":"提交当前任务的最终报告；返回成功后用简短中文结束。执行明细和恢复状态由系统核对，提交报告不关闭工单。",
    "inputSchema":{"type":"object","properties":{
        "summary":{"type":"string","minLength":1,"maxLength":2000},
        "outcome":{"type":"string","enum":["completed","partial","failed"]},
        "incident_id":{"type":"string"}, "generation":{"type":"integer","minimum":1},
        "evidence_refs":{"type":"array","maxItems":20,"items":{"type":"string","description":"event:事件编号 或 write:执行记录编号"}},
        "next_steps":{"type":"array","maxItems":8,"items":{"type":"string","maxLength":400}},
        "root_cause":{"type":"string","maxLength":500},
    },"required":["summary","outcome"],"additionalProperties":False},
    "annotations":{"readOnlyHint":False,"idempotentHint":True},
}


class ReportError(ValueError):
    pass


class TaskReports:
    def __init__(self, db): self.db = db

    def pending_execution(self, sid):
        return bool(self.db.query_one("SELECT 1 FROM session_write_ops WHERE session_id=? AND status IN ('unknown','claimed')",(sid,))
                    or self.db.query_one("SELECT 1 FROM actions WHERE state IN ('unknown','dispatched') AND json_valid(params_json) AND json_extract(params_json,'$._ayana_session_id')=?",(sid,)))

    def confirmed_recovery(self, sid, iid, generation):
        if not sid or not iid or self.pending_execution(sid): return False
        return bool(self.db.query_one(
            "SELECT 1 FROM incidents i JOIN events e ON e.incident_id=i.id WHERE i.id=? AND i.generation=?"
            " AND i.status='resolved' AND i.outcome='recovered' AND e.type='incident_resolved'"
            " AND json_valid(e.payload_json) AND json_extract(e.payload_json,'$.generation')=i.generation"
            " AND json_extract(e.payload_json,'$.evidence.generation')=i.generation"
            " AND json_extract(e.payload_json,'$.evidence.verdict')='green' LIMIT 1", (iid,generation)))

    def bind_turn(self, sid, task_key):
        """Remember generations on first native call; later claims may add, never replace."""
        with self.db.tx() as conn:
            if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute("SELECT context_json FROM task_report_contexts WHERE session_id=? AND task_key=?", (sid,task_key)).fetchone()
            context = json.loads(previous["context_json"]) if previous else {"incidents":{},"preferred":[]}
            for row in conn.execute("SELECT i.id,i.generation,i.status FROM incidents i JOIN session_incidents s ON s.incident_id=i.id WHERE s.session_id=? AND s.generation=i.generation", (sid,)):
                if row["id"] not in context["incidents"]:
                    context["incidents"][row["id"]] = row["generation"]
                    if row["status"] == "open": context["preferred"].append(row["id"])
            serialized = json.dumps(context)
            if not previous or previous["context_json"] != serialized:
                conn.execute("INSERT INTO task_report_contexts VALUES(?,?,?,?) ON CONFLICT(session_id,task_key) DO UPDATE SET context_json=excluded.context_json",(sid,task_key,serialized,now()))
            return context

    def submit(self, sid, task_key, args, *, incident_id="", generation=None):
        from .lite_agent import _schema_valid
        if not _schema_valid(args, REPORT_SPEC["inputSchema"]) or not args["summary"].strip():
            raise ReportError("报告字段不正确")
        if not sid or not task_key: raise ReportError("缺少可信任务上下文")
        with self.db.tx() as conn:
            if not conn.in_transaction: conn.execute("BEGIN IMMEDIATE")
            session = conn.execute("SELECT * FROM duty_sessions WHERE id=?",(sid,)).fetchone()
            if not session or session["deleted_at"] or session["delete_requested_at"] or session["paused_at"]:
                raise ReportError("会话已停止或移除")
            if incident_id and args.get("incident_id",incident_id) != incident_id:
                raise ReportError("报告不属于当前工单")
            iid = incident_id or args.get("incident_id", "")
            bound = conn.execute("SELECT context_json FROM task_report_contexts WHERE session_id=? AND task_key=?",(sid,task_key)).fetchone()
            context = json.loads(bound["context_json"]) if bound else None
            if not iid:
                candidates = (context["preferred"] or list(context["incidents"])) if context else [r["id"] for r in conn.execute("SELECT i.id FROM incidents i JOIN session_incidents s ON s.incident_id=i.id WHERE s.session_id=? AND i.status='open' AND s.generation=i.generation",(sid,))]
                if len(candidates)>1: raise ReportError("请指定本报告对应的工单")
                iid = candidates[0] if candidates else ""
            inc = None
            if iid:
                inc = conn.execute("SELECT i.* FROM incidents i JOIN session_incidents s ON s.incident_id=i.id WHERE s.session_id=? AND i.id=? AND s.generation=i.generation",(sid,iid)).fetchone()
                if not inc: raise ReportError("工单或故障代次与当前会话不一致")
                if context is not None and context["incidents"].get(iid) != inc["generation"]:
                    raise ReportError("任务开始后的故障代次已变化，请重新核对")
                if generation is not None and generation != inc["generation"]: raise ReportError("故障代次已变化")
                if args.get("generation",inc["generation"]) != inc["generation"]: raise ReportError("故障代次已变化")
            gen = int(inc["generation"]) if inc else 0
            key = task_key+":"+iid+":"+str(gen)
            previous = conn.execute("SELECT * FROM task_reports WHERE session_id=? AND task_key=?",(sid,key)).fetchone()
            if previous:
                return {"ok":True,"report_id":previous["id"],"report":json.loads(previous["payload_json"]),"duplicate":True}
            refs = args.get("evidence_refs",[])
            for ref in refs:
                kind, _, rid = ref.partition(":")
                if kind == "write":
                    evidence = conn.execute("SELECT incident_id,action_key FROM session_write_ops WHERE id=? AND session_id=?",(rid,sid)).fetchone()
                    valid = evidence and (not iid or evidence["incident_id"] == iid)
                    if valid and iid:
                        valid = conn.execute("SELECT 1 FROM audit_log WHERE incident_id=? AND action_id=? AND json_valid(detail_json) AND json_extract(detail_json,'$.generation')=?",(iid,evidence["action_key"],gen)).fetchone()
                elif kind == "event" and iid:
                    evidence = conn.execute("SELECT payload_json FROM events WHERE id=? AND incident_id=?",(rid,iid)).fetchone()
                    try: valid = evidence and int(json.loads(evidence["payload_json"]).get("generation",0)) == gen
                    except (ValueError,TypeError,AttributeError): valid = False
                else: valid = False
                if not valid: raise ReportError("证据引用不存在或不属于当前任务与故障代次")
            pending = self.pending_execution(sid)
            recovered = self.confirmed_recovery(sid,iid,gen) if inc else False
            actions=[]
            for row in conn.execute("SELECT id,incident_id,action_key,status,target FROM session_write_ops WHERE session_id=? ORDER BY created_at DESC LIMIT 40",(sid,)):
                if iid and row["incident_id"] != iid: continue
                if iid and not conn.execute("SELECT 1 FROM audit_log WHERE incident_id=? AND action_id=? AND json_valid(detail_json) AND json_extract(detail_json,'$.generation')=?",(iid,row["action_key"],gen)).fetchone(): continue
                actions.append({"id":row["id"],"target":row["target"],"result":row["status"]})
            status = args["outcome"]
            if pending or (inc and not recovered and status=="completed"): status="partial"
            report={"status":status,"summary":args["summary"].strip(),"symptoms":args["summary"].strip(),
                    "evidence_refs":refs,"facts":[],"hypotheses":[],"unconfirmed":["存在待确认执行"] if pending else [],
                    "next_steps":args.get("next_steps",[]),"root_cause":args.get("root_cause") if refs and args.get("root_cause") else "unknown",
                    "actions_taken":actions,"verified_recovered":recovered,"generation":gen,"incident_id":iid}
            rid, t=new_id("report"),now()
            conn.execute("INSERT INTO task_reports(id,session_id,task_key,incident_id,generation,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                         (rid,sid,key,iid,gen,json.dumps(report,ensure_ascii=False),t))
            conn.execute("INSERT INTO session_events(session_id,incident_id,type,title,payload_json,created_at) VALUES(?,?,'task_report',?,?,?)",
                         (sid,iid,"任务报告已提交",json.dumps({"report_id":rid,"summary":report["summary"],"status":status},ensure_ascii=False),t))
            if iid:
                self.db.event("task_report","任务报告已提交",incident_id=iid,payload={"report_id":rid,**report})
            self.db.audit("agent",sid,"task_report",incident_id=iid,detail={"report_id":rid,"generation":gen})
        return {"ok":True,"report_id":rid,"report":report}

    def latest(self, sid, iid, generation, *, since=0):
        row=self.db.query_one("SELECT * FROM task_reports WHERE session_id=? AND incident_id=? AND generation=? AND created_at>=? ORDER BY created_at DESC LIMIT 1",(sid,iid,generation,since))
        return {**json.loads(row["payload_json"]),"report_id":row["id"]} if row else None
