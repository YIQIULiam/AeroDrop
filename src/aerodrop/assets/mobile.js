/* The phone sends File objects directly and downloads through native browser links. */
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const records = new Map(), jobs = new Map(), rows = new Map();
  const limit = 3, textLimit = 65536;
  let side = "pc", visibleCount = 40, running = 0, sendingText = false;
  let session = false, handshake = false, expired = false, ws = null;
  let delay = 750, timer, toastTimer, frame = false, sequence = 0, copyReturn;
  let token = new URLSearchParams(location.hash.slice(1)).get("token");
  const pickerMedia = byId("media-picker"), pickerFile = byId("file-picker"), message = byId("message");

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    const use = document.createElementNS(ns, "use");
    svg.setAttribute("class", "icon"); svg.setAttribute("aria-hidden", "true");
    use.setAttribute("href", "#i-" + name); svg.appendChild(use);
    return svg;
  }
  function notify(text, duration = 3200) {
    const box = byId("notice");
    clearTimeout(toastTimer);
    box.textContent = text; box.hidden = !text;
    if (text && duration) toastTimer = setTimeout(() => { box.hidden = true; }, duration);
  }
  function status(state, text) {
    const badge = byId("connection");
    badge.dataset.state = state; badge.querySelector("span").textContent = text;
  }
  function size(n) {
    let v = Math.max(0, Number(n) || 0);
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0; while (v >= 1000 && i < units.length - 1) { v /= 1000; i++; }
    return new Intl.NumberFormat("zh-CN", {maximumFractionDigits: i && v < 100 ? 1 : 0}).format(v) + " " + units[i];
  }
  function rate(v) { return ((Number(v) || 0) / 1000000).toFixed(1) + " MB/s"; }
  function time(ms) {
    const d = new Date(ms);
    return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString("zh-CN", {hour:"2-digit",minute:"2-digit",hour12:false});
  }
  function id() {
    const b = new Uint8Array(16);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(b);
    else for (let i = 0; i < b.length; i++) b[i] = Math.floor(Math.random()*256);
    b[6] = (b[6] & 15) | 64; b[8] = (b[8] & 63) | 128;
    const digits = Array.from(b, x => x.toString(16).padStart(2,"0")).join("");
    return [digits.slice(0,8),digits.slice(8,12),digits.slice(12,16),digits.slice(16,20),digits.slice(20)].join("-");
  }
  function safeApiUrl(path) {
    if (!path) return "";
    try {
      const u = new URL(path, location.origin);
      return u.origin === location.origin && u.pathname.startsWith("/api/") ? u.href : "";
    } catch (_) { return ""; }
  }
  function rejected(code, detail) {
    const reason = new Error(typeof detail === "string" && detail ? detail : "请求未完成（" + code + "）");
    reason.status = code;
    return reason;
  }
  async function api(path, options = {}) {
    const response = await fetch(path, {...options, credentials:"same-origin", cache:"no-store"});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw rejected(response.status, data.detail);
    return data;
  }
  const jsonPost = value => ({method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(value)});
  function setControls() {
    byId("media-button").disabled = !session;
    byId("file-button").disabled = !session;
    byId("send").disabled = !session || sendingText || !message.value.trim();
  }
  function setExpired() {
    session = false; expired = true; setControls();
    status("idle","需要重新配对");
    notify("请重新扫描电脑上的 AeroDrop 二维码。",0);
  }
  function put(record, announce = false) {
    if (!record || typeof record.id !== "string") return;
    const previous = records.get(record.id);
    const fresh = !previous;
    record.seq = previous ? previous.seq : ++sequence;
    records.set(record.id,record);
    if (record.status === "ready" && record.upload_id) {
      const job = jobs.get(record.upload_id);
      if (job && job.state === "failed") jobs.delete(job.id);
    }
    if (announce && fresh && record.source === "pc" && side !== "pc") notify("收到电脑发来的" + (record.kind === "text" ? "文字" : "文件"));
  }
  function hydrate(state) {
    if (!Array.isArray(state.records)) return;
    records.clear();
    // Snapshots arrive newest first; retain that order for files published in the same millisecond.
    for (let i = state.records.length - 1; i >= 0; i--) put(state.records[i]);
    redraw();
  }
  function later() {
    clearTimeout(timer);
    if (expired) return;
    timer = setTimeout(connect, delay);
    delay = Math.min(10000, delay * 1.8);
  }
  async function connect() {
    if (expired || handshake || (ws && (ws.readyState === 0 || ws.readyState === 1))) return;
    clearTimeout(timer);
    handshake = true;
    try {
      if (token) {
        await api("/api/pair",jsonPost({token}));
        token = null;
        try { history.replaceState(null,"",location.pathname+location.search); } catch (_) {}
      }
      const state = await api("/api/state");
      hydrate(state); session = true; setControls(); schedule();
      const current = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://")+location.host+"/ws");
      ws = current;
      current.onopen = () => {
        if (current !== ws) return;
        delay = 750; status("live","已连接电脑"); setControls();
      };
      current.onmessage = event => {
        if (current !== ws) return;
        let data; try { data=JSON.parse(event.data); } catch (_) { return; }
        if (data.type === "snapshot") hydrate(data);
        else if (data.type === "upsert") { put(data.record,true); redraw(); }
        else if (data.type === "remove") { records.delete(data.id); redraw(); }
      };
      current.onclose = event => {
        if (current !== ws) return;
        ws = null;
        if (event.code === 1008 || event.code === 4401 || event.code === 4403) { setExpired(); return; }
        status("waiting","正在重新连接"); later();
      };
      current.onerror = () => { current.close(); };
    } catch (error) {
      session = false; setControls();
      if (error.status === 401 || error.status === 403) setExpired();
      else { status("waiting","等待电脑连接"); later(); }
    } finally { handshake = false; }
  }

  function selectTab(value) {
    side = value; visibleCount = 40;
    document.querySelectorAll("[data-tab]").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.tab === value)));
    redraw();
  }
  function chooseKind(record) {
    if (record.kind === "text") return "text";
    if (record.thumbnail_url || /\.(png|jpe?g|gif|webp|avif|heic|heif|bmp|tiff?)$/i.test(record.name || "")) return "photo";
    if (/\.(mp4|m4v|mov|mkv|webm|avi|mts|3gp)$/i.test(record.name || "")) return "video";
    return "file";
  }
  function rowShell() {
    const row = node("article","glass record");
    const top = node("div","row-top"), badge = node("div","type-icon");
    const copy = node("div","row-copy"), title = node("h3","row-name"), path = node("span","row-path");
    const meta = node("div","row-meta"), speed = node("div","row-speed"), actions = node("div","row-actions");
    const body = node("p","row-text"), error = node("p","row-error");
    const progress = node("div","row-progress"); progress.setAttribute("role","progressbar");
    progress.setAttribute("aria-label","传输进度"); progress.setAttribute("aria-valuemin","0"); progress.setAttribute("aria-valuemax","100");
    const bar = node("i"); progress.append(bar); copy.append(title,path,meta,speed);
    top.append(badge,copy,actions); row.append(top,body,progress,error);
    return {row,badge,title,path,meta,speed,actions,body,error,progress,bar};
  }
  function actionButton(name,label,callback) {
    const button = node("button","row-action");
    button.type = "button"; button.title = label; button.setAttribute("aria-label",label);
    button.append(icon(name)); button.addEventListener("click",callback);
    return button;
  }
  function placeActions(ui, item, local) {
    const url = safeApiUrl(item.download_url);
    const actionKey = local ? (item.state === "failed" ? "retry" : "cancel") :
      item.kind === "text" ? "copy" : (item.status === "ready" && url ? "get:"+url : "none");
    if (ui.actionKey === actionKey) return;
    ui.actionKey = actionKey; ui.actions.replaceChildren();
    if (local) {
      if (actionKey === "retry") ui.actions.append(actionButton("retry","重试发送",()=>retry(item)));
      ui.actions.append(actionButton("x",actionKey === "retry" ? "移出队列" : "取消发送",()=>cancelJob(item)));
    } else if (actionKey === "copy") {
      ui.actions.append(actionButton("copy","复制文字",e=>copyText(item.text || "",e.currentTarget)));
    } else if (actionKey.startsWith("get:")) {
      const a = node("a","row-action"); a.href = url; a.download = item.name || "";
      a.setAttribute("aria-label","下载原文件"); a.title = "下载原文件"; a.append(icon("arrow-down"));
      if (/MicroMessenger/i.test(navigator.userAgent)) {
        a.addEventListener("click",()=>notify("如微信未开始下载，可在右上角选择「在浏览器中打开」。",6000));
      }
      ui.actions.append(a);
    }
  }
  function setValue(element,value) {
    const string = String(value || "");
    if (element.textContent !== string) element.textContent = string;
  }
  function paint(ui, item, local) {
    const kind = chooseKind(item);
    if (ui.badge.dataset.kind !== kind) {
      ui.badge.dataset.kind = kind; ui.badge.replaceChildren(icon(kind)); ui.photo = null;
    }
    const thumb = safeApiUrl(item.thumbnail_url);
    if ((ui.photo || "") !== thumb) {
      const prev = ui.badge.querySelector("img"); if (prev) prev.remove();
      ui.photo = thumb;
      if (thumb) {
        const img = node("img","thumb"); img.alt = ""; img.loading = "lazy"; img.decoding = "async";
        img.addEventListener("error", () => img.remove(),{once:true}); img.src = thumb; ui.badge.append(img);
      }
    }
    setValue(ui.title,kind === "text" ? (side === "pc" ? "电脑文字" : "手机文字") : item.name);
    const relative = item.relative_path || "";
    setValue(ui.path,relative && relative !== item.name ? relative : ""); ui.path.hidden = !ui.path.textContent;
    const failed = local && item.state === "failed";
    let description = kind === "text" ? time(item.created) : size(item.size)+" · "+time(item.created);
    if (local && item.state === "queued") description += " · 等待发送";
    else if (failed || item.status === "failed") description += " · 发送失败";
    else if (!local && item.source === "phone" && item.status === "ready" && kind !== "text") description += " · 已接收";
    setValue(ui.meta,description);
    const downloading = !local && item.download && item.download.active > 0;
    const transferring = local ? item.state === "sending" : item.status === "uploading" || downloading;
    ui.progress.hidden = !transferring; ui.speed.hidden = !transferring;
    if (transferring) {
      const done = downloading ? item.download.done : item.done;
      const total = downloading ? item.download.total : item.size;
      const pct = total > 0 ? Math.min(100,Math.max(0,Math.floor(100 * done / total))) : 0;
      const speed = downloading ? item.download.speed : item.speed;
      setValue(ui.speed,(!downloading && pct === 100 ? "正在保存" : (downloading ? "下载 " : "上传 ") + pct+"%")+" · "+rate(speed));
      ui.bar.style.width = pct+"%"; ui.progress.setAttribute("aria-valuenow",String(pct));
    }
    ui.body.hidden = kind !== "text"; if (!ui.body.hidden) setValue(ui.body,item.text);
    ui.error.hidden = !failed; if (failed) setValue(ui.error,item.error);
    placeActions(ui,item,local);
  }
  function render() {
    frame = false;
    const items = [];
    if (side === "phone") jobs.forEach(j=>items.push({key:"j:"+j.id,item:j,local:true}));
    records.forEach(r=>{
      if (r.source === side && !(r.upload_id && jobs.has(r.upload_id))) items.push({key:"r:"+r.id,item:r,local:false});
    });
    items.sort((a,b)=>b.item.created-a.item.created || (b.item.seq || 0)-(a.item.seq || 0));
    setValue(byId("count"),items.length+" 项"); byId("empty").hidden=items.length>0;
    setValue(byId("empty-title"),side === "pc" ? "等待电脑投送" : "还没有发送记录");
    setValue(byId("empty-note"),side === "pc" ? "电脑拖入文件或发送文字后，就会出现在这里。" : "从下方选取照片、视频或文件，或在上方发送文字。");
    const list = byId("records"), visible = items.slice(0,visibleCount);
    const keys = new Set(visible.map(v=>v.key));
    for (const [key,ui] of rows) if (!keys.has(key)) { ui.row.remove(); rows.delete(key); }
    visible.forEach((v,i)=>{
      let ui=rows.get(v.key); if (!ui) { ui=rowShell(); rows.set(v.key,ui); }
      paint(ui,v.item,v.local);
      if (list.children[i] !== ui.row) list.insertBefore(ui.row,list.children[i] || null);
    });
    byId("more").hidden = visibleCount >= items.length;
  }
  function redraw() {
    if (!frame) { frame = true; requestAnimationFrame(render); }
  }

  function enqueue(files) {
    if (!session) { notify("连接电脑后即可发送文件。"); return; }
    for (const file of files) {
      const key=id();
      jobs.set(key,{id:key,file,name:file.name,size:file.size,created:Date.now(),seq:++sequence,state:"queued",speed:0,done:0});
    }
    selectTab("phone"); schedule();
  }
  function cancelJob(job) {
    if (!jobs.has(job.id)) return;
    jobs.delete(job.id);
    if (job.xhr) job.xhr.abort();
    redraw(); schedule();
  }
  async function retry(job) {
    if (job.state !== "failed" || job.checking) return;
    job.checking = true;
    try {
      // A lost HTTP response might follow a successful save. Reconcile before sending again.
      const state = await api("/api/state");
      const existing = state.records.find(record => record.upload_id === job.id);
      if (existing) {
        put(existing); redraw();
        notify(existing.status === "ready" ? "电脑已收到这个文件。" : "电脑仍在处理上次发送，请稍后查看。");
        return;
      }
      if (!jobs.has(job.id)) return;
      job.state="queued"; job.done=0; job.speed=0; job.error=""; redraw(); schedule();
    } catch (error) { notify(error.status === 401 ? "请重新扫码后发送。" : "无法连接电脑，请稍后重试。"); }
    finally { job.checking = false; }
  }
  function schedule() {
    if (!session) return;
    for (const job of jobs.values()) {
      if (running >= limit) break;
      if (job.state === "queued") upload(job);
    }
  }
  function upload(job) {
    const xhr = new XMLHttpRequest();
    job.xhr=xhr; job.state="sending"; running++;
    let prev=0, last=performance.now(), settled=false;
    function finish(success,detail) {
      if (settled) return;
      settled=true; running--; job.xhr=null;
      if (success || Array.from(records.values()).some(r=>r.upload_id === job.id && r.status === "ready")) {
        jobs.delete(job.id);
      } else if (jobs.has(job.id)) {
        job.state="failed"; job.error=detail || "发送未完成，点击重试。";
      }
      redraw(); schedule();
    }
    try {
      xhr.open("POST","/api/files");
      xhr.responseType="json";
      xhr.setRequestHeader("Content-Type","application/octet-stream");
      xhr.setRequestHeader("X-File-Name",encodeURIComponent(job.name));
      xhr.setRequestHeader("X-File-Size",String(job.size));
      xhr.setRequestHeader("X-Upload-Id",job.id);
      xhr.upload.onprogress=e=>{
        const now=performance.now(); job.done=Math.min(job.size,e.loaded);
        if (now-last>=120 || job.done === job.size) {
          const instant=(job.done-prev)*1000/Math.max(1,now-last);
          job.speed=job.speed ? job.speed*.4+instant*.6 : instant;
          prev=job.done;last=now;redraw();
        }
      };
      xhr.onload=()=>{
        const success=xhr.status>=200 && xhr.status<300;
        if (success) put(xhr.response);
        if (xhr.status===401 || xhr.status===403) setExpired();
        finish(success, xhr.response && typeof xhr.response.detail === "string" ? xhr.response.detail : "电脑未完成接收。");
      };
      xhr.onerror=()=>finish(false,"网络中断。保留此页面，连接恢复后可重试。");
      xhr.onabort=()=>finish(false,"发送已取消。");
      xhr.send(job.file);
    } catch (error) { finish(false,error.message); }
    redraw();
  }

  async function sendText(event) {
    event.preventDefault();
    const text=message.value;
    if (!session || sendingText || !text.trim()) return;
    if (new Blob([text]).size>textLimit) { notify("单条文字不能超过 64 KiB。"); return; }
    sendingText=true;setControls();
    try {
      put(await api("/api/text",jsonPost({text})));
      if (message.value===text) message.value="";
      selectTab("phone"); notify("文字已发送到电脑。");
    } catch (error) { if (error.status===401 || error.status===403) setExpired(); else notify(error.message || "发送失败，请重试。"); }
    finally { sendingText=false;setControls(); }
  }
  async function paste() {
    if (navigator.clipboard && navigator.clipboard.readText) {
      try {
        const value=await navigator.clipboard.readText();
        message.setRangeText(value,message.selectionStart,message.selectionEnd,"end");
        message.focus();setControls();return;
      } catch (_) { /* Plain LAN HTTP and embedded browsers may deny clipboard reads. */ }
    }
    message.focus(); notify("长按输入框选择「粘贴」，然后点发送。",4900);
  }
  async function copyText(text, origin) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try { await navigator.clipboard.writeText(text);notify("文字已复制。");return; } catch (_) {}
    }
    const field=byId("copy-field"); copyReturn=origin; field.value=text;
    byId("copy-layer").hidden=false;field.focus();field.select();field.setSelectionRange(0,field.value.length);
    let ok=false; try { ok=document.execCommand("copy"); } catch (_) {}
    if (ok) { endCopy();notify("文字已复制。"); }
  }
  function endCopy() {
    byId("copy-layer").hidden=true;byId("copy-field").value="";
    if (copyReturn && copyReturn.isConnected) copyReturn.focus();
    copyReturn=null;
  }
  function applyTheme(mode) {
    const dark=mode==="dark"; document.documentElement.dataset.theme=dark?"dark":"light";
    const toggle=byId("appearance"); toggle.setAttribute("aria-label",dark?"切换到浅色":"切换到深色");
    toggle.replaceChildren(icon(dark?"sun":"moon"));
  }
  try { applyTheme(localStorage.getItem("aerodrop.appearance")); } catch (_) { applyTheme("light"); }
  byId("appearance").addEventListener("click",()=>{
    const mode=document.documentElement.dataset.theme==="dark"?"light":"dark"; applyTheme(mode);
    try { localStorage.setItem("aerodrop.appearance",mode); } catch (_) {}
  });
  byId("address").textContent=location.host;
  byId("media-button").addEventListener("click",()=>pickerMedia.click());
  byId("file-button").addEventListener("click",()=>pickerFile.click());
  [pickerMedia,pickerFile].forEach(input=>input.addEventListener("change",()=>{
    const files=Array.from(input.files || []);input.value="";if(files.length) enqueue(files);
  }));
  document.querySelectorAll("[data-tab]").forEach(tab=>tab.addEventListener("click",()=>selectTab(tab.dataset.tab)));
  byId("more").addEventListener("click",()=>{visibleCount+=40;redraw();});
  byId("compose").addEventListener("submit",sendText);
  message.addEventListener("input",setControls);
  message.addEventListener("keydown",e=>{if(e.key==="Enter" && (e.ctrlKey || e.metaKey)) sendText(e);});
  byId("paste").addEventListener("click",paste);byId("close-copy").addEventListener("click",endCopy);
  document.addEventListener("keydown",e=>{if(e.key==="Escape" && !byId("copy-layer").hidden) endCopy();});
  window.addEventListener("online",connect);
  // Some camera apps reuse the existing browser tab when scanning another QR.
  window.addEventListener("hashchange",()=>{
    if (new URLSearchParams(location.hash.slice(1)).get("token")) location.reload();
  });
  window.addEventListener("pageshow",connect);
  window.addEventListener("pagehide",()=>{
    clearTimeout(timer);
    if (ws) { const old=ws;ws=null;old.close(); }
  });
  document.addEventListener("visibilitychange",()=>{if(!document.hidden) connect();});
  setControls(); render(); connect();
})();
