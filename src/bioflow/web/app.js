"use strict";
const byId = id => document.getElementById(id);
const labels = {
  valid:"有效", invalidated:"已失效", unverified:"未校验", passed:"通过",
  registered:"已登记", running:"运行中", succeeded:"已完成", failed:"失败",
  interrupted:"中断", unknown:"未知", exploratory:"探索中", accepted:"已接受", rejected:"已拒绝"
};
function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function showRuns(data) {
  const rows = byId("runs");
  const old = new Map([...rows.children].map(row => [row.dataset.runId,row]));
  const focus = document.activeElement;
  let position = 0;
  byId("scope").textContent = data.runs.length < data.counts.runs
    ? "优先显示 " + data.runs.length + " 条，待复核项在前" : "共 " + data.counts.runs + " 条";
  byId("empty").hidden = !!data.runs.length;
  byId("results").hidden = !data.runs.length;
  byId("empty").textContent = data.state === "new_project"
    ? "项目已创建。请先在终端登记模块。" : "模块已登记，尚无运行。";
  for (const run of data.runs) {
    const row = old.get(run.run_id) || el("tr");
    old.delete(run.run_id);
    row.dataset.runId = run.run_id;
    const signature = JSON.stringify(run);
    if (row !== rows.children[position]) rows.insertBefore(row, rows.children[position] || null);
    position++;
    if (signature === row.dataset.signature) continue;
    row.dataset.signature = signature;
    const existing = row.querySelector("button");
    row.replaceChildren();
    const name = el("td");
    name.append(existing || runButton(run));
    name.append(el("small",run.module));
    row.append(name, el("td", labels[run.execution_status], run.execution_status==="failed"?"error":""),
      el("td",labels[run.review_status]), el("td",run.reusable?"通过":"待复核",run.reusable?"ok":"warn"));
  }
  for (const row of old.values()) row.remove();
  if (focus && rows.contains(focus) && document.activeElement !== focus) focus.focus({preventScroll:true});
}
function show(data) {
  const c = data.counts;
  byId("project").textContent = data.project.name;
  byId("branches").textContent = "采用分支　" + (data.accepted.join("、") || "尚未选择");
  byId("totals").textContent = c.modules+" 个模块　"+c.runs+" 条运行　"+c.artifacts+" 个成果";
  byId("observed").textContent = "修订 "+data.project.revision+" · 观察于 "+new Date(data.observed_at).toLocaleString("zh-CN",{hour12:false});
  const checks = byId("checks");
  checks.replaceChildren();
  for (const [label,value,cls] of [["阻塞",data.blocked,"error"],["待复核运行",data.needs_review,"warn"],["待确认计划",data.pending_plans,"warn"]]) {
    checks.append(el("dt",label),el("dd",value,value?cls:""));
  }
  const health = data.health;
  byId("health").textContent = health.total ? "检查发现 "+health.total+" 项" : "本次检查未发现告警";
  byId("health").className = health.total?"warn":"ok";
  const issues = byId("issues");
  issues.replaceChildren();
  for (const item of health.issues) {
    const li = el("li",item.message,item.severity==="error"?"error":"");
    if (item.path) li.append(el("small",item.path));
    if (item.hint) li.append(el("small",item.hint));
    issues.append(li);
  }
  if (health.total>health.issues.length) issues.append(el("li","在终端运行 bioflow health 查看全部。"));
  showRuns(data);
  byId("content").hidden=false;
  byId("failure").hidden=true;
}
async function read(path) {
  const response = await fetch(path,{cache:"no-store",signal:AbortSignal.timeout(15000)});
  if (!response.ok) throw Error("unavailable");
  return response.json();
}
let cursor = "", timer, loading = false;
const events = new Map();
let snapshotCursor = "", revision = -1, observing = null, generation = 0;
function pending() {
  dag.pending();
  graphRequest++;
  graphRetry=false;
  ++traceRequest;
  ++claimRequest;
  byId("detail").hidden = true;
  byId("pager").hidden = true;
  byId("claimRows").hidden = true;
  byId("claimStatus").textContent = "陈述依据待复核";
  byId("traceScope").textContent = focusRun ? "追溯待复核" : "";
  byId("health").textContent = "检查结果待复核";
  byId("observed").textContent = "总览待复核";
  byId("branches").textContent = "当前分支待复核";
  for (const row of byId("runs").children) {
    row.dataset.signature = "";
    row.lastElementChild.textContent = "待复核";
    row.lastElementChild.className = "warn";
  }
}
async function observe() {
  const version = generation;
  // Coalesce normal revisions while the server computes a large overview.
  if (observing !== null) return;
  observing = version;
  try {
    const data = await read("/api/changes" + (snapshotCursor ? "?cursor="+snapshotCursor : ""));
    if (data.revision !== revision || version !== generation) return;
    if (data.overview) {
      show(data.overview);
      void loadGraph(data.file_batch);
      if (focusRun) loadTrace();
      loadClaims();
      loadVersions();
    } else if (graphRetry) {
      void loadGraph(data.file_batch);
    }
    snapshotCursor = data.cursor;
    const watch = data.observation;
    byId("coverage").textContent = (watch.mode === "local"
      ? "本地监听 " + watch.watched_dirs + " 个目录。共享盘上的更改可能需要手工刷新。"
      : "文件监听不可用，定期核对登记文件。新增路径请手工刷新。") +
      "不检查符号链接、受保护路径和嵌套项目。" + watch.excluded.join("、");
  } catch {
    if (version !== generation) return;
    pending();
    snapshotCursor = "";
  } finally {
    if (observing === version) observing = null;
  }
}
function accept(data) {
  if (data.web_api !== 1) throw Error("version");
  if (data.kind === "snapshot") events.clear();
  // A replay can leave the database revision and file batch unchanged.
  // The next observation must nevertheless replace the pending view.
  if (data.resync) {
    snapshotCursor = "";
    observing = null;
  }
  if (data.revision !== revision || data.resync) {
    revision = data.revision;
    generation++;
    pending();
  }
  for (const event of data.events) events.set(event.seq, event.action);
  while (events.size > 3) events.delete(events.keys().next().value);
  if (data.kind !== "unchanged") {
    byId("activity").textContent = [...events].reverse().map(
      ([seq,name]) => "#" + seq + "  " + name).join("\n") || "暂无事件";
    byId("sequence").textContent = (data.resync ? "游标已失效，按提交顺序重读。 " : "") +
      "修订 " + revision + " · 同步于 " + new Date(data.checked_at).toLocaleTimeString("zh-CN",{hour12:false});
  }
  byId("failure").hidden = true;
  cursor = data.cursor;
}
async function refresh(manual = false) {
  if (loading) return;
  clearTimeout(timer);
  loading = true;
  const started = performance.now();
  byId("refresh").disabled = true;
  try {
    if (manual) { generation++; snapshotCursor = ""; observing = null; pending(); }
    let data;
    do {
      data = await read("/api/events" + (cursor ? "?cursor=" + cursor : ""));
      accept(data);
    } while (data.more);
    void observe();
  } catch {
    pending(); generation++; snapshotCursor = "";
    byId("failure").hidden = false;
    byId("failure").textContent = "项目检查失败，正在重试。" +
      (cursor ? "页面保留上次同步的结果。" : "请确认终端服务和项目状态。");
    if (!cursor) byId("observed").textContent = "未取得当前状态";
  } finally {
    loading = false;
    byId("refresh").disabled = false;
    // Include request time in the foreground cadence. Never overlap requests.
    const delay = Math.max(250, 850 - (performance.now() - started));
    timer = setTimeout(refresh, document.hidden ? 5000 : byId("failure").hidden ? delay : 2000);
  }
}
byId("refresh").addEventListener("click", () => refresh(true));
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });

let traceRequest = 0, focusRun = "", offset = 0;
let graphRequest = 0, graphRetry = false;
const dag = createDag(id => {
  focusRun=id;
  offset=0;
  ++traceRequest;
  byId("detail").hidden=true;
  byId("pager").hidden=true;
  byId("projectChecks").hidden=!!id;
  byId("clearSelection").hidden=!id;
  byId("inspectorTitle").textContent=id ? "节点详情" : "项目检查";
  byId("traceScope").textContent="";
  byId("inspectorBody").scrollTop=0;
  if (id) {
    loadTrace();
    if (matchMedia("(max-width: 960px)").matches) byId("inspector").scrollIntoView({block:"nearest"});
  }
});
async function loadGraph(batch) {
  const serial=++graphRequest;
  graphRetry=false;
  try {
    const data=await read("/api/graph"+(dag.key() ? "?since="+dag.key() : ""));
    if (serial!==graphRequest) return;
    if (data.revision!==revision || data.file_batch!==batch) {
      graphRetry=true;
      return;
    }
    dag.update(data);
  } catch {
    if (serial!==graphRequest) return;
    dag.pending();
    graphRetry=true;
    byId("graphCount").textContent="依赖图未同步，正在重试…";
  }
}
function runButton(run) {
  const button = el("button", run.node + "  v" + run.version, "link");
  button.title = run.run_id;
  button.addEventListener("click", () => {
    dag.choose(run.run_id,true);
    if (!matchMedia("(max-width: 960px)").matches) {
      byId("traceTitle").focus();
      byId("trace").scrollIntoView({block:"start"});
    }
  });
  return button;
}
function drawDetail(data) {
  const panel = byId("detail");
  panel.hidden = !data.focus;
  if (!data.focus) return;
  const run = data.nodes[0];
  panel.replaceChildren(el("h3",run.node+"  v"+run.version),el("small",data.focus));
  const fields=el("dl");
  for (const [k,v] of [["分析方法",run.method],["运行状态",run.execution_status],
      ["校验状态",run.validation_status],["有效性",run.validity],["科研审阅",run.review_status]]) {
    fields.append(el("dt",k),el("dd",k==="分析方法" ? v : labels[v] || v));
  }
  panel.append(fields);
  for (const [caption,from,to] of [["直接上游","child","parent"],["直接下游","parent","child"]]) {
    const ids=new Set(data.edges.filter(e=>e[from]===data.focus).map(e=>e[to]));
    if (!ids.size) continue;
    panel.append(el("h3",caption));
    for (const n of data.nodes) if (ids.has(n.run_id)) panel.append(runButton(n));
  }
  const blocks = [
    ["续用检查", data.reasons.length ? "待复核 · "+data.reasons.join("、") : "通过"],
    ["登记参数",JSON.stringify(data.params, null, 2)],
    ["文件引用",data.files.map(f=>f.role+"  "+f.relpath).join("\n") || "未登记文件"],
    ["作业观测",data.jobs.map(j=>j.scheduler+"  "+j.job_id+"  "+j.status+"  "+j.observed_at).join("\n")
      || "暂无作业观测，进度未知"]
  ];
  if (data.jobs_truncated) blocks[3][1] += "\n仅显示最近 20 项";
  if (data.review_sources.length) blocks[0][1] += "\n上游运行 "+data.review_sources.join("、");
  for (const [key,value] of blocks) panel.append(el("h3",key),el("pre",value));
}
async function loadTrace() {
  const request = ++traceRequest;
  const params = new URLSearchParams({run:focusRun});
  params.set("offset",offset);
  const status = byId("traceScope");
  status.textContent = "正在读取局部图…";
  try {
    const data = await read("/api/trace?" + params);
    if (request !== traceRequest || data.revision !== revision) return;
    drawDetail(data);
    byId("pager").hidden=!offset && !data.more;
    byId("prev").disabled=!offset;
    byId("next").disabled=!data.more;
    status.textContent="修订 "+data.revision+" · 直接依赖 第 "+(offset/24+1)+" 页";
  } catch {
    if (request !== traceRequest) return;
    status.textContent="读取失败，请刷新项目。";
    byId("detail").hidden = byId("pager").hidden = true;
  }
}
byId("prev").onclick = () => { offset-=24; loadTrace(); };
byId("next").onclick = () => { offset+=24; loadTrace(); };
// Only the selected version expands its locators and checks.
let claimRequest = 0, claimOffset = 0, claimPath = "", claimVersion = "";
const relations = {supports:"支持", opposes:"反对", limits:"范围限制", unverified:"未验证"};
function claimButton(text, id) {
  const button = el("button", text, "link");
  button.onclick = () => { claimVersion = id; loadClaims(); };
  return button;
}
function claimDetail(card, item) {
  const prior = item.previous;
  if (prior) {
    const diff = el("div", null, "prior");
    diff.append(claimButton("查看 v"+prior.version, prior.id), el("p",prior.text),
      el("small","移除或替换 "+prior.removed_links.length+" 条链接"));
    card.append(diff);
  }
  for (const link of item.links) {
    const block = el("section", null, "evidence");
    const title = el("h3", relations[link.relation] + (link.new ? " · 新增" : ""),
      link.relation === "opposes" ? "error" : "");
    const source = runButton(link);
    source.classList.add("runSource");
    title.append("　",source);
    block.append(title);
    if (link.excerpt) block.append(el("blockquote", link.excerpt));
    const locator = link.locator;
    block.append(el("p",[link.path,locator.section,locator.panel].filter(Boolean).join(" · ")));
    if (link.scope.length) block.append(el("p","覆盖范围　"+link.scope.join("、")));
    if (locator.number) {
      const n = locator.number, c = link.check;
      block.append(el("p",n.group_column+"="+n.group+" · "+n.key_column+"="+n.key+" · "+n.column));
      block.append(el("p",c.status === "match" ?
        "数值匹配　"+c.value+" → "+c.rounded+" "+c.unit :
        "需核对　"+c.status+" · 声明值 "+n.expected+" "+n.unit, c.status==="match"?"ok":"warn"));
    }
    block.append(el("small","来源脚本　"+(link.scripts.map(s=>s.path).join("、") || "未登记")));
    block.append(el("small","成果 ID　"+link.artifact_id));
    if (!link.eligibility.formal_evidence)
      block.append(el("p","正式引用前需复核　"+link.eligibility.reasons.formal_evidence.join("、"),"warn"));
    card.append(block);
  }
}
async function loadClaims() {
  const serial = ++claimRequest;
  const rows = byId("claimRows"), status = byId("claimStatus");
  const params = new URLSearchParams(claimVersion ? {version_id:claimVersion} : {offset:claimOffset});
  if (!claimVersion && claimPath) params.set("path",claimPath);
  const pager = byId("claimPager");
  pager.hidden = true;
  try {
    const data = await read("/api/claims?"+params);
    if (serial !== claimRequest || data.revision !== revision) return;
    rows.hidden = false;
    rows.replaceChildren();
    status.textContent = "修订 "+data.revision+" · "+(claimVersion ? "版本详情" : "第 "+(claimOffset/20+1)+" 页");
    if (claimVersion) rows.append(claimButton("← 返回查询结果",""));
    if (!data.items.length) rows.append(el("p",claimPath ? "没有关联陈述" : "尚未登记陈述","empty"));
    for (const item of data.items) {
      const card = el("article");
      card.append(el("small","v"+item.version+" · "+labels[item.review_status]+" · "+item.link_count+" 条证据"));
      card.append(claimVersion ? el("h3",item.text) : claimButton(item.text,item.id));
      for (const [key,label] of [["scope_gaps","登记缺口"],["usable_scope_gaps","当前可用缺口"],["formal_scope_gaps","正式证据缺口"]]) {
        const gaps = item[key];
        card.append(el("p",label+"　"+(gaps ? gaps.join("、") || "无" : "未知"),gaps?.length === 0 ? "" : "warn"));
      }
      if (claimVersion) {
        card.append(el("small","版本 ID　"+item.id),el("p",data.note,"muted"));
        claimDetail(card,item);
      }
      rows.append(card);
    }
    pager.hidden = !!claimVersion || (!claimOffset && data.next_offset==null);
    byId("olderClaims").disabled = !claimOffset;
    byId("moreClaims").disabled = data.next_offset==null;
  } catch {
    if (serial !== claimRequest) return;
    rows.replaceChildren();
    status.textContent = "读取失败，请核对项目相对路径并刷新。";
  }
}
byId("claimFilter").onsubmit = event => {
  event.preventDefault();
  claimVersion = ""; claimOffset = 0; claimPath = byId("claimPath").value.trim(); loadClaims();
};
byId("allClaims").onclick = () => { byId("claimPath").value = ""; byId("claimFilter").requestSubmit(); };
byId("olderClaims").onclick = () => { claimOffset -= 20; loadClaims(); };
byId("moreClaims").onclick = () => { claimOffset += 20; loadClaims(); };
refresh();

async function loadReview() {
  const status = await read("/api/status");
  if (!status.review_plan) return;
  byId("mode").textContent = "单提案审阅";
  byId("proposalReview").hidden = false;
  const data = await read("/api/review");
  const p = data.preview;
  byId("reviewSummary").textContent = "v"+p.before.version+" → v"+p.after.version+
    "　预计涉及 "+p.affected_runs.length+" 个运行、"+p.branches.length+" 个分支、"+p.claims.length+" 条陈述";
  byId("reviewClaims").textContent = p.claims.map(c=>c.text).join(" · ");
  byId("reviewData").textContent = JSON.stringify(data,null,2);
  const button = byId("recordReview");
  button.disabled = false;
  button.onclick = async () => {
    button.disabled = true;
    const {plan_id,digest,revision} = data;
    try {
      const response = await fetch("/api/review", {method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({plan_id,digest,revision}),signal:AbortSignal.timeout(15000)});
      if (!response.ok) throw Error("review");
      byId("reviewOutcome").textContent="已记录审阅。运行版本和科研确认状态保持原样。";
      refresh(true);
    } catch {
      byId("reviewOutcome").textContent="未确认提交结果。请在终端核对计划状态和来源变化，不要重复提交。";
    }
  };
}
loadReview().catch(()=>{ byId("reviewOutcome").textContent="提案不可用，请在终端复核计划。"; });

const gallery = byId("versionDialog"), selection = new Set();
let editions = [], looseFiles = [], listRequest = 0, actionRequest = 0;
byId("closeVersion").onclick = () => gallery.close();
function openVersion(title) {
  actionRequest++;
  byId("versionTitle").textContent = title;
  const body = byId("versionBody");
  body.replaceChildren();
  gallery.showModal();
  return body;
}
function showFigures(rows) {
  const grid = el("div", null, "compareGrid");
  for (const item of rows) {
    const figure = el("figure"), img = el("img");
    img.alt = item.name + " · V" + item.version;
    img.onerror = () => img.replaceWith(el("p","预览不可用，请核对 PNG 和登记指纹。","warn"));
    img.src = "/api/preview/" + item.png_id;
    figure.append(el("figcaption",img.alt + " · " + item.reason),img);
    grid.append(figure);
  }
  openVersion(rows.length === 2 ? "对比图件" : "图件预览").append(grid);
}
byId("compare").onclick = () => showFigures(editions.filter(v => selection.has(v.run_id)));
async function inspectVersion(title, action, id) {
  const body = openVersion(title + "预览"), request = actionRequest;
  body.textContent = "核对文件及引用…";
  try {
    const info = await read("/api/versions/" + action + "/" + id);
    if (request !== actionRequest) return;
    body.replaceChildren();
    const restore = info.restore || info.items || [], archive = info.archive || info.candidates || [];
    for (const [label, files] of [["还原至原位",restore],["移入回收站",archive],["保留原位",info.blocked || []]]) {
      if (!files.length) continue;
      body.append(el("h3",label+" · "+files.length));
      for (const f of files) body.append(el("p",f.relpath+(f.reasons ? "　"+f.reasons.join("、") : "")));
    }
    if (info.conflicts?.length) {
      body.append(el("p","原路径已被占用，不能覆盖。请先在项目中核对。","warn"));
      return;
    }
    if (!archive.length && action === "recycle") return;
    if (action === "switch") body.append(el("p","切换当前版本，保留原有科研审阅状态。"));
    const command = action === "artifact" ? "artifact restore" : "version " + action;
    body.append(el("h3","在项目终端生成计划"),el("pre","bioflow "+command+" "+id+" --prepare"),
      el("p","核对计划中的文件范围，使用返回的计划 ID 和摘要确认。"),
      el("pre","bioflow plan apply PLAN_ID --digest DIGEST"));
  } catch {
    if (request === actionRequest) body.textContent = "无法预览。请刷新项目并在终端核对文件状态。";
  }
}
function versionButton(title, fn) {
  const button = el("button",title);
  button.onclick = fn;
  return button;
}
function renderVersions() {
  const rows = byId("versionRows"), trashOnly = byId("versionScope").value === "trash";
  rows.replaceChildren();
  const update = () => {
    byId("compare").disabled = selection.size !== 2;
    for (const box of rows.querySelectorAll("input")) box.disabled = !box.checked && selection.size >= 2;
  };
  for (const item of editions) {
    if (trashOnly && !item.archived) continue;
    const row = el("div",null,"edition"), info = el("div"), details = el("details");
    const state = item.current ? "当前" : item.selected ? "历史" : "候选";
    info.append(el("strong",item.module+" / "+item.name+" · V"+item.version+"　"+state),
      el("p",item.reason),el("small", (item.archived_at || item.created_at).replace("T"," ")+
      (item.archived ? " · 已回收 "+item.archived+" 件 · "+sizeLabel(item.archived_bytes) : " · 登记")));
    if (item.archive_reason) info.append(el("p", "最近回收 · " + item.archive_reason, "muted"));
    details.append(el("summary","查看 "+item.files.length+" 个文件"));
    for (const file of item.files) details.append(el("p",file.relpath+" · "+
      ({present:"原位",archived:"回收站",missing:"缺失",purged:"已永久删除"}[file.storage_status] || "未知")));
    info.append(details);
    row.append(info);
    if (item.png_id) {
      const box = el("input"), label = el("label");
      box.type = "checkbox";
      box.checked = selection.has(item.run_id);
      box.onchange = () => {
        if (box.checked) selection.add(item.run_id); else selection.delete(item.run_id);
        update();
      };
      label.append(box,"对比");
      row.append(label,versionButton("预览",()=>showFigures([item])));
    }
    const action = (name, key) => row.append(versionButton(name,()=>inspectVersion(name,key,item.run_id)));
    if (item.archived) action("还原","restore");
    if (!item.current) {
      if (item.files.some(f=>f.storage_status==="present")) action("回收","recycle");
      action("设为当前","switch");
    }
    rows.append(row);
  }
  for (const file of looseFiles) {
    const row = el("div",null,"edition");
    row.append(el("div",file.relpath+" · "+sizeLabel(file.size_bytes)),
      versionButton("还原",()=>inspectVersion("还原","artifact",file.id)));
    rows.append(row);
  }
  if (!rows.childElementCount) rows.append(el("p",trashOnly ? "回收站为空。" :
    "尚无成果版本。在项目终端运行 bioflow version add RUN_ID --reason \"初版\" 登记。","muted"));
  update();
}
function sizeLabel(bytes) {
  return bytes < 1024 ? bytes+" B" : bytes < 1048576 ? (bytes/1024).toFixed(1)+" KiB" : (bytes/1048576).toFixed(1)+" MiB";
}
byId("versionScope").onchange = () => {selection.clear(); renderVersions();};
async function loadVersions() {
  const request = ++listRequest;
  try {
    const data = await read("/api/versions");
    if (request !== listRequest || data.revision !== revision) return;
    editions = data.versions;
    looseFiles = data.other;
    const count = editions.reduce((n,v)=>n+v.archived,looseFiles.length);
    const bytes = editions.reduce((n,v)=>n+v.archived_bytes,looseFiles.reduce((n,v)=>n+v.size_bytes,0));
    byId("trashSummary").textContent = "回收站 "+count+" 件 · "+sizeLabel(bytes);
    renderVersions();
  } catch {
    if (request === listRequest) byId("trashSummary").textContent = "版本列表未同步，请刷新项目。";
  }
}
