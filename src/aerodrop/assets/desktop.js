(() => {
  "use strict";
  const key = "__NATIVE_CAPABILITY__";
  const $ = id => document.getElementById(id);
  const api = (name, ...args) => window.pywebview.api[name](key, ...args);
  const ns = "http://www.w3.org/2000/svg";
  function icon(name) {
    const el = document.createElementNS(ns, "svg");
    el.setAttribute("class", "icon");
    el.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#i-" + name);
    el.append(use);
    return el;
  }
  let toastTimer;
  function notice(message) {
    clearTimeout(toastTimer);
    $("toast").textContent = String(message);
    $("toast").hidden = false;
    toastTimer = setTimeout(() => { $("toast").hidden = true; }, 4200);
  }
  async function action(fn) {
    try { return await fn(); }
    catch (err) { notice(err && err.message ? err.message : "操作未完成，请重试。"); }
  }
  function theme(value) {
    document.documentElement.dataset.theme = value;
    const dark = value === "dark";
    $("theme").replaceChildren(icon(dark ? "sun" : "moon"));
    const label = dark ? "切换到浅色模式" : "切换到深色模式";
    $("theme").title = label;
    $("theme").setAttribute("aria-label", label);
  }
  function storage(path) {
    $("storage-path").textContent = path;
    $("open-path").title = "打开 " + path;
  }
  function connection(data) {
    $("iface").replaceChildren();
    data.interfaces.forEach(item => {
      const option = document.createElement("option");
      option.value = item.ip;
      option.textContent = item.name + " · " + item.ip;
      $("iface").append(option);
    });
    $("iface").value = data.ip;
    $("iface").disabled = !data.interfaces.length;
    $("address").textContent = data.url || "未连接局域网";
    $("copy-link").disabled = !data.qr;
    $("qr-note").textContent = "请连接 Wi-Fi 或有线局域网，然后刷新网络接口。";
    $("qr-note").hidden = !!data.qr;
    $("qr").hidden = !data.qr;
    if (data.qr) $("qr").src = data.qr;
    else $("qr").removeAttribute("src");
  }
  const rows = new Map();
  let peers = 0, connected = null, sawSnapshot = false, pendingRemoval = null;
  function peerBadge() {
    $("status-count").textContent = connected === false ? "重连中" : peers + " 台在线";
    $("online").classList.toggle("active", peers > 0 && connected !== false);
    $("online").classList.toggle("offline", connected === false);
  }
  function totals() {
    $("count").textContent = rows.size + " 项";
    $("empty").hidden = !!rows.size;
  }
  function volume(bytes) {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let n = Math.max(0, Number(bytes) || 0), i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return n.toFixed(i && n < 100 ? 1 : 0) + " " + units[i];
  }
  function rate(speed) {
    return speed > 0 ? (speed / 1000000).toFixed(2) + " MB/s" : "";
  }
  function smallButton(label, glyph, callback) {
    const button = document.createElement("button");
    button.type = "button"; button.className = "icon-btn subtle";
    button.title = label; button.setAttribute("aria-label",label);
    button.append(icon(glyph)); button.addEventListener("click", callback);
    return button;
  }
  const observers = new Map(), queue = [];
  let loading = 0;
  function loadPreviews() {
    while (loading < 2 && queue.length) {
      const item = queue.shift();
      if (!item.tile.isConnected) continue;
      loading++;
      api("thumbnail", item.id).then(src => {
        if (src && item.tile.isConnected) {
          const img = document.createElement("img");
          img.alt = ""; img.src = src; item.tile.replaceChildren(img);
        }
      }).catch(() => {}).finally(() => { loading--; loadPreviews(); });
    }
  }
  const visible = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (!entry.isIntersecting) return;
      const tile = entry.target, id = observers.get(tile);
      if (id) {
        queue.push({id, tile}); observers.delete(tile); visible.unobserve(tile);
      }
    });
    loadPreviews();
  }, {root:$("records"), rootMargin:"80px"});
  function forget(row) {
    visible.unobserve(row.tile); observers.delete(row.tile); row.el.remove();
  }
  function removeDialog(id, isText) {
    pendingRemoval = id;
    $("remove-dialog").querySelector("p").textContent = isText
      ? "这条文字将从本次会话的设备上移除。"
      : "文件会保留在原位置，手机端的共享链接将失效。";
    $("remove-dialog").showModal();
  }
  function createRow(data) {
    const el = document.createElement("article"); el.className = "record";
    const tile = document.createElement("div"); tile.className = "file-tile";
    const copy = document.createElement("div"); copy.className = "record-copy";
    const name = document.createElement("strong"); name.className = "record-name";
    const meta = document.createElement("div"); meta.className = "record-meta";
    const bar = document.createElement("progress"); bar.max = 100; bar.hidden = true;
    bar.setAttribute("aria-label","传输进度");
    copy.append(name, meta, bar);
    const buttons = document.createElement("div"); buttons.className = "record-actions";
    const text = data.kind === "text";
    const primary = smallButton(text ? "复制文字" : "打开所在位置", text ? "copy" : "folder",
      () => action(async () => {
        await api(text ? "copy_text" : "reveal",data.id);
        if (text) notice("已复制文字");
      }));
    const remove = smallButton("删除记录","delete",() => removeDialog(data.id,text));
    remove.classList.add("remove"); buttons.append(primary, remove); el.append(tile,copy,buttons);
    return {el,tile,name,meta,bar,primary,remove,glyph:"",preview:false};
  }
  function upsert(data, prepend) {
    let row = rows.get(data.id);
    if (!row) {
      row = createRow(data); rows.set(data.id,row);
      if (prepend) $("records").prepend(row.el); else $("records").append(row.el);
    }
    const text = data.kind === "text", fromPc = data.source === "pc", upload = data.status === "uploading";
    const dl = data.download, downloading = !!(dl && dl.active);
    const name = text ? data.text : data.name;
    row.name.textContent = name; row.name.title = text ? name : data.relative_path || name;
    const glyph = text ? "text" : data.thumbnail_url ? "photo" : /\.(mp4|mov|m4v|webm|mkv|avi)$/i.test(name) ? "video" : "file";
    if (row.glyph !== glyph) {
      row.glyph = glyph; row.tile.className = "file-tile " + glyph; row.tile.replaceChildren(icon(glyph));
    }
    if (data.thumbnail_url && !row.preview) {
      row.preview = true; observers.set(row.tile,data.id); visible.observe(row.tile);
    }
    const when = new Date(data.created).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
    const downloaded = dl && !dl.active && dl.done === dl.total;
    const direction = downloading ? "手机下载中" : upload ? "接收中" :
      fromPc && downloaded ? "手机已下载" : fromPc ? "电脑发出" : "手机发来";
    const speed = dl && !upload ? dl.speed : data.speed;
    const status = [direction, volume(data.size), rate(speed), when];
    row.meta.textContent = status.filter(Boolean).join(" · ");
    row.bar.hidden = !upload && !downloading;
    if (!row.bar.hidden) {
      const total = downloading ? dl.total : data.size;
      const done = downloading ? dl.done : data.done;
      if (total > 0) row.bar.value = Math.min(100, done / total * 100);
      else row.bar.removeAttribute("value");
    }
    row.primary.disabled = upload; row.remove.disabled = upload || downloading;
  }
  function snapshot(data) {
    for (const row of rows.values()) forget(row);
    rows.clear(); data.records.forEach(record => upsert(record,false));
    peers = data.peers; peerBadge(); totals();
  }
  window.addEventListener("aero:room", ({detail:event}) => {
    if (event.type === "snapshot") { sawSnapshot = true; snapshot(event); }
    if (event.type === "upsert") { upsert(event.record,true); totals(); }
    if (event.type === "remove" && rows.has(event.id)) {
      forget(rows.get(event.id)); rows.delete(event.id); totals();
    }
    if (event.type === "peers") { peers = event.peers; peerBadge(); }
  });
  window.addEventListener("aero:connected", e => {connected = e.detail; peerBadge();});
  window.addEventListener("aero:notice", e => notice(e.detail));
  $("remove-cancel").onclick = () => $("remove-dialog").close();
  $("remove-ok").onclick = () => action(async () => {
    const id = pendingRemoval; $("remove-dialog").close(); if (id) await api("dismiss",id);
  });
  $("theme").onclick = () => action(async () => {
    const value = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    await api("set_theme",value); theme(value);
  });
  $("refresh").onclick = () => action(async () => connection(await api("refresh_network")));
  $("iface").onchange = () => action(async () => connection(await api("select_ip",$("iface").value)));
  $("copy-link").onclick = () => action(async () => { await api("copy_link"); notice("已复制手机配对链接"); });
  $("change-folder").onclick = $("change-storage").onclick = () => action(async () => storage(await api("choose_storage")));
  $("open-folder").onclick = $("open-path").onclick = () => action(() => api("open_storage"));
  for (const [id,kind] of [["pick-files","files"],["pick-folder","folder"]]) {
    $(id).onclick = () => action(async () => {
      const count = await api("pick",kind);
      if (count) notice("已共享 " + count + " 个文件");
    });
  }
  const zone = $("drop-zone");
  for (const type of ["dragover","drop"]) window.addEventListener(type, e => e.preventDefault());
  zone.addEventListener("dragover", e => {
    e.preventDefault(); e.dataTransfer.dropEffect = "copy"; zone.classList.add("dragging");
  });
  zone.addEventListener("dragleave", e => { if (!zone.contains(e.relatedTarget)) zone.classList.remove("dragging"); });
  zone.addEventListener("drop", e => {
    e.preventDefault(); zone.classList.remove("dragging");
    if (!e.isTrusted) return;
    const files = Array.from(e.dataTransfer.files);
    const host = window.chrome && window.chrome.webview;
    if (files.length && host && host.postMessageWithAdditionalObjects) {
      try { host.postMessageWithAdditionalObjects("FilesDropped",files); }
      catch (_) { notice("系统无法读取拖入的文件，请点击选择文件或文件夹。"); }
    } else notice("请点击选择文件或文件夹。");
  });
  let sending = false;
  $("message").oninput = () => { $("send").disabled = sending || !$("message").value.trim(); };
  $("message").onkeydown = e => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && !e.isComposing) {e.preventDefault(); $("text-form").requestSubmit();}
  };
  $("text-form").onsubmit = e => {
    e.preventDefault();
    const value = $("message").value;
    if (!sending && value.trim()) action(async () => {
      sending = true;
      $("send").disabled = true;
      try {
        await api("send_text",value);
        if ($("message").value === value) $("message").value = "";
        notice("文字已发送");
      } finally { sending = false; $("message").oninput(); }
    });
  };
  $("paste-send").onclick = () => action(async () => { await api("paste_send"); notice("已发送剪贴板文字"); });
  async function initialize() {
    await action(async () => {
      const data = await api("bootstrap");
      theme(data.theme); storage(data.storage); connection(data.connection);
      if (!sawSnapshot) snapshot(data.room);
    });
  }
  if (window.pywebview && window.pywebview.api && window.pywebview.api.bootstrap) initialize();
  else window.addEventListener("pywebviewready",initialize,{once:true});
})();
