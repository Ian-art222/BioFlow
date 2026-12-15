"use strict";
const byId = id => document.getElementById(id);
const labels = {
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
  ++traceRequest;
  ++claimRequest;
  byId("detail").hidden = true;
  byId("claimRows").hidden = true;
  byId("claimStatus").textContent = "陈述依据待复核";
  byId("traceScope").textContent = "追溯待复核";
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
      loadTrace();
      loadClaims();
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

// Local graph as an adjacency list. Each run has one row, even with several parents.
let traceRequest = 0, focusRun = "", offset = 0, filters = {};
function runButton(run) {
  const button = el("button", run.node + "  v" + run.version, "link");
  button.title = run.run_id;
  button.addEventListener("click", () => navigate(run.run_id));
  return button;
}
function navigate(run, start = 0) {
  focusRun = run;
  offset = start;
  byId("traceTitle").focus();
  loadTrace();
}
function updateOptions(id, items) {
  const select = byId(id);
  const value = select.value;
  select.replaceChildren(select.options[0], ...items.map(item => new Option(item.name, item.id)));
  select.value = value;
}
function drawGraph(data) {
  const graph = byId("graph");
  graph.replaceChildren();
  const numbers = new Map(data.nodes.map((n,i) => [n.run_id, i+1]));
  for (const node of data.nodes) {
    const row = el("div", null, "vertex");
    const label = el("div");
    label.append(runButton(node), el("small", node.module + (node.shared ? " · 共享上游" : "")));
    if (node.run_id === data.focus) row.classList.add("current");
    const relatives = el("div", null, "connections");
    for (const [from,to,caption] of [["child","parent","上游"],["parent","child","下游"]]) {
      const edges = data.edges.filter(edge => edge[from] === node.run_id);
      if (!edges.length) continue;
      const line = el("p",caption + " ");
      for (const edge of edges) {
        const link = el("button", "#" + numbers.get(edge[to]), "link");
        link.addEventListener("click", () => navigate(edge[to]));
        line.append(link);
      }
      relatives.append(line);
    }
    row.append(el("span","#"+numbers.get(node.run_id),"muted"),label,relatives);
    graph.append(row);
  }
  if (!data.nodes.length) graph.append(el("p","没有匹配的运行","empty"));
  byId("pager").hidden = !offset && !data.more;
  byId("prev").disabled = !offset;
  byId("next").disabled = !data.more;
}
function drawDetail(data) {
  const panel = byId("detail");
  panel.hidden = !data.focus;
  if (!data.focus) return;
  const run = data.nodes[0];
  panel.replaceChildren(el("h3",run.node+"  v"+run.version),el("small",data.focus));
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
  const params = new URLSearchParams(focusRun ? {run:focusRun} : filters);
  params.set("offset",offset);
  const status = byId("traceScope");
  status.textContent = "正在读取局部图…";
  try {
    const data = await read("/api/trace?" + params);
    if (request !== traceRequest || data.revision !== revision) return;
    if (data.modules) {
      updateOptions("module",data.modules);
      updateOptions("branch",data.branches);
    }
    drawGraph(data);
    drawDetail(data);
    status.textContent = "修订 "+data.revision+" · "+(data.focus ? "当前运行与直接上下游" : "仅显示本页连线") +
      " · 第 "+(1+offset/(data.focus ? 24 : 25))+" 页";
  } catch {
    if (request !== traceRequest) return;
    status.textContent = "追溯读取失败，请重新搜索。";
    byId("graph").replaceChildren();
    byId("detail").hidden = byId("pager").hidden = true;
  }
}
byId("filters").addEventListener("submit", event => {
  event.preventDefault();
  filters = {};
  for (const key of ["module","branch"]) if (byId(key).value) filters[key] = byId(key).value;
  if (byId("query").value) filters.q = byId("query").value;
  navigate("");
});
byId("prev").onclick = () => navigate(focusRun,offset-(focusRun ? 24 : 25));
byId("next").onclick = () => navigate(focusRun,offset+(focusRun ? 24 : 25));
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
