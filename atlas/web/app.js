// Atlas Range web client: map -> location dialog -> launch -> checklist.
(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let token = localStorage.getItem("atlas_token");
  let me = null, ev = null, map = null, markers = {}, openLoc = null, poll = null;

  async function api(path, body) {
    const r = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token || ""}` },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await r.json().catch(() => ({}));
    if (r.status === 401) { showLogin(); throw new Error("sign in first"); }
    if (!r.ok) throw new Error(data.detail?.[0]?.msg || data.detail || r.statusText);
    return data;
  }

  function toast(msg, kind = "") {
    const t = $("toast");
    t.textContent = msg; t.className = `toast ${kind}`; t.hidden = false;
    clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), 3200);
  }

  // --- sign in ---------------------------------------------------------------
  function showLogin() { $("login").hidden = false; $("login-name").focus(); }
  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const r = await fetch("/api/register", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: $("login-name").value.trim() }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail?.[0]?.msg || d.detail);
      token = d.token; localStorage.setItem("atlas_token", token);
      $("login").hidden = true; start();
    } catch (err) { $("login-err").textContent = err.message; }
  });

  // --- map: real Earth (MapLibre GL), street / topo / satellite, 2D or 3D globe ----
  let is3d = false, layerId = null;
  const ll = (p) => [p[1], p[0]];   // event pack is [lat, lon]; MapLibre wants [lon, lat]

  function buildMap() {
    const m = ev.map;
    const sources = {}, layers = [];
    for (const b of m.layers) {
      sources[`base-${b.id}`] = { type: "raster", tiles: b.tiles, tileSize: b.tile_size,
                                  maxzoom: b.max_zoom, attribution: b.attribution };
      layers.push({ id: `base-${b.id}`, type: "raster", source: `base-${b.id}`,
                    layout: { visibility: "none" } });
    }
    if (m.terrain) {
      sources.dem = { type: "raster-dem", tiles: m.terrain.tiles, encoding: m.terrain.encoding,
                      tileSize: 256, maxzoom: m.terrain.max_zoom, attribution: m.terrain.attribution };
      // hillshade is shown on the topographic layer and in 3D, to read the relief
      layers.push({ id: "hillshade", type: "hillshade", source: "dem", layout: { visibility: "none" },
                    paint: { "hillshade-exaggeration": 0.35, "hillshade-shadow-color": "#0b1a26" } });
    }
    map = new maplibregl.Map({
      container: "map",
      style: { version: 8, sources, layers, sky: {
        "sky-color": "#0b2236", "horizon-color": "#4b7da3", "fog-color": "#0b2236",
        "sky-horizon-blend": 0.6, "horizon-fog-blend": 0.6, "fog-ground-blend": 0.9,
        "atmosphere-blend": ["interpolate", ["linear"], ["zoom"], 0, 1, 6, 0.6, 9, 0] } },
      center: ll(m.center), zoom: m.zoom, pitch: m.pitch, bearing: m.bearing,
      maxPitch: 80, attributionControl: { compact: true },
    });
    map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-left");
    map.addControl(new maplibregl.ScaleControl(), "bottom-left");
    // at world scale, labels only on hover so nearby pins don't overlap
    const far = () => $("map").classList.toggle("far", map.getZoom() < 3.5);
    map.on("zoomend", far); far();
    map.on("load", () => {
      setLayer(localStorage.getItem("atlas_layer") || m.default_layer);
      set3d(localStorage.getItem("atlas_3d") ? localStorage.getItem("atlas_3d") === "1" : m.default_3d);
    });
    buildSwitcher();
  }

  function buildSwitcher() {
    const box = document.createElement("div");
    box.className = "layer-switch";
    box.innerHTML = ev.map.layers.map((b) =>
      `<button data-layer="${esc(b.id)}">${esc(b.name)}</button>`).join("") +
      `<span class="sep"></span><button data-3d="1" title="3D globe with terrain">3D</button>`;
    box.querySelectorAll("[data-layer]").forEach((b) => b.onclick = () => setLayer(b.dataset.layer));
    box.querySelector("[data-3d]").onclick = () => set3d(!is3d);
    $("map").appendChild(box);
  }

  function setLayer(id) {
    if (!ev.map.layers.some((b) => b.id === id)) id = ev.map.default_layer;
    layerId = id; localStorage.setItem("atlas_layer", id);
    for (const b of ev.map.layers)
      map.setLayoutProperty(`base-${b.id}`, "visibility", b.id === id ? "visible" : "none");
    syncHillshade();
    document.querySelectorAll(".layer-switch [data-layer]").forEach((b) =>
      b.classList.toggle("on", b.dataset.layer === id));
  }

  function set3d(on) {
    is3d = on && !!ev.map.terrain; localStorage.setItem("atlas_3d", is3d ? "1" : "0");
    map.setProjection({ type: is3d ? "globe" : "mercator" });
    map.setTerrain(is3d ? { source: "dem", exaggeration: ev.map.terrain.exaggeration } : null);
    if (!is3d && map.getPitch() > 0) map.easeTo({ pitch: 0, bearing: 0 });
    else if (is3d && map.getZoom() > 5 && map.getPitch() < 30) map.easeTo({ pitch: 55 });
    syncHillshade();
    const b = document.querySelector(".layer-switch [data-3d]");
    if (b) { b.classList.toggle("on", is3d); b.disabled = !ev.map.terrain; }
  }

  function syncHillshade() {
    if (map.getLayer("hillshade"))
      map.setLayoutProperty("hillshade", "visibility", (is3d || layerId === "topo") ? "visible" : "none");
  }

  function flyTo(l) {
    map.flyTo({ center: ll(l.position), zoom: l.zoom ?? 10, pitch: is3d ? 55 : 0,
                bearing: is3d ? -20 : 0, speed: 1.4, essential: true });
  }

  function drawLocations() {
    if (!map) buildMap();
    for (const l of ev.locations) {
      if (!markers[l.id]) {
        const el = document.createElement("div");
        el.setAttribute("role", "button"); el.tabIndex = 0;
        el.setAttribute("aria-label", l.name);
        el.onclick = (e) => { e.stopPropagation(); flyTo(l); openLocation(l.id); };
        el.onkeydown = (e) => { if (e.key === "Enter") el.onclick(e); };
        markers[l.id] = new maplibregl.Marker({ element: el, anchor: "bottom" })
          .setLngLat(ll(l.position)).addTo(map);
      }
      const el = markers[l.id].getElement();
      el.className = `marker ${l.state}`;
      el.innerHTML = `<div class="name">${esc(l.name)}</div><div class="bubble"></div>`;
    }
    $("loc-list").innerHTML = ev.locations.map((l) =>
      `<li data-id="${esc(l.id)}"><i class="pin ${l.state}"></i>${esc(l.name)}<span class="pts">${l.points}</span></li>`).join("");
    $("loc-list").querySelectorAll("li").forEach((li) => li.onclick = () => {
      const l = ev.locations.find((x) => x.id === li.dataset.id);
      flyTo(l); openLocation(l.id);
    });
  }

  async function refresh() {
    [me, ev] = await Promise.all([api("/api/me"), api("/api/event")]);
    $("ev-title").textContent = ev.title; $("ev-sub").textContent = ev.subtitle;
    document.title = ev.title;
    $("who").textContent = me.name;
    $("score").textContent = me.score.total;
    renderKali(me.kali);
    drawLocations();
    const board = await api("/api/leaderboard");
    $("board").innerHTML = board.slice(0, 15).map((r) =>
      `<li class="${r.player === me.name ? "me" : ""}"><span>${r.rank}.</span>${esc(r.player)}<span class="t">${r.total}</span></li>`).join("")
      || `<li class="muted">No scores yet</li>`;
  }

  // --- Kali ------------------------------------------------------------------
  function renderKali(k) {
    const st = k?.status || "none";
    $("kali-dot").className = `dot ${st}`;
    $("kali-text").textContent = k ? `${st}${k.address ? " · " + k.address : ""} · ${k.network || ""}` : "not started";
    const b = $("kali-btn");
    b.textContent = k?.console_url && st === "running" ? "Open console" : "Start Kali";
    b.onclick = async () => {
      if (k?.console_url && st === "running") return window.open(k.console_url, "atlas-kali");
      b.disabled = true;
      try { renderKali(await api("/api/kali", {})); toast("Kali client ready", "ok"); }
      catch (e) { toast(e.message, "bad"); } finally { b.disabled = false; }
    };
  }

  // --- location dialog -------------------------------------------------------
  async function openLocation(id) {
    openLoc = id;
    $("dlg").hidden = false;
    await renderLocation();
  }
  function closeDlg() { $("dlg").hidden = true; openLoc = null; clearInterval(poll); poll = null; refresh(); }
  $("dlg-close").onclick = closeDlg;
  $("dlg").addEventListener("click", (e) => { if (e.target.id === "dlg") closeDlg(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("dlg").hidden) closeDlg(); });

  async function renderLocation() {
    const d = await api(`/api/locations/${openLoc}`);
    $("dlg-loc").textContent = d.name;
    $("dlg-title").textContent = d.title;
    $("dlg-chips").innerHTML = [`<span class="chip ${d.difficulty}">${d.difficulty}</span>`,
      ...d.tags.map((t) => `<span class="chip">${esc(t)}</span>`)].join("");
    const body = $("dlg-body");
    if (d.state === "locked") {
      body.innerHTML = `<p class="muted">Locked. Complete ${d.unlock_after.map(esc).join(" and ")} to open this location.</p>
        <div class="actions"><button class="btn" id="b-cancel">Close</button></div>`;
      $("b-cancel").onclick = closeDlg; return;
    }
    const inst = d.instance;
    const live = inst && (inst.status === "running" || inst.status === "starting");
    const all = d.machines.flatMap((m) => m.items);
    const pct = all.length ? Math.round(100 * all.filter((i) => i.done).length / all.length) : 0;
    let html = `<div class="briefing">${esc(d.briefing)}</div>`;
    if (!live && !all.some((i) => i.done)) {
      // first visit: the challenge, then OK launches the target
      html += `<p class="muted">${d.machines.length} target machine${d.machines.length > 1 ? "s" : ""}:
        ${d.machines.map((m) => esc(m.name)).join(", ")}. Clicking OK starts ${d.machines.length > 1 ? "them" : "it"}
        on your range network, reachable from your Kali client.</p>
        ${inst?.status === "error" ? `<p class="err">Last launch failed: ${esc(inst.error)}</p>` : ""}
        <div class="actions"><button class="btn" id="b-cancel">Cancel</button>
        <button class="btn primary" id="b-launch">OK, launch target</button></div>`;
      body.innerHTML = html;
      $("b-cancel").onclick = closeDlg;
      $("b-launch").onclick = launch;
      return;
    }
    html += `<div class="statusline">
      <span class="dot ${inst?.status || "none"}"></span>
      <span>${live ? (inst.status === "running" ? "Target running" : "Target starting…") : "Target stopped"}</span>
      <span class="spacer"></span>
      ${live ? `<button class="btn" id="b-reset" title="Revert to a clean snapshot">Reset</button>
                <button class="btn danger" id="b-stop">Stop</button>`
             : `<button class="btn primary" id="b-launch">Launch target</button>`}
    </div>
    <div class="progress" title="${pct}% complete"><div style="width:${pct}%"></div></div>
    <div class="machines">${d.machines.map((m) => machineHtml(m, inst)).join("")}</div>`;
    body.innerHTML = html;
    if (live) { $("b-reset").onclick = () => act("reset"); $("b-stop").onclick = () => act("stop"); }
    else $("b-launch").onclick = launch;
    bindItems(d);
    clearInterval(poll); poll = null;
    if (inst?.status === "starting") poll = setInterval(async () => {
      if (!openLoc) return;
      const x = await api(`/api/locations/${openLoc}`);
      if (x.instance?.status !== "starting") renderLocation();
    }, 2000);
  }

  function machineHtml(m, inst) {
    const mi = inst?.machines?.[m.id];
    return `<div class="machine"><div class="machine-head"><strong>${esc(m.name)}</strong>
      <span class="chip">${esc(m.os)}</span><span class="ip">${mi?.ip ? esc(mi.ip) : ""}</span></div>
      <ul class="items">${m.items.map((i) => itemHtml(m, i)).join("")}</ul></div>`;
  }

  function itemHtml(m, i) {
    const cls = `item ${i.done ? "done" : ""} ${i.blocked_by.length ? "blocked" : ""}`;
    const key = `${m.id}/${i.id}`;
    let h = `<li class="${cls}"><span class="check"></span>
      <div><span class="cat">${esc(i.category || i.type)}</span><span class="title">${esc(i.title)}</span>
      ${i.required ? "" : ` <span class="chip">optional</span>`}</div>
      <span class="pts">${i.points} pts</span>`;
    if (i.question || i.description) h += `<div class="q">${esc(i.question || i.description)}</div>`;
    for (const hint of i.hints) {
      h += hint.text ? `<div class="hint">Hint: ${esc(hint.text)}</div>`
        : (!i.done ? `<div class="hint"><button class="hintbtn" data-hint="${key}/${hint.index}">Show hint (−${hint.cost})</button></div>` : "");
    }
    if (!i.done && !i.blocked_by.length) {
      const ph = i.type === "flag" ? "flag{…}" : i.type === "manual" ? "Describe what you did and paste evidence" : "Your answer";
      h += i.pending_review ? `<div class="q">Evidence submitted, waiting for a judge.</div>`
        : `<form data-item="${key}"><input name="v" placeholder="${ph}" autocomplete="off" required>
           <button class="btn">${i.type === "manual" ? "Send" : "Submit"}</button></form>`;
    } else if (i.blocked_by.length && !i.done) {
      h += `<div class="q">Unlocks after: ${i.blocked_by.map(esc).join(", ")}</div>`;
    }
    return h + "</li>";
  }

  function bindItems() {
    document.querySelectorAll("#dlg-body form[data-item]").forEach((f) => f.onsubmit = async (e) => {
      e.preventDefault();
      const [machine, item] = f.dataset.item.split("/");
      const btn = f.querySelector("button"); btn.disabled = true;
      try {
        const r = await api(`/api/locations/${openLoc}/submit`, { machine, item, value: f.v.value });
        $("score").textContent = r.score.total;
        if (r.pending_review) toast("Sent for review");
        else if (r.correct) {
          let msg = "Correct!";
          if (r.rank === 1 && r.bonus) msg = `First blood! +${r.bonus} bonus`;
          if (r.location_completed) msg = `Location complete! +${r.completion_bonus}` +
            (r.unlocked?.length ? ` · ${r.unlocked.length} new location${r.unlocked.length > 1 ? "s" : ""} unlocked` : "");
          toast(msg, "ok");
        } else toast("Not quite. Try again.", "bad");
        await renderLocation();
      } catch (err) { toast(err.message, "bad"); btn.disabled = false; }
    });
    document.querySelectorAll("#dlg-body [data-hint]").forEach((b) => b.onclick = async () => {
      const [machine, item, index] = b.dataset.hint.split("/");
      try {
        const r = await api(`/api/locations/${openLoc}/hint`, { machine, item, index: +index });
        $("score").textContent = r.score.total; renderLocation();
      } catch (err) { toast(err.message, "bad"); }
    });
  }

  async function launch() {
    const b = $("b-launch"); if (b) { b.disabled = true; b.textContent = "Launching…"; }
    try { await api(`/api/locations/${openLoc}/launch`, {}); toast("Target launching on your range network", "ok"); }
    catch (e) { toast(e.message, "bad"); }
    await renderLocation(); refreshQuiet();
  }
  async function act(what) {
    try { await api(`/api/locations/${openLoc}/${what}`, {}); toast(what === "stop" ? "Target stopped" : "Target reverted to clean state"); }
    catch (e) { toast(e.message, "bad"); }
    await renderLocation(); refreshQuiet();
  }
  const refreshQuiet = () => refresh().catch(() => {});

  async function start() {
    try { await refresh(); } catch { return; }
    setInterval(refreshQuiet, 15000);
  }

  if (!token) showLogin(); else start();
})();
