"use strict";

// Run IDs survive a new observation. Edge indices belong only to one graph key.
function createDag(onSelect) {
  const view = byId("graph"), world = byId("world"), cards = byId("cards");
  const lines = byId("edges"), canvas = byId("map"), empty = byId("graphEmpty");
  const form = byId("filters"), query = byId("query");
  const width = 188, height = 88, stepX = 246, stepY = 126;
  const filterIds = ["module", "branch", "state", "query"];
  let key = "", nodes = new Map(), parents, children, branches;
  let visible = new Set(), positions = new Map(), edges = [], bounds, vertical;
  let selected = "", direction = "both", up, down, risk = "", stale = true;
  let x = 0, y = 0, zoom = 1, minimum = .01, dense = false, frame = 0;
  let restored = false, drag = null, fitMode = true, searchTimer, saveTimer;
  const palette = {success:"#07836e", running:"#256cc5", review:"#b77310",
    invalidated:"#72509a", failed:"#c53e43", neutral:"#73828b"};
  const titles = {success:"已完成", running:"运行中", review:"待复核",
    invalidated:"已失效", failed:"失败", neutral:"未完成"};

  function state(n) {
    if (n.validity === "invalidated") return "invalidated";
    if (["failed","interrupted"].includes(n.execution_status)) return "failed";
    if (n.execution_status === "running") return "running";
    if (stale || risk[n.index] !== "1") return "review";
    return n.execution_status === "succeeded" ? "success" : "neutral";
  }

  // Each vertex enters the queue once, even with shared parents.
  function walk(start, links) {
    const found = new Set(start);
    for (const id of found) for (const next of links.get(id) || []) found.add(next);
    return found;
  }
  function highlight() {
    up = selected && direction !== "downstream" ? walk([selected],parents) : new Set();
    down = selected && direction !== "upstream" ? walk([selected],children) : new Set();
    for (const button of byId("directions").children) {
      button.setAttribute("aria-pressed", String(button.id === direction));
    }
  }
  function active(id) { return !selected || selected === id || up.has(id) || down.has(id); }
  function relation(id) {
    if (id === selected) return "current";
    if (up.has(id)) return "ancestor";
    if (down.has(id)) return "descendant";
    return selected ? "off" : "";
  }
  function matches(n, term, module, filter) {
    if (module && n.module_id !== module) return false;
    if (term && !n.search.includes(term)) return false;
    if (filter === "review") return stale || risk[n.index] !== "1";
    if (filter === "invalidated" || filter === "failed") return state(n) === filter;
    return !filter || n.execution_status === filter;
  }

  // Longest-path layering, adapted from the former standalone graph renderer.
  function layout() {
    const degrees = new Map(), rank = new Map(), queue = [], layers = [];
    positions = new Map();
    edges = [];
    for (const id of visible) {
      const count = parents.get(id).filter(p => visible.has(p)).length;
      degrees.set(id,count);
      if (!count) queue.push(id);
      rank.set(id,0);
    }
    for (const id of queue) {
      const level = rank.get(id);
      (layers[level] ??= []).push(id);
      for (const child of children.get(id)) {
        if (!visible.has(child)) continue;
        edges.push([id,child]);
        rank.set(child,Math.max(rank.get(child),level+1));
        degrees.set(child,degrees.get(child)-1);
        if (!degrees.get(child)) queue.push(child);
      }
    }
    if (queue.length !== visible.size) return false;
    const rows = layers.reduce((m,l) => Math.max(m,l.length),0);
    vertical = view.clientWidth < 560;
    layers.forEach((layer,col) => layer.forEach((id,row) => {
      const cross = row+(rows-layer.length)/2;
      positions.set(id, vertical ? {x:cross*211,y:col*stepY} : {x:col*stepX,y:cross*stepY});
    }));
    bounds = vertical ? {w:(rows-1)*211+width,h:(layers.length-1)*stepY+height}
                      : {w:(layers.length-1)*stepX+width,h:(rows-1)*stepY+height};
    return true;
  }

  function edgeShape(a,b) {
    const start = vertical ? a.y+height : a.x+width, end = vertical ? b.y : b.x;
    const from = vertical ? a.x+width/2 : a.y+height/2, to = vertical ? b.x+width/2 : b.y+height/2;
    const mid = (start+end)/2;
    return 'M'+start+' '+from+' C'+mid+' '+from+' '+mid+' '+to+' '+(end-7)+' '+to+
      ' M'+(end-8)+' '+(to-4)+' L'+(end-1)+' '+to+' l-7 4';
  }
  function drawCards() {
    const frag = document.createDocumentFragment();
    for (const [a,b] of edges) {
      const path = document.createElementNS(lines.namespaceURI,"path");
      path.setAttribute("d",edgeShape(positions.get(a),positions.get(b)));
      if (vertical) path.setAttribute("transform","matrix(0 1 1 0 0 0)");
      const hot = selected && active(a) && active(b);
      path.setAttribute("class","edge"+(hot ? (up.has(a) ? " upstream" : " downstream") : selected ? " off" : "") +
        (nodes.get(b).validity === "invalidated" ? " broken" : ""));
      frag.append(path);
    }
    lines.replaceChildren(frag);
    const oldFocus = document.activeElement?.dataset.run;
    let focus;
    for (const [id,p] of positions) {
      const n = nodes.get(id), kind = state(n);
      const card = el("button", null, "vertex "+kind+" "+relation(id));
      card.type = "button";
      card.dataset.run = id;
      card.setAttribute("aria-pressed",String(id === selected));
      card.style.transform = "translate("+p.x+"px,"+p.y+"px)";
      card.title = [n.node,n.module,n.method,id].join(" · ");
      const row = el("span",null,"nodeHead");
      row.append(el("strong",n.node),el("span","v"+n.version,"version"));
      const foot = el("span",null,"nodeFoot");
      foot.append(el("span",kind === "failed" ? labels[n.execution_status] : titles[kind],"badge"));
      if (kind === "review" || kind === "invalidated") foot.append(el("span",labels[n.execution_status] || n.execution_status));
      else if (children.get(id).length > 1) foot.append(el("span","共享上游"));
      else if (parents.get(id).length > 1) foot.append(el("span","多输入"));
      card.append(row,el("small",n.module === n.node ? n.method : n.module),foot);
      card.onclick = () => choose(id);
      card.onfocus = () => {
        if (!card.matches(":focus-visible")) return;
        const rect = card.getBoundingClientRect(), area = view.getBoundingClientRect();
        if (rect.left < area.left || rect.top < area.top || rect.right > area.right || rect.bottom > area.bottom) center(id);
      };
      if (id === oldFocus) focus = card;
      frag.append(card);
    }
    cards.replaceChildren(frag);
    focus?.focus({preventScroll:true});
  }

  // Dense graphs use a viewport-sized canvas. No node-sized DOM or world-sized bitmap.
  function paint() {
    frame = 0;
    if (!dense || !positions.size) return;
    const w = view.clientWidth, h = view.clientHeight, ratio = Math.min(devicePixelRatio,2);
    if (canvas.width !== w*ratio || canvas.height !== h*ratio) {
      canvas.width = w*ratio;
      canvas.height = h*ratio;
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio,0,0,ratio,0,0);
    ctx.clearRect(0,0,w,h);
    const left = -x/zoom, right = (w-x)/zoom, top = -y/zoom, bottom = (h-y)/zoom;
    for (const hot of selected ? [false,true] : [false]) {
      ctx.beginPath();
      for (const [a,b] of edges) {
        if (Boolean(selected && active(a) && active(b)) !== hot) continue;
        const p = positions.get(a), q = positions.get(b);
        if (Math.max(p.x,q.x)+width < left || Math.min(p.x,q.x)>right ||
            Math.max(p.y,q.y)+height < top || Math.min(p.y,q.y)>bottom) continue;
        const ax=x+(p.x+(vertical ? width/2 : width))*zoom, ay=y+(p.y+(vertical ? height : height/2))*zoom;
        const bx=x+(q.x+(vertical ? width/2 : 0))*zoom, by=y+(q.y+(vertical ? 0 : height/2))*zoom;
        ctx.moveTo(ax,ay);
        ctx.lineTo(bx,by);
        if (zoom > .12) {
          const angle = Math.atan2(by-ay,bx-ax);
          for (const diff of [-.5,.5]) {
            ctx.moveTo(bx,by);
            ctx.lineTo(bx-7*Math.cos(angle+diff),by-7*Math.sin(angle+diff));
          }
        }
      }
      ctx.strokeStyle = hot ? "#007568" : zoom < .08 ? "#46667b14" : "#77929d8c";
      ctx.lineWidth = hot ? 2 : 1;
      ctx.stroke();
    }
    for (const [id,p] of positions) {
      if (p.x+width < left || p.x>right || p.y+height < top || p.y>bottom) continue;
      const px=x+p.x*zoom, py=y+p.y*zoom, n=nodes.get(id), kind=state(n);
      ctx.globalAlpha=active(id)?1:.25;
      ctx.fillStyle=palette[kind];
      if (zoom < .42) {
        ctx.fillRect(px,py,Math.max(2,width*zoom),Math.max(2,height*zoom));
      } else {
        ctx.save();
        ctx.translate(px,py);
        ctx.scale(zoom,zoom);
        ctx.beginPath();
        ctx.roundRect(0,0,width,height,10);
        ctx.fillStyle=id===selected?"#dcf6ef":"white";
        ctx.fill();
        ctx.strokeStyle=palette[kind];
        ctx.lineWidth=id===selected?4:1;
        ctx.stroke();
        ctx.fillStyle="#183640";
        ctx.font="bold 15px system-ui";
        ctx.fillText(n.node+"  v"+n.version,12,24,width-24);
        ctx.font="13px system-ui";
        ctx.fillText(n.module,12,47,width-24);
        ctx.fillStyle=palette[kind];
        ctx.fillText(titles[kind]+"  ·  "+(labels[n.execution_status] || n.execution_status),12,72,width-24);
        ctx.restore();
      }
      if (id===selected) {
        ctx.strokeStyle="#063c36";
        ctx.strokeRect(px-2,py-2,Math.max(6,width*zoom+4),Math.max(6,height*zoom+4));
      }
    }
    ctx.globalAlpha=1;
  }

  function transform() {
    world.style.transform = "translate("+x+"px,"+y+"px) scale("+zoom+")";
    byId("scale").textContent = (zoom < .01 ? (zoom*100).toFixed(2) : Math.round(zoom*100))+"%";
    if (dense && !frame) frame=requestAnimationFrame(paint);
    clearTimeout(saveTimer);
    saveTimer = setTimeout(save,120);
  }
  function fit() {
    if (!positions.size) return;
    fitMode=true;
    zoom=Math.min(1,minimum);
    x=(view.clientWidth-bounds.w*zoom)/2;
    y=(view.clientHeight-bounds.h*zoom)/2;
    transform();
  }
  function center(id) {
    const p = positions.get(id);
    if (!p) return;
    zoom = Math.max(.85,zoom);
    fitMode=false;
    x=view.clientWidth/2-(p.x+width/2)*zoom;
    y=view.clientHeight/2-(p.y+height/2)*zoom;
    transform();
  }
  function scale(factor, cx=view.clientWidth/2, cy=view.clientHeight/2) {
    if (!positions.size) return;
    const next=Math.min(2.5,Math.max(Math.min(zoom,minimum*.55,.3),zoom*factor));
    x=cx-(cx-x)*next/zoom;
    y=cy-(cy-y)*next/zoom;
    zoom=next;
    fitMode=false;
    transform();
  }
  function render(reframe=false) {
    const branch=branches.find(b=>b.id===byId("branch").value);
    const allowed=branch ? walk(branch.tips,parents) : null;
    const term=query.value.trim().toLowerCase(), module=byId("module").value, status=byId("state").value;
    visible=new Set();
    for (const [id,n] of nodes) {
      if ((!allowed || allowed.has(id)) && matches(n,term,module,status)) visible.add(id);
    }
    if (selected && !visible.has(selected)) {
      selected="";
      onSelect("");
    }
    const valid=layout();
    if (!valid) { positions.clear(); edges=[]; }
    dense=positions.size>300 || edges.length>750;
    canvas.hidden=!dense || !positions.size;
    world.hidden=dense || !positions.size;
    empty.hidden=!!positions.size;
    empty.textContent=!valid ? "依赖存在循环，请先核对登记关系。" : nodes.size ? "未找到匹配节点，请调整筛选。" : "尚无运行，登记后将在此显示依赖关系。";
    byId("graphCount").textContent=visible.size+" / "+nodes.size+" 个节点 · "+edges.length+" 条依赖";
    view.dataset.nodes=positions.size;

    view.dataset.edges=edges.length;
    if (positions.size) {
      minimum=Math.max(.000001,Math.min((view.clientWidth-40)/bounds.w,(view.clientHeight-44)/bounds.h));
    }
    highlight();
    if (!dense && positions.size) drawCards();
    else { cards.replaceChildren(); lines.replaceChildren(); }
    if (reframe && positions.size) fit();
    else transform();
  }

  function save() {
    if (!restored || !nodes.size) return;
    // History is per tab. Never persist details, file paths or evidence in localStorage.
    const filters=Object.fromEntries(filterIds.map(k=>[k,byId(k).value]));
    history.replaceState({...history.state,dag:{x,y,zoom,selected,direction,filters,fitMode,
      project:byId("project").textContent}},"");
  }
  function choose(id, locate=false) {
    if (!restored || (id && !nodes.has(id))) return;
    if (id && !visible.has(id)) {
      for (const k of filterIds) byId(k).value="";
      render(true);
    }
    selected=id;
    highlight();
    if (!dense) drawCards();
    if (locate || (id && zoom < .45)) center(id);
    else transform();
    onSelect(id);
  }
  function options(id, rows) {
    const select=byId(id), value=select.value;
    select.replaceChildren(select.options[0], ...rows.map(item=>new Option(item.name,item.id)));
    select.value=rows.some(item=>item.id===value) ? value : "";
  }
  function update(data) {
    const changed=data.key!==key, wasEmpty=!positions.size;
    if (changed) {
      nodes=new Map();
      parents=new Map();
      children=new Map();
      const modules=new Map();
      data.nodes.forEach((n,index)=>{
        n.index=index;
        n.search=[n.node,n.method,n.run_id].join(" ").toLowerCase();
        nodes.set(n.run_id,n);
        parents.set(n.run_id,[]);
        children.set(n.run_id,[]);
        modules.set(n.module_id,{id:n.module_id,name:n.module});
      });
      for (const [a,b] of data.edges) {
        const p=data.nodes[a].run_id, c=data.nodes[b].run_id;
        parents.get(c).push(p);
        children.get(p).push(c);
      }
      branches=data.branches;
      options("branch",branches);
      options("module",[...modules.values()]);
      key=data.key;
    }
    const redraw=changed || stale || risk!==data.reuse;
    stale=false;
    risk=data.reuse;
    view.removeAttribute("aria-busy");
    view.dataset.revision=data.revision;
    view.dataset.batch=data.file_batch;
    if (!redraw) return;
    const state=!restored && history.state?.dag;
    const recover=state && state.project===byId("project").textContent;
    if (recover) {
      for (const id of filterIds) byId(id).value=state.filters[id];
      ({x,y,zoom,selected,direction,fitMode}=state);
    }
    restored=true;
    render(!recover && wasEmpty);
    if (recover && selected) onSelect(selected);
  }
  function pending() {
    view.setAttribute("aria-busy","true");
    byId("graphCount").textContent="等待当前项目状态…";
    if (!stale) {
      stale=true;
      if (dense) transform();
      else drawCards();
    }
  }

  form.onsubmit=event=>{
    event.preventDefault();
    clearTimeout(searchTimer);
    if (restored) render(true);
  };
  form.onreset=()=>setTimeout(()=>form.requestSubmit(),0);
  for (const id of ["branch","module","state"]) byId(id).onchange=()=>form.requestSubmit();
  query.oninput=()=>{
    clearTimeout(searchTimer);
    searchTimer=setTimeout(()=>form.requestSubmit(),180);
  };
  byId("directions").onclick=e=>{
    if (!e.target.matches("button")) return;
    direction=e.target.id;
    if (!restored) return;
    highlight();
    if (!dense) drawCards();
    transform();
  };
  byId("plus").onclick=()=>scale(1.3);
  byId("minus").onclick=()=>scale(1/1.3);
  byId("fit").onclick=fit;
  byId("clearSelection").onclick=()=>choose("");
  view.addEventListener("wheel",e=>{
    if (!positions.size || (!e.ctrlKey && !view.contains(document.activeElement))) return;
    e.preventDefault();
    const r=view.getBoundingClientRect();
    scale(Math.exp(Math.max(-.45,Math.min(.45,-e.deltaY*.002))),e.clientX-r.left,e.clientY-r.top);
  },{passive:false});
  view.onpointerdown=e=>{
    if (e.button!==0 || e.target.closest("button") || !positions.size) return;
    view.focus({preventScroll:true});
    drag={x:e.clientX,y:e.clientY,ox:x,oy:y};
    view.setPointerCapture(e.pointerId);
    view.classList.add("drag");
  };
  view.onpointermove=e=>{
    if (!drag) return;
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if (!drag.moved && Math.hypot(dx,dy)<3) return;
    drag.moved=true;
    fitMode=false;
    x=drag.ox+dx;
    y=drag.oy+dy;
    transform();
  };
  view.onpointerup=e=>{
    if (!drag || drag.moved) return;
    if (dense) {
      const r=view.getBoundingClientRect();
      const mx=(e.clientX-r.left-x)/zoom, my=(e.clientY-r.top-y)/zoom;
      let nearest="", distance=Infinity;
      for (const [id,p] of positions) {
        const dx=Math.abs(mx-p.x-width/2), dy=Math.abs(my-p.y-height/2);
        if (dx<=width/2+3/zoom && dy<=height/2+3/zoom && dx+dy<distance) {
          nearest=id;
          distance=dx+dy;
        }
      }
      if (nearest) return choose(nearest,zoom<.42);
    }
    choose("");
  };
  view.onlostpointercapture=()=>{ drag=null; view.classList.remove("drag"); };
  view.onkeydown=e=>{
    const delta={ArrowLeft:[40,0],ArrowRight:[-40,0],ArrowUp:[0,40],ArrowDown:[0,-40]}[e.key];
    if (delta) { x+=delta[0]; y+=delta[1]; fitMode=false; transform(); }
    else if (e.key==="0") fit();
    else if (e.key==="+" || e.key==="=") scale(1.3);
    else if (e.key==="-") scale(1/1.3);
    else if (e.key==="Escape" && restored) choose("");
    else if (e.key==="Enter" && dense) choose(visible.values().next().value,true);
    else return;
    e.preventDefault();
  };
  new ResizeObserver(()=>{
    if (restored && view.clientWidth && !drag) render(fitMode || vertical!==(view.clientWidth<560));
  }).observe(view);
  window.addEventListener("pagehide",save);
  return {update, pending, choose, key:()=>key};
}
