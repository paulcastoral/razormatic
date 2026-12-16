// Razormatic front end. Python does the audio; this draws and sends commands.
"use strict";
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

const api = async (method, url, body) => {
  const opt = { method, headers: {} };
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) { opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch(url, opt);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};

const S = { project: null, status: null, waves: {}, screen: "home", lanes: {}, sel: null,
  grid: { view0: 0, zoomBars: 8 }, main: { view0: 0, zoomBars: 32 } };

// ------------------------------------------------------------ jobs
async function runJob(jid, title) {
  $("#overlay").classList.remove("hidden");
  $("#oTitle").textContent = title;
  try {
    for (;;) {
      const j = await api("GET", `/api/jobs/${jid}`);
      $("#oBar").style.width = `${Math.round(j.progress * 100)}%`;
      $("#oMsg").textContent = j.message;
      if (j.state === "done") return j.result;
      if (j.state === "error") throw new Error(j.message);
      await new Promise((r) => setTimeout(r, 400));
    }
  } finally { $("#overlay").classList.add("hidden"); }
}

// ------------------------------------------------------------ player
// Server player (Mac audio output) when available, browser <audio> otherwise.
const P = {
  playing: false, pos: 0, dur: 0, t0: 0, p0: 0, which: null, fallback: false,
  async load(which) {
    this.stop(true);
    this.which = which;
    this.fallback = !(S.status && S.status.player && S.status.player.available);
    if (this.fallback) {
      const a = $("#fallbackAudio");
      a.src = `/api/projects/${S.project.id}/file/${which === "source" ? sourceFile() : "warped.wav"}`;
      this.pos = 0;
      return;
    }
    const st = await api("POST", "/api/player/load", { project: S.project.id, which });
    this.dur = st.duration; this.pos = st.pos;
    for (const [n, v] of Object.entries(S.lanes)) api("POST", "/api/player", { lane: n, settings: v });
  },
  now() {
    if (this.fallback) return $("#fallbackAudio").currentTime;
    return this.playing ? this.p0 + (performance.now() - this.t0) / 1000 : this.pos;
  },
  async play() {
    if (this.fallback) { $("#fallbackAudio").currentTime = this.pos; await $("#fallbackAudio").play(); this.playing = true; return; }
    const st = await api("POST", "/api/player", { pos: this.pos, playing: true });
    this.playing = st.playing; this.p0 = st.pos; this.t0 = performance.now();
  },
  stop(silent) {
    if (this.fallback) { const a = $("#fallbackAudio"); this.pos = a.currentTime || this.pos; a.pause(); this.playing = false; return; }
    if (this.playing) this.pos = this.now();
    this.playing = false;
    if (!silent) api("POST", "/api/player", { playing: false });
    else api("POST", "/api/player", { playing: false }).catch(() => {});
  },
  async seek(t) {
    this.pos = Math.max(0, t);
    if (this.fallback) { $("#fallbackAudio").currentTime = this.pos; return; }
    const st = await api("POST", "/api/player", { pos: this.pos });
    this.p0 = st.pos; this.t0 = performance.now();
  },
  lane(name, settings) { if (!this.fallback) api("POST", "/api/player", { lane: name, settings }); },
  click(on) { if (!this.fallback) api("POST", "/api/player", { click: on }); },
  async sync() {
    if (this.fallback || !this.playing) return;
    const st = await api("GET", "/api/player");
    this.p0 = st.pos; this.t0 = performance.now(); this.playing = st.playing; if (!st.playing) this.pos = st.pos;
  },
};
setInterval(() => P.sync().catch(() => {}), 700);
$("#fallbackAudio").addEventListener("ended", () => { P.playing = false; updatePlayButtons(); });

function sourceFile() {
  const f = S.project.files || [];
  return f.includes("source_44k.wav") ? "source_44k.wav" : f.includes("source.wav") ? "source.wav" : S.project.source;
}

// ------------------------------------------------------------ drawing
function fit(canvas) {
  const r = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(1, Math.round(r.width * dpr)), h = Math.max(1, Math.round(r.height * dpr));
  if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.clearRect(0, 0, canvas.width, canvas.height);  // wipe the last draw, or old grid lines pile up
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, w: r.width, h: r.height };
}

// rekordbox-style: lows red, mids green, highs blue; height = peak
function drawWave(canvas, wave, t0, t1, opts = {}) {
  const { ctx, w, h } = fit(canvas);
  ctx.fillStyle = opts.bg || "#000"; ctx.fillRect(0, 0, w, h);
  if (!wave) return;
  const ps = wave.per_second, n = wave.peak.length, mid = h / 2;
  const gain = opts.gain ?? 1;
  const bucketsPerPx = ((t1 - t0) * ps) / w;
  for (let x = 0; x < w; x++) {
    let pk = 0, lo = 0, mi = 0, hi = 0;
    if (bucketsPerPx < 1) {
      // zoomed in past the data: blend the two nearest buckets so it stays smooth
      const f = (t0 + ((x + 0.5) / w) * (t1 - t0)) * ps - 0.5;
      const i = Math.floor(f), u = f - i;
      if (i < 0 || i + 1 >= n) continue;
      const mix = (arr) => arr[i] * (1 - u) + arr[i + 1] * u;
      pk = mix(wave.peak); lo = mix(wave.low); mi = mix(wave.mid); hi = mix(wave.high);
    } else {
      const a = Math.floor((t0 + (x / w) * (t1 - t0)) * ps), b = Math.max(a + 1, Math.floor((t0 + ((x + 1) / w) * (t1 - t0)) * ps));
      if (b <= 0 || a >= n) continue;
      let c = 0;
      for (let i = Math.max(0, a); i < Math.min(n, b); i++) {
        pk = Math.max(pk, wave.peak[i]); lo += wave.low[i]; mi += wave.mid[i]; hi += wave.high[i]; c++;
      }
      if (!c) continue;
    }
    const m = Math.max(lo, mi, hi) || 1;
    const r = Math.round((lo / m) * 255), g = Math.round((mi / m) * 235), bl = Math.round((hi / m) * 255);
    const amp = Math.min(1, (pk / 255) * gain) * (h * 0.48);
    ctx.fillStyle = `rgb(${Math.max(r, 30)},${Math.max(g, 30)},${Math.max(bl, 40)})`;
    ctx.fillRect(x, mid - amp, 1, amp * 2 || 1);
  }
}

function drawGridLines(canvas, t0, t1, bpm, bar1, opts = {}) {
  const { ctx, w, h } = fit(canvas);
  const per = 60 / bpm, px = (t) => ((t - t0) / (t1 - t0)) * w;
  const showBeats = (t1 - t0) / per < 160;
  const k0 = Math.floor((t0 - bar1) / per) - 1, k1 = Math.ceil((t1 - bar1) / per) + 1;
  for (let k = k0; k <= k1; k++) {
    const t = bar1 + k * per, x = px(t);
    const down = ((k % 4) + 4) % 4 === 0;
    if (!down && !showBeats) continue;
    if (!down && (t1 - t0) / per > 64) continue;
    ctx.fillStyle = down ? "rgba(255,48,48,.9)" : "rgba(31,163,201,.6)";
    ctx.fillRect(Math.round(x), 0, down ? 2 : 1, h);
    if (down && opts.labels && (t1 - t0) / per <= 72 && x > -20) {
      ctx.fillStyle = "#e8e8ea"; ctx.font = "10px JetBrains Mono, Menlo, monospace";
      ctx.fillText(String(k / 4 + 1), x + 4, 11);
    }
  }
}

// layered canvases: a wave canvas and a grid canvas share one wrapper
function layer(wrap, name) {
  let c = wrap.querySelector(`canvas[data-l="${name}"]`);
  if (!c) { c = document.createElement("canvas"); c.dataset.l = name; wrap.insertBefore(c, wrap.querySelector(".playhead, .viewbox")); }
  return c;
}

// ------------------------------------------------------------ home
async function showHome() {
  setScreen("home");
  $("#topInfo").textContent = "";
  $("#steps").innerHTML = "";
  try {
    S.status = await api("GET", "/api/status");
    const e = S.status;
    $("#engineStatus").innerHTML = [
      ["Rubber Band", e.rubberband, "pitch-locked warping", "brew install rubberband (varispeed fallback)"],
      ["Demucs", e.demucs, "4-stem split", "not installed: one lane only"],
      ["Audio out", e.player.available, "plays through the Mac", "browser playback"],
    ].map(([n, ok, yes, no]) => `<span class="${ok ? "ok" : "no"}">${ok ? "✓" : "–"} ${n}: ${ok ? yes : no}</span>`).join("");
  } catch (e) { console.warn(e); }
  const list = await api("GET", "/api/projects");
  $("#projectList").innerHTML = list.length ? "" : `<span class="dim">Nothing yet. Drop a track above.</span>`;
  for (const p of list) {
    const b = document.createElement("button");
    b.innerHTML = `<b>${esc(p.name)}</b><span class="dim">${p.stage === "ready" ? "ready" : "set the grid"} · ${new Date((p.updated || 0) * 1000).toLocaleString()}</span>`;
    b.onclick = () => openProject(p.id);
    $("#projectList").appendChild(b);
  }
}

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

async function upload(file) {
  const fd = new FormData(); fd.append("file", file);
  const r = await api("POST", "/api/projects", fd);
  await runJob(r.job, `Analyzing ${file.name}`);
  await openProject(r.id);
}

$("#fileInput").addEventListener("change", (e) => e.target.files[0] && upload(e.target.files[0]).catch(alertErr));
const drop = $("#drop");
["dragenter", "dragover"].forEach((ev) => document.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => document.addEventListener(ev, (e) => { e.preventDefault(); if (ev === "drop" || e.target === drop) drop.classList.remove("over"); }));
document.addEventListener("drop", (e) => { const f = e.dataTransfer.files[0]; if (f && S.screen === "home") upload(f).catch(alertErr); });
$("#homeLink").onclick = (e) => { e.preventDefault(); P.stop(true); showHome(); };
const alertErr = (e) => alert(`Razormatic: ${e.message || e}`);

async function openProject(id) {
  S.project = await api("GET", `/api/projects/${id}`);
  S.status = S.status || (await api("GET", "/api/status"));
  if (S.project.stage === "ready") return showMain();
  return showGrid();
}

function setScreen(name) {
  S.screen = name;
  ["home", "grid", "main"].forEach((n) => $(`#${n}`).classList.toggle("hidden", n !== name));
}

function steps(now) {
  const names = ["Load", "Analyze", "Set grid", "Warp & split", "Rework"];
  $("#steps").innerHTML = names.map((n, i) => `<span class="${i < now ? "done" : i === now ? "now" : ""}">${i + 1} ${n}</span>`).join("");
}

// ------------------------------------------------------------ grid screen
async function showGrid() {
  setScreen("grid"); steps(2);
  const p = S.project, a = p.analysis, g = p.grid;
  $("#topInfo").textContent = p.name;
  S.waves.source = await api("GET", `/api/projects/${p.id}/file/wave_source.json`);
  $("#gName").textContent = p.name;
  const mins = Math.floor(a.duration / 60), secs = Math.round(a.duration % 60);
  $("#gMeta").textContent = `${mins}:${String(secs).padStart(2, "0")} · beats via ${a.beat_engine}`;
  const kc = a.keys[0] ? Math.round(a.keys[0].confidence * 100) : 0;
  $("#gChecks").innerHTML = [
    ["Read file", "done"], [`Beats (${a.beats.length})`, "done"], ["Downbeats & bar 1", "check →", true],
    ["Key", a.keys.length ? `${kc}% sure` : "—", kc < 60], ["Fixed grid fit", `${a.bpm_detected.toFixed(2)}`],
  ].map(([t, v, w]) => `<div><i class="${w ? "w" : ""}"></i>${t}<em>${v}</em></div>`).join("");
  const dn = $("#gDriftNote");
  if (a.drift_max > 0.25) {
    dn.classList.remove("hidden");
    dn.innerHTML = `<b>Tempo drifts ±${a.drift_max.toFixed(1)} BPM.</b> ${a.drift_max > 0.6 ? "Sounds like a live drummer or tape. " : ""}A fixed grid will straighten it so new drums sit tight.`;
  } else dn.classList.add("hidden");
  $("#gBpmDet").textContent = `detected ${a.bpm_detected.toFixed(3)} · rounded to the grid`;
  renderKeys(); renderMode(); fillBpm();
  S.grid.view0 = Math.max(0, g.bar1 - (60 / g.bpm) * 2);
  await P.load("source");
  drawGrid();
}

function fillBpm() { $("#gBpm").value = Number(S.project.grid.bpm).toFixed(2); }

let saveT = null;
function setGrid(patch) {
  Object.assign(S.project.grid, patch);
  fillBpm(); drawGrid(); renderKeys(); renderMode();
  clearTimeout(saveT);
  saveT = setTimeout(() => api("PATCH", `/api/projects/${S.project.id}/grid`, S.project.grid).catch(alertErr), 250);
}

function renderKeys() {
  const g = S.project.grid, keys = S.project.analysis.keys;
  $("#gKeys").innerHTML = keys.map((k, i) => `<button data-k="${k.camelot}" class="${g.key === k.camelot ? "on" : ""}"><b class="mono">${k.camelot}</b><span>${esc(k.name)}</span><span class="bar"><i style="width:${Math.round(k.confidence * 100)}%"></i></span><span class="mono">${Math.round(k.confidence * 100)}%</span></button>`).join("") || `<span class="dim">No key found</span>`;
  $$("#gKeys button").forEach((b) => (b.onclick = () => setGrid({ key: b.dataset.k })));
}
function renderMode() { $$(".opt").forEach((b) => b.classList.toggle("on", b.dataset.mode === S.project.grid.mode)); }
$$(".opt").forEach((b) => (b.onclick = () => setGrid({ mode: b.dataset.mode })));

function drawGrid() {
  if (S.screen !== "grid") return;
  const g = S.project.grid, a = S.project.analysis, per = 60 / g.bpm;
  const span = S.grid.zoomBars * 4 * per;
  const t0 = S.grid.view0, t1 = t0 + span;
  const wrap = $("#gWrap");
  drawWave(layer(wrap, "w"), S.waves.source, t0, t1);
  drawGridLines(layer(wrap, "g"), t0, t1, g.bpm, g.bar1, { labels: true });
  const ov = $("#gOvWrap");
  drawWave(layer(ov, "w"), S.waves.source, 0, a.duration, { bg: "#0b0b0c" });
  const oc = layer(ov, "v"), { ctx, w, h } = fit(oc);
  ctx.strokeStyle = "#ff7a2e"; ctx.lineWidth = 1.5;
  ctx.strokeRect((t0 / a.duration) * w, 1, (span / a.duration) * w, h - 2);
  $("#gBar1").textContent = `bar 1 at ${g.bar1.toFixed(3)} s`;
  drawDrift();
}

function drawDrift() {
  const a = S.project.analysis, { ctx, w, h } = fit($("#gDrift"));
  ctx.fillStyle = "#0f1012"; ctx.fillRect(0, 0, w, h);
  const d = a.drift, m = Math.max(0.6, ...d.map(Math.abs));
  const bw = w / Math.max(1, d.length);
  d.forEach((v, i) => {
    const hh = (Math.abs(v) / m) * (h / 2 - 8);
    ctx.fillStyle = "#7d8794";
    ctx.fillRect(i * bw + 1, v >= 0 ? h / 2 - hh : h / 2, Math.max(1, bw - 2), hh);
  });
  ctx.fillStyle = "#5fd38a"; ctx.fillRect(0, h / 2 - 1, w, 2);
  ctx.fillStyle = "#9a9da4"; ctx.font = "10px JetBrains Mono, Menlo, monospace";
  ctx.fillText(`+${m.toFixed(1)} BPM`, w - 70, 12); ctx.fillText(`−${m.toFixed(1)}`, w - 40, h - 4);
  ctx.fillStyle = "#5fd38a"; ctx.fillText(`grid ${Number(S.project.grid.bpm).toFixed(2)}`, 6, h / 2 - 6);
}

function zoomGrid(bars, anchorT, anchorFrac = 0.5) {
  const per = 60 / S.project.grid.bpm;
  bars = Math.max(0.5, Math.min(64, bars));
  S.grid.zoomBars = bars;
  S.grid.view0 = Math.max(0, anchorT - anchorFrac * bars * 4 * per);
  const sel = $("#gZoom"), v = String(bars);
  if (![...sel.options].some((o) => o.value === v)) sel.value = "";
  else sel.value = v;
  drawGrid();
}
const gridCenter = () => {
  const per = 60 / S.project.grid.bpm, span = S.grid.zoomBars * 4 * per, t = P.now();
  return t >= S.grid.view0 && t <= S.grid.view0 + span ? [t, (t - S.grid.view0) / span] : [S.grid.view0 + span / 2, 0.5];
};
$("#gZoom").onchange = (e) => { if (e.target.value) { const [t, f] = gridCenter(); zoomGrid(+e.target.value, t, f); } };
$("#gWrap").addEventListener("click", (e) => {
  const r = e.currentTarget.getBoundingClientRect(), per = 60 / S.project.grid.bpm;
  const t = S.grid.view0 + ((e.clientX - r.left) / r.width) * S.grid.zoomBars * 4 * per;
  P.seek(t);
});
$("#gOvWrap").addEventListener("click", (e) => {
  const r = e.currentTarget.getBoundingClientRect(), t = ((e.clientX - r.left) / r.width) * S.project.analysis.duration;
  const per = 60 / S.project.grid.bpm;
  S.grid.view0 = Math.max(0, t - S.grid.zoomBars * 2 * per); drawGrid(); P.seek(t);
});
$("#gWrap").addEventListener("wheel", (e) => {
  e.preventDefault();
  const per = 60 / S.project.grid.bpm, span = S.grid.zoomBars * 4 * per;
  const r = e.currentTarget.getBoundingClientRect(), frac = (e.clientX - r.left) / r.width;
  if (e.ctrlKey || e.metaKey) {           // trackpad pinch (or cmd + scroll): zoom around the mouse
    zoomGrid(S.grid.zoomBars * Math.exp(e.deltaY / 120), S.grid.view0 + frac * span, frac);
    return;
  }
  const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
  S.grid.view0 = Math.max(0, Math.min(S.project.analysis.duration - span / 2, S.grid.view0 + (d / 900) * span));
  drawGrid();
}, { passive: false });
$$("[data-nudge]").forEach((b) => (b.onclick = () => {
  const g = S.project.grid, v = b.dataset.nudge, per = 60 / g.bpm;
  const d = v.endsWith("ms") ? parseFloat(v) / 1000 : parseFloat(v) * per;
  setGrid({ bar1: Math.max(0, +(g.bar1 + d).toFixed(4)) });
}));
$("#gSetBar1").onclick = () => {
  // snap to the nearest detected beat within 60 ms, else exactly the playhead
  const t = P.now(), beats = S.project.analysis.beats;
  let best = t, bd = 0.06;
  for (const b of beats) if (Math.abs(b - t) < bd) { bd = Math.abs(b - t); best = b; }
  setGrid({ bar1: +best.toFixed(4) });
};
$("#gBpm").onchange = (e) => { const v = parseFloat(e.target.value); if (v > 40 && v < 250) setGrid({ bpm: +v.toFixed(3) }); else fillBpm(); };
$("#gHalf").onclick = () => setGrid({ bpm: +(S.project.grid.bpm / 2).toFixed(3) });
$("#gDouble").onclick = () => setGrid({ bpm: +(S.project.grid.bpm * 2).toFixed(3) });
let taps = [];
$("#gTap").onclick = () => {
  const now = performance.now(); taps = taps.filter((t) => now - t < 2500); taps.push(now);
  if (taps.length >= 4) { const iv = (taps[taps.length - 1] - taps[0]) / (taps.length - 1); setGrid({ bpm: +(60000 / iv).toFixed(2) }); }
  $("#gTap").textContent = taps.length < 4 ? `Tap (${taps.length})` : "Tap tempo";
};
$("#gPlay").onclick = async () => {
  if (P.playing) { P.stop(); P.click(false); }
  else { P.click(true); await api("POST", "/api/player", { grid: [S.project.grid.bpm, S.project.grid.bar1] }).catch(() => {}); await P.play(); }
  updatePlayButtons();
};
$("#gGo").onclick = async () => {
  P.stop(true);
  clearTimeout(saveT);
  await api("PATCH", `/api/projects/${S.project.id}/grid`, S.project.grid);
  const r = await api("POST", `/api/projects/${S.project.id}/process`, { stems: $("#gStems").checked });
  try { await runJob(r.job, S.project.grid.mode === "fixed" ? "Warping & splitting stems" : "Splitting stems"); }
  catch (e) { return alertErr(e); }
  await openProject(S.project.id);
};

// ------------------------------------------------------------ main screen
const LANE_COLORS = { drums: "#ffb35c", bass: "#6fe0ff", vocals: "#ff8fc8", other: "#7cf0b0", mix: "#c9ccd2" };

// Ableton-style clip: lane colour body, name strip, dark mono waveform, quiet bar lines
function drawClipLane(canvas, wave, t0, t1, o, color, name, off) {
  const { ctx, w, h } = fit(canvas);
  const strip = 16;
  ctx.fillStyle = "#26282d"; ctx.fillRect(0, 0, w, h);               // empty arrangement
  const px = (t) => ((t - t0) / (t1 - t0)) * w;
  const x0 = Math.max(0, px(0)), x1 = Math.min(w, px(o.duration));
  if (x1 <= x0) return;
  const body = off ? "#5b5e64" : color;
  ctx.fillStyle = body; ctx.fillRect(x0, 0, x1 - x0, h);
  ctx.fillStyle = "rgba(0,0,0,.16)"; ctx.fillRect(x0, 0, x1 - x0, strip);  // name strip
  ctx.fillStyle = "rgba(0,0,0,.35)"; ctx.fillRect(x0, strip, x1 - x0, 1);
  // bar / beat lines, faint, inside the clip only
  const per = 60 / o.bpm, barLen = 4 * per, bars = (t1 - t0) / barLen;
  const k0 = Math.floor((t0 - o.bar1) / per), k1 = Math.ceil((t1 - o.bar1) / per);
  for (let k = k0; k <= k1; k++) {
    const isBar = ((k % 4) + 4) % 4 === 0;
    if (!isBar && bars > 12) continue;
    const barNo = Math.floor(k / 4);
    if (isBar && bars > 48 && barNo % 4) continue;
    if (isBar && bars > 120 && barNo % 16) continue;
    const x = Math.round(px(o.bar1 + k * per));
    if (x < x0 || x > x1) continue;
    ctx.fillStyle = isBar ? "rgba(0,0,0,.22)" : "rgba(0,0,0,.08)";
    ctx.fillRect(x, strip + 1, 1, h - strip - 1);
  }
  // waveform
  if (wave) {
    const ps = wave.per_second, n = wave.peak.length, top = strip + 3, mid = top + (h - top) / 2, half = (h - top) / 2 - 3;
    ctx.fillStyle = off ? "rgba(20,20,22,.55)" : "rgba(17,18,20,.88)";
    for (let x = Math.floor(x0); x < x1; x++) {
      const a = Math.floor((t0 + (x / w) * (t1 - t0)) * ps), b = Math.max(a + 1, Math.floor((t0 + ((x + 1) / w) * (t1 - t0)) * ps));
      let pk = 0;
      for (let i = Math.max(0, a); i < Math.min(n, b); i++) pk = Math.max(pk, wave.peak[i]);
      const amp = (pk / 255) * half;
      if (amp > 0.3) ctx.fillRect(x, mid - amp, 1, amp * 2);
    }
  }
  ctx.fillStyle = "rgba(17,18,20,.9)"; ctx.font = "600 11px Inter, -apple-system, sans-serif";
  ctx.fillText(name, Math.max(x0, 0) + 6, 12);
}

async function showMain() {
  setScreen("main"); steps(4);
  const p = S.project, o = p.out;
  $("#topInfo").textContent = `${p.name} · ${o.mode === "fixed" ? `warped with ${o.warp_engine}` : "original timing"}`;
  $("#mBpm").textContent = Number(o.bpm).toFixed(2);
  $("#mKey").textContent = o.key || "—";
  $("#mGridMode").textContent = o.mode === "fixed" ? "GRID LOCKED" : "ORIGINAL FEEL";
  S.waves.mix = await api("GET", `/api/projects/${p.id}/file/wave_mix.json`);
  const names = o.stems && o.stems.length ? o.stems : ["mix"];
  S.lanes = {};
  for (const n of names) {
    S.lanes[n] = { gain_db: 0, mute: false, solo: false };
    if (n !== "mix") S.waves[n] = await api("GET", `/api/projects/${p.id}/file/stems/wave_${n}.json`);
  }
  buildLanes(names);
  await P.load("mix");
  P.click($("#mClick").checked);
  S.main.view0 = 0;
  selectLane(names[0]);
  drawMain();
}

function buildLanes(names) {
  const box = $("#lanes"); box.innerHTML = "";
  for (const n of names) {
    const el = document.createElement("div");
    el.className = "lane"; el.dataset.lane = n;
    el.innerHTML = `<div class="head"><div class="nm"><span class="sw" style="background:${LANE_COLORS[n] || "#888"}"></span>${n === "mix" ? "Full track" : n[0].toUpperCase() + n.slice(1)}<span class="dim" style="font-weight:400;font-size:10px">${n === "mix" ? "" : "STEM"}</span></div>
      <div class="ctl"><button class="ms mute">M</button><button class="ms solo">S</button><input type="range" min="-24" max="6" step="0.5" value="0" title="gain dB"><span class="mono dim gv">0 dB</span></div></div>
      <div class="canvaswrap"></div>`;
    box.appendChild(el);
    const st = S.lanes[n];
    el.querySelector(".head").onclick = (e) => { if (e.target.closest("button,input")) return; selectLane(n); };
    el.querySelector(".mute").onclick = () => { st.mute = !st.mute; laneChanged(n); };
    el.querySelector(".solo").onclick = () => { st.solo = !st.solo; laneChanged(n); };
    el.querySelector("input").oninput = (e) => { st.gain_db = +e.target.value; laneChanged(n); };
    el.querySelector(".canvaswrap").addEventListener("click", (e) => { selectLane(n); seekMainFromEvent(e); });
  }
  const head = document.createElement("div"); head.className = "playhead"; head.id = "mHead"; box.appendChild(head);
}

function laneChanged(n) {
  const st = S.lanes[n];
  P.lane(n, st);
  const solo = Object.values(S.lanes).some((v) => v.solo);
  for (const [k, v] of Object.entries(S.lanes)) {
    const el = $(`.lane[data-lane="${k}"]`);
    el.querySelector(".mute").classList.toggle("on", v.mute);
    el.querySelector(".solo").classList.toggle("on", v.solo);
    el.querySelector(".gv").textContent = `${v.gain_db > 0 ? "+" : ""}${v.gain_db} dB`;
    el.classList.toggle("off", solo ? !v.solo : v.mute);
  }
  if (S.sel === n) selectLane(n);
  drawMain();
}

function mainSpan() {
  const o = S.project.out, per = 60 / o.bpm;
  return S.main.zoomBars ? Math.min(S.main.zoomBars * 4 * per, o.duration) : o.duration;
}

function drawMain() {
  if (S.screen !== "main") return;
  const o = S.project.out, span = mainSpan();
  S.main.view0 = Math.max(0, Math.min(S.main.view0, Math.max(0, o.duration - span)));
  const t0 = S.main.view0, t1 = t0 + span;
  const ov = $("#mOvWrap");
  drawWave(layer(ov, "w"), S.waves.mix, 0, o.duration, { bg: "#0b0b0c" });
  const vb = $("#mViewBox");
  vb.style.left = `${(t0 / o.duration) * 100}%`; vb.style.width = `${Math.min(100, (span / o.duration) * 100)}%`;
  // ruler
  const { ctx, w, h } = fit($("#mRuler"));
  ctx.fillStyle = "#17181b"; ctx.fillRect(0, 0, w, h);
  const per = 60 / o.bpm, barLen = 4 * per;
  const step = span / barLen > 64 ? 8 : span / barLen > 32 ? 4 : 1;
  ctx.fillStyle = "#a3a6ad"; ctx.font = "10px JetBrains Mono, Menlo, monospace";
  for (let b = Math.floor((t0 - o.bar1) / barLen); b <= Math.ceil((t1 - o.bar1) / barLen); b++) {
    if (b % step) continue;
    const x = ((o.bar1 + b * barLen - t0) / span) * w;
    ctx.fillRect(Math.round(x), 8, 1, h - 8); ctx.fillText(String(b + 1), x + 3, 12);
  }
  const solo = Object.values(S.lanes).some((v) => v.solo);
  for (const n of Object.keys(S.lanes)) {
    const wrap = $(`.lane[data-lane="${n}"] .canvaswrap`), st = S.lanes[n];
    const off = solo ? !st.solo : st.mute;
    const label = n === "mix" ? `${S.project.name} (warped)` : `${S.project.name} · ${n}`;
    drawClipLane(layer(wrap, "w"), S.waves[n] || S.waves.mix, t0, t1, o, LANE_COLORS[n] || "#c9ccd2", label, off);
  }
  // overview: rekordbox style plus a red phrase grid (every 4 bars, brighter every 16)
  const oc = layer(ov, "g"), og = fit(oc), barLen2 = 4 * (60 / o.bpm);
  for (let b = 0; o.bar1 + b * barLen2 < o.duration; b += 4) {
    const x = Math.round(((o.bar1 + b * barLen2) / o.duration) * og.w);
    og.ctx.fillStyle = b % 16 === 0 ? "rgba(255,48,48,.9)" : "rgba(255,48,48,.35)";
    og.ctx.fillRect(x, 0, b % 16 === 0 ? 2 : 1, og.h);
  }
}

function seekMainFromEvent(e) {
  const r = e.currentTarget.getBoundingClientRect();
  P.seek(S.main.view0 + ((e.clientX - r.left) / r.width) * mainSpan());
}
$("#mOvWrap").addEventListener("click", (e) => {
  const r = e.currentTarget.getBoundingClientRect(), t = ((e.clientX - r.left) / r.width) * S.project.out.duration;
  S.main.view0 = Math.max(0, t - mainSpan() / 2); drawMain(); P.seek(t);
});
$("#lanes").addEventListener("wheel", (e) => {
  if (e.ctrlKey || e.metaKey) {             // pinch / cmd + scroll: zoom around the mouse
    e.preventDefault();
    const o = S.project.out, per = 60 / o.bpm, span = mainSpan();
    const lane = e.target.closest(".canvaswrap");
    const r = (lane || $("#lanes")).getBoundingClientRect();
    const frac = lane ? Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) : 0.5;
    const t = S.main.view0 + frac * span;
    const bars = Math.max(1, Math.min(o.duration / (4 * per), (S.main.zoomBars || span / (4 * per)) * Math.exp(e.deltaY / 120)));
    S.main.zoomBars = bars;
    S.main.view0 = Math.max(0, t - frac * mainSpan());
    $("#mZoom").value = [...$("#mZoom").options].some((x) => +x.value === bars) ? String(bars) : "";
    drawMain();
    return;
  }
  if (Math.abs(e.deltaX) < Math.abs(e.deltaY) && !e.shiftKey) return;
  e.preventDefault();
  S.main.view0 += ((e.deltaX || e.deltaY) / 800) * mainSpan(); drawMain();
}, { passive: false });
$("#mZoom").onchange = (e) => { S.main.zoomBars = +e.target.value; drawMain(); };
$("#mClick").onchange = (e) => P.click(e.target.checked);
$("#mPlay").onclick = async () => { P.playing ? P.stop() : await P.play(); updatePlayButtons(); };
$("#mRegrid").onclick = () => { P.stop(true); showGrid(); };
$("#mRender").onclick = async () => {
  const r = await api("POST", `/api/projects/${S.project.id}/render`, { lanes: S.lanes });
  try {
    const path = await runJob(r.job, "Rendering the mix");
    const rel = path.split(`/${S.project.id}/`)[1];
    $("#dTitle").textContent = "Rendered";
    $("#dSub").textContent = "";
    $("#dBody").innerHTML = `<div><span class="k">SAVED TO</span><span class="mono">${esc(path)}</span></div><div><span class="k">DOWNLOAD</span><a href="/api/projects/${S.project.id}/file/${encodeURI(rel)}" download>${esc(rel.split("/").pop())}</a></div>`;
  } catch (e) { alertErr(e); }
};

function selectLane(n) {
  S.sel = n;
  $$(".lane").forEach((l) => l.classList.toggle("sel", l.dataset.lane === n));
  const st = S.lanes[n], o = S.project.out;
  $("#dTitle").textContent = n === "mix" ? "FULL TRACK" : `STEM · ${n.toUpperCase()}`;
  $("#dSub").textContent = "lane details";
  $("#dBody").innerHTML = `
    <div><span class="k">GAIN</span><span class="mono">${st.gain_db > 0 ? "+" : ""}${st.gain_db} dB</span></div>
    <div><span class="k">STATE</span>${st.solo ? "solo" : st.mute ? "muted" : "playing"}</div>
    <div><span class="k">GRID</span><span class="mono">${Number(o.bpm).toFixed(2)} BPM · bar 1 at ${o.bar1.toFixed(3)} s</span></div>
    <div><span class="k">WARP</span>${esc(o.warp_engine)}</div>
    <div><span class="k">FILE</span><a href="/api/projects/${S.project.id}/file/${n === "mix" ? "warped.wav" : `stems/${n}.wav`}" download>${n === "mix" ? "warped.wav" : `${n}.wav`}</a></div>
    <div class="dim" style="max-width:420px">Next up: beat-select edit mode, the sampler and extra lanes live in this panel.</div>`;
}

// ------------------------------------------------------------ playhead + keys
function updatePlayButtons() {
  $("#gPlay").textContent = P.playing ? "■ Stop" : "▶ Play with click";
  $("#mPlay").textContent = P.playing ? "❚❚" : "▶";
}
function tick() {
  const t = P.now();
  if (S.screen === "grid" && S.project) {
    const per = 60 / S.project.grid.bpm, span = S.grid.zoomBars * 4 * per;
    if (P.playing && (t > S.grid.view0 + span * 0.9 || t < S.grid.view0)) { S.grid.view0 = Math.max(0, t - span * 0.1); drawGrid(); }
    $("#gHead").style.left = `${((t - S.grid.view0) / span) * 100}%`;
    $("#gOvHead").style.left = `${(t / S.project.analysis.duration) * 100}%`;
  } else if (S.screen === "main" && S.project && S.project.out) {
    const span = mainSpan(), o = S.project.out;
    if (P.playing && S.main.zoomBars && (t > S.main.view0 + span * 0.92 || t < S.main.view0)) { S.main.view0 = Math.max(0, t - span * 0.08); drawMain(); }
    const lanesEl = $("#lanes"), head = $("#mHead");
    if (head) {
      const laneW = lanesEl.clientWidth - 200;
      head.style.left = `${200 + ((t - S.main.view0) / span) * laneW}px`;
      head.style.height = `${lanesEl.scrollHeight}px`;
    }
    $("#mOvHead").style.left = `${(t / o.duration) * 100}%`;
    const per = 60 / o.bpm, beat = Math.floor((t - o.bar1) / per);
    $("#mPos").textContent = `${Math.floor(beat / 4) + 1}.${((beat % 4) + 4) % 4 + 1}`;
  }
  if (P.fallback && P.playing && $("#fallbackAudio").paused) { P.playing = false; updatePlayButtons(); }
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);

document.addEventListener("keydown", async (e) => {
  if (e.target.matches("input[type=number], input[type=text]")) return;
  if (e.code === "Space" && S.screen !== "home") {
    e.preventDefault();
    if (S.screen === "grid") $("#gPlay").click();
    else $("#mPlay").click();
  }
});
window.addEventListener("resize", () => { if (S.screen === "grid") drawGrid(); if (S.screen === "main") drawMain(); });

showHome().catch(alertErr);
