/* Shared persisted resource panels; chart primitives live in app.js. */
function dashboardCard(result) {
  const panel = result.panel, series = result.series || [];
  const head = { ...(series[0] || {state:"no_data", value:null, points:[]}), label:panel.title };
  head.state = ["collect_error","bad","fail","warn","stale","unknown"].find(state => series.some(item => item.state===state))
    || (series.some(item => item.state==="no_data") && series.some(item => item.state==="ok") ? "partial_no_data" : head.state);
  let card;
  if (panel.kind === "trend") card = metricCard(head, series);
  else {
    card = el("div", {class:"metric-card"}, [el("div", {class:"top"}, [el("div", {class:"name", text:panel.title})])]);
    if (panel.kind === "table") {
      card.appendChild(el("table", {class:"table"}, [el("tr", {}, [el("th", {text:"指标"}), el("th", {text:"当前值"})]),
        ...(result.rows || []).map(row => el("tr", {}, [el("td", {text:row.label}), el("td", {text:fmtNum(row.value) + (panel.unit ? " " + panel.unit : "")})]))]));
    } else {
      series.forEach(item => card.appendChild(el("div", {class:"dashboard-value"}, [
        el("span", {class:"muted small", text:series.length > 1 ? item.label : ""}),
        panel.kind === "status" ? metricStateBadge(item.state) : el("strong", {text:fmtMetricVal(item) + " " + fmtMetricUnit(item)}),
      ])));
    }
    if (!series.length) card.appendChild(el("p", {class:"muted small", text:"暂无数据"}));
  }
  card.classList.add("dashboard-panel");
  card.style.gridColumn = "span " + panel.width;
  if (!result.ok) card.appendChild(el("p", {class:"error small", text:result.message || "数据暂不可用"}));
  return card;
}

function renderDashboardPanels(body, panels, assetId) {
  const toolbar = el("div", {class:"list-toolbar"}, [el("span", {class:"muted small", text:"资源面板"})]);
  if (state.user && state.user.is_admin) toolbar.appendChild(el("button", {class:"btn ghost small", text:"管理面板", onclick:() => openDashboardManager(assetId)}));
  body.appendChild(toolbar);
  if (!panels.length) body.appendChild(el("p", {class:"muted", text:"暂无显示中的面板，可在「管理面板」中添加。"}));
  const grid = el("div", {class:"metric-grid dashboard-grid"});
  panels.forEach(result => grid.appendChild(dashboardCard(result)));
  body.appendChild(grid);
}

async function openDashboardManager(assetId) {
  const loading=el("p", {class:"muted",text:"读取面板中…"});
  showModal("资源面板", [loading]);
  const res = await api("/api/dashboard/panels?asset_id=" + encodeURIComponent(assetId)).catch(()=>({ok:false}));
  if (!loading.isConnected || $("modal").classList.contains("hidden")) return;
  if (!res.ok) { showModal("资源面板", [el("p", {class:"error", text:res.message || "读取面板失败，请重试。"})]); return; }
  const list = el("div", {class:"dashboard-list"});
  showModal("资源面板", [el("p", {class:"muted small", text:"配置保存后，Web 与 Agent 共用。移除面板只改变展示，监控检查和告警继续运行。"}),
    el("button", {class:"btn primary small", text:"添加面板", onclick:() => editDashboardPanel(assetId, null, res.metrics)}), list]);
  for (const panel of res.panels) {
    list.appendChild(el("div", {class:"dashboard-row"}, [el("div", {}, [el("strong", {text:panel.title}), el("div", {class:"muted small", text:(panel.scope === "global" ? "全部主机" : "当前主机") + " · " + (panel.enabled ? "显示" : "隐藏") + " · 顺序 " + panel.order})]),
      el("button", {class:"btn ghost small", text:"编辑", onclick:() => editDashboardPanel(assetId, panel, res.metrics)}),
      el("button", {class:"btn ghost small", text:"移除", onclick:async () => {
        if (!confirm("移除面板「" + panel.title + "」？")) return;
        const removed = await api("/api/dashboard/panels/" + encodeURIComponent(panel.id), {method:"DELETE", body:JSON.stringify({revision:panel.revision})});
        if (!removed.ok) { alert(removed.message || "移除失败"); return; }
        if (!list.isConnected || $("modal").classList.contains("hidden")) return;
        await openDashboardManager(assetId); await renderMonitor();
      }})]));
  }
  if (!res.panels.length) list.appendChild(el("p", {class:"muted", text:"还没有面板。"}));
}

async function editDashboardPanel(assetId, original, metrics) {
  const panel = original || {title:"", scope:"asset:"+assetId, kind:"trend", source:"metric", metric_keys:["cpu"], enabled:true, width:1, order:0, thresholds:{}};
  const fields = {};
  const field = (key, label, node) => { fields[key] = node; return el("label", {class:"dashboard-field"}, [el("span", {text:label}), node]); };
  const input = (key, type="text", value=panel[key] ?? "") => el("input", {type, value});
  const select = (key, choices) => { const node=el("select", {}, choices.map(([value,text]) => el("option", {value,text}))); node.value=panel[key]; return node; };
  const metricFields = el("div", {class:"dashboard-metrics"});
  const toggles = Object.entries(metrics || {}).map(([key,label]) => {
    const node = el("input", {type:"checkbox"}); node.checked=(panel.metric_keys || []).includes(key);
    metricFields.appendChild(el("label", {}, [node, el("span", {text:label})])); return [key,node];
  });
  const checkSelect=el("select", {}, [el("option", {value:"", text:"请选择当前主机的检查"})]);
  const metricRow=field("metrics", "显示指标（最多六项）", metricFields);
  const checkRow=field("check_id", "业务检查", checkSelect);
  const queryRow=field("query", 'PromQL 查询（例如 up{asset="$asset"}）', el("textarea", {rows:3, text:panel.query || ""}));
  const status=el("p", {class:"small", role:"status"}), preview=el("div");
  const enabled=el("input", {type:"checkbox"}); enabled.checked=panel.enabled;
  const form=el("div", {class:"dashboard-form"}, [
    field("title", "名称", input("title")),
    field("scope", "显示范围", select("scope", [["asset:"+assetId,"当前主机"],["global","全部主机"]])),
    field("kind", "展示方式", select("kind", [["trend","趋势图"],["stat","当前数值"],["status","状态"],["table","数据表"]])),
    field("source", "数据来源", select("source", [["metric","主机指标"],["check","业务检查"],["promql","Prometheus 查询"]])),
    metricRow, checkRow, queryRow, field("unit", "单位（留空使用来源单位）", input("unit")),
    field("warn", "警告阈值（达到或超过）", input("warn","number",panel.thresholds.warn ?? "")),
    field("bad", "严重阈值（达到或超过）", input("bad","number",panel.thresholds.bad ?? "")),
    field("order", "显示顺序（小值在前）", input("order","number")),
    field("width", "宽度", select("width", [[1,"一列"],[2,"两列"],[3,"三列"]])), field("enabled", "显示此面板", enabled),
  ]);
  const sourceChanged=() => { metricRow.hidden=fields.source.value!=="metric"; checkRow.hidden=fields.source.value!=="check"; queryRow.hidden=fields.source.value!=="promql"; };
  fields.source.addEventListener("change", sourceChanged); sourceChanged();
  const data=() => ({...(original ? {id:original.id, revision:original.revision} : {}), title:fields.title.value, scope:fields.scope.value,
    kind:fields.kind.value, source:fields.source.value, metric_keys:toggles.filter(([,n])=>n.checked).map(([key])=>key),
    check_id:fields.check_id.value, query:fields.query.value, unit:fields.unit.value,
    thresholds:Object.fromEntries(["warn","bad"].filter(key=>fields[key].value!=="").map(key=>[key,Number(fields[key].value)])),
    order:Number(fields.order.value), width:Number(fields.width.value), enabled:fields.enabled.checked});
  let busy=false;
  const submit=async (save) => {
    if (busy) return; busy=true; status.textContent=save ? "保存中…" : "读取预览中…";
    try {
      const res=await api(save ? "/api/dashboard/panels" : "/api/dashboard/preview", {method:"POST", body:JSON.stringify(save ? data() : {asset_id:assetId,panel:data(),range:monitorState.range})});
      if (!form.isConnected || $("modal").classList.contains("hidden")) return;
      if (!res.ok) { status.textContent=res.message || "请求未完成，请重试。"; return; }
      if (save) { await openDashboardManager(assetId); await renderMonitor(); }
      else { status.textContent="预览已更新"; preview.replaceChildren(dashboardCard(res)); }
    } catch (_) { status.textContent="连接失败，请重试。"; } finally { busy=false; }
  };
  showModal(original ? "编辑面板" : "添加面板", [form, status, preview, el("div", {class:"modal-actions"}, [
    el("button", {class:"btn ghost", text:"返回", onclick:() => openDashboardManager(assetId)}),
    el("button", {class:"btn", text:"预览", onclick:() => submit(false)}),
    el("button", {class:"btn primary", text:"保存", onclick:() => submit(true)})])]);
  const checks=await api("/api/monitor/business/"+encodeURIComponent(assetId)).catch(()=>({}));
  (checks.items || []).filter(item=>item.source==="ayana").forEach(item=>checkSelect.appendChild(el("option", {value:item.id, text:item.name})));
  checkSelect.value=panel.check_id || "";
}
