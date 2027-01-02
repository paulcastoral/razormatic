// Razormatic front end. Python does the audio; this draws and sends commands.
"use strict";
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];

// play / stop requests go one after another: a stop that overtook its play would leave sound running
const Q = { last: Promise.resolve(), run(fn) { const r = this.last.then(fn); this.last = r.catch(() => {}); return r; } };
const isSound = (url) => /\/(player|player\/preview|audition|warp-preview)$/.test(url);
const api = (method, url, body) => (method === "POST" && isSound(url) ? Q.run(() => send(method, url, body)) : send(method, url, body));
const send = async (method, url, body) => {
  const opt = { method, headers: {} };
  if (body instanceof FormData) opt.body = body;
  else if (body !== undefined) { opt.body = JSON.stringify(body); opt.headers["Content-Type"] = "application/json"; }
  const r = await fetch(url, opt);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};

// One thing sounds at a time. Whatever starts calls Sound.only("its name"), which stops the rest;
// the space bar calls Sound.stop(), which stops everything, wherever it was started.
const Sound = {
  shot: null,                                 // a pad, tray sample or step row: { until, audio? }
  shotOn() { const x = this.shot; return !!x && (x.audio ? !x.audio.paused && !x.audio.ended : performance.now() < x.until); },
  on() { return P.playing || SPlay.playing || !!AU.it || WP.playing || this.shotOn(); },
  only(who) {
    if (who !== "song" && P.playing) { P.stop(); if (S.screen === "grid") P.click(false); updatePlayButtons(); }
    if (who !== "sample" && SPlay.playing) SPlay.stop();
    if (who !== "audition" && AU.it) stopAudition();
    if (who !== "warp" && WP.playing) stopWarpPreview();
    if (this.shotOn()) { if (this.shot.audio) this.shot.audio.pause(); else api("POST", "/api/player/preview", { stop: true }).catch(() => {}); }
    this.shot = null;
  },
  stop() { this.only(null); },
  // play something once: what the engine should play, or a URL when the browser plays
  async once(body, url) {
    this.only("shot");
    const me = (this.shot = { until: Infinity });
    if (!SPlay.engine()) { me.audio = new Audio(url); return me.audio.play().catch(() => {}); }
    try {
      const st = await api("POST", "/api/player/preview", { project: S.project.id, loop: false, ...body });
      me.until = performance.now() + (st.preview ? st.preview.len * 1000 : 0);
    } catch (e) { me.until = 0; throw e; }
  },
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
    this.loopR = null; S.looping = false; S.loopAll = null;
    const lb = $("#mLoop"); if (lb) { lb.classList.remove("looping"); lb.textContent = "⟳ Loop"; }
    this.which = which;
    this.fallback = !(S.status && S.status.player && S.status.player.available);
    if (this.fallback) {
      const a = $("#fallbackAudio");
      a.src = which === "source" ? `/api/projects/${S.project.id}/file/${sourceFile()}` : `/api/projects/${S.project.id}/${which === "rebuild" ? "rebuild" : "arranged"}.wav?v=${Date.now()}`;
      this.pos = 0;
      return;
    }
    const st = await api("POST", "/api/player/load", { project: S.project.id, which });
    this.dur = st.duration; this.pos = st.pos;
    if (which === "rebuild") return rbSettings();
    for (const [n, v] of Object.entries(S.lanes)) api("POST", "/api/player", { lane: n, settings: v });
  },
  loopR: null,
  now() {
    if (this.fallback) return $("#fallbackAudio").currentTime;
    let t = this.playing ? this.p0 + (performance.now() - this.t0) / 1000 : this.pos;
    const L = this.loopR;
    if (this.playing && L && this.p0 < L[1] && t >= L[1]) t = L[0] + ((t - L[0]) % (L[1] - L[0]));
    return t;
  },
  setLoop(r, lane) {
    const was = this.loopR;
    this.loopR = r ? [r[0], r[1]] : null;
    this.loopWas = !!was;
    if (this.fallback && r && was && this.playing) {
      // keep the same place in the loop when it moves or shrinks
      const au = $("#fallbackAudio"), t = au.currentTime, len = r[1] - r[0];
      if (t < r[0] || t >= r[1]) au.currentTime = r[0] + (((t - was[0]) % len) + len) % len;
    }
    if (!this.fallback) api("POST", "/api/player", { loop: this.loopR, audition: r ? lane || null : null }).then((st) => { if (this.playing) { this.p0 = st.pos; this.t0 = performance.now(); } }).catch(() => {});
  },
  async play() {
    Sound.only("song");
    if (this.fallback) { $("#fallbackAudio").currentTime = this.pos; await $("#fallbackAudio").play(); this.playing = true; return; }
    this.playing = true; this.p0 = this.pos; this.t0 = performance.now();      // from now: a quick second press stops it
    const st = await api("POST", "/api/player", { pos: this.pos, playing: true }).catch((e) => { this.playing = false; throw e; });
    if (!this.playing) return;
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
  // a dragged slider sends a stream of these: one request at a time, always with the latest value
  laneNext: new Map(), laneBusy: false,
  lane(name, settings) {
    if (this.fallback) return;
    this.laneNext.set(name, { ...this.laneNext.get(name), ...settings });
    if (this.laneBusy) return;
    this.laneBusy = true;
    (async () => {
      while (this.laneNext.size) {
        const [n, s] = this.laneNext.entries().next().value;
        this.laneNext.delete(n);
        await api("POST", "/api/player", { lane: n, settings: s }).catch(() => {});
      }
      this.laneBusy = false;
    })();
  },
  click(on) { if (!this.fallback) api("POST", "/api/player", { click: on }); },
  async sync() {
    if (this.fallback || !this.playing) return;
    const st = await api("GET", "/api/player");
    if (!this.playing) return;                    // stopped while this was on its way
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
// song time -> time in the warped track, through the edit-mode arrangement
// (silent stretches, and pieces only some lanes play in — a drums-only DJ intro — give -1)
const plays = (only, lane) => !only || !only.length || !lane || only.some((x) => lane === x || lane.startsWith(`${x}.`));
function arrMap(t, lane) {
  const segs = S.project && S.project.out && S.project.out.arrangement;
  if (!segs || !segs.length) return t;
  let acc = 0;
  for (const [src, len, only] of segs) {
    if (t < acc + len) return src < -1e5 || !plays(only, lane) ? -1 : src + (t - acc);
    acc += len;
  }
  return -1;
}
function arrSeams() {   // where the edits join, in song time
  const segs = (S.project && S.project.out && S.project.out.arrangement) || [];
  const out = []; let acc = 0;
  segs.forEach(([, len], i) => { if (i) out.push(acc); acc += len; });
  return out;
}
function drawWave(canvas, wave, t0, t1, opts = {}) {
  const { ctx, w, h } = fit(canvas);
  ctx.fillStyle = opts.bg || "#000"; ctx.fillRect(0, 0, w, h);
  if (!wave) return;
  const M = opts.map || ((t) => t);
  const ps = wave.per_second, n = wave.peak.length, mid = h / 2;
  const gain = opts.gain ?? 1;
  const bucketsPerPx = ((t1 - t0) * ps) / w;
  for (let x = 0; x < w; x++) {
    let pk = 0, lo = 0, mi = 0, hi = 0;
    if (bucketsPerPx < 1) {
      // zoomed in past the data: blend the two nearest buckets so it stays smooth
      const f = M(t0 + ((x + 0.5) / w) * (t1 - t0)) * ps - 0.5;
      const i = Math.floor(f), u = f - i;
      if (i < 0 || i + 1 >= n) continue;
      const mix = (arr) => arr[i] * (1 - u) + arr[i + 1] * u;
      pk = mix(wave.peak); lo = mix(wave.low); mi = mix(wave.mid); hi = mix(wave.high);
    } else {
      const ta = M(t0 + (x / w) * (t1 - t0));
      if (ta < 0) continue;
      const a = Math.floor(ta * ps), b = Math.max(a + 1, Math.floor((ta + (t1 - t0) / w) * ps));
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

// the Sampler's waveform, colored by sound: each column's balance of lows / mids / highs,
// measured against this sample's own average (so a vocal shows its warm vowels and bright "s"
// sounds as different colors, not just one green), mapped warm orange -> green -> violet
function drawSpectral(canvas, wave, t0, t1, opts = {}) {
  const { ctx, w, h } = fit(canvas);
  ctx.fillStyle = opts.bg || "#07090d"; ctx.fillRect(0, 0, w, h);
  if (!wave) return;
  const M = opts.map || ((t) => t), ps = wave.per_second, n = wave.peak.length, mid = h / 2;
  const cols = [];
  let avg = [0, 0, 0], cnt = 0, top = 1;
  for (let x = 0; x < w; x++) {
    const ta = M(t0 + (x / w) * (t1 - t0)), tb = M(t0 + ((x + 1) / w) * (t1 - t0));
    const most = Math.ceil(((t1 - t0) / w) * ps) + 1;              // across an edit join, tb is somewhere else in the song
    let a = Math.floor(ta * ps), b = Math.min(a + most, Math.max(a + 1, Math.ceil(tb * ps)));
    a = Math.max(0, a); b = Math.min(n, b);
    if (ta < 0 || a >= n || b <= a) { cols.push(null); continue; }
    let pk = 0, lo = 0, mi = 0, hi = 0;
    for (let i = a; i < b; i++) { pk = Math.max(pk, wave.peak[i]); lo += wave.low[i]; mi += wave.mid[i]; hi += wave.high[i]; }
    cols.push([pk, lo, mi, hi]);
    if (pk > 8) { avg[0] += lo; avg[1] += mi; avg[2] += hi; cnt++; }
    top = Math.max(top, pk);
  }
  avg = avg.map((v) => (cnt ? v / cnt : 1) || 1);
  const gain = (opts.gain ?? 1) * Math.min(4, 230 / top);        // fill the height, like the mockup
  for (let x = 0; x < w; x++) {
    const c = cols[x];
    if (!c) continue;
    const [pk, lo, mi, hi] = c;
    const l = lo / avg[0], m = mi / avg[1], hh = hi / avg[2], sum = l + m + hh || 1;
    const pos = (m * 0.5 + hh * 1.0) / sum;                       // 0 = all lows, 1 = all highs
    const hue = 22 + pos * 250;                                    // orange -> green -> blue/violet
    const amp = Math.min(1, (pk / 255) * gain) * (h * 0.46);
    if (amp < 0.5) continue;
    const g = ctx.createLinearGradient(0, mid - amp, 0, mid + amp);
    g.addColorStop(0, `hsla(${hue},90%,58%,0.85)`);
    g.addColorStop(0.5, `hsla(${hue},100%,84%,1)`);
    g.addColorStop(1, `hsla(${hue},90%,58%,0.85)`);
    ctx.fillStyle = g;
    ctx.fillRect(x, mid - amp, 1, amp * 2);
  }
  // the bright center line the mockup has
  ctx.fillStyle = "rgba(255,255,255,0.10)"; ctx.fillRect(0, Math.round(mid) - 1, w, 2);
}

function drawGridLines(canvas, t0, t1, bpm, bar1, opts = {}) {
  const { ctx, w, h } = fit(canvas);
  const per = 60 / bpm, px = (t) => ((t - t0) / (t1 - t0)) * w;
  const showBeats = (t1 - t0) / per < 160;
  const barPx = (4 * per / (t1 - t0)) * w, every = barPx >= 34 ? 0.25 : [1, 2, 4, 8, 16, 32].find((n) => barPx * n >= 34) || 32;
  const k0 = Math.floor((t0 - bar1) / per) - 1, k1 = Math.ceil((t1 - bar1) / per) + 1;
  for (let k = k0; k <= k1; k++) {
    const t = bar1 + k * per, x = px(t);
    const down = ((k % 4) + 4) % 4 === 0;
    if (!down && !showBeats) continue;
    if (!down && (t1 - t0) / per > 64) continue;
    // zoomed out: a line every 4, 8 or 16 bars, so the waveform isn't behind a red fence
    if (k % (4 * every)) continue;
    ctx.fillStyle = down ? (opts.soft ? "rgba(255,72,72,.4)" : "rgba(255,48,48,.9)") : opts.soft ? "rgba(31,163,201,.3)" : "rgba(31,163,201,.6)";
    ctx.fillRect(Math.round(x), 0, down && !opts.soft ? 2 : 1, h);
    if (down && opts.labels && x > -20 && k !== 0) {
      ctx.fillStyle = "#e8e8ea"; ctx.font = "10px JetBrains Mono, Menlo, monospace";
      ctx.fillText(`${k / 4 + 1}.1`, x + 4, 11);
    }
  }
  if (opts.bar1Flag) {
    const x = Math.round(px(bar1));
    if (x > -40 && x < w + 40) {
      ctx.fillStyle = "#ff3030"; ctx.fillRect(x - 1, 0, 3, h);
      ctx.beginPath(); ctx.roundRect ? ctx.roundRect(x - 1, 0, 40, 18, [0, 4, 4, 0]) : ctx.rect(x - 1, 0, 40, 18); ctx.fill();
      ctx.beginPath(); ctx.roundRect ? ctx.roundRect(x - 1, h - 18, 40, 18, [0, 4, 4, 0]) : ctx.rect(x - 1, h - 18, 40, 18); ctx.fill();
      ctx.fillStyle = "#fff"; ctx.font = "700 11px JetBrains Mono, Menlo, monospace";
      ctx.fillText("1.1", x + 5, 13); ctx.fillText("⇠⇢", x + 5, h - 5);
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
      ["Stem Fission", e.stem_fission, "4-stem split (Meta)", e.demucs ? "not installed (Demucs fallback)" : "not installed: one lane only"],
      ["Demucs", e.demucs, "6-stem & fallback", "not installed"],
      ["Split deeper", e.deeper, "kick / snare / hats, lead / backing vocals", "audio-separator not installed"],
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
document.addEventListener("drop", (e) => {        // files dropped anywhere else on the main screen: into the sampler
  if (S.screen !== "main" || !e.dataTransfer.files.length) return;
  importFiles(e.dataTransfer.files).then((got) => got.length && openSampler(got[0].id)).catch(alertErr);
});
$("#homeLink").onclick = (e) => { e.preventDefault(); P.stop(true); showHome(); };
const alertErr = (e) => alert(`Razormatic: ${e.message || e}`);

async function openProject(id) {
  const p = await api("GET", `/api/projects/${id}`);
  if (!S.project || S.project.id !== id) {        // another song: nothing selected in the last one applies
    SE.n = null; SE.list = [];
    SM.sid = null; SM.data = null; SM.params = {}; SM.ctxView = null; SM.ctxPick = null; if (SM.saveNow) SM.saveNow().catch(() => {});
    if (S.edit) setEditMode(false);
    S.clipPeaks = {}; setClipSel([]);
  }
  S.range = null; S.ranges = []; S.warpPlan = null; planKey = "";
  S.loaded = null; HV.items = null; HV.kept = new Set(); HV.hover = null; SM.view = null;
  if (HV.prev) endPreview(true);
  S.project = p;
  if (p.schema_version === 2 && !p.source) {      // standalone v2 Remix project: open straight to Remix tab
    S.status = S.status || (await api("GET", "/api/status"));
    return openRemix();
  }
  if (!p.analysis) {                              // the analysis never finished (closed, or failed): run it again
    const { job } = await api("POST", `/api/projects/${id}/analyze`);
    await runJob(job, `Analyzing ${p.name}`);
    S.project = await api("GET", `/api/projects/${id}`);
  }
  S.status = S.status || (await api("GET", "/api/status"));
  try {
    const saved = await api("GET", `/api/projects/${id}/harvest`);
    if (saved && Array.isArray(saved.hits)) {
      HV.items = saved;
      const n = hvAll().length;
      const msg = $("#sKitMsg");
      if (msg && n) msg.textContent = `Loaded saved scan: ${saved.hits.length} hits, ${saved.loops.length} loops, ${saved.riffs.length} riffs & notes, ${saved.vocals.length} vocal phrases`;
    }
  } catch (e) { /* no saved harvest yet */ }
  if (S.project.stage === "ready") return showMain();
  return showGrid();
}

function setScreen(name) {
  if (name === "stems") name = "grid";
  if (name !== "grid" && WP.playing) stopWarpPreview();       // or it keeps looping under the next tab
  if (name !== "samp" && SM.open) { SM.open = false; SPlay.stop(); stopAudition(true); }
  if (name !== "flip" && typeof flipStop === "function") flipStop();
  S.screen = name;
  ["home", "grid", "main", "samp", "flip", "djs", "rebuild", "remix"].forEach((n) => {
    const el = $(`#${n}`);
    if (el) el.classList.toggle("hidden", n !== name);
  });
  const ready = !!(S.project && S.project.out && S.project.stage === "ready");
  $("#tabs").classList.toggle("hidden", name === "home");
  $$("#tabs button").forEach((b) => {
    b.classList.toggle("on", b.dataset.tab === name);
    b.disabled = b.dataset.tab !== "grid" && b.dataset.tab !== "remix" && !ready;
  });
  $("#steps").classList.toggle("hidden", ready || name === "home");
}
// tabs: Grid · Arrange · Sampler · Flip · DJS · Rebuild · Remix (keys 1–7)
async function showTab(tab) {
  if (tab === "stems") tab = "grid";
  if (!S.project || tab === S.screen) return;
  if (tab === "grid") { P.stop(true); SPlay.stop(); return showGrid(); }
  if (tab === "remix") return openRemix();
  if (S.project.stage !== "ready") return;
  if (tab === "main") return showMain();
  if (tab === "samp") return openSampler();
  if (tab === "flip") return openFlip();
  if (tab === "djs") return openDjs();
  if (tab === "rebuild") return openRebuild();
}
$$("#tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab).catch(alertErr)));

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
  $("#gMeta").textContent = `${fmtTime(a.duration)} · beats via ${a.beat_engine}`;
  const engSel = $("#gBeatEngine");
  if (engSel) {
    api("GET", "/api/settings").then((st) => {
      if (st && st.beat_engine) engSel.value = st.beat_engine;
    }).catch(() => {});
    engSel.onchange = () => {
      api("PATCH", "/api/settings", { beat_engine: engSel.value }).catch(alertErr);
    };
  }
  const reBtn = $("#gReanalyze");
  if (reBtn) {
    reBtn.onclick = async () => {
      const eng = engSel ? engSel.value : undefined;
      try {
        reBtn.disabled = true;
        if (eng) await api("PATCH", "/api/settings", { beat_engine: eng });
        const { job } = await api("POST", `/api/projects/${p.id}/analyze`, eng ? { engine: eng } : {});
        await runJob(job, `Re-analyzing ${p.name}`);
        S.project = await api("GET", `/api/projects/${p.id}`);
        await showGrid();
      } catch (e) {
        alertErr(e);
      } finally {
        reBtn.disabled = false;
      }
    };
  }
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
  $("#gBpmDet").textContent = `detected ${a.bpm_detected.toFixed(3)}`;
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
  const { id, grid } = S.project;
  saveT = setTimeout(() => api("PATCH", `/api/projects/${id}/grid`, grid).catch(alertErr), 250);
}

function renderKeys() {
  const g = S.project.grid, keys = S.project.analysis.keys;
  $("#gKeys").innerHTML = keys.map((k, i) => `<button data-k="${k.camelot}" class="${g.key === k.camelot ? "on" : ""}"><b class="mono">${k.camelot}</b><span>${esc(k.name)}</span><span class="bar"><i style="width:${Math.round(k.confidence * 100)}%"></i></span><span class="mono">${Math.round(k.confidence * 100)}%</span></button>`).join("") || `<span class="dim">No key found</span>`;
  $$("#gKeys button").forEach((b) => (b.onclick = () => setGrid({ key: b.dataset.k })));
}
function renderMode() {
  $$(".opt").forEach((b) => b.classList.toggle("on", b.dataset.mode === S.project.grid.mode));
  $$("#gWarp button").forEach((b) => b.classList.toggle("on", b.dataset.warp === (S.project.grid.warp || "auto")));
  $("#gWarp").classList.toggle("off", S.project.grid.mode !== "fixed");
  $$("#gStems button").forEach((b) => b.classList.toggle("on", b.dataset.stems === (S.project.grid.stems || "fast")));
  $("#gWarpPrevRow").classList.toggle("off", S.project.grid.mode !== "fixed");
  warpWhat();
  fetchWarpPlan();
  $("#gGo").textContent = `${S.project.grid.mode === "fixed" ? "WARP" : "SET UP"}${(S.project.grid.stems || "fast") === "none" ? "" : " & SPLIT STEMS"} →`;
}
$$("#gStems button").forEach((b) => (b.onclick = () => setGrid({ stems: b.dataset.stems })));

// ---- warp preview: the speed line on the drift chart, and 8 warped bars to listen to
let planT = null, planKey = "";
function fetchWarpPlan() {
  const g = S.project.grid, key = `${S.project.id}|${g.warp || "auto"}|${g.bpm}|${g.bar1}`;
  if (key === planKey) return;
  clearTimeout(planT);
  planT = setTimeout(async () => {
    try {
      const p = await api("GET", `/api/projects/${S.project.id}/warp-plan?style=${g.warp || "auto"}&bpm=${g.bpm}&bar1=${g.bar1}`);
      planKey = key; S.warpPlan = p;
      const chosen = g.warp || "auto";
      const nm = (st) => (st === "straight" ? "one speed" : st);
      $("#gWarpInfo").textContent = `${chosen === "auto" ? `auto → ${nm(p.style)}` : nm(p.style)} · ${p.markers} marker${p.markers === 1 ? "" : "s"} · biggest speed change ${p.wobble.toFixed(2)}%`;
      drawDrift();
      if (WP.playing) startWarpPreview();          // switching style while it plays: hear the new one
    } catch (e) { console.warn(e); }
  }, 200);
}
const WP = { playing: false, audio: null, at: 0 };
async function startWarpPreview() {
  const g = S.project.grid;
  Sound.only("warp");
  if (!WP.playing) { WP.at = P.now(); P.stop(true); updatePlayButtons(); }
  const body = { style: g.warp || "auto", bpm: g.bpm, bar1: g.bar1, at: WP.at, bars: 8 };
  WP.playing = true; $("#gWarpPrev").textContent = "■ Stop preview";
  try {
    if (P.fallback) {                              // no audio device: play it in the browser
      const r = await fetch(`/api/projects/${S.project.id}/warp-preview`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ...body, wav: true }) });
      if (!r.ok) throw new Error((await r.json()).detail || "Preview failed");
      if (WP.audio) WP.audio.pause();
      WP.audio = new Audio(URL.createObjectURL(await r.blob())); WP.audio.loop = true; WP.audio.play();
    } else await api("POST", `/api/projects/${S.project.id}/warp-preview`, body);
  } catch (e) { stopWarpPreview(); alertErr(e); }
}
function stopWarpPreview() {
  if (WP.playing && !P.fallback) api("POST", `/api/projects/${S.project.id}/warp-preview`, { stop: true }).catch(() => {});
  if (WP.audio) { WP.audio.pause(); WP.audio = null; }
  WP.playing = false; $("#gWarpPrev").textContent = "▶ Preview 8 bars";
}
$("#gWarpPrev").onclick = () => (WP.playing ? stopWarpPreview() : startWarpPreview());
$$("#gWarp button").forEach((b) => (b.onclick = () => { setGrid({ warp: b.dataset.warp }); renderMode(); }));
// a line under the warp buttons: what the chosen style does, and a warning when it won't fix this song's drift
const WARP_WHAT = {
  auto: "Picks for you: One speed if the tempo is steady, Smooth if it drifts.",
  straight: "One speed for the whole track: bar 1 and the overall tempo line up, but any drift stays in.",
  smooth: "A marker on every bar that follows the drummer: bar lines land on the grid, the feel inside each bar stays.",
  tight: "A marker on every beat: dead on the grid, but it can sound robotic or wobble where the playing was loose.",
};
function warpWhat() {
  const el = $("#gWarpWhat"), w = S.project.grid.warp || "auto", d = (S.project.analysis && S.project.analysis.drift_max) || 0;
  const warn = w === "straight" && d > 0.6;
  el.textContent = warn ? `This song drifts ±${d.toFixed(1)} BPM, and One speed won't fix that. Try Smooth.` : WARP_WHAT[w] || "";
  el.classList.toggle("warn", warn);
  el.classList.toggle("off", S.project.grid.mode !== "fixed");
}
$$(".opt").forEach((b) => (b.onclick = () => setGrid({ mode: b.dataset.mode })));

function drawGrid() {
  if (S.screen !== "grid") return;
  const g = S.project.grid, a = S.project.analysis, per = 60 / g.bpm;
  const span = S.grid.zoomBars * 4 * per;
  const t0 = S.grid.view0, t1 = t0 + span;
  const wrap = $("#gWrap");
  drawWave(layer(wrap, "w"), S.waves.source, t0, t1);
  drawGridLines(layer(wrap, "g"), t0, t1, g.bpm, g.bar1, { labels: true, bar1Flag: true });
  const ov = $("#gOvWrap");
  drawWave(layer(ov, "w"), S.waves.source, 0, a.duration, { bg: "#0b0b0c" });
  const oc = layer(ov, "v"), { ctx, w, h } = fit(oc);
  ctx.strokeStyle = "#ff7a2e"; ctx.lineWidth = 1.5;
  ctx.strokeRect((t0 / a.duration) * w, 1, (span / a.duration) * w, h - 2);
  $("#gBar1").textContent = `1.1 at ${g.bar1.toFixed(3)} s`;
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
  // what the chosen warp style follows: the original tempo between its markers
  const plan = S.warpPlan;
  if (plan && plan.tempo.length) {
    const y = (v) => Math.max(2, Math.min(h - 2, h / 2 - ((v - plan.bpm_detected) / m) * (h / 2 - 8)));
    ctx.strokeStyle = "#ff9a3c"; ctx.lineWidth = 2; ctx.beginPath();
    plan.tempo.forEach(([s0, s1, v], i) => {
      const x0 = (s0 / a.duration) * w, x1 = (s1 / a.duration) * w;
      if (i === 0) ctx.moveTo(x0, y(v)); else ctx.lineTo(x0, y(v));
      ctx.lineTo(x1, y(v));
    });
    ctx.stroke();
  }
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
// nearest attack: a detected beat within 40 ms, else the sharpest rise in the waveform nearby
function snapTransient(t, alt) {
  if (alt) return t;
  const beats = S.project.analysis.beats;
  let best = null, bd = 0.04;
  for (const b of beats) { const d = Math.abs(b - t); if (d < bd) { bd = d; best = b; } }
  if (best !== null) return best;
  const w = S.waves.source, ps = w.per_second, c = Math.round(t * ps), r = Math.round(0.03 * ps);
  let bi = c, bv = -1;
  for (let i = Math.max(1, c - r); i < Math.min(w.peak.length, c + r); i++) {
    const rise = w.peak[i] - w.peak[i - 1] + 0.3 * (w.low[i] - w.low[i - 1]);
    if (rise > bv) { bv = rise; bi = i; }
  }
  return bi / ps;
}
function gridTimeAt(wrap, clientX) {
  const r = wrap.getBoundingClientRect(), per = 60 / S.project.grid.bpm;
  return S.grid.view0 + ((clientX - r.left) / r.width) * S.grid.zoomBars * 4 * per;
}
function nearBar1(wrap, clientX) {
  const r = wrap.getBoundingClientRect(), per = 60 / S.project.grid.bpm, span = S.grid.zoomBars * 4 * per;
  const x = ((S.project.grid.bar1 - S.grid.view0) / span) * r.width + r.left;
  return clientX >= x - 8 && clientX <= x + 44;
}
$("#gWrap").addEventListener("mousemove", (e) => {
  if (!S.project || S.screen !== "grid") return;
  e.currentTarget.style.cursor = nearBar1(e.currentTarget, e.clientX) ? "ew-resize" : "default";
});
$("#gWrap").addEventListener("mousedown", (e) => {
  if (e.button !== 0) return;
  const wrap = e.currentTarget, x0 = e.clientX, start = S.project.grid.bar1;
  if (!nearBar1(wrap, x0)) {
    const up = (ev) => { window.removeEventListener("mouseup", up); if (Math.abs(ev.clientX - x0) < 4) P.seek(gridTimeAt(wrap, ev.clientX)); };
    window.addEventListener("mouseup", up);
    return;
  }
  // drag the whole grid by its 1.1 line
  e.preventDefault();
  const t0 = gridTimeAt(wrap, x0);
  const move = (ev) => {
    const t = start + (gridTimeAt(wrap, ev.clientX) - t0);
    S.project.grid.bar1 = Math.max(0, +snapTransient(t, ev.altKey).toFixed(4));
    drawGrid();
    const d = (S.project.grid.bar1 - start) * 1000;
    $("#gBar1").textContent = `1.1 at ${S.project.grid.bar1.toFixed(3)} s (${d >= 0 ? "+" : ""}${d.toFixed(0)} ms) · alt = no snap`;
  };
  const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); setGrid({ bar1: S.project.grid.bar1 }); };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
});
$("#gWrap").addEventListener("dblclick", (e) => {
  const t = snapTransient(gridTimeAt(e.currentTarget, e.clientX), e.altKey);
  setGrid({ bar1: Math.max(0, +t.toFixed(4)) });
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
$("#gSetBar1").onclick = () => setGrid({ bar1: +snapTransient(P.now()).toFixed(4) });
$("#gGoBar1").onclick = () => {
  const per = 60 / S.project.grid.bpm;
  S.grid.view0 = Math.max(0, S.project.grid.bar1 - S.grid.zoomBars * per);
  drawGrid(); P.seek(S.project.grid.bar1);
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
  if (WP.playing) stopWarpPreview();
  if (P.playing) { P.stop(); P.click(false); }
  else { P.click(true); await api("POST", "/api/player", { grid: [S.project.grid.bpm, S.project.grid.bar1] }).catch(() => {}); await P.play(); }
  updatePlayButtons();
};
$("#gGo").onclick = async () => {
  stopWarpPreview();
  P.stop(true);
  clearTimeout(saveT);
  try {
    await api("PATCH", `/api/projects/${S.project.id}/grid`, S.project.grid);
    const r = await api("POST", `/api/projects/${S.project.id}/process`, { stems: S.project.grid.stems || "fast" });
    await runJob(r.job, S.project.grid.mode === "fixed" ? "Warping & splitting stems" : "Splitting stems"); }
  catch (e) { alertErr(e); }           // even then the song on disk may have changed: load it fresh
  await openProject(S.project.id);
};

// ------------------------------------------------------------ main screen
const LANE_COLORS = { drums: "#ffb35c", bass: "#6fe0ff", vocals: "#ff8fc8", other: "#7cf0b0", guitar: "#b4e36b", piano: "#a9b4ff",
  // the 12-instrument split
  keys: "#8f9bff", acoustic: "#d6e88a", horns: "#ffd25a", strings: "#ff9f80", mallets: "#7fe3d0", sitar: "#e0a8ff", fx: "#9aa0a8",
  "other.piano": "#a9b4ff", "other.keys": "#8f9bff", "other.guitar": "#b4e36b", "other.acoustic": "#d6e88a", "other.horns": "#ffd25a",
  "other.strings": "#ff9f80", "other.mallets": "#7fe3d0", "other.sitar": "#e0a8ff", "other.fx": "#9aa0a8", "other.rest": "#7cf0b0",
  mix: "#c9ccd2", samples: "#c4a2ff", steps: "#ffd84a",
  // split deeper: shades of the parent's colour
  "drums.kick": "#ff9a3c", "drums.snare": "#ffc46b", "drums.toms": "#e89a52", "drums.hats": "#ffe08a", "drums.ride": "#f3c98f", "drums.crash": "#ffd7b0",
  "vocals.lead": "#ff7fbf", "vocals.backing": "#ffb8dc" };
const DEEPER = { drums: "kick / snare / toms / hats / ride / crash", vocals: "lead / backing vocals",
  other: "instruments: piano / keys / guitar / horns / strings ..." };
const STEM_NAMES = { acoustic: "Acoustic gtr", horns: "Horns & wind", fx: "FX", rest: "Rest" };
const stemName = (w) => STEM_NAMES[w] || w[0].toUpperCase() + w.slice(1).replace(/_/g, " ");
const isStep = (n) => n.startsWith("steps:");
const stepLane = (n) => (S.steps || []).find((l) => `steps:${l.id}` === n);
const isCopy = (n) => n.startsWith("copy:");
const copyLane = (n) => ((S.project && S.project.copy_lanes) || []).find((l) => `copy:${l.id}` === n);
const laneColor = (n) => {
  if (isCopy(n)) { const l = copyLane(n); return l ? laneColor(l.parent) : LANE_COLORS.samples; }
  return LANE_COLORS[isStep(n) ? "steps" : n] || LANE_COLORS[n.split(".")[0]] || "#888";
};
// every lane, in order: each stem with its copy lanes right under it, then Samples, then step lanes
function laneNames() {
  const o = S.project.out, stems = o.stems && o.stems.length ? o.stems : ["mix"];
  const copies = (S.project.copy_lanes || []), out = [];
  for (const n of stems) { out.push(n); for (const l of copies) if (l.parent === n) out.push(`copy:${l.id}`); }
  for (const l of copies) if (!stems.includes(l.parent)) out.push(`copy:${l.id}`);   // its stem is gone
  return out.concat(["samples"], (S.steps || []).map((l) => `steps:${l.id}`));
}
const laneDefaults = () => ({ gain_db: 0, mute: false, solo: false, eq_low: 0, eq_mid: 0, eq_high: 0 });

// Ableton-style clip: lane colour body, name strip, dark mono waveform, quiet bar lines
function drawClipLane(canvas, wave, t0, t1, o, color, name, off, lane) {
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
    ctx.fillStyle = isBar ? (S.edit ? "rgba(0,0,0,.45)" : "rgba(0,0,0,.22)") : S.edit ? "rgba(0,0,0,.16)" : "rgba(0,0,0,.08)";
    ctx.fillRect(x, strip + 1, isBar && S.edit ? 2 : 1, h - strip - 1);
  }
  // waveform
  if (wave) {
    const ps = wave.per_second, n = wave.peak.length, top = strip + 3, mid = top + (h - top) / 2, half = (h - top) / 2 - 3;
    ctx.fillStyle = off ? "rgba(20,20,22,.55)" : "rgba(17,18,20,.88)";
    for (let x = Math.floor(x0); x < x1; x++) {
      const ta = arrMap(t0 + (x / w) * (t1 - t0), lane);
      if (ta < 0) continue;
      const a = Math.floor(ta * ps), b = Math.max(a + 1, Math.floor((ta + (t1 - t0) / w) * ps));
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
  if (S.loaded === S.project.id) {   // already loaded: just switch back to it
    setScreen("main"); steps(4); updateStatus();
    await P.load("mix");    // the Grid tab plays the source
    const first = Object.keys(S.lanes)[0];
    if (first && $(`.lane[data-lane="${first}"]`)) laneChanged(first);   // solo / mute may have changed in Stems
    requestAnimationFrame(drawMain);
    if (S.sel && !S.edit) selectLane(S.sel);
    return;
  }
  setScreen("main"); steps(4);
  const p = S.project, o = p.out;
  $("#topInfo").textContent = p.name;
  $("#mStatus").title = o.warp_style ? `Warp: ${o.warp_style}. Biggest speed change between warp markers: ${o.warp_wobble}%` : "";
  $("#mBpm").textContent = Number(o.bpm).toFixed(2);
  $("#mKey").textContent = o.key || "—";
  updateStatus(); updateUndo();
  S.waves.mix = await api("GET", `/api/projects/${p.id}/file/wave_mix.json`);
  S.steps = await api("GET", `/api/projects/${p.id}/steps`);
  const names = laneNames();
  S.lanes = {};
  for (const n of names) {
    S.lanes[n] = laneDefaults();
    if (n !== "mix" && n !== "samples" && !isStep(n) && !isCopy(n)) S.waves[n] = await api("GET", `/api/projects/${p.id}/file/stems/wave_${n}.json`);
  }
  S.clips = await api("GET", `/api/projects/${p.id}/clips`);
  S.sections = await api("GET", `/api/projects/${p.id}/sections`).catch(() => []);
  S.selClip = null; S.edSel = null;
  S.edInfo = { undo: p.undo || 0, redo: p.redo || 0, clipboard: null };
  await loadClipPeaks();
  buildLanes(names);
  await P.load("mix");
  P.click($("#mClick").checked);
  S.main.view0 = 0;
  selectLane(names[0]);
  drawMain();
  S.loaded = p.id;
}

// the selected lane is taller (its EQ shows): redraw when a lane changes height
let sizeT = 0;
const laneSizes = new ResizeObserver(() => { cancelAnimationFrame(sizeT); sizeT = requestAnimationFrame(drawMain); });
let rulerReady = false;
function buildLanes(names) {
  if (!rulerReady) { attachRulerLoop(); rulerReady = true; }
  const box = $("#lanes"); box.innerHTML = "";
  laneSizes.disconnect();
  updateStatus();
  for (const n of names) {
    const el = document.createElement("div");
    el.className = "lane"; el.dataset.lane = n;
    const st = S.lanes[n], sl = stepLane(n);
    const part = n.includes(".") ? n.split(".") : null, cl = copyLane(n);
    if (cl) el.classList.add("child");
    const title = n === "mix" ? "Full track" : sl ? esc(sl.name) : cl ? `↳ ${esc(cl.name)}` : part ? stemName(part[1]) : stemName(n);
    el.innerHTML = `<div class="head"><div class="nm"><span class="sw" style="background:${laneColor(n)}"></span><span class="lt">${title}</span><span class="dim" style="font-weight:400;font-size:10px">${n === "mix" ? "" : n === "samples" ? "SAMPLER" : sl ? "STEPS" : cl ? "COPY" : part ? part[0].toUpperCase() : "STEM"}</span></div>
      <button class="fold" title="Minimize / expand this lane (click LANES to do all)">▾</button>
      ${DEEPER[n] ? `<button class="deep" data-deep="${n}" title="Split deeper: ${DEEPER[n]}">⇣ split</button>` : part && DEEPER[part[0]] ? `<button class="deep" data-join="${part[0]}" title="Join the ${part[0]} parts back into one lane">⇡ join</button>` : ""}
      <div class="ctl"><button class="ms mute">M</button><button class="ms solo">S</button><input class="vol" type="range" min="-24" max="6" step="0.5" value="${st.gain_db}" title="gain dB · double-click resets"><span class="mono dim gv">0 dB</span></div>
      <div class="eq">${["low", "mid", "high"].map((b) => `<label title="${b} · double-click resets · all the way down kills it"><span>${b === "low" ? "LO" : b === "mid" ? "MID" : "HI"}</span><input type="range" min="-24" max="6" step="0.5" value="${st[`eq_${b}`] || 0}" data-eq="eq_${b}"><em class="mono">0</em></label>`).join("")}</div></div>
      <div class="canvaswrap"></div>`;
    box.appendChild(el);
    laneSizes.observe(el);
    const dp = el.querySelector(".deep");
    if (dp) dp.onclick = (e) => { e.stopPropagation(); (dp.dataset.deep ? splitDeeper(dp.dataset.deep) : joinDeeper(dp.dataset.join)).catch(alertErr); };
    if (S.folded && S.folded[n]) el.classList.add("folded");
    el.querySelector(".fold").onclick = (e) => { e.stopPropagation(); foldLane(n, !el.classList.contains("folded")); };
    el.querySelector(".head").onclick = (e) => { if (e.target.closest("button,input")) return; selectLane(n); };
    el.querySelector(".mute").onclick = () => { st.mute = !st.mute; laneChanged(n); };
    el.querySelector(".solo").onclick = () => { st.solo = !st.solo; laneChanged(n); };
    const vol = el.querySelector("input.vol");
    vol.oninput = () => { st.gain_db = +vol.value; laneChanged(n); };
    vol.ondblclick = () => { vol.value = 0; st.gain_db = 0; laneChanged(n); };
    el.querySelectorAll("[data-eq]").forEach((inp) => {
      const k = inp.dataset.eq;
      inp.oninput = () => { st[k] = +inp.value; laneChanged(n); };
      inp.ondblclick = () => { inp.value = 0; st[k] = 0; laneChanged(n); };
    });
    if (n === "samples" || cl) attachClipLane(el.querySelector(".canvaswrap"), n);
    else if (sl) attachStepLane(el.querySelector(".canvaswrap"), n);
    else attachRangeSelect(el.querySelector(".canvaswrap"), n);
  }
  const head = document.createElement("div"); head.className = "playhead"; head.id = "mHead"; box.appendChild(head);
}

function foldAll() {
  const names = Object.keys(S.lanes), anyOpen = names.some((n) => !(S.folded && S.folded[n]));
  names.forEach((n) => foldLane(n, anyOpen));
}
function foldLane(n, on) {
  S.folded = S.folded || {};
  S.folded[n] = on;
  const el = $(`.lane[data-lane="${n}"]`);
  el.classList.toggle("folded", on);
  el.querySelector(".fold").textContent = on ? "▸" : "▾";
  requestAnimationFrame(drawMain);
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
    el.querySelectorAll("[data-eq]").forEach((inp) => {
      const val = v[inp.dataset.eq] || 0, em = inp.nextElementSibling;
      em.textContent = val <= -24 ? "kill" : `${val > 0 ? "+" : ""}${val}`;
      inp.closest("label").classList.toggle("kill", val <= -24);
      inp.closest("label").classList.toggle("moved", val !== 0);
    });
    el.classList.toggle("off", solo ? !v.solo : v.mute);
    el.classList.toggle("eqon", !!(v.eq_low || v.eq_mid || v.eq_high));      // a small EQ mark while the sliders are tucked away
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
  drawWave(layer(ov, "w"), S.waves.mix, 0, o.duration, { bg: "#0b0b0c", map: arrMap });
  drawSections(t0, t1);
  const vb = $("#mViewBox");
  vb.style.left = `${(t0 / o.duration) * 100}%`; vb.style.width = `${Math.min(100, (span / o.duration) * 100)}%`;
  // ruler
  const { ctx, w, h } = fit($("#mRuler"));
  ctx.fillStyle = "#17181b"; ctx.fillRect(0, 0, w, h);
  const LR = loopRegion();
  if (LR) {
    const lx0 = ((LR.t0 - t0) / span) * w, lx1 = ((LR.t1 - t0) / span) * w;
    ctx.fillStyle = "rgba(255,122,46,.85)"; ctx.fillRect(lx0, 0, lx1 - lx0, 6);
    ctx.fillStyle = "rgba(255,122,46,.25)"; ctx.fillRect(lx0, 6, lx1 - lx0, h - 6);
  }
  const per = 60 / o.bpm, barLen = 4 * per;
  const step = span / barLen > 64 ? 8 : span / barLen > 32 ? 4 : 1;
  ctx.fillStyle = "#a3a6ad"; ctx.font = "10px JetBrains Mono, Menlo, monospace";
  for (let b = Math.floor((t0 - o.bar1) / barLen); b <= Math.ceil((t1 - o.bar1) / barLen); b++) {
    if (b % step) continue;
    const x = ((o.bar1 + b * barLen - t0) / span) * w;
    ctx.fillRect(Math.round(x), 8, 1, h - 8); ctx.fillText(String(b + 1), x + 3, 12);
  }
  ctx.fillStyle = "#3b82f6";        // edit joins
  for (const j of arrSeams()) {
    const x = ((j - t0) / span) * w;
    if (x < -4 || x > w + 4) continue;
    ctx.beginPath(); ctx.moveTo(x - 4, h); ctx.lineTo(x + 4, h); ctx.lineTo(x, h - 6); ctx.fill();
  }
  const solo = Object.values(S.lanes).some((v) => v.solo);
  for (const n of Object.keys(S.lanes)) {
    const wrap = $(`.lane[data-lane="${n}"] .canvaswrap`), st = S.lanes[n];
    const off = solo ? !st.solo : st.mute;
    if (n === "samples" || isCopy(n)) { drawSamplesLane(layer(wrap, "w"), t0, t1, o, off, n); continue; }
    if (isStep(n)) { drawStepLane(layer(wrap, "w"), t0, t1, o, off, stepLane(n)); continue; }
    const label = n === "mix" ? `${S.project.name} (warped)` : `${S.project.name} · ${n.replace(".", " › ")}`;
    drawClipLane(layer(wrap, "w"), S.waves[n] || S.waves.mix, t0, t1, o, laneColor(n), label, off, n);
  }
  drawRanges();
  drawLoopBand();
  drawAdded();
  drawEditSel();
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
$("#mQuant").onchange = (e) => (S.quant = +e.target.value);
$("#mPlay").onclick = async () => {
  if (P.playing) P.stop();
  else { if (SPlay.playing) SPlay.stop(); await P.play(); }
  updatePlayButtons();
};

// ---- loop all lanes (top bar). The lane panel's "Loop selection" solos one lane instead.
async function setLoopAll(r, start) {
  S.loopAll = r ? { t0: r.t0, t1: r.t1 } : null;
  if (r) { S.looping = false; P.setLoop([r.t0, r.t1], null); }
  else if (!S.looping) P.setLoop(null);
  $("#mLoop").classList.toggle("looping", !!r);
  $("#mLoop").textContent = r ? `⟳ ${rangeText(r).split(" · ")[0]}` : "⟳ Loop";
  if (r && start) {
    const t = P.now();
    if (t < r.t0 || t >= r.t1) await P.seek(r.t0);
    if (!P.playing) await P.play();
    updatePlayButtons();
  }
  drawMain();
  if (S.sel && !SM.open && !S.selClip) selectLane(S.sel);
}
$("#mLoop").onclick = () => {
  if (S.loopAll) return setLoopAll(null);
  const o = S.project.out, bl = (60 / o.bpm) * 4;
  const r = S.range ? { t0: S.range.t0, t1: S.range.t1 }
    : (() => { const t0 = Math.max(0, barStart(P.now())); return { t0, t1: Math.min(o.duration, t0 + +$("#mLoopLen").value * bl) }; })();
  setLoopAll(r, true);
};
$("#mLoopLen").onchange = () => {       // with a loop running: make it this many bars, from where it starts
  if (!S.loopAll) return flash(`Loop length ${$("#mLoopLen").selectedOptions[0].text} · press ⟳ Loop`);
  const o = S.project.out, bl = (60 / o.bpm) * 4, t0 = S.loopAll.t0;
  if (S.range) setRange(null);
  setLoopAll({ t0, t1: Math.min(o.duration, t0 + +$("#mLoopLen").value * bl) });
};
// loop just the selection, on just its lanes (the button by Play, or shift-L)
async function toggleLoopSel() {
  if (S.looping) { S.looping = false; P.setLoop(null); }
  else {
    if (!S.range) return flash("Drag on a lane to select something first");
    if (S.loopAll) { S.loopAll = null; $("#mLoop").classList.remove("looping"); $("#mLoop").textContent = "⟳ Loop"; }
    const sp = selSpan();
    S.looping = true; loopSelection();
    const t = P.now();
    if (!P.playing || t < sp.t0 || t >= sp.t1) await P.seek(sp.t0);
    if (!P.playing) await P.play();
  }
  updatePlayButtons(); drawRanges(); loopSelButton();
  if (S.sel && !S.edit && !S.selClip) selectLane(S.sel);
}
function loopSelButton() {
  const b = $("#mLoopSel");
  b.disabled = !S.range && !S.looping; b.classList.toggle("looping", !!S.looping);
  b.textContent = S.looping ? "■ Selection" : "⟳ Selection";
}
$("#mLoopSel").onclick = () => toggleLoopSel().catch(alertErr);
$("#lanesHead").onclick = () => foldAll();
$("#mRegrid").onclick = () => { P.stop(true); showGrid(); };
async function splitDeeper(n) {
  P.stop(true); updatePlayButtons();
  const r = await api("POST", `/api/projects/${S.project.id}/deeper`, { lane: n });
  const parts = await runJob(r.job, `Splitting ${n} deeper`);
  const keep = S.lanes;
  await openProject(S.project.id);
  for (const k of Object.keys(keep)) if (S.lanes[k]) { S.lanes[k] = keep[k]; P.lane(k, keep[k]); }   // lane settings survive
  buildLanes(Object.keys(S.lanes)); laneChanged(Object.keys(S.lanes)[0]);
  selectLane(parts[0]);
  flash(`${n} → ${parts.map((p) => p.split(".")[1]).join(" · ")}`);
}
async function joinDeeper(parent) {
  P.stop(true); updatePlayButtons();
  await api("POST", `/api/projects/${S.project.id}/join`, { lane: parent });
  await openProject(S.project.id);
  selectLane(parent);
}
// up / down arrows: move to the lane above or below; a selection moves with it (same bars, next stem)
function moveLaneSel(dir, extend) {
  const names = shownLanes();
  if (extend && S.range) {                    // shift: take the same bars on the next lane too (back again to let go)
    const al = names.filter(audioLane), n = al[al.indexOf(S.range.lane) + dir];
    if (!n) return;
    const back = S.ranges.find((r) => r.lane === n && sameBars(r, S.range));
    const extras = back ? S.ranges.filter((r) => r !== back) : [...S.ranges, S.range];
    const el = $(`.lane[data-lane="${CSS.escape(n)}"]`);
    if (el) el.scrollIntoView({ block: "nearest" });
    return setRange({ lane: n, t0: S.range.t0, t1: S.range.t1 }, extras);
  }
  const i = names.indexOf(S.range ? S.range.lane : S.sel);
  const n = names[Math.max(0, Math.min(names.length - 1, (i < 0 ? 0 : i + dir)))];
  if (!n || (n === S.sel && !S.range)) return;
  const el = $(`.lane[data-lane="${CSS.escape(n)}"]`);
  if (el) el.scrollIntoView({ block: "nearest" });
  if (S.range && S.lanes[n] && !isStep(n)) return setRange({ lane: n, t0: S.range.t0, t1: S.range.t1 });
  if (S.range) { if (S.looping) { S.looping = false; P.setLoop(null); } S.range = null; S.ranges = []; drawRanges(); }
  selectLane(n);
}
function selectLane(n) {
  S.sel = n;
  if (!S.edit && S.ranges.length && S.range && n === S.range.lane) return showMultiSel();
  closeSampler();
  if (S.edit) { $$(".lane").forEach((l) => l.classList.toggle("sel", l.dataset.lane === n)); setDetailBig(false); return showEditPanel(); }
  if (isStep(n)) return selectStepLane(n);
  setDetailBig(false);
  if (isCopy(n)) return selectCopyLane(n);
  if (n === "samples") return selectSamplesLane();
  $$(".lane").forEach((l) => l.classList.toggle("sel", l.dataset.lane === n));
  const st = S.lanes[n], o = S.project.out, r = S.range && S.range.lane === n ? S.range : null;
  $("#dTitle").textContent = n === "mix" ? "FULL TRACK" : `STEM · ${n.replace(".", " › ").toUpperCase()}`;
  const parent = n.includes(".") ? n.split(".")[0] : null;
  $("#dSub").textContent = r ? "selection" : "drag on the lane to select · alt-drag ignores the grid";
  const pads = [0.25, 0.5, 1, 2, 4, 8, 16, 32].map((b) => `<button class="bsel${r && Math.abs(rangeBeats(r) - b) < 0.01 ? " on" : ""}" data-beats="${b}"><b>${b === 0.25 ? "1/4" : b === 0.5 ? "1/2" : b}</b><span>BEAT</span></button>`).join("");
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">SELECTION</span>${r ? `<span class="mono big2">${rangeText(r)}</span><span class="mono dim">from ${barPos(r.t0)}</span>` : `<span class="dim">none yet</span>`}</div>
    <div class="col"><span class="k">BEAT SELECT · from ${r ? "the selection" : "the playhead"}</span><div class="bselgrid">${pads}</div></div>
    <div class="col"><span class="k">&nbsp;</span>
      <button class="btn accent" id="dToSampler" ${r ? "" : "disabled"}>Send to Sampler →</button>
      <button class="btn" id="dCopy" ${r ? "" : "disabled"} title="⌘C · copies the selection onto a lane right under this one, ready to drag. Shift-click (⇧⌘C) for another copy lane.">⎘ Copy to lane below</button>
      <button class="btn" id="dToRb" ${r ? "" : "disabled"} title="Add it to the end of the Rebuild timeline (R)">→ Rebuild</button>
    </div>
    <div class="col dim"><span class="k">LANE</span>${st.solo ? "solo" : st.mute ? "muted" : "playing"} · ${st.gain_db > 0 ? "+" : ""}${st.gain_db} dB
      <a href="/api/projects/${S.project.id}/file/${n === "mix" ? "warped.wav" : `stems/${n.replace(".", "/")}.wav`}" download>${n === "mix" ? "warped.wav" : `${n}.wav`}</a></div>
    ${DEEPER[n] ? `<div class="col"><span class="k">SPLIT DEEPER</span><button class="btn" id="dDeeper" title="${n === "other" ? "Runs on a cloud GPU (Modal), never on this Mac" : "Runs a second model on this stem. The model downloads once (a few hundred MB)."}">⇣ Split into ${DEEPER[n]}</button><span class="dim tiny">${n === "other" ? "on a cloud GPU · a few minutes, a few cents" : "a minute or two per song on the M2"}</span></div>` : ""}
    ${parent ? `<div class="col"><span class="k">SPLIT FROM ${parent.toUpperCase()}</span><button class="btn" id="dJoin">⇡ Join back into ${parent}</button></div>` : ""}`;
  if ($("#dDeeper")) $("#dDeeper").onclick = () => splitDeeper(n).catch(alertErr);
  if ($("#dJoin")) $("#dJoin").onclick = () => joinDeeper(parent).catch(alertErr);
  $$(".bsel").forEach((b) => (b.onclick = () => {
    const per = 60 / o.bpm, start = r ? r.t0 : Math.max(0, barStart(P.now()));
    setRange({ lane: n, t0: start, t1: Math.min(o.duration, start + +b.dataset.beats * per) });
  }));
  if (r) {
    $("#dToSampler").onclick = () => grabToSampler(r).catch(alertErr);
    $("#dCopy").onclick = (e) => copySelection(e.shiftKey).catch(alertErr);
    $("#dToRb").onclick = () => rbAddRange().catch(alertErr);
  }
}

// ------------------------------------------------------------ range selection (rekordbox edit-mode style)
S.quant = 1;   // in beats: 4 = bar, 1 = beat, 0.5, 0.25 = 1/16, 0 = off
const snapT = (t, alt, q = S.quant) => {
  const o = S.project.out, step = (60 / o.bpm) * q;
  return alt || !q ? t : o.bar1 + Math.round((t - o.bar1) / step) * step;
};
const barStart = (t) => { const o = S.project.out, bl = (60 / o.bpm) * 4; return o.bar1 + Math.floor((t - o.bar1) / bl + 1e-6) * bl; };
const rangeBeats = (r) => (r.t1 - r.t0) / (60 / S.project.out.bpm);
const barPos = (t) => { const o = S.project.out, per = 60 / o.bpm, b = Math.floor((t - o.bar1) / per + 1e-6); return `bar ${Math.floor(b / 4) + 1}.${((b % 4) + 4) % 4 + 1}`; };
function rangeText(r) {
  const beats = +rangeBeats(r).toFixed(3), secs = r.t1 - r.t0;
  const mm = Math.floor(secs / 60), ss = (secs - mm * 60).toFixed(2).padStart(5, "0");
  return `${(beats / 4).toFixed(beats % 4 ? 2 : 1)} Bars · ${+beats.toFixed(2)} Beats · ${String(mm).padStart(2, "0")}:${ss}`;
}
// shift the active loop (and the selection it follows) by dt seconds
function loopRegion() {
  if (S.looping && S.range) return selSpan();
  return S.loopAll;
}
function moveLoopTo(t0, t1) {
  const o = S.project.out, len = t1 - t0;
  t0 = Math.max(0, Math.min(o.duration - len, t0)); t1 = t0 + len;
  if (S.range && (S.looping || S.loopAll)) {
    const old = selSpan(), dt = t0 - old.t0, same = Math.abs(old.t1 - old.t0 - len) < 1e-6;
    // moved: everything shifts · resized by an edge: whatever touches that edge follows it
    const sh = (r) => (same ? { lane: r.lane, t0: r.t0 + dt, t1: r.t1 + dt }
      : { lane: r.lane, t0: Math.abs(r.t0 - old.t0) < 1e-4 ? t0 : Math.max(t0, r.t0), t1: Math.abs(r.t1 - old.t1) < 1e-4 ? t1 : Math.min(t1, r.t1) });
    setRange(sh(S.range), S.ranges.map(sh));
  }
  else if (S.loopAll) setLoopAll({ t0, t1 });
}
function attachRulerLoop() {
  const wrap = $("#mRuler").parentElement;
  const tAt = (x) => { const r = wrap.getBoundingClientRect(); return S.main.view0 + ((x - r.left) / r.width) * mainSpan(); };
  const pxPer = () => wrap.getBoundingClientRect().width / mainSpan();
  wrap.addEventListener("mousemove", (e) => {
    const L = loopRegion();
    if (!L) { wrap.style.cursor = "pointer"; return; }
    const t = tAt(e.clientX), edge = 6 / pxPer();
    wrap.style.cursor = Math.abs(t - L.t0) < edge || Math.abs(t - L.t1) < edge ? "ew-resize" : t > L.t0 && t < L.t1 ? "grab" : "pointer";
  });
  wrap.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || !S.project) return;
    const L = loopRegion(), t = tAt(e.clientX), edge = 6 / pxPer();
    if (!L || t < L.t0 - edge || t > L.t1 + edge) {      // outside a loop: click to move the playhead
      const up = (ev) => { window.removeEventListener("mouseup", up); P.seek(tAt(ev.clientX)); };
      window.addEventListener("mouseup", up); return;
    }
    e.preventDefault();
    const mode = Math.abs(t - L.t0) < edge ? "start" : Math.abs(t - L.t1) < edge ? "end" : "move";
    const a0 = L.t0, a1 = L.t1, step = (60 / S.project.out.bpm) * (S.quant || 1);
    let last = 0, pending = null;
    const move = (ev, force) => {
      if (!force && performance.now() - last < 40) { pending = ev; return; }
      last = performance.now(); pending = null;
      const dt = tAt(ev.clientX) - t, q = ev.altKey ? 0 : step;
      const snap = (v) => (q ? Math.round(v / q) * q : v);
      if (mode === "move") moveLoopTo(a0 + snap(dt), a1 + snap(dt));
      else if (mode === "start") { const n0 = Math.min(a1 - step / 4, a0 + snap(dt)); moveLoopTo(n0, a1); }
      else { const n1 = Math.max(a0 + step / 4, a1 + snap(dt)); moveLoopTo(a0, n1); }
    };
    const up = (ev) => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); move(ev, true); };
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  });
}

function lanesHeight() {
  const ls = $$(".lane"), last = ls[ls.length - 1];
  return last ? last.offsetTop + last.offsetHeight : 0;
}
function drawLoopBand() {
  let band = $("#loopBand");
  const lanesEl = $("#lanes");
  if (!S.loopAll || S.screen !== "main") { if (band) band.remove(); return; }
  if (!band) { band = document.createElement("div"); band.id = "loopBand"; lanesEl.appendChild(band); }
  const laneW = lanesEl.clientWidth - 200, span = mainSpan();
  const l = ((S.loopAll.t0 - S.main.view0) / span) * laneW, r = ((S.loopAll.t1 - S.main.view0) / span) * laneW;
  band.style.left = `${200 + Math.max(0, l)}px`;
  band.style.width = `${Math.max(0, Math.min(laneW, r) - Math.max(0, l))}px`;
  band.style.height = `${lanesHeight()}px`;
  band.style.display = r < 0 || l > laneW ? "none" : "block";
}
// the selection: S.range is the main one; S.ranges holds any others (several lanes, or several spots)
S.ranges = [];
const selAll = () => (S.range ? [S.range, ...S.ranges] : []);
const audioLane = (n) => !!n && !isStep(n) && !isCopy(n) && n !== "samples";
const shownLanes = () => $$(".lane").filter((l) => l.offsetParent !== null).map((l) => l.dataset.lane);
const sameBars = (a, b) => Math.abs(a.t0 - b.t0) < 1e-4 && Math.abs(a.t1 - b.t1) < 1e-4;
function selSpan() {
  const l = selAll();
  return l.length ? { t0: Math.min(...l.map((r) => r.t0)), t1: Math.max(...l.map((r) => r.t1)) } : null;
}
const selLanes = () => [...new Set(selAll().map((r) => r.lane))];
// selections with the same bars go together: one sample of those lanes added up
function selGroups() {
  const order = shownLanes(), g = [];
  for (const r of selAll()) {
    const x = g.find((y) => sameBars(y, r));
    if (x) { if (!x.lanes.includes(r.lane)) x.lanes.push(r.lane); } else g.push({ t0: r.t0, t1: r.t1, lanes: [r.lane] });
  }
  for (const x of g) x.lanes.sort((a, b) => order.indexOf(a) - order.indexOf(b));
  return g.sort((a, b) => a.t0 - b.t0);
}
function loopSelection() {
  const sp = selSpan();
  if (sp) P.setLoop([sp.t0, sp.t1], selLanes());
}
function setRange(r, extras) {
  S.range = r && r.t1 - r.t0 > 0.005 ? r : null;
  S.ranges = S.range ? (extras || []).filter((x) => x.t1 - x.t0 > 0.005 && !(x.lane === S.range.lane && sameBars(x, S.range))) : [];
  if (S.loopAll && S.range) setLoopAll(selSpan());
  if (S.looping) {
    if (S.range) loopSelection();
    else { S.looping = false; P.setLoop(null); }
  }
  drawRanges();
  if (r) selectLane(r.lane); else if (S.sel) selectLane(S.sel);
}
function drawRanges() {
  $$(".selbox").forEach((b) => b.remove());
  loopSelButton();
  if (!S.range || S.screen !== "main") return;
  const span = mainSpan(), many = S.ranges.length > 0;
  selAll().forEach((r, i) => {
    const wrap = $(`.lane[data-lane="${CSS.escape(r.lane)}"] .canvaswrap`);
    if (!wrap) return;
    const l = ((r.t0 - S.main.view0) / span) * 100, w = ((r.t1 - r.t0) / span) * 100;
    const box = document.createElement("div");
    box.className = `selbox${S.looping ? " looping" : ""}${many && i ? " extra" : ""}`;
    box.style.left = `${l}%`; box.style.width = `${w}%`;
    box.innerHTML = `<span>${rangeText(r).replace(/ · /g, "<br>")}</span>`;
    wrap.appendChild(box);
  });
}
function laneAtY(y) {
  for (const l of $$(".lane")) {
    if (l.offsetParent === null) continue;
    const b = l.getBoundingClientRect();
    if (y >= b.top && y < b.bottom) return l.dataset.lane;
  }
  return null;
}
function lanesBetween(a, b) {
  const names = shownLanes();
  let i = names.indexOf(a), j = names.indexOf(b);
  if (i < 0 || j < 0) return [a];
  if (i > j) [i, j] = [j, i];
  return names.slice(i, j + 1).filter(audioLane);
}
// drag: select · drag down or up across lanes: the same bars on each · ⌘-drag: add another selection
// ⌘-click a selection: drop it · shift-click: stretch the selection to here
function attachRangeSelect(wrap, lane) {
  wrap.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const rect = wrap.getBoundingClientRect(), span = mainSpan();
    const tAt = (x) => S.main.view0 + ((x - rect.left) / rect.width) * span;
    const x0 = e.clientX, y0 = e.clientY, alt = e.altKey, add = e.metaKey || e.ctrlKey;
    const keep = add ? selAll() : [];
    let moved = false;
    let a = e.shiftKey && S.range && S.range.lane === lane ? S.range.t0 : snapT(tAt(x0), alt);
    const move = (ev) => {
      if (Math.abs(ev.clientX - x0) < 4 && Math.abs(ev.clientY - y0) < 6 && !moved) return;
      moved = true;
      const b = snapT(tAt(ev.clientX), alt || ev.altKey), t0 = Math.min(a, b), t1 = Math.max(a, b);
      const lanes = lanesBetween(lane, laneAtY(ev.clientY) || lane);
      S.range = { lane, t0, t1 };
      S.ranges = [...keep, ...lanes.filter((n) => n !== lane).map((n) => ({ lane: n, t0, t1 }))];
      drawRanges();
    };
    const up = (ev) => {
      window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
      if (!moved && add) {                         // ⌘-click: drop the selection under the pointer
        const t = tAt(ev.clientX), rest = keep.filter((r) => !(r.lane === lane && t >= r.t0 && t <= r.t1));
        if (rest.length === keep.length) return;
        return setRange(rest[0] || null, rest.slice(1));
      }
      if (!moved && !e.shiftKey) {
        if (S.looping) { S.looping = false; P.setLoop(null); }
        S.range = null; S.ranges = []; drawRanges(); P.seek(tAt(ev.clientX)); selectLane(lane); return;
      }
      if (!moved && e.shiftKey && S.range && S.range.lane === lane) {
        const b = snapT(tAt(ev.clientX), alt), old = S.range;
        const grow = (r) => ({ lane: r.lane, t0: Math.min(r.t0, b), t1: Math.max(r.t1, b) });
        S.range = grow(old);
        S.ranges = S.ranges.map((r) => (sameBars(r, old) ? grow(r) : r));
      }
      setRange(S.range, S.ranges);
    };
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  });
}

// ------------------------------------------------------------ playhead + keys
function updatePlayButtons() {
  $("#gPlay").textContent = P.playing ? "■ Stop" : "▶ Play with click";
  $("#mPlay").textContent = P.playing ? "❚❚" : "▶";
  $("#mPlay").classList.toggle("on", P.playing);
  if (S.screen === "rebuild") rbButtons();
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
      head.style.height = `${lanesHeight()}px`;
    }
    $("#mOvHead").style.left = `${(t / o.duration) * 100}%`;
    const per = 60 / o.bpm, beat = Math.floor((t - o.bar1) / per);
    $("#mPos").textContent = `${Math.floor(beat / 4) + 1}.${((beat % 4) + 4) % 4 + 1}`;
    $("#mTime").textContent = `${Math.floor(t / 60)}:${(t % 60).toFixed(2).padStart(5, "0")}`;
    stepPlayhead(t);
  } else if (S.screen === "rebuild" && S.project && S.project.out) rbTick(t);
  if (P.fallback && P.playing && $("#fallbackAudio").paused) { P.playing = false; updatePlayButtons(); }
  if (P.fallback && P.loopR && P.playing) {
    const au = $("#fallbackAudio"), [a, b] = P.loopR, t = au.currentTime;
    if (t >= b || (P.loopWas && t < a)) au.currentTime = a + ((t - a) % (b - a) + (b - a)) % (b - a);
  }
  requestAnimationFrame(tick);
}
requestAnimationFrame(tick);

document.addEventListener("keydown", async (e) => {
  if (e.target.matches("input[type=text], input[type=password], input:not([type]), textarea, [contenteditable]")) return;
  if (e.code === "Space" && !e.repeat && Sound.on()) {
    e.preventDefault(); Sound.stop(); return;                 // whatever is playing, on any tab
  }
  if (e.target.matches("input[type=number], .tagin, .sname-in")) return;
  if (!$("#overlay").classList.contains("hidden")) return;       // a job is running
  if (e.code === "Escape" && SM.open && SM.sel) { SM.sel = null; drawSampleWave(); showSel(); SPlay.selChanged(); return; }
  if (!$("#exportDlg").classList.contains("hidden")) { if (e.code === "Escape") $("#exportDlg").classList.add("hidden"); return; }
  if (!$("#bankDlg").classList.contains("hidden")) { if (e.code === "Escape") $("#bankDlg").classList.add("hidden"); return; }
  if (!$("#libDlg").classList.contains("hidden")) { if (e.code === "Escape") $("#libDlg").classList.add("hidden"); return; }
  if (e.code === "Escape" && S.screen === "main" && S.range) { setRange(null); return; }
  if (S.project && S.screen !== "home" && !e.metaKey && !e.ctrlKey && !e.altKey && ["Digit1", "Digit2", "Digit3", "Digit4", "Digit5", "Digit6", "Digit7"].includes(e.code)) {
    showTab({ Digit1: "grid", Digit2: "main", Digit3: "samp", Digit4: "flip", Digit5: "djs", Digit6: "rebuild", Digit7: "remix" }[e.code]).catch(alertErr); return;
  }
  if (S.screen === "main" && (e.code === "BracketLeft" || e.code === "BracketRight") && !e.metaKey && !e.ctrlKey) {
    e.preventDefault(); jumpCue(e.code === "BracketRight" ? 1 : -1); return;
  }
  if (S.screen === "flip") { if (typeof flipKey === "function") flipKey(e); return; }
  if (S.screen === "rebuild") { rbKey(e); return; }
  if (S.screen === "samp") {
    if (HV.prev) {
      if (e.code === "Space") { e.preventDefault(); $("#hPrevPlay").click(); }
      else if (e.code === "Enter") { e.preventDefault(); $("#hPrevKeep").click(); }
      else if (e.code === "Escape") { if (HV.sub) clearSub(); else $("#hPrevClose").click(); }
      return;
    }
    if (e.code === "Space") { e.preventDefault(); $("#sPlay").click(); }
    return;
  }
  if (S.screen === "main" && !SM.open) {
    const mod = e.metaKey || e.ctrlKey;
    if (e.code === "KeyE" && !mod) { setEditMode(!S.edit); return; }
    if (mod && e.code === "KeyZ") { e.preventDefault(); doEdit(e.shiftKey ? "redo" : "undo").catch((err) => flash(err.message)); return; }
    if (!S.edit && mod && e.code === "KeyC" && S.range) { e.preventDefault(); copySelection(e.shiftKey).catch(alertErr); return; }
    if (!S.edit && mod && e.code === "KeyD" && (S.selClips.size || S.selClip)) {
      e.preventDefault(); if (!S.selClips.size) setClipSel([S.selClip]); duplicateClips().catch(alertErr); return;
    }
    if (!S.edit && e.code === "Escape" && S.selClips.size) { setClipSel([]); drawMain(); if (S.sel) selectLane(S.sel); return; }
    if (S.edit) {
      if (e.code === "Escape" && S.edSel) { S.edSel = null; drawEditSel(); showEditPanel(); return; }
      const op = mod && { KeyC: "copy", KeyX: "cut", KeyV: "paste", KeyD: "repeat" }[e.code];
      if (op) { e.preventDefault(); doEdit(op).catch(alertErr); return; }
      if ((e.code === "Delete" || e.code === "Backspace") && S.edSel) { e.preventDefault(); doEdit("delete").catch(alertErr); return; }
    }
  }
  if ((e.code === "ArrowUp" || e.code === "ArrowDown") && S.screen === "main" && !S.edit && !SM.open && !e.metaKey && !e.ctrlKey && S.sel) {
    e.preventDefault(); moveLaneSel(e.code === "ArrowDown" ? 1 : -1, e.shiftKey); return;
  }
  if (e.code === "KeyL" && S.screen === "main" && !e.metaKey && !e.ctrlKey) { if (e.shiftKey) toggleLoopSel().catch(alertErr); else $("#mLoop").click(); return; }
  if (e.code === "KeyR" && S.screen === "main" && !S.edit && !e.metaKey && !e.ctrlKey) { rbAddRange().catch(alertErr); return; }
  if ((e.code === "ArrowLeft" || e.code === "ArrowRight") && S.screen === "main" && loopRegion()) {
    // beat jump the loop: by its own length, or one beat with shift
    e.preventDefault();
    const L = loopRegion(), dir = e.code === "ArrowRight" ? 1 : -1;
    const by = e.shiftKey ? 60 / S.project.out.bpm : L.t1 - L.t0;
    moveLoopTo(L.t0 + dir * by, L.t1 + dir * by);
    return;
  }
  if ((e.code === "Delete" || e.code === "Backspace") && S.screen === "main" && (S.selClips.size || S.selClip) && !SM.open && !S.edit) {
    e.preventDefault(); deleteClips(S.selClips.size ? [...S.selClips] : [S.selClip]).catch(alertErr); return;
  }
  if (e.code === "Space" && S.screen !== "home") {
    e.preventDefault();
    if (S.screen === "grid") $("#gPlay").click();
    else $("#mPlay").click();
  }
});
window.addEventListener("resize", () => { if (S.screen === "grid") drawGrid(); if (S.screen === "main") drawMain(); });



// ------------------------------------------------------------ samples lane
S.clipPeaks = {};   // sid -> { peak, secs, name }
async function loadClipPeaks(sids) {
  const want = [...new Set((sids || S.clips.map((c) => c.sid)))];
  for (const sid of want) {
    try {
      const d = await api("GET", `/api/projects/${S.project.id}/samples/${sid}`);
      S.clipPeaks[sid] = { peak: d.rendered_peak, secs: d.rendered_seconds, name: d.sample.name };
    } catch (e) { delete S.clipPeaks[sid]; }
  }
}
function clipBoxes(c) {
  const info = S.clipPeaks[c.sid];
  if (!info) return [];
  return Array.from({ length: c.repeats || 1 }, (_, r) => ({ a: c.at + r * info.secs, b: c.at + (r + 1) * info.secs, r }));
}
const laneClips = (lane) => S.clips.filter((c) => (c.lane || "samples") === lane);
function drawSamplesLane(canvas, t0, t1, o, off, lane = "samples") {
  const { ctx, w, h } = fit(canvas);
  const strip = 16, px = (t) => ((t - t0) / (t1 - t0)) * w;
  ctx.fillStyle = "#26282d"; ctx.fillRect(0, 0, w, h);
  // faint bar lines so you can see where things land
  const per = 60 / o.bpm, barLen = 4 * per, bars = (t1 - t0) / barLen, every = bars > 64 ? 8 : bars > 24 ? 4 : 1;
  for (let b = Math.floor((t0 - o.bar1) / barLen); b <= Math.ceil((t1 - o.bar1) / barLen); b++) {
    if (b % every) continue;
    ctx.fillStyle = "rgba(255,255,255,.06)"; ctx.fillRect(Math.round(px(o.bar1 + b * barLen)), 0, 1, h);
  }
  const clips = laneClips(lane);
  if (!clips.length) {
    ctx.fillStyle = "#7d8087"; ctx.font = "12px Inter, -apple-system, sans-serif";
    ctx.fillText(lane === "samples" ? "Drag a sample here from the Sampler's list, or use Place on lane" : "Empty · select part of a lane and hit ⎘ Copy (⌘C)", 12, h / 2 + 4);
    return;
  }
  const color = off ? "#5b5e64" : lane === "samples" ? LANE_COLORS.samples : laneColor(lane);
  for (const c of clips) {
    const info = S.clipPeaks[c.sid];
    for (const bx of clipBoxes(c)) {
      const x0 = px(bx.a), x1 = px(bx.b);
      if (x1 < 0 || x0 > w) continue;
      ctx.globalAlpha = bx.r ? 0.78 : 1;
      ctx.fillStyle = color; ctx.fillRect(x0, 0, x1 - x0, h);
      ctx.fillStyle = "rgba(0,0,0,.18)"; ctx.fillRect(x0, 0, x1 - x0, strip);
      ctx.fillStyle = "rgba(0,0,0,.35)"; ctx.fillRect(x0, 0, 1, h);
      // waveform
      const pk = info.peak, n = pk.length, top = strip + 3, mid = top + (h - top) / 2, half = (h - top) / 2 - 3;
      ctx.fillStyle = "rgba(17,18,20,.85)";
      for (let x = Math.max(0, Math.floor(x0)); x < Math.min(w, x1); x++) {
        const f0 = (x - x0) / (x1 - x0), f1 = (x + 1 - x0) / (x1 - x0);
        let m = 0;
        for (let i = Math.floor(f0 * n); i < Math.min(n, Math.ceil(f1 * n)); i++) m = Math.max(m, pk[i]);
        const amp = (m / 255) * half;
        if (amp > 0.3) ctx.fillRect(x, mid - amp, 1, amp * 2);
      }
      ctx.globalAlpha = 1;
      ctx.save(); ctx.beginPath(); ctx.rect(x0, 0, x1 - x0, strip); ctx.clip();
      ctx.fillStyle = "rgba(17,18,20,.9)"; ctx.font = "600 11px Inter, -apple-system, sans-serif";
      ctx.fillText(bx.r ? `↻ ${bx.r + 1}` : shortName(info.name), x0 + 5, 12); ctx.restore();
    }
    if (S.selClips.has(c.id) || S.selClip === c.id) {
      const bxs = clipBoxes(c); if (!bxs.length) continue;
      const x0 = px(bxs[0].a), x1 = px(bxs[bxs.length - 1].b);
      ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.strokeRect(x0 + 1, 1, x1 - x0 - 2, h - 2);
    }
  }
}
function clipAt(t, lane = "samples") {
  const clips = laneClips(lane);
  for (let i = clips.length - 1; i >= 0; i--) {
    const c = clips[i];
    if (clipBoxes(c).some((b) => t >= b.a && t < b.b)) return c;
  }
  return null;
}
S.selClips = new Set();
const selClipList = () => S.clips.filter((c) => S.selClips.has(c.id));
function setClipSel(ids, primary) {
  S.selClips = new Set(ids);
  S.selClip = primary !== undefined ? primary : ids.length ? ids[ids.length - 1] : null;
}
function attachClipLane(wrap, lane = "samples") {
  wrap.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const rect = wrap.getBoundingClientRect(), span = mainSpan();
    const tAt = (x) => S.main.view0 + ((x - rect.left) / rect.width) * span;
    const t = tAt(e.clientX), c = clipAt(t, lane), x0 = e.clientX;
    let moved = false;
    if (!c) {
      // empty space: a click seeks, a drag draws a box that selects the clips it touches
      const keep = e.shiftKey ? [...S.selClips] : [];
      const box = document.createElement("div"); box.className = "marquee"; wrap.appendChild(box);
      const move = (ev) => {
        if (!moved && Math.abs(ev.clientX - x0) < 4) return;
        moved = true;
        const a = Math.min(t, tAt(ev.clientX)), b = Math.max(t, tAt(ev.clientX));
        box.style.left = `${((a - S.main.view0) / span) * 100}%`; box.style.width = `${((b - a) / span) * 100}%`;
        const hit = laneClips(lane).filter((k) => { const bx = clipBoxes(k); return bx.length && bx[0].a < b && bx[bx.length - 1].b > a; }).map((k) => k.id);
        setClipSel([...new Set(keep.concat(hit))]);
        drawMain();
      };
      const up = () => {
        window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
        box.remove();
        if (!moved) { setClipSel([]); P.seek(t); selectLane(lane); drawMain(); return; }
        if (S.selClips.size === 1) selectClip(S.selClip); else if (S.selClips.size) showClipGroup(); else selectLane(lane);
        drawMain();
      };
      window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
      return;
    }
    if (e.shiftKey) {                               // shift-click: add / remove one clip
      const ids = new Set(S.selClips);
      ids.has(c.id) ? ids.delete(c.id) : ids.add(c.id);
      setClipSel([...ids], ids.has(c.id) ? c.id : [...ids].pop() || null);
      drawMain();
      if (S.selClips.size > 1) showClipGroup(); else if (S.selClip) selectClip(S.selClip); else selectLane(lane);
      return;
    }
    if (!S.selClips.has(c.id)) setClipSel([c.id]);
    S.selClip = c.id;
    // dragging moves every selected clip together
    const group = selClipList(), starts = new Map(group.map((k) => [k.id, k.at]));
    const move = (ev) => {
      if (Math.abs(ev.clientX - x0) < 3 && !moved) return;
      moved = true;
      const dt = ((ev.clientX - x0) / rect.width) * span;
      const lead = Math.max(0, snapT(starts.get(c.id) + dt, ev.altKey || e.altKey)) - starts.get(c.id);
      const minStart = Math.min(...starts.values());
      const d = Math.max(-minStart, lead);
      for (const k of group) k.at = starts.get(k.id) + d;
      drawMain();
    };
    const up = async () => {
      window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
      if (moved) {
        if (group.length === 1) S.clips = await api("PATCH", `/api/projects/${S.project.id}/clips/${c.id}`, { at: c.at });
        else S.clips = (await api("POST", `/api/projects/${S.project.id}/clips/batch`, { move: group.map((k) => ({ id: k.id, at: k.at })) })).clips;
      }
      if (S.selClips.size > 1) showClipGroup(); else selectClip(c.id);
      drawMain();
    };
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
    drawMain();
  });
  // drop a sample from the Sampler's list
  wrap.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("text/x-sid") || hasFiles(e)) { e.preventDefault(); e.stopPropagation(); wrap.classList.add("dropping"); } });
  wrap.addEventListener("dragleave", () => wrap.classList.remove("dropping"));
  wrap.addEventListener("drop", async (e) => {
    let sid = e.dataTransfer.getData("text/x-sid");
    wrap.classList.remove("dropping");
    if (!sid && hasFiles(e)) {                     // files from Finder: import, then line them up from where they landed
      e.preventDefault(); e.stopPropagation();
      const rect = wrap.getBoundingClientRect();
      let t = snapT(S.main.view0 + ((e.clientX - rect.left) / rect.width) * mainSpan(), e.altKey);
      try {
        const got = await importFiles(e.dataTransfer.files);
        await loadClipPeaks(got.map((x) => x.id));
        for (const x of got) { await placeClip(x.id, t, 1, lane); t += (S.clipPeaks[x.id] || { secs: 0 }).secs; }
      } catch (err) { alertErr(err); }
      return;
    }
    if (!sid) return;
    e.preventDefault(); e.stopPropagation();
    const rect = wrap.getBoundingClientRect(), span = mainSpan();
    const t = snapT(S.main.view0 + ((e.clientX - rect.left) / rect.width) * span, e.altKey);
    sid = await resolveDropSid(sid);
    await placeClip(sid, t, 1, lane);
  });
}
// a dragged sample id, or "sel:<sid>:<a>:<b>" for a sampler selection (cut into a new sample first)
async function resolveDropSid(sid) {
  if (!sid.startsWith("sel:")) return sid;
  const [, src, a, b] = sid.split(":");
  const d = await api("POST", `/api/projects/${S.project.id}/samples/${src}/extract`, { a: +a, b: +b });
  S.clipPeaks[d.sample.id] = { peak: d.rendered_peak, secs: d.rendered_seconds, name: d.sample.name };
  if (SM.open) { SM.list.unshift(d.sample); renderSampler(); }
  return d.sample.id;
}
async function placeClip(sid, at, repeats, lane = "samples") {
  S.clips = await api("POST", `/api/projects/${S.project.id}/clips`, { sid, at: Math.max(0, at), repeats, lane });
  if (!S.clipPeaks[sid]) await loadClipPeaks([sid]);
  S.selClip = S.clips[S.clips.length - 1].id;
  drawMain();
  if (!SM.open) selectClip(S.selClip);
}
function selectSamplesLane() {
  $$(".lane").forEach((l) => l.classList.toggle("sel", l.dataset.lane === "samples"));
  const st = S.lanes.samples;
  $("#dTitle").textContent = "SAMPLES LANE";
  const nClips = laneClips("samples").length;
  $("#dSub").textContent = `${nClips} clip${nClips === 1 ? "" : "s"}`;
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">DRAG A SAMPLE ONTO THE LANE</span><div id="slChips" class="slchips"><span class="dim">…</span></div><span class="dim tiny">Clips snap to Q; hold alt to place freely. Make samples in the Sampler tab (3).</span></div>
    <div class="col"><span class="k">EDIT</span><span>Drag a clip to move it · drag on empty space to box-select several<br>shift-click adds one · ⌘D duplicates · Delete removes</span></div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="slClear" ${laneClips("samples").length ? "" : "disabled"}>Clear lane</button></div>
    <div class="col dim"><span class="k">LANE</span>${st.solo ? "solo" : st.mute ? "muted" : "playing"} · ${st.gain_db > 0 ? "+" : ""}${st.gain_db} dB</div>`;
  $("#slClear").onclick = () => clearClipLane("samples").catch(alertErr);
  sampleChips($("#slChips")).catch(() => {});
}
// the song's samples as chips you can drag onto a lane, here in Arrange
async function sampleChips(box) {
  const r = await api("GET", `/api/projects/${S.project.id}/samples`);
  if (!box.isConnected) return;
  box.innerHTML = r.samples.length ? r.samples.slice(0, 24).map((x) => `<button draggable="true" class="chip" data-sid="${x.id}" title="${esc(x.name)} · ${esc(x.label)}">${esc(shortName(x.name))}</button>`).join("")
    : `<span class="dim">No samples yet</span>`;
  $$(".slchips .chip").forEach((b) => {
    b.ondragstart = (e) => { e.dataTransfer.setData("text/x-sid", b.dataset.sid); e.dataTransfer.effectAllowed = "copy"; };
    b.onclick = () => openSampler(b.dataset.sid).catch(alertErr);
  });
}
function selectClip(cid) {
  const c = S.clips.find((x) => x.id === cid);
  if (!c) return selectSamplesLane();
  closeSampler(); setDetailBig(false);
  const lane = c.lane || "samples";
  S.sel = lane; S.selClip = cid;
  if (!S.selClips.has(cid) || S.selClips.size > 1) S.selClips = new Set([cid]);
  $$(".lane").forEach((l) => l.classList.toggle("sel", l.dataset.lane === lane));
  const info = S.clipPeaks[c.sid] || { secs: 0, name: "?" }, per = 60 / S.project.out.bpm;
  const beats = info.secs / per, whole = Math.abs(beats - Math.round(beats)) < 0.01;
  $("#dTitle").textContent = `${lane === "samples" ? "SAMPLES LANE" : (copyLane(lane) || { name: "COPY" }).name.toUpperCase()} · CLIP`;
  $("#dSub").textContent = shortName(info.name);
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">POSITION</span><span class="mono big2">${barPos(c.at)}</span><span class="mono dim">${c.at.toFixed(3)} s</span></div>
    <div class="col"><span class="k">LENGTH</span><span class="mono big2" style="color:${whole ? "#7fe0a5" : ""}">${whole ? Math.round(beats) : beats.toFixed(2)} beats${whole ? " ✓" : ""}</span><span class="mono dim">${info.secs.toFixed(3)} s each</span></div>
    <div class="col"><span class="k">REPEATS</span><div class="row"><button class="btn sq" id="cRepDown">−</button><b class="mono big2" style="width:36px;text-align:center">${c.repeats}</b><button class="btn sq" id="cRepUp">+</button></div></div>
    <div class="col"><span class="k">CLIP GAIN</span><label class="slider" style="width:200px"><input type="range" id="cGain" min="-24" max="6" step="0.5" value="${c.gain_db || 0}"><em>${(c.gain_db || 0) > 0 ? "+" : ""}${c.gain_db || 0} dB</em></label></div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="cEdit">Edit in Sampler</button><button class="btn" id="cDup">Duplicate after</button></div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="cDel">Remove clip</button></div>`;
  const patch = async (body) => { S.clips = await api("PATCH", `/api/projects/${S.project.id}/clips/${cid}`, body); drawMain(); selectClip(cid); };
  $("#cRepUp").onclick = () => patch({ repeats: c.repeats + 1 });
  $("#cRepDown").onclick = () => c.repeats > 1 && patch({ repeats: c.repeats - 1 });
  let gT = null;
  $("#cGain").oninput = (e) => { e.target.nextElementSibling.textContent = `${+e.target.value > 0 ? "+" : ""}${e.target.value} dB`; clearTimeout(gT); gT = setTimeout(() => patch({ gain_db: +e.target.value }), 200); };
  $("#cEdit").onclick = () => openSampler(c.sid).catch(alertErr);
  $("#cDup").onclick = () => placeClip(c.sid, c.at + info.secs * c.repeats, c.repeats, lane);
  $("#cDel").onclick = () => removeClip(cid);
}
function showMultiSel() {
  closeSampler(); setDetailBig(false);
  const groups = selGroups(), lanes = selLanes(), sp = selSpan();
  $$(".lane").forEach((l) => l.classList.toggle("sel", lanes.includes(l.dataset.lane)));
  $("#dTitle").textContent = `${selAll().length} SELECTIONS · ${lanes.length} LANE${lanes.length > 1 ? "S" : ""}`;
  $("#dSub").textContent = "⌘-drag adds one · ⌘-click drops one · drag across lanes or shift ↑↓ for the same bars on more lanes";
  const rows = groups.map((g) => `<span class="mono">${g.lanes.map(laneTitle).join(" + ")} · ${barPos(g.t0)} → ${barPos(g.t1)} · ${rangeText(g).split(" · ")[0]}</span>`).join("");
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">${groups.length > 1 ? `${groups.length} SAMPLES` : "ONE SAMPLE · LANES ADDED UP"}</span>${rows}</div>
    <div class="col"><span class="k">&nbsp;</span>
      <button class="btn accent" id="mToSampler">${groups.length > 1 ? `Send ${groups.length} to Sampler →` : "Send to Sampler →"}</button>
      <button class="btn" id="mCopy" title="⌘C · each one onto a copy lane under its first lane">⎘ Copy to lane below</button>
      <button class="btn" id="mToRb" title="Add them to the end of the Rebuild timeline, each on its own lane (R)">→ Rebuild</button>
    </div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="mSelNone">Clear selection (Esc)</button></div>`;
  $("#mToSampler").onclick = () => grabGroups(groups).catch(alertErr);
  $("#mCopy").onclick = (e) => copySelection(e.shiftKey).catch(alertErr);
  $("#mSelNone").onclick = () => setRange(null);
  $("#mToRb").onclick = () => rbAddRange().catch(alertErr);
}
async function grabGroups(groups) {
  SPlay.stopSong();
  let last = null;
  for (const g of groups) {
    const res = await api("POST", `/api/projects/${S.project.id}/samples`, { lane: g.lanes[0], lanes: g.lanes, t0: g.t0, t1: g.t1 });
    last = res.sample.id;
  }
  SM.sid = last;
  await openSampler(last);
  if (groups.length > 1) flash(`${groups.length} samples in the Sampler`);
}
function showClipGroup() {
  const list = selClipList();
  if (!list.length) return;
  closeSampler(); setDetailBig(false);
  const lanes = [...new Set(list.map((c) => c.lane || "samples"))];
  S.sel = lanes[0];
  $$(".lane").forEach((l) => l.classList.toggle("sel", lanes.includes(l.dataset.lane)));
  const a = Math.min(...list.map((c) => c.at)), b = Math.max(...list.map((c) => { const bx = clipBoxes(c); return bx.length ? bx[bx.length - 1].b : c.at; }));
  $("#dTitle").textContent = `${list.length} CLIPS SELECTED`;
  $("#dSub").textContent = "drag one to move them all · shift-click adds or removes one";
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">SPAN</span><span class="mono big2">${barPos(a)} → ${barPos(b)}</span><span class="mono dim">${rangeText({ t0: a, t1: b }).split(" · ")[0]}</span></div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="gDup" title="⌘D">Duplicate after (⌘D)</button><button class="btn" id="gDel" title="Delete / Backspace">Delete ${list.length} clips (⌫)</button></div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="gNone">Clear selection (Esc)</button></div>`;
  $("#gDup").onclick = () => duplicateClips().catch(alertErr);
  $("#gDel").onclick = () => deleteClips().catch(alertErr);
  $("#gNone").onclick = () => { setClipSel([]); drawMain(); selectLane(lanes[0]); };
}
async function deleteClips(ids) {
  ids = ids || [...S.selClips];
  if (!ids.length) return;
  const lane = (S.clips.find((c) => c.id === ids[0]) || {}).lane || "samples";
  S.clips = (await api("POST", `/api/projects/${S.project.id}/clips/batch`, { delete: ids })).clips;
  setClipSel([]); drawMain(); selectLane(lane);
  flash(`Deleted ${ids.length} clip${ids.length === 1 ? "" : "s"}`);
}
// ⌘D: the selected clips again, right after themselves (on the next beat or bar), and select the copies
async function duplicateClips() {
  const list = selClipList();
  if (!list.length) return;
  const per = 60 / S.project.out.bpm;
  const a = Math.min(...list.map((c) => c.at)), b = Math.max(...list.map((c) => { const bx = clipBoxes(c); return bx.length ? bx[bx.length - 1].b : c.at; }));
  // short picks repeat by the beat; anything longer than two beats repeats by whole bars
  const unit = b - a > 2 * per + 1e-3 ? 4 * per : per;
  const shift = Math.max(unit, Math.ceil((b - a) / unit - 1e-3) * unit);
  const r = await api("POST", `/api/projects/${S.project.id}/clips/batch`, {
    add: list.map((c) => ({ sid: c.sid, at: c.at + shift, repeats: c.repeats, gain_db: c.gain_db || 0, lane: c.lane || "samples" })) });
  S.clips = r.clips; setClipSel(r.added); drawMain();
  if (r.added.length === 1) selectClip(r.added[0]); else showClipGroup();
}
async function clearClipLane(lane) {
  const ids = laneClips(lane).map((c) => c.id);
  if (!ids.length) return;
  if (!confirm(`Remove all ${ids.length} clip${ids.length === 1 ? "" : "s"} from this lane? (The samples stay in the Sampler.)`)) return;
  await deleteClips(ids);
}
async function removeClip(cid) {
  const lane = (S.clips.find((c) => c.id === cid) || {}).lane || "samples";
  S.clips = await api("DELETE", `/api/projects/${S.project.id}/clips/${cid}`);
  S.selClip = null; S.selClips = new Set(); drawMain(); selectLane(lane);
}
// ------------------------------------------------------------ copy lanes: a selection copied onto a lane under its stem
async function copySelection(newLane) {
  if (!S.range || S.edit) return;
  let res, n = 0;
  for (const g of selGroups()) {
    res = await api("POST", `/api/projects/${S.project.id}/copy`, { lane: g.lanes[0], lanes: g.lanes, t0: g.t0, t1: g.t1, new_lane: !!newLane && !n });
    n++;
    S.clips = res.clips; S.project.copy_lanes = res.copy_lanes;
    if (!S.lanes[res.lane]) {
      S.lanes[res.lane] = laneDefaults();
      const keep = S.lanes, names = laneNames(); S.lanes = {};
      for (const k of names) S.lanes[k] = keep[k] || laneDefaults();
      buildLanes(names); laneChanged(names[0]);
    }
    await loadClipPeaks([res.sample.id]);
  }
  setRange(null);
  S.selClip = res.clip.id; drawMain(); selectClip(res.clip.id);
  flash(`Copied to ${copyLane(res.lane).name} · drag it where you want it`);
}
function selectCopyLane(n) {
  const l = copyLane(n), st = S.lanes[n], clips = laneClips(n);
  $$(".lane").forEach((x) => x.classList.toggle("sel", x.dataset.lane === n));
  $("#dTitle").textContent = l.name.toUpperCase();
  $("#dSub").textContent = `${clips.length} cop${clips.length === 1 ? "y" : "ies"} from ${laneTitle(l.parent)}`;
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">ADD</span><span>Select part of <b>${esc(laneTitle(l.parent))}</b> and hit <b>⎘ Copy</b> (⌘C): it lands here, right under the original.<br>Shift-copy starts another copy lane.</span></div>
    <div class="col"><span class="k">EDIT</span><span>Drag a copy to move it · click it for repeats, gain, or to edit it in the Sampler · Delete removes it.</span></div>
    <div class="col dim"><span class="k">LANE</span>${st.solo ? "solo" : st.mute ? "muted" : "playing"} · ${st.gain_db > 0 ? "+" : ""}${st.gain_db} dB</div>
    <div class="col"><span class="k">&nbsp;</span><button class="btn" id="clClear" ${clips.length ? "" : "disabled"}>Clear lane</button><button class="btn" id="clDel">Delete this lane</button></div>`;
  $("#clClear").onclick = () => clearClipLane(n).catch(alertErr);
  $("#clDel").onclick = async () => {
    if (clips.length && !confirm(`Delete "${l.name}" and its ${clips.length} cop${clips.length === 1 ? "y" : "ies"}?`)) return;
    const res = await api("DELETE", `/api/projects/${S.project.id}/copy/${l.id}`);
    S.clips = res.clips; S.project.copy_lanes = res.copy_lanes;
    delete S.lanes[n];
    const names = laneNames(); buildLanes(names); laneChanged(names[0]); selectLane(l.parent in S.lanes ? l.parent : names[0]);
  };
}

// ------------------------------------------------------------ importing samples (files from Finder, or the bank)
const AUDIO_RE = /\.(wav|aiff?|flac|mp3|m4a|ogg)$/i;
const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
async function importFiles(fileList) {
  const files = [...fileList].filter((f) => AUDIO_RE.test(f.name));
  if (!files.length) { alert("Those aren't audio files (WAV, AIFF, FLAC, MP3, M4A)."); return []; }
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f, f.name));
  $("#overlay").classList.remove("hidden");
  $("#oTitle").textContent = `Importing ${files.length} sample${files.length === 1 ? "" : "s"}`;
  $("#oMsg").textContent = "reading tempo and key"; $("#oBar").style.width = "50%";
  let r;
  try { r = await api("POST", `/api/projects/${S.project.id}/samples/import`, fd); }
  finally { $("#overlay").classList.add("hidden"); }
  return afterImport(r);
}
function afterImport(r) {
  if (r.errors && r.errors.length) alert(`Some files didn't import:\n${r.errors.join("\n")}`);
  if (SM.open) { SM.list = r.samples.concat(SM.list.filter((x) => !r.samples.some((y) => y.id === x.id))); renderSampler(); }
  if (r.samples.length) flash(r.samples.length === 1 ? `Imported ${r.samples[0].label.replace("Imported ", "")}` : `Imported ${r.samples.length} samples`);
  return r.samples;
}
$("#sImport").onclick = () => $("#sFiles").click();
$("#sFiles").onchange = async (e) => {
  const got = await importFiles(e.target.files).catch((err) => { alertErr(err); return []; });
  e.target.value = "";
  if (got.length) loadSample(got[0].id).catch(alertErr);
};
// drop files onto the sampler
$("#sampler").addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); e.stopPropagation(); $("#sampler").classList.add("dropping"); } });
$("#sampler").addEventListener("dragleave", (e) => { if (e.target === $("#sampler")) $("#sampler").classList.remove("dropping"); });
$("#sampler").addEventListener("drop", async (e) => {
  $("#sampler").classList.remove("dropping");
  if (!hasFiles(e)) return;
  e.preventDefault(); e.stopPropagation();
  const got = await importFiles(e.dataTransfer.files).catch((err) => { alertErr(err); return []; });
  if (got.length) loadSample(got[0].id).catch(alertErr);
});
// the bank: everything saved to ~/Razormatic/bank (and folders you put in there)
async function openBank() {
  const r = await api("GET", "/api/bank"), sel = new Set();
  const draw = (q = "") => {
    const list = r.files.filter((f) => !q || f.path.toLowerCase().includes(q.toLowerCase()));
    $("#bkBody").innerHTML = `
      <div class="xrow"><input id="bkQ" type="text" placeholder="Search ${r.files.length} samples…" value="${esc(q)}" style="flex:1"></div>
      <div class="bklist">${list.length ? list.map((f) => `<label class="bkrow"><input type="checkbox" data-p="${esc(f.path)}"${sel.has(f.path) ? " checked" : ""}><span>${esc(f.name)}</span><em class="dim">${esc(f.folder === "." ? "" : f.folder)}</em></label>`).join("")
        : `<div class="dim" style="padding:14px 4px">${r.files.length ? "Nothing matches." : `The bank is empty. Use <b>Save to bank</b> in the Sampler, or put your own samples (and folders of them) in <span class="mono">${esc(r.folder)}</span>.`}</div>`}</div>
      <div class="xfoot"><span class="mono dim">${esc(r.folder)}</span><div class="spacer"></div><button class="btn accent xgo" id="bkGo" ${sel.size ? "" : "disabled"}>Import ${sel.size || ""}</button></div>`;
    $("#bkQ").oninput = (e) => { const v = e.target.value, pos = e.target.selectionStart; draw(v); $("#bkQ").focus(); $("#bkQ").setSelectionRange(pos, pos); };
    $$("#bkBody .bkrow input").forEach((c) => (c.onchange = () => { c.checked ? sel.add(c.dataset.p) : sel.delete(c.dataset.p); $("#bkGo").disabled = !sel.size; $("#bkGo").textContent = `Import ${sel.size || ""}`; }));
    $("#bkGo").onclick = async () => {
      $("#bankDlg").classList.add("hidden");
      const got = afterImport(await api("POST", `/api/projects/${S.project.id}/samples/import-bank`, { files: [...sel] }));
      if (S.screen === "rebuild") return rbTray();
      if (got.length) { if (!SM.open) await openSampler(got[0].id); else loadSample(got[0].id); }
    };
  };
  draw();
  $("#bankDlg").classList.remove("hidden");
}
$("#sBankOpen").onclick = () => openBank().catch(alertErr);
$("#bkClose").onclick = () => $("#bankDlg").classList.add("hidden");
$("#bankDlg").onclick = (e) => { if (e.target.id === "bankDlg") $("#bankDlg").classList.add("hidden"); };

// ------------------------------------------------------------ overview height (drag the grip under it)
const OV_MIN = 36, OV_MAX = 320, OV_DEF = 52;
function setOvHeight(px, keep = true) {
  const h = Math.round(Math.max(OV_MIN, Math.min(OV_MAX, px)));
  document.documentElement.style.setProperty("--ovh", `${h}px`);
  if (keep) { try { localStorage.setItem("razormatic.ovh", String(h)); } catch (e) {} }
  if (S.screen === "main" && S.project) drawMain();
  return h;
}
try { const v = +localStorage.getItem("razormatic.ovh"); if (v) setOvHeight(v, false); } catch (e) {}
$("#mOvGrip").addEventListener("mousedown", (e) => {
  e.preventDefault();
  const g = $("#mOvGrip"), y0 = e.clientY, h0 = $("#mOvWrap").getBoundingClientRect().height;
  g.classList.add("drag");
  let raf = 0;
  const move = (ev) => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => setOvHeight(h0 + ev.clientY - y0)); };
  const up = () => { g.classList.remove("drag"); window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
});
$("#mOvGrip").addEventListener("dblclick", () => {
  const h = $("#mOvWrap").getBoundingClientRect().height;
  setOvHeight(h > OV_DEF + 20 ? OV_DEF : 160);
});

// ------------------------------------------------------------ song sections (rekordbox-style phrases)
const SEC_COLORS = { Intro: "#5b8def", Verse: "#8b7cf6", "Pre-chorus": "#c084fc", Chorus: "#f25f5c", Bridge: "#2ec4b6",
  Instrumental: "#f4a259", Solo: "#e9c46a", Build: "#f6c445", Drop: "#ef476f", Break: "#3fa7d6", Outro: "#64748b" };
const SEC_KINDS = Object.keys(SEC_COLORS);
S.sections = [];
// where each section plays in the song, through the edit-mode arrangement (a repeated drop shows twice)
function secBlocks() {
  const o = S.project.out, segs = o.arrangement && o.arrangement.length ? o.arrangement : [[0, o.duration]];
  const out = [];
  let acc = 0;
  for (const [src, len, only] of segs) {
    if ((only && only.length) || src < -1e5) {           // a DJ intro / outro: its own block
      const prev = out[out.length - 1], name = acc < o.duration / 2 ? "DJ intro" : "DJ outro";
      if (prev && prev.si < 0 && prev.name === name && Math.abs(prev.b - acc) < 1e-3) prev.b = acc + len;
      else out.push({ a: acc, b: acc + len, si: -1, name, srcEnd: -1 });
      acc += len; continue;
    }
    S.sections.forEach((s, si) => {
      const lo = Math.max(s.t0, src), hi = Math.min(s.t1, src + len);
      if (hi - lo < 1e-3) return;
      const a = acc + lo - src, b = acc + hi - src, prev = out[out.length - 1];
      if (prev && prev.si === si && Math.abs(prev.b - a) < 1e-3 && Math.abs(prev.srcEnd - lo) < 1e-3) { prev.b = b; prev.srcEnd = hi; }
      else out.push({ a, b, si, srcEnd: hi });
    });
    acc += len;
  }
  return out;
}
function drawSections(t0, t1) {
  const wrap = $("#mSecWrap"); if (!wrap || !S.sections.length) return;
  const { ctx, w, h } = fit(layer(wrap, "s"));
  ctx.fillStyle = "#131416"; ctx.fillRect(0, 0, w, h);
  const px = (t) => ((t - t0) / (t1 - t0)) * w, blocks = secBlocks();
  ctx.font = "600 11px Inter, -apple-system, sans-serif"; ctx.textBaseline = "middle";
  for (const bl of blocks) {
    const s = bl.si < 0 ? { name: bl.name, kind: "DJ" } : S.sections[bl.si], x0 = px(bl.a), x1 = px(bl.b);
    if (x1 < 0 || x0 > w) continue;
    const c = bl.si < 0 ? "#9aa4b5" : SEC_COLORS[s.kind] || "#888";
    ctx.fillStyle = c; ctx.globalAlpha = 0.85;
    ctx.beginPath(); ctx.roundRect(x0 + 1, 2, Math.max(1, x1 - x0 - 2), h - 4, 4); ctx.fill();
    ctx.globalAlpha = 1;
    if (x1 - x0 > 24) {
      ctx.save(); ctx.beginPath(); ctx.rect(Math.max(0, x0), 0, x1 - Math.max(0, x0) - 3, h); ctx.clip();
      ctx.fillStyle = "#101114"; ctx.fillText(s.name, Math.max(0, x0) + 7, h / 2 + 0.5); ctx.restore();
    }
  }
  // the same colours as a thin band along the bottom of the overview
  const ov = $("#mOvWrap"), oc = fit(layer(ov, "sec")), dur = S.project.out.duration;
  for (const bl of blocks) {
    oc.ctx.fillStyle = bl.si < 0 ? "#9aa4b5" : SEC_COLORS[S.sections[bl.si].kind] || "#888";
    oc.ctx.fillRect((bl.a / dur) * oc.w, oc.h - 4, Math.max(1, ((bl.b - bl.a) / dur) * oc.w - 1), 4);
  }
  // auto-cues: a numbered flag at each section start (memory-cue style), [ and ] jump between them
  oc.ctx.font = "700 9px JetBrains Mono, Menlo, monospace"; oc.ctx.textBaseline = "top";
  cuePoints().forEach((c, i) => {
    const x = Math.round((c.t / dur) * oc.w), col = c.color;
    oc.ctx.fillStyle = col;
    oc.ctx.beginPath(); oc.ctx.moveTo(x, 0); oc.ctx.lineTo(x + 7, 0); oc.ctx.lineTo(x, 7); oc.ctx.closePath(); oc.ctx.fill();
    oc.ctx.fillRect(x, 0, 1, oc.h - 4);
    oc.ctx.globalAlpha = 0.9; oc.ctx.fillText(String(i + 1), x + 3, 8); oc.ctx.globalAlpha = 1;
  });
}
// ------------------------------------------------------------ auto-cues (section starts)
function cuePoints() {
  if (!S.sections || !S.sections.length) return [];
  const seen = new Set(), out = [];
  for (const bl of secBlocks()) {
    const t = Math.round(bl.a * 1000) / 1000;
    if (seen.has(t)) continue;
    seen.add(t);
    out.push({ t: bl.a, name: bl.si < 0 ? bl.name : S.sections[bl.si].name,
      color: bl.si < 0 ? "#9aa4b5" : SEC_COLORS[S.sections[bl.si].kind] || "#888" });
  }
  return out.sort((a, b) => a.t - b.t);
}
function jumpCue(dir) {
  const cues = cuePoints();
  if (!cues.length) return;
  const now = P.playing ? P.now() : P.pos;
  const c = dir > 0 ? cues.find((x) => x.t > now + 0.05) : [...cues].reverse().find((x) => x.t < now - (P.playing ? 0.6 : 0.05));
  const target = c || (dir > 0 ? cues[cues.length - 1] : cues[0]);
  P.seek(target.t).catch(() => {});
  flash(`Cue ${cues.indexOf(target) + 1} · ${target.name}`);
}

function secAt(e) {
  const r = $("#mSecWrap").getBoundingClientRect(), t = S.main.view0 + ((e.clientX - r.left) / r.width) * mainSpan();
  return { t, bl: secBlocks().find((b) => t >= b.a && t < b.b) };
}
async function saveSections(secs) {
  S.sections = await api("PUT", `/api/projects/${S.project.id}/sections`, secs);
  drawMain();
}
$("#mSecWrap").addEventListener("click", (e) => {
  const { t, bl } = secAt(e); if (!bl) return;
  if (S.edit) { S.edSel = { t0: bl.a, t1: bl.b }; drawEditSel(); showEditPanel(); return; }
  if (bl.si < 0) return flash(`${bl.name}: select it in edit mode to change or delete it`);
  openSecMenu(bl, t, e.clientX, e.clientY);
});
$("#mSecWrap").addEventListener("dblclick", (e) => {
  const { bl } = secAt(e); if (!bl || S.edit || bl.si < 0) return;
  $("#secMenu").classList.add("hidden");
  renameSection(bl.si);
});
function renameSection(si) {
  const s = S.sections[si], name = prompt("Section name", s.name);
  if (name && name.trim()) saveSections(S.sections.map((x, i) => (i === si ? { ...x, name: name.trim() } : x))).catch(alertErr);
}
function openSecMenu(bl, t, x, y) {
  const s = S.sections[bl.si], m = $("#secMenu");
  const splitAt = arrMap(snapBeat(t, 4));            // the bar you clicked, in the original track
  const canSplit = splitAt - s.t0 > 0.5 && s.t1 - splitAt > 0.5;
  m.innerHTML = `<div class="smh"><b>${esc(s.name)}</b><span class="dim">${barPos(bl.a + 1e-3)} → ${barPos(bl.b + 1e-3)}</span></div>
    <div class="smk">${SEC_KINDS.map((k) => `<button data-k="${k}" class="${k === s.kind ? "on" : ""}"><i style="background:${SEC_COLORS[k]}"></i>${k}</button>`).join("")}</div>
    <button class="smi" data-a="rename">Rename…</button>
    <button class="smi" data-a="split" ${canSplit ? "" : "disabled"}>Split at ${barPos(snapBeat(t, 4) + 1e-3)}</button>
    <button class="smi" data-a="merge" ${bl.si < S.sections.length - 1 ? "" : "disabled"}>Merge with the next section</button>
    <button class="smi" data-a="rebuild">Add it to Rebuild →</button>
    <button class="smi" data-a="select">Select it in edit mode</button>
    <button class="smi dim" data-a="redetect">Detect all sections again${S.status && S.status.structure ? " (all-in-one)" : ""}</button>
    <div class="smh dim tiny">${S.project.out.sections_by === "all-in-one" ? "Sections by all-in-one, snapped to the grid" : "Sections by Razormatic's own detection"}</div>`;
  m.style.left = `${Math.min(x, innerWidth - 270)}px`; m.style.top = `${y + 10}px`;
  m.classList.remove("hidden");
  const close = () => m.classList.add("hidden");
  const kindName = (k) => { const same = S.sections.filter((x, i) => x.kind === k && i !== bl.si).length; return same ? `${k} ${same + 1}` : k; };
  m.querySelectorAll("[data-k]").forEach((b) => (b.onclick = () => {
    const k = b.dataset.k; close();
    const auto = s.name === s.kind || s.name.startsWith(`${s.kind} `);      // only rename it if the name was automatic
    saveSections(S.sections.map((x, i) => (i === bl.si ? { ...x, kind: k, name: auto ? kindName(k) : x.name } : x))).catch(alertErr);
  }));
  m.querySelector('[data-a="rebuild"]').onclick = () => { close(); rbAddPart(bl, s.name).catch(alertErr); };
  m.querySelector('[data-a="rename"]').onclick = () => { close(); renameSection(bl.si); };
  m.querySelector('[data-a="split"]').onclick = () => {
    close();
    const secs = S.sections.flatMap((x, i) => (i === bl.si ? [{ ...x, t1: splitAt }, { ...x, t0: splitAt, name: kindName(x.kind) }] : [x]));
    saveSections(secs).catch(alertErr);
  };
  m.querySelector('[data-a="merge"]').onclick = () => {
    close();
    const secs = S.sections.filter((_, i) => i !== bl.si + 1).map((x, i) => (i === bl.si ? { ...x, t1: S.sections[bl.si + 1].t1 } : x));
    saveSections(secs).catch(alertErr);
  };
  m.querySelector('[data-a="select"]').onclick = () => { close(); if (!S.edit) setEditMode(true); S.edSel = { t0: bl.a, t1: bl.b }; drawEditSel(); showEditPanel(); };
  m.querySelector('[data-a="redetect"]').onclick = async () => {
    close();
    if (!confirm("Detect the sections again? Your section edits will be replaced.")) return;
    try {
      const { job } = await api("POST", `/api/projects/${S.project.id}/sections/redo`);
      const r = await runJob(job, "Finding the song's sections");
      S.sections = r.sections; S.project.out.sections_by = r.by; drawMain();
      flash(r.by === "all-in-one" ? `Sections from all-in-one: ${r.sections.length}` : (r.note || "Sections from Razormatic's own detection"));
    } catch (e) { alertErr(e); }
  };
}
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#secMenu") && !e.target.closest("#mSecWrap")) $("#secMenu").classList.add("hidden"); });

// ------------------------------------------------------------ top bar, status footer
function updateStatus() {
  if (!S.project || !S.project.out) return;
  const o = S.project.out, bars = Math.ceil((o.duration - o.bar1) / ((60 / o.bpm) * 4) - 1e-6);
  const n = Object.keys(S.lanes || {}).length;
  const warp = o.mode === "fixed" ? `grid locked · ${o.warp_engine}${o.warp_style ? ` · ${o.warp_style}` : ""}` : "original feel";
  $("#mStatus").textContent = `${n} lanes · ${fmtTime(o.duration)} · ${bars} bars · 44.1 kHz · ${warp}`;
}
function updateUndo() {
  const i = S.edInfo || {};
  $("#mUndo").disabled = !i.undo; $("#mRedo").disabled = !i.redo;
}
$("#mHome").onclick = () => { P.seek(0); S.main.view0 = 0; drawMain(); };
$("#mUndo").onclick = () => doEdit("undo").catch((e) => flash(e.message));
$("#mRedo").onclick = () => doEdit("redo").catch((e) => flash(e.message));

// ------------------------------------------------------------ export
const X = { what: "mix", lane: null, format: "wav24", sr: 44100, range: "all", normalize: false,
  finish: "off", bright: false, suffix: "Edit", bpm_key: true, folder: "" };
try { Object.assign(X, JSON.parse(localStorage.getItem("razormatic.export") || "{}"), { range: "all" }); } catch (e) {}
const saveX = () => { try { localStorage.setItem("razormatic.export", JSON.stringify({ ...X, lane: null })); } catch (e) {} };
function editName() {
  const o = S.project.out;
  let n = S.project.name + (X.suffix ? ` (${X.suffix})` : "");
  if (X.bpm_key) n += `${o.bpm ? ` ${+o.bpm}` : ""}${o.key ? ` ${o.key}` : ""}`;
  return n;
}
const laneTitle = (n) => (n === "mix" ? "Full track" : n === "samples" ? "Samples" : isStep(n) ? (stepLane(n) || {}).name || "Steps"
  : isCopy(n) ? (copyLane(n) || {}).name || "Copy" : n.includes(".") ? stemName(n.split(".")[1]) : stemName(n));
function exportRanges() {
  const o = S.project.out, out = [["all", "Entire song", 0, o.duration]];
  const add = (k, label, r) => r && r.t1 > r.t0 && out.push([k, `${label} · ${rangeText(r).split(" · ")[0]} from ${barPos(r.t0)}`, r.t0, r.t1]);
  add("loop", "Loop", S.loopAll);
  add("edit", "Edit selection", S.edSel);
  add("sel", "Lane selection", S.range);
  return out;
}
function openExport() {
  const lanes = Object.keys(S.lanes);
  if (!X.lane || !lanes.includes(X.lane)) X.lane = lanes[0];
  const ranges = exportRanges();
  if (!ranges.some((r) => r[0] === X.range)) X.range = "all";
  const rg = ranges.find((r) => r[0] === X.range), secs = rg[3] - rg[2];
  const o = S.project.out;
  const stemsN = lanes.filter((n) => (n !== "samples" && !isCopy(n)) || laneClips(n).length).filter((n) => !isStep(n) || (stepLane(n) || { rows: [] }).rows.length).length;
  const count = X.what === "stems" ? stemsN : 1;
  const bytes = { wav24: 3, wav16: 2, aiff: 3, flac: 1.8 }[X.format];
  const mb = (secs * X.sr * 2 * bytes * count) / 1e6;
  const card = (k, icon, title, sub) => `<button class="xcard${X.what === k ? " on" : ""}" data-what="${k}"><i>${icon}</i><span><b>${title}</b><em>${sub}</em></span></button>`;
  $("#xBody").innerHTML = `
    <div class="xsong"><div class="xicon">⇪</div><div><b>${esc(S.project.name)}</b><span class="dim">${o.bpm} BPM · ${S.project.out.key || S.project.grid.key || ""} · ${Math.ceil((o.duration - o.bar1) / ((60 / o.bpm) * 4) - 1e-6)} bars · ${lanes.length} lanes</span></div></div>
    <div class="xcards">
      ${card("mix", "∿", "Stereo mix", "As you hear it, with mute and solo")}
      ${card("stems", "☰", "All stems", `${stemsN} aligned files, same start and length`)}
      ${card("lane", "▭", "One lane", `<select id="xLane">${lanes.map((n) => `<option value="${esc(n)}"${n === X.lane ? " selected" : ""}>${esc(laneTitle(n))}</option>`).join("")}</select>`)}
    </div>
    <div class="xrow"><span>Audio format</span><select id="xFmt">
      <option value="wav24">WAV · 24-bit</option><option value="wav16">WAV · 16-bit</option><option value="aiff">AIFF · 24-bit</option><option value="flac">FLAC · 24-bit</option></select></div>
    <div class="xrow"><span>Sample rate</span><select id="xSr"><option value="44100">44.1 kHz</option><option value="48000">48 kHz</option></select></div>
    <div class="xrow"><span>Time range</span><select id="xRange">${ranges.map((r) => `<option value="${r[0]}"${r[0] === X.range ? " selected" : ""}>${esc(r[1])}</option>`).join("")}</select></div>
    ${X.what !== "stems" ? `
    <div class="xrow"><span>Finish for DJing <em class="dim">loudness + limiter, so old records sit with new ones</em></span><select id="xFinish">
      <option value="off">Off</option><option value="modern">Club · −9 LUFS</option><option value="gentle">Gentle · −12 LUFS</option></select></div>
    ${X.finish !== "off" ? `<label class="xrow"><span>Brighten an old master <em class="dim">a little top and bottom</em></span><input type="checkbox" id="xBright"${X.bright ? " checked" : ""}></label>` : ""}` : ""}
    ${X.what === "mix" ? `<div class="xrow"><span>File name</span><span class="xname"><input id="xSuffix" type="text" value="${esc(X.suffix)}" placeholder="Edit" title="In brackets after the song name">
      <label class="check"><input type="checkbox" id="xBpmKey"${X.bpm_key ? " checked" : ""}> BPM + key</label></span></div>
    <div class="xrow dim mono tiny" style="justify-content:flex-end;border-top:none;padding-top:0">${esc(editName())}.${X.format === "flac" ? "flac" : X.format === "aiff" ? "aiff" : "wav"}</div>` : ""}
    ${X.finish === "off" || X.what === "stems" ? `<label class="xrow"><span>Normalize peaks to −1 dB${X.what === "stems" ? ` <em class="dim">(same gain on every stem, so the balance stays)</em>` : ""}</span><input type="checkbox" id="xNorm"${X.normalize ? " checked" : ""}></label>` : ""}
    <div class="xrow"><span>Save to <em class="dim">blank: ~/Razormatic/exports/song · or e.g. the folder rekordbox watches</em></span><input id="xFolder" type="text" value="${esc(X.folder)}" placeholder="~/Music/Edits" style="width:240px"></div>
    <div class="xfoot"><span class="mono dim">${fmtTime(secs)} · ${mb < 1 ? mb.toFixed(2) : mb.toFixed(1)} MB${count > 1 ? ` · ${count} files + zip` : ""}</span><div class="spacer"></div><button class="btn accent xgo" id="xGo">Export</button></div>
    <div class="dim xnote">Saved to ${X.folder ? esc(X.folder) : `~/Razormatic/exports/${esc(S.project.name)}/`}${X.what === "mix" ? " · lane gain, EQ, mute and solo are applied" : " · lane gain and EQ are applied, mute and solo aren't"}</div>`;
  $("#xFmt").value = X.format; $("#xSr").value = X.sr;
  $$("#xBody .xcard").forEach((c) => (c.onclick = (e) => { if (e.target.tagName === "SELECT" || e.target.tagName === "OPTION") return; X.what = c.dataset.what; openExport(); }));
  $("#xLane").onchange = (e) => { X.lane = e.target.value; X.what = "lane"; openExport(); };
  $("#xLane").onclick = (e) => e.stopPropagation();
  $("#xFmt").onchange = (e) => { X.format = e.target.value; saveX(); openExport(); };
  $("#xSr").onchange = (e) => { X.sr = +e.target.value; saveX(); openExport(); };
  $("#xRange").onchange = (e) => { X.range = e.target.value; openExport(); };
  if ($("#xNorm")) $("#xNorm").onchange = (e) => { X.normalize = e.target.checked; saveX(); };
  if ($("#xFinish")) { $("#xFinish").value = X.finish; $("#xFinish").onchange = (e) => { X.finish = e.target.value; saveX(); openExport(); }; }
  if ($("#xBright")) $("#xBright").onchange = (e) => { X.bright = e.target.checked; saveX(); };
  if ($("#xSuffix")) $("#xSuffix").onchange = (e) => { X.suffix = e.target.value.trim(); saveX(); openExport(); };
  if ($("#xBpmKey")) $("#xBpmKey").onchange = (e) => { X.bpm_key = e.target.checked; saveX(); openExport(); };
  $("#xFolder").onchange = (e) => { X.folder = e.target.value.trim(); saveX(); openExport(); };
  $("#xGo").onclick = () => runExport(rg).catch(alertErr);
  $("#exportDlg").classList.remove("hidden");
}
async function runExport(rg) {
  const body = { what: X.what, lane: X.lane, format: X.format, sr: X.sr, normalize: X.normalize, lanes: S.lanes,
    finish: X.what === "stems" ? "off" : X.finish, bright: X.bright, suffix: X.what === "mix" ? X.suffix : "", bpm_key: X.what === "mix" && X.bpm_key,
    folder: X.folder || "" };
  saveX();
  if (X.range !== "all") { body.range = [rg[2], rg[3]]; body.range_label = `${barPos(rg[2])}-${barPos(rg[3])}`; }
  $("#exportDlg").classList.add("hidden");
  const r = await api("POST", `/api/projects/${S.project.id}/export`, body);
  let res;
  try { res = await runJob(r.job, X.what === "stems" ? "Exporting stems" : "Exporting"); }
  finally { $("#exportDlg").classList.remove("hidden"); }
  const dl = res.zip || res.files[0], name = (p) => p.split("/").pop();
  $("#xBody").innerHTML = `
    <div class="xdone"><b>Exported ${res.files.length} file${res.files.length > 1 ? "s" : ""}</b>
      <span class="mono dim">${fmtTime(res.seconds)} · ${res.sr / 1000} kHz · peak ${res.peak_db} dBFS${res.finish ? ` · ${res.finish.lufs_before} → ${res.finish.lufs_after} LUFS (${res.finish.gain_db > 0 ? "+" : ""}${res.finish.gain_db} dB)` : ""}</span>
      ${res.clipped ? `<div class="xwarn">The mix goes over 0 dB, so it's clipped. Turn some lanes down, or tick Normalize.</div>` : ""}
      <ul class="xfiles mono">${res.files.map((f) => `<li>${esc(name(f))}</li>`).join("")}</ul>
      <span class="mono dim">${esc(res.folder)}</span></div>
    <div class="xfoot"><button class="btn" id="xBack">← Export something else</button><div class="spacer"></div>
      <button class="btn" id="xReveal">Show in Finder</button>
      <a class="btn accent xgo" href="/api/exports/file?path=${encodeURIComponent(dl)}" download>Download ${res.zip ? "zip" : ""}</a></div>`;
  $("#xBack").onclick = openExport;
  $("#xReveal").onclick = () => api("POST", "/api/exports/reveal", { path: res.files[0] }).catch(alertErr);
}
$("#mExport").onclick = openExport;
$("#xClose").onclick = () => $("#exportDlg").classList.add("hidden");
$("#exportDlg").onclick = (e) => { if (e.target.id === "exportDlg") $("#exportDlg").classList.add("hidden"); };

// ------------------------------------------------------------ edit mode (rekordbox style)
// Select whole beats across every lane, then delete / cut / copy / paste / repeat them.
// The audio on disk never changes: the server keeps an arrangement, with undo.
S.edit = false; S.edSel = null; S.edInfo = { undo: 0, redo: 0, clipboard: null };
S.edge = { bars: 16, parts: "drums" };
const beatLen = () => 60 / S.project.out.bpm;
const snapBeat = (t, q) => {   // onto the grid, never finer than one beat
  const o = S.project.out, step = beatLen() * Math.max(1, q || S.quant || 1);
  return Math.max(0, Math.min(o.duration, o.bar1 + Math.round((t - o.bar1) / step) * step));
};
function setEditMode(on) {
  S.edit = on;
  $("#mEdit").classList.toggle("editing", on);
  $("#main").classList.toggle("editing", on);
  if (!on) S.edSel = null;
  else { setRange(null); if (SM.open) closeSampler(); }
  drawMain();
  if (on) showEditPanel(); else if (S.sel) selectLane(S.sel);
}
// parts of the song that are copies: a stretch of the original that already played earlier
function addedRanges() {
  const segs = (S.project && S.project.out && S.project.out.arrangement) || [];
  const seen = [], out = [];
  let acc = 0;
  for (const [src, len, only] of segs) {
    if ((only && only.length) || src < -1e5) { out.push([acc, acc + len]); acc += len; continue; }   // DJ intro / outro
    for (const [a, b] of seen) {
      const lo = Math.max(a, src), hi = Math.min(b, src + len);
      if (hi - lo > 1e-3) out.push([acc + lo - src, acc + hi - src]);
    }
    seen.push([src, src + len]);
    acc += len;
  }
  out.sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const r of out) { const m = merged[merged.length - 1]; if (m && r[0] <= m[1] + 1e-3) m[1] = Math.max(m[1], r[1]); else merged.push([...r]); }
  return merged;
}
function drawAdded() {
  let box = $("#addedBands");
  const ranges = S.edit && S.screen === "main" ? addedRanges() : [];
  if (!ranges.length) { if (box) box.remove(); return; }
  if (!box) { box = document.createElement("div"); box.id = "addedBands"; $("#lanes").appendChild(box); }
  const laneW = $("#lanes").clientWidth - 200, span = mainSpan(), h = lanesHeight();
  box.innerHTML = ranges.map(([a, b]) => {
    const l = Math.max(0, ((a - S.main.view0) / span) * laneW), r = Math.min(laneW, ((b - S.main.view0) / span) * laneW);
    return r <= 0 || l >= laneW ? "" : `<div class="added" style="left:${200 + l}px;width:${r - l}px;height:${h}px"><span>added</span></div>`;
  }).join("");
}
function drawEditSel() {
  let box = $("#editSel");
  const lanesEl = $("#lanes");
  if (!S.edit || !S.edSel || S.screen !== "main") { if (box) box.remove(); return; }
  if (!box) { box = document.createElement("div"); box.id = "editSel"; lanesEl.appendChild(box); }
  const laneW = lanesEl.clientWidth - 200, span = mainSpan(), r = S.edSel;
  const l = ((r.t0 - S.main.view0) / span) * laneW, rr = ((r.t1 - S.main.view0) / span) * laneW;
  box.style.left = `${200 + Math.max(0, l)}px`;
  box.style.width = `${Math.max(0, Math.min(laneW, rr) - Math.max(0, l))}px`;
  box.style.height = `${lanesHeight()}px`;
  box.style.display = rr < 0 || l > laneW ? "none" : "block";
  box.innerHTML = `<span>${rangeText(r).replace(" · ", "<br>")}</span>`;
}
// in edit mode a drag on any lane selects across all of them
$("#lanes").addEventListener("mousedown", (e) => {
  if (!S.edit || e.button !== 0) return;
  const wrap = e.target.closest(".canvaswrap"); if (!wrap) return;
  e.stopPropagation(); e.preventDefault();
  const rect = wrap.getBoundingClientRect(), span = mainSpan();
  const tAt = (x) => S.main.view0 + ((x - rect.left) / rect.width) * span;
  const x0 = e.clientX, a = e.shiftKey && S.edSel ? S.edSel.t0 : snapBeat(tAt(x0));
  let moved = false;
  const move = (ev) => {
    if (!moved && Math.abs(ev.clientX - x0) < 4) return;
    moved = true;
    const b = snapBeat(tAt(ev.clientX));
    S.edSel = b === a ? null : { t0: Math.min(a, b), t1: Math.max(a, b) };
    drawEditSel();
  };
  const up = (ev) => {
    window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
    if (!moved) {
      if (e.shiftKey && S.edSel) { const b = snapBeat(tAt(ev.clientX)); S.edSel = { t0: Math.min(S.edSel.t0, b), t1: Math.max(S.edSel.t1, b) }; }
      else { S.edSel = null; P.seek(snapBeat(tAt(ev.clientX), 1)); }
    }
    drawEditSel(); showEditPanel();
  };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
}, true);
function showEditPanel() {
  if (!S.edit) return;
  const o = S.project.out, r = S.edSel, per = beatLen(), info = S.edInfo;
  const hasStems = !!(o.stems && o.stems.length);
  if (!hasStems && S.edge.parts !== "all") S.edge.parts = "all";
  const bars = (t) => `${+(t / (4 * per)).toFixed(2)} bars`;
  $("#dTitle").textContent = "EDIT MODE";
  $("#dSub").textContent = "drag across the lanes to select whole beats · shift-click extends · edits move every lane together";
  const pads = [1, 2, 4, 8, 16, 32, 64, 128].map((b) => `<button class="bsel${r && Math.abs((r.t1 - r.t0) / per - b) < 0.01 ? " on" : ""}" data-beats="${b}"><b>${b}</b><span>BEAT${b > 1 ? "S" : ""}</span></button>`).join("");
  const dis = r ? "" : "disabled";
  $("#dBody").innerHTML = `
    <div class="col"><span class="k">SELECTION</span>${r ? `<span class="mono big2">${rangeText(r)}</span><span class="mono dim">from ${barPos(r.t0)}</span>` : `<span class="dim">none · paste goes in at ${barPos(snapBeat(P.now(), 1))}</span>`}</div>
    <div class="col"><span class="k">BEAT SELECT · from ${r ? "the selection" : "the playhead"}</span><div class="bselgrid">${pads}</div></div>
    <div class="col"><span class="k">EDIT</span>
      <div class="row"><button class="btn" id="eCopy" ${dis} title="⌘C">Copy</button><button class="btn" id="eCut" ${dis} title="⌘X">Cut</button><button class="btn" id="eDel" ${dis} title="Delete">Delete</button>
        <button class="btn" id="ePaste" ${info.clipboard ? "" : "disabled"} title="⌘V: insert at the playhead">Paste${info.clipboard ? ` · ${bars(info.clipboard)}` : ""}</button></div>
      <div class="row"><span class="dim" style="width:52px">Repeat</span>${[1, 2, 4].map((n) => `<button class="btn eRep" data-n="${n}" ${dis} title="${n === 1 ? "⌘D: " : ""}insert ${n} cop${n === 1 ? "y" : "ies"} right after">×${n}</button>`).join("")}</div>
    </div>
    <div class="col"><span class="k">DJ INTRO / OUTRO · from the groove's own stems</span>
      <div class="row"><select id="eEdgeBars" title="How long">${[4, 8, 16, 32].map((b) => `<option value="${b}"${b === S.edge.bars ? " selected" : ""}>${b} bars</option>`).join("")}</select>
        <select id="eEdgeParts" title="What plays in it">${[["drums", "Drums"], ["drums+bass", "Drums + bass"], ["all", "Whole mix"]].map(([v, l]) => `<option value="${v}"${v === S.edge.parts ? " selected" : ""}${v !== "all" && !hasStems ? " disabled" : ""}>${l}</option>`).join("")}</select></div>
      <div class="row"><button class="btn" id="eIntro" title="Before bar 1: the first groove section, looped">+ Intro</button><button class="btn" id="eOutro" title="After the last groove section, looped from its end">+ Outro</button></div></div>
    <div class="col"><span class="k">HISTORY</span>
      <div class="row"><button class="btn" id="eUndo" ${info.undo ? "" : "disabled"} title="⌘Z">↶ Undo</button><button class="btn" id="eRedo" ${info.redo ? "" : "disabled"} title="⇧⌘Z">↷ Redo</button></div>
      <span class="mono dim">song ${bars(o.duration - o.bar1)} · ${fmtTime(o.duration)}</span></div>`;
  $$("#dBody .bsel").forEach((b) => (b.onclick = () => {
    const start = r ? r.t0 : snapBeat(P.now(), 1);
    S.edSel = { t0: start, t1: Math.min(o.duration, start + +b.dataset.beats * per) };
    drawEditSel(); showEditPanel();
  }));
  const go = (op, extra) => doEdit(op, extra).catch(alertErr);
  if (r) {
    $("#eCopy").onclick = () => go("copy"); $("#eCut").onclick = () => go("cut"); $("#eDel").onclick = () => go("delete");
    $$(".eRep").forEach((b) => (b.onclick = () => go("repeat", { times: +b.dataset.n })));
  }
  if (info.clipboard) $("#ePaste").onclick = () => go("paste");
  $("#eEdgeBars").onchange = (e) => { S.edge.bars = +e.target.value; };
  $("#eEdgeParts").onchange = (e) => { S.edge.parts = e.target.value; };
  $("#eIntro").onclick = () => go("intro", { times: S.edge.bars, parts: S.edge.parts });
  $("#eOutro").onclick = () => go("outro", { times: S.edge.bars, parts: S.edge.parts });
  if (info.undo) $("#eUndo").onclick = () => go("undo");
  if (info.redo) $("#eRedo").onclick = () => go("redo");
}
const fmtTime = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
async function doEdit(op, extra = {}) {
  const r = S.edSel, at = snapBeat(P.now(), 1);
  if (["copy", "cut", "delete", "repeat"].includes(op) && !r) return;
  if ((op === "intro" || op === "outro") && P.playing) { P.stop(); updatePlayButtons(); }
  const st = await api("POST", `/api/projects/${S.project.id}/edit`, { op, a: r && r.t0, b: r && r.t1, at, ...extra });
  S.edInfo = { undo: st.undo, redo: st.redo, clipboard: st.clipboard };
  if (op === "copy") { flash(`Copied ${rangeText(r).split(" · ")[0]}`); updateUndo(); return showEditPanel(); }
  // the song changed: lanes, clips, steps and length all come back from the server
  S.project.out = st.out; S.clips = st.clips; S.steps = st.steps;
  P.dur = st.out.duration;
  if (S.loopAll || S.looping) { S.looping = false; setLoopAll(null); P.setLoop(null); }
  if (op === "delete" || op === "cut") S.edSel = null;
  else if (op === "paste") S.edSel = { t0: at, t1: at + st.clipboard };
  else if (op === "undo" || op === "redo") S.edSel = null;
  else if (st.added) S.edSel = { t0: st.added[0], t1: st.added[1] };
  const o = st.out, names = laneNames();
  const keep = S.lanes; S.lanes = {};
  for (const n of names) S.lanes[n] = keep[n] || laneDefaults();
  await loadClipPeaks();
  buildLanes(names); laneChanged(names[0]);
  if (P.fallback) { const a = $("#fallbackAudio"), t = a.currentTime, was = P.playing; a.src = `/api/projects/${S.project.id}/arranged.wav?v=${Date.now()}`; a.currentTime = Math.min(t, o.duration); if (was) a.play(); }
  S.main.view0 = Math.min(S.main.view0, Math.max(0, o.duration - mainSpan()));
  drawMain(); showEditPanel(); updateStatus(); updateUndo();
  flash({ delete: "Deleted", cut: "Cut", paste: "Pasted", repeat: "Repeated", undo: "Undone", redo: "Redone",
    intro: `Added a ${extra.times}-bar intro`, outro: `Added a ${extra.times}-bar outro` }[op]);
}
function flash(msg) {
  let f = $("#flash");
  if (!f) { f = document.createElement("div"); f.id = "flash"; document.body.appendChild(f); }
  f.textContent = msg; f.classList.add("on");
  clearTimeout(f._t); f._t = setTimeout(() => f.classList.remove("on"), 1100);
}
$("#mEdit").onclick = () => setEditMode(!S.edit);

// ------------------------------------------------------------ drum step lanes
// A 16th-note pattern of samples (1, 2 or 4 bars) repeated over a stretch of bars.
// The lane shows the stretch and its hits; the step editor opens in the bottom panel.
const STEPS = 16;
S.steps = [];
const stepGeo = () => { const o = S.project.out, per = 60 / o.bpm; return { o, six: per / 4, bar: per * 4 }; };
function stepHits(lane) {   // per row: [[t, vel], ...]   (same maths as steps.py)
  const { o, six, bar } = stepGeo();
  return lane.rows.map((r) => {
    const hits = [];
    if (r.mute) return hits;
    for (let b = lane.start; b < lane.end; b++) {
      const pb = (b - lane.start) % lane.bars;
      for (let s = 0; s < STEPS; s++) {
        const v = r.steps[pb * STEPS + s];
        if (v > 0) hits.push([o.bar1 + b * bar + s * six + (s % 2 ? lane.swing * six : 0), v]);
      }
    }
    return hits;
  });
}
function drawStepLane(canvas, t0, t1, o, off, lane) {
  const { ctx, w, h } = fit(canvas);
  if (!lane) return;
  const strip = 16, px = (t) => ((t - t0) / (t1 - t0)) * w, { six, bar } = stepGeo();
  ctx.fillStyle = "#26282d"; ctx.fillRect(0, 0, w, h);
  const bars = (t1 - t0) / bar, every = bars > 64 ? 8 : bars > 24 ? 4 : 1;
  for (let b = Math.floor((t0 - o.bar1) / bar); b <= Math.ceil((t1 - o.bar1) / bar); b++) {
    if (b % every) continue;
    ctx.fillStyle = "rgba(255,255,255,.06)"; ctx.fillRect(Math.round(px(o.bar1 + b * bar)), 0, 1, h);
  }
  const color = off ? "#5b5e64" : LANE_COLORS.steps;
  // one block per pattern repeat, like looped clips in Ableton
  for (let b = lane.start; b < lane.end; b += lane.bars) {
    const x0 = px(o.bar1 + b * bar), x1 = px(Math.min(o.duration, o.bar1 + Math.min(lane.end, b + lane.bars) * bar));
    if (x1 < 0 || x0 > w) continue;
    ctx.globalAlpha = b === lane.start ? 1 : 0.82;
    ctx.fillStyle = color; ctx.fillRect(x0, 0, x1 - x0, h);
    ctx.fillStyle = "rgba(0,0,0,.18)"; ctx.fillRect(x0, 0, x1 - x0, strip);
    ctx.fillStyle = "rgba(0,0,0,.35)"; ctx.fillRect(x0, 0, 1, h);
    ctx.globalAlpha = 1;
    if (x1 - x0 > 30) {
      ctx.save(); ctx.beginPath(); ctx.rect(x0, 0, x1 - x0, strip); ctx.clip();
      ctx.fillStyle = "rgba(17,18,20,.9)"; ctx.font = "600 11px Inter, -apple-system, sans-serif";
      ctx.fillText(b === lane.start ? lane.name : "↻", x0 + 5, 12); ctx.restore();
    }
  }
  const rows = lane.rows.length;
  if (!rows) {
    const x = Math.max(6, px(o.bar1 + lane.start * bar) + 6);
    ctx.fillStyle = "rgba(17,18,20,.8)"; ctx.font = "12px Inter, -apple-system, sans-serif";
    ctx.fillText("Click to edit steps · drag samples here to add rows", x, Math.min(h - 6, strip + 18));
    return;
  }
  const top = strip + 3, rh = Math.max(1.5, (h - top - 3) / rows), hw = Math.max(2, (six / (t1 - t0)) * w * 0.7);
  stepHits(lane).forEach((hits, ri) => {
    const y = top + ri * rh;
    for (const [t, v] of hits) {
      const x = px(t);
      if (x < -hw || x > w) continue;
      ctx.fillStyle = `rgba(17,18,20,${0.35 + 0.6 * v})`;
      ctx.fillRect(x, y, hw, Math.max(1, rh - 1));
    }
  });
}
// Edits go to the server one at a time, in order, and only the newest answer is applied,
// so quick clicks never land out of order.
async function saveStepLane(lane, patch, now) {
  Object.assign(lane, patch);
  drawMain();
  clearTimeout(lane._t);
  lane._pending = Object.assign(lane._pending || {}, patch);
  const go = () => {
    const body = lane._pending; lane._pending = null;
    if (!body) return lane._q;
    const seq = (lane._seq = (lane._seq || 0) + 1);
    lane._q = (lane._q || Promise.resolve()).catch(() => {}).then(async () => {
      const fresh = await api("PATCH", `/api/projects/${S.project.id}/steps/${lane.id}`, body);
      if (seq === lane._seq && !lane._pending) { const { _t, _q, _seq, _pending, ...keep } = fresh; Object.assign(lane, keep); drawMain(); }
      return fresh;
    });
    return lane._q;
  };
  if (now) return go();
  lane._t = setTimeout(() => go().catch(alertErr), 120);
}
function attachStepLane(wrap, n) {
  const edgeAt = (lane, x, rect) => {
    const { o, bar } = stepGeo(), span = mainSpan();
    const xs = (b) => rect.left + ((Math.min(o.duration, o.bar1 + b * bar) - S.main.view0) / span) * rect.width;
    if (Math.abs(x - xs(lane.start)) < 6) return "start";
    if (Math.abs(x - xs(lane.end)) < 6) return "end";
    return x > xs(lane.start) && x < xs(lane.end) ? "body" : null;
  };
  wrap.addEventListener("mousemove", (e) => {
    const lane = stepLane(n); if (!lane) return;
    const k = edgeAt(lane, e.clientX, wrap.getBoundingClientRect());
    wrap.style.cursor = k === "start" || k === "end" ? "ew-resize" : k === "body" ? "grab" : "";
  });
  wrap.addEventListener("mousedown", (e) => {
    if (e.button !== 0) return;
    const lane = stepLane(n); if (!lane) return;
    const rect = wrap.getBoundingClientRect(), span = mainSpan(), { o, bar } = stepGeo();
    const kind = edgeAt(lane, e.clientX, rect), x0 = e.clientX, s0 = lane.start, e0 = lane.end;
    const total = Math.max(1, Math.ceil((o.duration - o.bar1) / bar - 1e-6));
    let moved = false;
    const move = (ev) => {
      if (!kind || (!moved && Math.abs(ev.clientX - x0) < 3)) return;
      moved = true;
      const db = Math.round((((ev.clientX - x0) / rect.width) * span) / bar);
      if (kind === "start") lane.start = Math.max(0, Math.min(e0 - 1, s0 + db));
      else if (kind === "end") lane.end = Math.max(s0 + 1, Math.min(total, e0 + db));
      else { const d = Math.max(-s0, Math.min(total - e0, db)); lane.start = s0 + d; lane.end = e0 + d; }
      drawMain();
    };
    const up = async () => {
      window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
      if (moved) { await saveStepLane(lane, { start: lane.start, end: lane.end }, true); if (S.sel === n) renderStepRange(lane); }
      else { P.seek(S.main.view0 + ((e.clientX - rect.left) / rect.width) * span); if (S.sel !== n) selectLane(n); }
    };
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  });
  wrap.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("text/x-sid") || hasFiles(e)) { e.preventDefault(); e.stopPropagation(); wrap.classList.add("dropping"); } });
  wrap.addEventListener("dragleave", () => wrap.classList.remove("dropping"));
  wrap.addEventListener("drop", async (e) => {
    const raw = e.dataTransfer.getData("text/x-sid");
    wrap.classList.remove("dropping");
    if (!raw && hasFiles(e)) {
      e.preventDefault(); e.stopPropagation();
      try { const got = await importFiles(e.dataTransfer.files); await addStepRows(stepLane(n), got.map((x) => x.id)); } catch (err) { alertErr(err); }
      return;
    }
    if (!raw) return;
    e.preventDefault();
    try { await addStepRows(stepLane(n), [await resolveDropSid(raw)]); } catch (err) { alertErr(err); }
  });
}
function setDetailBig(on) {
  const d = $("#detail"), was = d.classList.contains("big");
  d.classList.toggle("big", on); $("#dBody").classList.toggle("stepsed", on && !SM.open);
  if (was !== on) requestAnimationFrame(drawMain);
}
async function newStepLane() {
  const r = await api("GET", `/api/projects/${S.project.id}/samples`);
  // start with the sampler's pads as rows (a kit you sliced), if there are any
  const rows = r.pads.filter(Boolean).slice(0, 8).map(padRow);
  const lane = await api("POST", `/api/projects/${S.project.id}/steps`, rows.length ? { rows } : {});
  S.steps.push(lane);
  const n = `steps:${lane.id}`;
  S.lanes[n] = laneDefaults();
  buildLanes(Object.keys(S.lanes)); laneChanged(n);
  selectLane(n);
  requestAnimationFrame(() => $("#lanes").scrollTop = $("#lanes").scrollHeight);
}
const padRow = (p) => ({ sid: p.sid, params: p.params, name: p.name, steps: [] });
const rowKey = (r) => `${r.sid}|${r.params ? JSON.stringify([r.params.start, r.params.end]) : ""}`;
async function addStepRows(lane, items) {   // items: sample ids, or rows (from pads)
  if (!lane) return;
  const add = items.map((x) => (typeof x === "string" ? { sid: x, steps: [] } : x)).filter((x) => !lane.rows.some((r) => rowKey(r) === rowKey(x)));
  const rows = lane.rows.concat(add);
  await saveStepLane(lane, { rows }, true);
  if (S.sel === `steps:${lane.id}`) selectStepLane(S.sel);
}
const SE = { n: null, cells: [], col: -1, list: [] };
async function selectStepLane(n) {
  const lane = stepLane(n); if (!lane) return;
  $$(".lane").forEach((l) => l.classList.toggle("sel", l.dataset.lane === n));
  setDetailBig(true);
  try { SE.list = (await api("GET", `/api/projects/${S.project.id}/samples`)).samples; } catch (e) { SE.list = []; }
  if (S.sel !== n) return;                 // another lane was picked while that loaded
  SE.n = n; SE.col = -1;
  $("#dTitle").textContent = `STEPS · ${lane.name.toUpperCase()}`;
  $("#dSub").textContent = "click steps on / off · drag to paint · shift-click sets velocity · drag the lane's ends to change where it plays";
  // names without the song name in front, so "drums 2.1 03" fits
  const short = shortName;
  const opts = (sel) => SE.list.map((x) => `<option value="${x.id}"${x.id === sel ? " selected" : ""}>${esc(short(x.name))}</option>`).join("");
  const N = lane.bars * STEPS;
  const cells = (r, ri) => Array.from({ length: N }, (_, i) => {
    const v = r.steps[i] || 0;
    return `<div class="cell${i % 4 === 0 ? " beat" : ""}${Math.floor(i / 16) % 2 ? " odd" : ""}${v ? " on" : ""}" data-r="${ri}" data-i="${i}"><i style="height:${Math.round(v * 100)}%"></i></div>`;
  }).join("");
  $("#dBody").innerHTML = `
    <div class="sehead">
      <input id="seName" class="sname" type="text" spellcheck="false" value="${esc(lane.name)}">
      <span class="k">PATTERN</span><div class="seg">${[1, 2, 4].map((b) => `<button class="btn sq${lane.bars === b ? " on" : ""}" data-bars="${b}">${b}</button>`).join("")}</div><span class="dim">bar${lane.bars > 1 ? "s" : ""}</span>
      <span class="k">SWING</span><label class="slider" style="width:130px"><input type="range" id="seSwing" min="0" max="0.75" step="0.01" value="${lane.swing}"><em>${Math.round(lane.swing * 100)}%</em></label>
      <span class="k">PLAYS</span><span id="seRange" class="mono"></span>
      <button class="btn" id="seFromHere" title="Start at the bar the playhead is in">From playhead</button>
      <button class="btn" id="seWhole">Whole track</button>
      <div class="spacer"></div>
      <select id="seAdd"><option value="">+ Row…</option>${opts("")}</select>
      <button class="btn" id="sePads" title="Add a row for each sampler pad">Rows from pads</button>
      <button class="btn" id="seClear">Clear</button>
      <button class="btn" id="seDel">Delete lane</button>
    </div>
    <div class="segrid" id="seGrid">${lane.rows.length ? lane.rows.map((r, ri) => `
      <div class="srow${r.mute ? " muted" : ""}" data-r="${ri}">
        <div class="shd">
          <button class="aud" title="Hear it">▶</button>
          <select class="ssid">${r.params ? `<option value="" selected>${esc(short(r.name) || "pad slice")}</option>` : ""}${opts(r.params ? "" : r.sid)}</select>
          <button class="ms rmute${r.mute ? " on" : ""}" title="Mute this row">M</button>
          <button class="ms rchoke${r.choke ? " on" : ""}" title="Choke: a hit stops when the next one lands (hats, kicks). Off lets them ring over each other.">C</button>
          <input class="rgain" type="range" min="-24" max="6" step="0.5" value="${r.gain_db}" title="row gain ${r.gain_db} dB · double-click resets">
          <button class="rdel" title="Remove row">✕</button>
        </div>
        <div class="cells" style="grid-template-columns:repeat(${N},1fr)">${cells(r, ri)}</div>
      </div>`).join("") : `<div class="dim seempty">No rows yet. Add one with <b>+ Row</b>, use <b>Rows from pads</b> after slicing a kit in the Sampler, or drag a sample from the Sampler's list onto this lane.</div>`}
    </div>`;
  SE.cells = $$("#seGrid .cell");
  renderStepRange(lane);
  const save = (patch, now) => saveStepLane(lane, patch, now);
  const redo = async (patch) => { await save(patch, true); selectStepLane(n); };
  $("#seName").onchange = async (e) => {
    await save({ name: e.target.value }, true);
    $(`.lane[data-lane="${n}"] .lt`).textContent = lane.name;
    $("#dTitle").textContent = `STEPS · ${lane.name.toUpperCase()}`;
  };
  $$("[data-bars]").forEach((b) => (b.onclick = () => redo({ bars: +b.dataset.bars })));
  $("#seSwing").oninput = (e) => { e.target.nextElementSibling.textContent = `${Math.round(e.target.value * 100)}%`; save({ swing: +e.target.value }); };
  $("#seFromHere").onclick = () => {
    const { o, bar } = stepGeo(), b = Math.max(0, Math.floor((P.now() - o.bar1) / bar + 1e-6)), len = lane.end - lane.start;
    const total = Math.max(1, Math.ceil((o.duration - o.bar1) / bar - 1e-6));
    redo({ start: Math.min(b, total - 1), end: Math.min(total, b + Math.max(len, lane.bars)) });
  };
  $("#seWhole").onclick = () => redo({ start: 0, end: 100000 });
  $("#seAdd").onchange = (e) => e.target.value && addStepRows(lane, [e.target.value]);
  $("#sePads").onclick = async () => {
    const r = await api("GET", `/api/projects/${S.project.id}/samples`);
    const pads = r.pads.filter(Boolean).map(padRow);
    if (!pads.length) return alert("No pads yet. In the Sampler, slice a sample (Transients, 1/4 …) or assign samples to pads first.");
    addStepRows(lane, pads);
  };
  $("#seClear").onclick = () => redo({ rows: lane.rows.map((r) => ({ ...r, steps: [] })) });
  $("#seDel").onclick = async () => {
    if (!confirm(`Delete the step lane "${lane.name}"?`)) return;
    S.steps = await api("DELETE", `/api/projects/${S.project.id}/steps/${lane.id}`);
    delete S.lanes[n];
    buildLanes(Object.keys(S.lanes)); laneChanged(Object.keys(S.lanes)[0]);
    selectLane(Object.keys(S.lanes)[0]);
  };
  // per row
  $$("#seGrid .srow").forEach((row) => {
    const ri = +row.dataset.r, r = lane.rows[ri];
    const rows = () => lane.rows.map((x, i) => (i === ri ? { ...x } : x));
    row.querySelector(".aud").onclick = () => {
      Sound.once({ step: [lane.id, ri] }, `/api/projects/${S.project.id}/steps/${lane.id}/rows/${ri}/audio?v=${Date.now()}`).catch(alertErr);
    };
    row.querySelector(".ssid").onchange = (e) => { if (!e.target.value) return; r.sid = e.target.value; delete r.params; delete r.name; save({ rows: rows() }); };
    row.querySelector(".rmute").onclick = (e) => { r.mute = !r.mute; e.target.classList.toggle("on", r.mute); row.classList.toggle("muted", r.mute); save({ rows: rows() }); };
    row.querySelector(".rchoke").onclick = (e) => { r.choke = !r.choke; e.target.classList.toggle("on", r.choke); save({ rows: rows() }); };
    const g = row.querySelector(".rgain");
    g.oninput = () => { r.gain_db = +g.value; g.title = `row gain ${r.gain_db} dB · double-click resets`; save({ rows: rows() }); };
    g.ondblclick = () => { g.value = 0; g.oninput(); };
    row.querySelector(".rdel").onclick = () => redo({ rows: lane.rows.filter((_, i) => i !== ri) });
  });
  // steps: click toggles, drag paints the same value, shift-click steps the velocity down
  const setCell = (el, v) => {
    const r = lane.rows[+el.dataset.r], i = +el.dataset.i;
    r.steps[i] = v; el.classList.toggle("on", v > 0); el.firstChild.style.height = `${Math.round(v * 100)}%`;
  };
  $("#seGrid").onmousedown = (e) => {
    const el = e.target.closest(".cell"); if (!el || e.button !== 0) return;
    e.preventDefault();
    const r = lane.rows[+el.dataset.r], cur = r.steps[+el.dataset.i] || 0;
    const paint = e.shiftKey ? (cur >= 0.95 ? 0.66 : cur >= 0.6 ? 0.33 : 1) : cur > 0 ? 0 : 1;
    setCell(el, paint);
    const over = (ev) => { const c = ev.target.closest && ev.target.closest(".cell"); if (c && !e.shiftKey) setCell(c, paint); };
    const up = () => {
      $("#seGrid").removeEventListener("mouseover", over); window.removeEventListener("mouseup", up);
      save({ rows: lane.rows.map((x) => ({ ...x })) });
    };
    $("#seGrid").addEventListener("mouseover", over); window.addEventListener("mouseup", up);
  };
  $("#seGrid").ondragover = (e) => { if (e.dataTransfer.types.includes("text/x-sid") || hasFiles(e)) { e.preventDefault(); e.stopPropagation(); } };
  $("#seGrid").ondrop = async (e) => {
    const raw = e.dataTransfer.getData("text/x-sid");
    if (!raw && hasFiles(e)) {
      e.preventDefault(); e.stopPropagation();
      try { const got = await importFiles(e.dataTransfer.files); await addStepRows(lane, got.map((x) => x.id)); } catch (err) { alertErr(err); }
      return;
    }
    if (!raw) return; e.preventDefault(); addStepRows(lane, [await resolveDropSid(raw)]);
  };
}
function renderStepRange(lane) {
  const el = $("#seRange"); if (!el) return;
  const n = lane.end - lane.start;
  el.textContent = `bar ${lane.start + 1} → ${lane.end + 1} · ${n} bar${n === 1 ? "" : "s"}${n % lane.bars ? "" : ` · ${n / lane.bars}×`}`;
}
function stepPlayhead(t) {   // light up the column that's playing
  if (!SE.n || S.sel !== SE.n || !SE.cells.length) return;
  const lane = stepLane(SE.n); if (!lane) return;
  const { o, six, bar } = stepGeo(), b = Math.floor((t - o.bar1) / bar);
  let col = -1;
  if (P.playing && b >= lane.start && b < lane.end) col = ((b - lane.start) % lane.bars) * STEPS + Math.floor((t - o.bar1 - b * bar) / six);
  if (col === SE.col) return;
  SE.col = col;
  for (const c of SE.cells) c.classList.toggle("now", +c.dataset.i === col);
}
$("#mSteps").onclick = () => newStepLane().catch(alertErr);

// ------------------------------------------------------------ sampler
const SDEF = { start: 0, end: null, fade_in: 0.002, fade_out: 0.005, pitch: 0, mode: "repitch", reverse: false,
  gain_db: 0, normalize: false, hp: 0, lp: 0, attack: 0, decay: 0, sustain: 1, release: 0, loop: false, stretch: 1 };
// Sampler preview. With an audio device it plays through the same engine as the lanes;
// without one (browser playback) it falls back to Web Audio.
const SPlay = {
  ctx: null, buf: null, src: null, t0: 0, loop: false, playing: false, dur: 0,
  region: null,                    // the highlighted part it's looping, { a, b } in sample seconds (null: the whole sample)
  // highlighted a part: loop just that. Cleared it while it played: back to the whole sample (or stop, if that doesn't loop)
  selChanged() {
    if (SM.sel) this.play();
    else if (this.playing && this.region) { if (this.loop) this.play(); else this.stop(); }
  },
  body(more) { return { project: S.project.id, sid: SM.sid, loop: this.loop || !!this.region, ...(this.region ? { sel: [this.region.a, this.region.b] } : {}), ...more }; },
  engine() { return !P.fallback; },
  stopSong() { if (P.playing) { P.stop(); updatePlayButtons(); } },
  async load(url) {
    if (this.engine()) {                             // the engine renders it itself
      if (this.playing) { if (this.loop || this.region) this.carry(); else this.play(); }
      return;
    }
    this.ctx = this.ctx || new (window.AudioContext || window.webkitAudioContext)();
    const ab = await (await fetch(url, { cache: "no-store" })).arrayBuffer();
    this.buf = await this.ctx.decodeAudioData(ab);
    if (this.playing) this.play();
  },
  play() {
    if (!SM.sid) return;
    Sound.only("sample");
    this.region = SM.sel ? { ...SM.sel } : null;
    if (this.engine()) {
      this.playing = true; this.t0 = performance.now() / 1000;
      $("#sPlay").textContent = "■ Stop";
      api("POST", "/api/player/preview", this.body())
        .then((st) => { if (st.preview) { this.dur = st.preview.len; this.t0 = performance.now() / 1000; } })
        .catch((e) => { this.stop(); alertErr(e); });
      return;
    }
    if (!this.buf) return;
    const region = this.region;
    this.stop(true);
    this.region = region;
    this.ctx.resume();
    const src = this.ctx.createBufferSource();
    src.buffer = this.buf; src.loop = this.loop || !!region; src.connect(this.ctx.destination);
    let from = 0;
    this.dur = this.buf.duration;
    if (region) {                              // where the highlighted part is in the rendered sample
      const p = sp(), s0 = p.start || 0, len = (p.end || sDur()) - s0, f = (t) => Math.max(0, Math.min(1, (t - s0) / len));
      let x = f(region.a), y = f(region.b);
      if (p.reverse) [x, y] = [1 - y, 1 - x];
      if (y - x > 1e-4) { src.loopStart = from = x * this.buf.duration; src.loopEnd = y * this.buf.duration; this.dur = src.loopEnd - from; }
    }
    src.onended = () => { if (this.src === src) { this.playing = false; this.src = null; $("#sPlay").textContent = "▶ Preview"; } };
    src.start(0, from); this.src = src; this.t0 = this.ctx.currentTime; this.playing = true;
    $("#sPlay").textContent = "■ Stop";
  },
  // the loop that's sounding becomes this sample, without a gap or a jump
  async carry() {
    this.playing = true; $("#sPlay").textContent = "■ Stop";
    const st = await api("POST", "/api/player/preview", this.body({ carry: true })).catch(() => null);
    if (!this.playing) return;
    if (!st || !st.preview) { this.playing = false; $("#sPlay").textContent = "▶ Preview"; return; }
    this.dur = st.preview.len; this.t0 = performance.now() / 1000 - st.preview.pos;
  },
  stop(quiet) {
    if (this.engine()) { if (this.playing) api("POST", "/api/player/preview", { stop: true }).catch(() => {}); }
    else if (this.src) { const s = this.src; this.src = null; try { s.stop(); } catch (e) {} }
    this.playing = false; this.region = null;
    if (!quiet) $("#sPlay").textContent = "▶ Preview";
  },
  setLoop(on) {
    this.loop = on;
    if (this.region) return;                   // a highlighted part loops either way
    if (this.engine()) { if (this.playing) api("POST", "/api/player/preview", { loop: on }).catch(() => {}); }
    else if (this.src) this.src.loop = on;
  },
  frac() {
    if (!this.playing) return null;
    if (this.engine()) {
      if (!this.dur) return 0;
      const t = performance.now() / 1000 - this.t0;
      if (!this.loop && !this.region && t >= this.dur) { this.playing = false; $("#sPlay").textContent = "▶ Preview"; return null; }
      return this.loop || this.region ? (t % this.dur) / this.dur : t / this.dur;
    }
    if (!this.buf) return null;
    const t = this.ctx.currentTime - this.t0, d = this.dur || this.buf.duration;
    return this.loop || this.region ? (t % d) / d : Math.min(1, t / d);
  },
};

const SM = { open: false, sid: null, data: null, list: [], pads: [], params: {}, saveT: null, busy: false };
const sp = () => Object.assign({}, SDEF, SM.params);
const sUrl = (f) => `/api/projects/${S.project.id}/file/samples/${f}?v=${Date.now()}`;

async function openSampler(sid) {
  if (S.loaded !== S.project.id) await showMain();   // the sampler leans on the song's lanes and clips
  if (P.which === "rebuild") await P.load("mix");
  setScreen("samp"); steps(4);
  SM.open = true;
  await loadLib();
  const r = await api("GET", `/api/projects/${S.project.id}/samples`);
  SM.list = r.samples; SM.pads = r.pads;
  if (sid || SM.sid || SM.list[0]) await loadSample(sid || (SM.list.some((x) => x.id === SM.sid) ? SM.sid : SM.list[0].id));
  else { SM.sid = null; SM.data = null; renderSampler(); }
  renderHarvest();
  requestAnimationFrame(() => { drawSampleWave(); drawCtx(); });
}
// leaving the Sampler tab happens through setScreen; this only stops the preview
function closeSampler() {
  if (!SM.open || S.screen === "samp") return;
  SM.open = false; SPlay.stop();
}
async function grabToSampler(r) {
  SPlay.stopSong();            // the song stops when a sample comes into the sampler
  const res = await api("POST", `/api/projects/${S.project.id}/samples`, { lane: r.lane, t0: r.t0, t1: r.t1 });
  SM.sid = res.sample.id;
  await openSampler(res.sample.id);
}
async function loadSample(sid, from) {            // from: the harvest find it was kept from
  if (SM.saveNow) await SM.saveNow().catch(alertErr);       // a change still waiting to be saved
  const d = await api("GET", `/api/projects/${S.project.id}/samples/${sid}`);
  if (SM.sid !== sid) SM.view = null;
  // kept while it's sounding: don't cut it. A loop carries on as the new sample, a hit rings out
  const live = !!from && AU.it === from && !AU.audio && SPlay.engine();
  if (live) { AU.it = null; $("#sHead").style.display = "none"; }
  if (HV.prev) endPreview(true);
  SM.sid = sid; SM.data = d; SM.params = Object.assign({}, d.sample.params); SM.sel = null;
  SM.ctxPick = null;                               // the strip shows the lane this sample came from
  const cs = d.sample, cv = SM.ctxView && ctxView();
  if (cv && cs.lane !== "import" && (cs.t1 < cv[0] || cs.t0 > cv[1])) {       // zoomed in somewhere else: go to it
    const mid = (cs.t0 + cs.t1) / 2, half = (cv[1] - cv[0]) / 2;
    SM.ctxView = [mid - half, mid + half]; SM.ctxView = ctxView();
  }
  setTimeout(showSel, 0);
  const i = SM.list.findIndex((x) => x.id === sid);
  if (i >= 0) SM.list[i] = d.sample; else SM.list.unshift(d.sample);
  SPlay.stop(); SPlay.setLoop(!!SM.params.loop); $("#sLoop").checked = !!SM.params.loop;
  SPlay.load(sUrl(`${sid}_preview.wav`)).catch(() => {});
  renderSampler();
  if (live && SPlay.loop) await SPlay.carry();
}
function sDur() { return SM.data ? SM.data.sample.duration : 1; }

function renderSampler() {
  $("#sItems").innerHTML = SM.list.length ? SM.list.map((x) => `<div draggable="true" role="button" tabindex="0" title="Drag onto the Samples lane · double-click the name to rename" data-sid="${x.id}" class="sitem${x.id === SM.sid ? " on" : ""}"><span class="sdel" data-del="1" title="Delete this sample">×</span><b title="Double-click to rename">${libStar("sample", x.id)}<span class="sname-t">${esc(shortName(x.name))}</span></b><small>${esc(x.label)}</small>${tagMini(libTags("sample", x.id, x.tags))}</div>`).join("")
    : `<span class="dim">Drag on a lane to select a range, then <b>Send to Sampler</b>. Or drop audio files here.</span>`;
  $$("#sItems .sitem").forEach((b) => {
    b.onclick = (e) => {
      const sid = b.dataset.sid, now = performance.now(), last = SM.lastClick;
      if (e.target.dataset.del) return deleteSample(sid).catch(alertErr);
      if (b.querySelector("input")) return;
      SM.lastClick = { sid, t: now };
      // a second click on the name (a double-click; the first one redrew the list): rename
      if (last && last.sid === sid && now - last.t < 450 && e.target.closest("b")) {
        SM.lastClick = null;
        return renameInList(b).catch(alertErr);
      }
      if (sid !== SM.sid) loadSample(sid).catch(alertErr);
    };
    b.ondragstart = (e) => { e.dataTransfer.setData("text/x-sid", b.dataset.sid); e.dataTransfer.effectAllowed = "copy"; };
  });
  renderPads();
  const has = !!SM.data;
  $$("#sampler .sMain, #sampler .sCtl").forEach((el) => (el.style.opacity = has ? 1 : 0.35));
  if (!has) return;
  const p = sp(), smp = SM.data.sample, pit = smp.pitch;
  renderLibRow();
  $("#sName").value = smp.name;
  drawCtx();
  $("#sInfo").textContent = (smp.loop ? `loop · ${smp.loop.bpm} BPM${smp.loop.beats ? ` · ${smp.loop.beats} beats` : ""} · ` : "")
    + (pit ? (pit.confidence === "key" ? `key ${smp.key.name}` : `root ${pit.note}${pit.cents ? ` ${pit.cents > 0 ? "+" : ""}${pit.cents}¢` : ""}${pit.confidence === "guess" ? " (guess)" : ""}`) : "no clear pitch (drums?)");
  $("#sLoop").checked = !!p.loop;
  const canFit = !!(smp.loop && smp.loop.bpm);
  $("#sFit").classList.toggle("hidden", !canFit);
  if (canFit) {
    const f = smp.loop.bpm / S.project.out.bpm, on = Math.abs((p.stretch || 1) - 1) > 1e-4;
    $("#sFit").classList.toggle("on", on);
    $("#sFit").textContent = on ? "✓ Tempo fit" : "Fit tempo";
    $("#sFit").title = on ? `Stretched from ${smp.loop.bpm} to the song's ${S.project.out.bpm} BPM, pitch kept. Click to hear it at its own tempo.`
      : `Stretch this loop from ${smp.loop.bpm} to the song's ${S.project.out.bpm} BPM, pitch kept`;
    $("#sFit").onclick = () => setP(on ? { stretch: 1 } : { stretch: +f.toFixed(6), loop: true });
  }
  showLen();
  const semis = Math.round(p.pitch), cents = Math.round((p.pitch - semis) * 100);
  $("#sPitch").textContent = `${semis > 0 ? "+" : ""}${semis} st`;
  const ks = SM.data.key_shift, key = S.project.out.key;
  $("#sSnap").disabled = ks === null || ks === undefined;
  $("#sSnap").textContent = ks === null || ks === undefined ? "Snap to key" : `Snap to ${key} (${ks > 0 ? "+" : ""}${ks})`;
  $$(".opt2").forEach((b) => b.classList.toggle("on", b.dataset.mode === p.mode));
  $$(".btn.tog").forEach((b) => b.classList.toggle("on", !!p[b.dataset.p]));
  $$("#sampler input[type=range]").forEach((inp) => {
    const k = inp.dataset.p; let v, label;
    if (k === "cents") { v = cents; label = `${cents > 0 ? "+" : ""}${cents}¢`; }
    else if (k === "fades") { v = Math.round(p.fade_out * 1000); label = `${v} ms`; }
    else if (inp.dataset.log) {
      const [lo, hi] = inp.dataset.log.split(",").map(Number), hz = p[k];
      v = !hz ? (k === "lp" ? 100 : 0) : Math.round((Math.log(hz / lo) / Math.log(hi / lo)) * 100);
      label = !hz ? "off" : hz >= 1000 ? `${(hz / 1000).toFixed(1)} kHz` : `${Math.round(hz)} Hz`;
    } else if (inp.dataset.scale) {
      v = Math.round(p[k] * +inp.dataset.scale);
      label = k === "sustain" ? `${v}%` : `${v} ms`;
    } else { v = p[k]; label = `${v > 0 ? "+" : ""}${v} dB`; }
    inp.value = v; inp.nextElementSibling.textContent = label;
  });
  drawSampleWave();
}

// the part of the sample in view (zoom): [a, b] in seconds
function sView() {
  const dur = sDur(), v = SM.view;
  if (!v) return [0, dur];
  const len = Math.max(0.02, Math.min(dur, v[1] - v[0])), a = Math.max(0, Math.min(dur - len, v[0]));
  return [a, a + len];
}
function sZoom(f, at) {
  if (!SM.data) return;
  const dur = sDur(), [a, b] = sView(), c = at ?? (a + b) / 2;
  const len = Math.max(0.02, Math.min(dur, (b - a) * f));
  SM.view = len >= dur - 1e-6 ? null : [c - (c - a) * (len / (b - a)), 0];
  if (SM.view) SM.view[1] = SM.view[0] + len;
  drawSampleWave(); showSel();
}
function drawSampleWave() {
  if (!SM.open) return;
  if (HV.prev) return drawHarvestPreview();
  if (!SM.data) return;
  const wrap = $("#sWrap"), dur = sDur(), p = sp(), [v0, v1] = sView();
  const c = layer(wrap, "w");
  drawSpectral(c, SM.data.wave, v0, v1);
  drawSampleGrid(layer(wrap, "g"), v0, v1);
  const { ctx, w, h } = fit(layer(wrap, "o"));
  const x = (t) => ((t - v0) / (v1 - v0)) * w, a = x(p.start || 0), b = x(p.end || dur);
  ctx.fillStyle = "rgba(0,0,0,.62)"; ctx.fillRect(0, 0, a, h); ctx.fillRect(b, 0, w - b, h);
  ctx.fillStyle = "#5fd38a"; ctx.fillRect(a, 0, 2, h); ctx.fillRect(b - 2, 0, 2, h);
  ctx.font = "700 10px JetBrains Mono, Menlo, monospace";
  ctx.fillRect(a, 0, 14, 14); ctx.fillRect(b - 14, 0, 14, 14);
  ctx.fillStyle = "#0f1012"; ctx.fillText("S", a + 3, 11); ctx.fillText("E", b - 11, 11);
  drawEnvelope(ctx, a, b, h, p);
  if (SM.sel) {
    const sa = x(SM.sel.a), sb = x(SM.sel.b);
    ctx.fillStyle = "rgba(59,130,246,.22)"; ctx.fillRect(sa, 0, sb - sa, h);
    ctx.fillStyle = "#3b82f6"; ctx.fillRect(sa, 0, 2, h); ctx.fillRect(sb - 2, 0, 2, h);
  }
  // slices that point at this sample: a marker per pad, with a grab tab at the bottom
  SM.pads.forEach((pd, i) => {
    if (!pd || pd.sid !== SM.sid) return;
    const sx = x(pd.params.start || 0), drag = SM.dragPad === i;
    ctx.setLineDash(drag ? [] : [3, 3]); ctx.strokeStyle = "#ffd38a"; ctx.lineWidth = drag ? 2 : 1;
    ctx.beginPath(); ctx.moveTo(sx, 16); ctx.lineTo(sx, h - 16); ctx.stroke();
    ctx.setLineDash([]); ctx.lineWidth = 1;
    ctx.fillStyle = "#ffd38a"; ctx.fillRect(sx, h - 16, 18, 16);
    ctx.fillStyle = "#0f1012"; ctx.fillText(String(i + 1), sx + 3, h - 4);
  });
  if (p.reverse) { ctx.fillStyle = "#ffb36b"; ctx.fillText("◀ REVERSED", w - 90, h - 22); }
  if (SM.view) {   // where the view sits inside the whole sample
    ctx.fillStyle = "rgba(255,255,255,.12)"; ctx.fillRect(0, h - 3, w, 3);
    ctx.fillStyle = "#5fd38a"; ctx.fillRect((v0 / dur) * w, h - 3, Math.max(4, ((v1 - v0) / dur) * w), 3);
  }
}

// envelope + fades as a volume curve over the S..E region; the waveform is squeezed and
// dimmed wherever the envelope turns it down, so you see what's left of the hit
function envelopePoints(p) {
  const L = Math.max(0.001, (SM.data && SM.data.rendered_seconds) || sDur());
  if (p.loop) return [[0, 1], [1, 1]];
  const A = Math.min(p.attack, L), D = Math.min(p.decay, Math.max(0, L - A)), S = Math.max(0, Math.min(1, p.sustain));
  const R = Math.min(p.release, L);
  const pts = [[0, A > 0 ? 0 : 1], [A / L, 1]];
  if (D > 0) pts.push([(A + D) / L, S]); else pts.push([A / L, S]);
  if (R > 0) { pts.push([Math.max((A + D) / L, 1 - R / L), S]); pts.push([1, 0]); }
  else pts.push([1, S]);
  // fold the short fades in at the very ends
  const fi = Math.min(p.fade_in, L) / L, fo = Math.min(p.fade_out, L) / L;
  const gain = (f) => {
    let g = 1;
    for (let i = 1; i < pts.length; i++) {
      const [f0, g0] = pts[i - 1], [f1, g1] = pts[i];
      if (f <= f1 || i === pts.length - 1) { g = f1 > f0 ? g0 + ((Math.min(f, f1) - f0) / (f1 - f0)) * (g1 - g0) : g1; break; }
    }
    if (fi > 0 && f < fi) g *= f / fi;
    if (fo > 0 && f > 1 - fo) g *= (1 - f) / fo;
    return Math.max(0, Math.min(1, g));
  };
  return { pts, gain };
}
function drawEnvelope(ctx, a, b, h, p) {
  if (b - a < 4) return;
  const top = 18, half = (h - top) / 2, mid = top + half;
  const env = envelopePoints(p);
  if (Array.isArray(env)) {   // loop: envelope is bypassed
    ctx.fillStyle = "rgba(255,179,107,.9)"; ctx.font = "600 10px Inter, -apple-system, sans-serif";
    ctx.fillText("envelope off while looping", a + 8, h - 8);
    return;
  }
  const xs = (f) => (p.reverse ? b - f * (b - a) : a + f * (b - a));
  const steps = Math.max(2, Math.round(b - a));
  const curve = [];
  for (let i = 0; i <= steps; i++) { const f = i / steps; curve.push([xs(f), env.gain(f)]); }
  // squeeze: darken above and below the envelope
  ctx.fillStyle = "rgba(0,0,0,.66)";
  ctx.beginPath(); ctx.moveTo(curve[0][0], top);
  for (const [x, g] of curve) ctx.lineTo(x, mid - g * half);
  ctx.lineTo(curve[curve.length - 1][0], top); ctx.closePath(); ctx.fill();
  ctx.beginPath(); ctx.moveTo(curve[0][0], h);
  for (const [x, g] of curve) ctx.lineTo(x, mid + g * half);
  ctx.lineTo(curve[curve.length - 1][0], h); ctx.closePath(); ctx.fill();
  // the curve itself
  ctx.strokeStyle = "#ff9a4a"; ctx.lineWidth = 2; ctx.beginPath();
  curve.forEach(([x, g], i) => (i ? ctx.lineTo(x, mid - g * half) : ctx.moveTo(x, mid - g * half)));
  ctx.stroke();
  ctx.strokeStyle = "rgba(255,154,74,.35)"; ctx.lineWidth = 1; ctx.beginPath();
  curve.forEach(([x, g], i) => (i ? ctx.lineTo(x, mid + g * half) : ctx.moveTo(x, mid + g * half)));
  ctx.stroke();
  // A / D / S / R corner dots with labels
  ctx.font = "700 9px JetBrains Mono, Menlo, monospace";
  const labels = [];
  if (p.attack > 0) labels.push(["A", env.pts[1][0], 1]);
  if (p.decay > 0) labels.push(["D", env.pts[2][0], env.pts[2][1]]);
  if (p.release > 0) labels.push(["R", env.pts[env.pts.length - 2][0], env.pts[env.pts.length - 2][1]]);
  for (const [t, f, g] of labels) {
    const x = xs(f), y = mid - g * half;
    ctx.fillStyle = "#ff9a4a"; ctx.beginPath(); ctx.arc(x, y, 3.5, 0, Math.PI * 2); ctx.fill();
    ctx.fillText(t, x + 5, Math.max(top + 10, y - 5));
  }
  if (p.sustain < 1 && p.decay > 0) {
    const y = mid - p.sustain * half;
    const f0 = env.pts[2][0], f1 = env.pts[env.pts.length - 2][0];
    ctx.fillStyle = "#ff9a4a"; ctx.fillText(`S ${Math.round(p.sustain * 100)}%`, xs((f0 + Math.max(f0, f1)) / 2) - 14, y - 6);
  }
}

// the song grid inside the grab: red bars, blue beats, faint 16ths
function sampleGrid(dur) {
  const o = S.project.out, smp = SM.data.sample;
  if (smp.lane === "import") {               // an imported sample: its own grid from 0, at its own tempo
    const sixteenth = 60 / ((smp.loop && smp.loop.bpm) || o.bpm) / 4, out = [];
    for (let k = 0; k * sixteenth <= dur + 1e-6; k++) out.push({ t: k * sixteenth, k });
    return out;
  }
  const sixteenth = 60 / o.bpm / 4;
  const k0 = Math.ceil((smp.t0 - o.bar1) / sixteenth - 1e-6), k1 = Math.floor((smp.t0 + dur - o.bar1) / sixteenth + 1e-6);
  const out = [];
  for (let k = k0; k <= k1; k++) out.push({ t: o.bar1 + k * sixteenth - smp.t0, k });
  return out;
}
function drawSampleGrid(canvas, v0, v1) {
  const { ctx, w, h } = fit(canvas);
  const lines = sampleGrid(sDur()).filter((g) => g.t >= v0 - 1e-6 && g.t <= v1 + 1e-6), showSixteenths = w / Math.max(1, lines.length) > 6;
  ctx.font = "10px JetBrains Mono, Menlo, monospace";
  for (const { t, k } of lines) {
    const x = Math.round(((t - v0) / (v1 - v0)) * w), bar = ((k % 16) + 16) % 16 === 0, beat = ((k % 4) + 4) % 4 === 0;
    if (!beat && !showSixteenths) continue;
    ctx.fillStyle = bar ? "rgba(255,48,48,.9)" : beat ? "rgba(31,163,201,.7)" : "rgba(255,255,255,.12)";
    ctx.fillRect(x, 0, bar ? 2 : 1, h);
    if (beat) {
      const b = Math.floor(k / 4);
      ctx.fillStyle = bar ? "#ff8a8a" : "#7fc8e0";
      ctx.fillText(`${Math.floor(b / 4) + 1}.${((b % 4) + 4) % 4 + 1}`, x + 3, 26);
    }
  }
}
function showLen() {
  const secs = SM.data.rendered_seconds || 0, beats = secs / (60 / S.project.out.bpm);
  const whole = Math.abs(beats - Math.round(beats)) < 0.01 && Math.round(beats) > 0;
  const el = $("#sLen");
  el.textContent = `${secs.toFixed(3)} s · ${whole ? Math.round(beats) : beats.toFixed(2)} beats${whole ? " ✓" : ""}`;
  el.style.color = whole ? "#7fe0a5" : SM.params.loop ? "#ffb36b" : "";
  el.title = whole ? "Exactly on the grid: loops cleanly at the song tempo" : "Not a whole number of beats at the song tempo";
}
function snapSample(t, alt) {
  if (alt || !SM.data) return t;
  const g = sampleGrid(sDur());
  let best = t, bd = Infinity;
  for (const { t: gt } of g) { const d = Math.abs(gt - t); if (d < bd) { bd = d; best = gt; } }
  return bd < 0.25 ? best : t;
}

function setP(patch) {
  Object.assign(SM.params, patch);
  renderSampler();
  clearTimeout(SM.saveT);
  const pid = S.project.id, sid = SM.sid, params = { ...SM.params };     // this sample's, even if you click another one
  SM.saveNow = async () => {
    clearTimeout(SM.saveT); SM.saveNow = null;
    const d = await api("PATCH", `/api/projects/${pid}/samples/${sid}`, { params });
    if (S.project.id !== pid) return;
    S.clipPeaks[sid] = { peak: d.rendered_peak, secs: d.rendered_seconds, name: d.sample.name };
    if (S.clips && S.clips.some((c) => c.sid === sid)) drawMain();
    if (SM.sid !== sid || !SM.data) return;
    SM.data.rendered_seconds = d.rendered_seconds; SM.data.key_shift = d.key_shift;
    showLen();
    if (!SM.saveNow) SPlay.load(sUrl(`${sid}_preview.wav`)).catch(() => {});
  };
  const go = SM.saveNow;
  SM.saveT = setTimeout(() => go().catch(alertErr), 220);
}

// sliders
$$("#sampler input[type=range]").forEach((inp) => (inp.oninput = () => {
  if (!SM.data) return;
  const k = inp.dataset.p, v = +inp.value, p = sp();
  if (k === "cents") return setP({ pitch: Math.round(p.pitch) + v / 100 });
  if (k === "fades") return setP({ fade_out: v / 1000, fade_in: Math.min(v / 1000, 0.05) });
  if (inp.dataset.log) {
    const [lo, hi] = inp.dataset.log.split(",").map(Number);
    const off = (k === "hp" && v === 0) || (k === "lp" && v === 100);
    return setP({ [k]: off ? 0 : Math.round(lo * Math.pow(hi / lo, v / 100)) });
  }
  if (inp.dataset.scale) return setP({ [k]: v / +inp.dataset.scale });
  setP({ [k]: v });
}));
$("#sUp").onclick = () => SM.data && setP({ pitch: Math.min(24, sp().pitch + 1) });
$("#sDown").onclick = () => SM.data && setP({ pitch: Math.max(-24, sp().pitch - 1) });
$("#sSnap").onclick = () => SM.data && SM.data.key_shift !== null && setP({ pitch: SM.data.key_shift });
$$(".opt2").forEach((b) => (b.onclick = () => SM.data && setP({ mode: b.dataset.mode })));
$$(".btn.tog").forEach((b) => (b.onclick = () => SM.data && setP({ [b.dataset.p]: !sp()[b.dataset.p] })));
$("#sName").onchange = async (e) => {
  if (!SM.data) return;
  const d = await api("PATCH", `/api/projects/${S.project.id}/samples/${SM.sid}`, { name: e.target.value });
  SM.data.sample = d.sample; const i = SM.list.findIndex((x) => x.id === SM.sid); SM.list[i] = d.sample; renderSampler();
};
$("#sPlay").onclick = () => (SPlay.playing ? SPlay.stop() : SPlay.play());
// "loop" is a sample setting: seamless preview, and no fades/envelope so it exports as a clean loop
$("#sLoop").onchange = (e) => { if (!SM.data) return; SPlay.setLoop(e.target.checked); setP({ loop: e.target.checked }); };
$$("[data-slice]").forEach((b) => (b.onclick = async () => {
  if (!SM.data) return;
  const v = b.dataset.slice, body = v === "transient" ? { mode: "transient" } : { mode: "grid", division: +v };
  const r = await api("POST", `/api/projects/${S.project.id}/samples/${SM.sid}/slice`, body);
  SM.pads = r.pads; renderPads(); drawSampleWave();
  $("#sKitMsg").textContent = `${r.pads.filter(Boolean).length} slices on the pads`;
}));
$("#sCut").onclick = async () => {
  if (!SM.data || !SM.sel) return;
  const d = await cutSelection();
  SM.list.unshift(d.sample);
  await loadSample(d.sample.id);
  $("#sKitMsg").textContent = `New sample: ${d.sample.name}`;
};
$("#sPlace").onclick = async () => {
  if (!SM.data) return;
  if (SM.sel) {
    const d = await cutSelection();
    SM.list.unshift(d.sample); renderSampler();
    const at = S.range ? S.range.t0 : Math.max(0, barStart(P.now()));
    await placeClip(d.sample.id, at, 1);
    $("#sKitMsg").textContent = `Placed the selection at ${barPos(at)}`;
    return;
  }
  clearTimeout(SM.saveT); SM.saveNow = null;
  const d = await api("PATCH", `/api/projects/${S.project.id}/samples/${SM.sid}`, { params: SM.params });
  S.clipPeaks[SM.sid] = { peak: d.rendered_peak, secs: d.rendered_seconds, name: d.sample.name };
  const r = S.range, len = d.rendered_seconds;
  const at = r ? r.t0 : Math.max(0, barStart(P.now()));
  const reps = r && SM.params.loop ? Math.max(1, Math.round((r.t1 - r.t0) / len)) : 1;
  await placeClip(SM.sid, at, reps);
  $("#sKitMsg").textContent = `Placed at ${barPos(at)}${reps > 1 ? ` × ${reps}` : ""}`;
};
$("#sBank").onclick = async () => {
  if (!SM.data) return;
  const r = await api("POST", `/api/projects/${S.project.id}/samples/${SM.sid}/bank`);
  $("#sKitMsg").textContent = `Saved: ${r.path}`;
};
$("#sDelete").onclick = () => SM.data && deleteSample(SM.sid).catch(alertErr);
// delete any sample from the list (× in its corner); its clips and pads go with it
async function deleteSample(sid) {
  const smp = SM.list.find((x) => x.id === sid);
  if (!smp || !confirm(`Delete "${smp.name}"?`)) return;
  const r = await api("DELETE", `/api/projects/${S.project.id}/samples/${sid}`);
  SM.pads = r.pads; SM.list = SM.list.filter((x) => x.id !== sid);
  if (r.clips) { S.clips = r.clips; drawMain(); }
  if (SM.sid === sid) {
    SM.sid = null; SM.data = null;
    if (SM.list[0]) await loadSample(SM.list[0].id); else renderSampler();
  } else renderSampler();
}
// rename in place: double-click the name, Enter keeps it, Esc puts it back
async function renameInList(btn) {
  const sid = btn.dataset.sid;
  if (SM.sid !== sid) {          // open it first, so its loading doesn't redraw the list under the box
    await loadSample(sid);
    btn = $(`#sItems .sitem[data-sid="${sid}"]`);
    if (!btn) return;
  }
  const smp = SM.list.find((x) => x.id === sid), b = btn.querySelector("b");
  if (!smp || b.querySelector("input")) return;
  b.innerHTML = `<input class="sname-in" value="${esc(smp.name)}" spellcheck="false">`;
  btn.draggable = false;
  const inp = b.querySelector("input");
  inp.focus(); inp.select();
  let done = false;
  const finish = async (keep) => {
    if (done) return; done = true;
    const name = inp.value.trim();
    if (keep && name && name !== smp.name) {
      const d = await api("PATCH", `/api/projects/${S.project.id}/samples/${sid}`, { name });
      const i = SM.list.findIndex((x) => x.id === sid); SM.list[i] = d.sample;
      if (SM.sid === sid && SM.data) SM.data.sample = d.sample;
    }
    renderSampler();
  };
  inp.onkeydown = (e) => {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); finish(true).catch(alertErr); }
    if (e.key === "Escape") finish(false).catch(alertErr);
  };
  inp.onclick = (e) => e.stopPropagation();
  inp.onblur = () => finish(true).catch(alertErr);
}
$("#sAuto").onclick = async () => {
  try {
    const r = await api("POST", `/api/projects/${S.project.id}/pads/auto`);
    SM.pads = r.pads; renderPads(); drawSampleWave();
    $("#sKitMsg").textContent = r.placed ? `Laid out ${r.placed} of ${r.found} sample${r.found === 1 ? "" : "s"}${r.found > r.placed ? " (the rest didn't fit their section)" : ""}` : "No samples yet: send some from the lanes, slice, or import";
  } catch (e) { $("#sKitMsg").textContent = e.message; }
};
$("#sAutoUndo").onclick = async () => {
  try { const r = await api("POST", `/api/projects/${S.project.id}/pads/undo`); SM.pads = r.pads; renderPads(); drawSampleWave(); $("#sKitMsg").textContent = "Pads put back"; }
  catch (e) { $("#sKitMsg").textContent = e.message; }
};
$("#sKit").onclick = async () => {
  try { const r = await api("POST", `/api/projects/${S.project.id}/kit`, {}); $("#sKitMsg").textContent = `Kit saved with a Pad sheet: ${r.path}`; }
  catch (e) { $("#sKitMsg").textContent = e.message; }
};
$("#sDjs").onclick = async () => {
  const msg = $("#sKitMsg");
  try {
    const { sticks } = await api("GET", "/api/djs/sticks");
    if (!sticks.length) { msg.textContent = "No USB stick found. Plug one in (FAT32 or HFS+) and try again."; return; }
    let stick = sticks.length === 1 ? sticks[0] : null;
    if (!stick) {
      const list = sticks.map((s, i) => `${i + 1}. ${s.volume}${s.ready ? " (DJS stick)" : ""}`).join("\n");
      stick = sticks[parseInt(prompt(`Which drive?\n${list}`, "1"), 10) - 1];
      if (!stick) return;
    }
    const name = prompt(`Project name on ${stick.volume}:`, `${S.project.name} kit`.slice(0, 32));
    if (!name) return;
    if (stick.projects.includes(name.trim()) &&
        !confirm(`${stick.volume} already has a project called "${name.trim()}". Replace it? The old one is kept as ${name.trim()}.prj.bak.`)) return;
    msg.textContent = "Writing to the stick…";
    const r = await api("POST", `/api/projects/${S.project.id}/djs`, { root: stick.root, name });
    const used = r.plan.filter(Boolean);
    const n = (m) => used.filter((p) => p.mode === m).length;
    msg.textContent = `Wrote "${r.name}" to ${stick.volume}: ${used.length} pads (${n("One-Shot")} one-shot, ${n("Gate")} gate, ${n("Loop")} loop) at ${r.bpm} BPM. Eject the stick before moving it to the DJS.`;
  } catch (e) { msg.textContent = e.message; }
};

const PAD_ROLE = { kick: "KICK", snare: "SNR", clap: "CLAP", hat_closed: "CH", hat_open: "OH", shaker: "SHK", perc: "PERC", tom: "TOM",
  crash: "CRSH", ride: "RIDE", riser: "RISE", fx: "FX", bass: "BASS", chord: "CHRD", melodic: "MEL", vocal_shot: "VOX", loop: "LOOP", vocal: "VOX" };
const PAD_SECTIONS = ["Core drums", "Perc & FX", "Bass & melodic", "Loops & vocals"];
function padTitle(pd, i) {
  if (!pd) return `Pad ${i + 1} · ${PAD_SECTIONS[i >> 2]} · empty`;
  const how = pd.mode ? `\n${pd.mode} · Quantize ${pd.quantize ? "on" : "off"} · Master Tempo ${pd.master_tempo ? "on" : "off"}${pd.choke ? ` · choke group ${pd.choke}` : ""}` : "";
  const lib = libOf("pad", padRef(pd)), tags = lib ? lib.tags : pd.tags;
  return `Pad ${i + 1} · ${shortName(pd.name)}${pd.role ? ` (${PAD_ROLE[pd.role] || pd.role})` : ""}${how}${tags && tags.length ? `\ntags: ${tags.join(", ")}` : ""}${lib ? "\n★ in the library" : ""}`;
}
function renderPads() {
  $("#sPadGrid").innerHTML = SM.pads.map((pd, i) => `<div class="pad${pd ? " full" : ""} sec${i >> 2}" data-i="${i}" title="${esc(padTitle(pd, i))}">${i + 1}${pd && pd.role ? `<em>${PAD_ROLE[pd.role] || ""}</em>` : ""}${pd && pd.choke ? `<i title="choke group ${pd.choke}">⊘</i>` : ""}${pd && libOf("pad", padRef(pd)) ? `<b class="padlib">★</b>` : ""}<button class="add" data-add="${i}" title="Put the current sample on pad ${i + 1}">＋</button></div>`).join("");
  $$(".pad").forEach((el) => (el.onclick = (e) => {
    const i = +el.dataset.i;
    if (e.target.dataset.add !== undefined) return;
    if (e.altKey && SM.pads[i]) return api("PUT", `/api/projects/${S.project.id}/pads/${i}`, { sid: null }).then((r) => { SM.pads = r.pads; renderPads(); drawSampleWave(); });
    if (!SM.pads[i]) return;
    el.classList.add("hit"); setTimeout(() => el.classList.remove("hit"), 140);
    Sound.once({ pad: i }, `/api/projects/${S.project.id}/pads/${i}/audio?v=${Date.now()}`).catch(alertErr);
  }));
  $$(".pad .add").forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    if (!SM.data) return;
    clearTimeout(SM.saveT); SM.saveNow = null;
    await api("PATCH", `/api/projects/${S.project.id}/samples/${SM.sid}`, { params: SM.params });
    const r = await api("PUT", `/api/projects/${S.project.id}/pads/${b.dataset.add}`, { sid: SM.sid });
    SM.pads = r.pads; renderPads(); drawSampleWave();
  }));
}

// drag start / end handles on the sample waveform
function sMap(rect) {
  const dur = sDur(), [v0, v1] = sView();
  return {
    dur,
    tAt: (cx) => Math.max(0, Math.min(dur, v0 + ((cx - rect.left) / rect.width) * (v1 - v0))),
    pxOf: (tt) => rect.left + ((tt - v0) / (v1 - v0)) * rect.width,
  };
}
// a slice marker under the mouse: its pad number
function padMarkerAt(e, rect, pxOf) {
  let best = -1, bd = 7;
  SM.pads.forEach((pd, i) => {
    if (!pd || pd.sid !== SM.sid) return;
    const d = Math.abs(e.clientX - (pxOf(pd.params.start || 0) + (e.clientY > rect.bottom - 16 ? 9 : 0)));
    if (d < bd) { bd = d; best = i; }
  });
  return best;
}
$("#sWrap").addEventListener("mousedown", (e) => {
  if (HV.prev || !SM.data || e.button !== 0 || e.target.id === "sSel") return;
  const rect = e.currentTarget.getBoundingClientRect();
  const { dur, tAt, pxOf } = sMap(rect);
  const p = sp(), t = tAt(e.clientX), a = p.start || 0, b = p.end || dur;
  const nearHandle = Math.abs(e.clientX - pxOf(a)) < 10 || Math.abs(e.clientX - pxOf(b)) < 10;
  const pi = nearHandle ? -1 : padMarkerAt(e, rect, pxOf);
  if (pi >= 0) return dragPadMarker(e, pi, tAt);
  if (!nearHandle) {
    // drag across the waveform to select part of it
    const s0 = snapSample(t, e.altKey);
    let moved = false;
    SM.selecting = true;
    const mv = (ev) => {
      if (!moved && Math.abs(ev.clientX - e.clientX) < 4) return;
      moved = true;
      const s1 = snapSample(tAt(ev.clientX), ev.altKey || e.altKey);
      SM.sel = { a: Math.min(s0, s1), b: Math.max(s0, s1) };
      drawSampleWave(); showSel();
    };
    const upSel = () => {
      window.removeEventListener("mousemove", mv); window.removeEventListener("mouseup", upSel);
      SM.selecting = false;
      if (!moved || !SM.sel || SM.sel.b - SM.sel.a < 0.01) { SM.sel = null; drawSampleWave(); }
      showSel(); SPlay.selChanged();
    };
    window.addEventListener("mousemove", mv); window.addEventListener("mouseup", upSel);
    return;
  }
  const which = Math.abs(t - a) <= Math.abs(t - b) ? "start" : "end";
  const move = (ev) => {
    const v = Math.max(0, Math.min(dur, snapSample(tAt(ev.clientX), ev.altKey || e.altKey)));
    if (which === "start") SM.params.start = +Math.min(v, (SM.params.end || dur) - 0.01).toFixed(6);
    else SM.params.end = +Math.max(v, (SM.params.start || 0) + 0.01).toFixed(6);
    drawSampleWave();
  };
  move(e);
  const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); setP({}); };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
});

$("#sWrap").addEventListener("mousemove", (e) => {
  if (HV.prev) { e.currentTarget.style.cursor = subEdge(e.clientX, e.currentTarget.getBoundingClientRect()) !== null ? "ew-resize" : "text"; return; }
  if (!SM.data) { e.currentTarget.style.cursor = "default"; return; }
  const rect = e.currentTarget.getBoundingClientRect(), p = sp();
  const { dur, pxOf } = sMap(rect);
  const near = Math.abs(e.clientX - pxOf(p.start || 0)) < 10 || Math.abs(e.clientX - pxOf(p.end || dur)) < 10
    || padMarkerAt(e, rect, pxOf) >= 0;
  e.currentTarget.style.cursor = near ? "ew-resize" : "text";
});
// drag a slice marker: moves where that pad starts (and where the slice before it ends)
function dragPadMarker(e, i, tAt) {
  const pd = SM.pads[i], old = pd.params.start || 0;
  const prev = SM.pads.findIndex((q) => q && q !== pd && q.sid === SM.sid && Math.abs((q.params.end || 0) - old) < 1e-4);
  const lo = prev >= 0 ? (SM.pads[prev].params.start || 0) + 0.005 : 0, hi = (pd.params.end || sDur()) - 0.005;
  SM.dragPad = i;
  const move = (ev) => {
    pd.params.start = +Math.max(lo, Math.min(hi, snapSample(tAt(ev.clientX), ev.altKey || e.altKey))).toFixed(6);
    if (prev >= 0) SM.pads[prev].params.end = pd.params.start;
    drawSampleWave();
  };
  const up = async () => {
    window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
    SM.dragPad = null; drawSampleWave();
    if (Math.abs(pd.params.start - old) < 1e-6) { padPlay(i); return; }
    try {
      let r = await api("PATCH", `/api/projects/${S.project.id}/pads/${i}`, { start: pd.params.start });
      if (prev >= 0) r = await api("PATCH", `/api/projects/${S.project.id}/pads/${prev}`, { end: pd.params.start });
      SM.pads = r.pads; renderPads(); drawSampleWave();
      $("#sKitMsg").textContent = `Pad ${i + 1} now starts at ${pd.params.start.toFixed(3)} s`;
    } catch (err) { alertErr(err); }
  };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
}
// zoom: wheel / pinch around the mouse, sideways scroll pans, double-click fits
$("#sWrap").addEventListener("wheel", (e) => {
  if (!SM.data || HV.prev) return;
  e.preventDefault();
  const rect = e.currentTarget.getBoundingClientRect(), { tAt } = sMap(rect);
  if (Math.abs(e.deltaX) > Math.abs(e.deltaY) && !e.ctrlKey) {
    const [a, b] = sView(); if (!SM.view) return;
    const d = (e.deltaX / rect.width) * (b - a);
    SM.view = [a + d, b + d]; SM.view = sView(); drawSampleWave(); showSel(); return;
  }
  sZoom(Math.exp(e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), tAt(e.clientX));
}, { passive: false });
$("#sWrap").addEventListener("dblclick", () => { SM.view = null; drawSampleWave(); showSel(); });
$("#sZoomIn").onclick = () => sZoom(0.5);
$("#sZoomOut").onclick = () => sZoom(2);
$("#sZoomAll").onclick = () => { SM.view = null; drawSampleWave(); showSel(); };

// the selection box: draggable up onto the Samples lane
function showSel() {
  let box = $("#sSel");
  const wrap = $("#sWrap"), dur = sDur();
  const sel = SM.data && SM.sel;
  $("#sPlace").textContent = sel ? "Place selection on lane" : "Place on lane";
  $("#sCut").disabled = !sel;
  if (!sel) { if (box) box.remove(); return; }
  if (!box) {
    box = document.createElement("div"); box.id = "sSel"; box.draggable = true;
    box.title = "Loops while it's highlighted (space stops, Esc clears). Place it with “Place selection on lane”, or make it its own sample with “Cut to new sample”";
    box.ondragstart = (ev) => { ev.dataTransfer.setData("text/x-sid", `sel:${SM.sid}:${SM.sel.a}:${SM.sel.b}`); ev.dataTransfer.effectAllowed = "copy"; };
    wrap.appendChild(box);
  }
  const per = 60 / S.project.out.bpm, beats = (sel.b - sel.a) / per;
  const whole = Math.abs(beats * 4 - Math.round(beats * 4)) < 0.02;
  const [v0, v1] = sView(), pct = (t) => ((t - v0) / (v1 - v0)) * 100;
  box.style.left = `${pct(sel.a)}%`; box.style.width = `${pct(sel.b) - pct(sel.a)}%`;
  box.style.pointerEvents = SM.selecting ? "none" : "auto";   // don't grab it while still selecting
  const bn = whole ? +beats.toFixed(2) : +beats.toFixed(2);
  box.innerHTML = `<span>⟳ ${bn} beat${bn === 1 ? "" : "s"}</span>`;
}
async function cutSelection() {
  const d = await api("POST", `/api/projects/${S.project.id}/samples/${SM.sid}/extract`, { a: SM.sel.a, b: SM.sel.b });
  S.clipPeaks[d.sample.id] = { peak: d.rendered_peak, secs: d.rendered_seconds, name: d.sample.name };
  return d;
}

// sample playhead
setInterval(() => {
  const head = $("#sHead"), fr = SPlay.frac();
  if (!SM.open || !SM.data || fr === null) { head.style.display = "none"; return; }
  const p = sp(), dur = sDur(), r = SPlay.region, a = r ? r.a : p.start || 0, b = r ? r.b : p.end || dur;
  let f = fr; if (p.reverse) f = 1 - f;
  const [v0, v1] = sView(), at = a + f * (b - a);
  head.style.display = at < v0 || at > v1 ? "none" : "block"; head.style.left = `${((at - v0) / (v1 - v0)) * 100}%`;
}, 30);
window.addEventListener("resize", () => { if (SM.open) { drawSampleWave(); drawCtx(); } });

function padPlay(i) { const el = $(`.pad[data-i="${i}"]`); if (el) el.click(); }

// ------------------------------------------------------------ sampler: song context strip
// the lane the sample came from, across the whole song (as arranged), with where it sits
function arrTotal() {
  const segs = S.project.out.arrangement;
  return segs && segs.length ? segs.reduce((acc, sg) => acc + sg[1], 0) : S.project.out.duration;
}
function ctxLane() {
  const smp = SM.data && SM.data.sample;
  if (HV.hover) return HV.hover.lane;
  if (HV.prev) return HV.prev.lane;
  if (SM.ctxPick && (SM.ctxPick === "mix" || S.waves[SM.ctxPick])) return SM.ctxPick;
  if (smp && smp.lane && smp.lane !== "import" && S.waves[smp.lane]) return smp.lane;
  return "mix";
}
// the stretch of the song the strip shows: all of it, or zoomed in
function ctxView() {
  const T = arrTotal(), v = SM.ctxView;
  if (!v) return [0, T];
  const len = Math.max(Math.min(T, 480 / S.project.out.bpm), Math.min(T, v[1] - v[0])), a = Math.max(0, Math.min(T - len, v[0]));     // down to 2 bars
  return [a, a + len];
}
function ctxZoom(f, at) {
  const [a, b] = ctxView(), it = HV.prev || (SM.data && SM.data.sample.lane !== "import" ? SM.data.sample : null);
  if (at === undefined) at = it && it.t1 > a && it.t0 < b ? (it.t0 + it.t1) / 2 : (a + b) / 2;       // buttons: around what's selected
  SM.ctxView = [at - (at - a) * f, at + (b - at) * f];
  const v = ctxView();
  SM.ctxView = v[1] - v[0] >= arrTotal() - 0.01 ? null : v;
  drawCtx();
}
function drawCtx() {
  if (!SM.open || S.loaded !== S.project.id) return;
  const lane = ctxLane(), wrap = $("#sCtxWrap"), T = arrTotal(), smp = SM.data && SM.data.sample;
  const wave = S.waves[lane] || S.waves.mix;
  const [v0, v1] = ctxView(), o = S.project.out;
  drawSpectral(layer(wrap, "w"), wave, v0, v1, { bg: "#0d1017", map: (t) => arrMap(t, lane), gain: 0.8 });
  const g = layer(wrap, "g");
  if (SM.ctxView) drawGridLines(g, v0, v1, o.bpm, o.bar1, { labels: true, soft: true }); else fit(g);
  const { ctx, w, h } = fit(layer(wrap, "o"));
  const x = (t) => ((t - v0) / (v1 - v0)) * w;
  $("#sCtxFit").disabled = $("#sCtxOut").disabled = !SM.ctxView;
  // sections along the top
  secBlocks().forEach((bl) => { ctx.fillStyle = "rgba(255,255,255,.18)"; ctx.fillRect(x(bl.a), 0, 1, h); });
  // harvest finds as ticks along the bottom
  for (const it of hvShown()) {
    ctx.fillStyle = HV_COL[it.kind]; ctx.fillRect(x(it.t0), h - 7, Math.max(2, x(it.t1) - x(it.t0)), 5);
  }
  const mark = (a, b, col, fill) => {
    const xa = x(a), xb = Math.max(xa + 2, x(b));
    ctx.fillStyle = fill; ctx.fillRect(xa, 0, xb - xa, h);
    ctx.fillStyle = col; ctx.fillRect(xa, 0, 2, h); ctx.fillRect(xb - 2, 0, 2, h);
  };
  if (smp && smp.lane !== "import" && smp.t1 > smp.t0) mark(smp.t0, smp.t1, "#5fd38a", "rgba(95,211,138,.22)");
  if (HV.hover) mark(HV.hover.t0, HV.hover.t1, "#ffd38a", "rgba(255,211,138,.25)");
  const pick = SM.ctxSel || (HV.prev && HV.prev.strip ? HV.prev : null);
  if (pick) mark(pick.t0, pick.t1, "#3b82f6", "rgba(59,130,246,.3)");
  if (HV.sub && !SM.ctxSel) mark(HV.sub.t0, HV.sub.t1, "#cfe0f5", "rgba(120,170,255,.45)");
  const lbl = HV.hover ? HV.hover.label : smp ? (smp.lane === "import" ? "imported · no song spot" : `${laneLabelOf(lane)} · ${barPos(smp.t0)}`) : "";
  const sel = $("#sCtxLane"), lanes = ["mix", ...(S.project.out.stems || [])], key = lanes.join();
  if (sel.dataset.key !== key) {
    sel.dataset.key = key;
    sel.innerHTML = lanes.map((n) => `<option value="${esc(n)}">${esc(laneLabelOf(n))}</option>`).join("");
  }
  sel.value = lanes.includes(lane) ? lane : "mix";
  $("#sCtxName").title = `${lbl}\nPick a lane, then drag across the strip to pull that part in. Click to hear one bar.`;
}
function laneLabelOf(n) { return n === "mix" ? "Full mix" : n.includes(".") ? `${stemName(n.split(".")[0])} · ${stemName(n.split(".")[1])}` : stemName(n); }
$("#sCtxLane").onchange = (e) => { const v = e.target.value; e.target.blur(); if (HV.prev) endPreview(); SM.ctxPick = v; drawCtx(); };
// drag: that part loops in the big view, ready to Keep · drag an edge to adjust it · click: hear one bar
// (whole bars; shift: beats, alt: anywhere)
const stripEdge = (x, r) => {
  const it = HV.prev && HV.prev.strip ? HV.prev : null, [v0, v1] = ctxView();
  if (!it) return null;
  const xa = r.left + ((it.t0 - v0) / (v1 - v0)) * r.width, xb = r.left + ((it.t1 - v0) / (v1 - v0)) * r.width;
  if (Math.min(Math.abs(x - xa), Math.abs(x - xb)) > 6) return null;
  return Math.abs(x - xa) < Math.abs(x - xb) ? it.t1 : it.t0;           // the edge that stays put
};
// zoom: wheel / pinch around the mouse, sideways scroll pans, double-click shows it all
$("#sCtxWrap").addEventListener("wheel", (e) => {
  if (!SM.open) return;
  e.preventDefault();
  const r = e.currentTarget.getBoundingClientRect(), [a, b] = ctxView();
  if ((Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) && !e.ctrlKey) {
    if (!SM.ctxView) return;
    const d = ((e.deltaX || e.deltaY) / r.width) * (b - a);
    SM.ctxView = [a + d, b + d]; SM.ctxView = ctxView(); drawCtx(); return;
  }
  ctxZoom(Math.exp(e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), a + ((e.clientX - r.left) / r.width) * (b - a));
}, { passive: false });
$("#sCtxWrap").addEventListener("dblclick", () => { stopAudition(); SM.ctxView = null; drawCtx(); });
$("#sCtxIn").onclick = () => ctxZoom(0.5);
$("#sCtxOut").onclick = () => ctxZoom(2);
$("#sCtxFit").onclick = () => { SM.ctxView = null; drawCtx(); };
$("#sCtxWrap").addEventListener("mousemove", (e) => {
  e.currentTarget.style.cursor = stripEdge(e.clientX, e.currentTarget.getBoundingClientRect()) !== null ? "ew-resize" : "text";
});
$("#sCtxWrap").addEventListener("mousedown", (e) => {
  if (!SM.open || e.button !== 0) return;
  e.preventDefault();
  const r = e.currentTarget.getBoundingClientRect(), T = arrTotal(), o = S.project.out, bar = 240 / o.bpm, lane = ctxLane();
  const [v0, v1] = ctxView(), close = (bar / (v1 - v0)) * r.width > 110;       // zoomed in far enough to see beats: snap to them
  const tAt = (x) => Math.max(v0, Math.min(v1, v0 + ((x - r.left) / r.width) * (v1 - v0)));
  const snap = (t, ev, how) => {
    if (ev.altKey) return t;
    const g = ev.shiftKey || close ? bar / 4 : bar;
    return Math.max(0, Math.min(T, o.bar1 + how((t - o.bar1) / g) * g));
  };
  const hold = stripEdge(e.clientX, r), from = tAt(e.clientX);
  let moved = false;
  const move = (ev) => {
    if (!moved && Math.abs(ev.clientX - e.clientX) < 4) return;
    moved = true;
    const t = tAt(ev.clientX);
    if (hold !== null) { const x = snap(t, ev, Math.round); SM.ctxSel = { t0: Math.min(hold, x), t1: Math.max(hold, x) }; }
    else SM.ctxSel = { t0: snap(Math.min(from, t), ev, Math.floor), t1: snap(Math.max(from, t), ev, Math.ceil) };   // every bar it touches
    drawCtx();
  };
  const up = () => {
    window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
    const p = SM.ctxSel; SM.ctxSel = null;
    if (moved && p && p.t1 - p.t0 > 0.02) {
      const bars = (p.t1 - p.t0) / bar, n = (p.t0 - o.bar1) / bar, at = Math.abs(n - Math.round(n)) < 0.01 ? `bar ${Math.round(n) + 1}` : barPos(p.t0);
      previewHarvest({ kind: "loop", strip: true, lane, t0: p.t0, t1: p.t1, label: `${laneLabelOf(lane)} ${at} · ${+bars.toFixed(2)} bar${Math.abs(bars - 1) < 0.005 ? "" : "s"}` }).catch(alertErr);
    } else if (!moved && hold === null) {
      const t0 = Math.max(0, o.bar1 + Math.floor((from - o.bar1) / bar) * bar);
      audition({ lane, t0, t1: Math.min(T, t0 + bar) }).catch(alertErr);
    }
    drawCtx();
  };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
});

// ------------------------------------------------------------ sampler: harvest
const HV = { items: null, kept: new Set(), filt: "all", hover: null, on: null };
const HV_COL = { hit: "#ff6b5a", loop: "#3b82f6", bass: "#6fe0ff", melody: "#7cf0b0", vocal: "#c08cff" };
const HV_HEAD = { hit: "DRUM HITS", loop: "LOOPS & BREAKS", bass: "BASS", melody: "GUITAR, KEYS & MORE", vocal: "VOCAL PHRASES" };
const hvKey = (it) => `${it.lane}@${it.t0}-${it.t1}`;
const hvLoops = (it) => it.kind === "loop" || !!it.loop;
function hvAll() { return HV.items ? [...HV.items.hits, ...HV.items.loops, ...HV.items.riffs, ...HV.items.vocals] : []; }
function hvShown() { return hvAll().filter((it) => HV.filt === "all" || it.kind === HV.filt); }
// hear a stretch of a lane (a harvest find, a bar of the source strip); loops repeat until stopped
const AU = { it: null, t0: 0, loop: false, audio: null };
async function audition(it, loop = false) {
  stopAudition(true); Sound.only("audition");
  const body = { lane: it.lane, t0: it.t0, t1: it.t1, loop };
  if (!SPlay.engine()) body.wav = true;
  AU.it = it; AU.t0 = performance.now(); AU.loop = loop;
  const r = await Q.run(() => fetch(`/api/projects/${S.project.id}/audition`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }))
    .catch((e) => { stopAudition(); throw e; });
  if (AU.it !== it) return;                    // stopped, or something else started, while it loaded
  if (!r.ok) { stopAudition(); throw new Error((await r.json().catch(() => ({}))).detail || r.statusText); }
  if ((r.headers.get("content-type") || "").includes("audio")) {
    const url = URL.createObjectURL(await r.blob());
    if (AU.it !== it) return;
    const a = new Audio(url); a.loop = loop;
    a.onended = () => { URL.revokeObjectURL(url); if (AU.audio === a) stopAudition(true); };
    AU.audio = a; a.play().catch(() => {});
  }
  AU.t0 = performance.now();
  requestAnimationFrame(auditionTick);
  hvPrevState();
}
function stopAudition(quiet) {
  const was = !!AU.it;
  AU.it = null;
  if (AU.audio) { AU.audio.pause(); AU.audio = null; }
  else if (was && SPlay.engine()) api("POST", `/api/projects/${S.project.id}/audition`, { stop: true }).catch(() => {});
  $("#sHead").style.display = "none";
  if (!quiet || was) hvPrevState();
}
// the playhead over the previewed find, and the end of a one-shot play
function auditionTick() {
  const it = AU.it;
  if (!it) return;
  const len = it.t1 - it.t0, el = (performance.now() - AU.t0) / 1000;
  if (!AU.loop && el >= len) { stopAudition(); return; }
  if (HV.prev && (HV.prev === it || HV.sub === it)) {
    const at = it.t0 + (el % len), [v0, v1] = [HV.prev.t0, HV.prev.t1], head = $("#sHead");
    head.style.display = "block"; head.style.left = `${((at - v0) / (v1 - v0)) * 100}%`;
  }
  requestAnimationFrame(auditionTick);
}
function renderHarvest() {
  const box = $("#hItems");
  $$("#hFilt button").forEach((b) => b.classList.toggle("on", b.dataset.k === HV.filt));
  $("#hKeepBest").disabled = !HV.items;
  if (!HV.items) return;
  const shown = hvShown();
  if (!shown.length) { box.innerHTML = `<span class="dim">Nothing of that kind found in this song${({ vocal: " (no vocal stem?)", bass: " (no bass stem?)", melody: " (it needs stems)" })[HV.filt] || ""}.</span>`; return; }
  let html = "", last = null;
  for (const it of shown) {
    if (it.kind !== last) { html += `<div class="hgrp">${HV_HEAD[it.kind]}</div>`; last = it.kind; }
    const k = hvKey(it), kept = HV.kept.has(k);
    html += `<div class="hItem${kept ? " kept" : ""}${HV.on === k ? " on" : ""}" data-k="${esc(k)}" title="${esc(laneLabelOf(it.lane))}${it.at ? ` · bar ${it.at}` : ""} · ${it.t0.toFixed(2)}–${it.t1.toFixed(2)} s${it.kind === "hit" ? ` · ${it.score} dB clear of what's around it` : it.times > 1 ? ` · played ${it.times} times in the song` : ""}">
      <i class="hrole" style="background:${HV_COL[it.kind]}"></i><span class="hlab">${esc(it.label)}</span>
      <button class="btn mini hplay" data-play="1" title="Preview: play / stop">${AU.it && hvKey(AU.it) === k ? "■" : "▶"}</button>
      <button class="btn mini" data-keep="1">${kept ? "kept" : "Keep"}</button></div>`;
  }
  if (HV.items.mixed && (HV.filt === "all" || HV.filt === "melody")) html += `<div class="hnote">Guitar and keys share one stem in this song. Split it into instruments (↓ split on Other, in Arrange) and scan again to get them one by one.</div>`;
  box.innerHTML = html;
  const find = (k) => hvAll().find((it) => hvKey(it) === k);
  $$("#hItems .hItem").forEach((el) => {
    const it = find(el.dataset.k);
    el.onmouseenter = () => { HV.hover = it; drawCtx(); };
    el.onmouseleave = () => { HV.hover = null; drawCtx(); };
    el.onclick = (e) => {
      if (e.target.dataset.keep) return keepHarvest([it]).catch(alertErr);
      if (e.target.dataset.play && AU.it === it) { stopAudition(); return; }   // ■ stops it
      if (HV.prev === it && AU.it === it) { stopAudition(); return; }     // click again: stop
      HV.on = el.dataset.k; $$("#hItems .hItem").forEach((x) => x.classList.toggle("on", x === el));
      previewHarvest(it).catch(alertErr);
    };
  });
}
async function scanHarvest() {
  SPlay.stop(); SPlay.stopSong();
  const { job } = await api("POST", `/api/projects/${S.project.id}/harvest`);
  if (HV.prev) endPreview();
  HV.items = await runJob(job, "Harvesting the song");
  HV.kept = new Set();
  const n = hvAll().length;
  $("#sKitMsg").textContent = n ? `Found ${HV.items.hits.length} hits, ${HV.items.loops.length} loops, ${HV.items.riffs.length} riffs & notes, ${HV.items.vocals.length} vocal phrases` : "Nothing clear enough to suggest";
  renderHarvest(); drawCtx();
}
// keep: grab each as a sample (named for what it is), then show the last one
async function keepHarvest(list) {
  let last = null;
  for (const it of list) {
    const k = hvKey(it);
    if (HV.kept.has(k) && !it.strip) continue;
    const name = it.label.split(" · ").slice(0, hvLoops(it) ? 2 : 1).join(" ");
    const res = await api("POST", `/api/projects/${S.project.id}/samples`, { lane: it.lane, t0: it.t0, t1: it.t1, name });
    HV.kept.add(k); last = res.sample;
    if (hvLoops(it)) {          // loops keep their loop flag, so they play and export seamless
      await api("PATCH", `/api/projects/${S.project.id}/samples/${res.sample.id}`, { params: Object.assign({}, res.sample.params, { loop: true }) });
    }
    SM.list.unshift(res.sample);
  }
  if (last) await loadSample(last.id, list.length === 1 ? list[0] : null);
  renderHarvest(); renderSampler();
  return last;
}
// keep best: top hit of each kind, the first drum loop / break, the strongest vocal; then auto layout
async function keepBest() {
  if (!HV.items) return;
  const pick = [], seen = new Set();
  for (const h of HV.items.hits) if (!seen.has(h.role)) { seen.add(h.role); pick.push(h); }
  const loop = HV.items.loops.find((l) => l.lane !== "mix") || HV.items.loops[0];
  if (loop) pick.push(loop);
  for (const kind of ["bass", "melody"]) for (const l of [true, false]) {      // a line and a note of each
    const r = HV.items.riffs.filter((x) => x.kind === kind && x.loop === l).sort((a, b) => b.score - a.score)[0];
    if (r) pick.push(r);
  }
  const voc = [...HV.items.vocals].sort((a, b) => b.score - a.score)[0];
  if (voc) pick.push(voc);
  if (!pick.length) return;
  await keepHarvest(pick);
  $("#sAuto").click();
}
$("#hScan").onclick = () => scanHarvest().catch(alertErr);
$("#hKeepBest").onclick = () => keepBest().catch(alertErr);
$$("#hFilt button").forEach((b) => (b.onclick = () => { HV.filt = b.dataset.k; renderHarvest(); drawCtx(); }));

// ------------------------------------------------------------ library: add on demand, smart tags
// Nothing goes in by itself: a sample, the pads or a stem is added when you ask, CLAP tags it,
// and it's hard-linked into ~/Razormatic/library/<Stem>/<BPM range>/<Tag>/.
const LIB = { byKey: {}, project: null, labeler: true };
const libKey = (kind, ref) => `${kind}:${ref}`;
const libOf = (kind, ref) => LIB.byKey[libKey(kind, ref)];
function libTags(kind, ref, fallback) { const it = libOf(kind, ref); return it ? it.tags : fallback || []; }
const padMs = (v) => Math.floor((v || 0) * 1000 + 0.5);
const padRef = (p) => `${p.sid}-${padMs(p.params.start)}-${padMs(p.params.end)}`;       // the same as pad_ref in project.py
// a sample's name inside its own song: without the song's title in front (the file, bank and library names keep it)
function shortName(nm) {
  const pre = S.project ? `${S.project.name} ` : "", s = String(nm ?? "");
  const cut = pre && s.startsWith(pre) ? s.slice(pre.length).trim() : "";
  return cut ? cut[0].toUpperCase() + cut.slice(1) : s;
}
const libStar = (kind, ref) => (libOf(kind, ref) ? `<span class="libstar" title="In the library">★</span>` : "");
const tagMini = (tags) => (tags && tags.length ? `<span class="tagmini">${tags.slice(0, 3).map(esc).join(" · ")}</span>` : "");
async function loadLib(force) {
  if (!S.project || (!force && LIB.project === S.project.id)) return;
  const r = await api("GET", `/api/projects/${S.project.id}/library`);
  LIB.project = S.project.id; LIB.labeler = r.labeler; LIB.byKey = {};
  if (!LIB.vocab) api("GET", "/api/library/vocab").then((v) => {
    LIB.vocab = Object.values(v.vocab).flat();
    $("#libVocabList").innerHTML = LIB.vocab.map((t) => `<option value="${esc(t)}">`).join("");
  }).catch(() => {});
  for (const it of r.items) LIB.byKey[libKey(it.kind, it.ref)] = it;
}
async function addToLib(refs, what) {
  if (!refs.length) return;
  const { job } = await api("POST", `/api/projects/${S.project.id}/library`, { items: refs });
  const r = await runJob(job, LIB.labeler ? `Tagging ${what} and adding to the library` : `Adding ${what} to the library`);
  for (const it of r.items) LIB.byKey[libKey(it.kind, it.ref)] = it;
  libChanged();
  const tags = r.items.length === 1 ? r.items[0].tags : null;
  flash(r.items.length === 1 ? `In the library${tags.length ? `: ${tags.join(", ")}` : ""}` : `${r.items.length} added to the library`);
  return r.items;
}
async function setLibTags(it, tags) {
  const r = await api("PATCH", `/api/projects/${S.project.id}/library/${encodeURIComponent(it.id)}`, { tags });
  LIB.byKey[libKey(r.kind, r.ref)] = r;
  libChanged();
}
async function removeFromLib(it) {
  await api("DELETE", `/api/projects/${S.project.id}/library/${encodeURIComponent(it.id)}`);
  delete LIB.byKey[libKey(it.kind, it.ref)];
  libChanged();
  flash("Removed from the library (the sample itself stays)");
}
function libChanged() {
  if (SM.open) { renderSampler(); }
}
// the row under the sample's name: library state and its tags (click × to drop one, type to add)
function renderLibRow() {
  const box = $("#sLib"), it = SM.data && libOf("sample", SM.sid);
  if (!SM.data) { box.innerHTML = ""; return; }
  const pinned = !!(SM.data && SM.data.include_in_remix);
  const pinBtnHtml = `<button class="btn mini remix-pin${pinned ? " on" : ""}" id="sUseRemix" title="Pin this chop for Remix AI arrangements">${pinned ? "✓ In Remix" : "＋ Use in Remix"}</button>`;
  const bindPinBtn = () => {
    const pb = $("#sUseRemix");
    if (pb) pb.onclick = async () => {
      try {
        const res = await api("PATCH", `/api/projects/${S.project.id}/samples/${encodeURIComponent(SM.sid)}/remix`, { include_in_remix: !pinned });
        SM.data.include_in_remix = res.sample.include_in_remix;
        if (S.project.samples && S.project.samples[SM.sid]) S.project.samples[SM.sid] = res.sample;
        renderLibRow();
        flash(res.sample.include_in_remix ? "Pinned for Remix AI" : "Unpinned from Remix AI");
      } catch (e) { alertErr(e); }
    };
  };
  if (!it) {
    box.innerHTML = `${pinBtnHtml}<button class="btn mini" id="libAdd" title="${LIB.labeler ? "CLAP listens and tags it, then it's filed in ~/Razormatic/library by stem, BPM range and tag" : "Files it in ~/Razormatic/library (install transformers for smart tags)"}">＋ Add to library</button>
      <span class="dim tiny">not in the library</span>`;
    $("#libAdd").onclick = () => addToLib([{ kind: "sample", ref: SM.sid }], "the sample").catch(alertErr);
    bindPinBtn();
    return;
  }
  box.innerHTML = `${pinBtnHtml}<span class="libstar" title="${esc(it.lib_path)}">★</span>
    ${it.tags.map((t, i) => `<span class="tagchip${i === 0 ? " first" : ""}" title="${i === 0 ? "The first tag is the folder it's filed under" : ""}${it.scores[t] ? ` · CLAP ${Math.round(it.scores[t] * 100)}%` : " · yours"}">${esc(t)}<button data-x="${i}" title="Remove this tag">×</button></span>`).join("")}
    <input id="libTagIn" class="tagin" placeholder="${it.tags.length ? "+ tag" : "add a tag"}" list="libVocabList" spellcheck="false">
    <div class="spacer"></div>
    <button class="btn mini" id="libReveal" title="Show it in Finder">Show</button>
    <button class="btn mini" id="libRetag" title="Let CLAP listen again (keeps tags you've edited)">Re-tag</button>
    <button class="btn mini" id="libRemove" title="Take it out of the library (the sample stays here)">Remove</button>`;
  box.querySelectorAll("[data-x]").forEach((b) => (b.onclick = () => setLibTags(it, it.tags.filter((_, i) => i !== +b.dataset.x)).catch(alertErr)));
  const inp = $("#libTagIn");
  inp.onkeydown = (e) => {
    if (e.key === "Enter" && inp.value.trim()) { e.preventDefault(); setLibTags(it, [...it.tags, inp.value.trim()]).catch(alertErr); }
    e.stopPropagation();
  };
  $("#libReveal").onclick = () => api("POST", "/api/library/reveal", { path: it.lib_path }).catch(alertErr);
  $("#libRetag").onclick = () => addToLib([{ kind: "sample", ref: SM.sid }], "the sample").catch(alertErr);
  $("#libRemove").onclick = () => removeFromLib(it).catch(alertErr);
  bindPinBtn();
}
$("#sPadsLib").onclick = () => {
  const refs = SM.pads.map((p, i) => (p ? { kind: "pad", ref: String(i) } : null)).filter(Boolean);
  if (!refs.length) return flash("All 16 pads are empty");
  addToLib(refs, `${refs.length} pads`).catch(alertErr);
};
$("#libFolder").onclick = () => api("POST", "/api/library/reveal", {}).catch(alertErr);
$("#libVocab").onclick = () => api("POST", "/api/library/reveal", { vocab: true }).then((r) => flash(`Tag list: ${r.path}`)).catch(alertErr);

// ------------------------------------------------------------ import a folder of samples into the library
async function openLibImport() {
  const dlg = $("#libDlg"), body = $("#liBody");
  const close = () => dlg.classList.add("hidden");
  $("#liClose").onclick = close;
  const ask = (path = "", err = "") => {
    body.innerHTML = `
      <div class="dim" style="margin-bottom:8px">Every audio file in the folder and its subfolders is analyzed (loop or one-shot, BPM, key), tagged by CLAP and hard-linked into the library by what it is, its tempo and its first tag. Files already in the library are skipped.</div>
      <div class="xrow"><input id="liPath" type="text" placeholder="/Users/you/Music/Samples/Disco Pack" value="${esc(path)}" style="flex:1" spellcheck="false">
        <button class="btn" id="liPick" title="Choose the folder in Finder">Choose…</button></div>
      <label class="check"><input type="checkbox" id="liSub" checked> include subfolders</label>
      ${err ? `<div class="err" style="margin-top:6px">${esc(err)}</div>` : ""}
      <div class="xfoot"><div class="spacer"></div><button class="btn accent xgo" id="liGo" ${path ? "" : "disabled"}>Import</button></div>`;
    const inp = $("#liPath");
    inp.oninput = () => ($("#liGo").disabled = !inp.value.trim());
    inp.onkeydown = (e) => { e.stopPropagation(); if (e.key === "Enter" && inp.value.trim()) $("#liGo").click(); };
    $("#liPick").onclick = async () => {
      try {
        const r = await api("POST", "/api/library/pick-folder");
        if (r.path) { inp.value = r.path; $("#liGo").disabled = false; }
      } catch (e) { flash(e.message); }
    };
    $("#liGo").onclick = () => run(inp.value.trim(), $("#liSub").checked);
    inp.focus();
  };
  const run = async (path, recursive) => {
    let r;
    try {
      const { job } = await api("POST", "/api/library/import", { path, recursive });
      dlg.classList.add("hidden");
      r = await runJob(job, "Importing samples to the library");
    } catch (e) { dlg.classList.remove("hidden"); return ask(path, e.message); }
    dlg.classList.remove("hidden");
    const folders = Object.entries(r.folders);
    body.innerHTML = `
      <div class="libsum"><b>${r.added}</b> added${r.loops ? ` (${r.loops} loops)` : ""}${r.skipped ? ` · ${r.skipped} skipped (already in the library, or a duplicate)` : ""}${r.failed.length ? ` · ${r.failed.length} couldn't be read` : ""} · from ${r.found} files</div>
      <div class="bklist">${folders.map(([f, n]) => `<div class="bkrow"><span>${esc(f)}</span><em class="dim">${n}</em></div>`).join("")}
        ${r.failed.map((f) => `<div class="bkrow err"><span>${esc(f.file)}</span><em>${esc(f.why)}</em></div>`).join("")}</div>
      <div class="xfoot"><span class="mono dim">${esc(r.root)}</span><div class="spacer"></div>
        <button class="btn" id="liMore">Import another…</button><button class="btn accent" id="liShow">Show in Finder</button></div>`;
    $("#liShow").onclick = () => api("POST", "/api/library/reveal", {}).catch(alertErr);
    $("#liMore").onclick = () => ask();
  };
  dlg.classList.remove("hidden");
  ask();
}
$("#libImportHome").onclick = () => openLibImport().catch(alertErr);
$("#libImport").onclick = () => openLibImport().catch(alertErr);

// ------------------------------------------------------------ harvest preview in the sampler
// a find shows in the big waveform and plays; nothing is kept until you hit Keep
async function previewHarvest(it) {
  SPlay.stop();
  HV.prev = it; HV.sub = null;
  $("#sampler").classList.add("previewing");
  $("#hPrevBar").classList.remove("hidden");
  $("#sLib").classList.add("hidden");
  $("#hPrevName").textContent = it.label.split(" · ")[0];
  const beats = (it.t1 - it.t0) / (60 / S.project.out.bpm);
  $("#hPrevInfo").textContent = [laneLabelOf(it.lane), ...it.label.split(" · ").slice(1),
    beats >= 1 ? `${+beats.toFixed(2)} beats` : `${Math.round((it.t1 - it.t0) * 1000)} ms`, hvLoops(it) ? "loops" : ""].filter(Boolean).join(" · ");
  if ($("#sSel")) $("#sSel").style.display = "none";
  drawSampleWave(); drawCtx();
  await audition(it, hvLoops(it));
}
function drawHarvestPreview() {
  const it = HV.prev, wrap = $("#sWrap");
  drawSpectral(layer(wrap, "w"), S.waves[it.lane] || S.waves.mix, it.t0, it.t1, { map: (t) => arrMap(t, it.lane) });
  const o = S.project.out;
  drawGridLines(layer(wrap, "g"), it.t0, it.t1, o.bpm, o.bar1, { labels: true });
  const { ctx, w, h } = fit(layer(wrap, "o"));
  ctx.font = "11px Inter, sans-serif"; ctx.fillStyle = "rgba(255,255,255,.55)";
  const x = (t) => ((t - it.t0) / (it.t1 - it.t0)) * w, sub = HV.subDrag || HV.sub;
  if (sub) {
    const a = x(sub.t0), b = x(sub.t1), beats = (sub.t1 - sub.t0) / (60 / o.bpm);
    ctx.fillStyle = "rgba(59,130,246,.25)"; ctx.fillRect(a, 0, b - a, h);
    ctx.fillStyle = "#3b82f6"; ctx.fillRect(a, 0, 2, h); ctx.fillRect(b - 2, 0, 2, h);
    const lb = `⟳ ${beats >= 0.1 ? `${+beats.toFixed(2)} beat${Math.abs(beats - 1) < 0.005 ? "" : "s"}` : `${Math.round((sub.t1 - sub.t0) * 1000)} ms`}`;
    ctx.font = "700 10px JetBrains Mono, Menlo, monospace";
    const lw = ctx.measureText(lb).width + 10, lx = Math.max(a + 2, Math.min(w - lw, b - lw - 4));
    ctx.fillStyle = "#3b82f6"; ctx.fillRect(lx, 22, lw, 16);
    ctx.fillStyle = "#fff"; ctx.fillText(lb, lx + 5, 34);
    ctx.font = "11px Inter, sans-serif"; ctx.fillStyle = "rgba(255,255,255,.55)";
  }
  ctx.fillText(sub ? "Keep takes just the highlighted part · Esc goes back to all of it" : "Drag to loop just a part of it · Keep makes it a sample", 10, h - 10);
}
function hvPrevState() {
  const on = !!(HV.prev && AU.it && (AU.it === HV.prev || AU.it === HV.sub));
  $("#hPrevPlay").textContent = on ? "■ Stop" : "▶ Play";
  $("#hPrevPlay").classList.toggle("on", on);
  $$("#hItems .hItem").forEach((x) => {
    const on = !!AU.it && x.dataset.k === hvKey(AU.it);
    x.classList.toggle("playing", on);
    const b = x.querySelector(".hplay");
    if (b) { b.textContent = on ? "■" : "▶"; b.classList.toggle("on", on); }
  });
}
function endPreview(quiet) {
  stopAudition(true);
  HV.prev = null; HV.sub = null;
  $("#sampler").classList.remove("previewing");
  $("#hPrevBar").classList.add("hidden");
  $("#sLib").classList.remove("hidden");
  if ($("#sSel")) $("#sSel").style.display = "";
  if (!quiet) { drawSampleWave(); drawCtx(); showSel(); }
}
$("#hPrevPlay").onclick = () => {
  const it = HV.sub || HV.prev;
  if (!it) return;
  if (AU.it === it) stopAudition(); else audition(it, hvLoops(it)).catch(alertErr);
};
$("#hPrevKeep").onclick = () => { const it = HV.sub || HV.prev; if (it) keepHarvest([it]).catch(alertErr); };
$("#hPrevClose").onclick = () => endPreview();
// a part of the preview: drag to highlight (it loops, and Keep takes just that), drag an edge to adjust, click to clear.
// Snaps to beats, or to 16ths when the preview is short; alt: anywhere
function clearSub() {
  if (!HV.sub) return;
  const was = AU.it === HV.sub;
  HV.sub = null; drawHarvestPreview(); drawCtx();
  if (was) audition(HV.prev, hvLoops(HV.prev)).catch(alertErr);
}
const subEdge = (x, r) => {                      // near an edge: the other one, which stays put
  const it = HV.prev, sub = HV.sub;
  if (!it || !sub) return null;
  const px = (t) => r.left + ((t - it.t0) / (it.t1 - it.t0)) * r.width, da = Math.abs(x - px(sub.t0)), db = Math.abs(x - px(sub.t1));
  return Math.min(da, db) > 7 ? null : da < db ? sub.t1 : sub.t0;
};
$("#sWrap").addEventListener("mousedown", (e) => {
  const it = HV.prev;
  if (!it || e.button !== 0) return;
  e.preventDefault();
  const r = e.currentTarget.getBoundingClientRect(), o = S.project.out, beat = 60 / o.bpm;
  const g = it.t1 - it.t0 > 8.5 * beat ? beat : beat / 4;
  const tAt = (x) => Math.max(it.t0, Math.min(it.t1, it.t0 + ((x - r.left) / r.width) * (it.t1 - it.t0)));
  const snap = (t, ev) => (ev.altKey ? t : Math.max(it.t0, Math.min(it.t1, o.bar1 + Math.round((t - o.bar1) / g) * g)));
  const hold = subEdge(e.clientX, r), from = hold !== null ? hold : snap(tAt(e.clientX), e);
  let moved = false;
  const move = (ev) => {
    if (!moved && Math.abs(ev.clientX - e.clientX) < 4) return;
    moved = true;
    const t = snap(tAt(ev.clientX), ev);
    HV.subDrag = { t0: Math.min(from, t), t1: Math.max(from, t) };
    drawHarvestPreview();
  };
  const up = () => {
    window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up);
    const d = HV.subDrag; HV.subDrag = null;
    if (HV.prev !== it) return;
    if (!moved) { if (hold === null) clearSub(); return; }
    if (d && d.t1 - d.t0 > 0.02) {
      const beats = (d.t1 - d.t0) / beat;
      HV.sub = { kind: "loop", strip: true, lane: it.lane, t0: d.t0, t1: d.t1,
        label: `${laneLabelOf(it.lane)} ${barPos(d.t0)} · ${+beats.toFixed(2)} beat${Math.abs(beats - 1) < 0.005 ? "" : "s"}` };
      audition(HV.sub, true).catch(alertErr);
    }
    drawHarvestPreview(); drawCtx();
  };
  window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
});

// ------------------------------------------------------------ sound output: which device, and a test chime
async function refreshOutput(fresh) {
  try {
    const r = await api("GET", `/api/player/output${fresh ? "?fresh=true" : ""}`);
    if (S.status && S.status.player) S.status.player.available = r.available;     // the next song loaded plays there
    $("#outName").textContent = r.available ? (r.current || "default") : "browser";
    $("#outBtn").classList.toggle("warn", !r.available);
    if (r.choice && !r.connected) $("#outName").textContent = `${r.current || "Mac output"} (${r.choice} unplugged)`;
    $("#outBtn").title = r.available ? `Playing through ${r.current}${r.choice ? (r.connected ? "" : `: ${r.choice} is unplugged, it switches back when you plug it in`) : " (following the Mac's sound output)"}` :
      `Razormatic can't reach a sound output (${r.error || "no device"}), so the browser plays instead`;
    return r;
  } catch (e) { return null; }
}
async function openOutMenu() {
  const menu = $("#outMenu");
  if (!menu.classList.contains("hidden")) { menu.classList.add("hidden"); return; }
  menu.innerHTML = `<div class="k">SOUND OUTPUT</div><div class="dim tiny" style="padding:4px 8px">looking for devices…</div>`;
  menu.classList.remove("hidden");
  const r = await refreshOutput(true);
  if (!r) return;
  menu.innerHTML = `
    <div class="k">SOUND OUTPUT</div>
    <button data-dev="" class="${r.choice ? "" : "on"}">Follow the Mac's output${r.mac ? ` · ${esc(r.mac)}` : ""}</button>
    ${r.devices.map((d) => `<button data-dev="${esc(d)}" class="${r.choice === d ? "on" : ""}">${esc(d)}${r.choice === d && !r.connected ? ` <span class="dim">· unplugged</span>` : ""}</button>`).join("")}
    <div class="sep"></div>
    <button id="outTest">▶ Test sound</button>
    ${r.error ? `<div class="err">${esc(r.error)}</div>` : ""}`;
  menu.classList.remove("hidden");
  menu.querySelectorAll("[data-dev]").forEach((b) => (b.onclick = async () => {
    await api("POST", "/api/player/output", { name: b.dataset.dev }).catch(alertErr);
    await refreshOutput(); menu.classList.add("hidden");
    flash(`Sound: ${$("#outName").textContent}`);
  }));
  $("#outTest").onclick = () => api("POST", "/api/player/output", { test: true }).catch(alertErr);
}
$("#outBtn").onclick = (e) => { e.stopPropagation(); openOutMenu().catch(alertErr); };
document.addEventListener("click", (e) => { if (!e.target.closest(".outwrap")) $("#outMenu").classList.add("hidden"); });
refreshOutput();
setInterval(refreshOutput, 4000);     // headphones in / out: the name follows

// ------------------------------------------------------------ the instrument split: cloud GPU only
async function loadCloud() {
  try {
    const st = await api("GET", "/api/settings"), why = $("#instWhy");
    why.textContent = st.cloud_ready ? `Instruments runs on a cloud GPU (Modal ${st.cloud_gpu}) · a few minutes, a few cents` : `Instruments needs a cloud GPU. ${st.cloud_why}`;
    why.classList.toggle("err", !st.cloud_ready);
  } catch (e) { /* the split itself says what's wrong */ }
}
loadCloud();

$("#sGenKit").onclick = async () => {
  try {
    if (!HV.items) await scanHarvest();
    if (!HV.items || !hvAll().length) return flash("Nothing clear enough in this song to build a kit from");
    await keepBest();
  } catch (e) { alertErr(e); }
};

// a page that was reloaded mid-loop: nothing here controls that sound any more, so start quiet
api("POST", "/api/player/preview", { stop: true }).catch(() => {});

// ------------------------------------------------------------ calm redesign: Sampler rail/deck tabs & DJS tab
$$("#sRailTabs button").forEach((b) => (b.onclick = () => {
  const rail = b.dataset.rail;
  $$("#sRailTabs button").forEach((x) => x.classList.toggle("on", x === b));
  $("#sListPane")?.classList.toggle("hidden", rail !== "samples");
  $("#sHarvestPane")?.classList.toggle("hidden", rail !== "harvest");
}));
$$("#sDeckTabs button").forEach((b) => (b.onclick = () => {
  const deck = b.dataset.deck;
  $$("#sDeckTabs button").forEach((x) => x.classList.toggle("on", x === b));
  $$("#sBottom .sDeckPane, .sDeckBody .sDeckPane").forEach((p) => p.classList.toggle("hidden", p.dataset.pane !== deck));
}));

let djsSrc = "samples";
async function renderDjsPicker() {
  const list = $("#djsPickList");
  if (!list || !S.project) return;
  $$("#djsSrcFilt button").forEach((b) => b.classList.toggle("on", b.dataset.src === djsSrc));
  if (djsSrc === "harvest") {
    const items = (typeof hvAll === "function" ? hvAll() : []) || [];
    if (!items.length) {
      list.innerHTML = `<span class="dim tiny">Scan the song in Sampler or Flip first to browse Harvest hits.</span>`;
      return;
    }
    list.innerHTML = items.slice(0, 50).map((it, i) => {
      const name = (it.label || it.kind || "hit").split(" · ")[0];
      return `<div class="fl-pick-row"><div class="fl-pick-meta" data-djs-h="${i}"><b>${esc(name)}</b><span>${esc(it.lane || "")}</span></div></div>`;
    }).join("");
    list.querySelectorAll("[data-djs-h]").forEach((el) => (el.onclick = () => audition(items[Number(el.dataset.djsH)]).catch(alertErr)));
    return;
  }
  const samples = await api("GET", `/api/projects/${S.project.id}/samples`).catch(() => []);
  if (!samples.length) {
    list.innerHTML = `<span class="dim tiny">No samples yet. Keep hits in Sampler or bounce a loop in Flip.</span>`;
    return;
  }
  list.innerHTML = samples.map((s) => `<div class="fl-pick-row"><div class="fl-pick-meta" data-djs-s="${esc(s.id)}"><b>${esc(s.name)}</b><span>sample</span></div></div>`).join("");
  list.querySelectorAll("[data-djs-s]").forEach((el) => (el.onclick = async () => {
    try {
      SM.cur = el.dataset.djsS;
      await openSample(SM.cur);
      setScreen("djs");
    } catch (e) { alertErr(e); }
  }));
}
$$("#djsSrcFilt button").forEach((b) => (b.onclick = () => {
  djsSrc = b.dataset.src;
  renderDjsPicker().catch(alertErr);
}));
async function openDjs() {
  if (!S.project) return;
  setScreen("djs");
  steps(4);
  if (typeof renderPads === "function") renderPads();
  await renderDjsPicker();
}
api("POST", "/api/player", { playing: false }).catch(() => {});
// anything that failed without its own message
window.addEventListener("unhandledrejection", (e) => { console.error(e.reason); if (e.reason && e.reason.message) flash(`Didn't work: ${e.reason.message}`); });

showHome().catch(alertErr);

// ------------------------------------------------------------ Remix tab (v2 cockpit)
let _rxProjectsCache = [];

function parseCamelot(key) {
  if (!key || typeof key !== "string") return null;
  const m = key.trim().toUpperCase().match(/^([1-9]|1[0-2])([AB])$/);
  if (!m) return null;
  return { num: parseInt(m[1], 10), letter: m[2] };
}

function camelotMatch(keyA, keyB) {
  const a = parseCamelot(keyA);
  const b = parseCamelot(keyB);
  if (!a || !b) return "none";
  if (a.num === b.num && a.letter === b.letter) return "exact";
  if (a.num === b.num && a.letter !== b.letter) return "harmonic";
  if (a.letter === b.letter) {
    const diff = Math.abs(a.num - b.num);
    if (diff === 1 || diff === 11) return "harmonic";
  }
  return "none";
}

function camelotShiftSemitones(fromKey, toKey) {
  const a = parseCamelot(fromKey);
  const b = parseCamelot(toKey);
  if (!a || !b) return null;
  if (a.letter !== b.letter) return null;
  // Each step on the Camelot wheel is +7 semitones (perfect fifth) mod 12
  let step = (b.num - a.num + 12) % 12;
  let semi = (step * 7) % 12;
  if (semi > 6) semi -= 12;
  return semi;
}

function rxFormatOption(proj, matchKind) {
  const name = proj.name || proj.id;
  const bpm = proj.bpm ? `${Math.round(Number(proj.bpm))} BPM` : "BPM ?";
  const key = proj.key || "Key ?";
  const stemTxt = proj.has_stems ? " · Stems ✓" : "";
  if (matchKind === "exact") return `★ ${name} — ${bpm} · ${key} (Exact)${stemTxt}`;
  if (matchKind === "harmonic") return `✦ ${name} — ${bpm} · ${key} (Harmonic)${stemTxt}`;
  return `${name} — ${bpm} · ${key}${stemTxt}`;
}

function rxRenderPicker(selectId, refKey, refBpm) {
  const sel = $(selectId);
  if (!sel) return;
  const curPid = S.project ? S.project.id : "";
  const list = (_rxProjectsCache || []).filter((p) => p && p.id && p.id !== curPid);
  const normRef = parseCamelot(refKey) ? refKey.trim().toUpperCase() : null;

  const optVal = (p) => p.source_id ? `${p.id}::${p.source_id}` : p.id;
  if (!normRef) {
    sel.innerHTML = `<option value="">Select previous track…</option>` +
      list.map((p) => `<option value="${esc(optVal(p))}">${esc(rxFormatOption(p, "none"))}</option>`).join("");
    return;
  }

  const bpmDist = (p) => (refBpm && p.bpm ? Math.abs(Number(p.bpm) - Number(refBpm)) : 999);
  const matches = [];
  const others = [];
  for (const p of list) {
    const mk = camelotMatch(normRef, p.key);
    if (mk === "exact" || mk === "harmonic") matches.push({ p, mk });
    else others.push(p);
  }
  matches.sort((a, b) => {
    if (a.mk !== b.mk) return a.mk === "exact" ? -1 : 1;
    return bpmDist(a.p) - bpmDist(b.p);
  });

  let html = `<option value="">Select previous track…</option>`;
  if (matches.length) {
    html += `<optgroup label="${esc(`Harmonic Matches (for ${normRef})`)}">` +
      matches.map(({ p, mk }) => `<option value="${esc(optVal(p))}">${esc(rxFormatOption(p, mk))}</option>`).join("") +
      `</optgroup>`;
  }
  if (others.length) {
    html += `<optgroup label="All Other Tracks">` +
      others.map((p) => `<option value="${esc(optVal(p))}">${esc(rxFormatOption(p, "none"))}</option>`).join("") +
      `</optgroup>`;
  }
  sel.innerHTML = html;
}

function rxRenderPickers() {
  const { primary, donor } = rxSourcesByRole();
  const master = (S.project && S.project.master) || {};
  const refForB = (primary && primary.original_key) || master.key || null;
  const bpmForB = (primary && primary.original_bpm) || master.bpm || null;
  const refForA = (donor && donor.original_key) || null;
  const bpmForA = (donor && donor.original_bpm) || master.bpm || null;
  rxRenderPicker("#rxPickDonor", refForB, bpmForB);
  rxRenderPicker("#rxPickPrimary", refForA, bpmForA);
}

function rxRenderCompat() {
  const el = $("#rxCompat");
  if (!el) return;
  const { primary, donor } = rxSourcesByRole();
  if (!primary || !donor) {
    el.classList.add("hidden");
    return;
  }
  const kA = primary.original_key;
  const kB = donor.original_key;
  const mk = camelotMatch(kA, kB);
  el.classList.remove("hidden", "exact", "harmonic", "shift", "mismatch");
  if (mk === "exact") {
    el.classList.add("exact");
    el.textContent = `★ Exact Match: ${kA} ↔ ${kB}`;
  } else if (mk === "harmonic") {
    el.classList.add("harmonic");
    el.textContent = `✦ Harmonic Match: ${kA} ↔ ${kB}`;
  } else {
    const semi = camelotShiftSemitones(kB, kA);
    if (semi !== null) {
      el.classList.add("shift");
      const sign = semi > 0 ? "+" : "";
      el.textContent = `Key Shift: ${sign}${semi} st (${kA || "?"} ↔ ${kB || "?"})`;
    } else {
      el.classList.add("mismatch");
      el.textContent = `Mismatch: ${kA || "?"} ↔ ${kB || "?"}`;
    }
  }
}

async function rxLoadProjects() {
  try {
    _rxProjectsCache = await api("GET", "/api/sources/library");
  } catch (_) {
    try {
      _rxProjectsCache = await api("GET", "/api/projects");
    } catch (_2) {
      _rxProjectsCache = [];
    }
  }
  rxRenderPickers();
}

async function rxPickPrevious(role, rawVal) {
  if (!S.project || !rawVal) return;
  const [srcPid, srcId] = rawVal.includes("::") ? rawVal.split("::", 2) : [rawVal, null];
  const trackName = role === "primary" ? "Track A" : "Track B";
  const status = $("#rxStatus");
  rxSetCardState(role, "Loading…", "busy", `Loading previous track…`, "busy");
  if (status) status.textContent = `Attaching track as ${trackName}…`;
  try {
    const payload = { source_project_id: srcPid, role };
    if (srcId) payload.source_id = srcId;
    const res = await api("POST", `/api/projects/${S.project.id}/sources/from-project`, payload);
    S.project = await api("GET", `/api/projects/${S.project.id}`);
    renderRemix();
    if (status) status.textContent = `Loaded ${trackName}: ${res.source.label} (${res.source.original_bpm} BPM, ${res.source.original_key || "key ?"})`;
  } catch (e) {
    rxSetCardState(role, "Error", "busy", `Failed: ${e.message || e}`, "err");
    if (status) status.textContent = `Error: ${e.message || e}`;
    alertErr(e);
  }
}

function rxCurrentMasterBpm() {
  const inp = $("#rmMasterBpm");
  const fromInp = inp ? parseFloat(inp.value) : NaN;
  if (!isNaN(fromInp) && fromInp >= 60 && fromInp <= 200) return fromInp;
  return (S.project && S.project.master && Number(S.project.master.bpm)) || 126;
}

const RX_PRESETS = {
  razormaid: "Build an extended Razormaid-style club edit. Start with a 32-bar DJ intro using Track B's drums, teasing Track A's chorus vocals at bar 17 with a high-pass filter sweep. Drop into Track A's verse at bar 33 over Track B's drums and bass, build tension with a 4-bar high-pass sweep into the chorus, include a stripped-back 16-bar vocal/synth breakdown in the middle, hit one final peak chorus, and finish with a clean 16-bar drum outro.",
  drumswap: "Keep Track A's full original song structure from start to finish, but mute Track A's original drums and bass. Lock Track B's drums and bass underneath the entire arrangement, adding 4-bar high-pass filter sweeps on the drums right before each chorus to make the drops hit harder.",
  dub: "Strip out the verses and build a hypnotic club dub. Run Track B's drums and bass as a steady groove, weave in Track A's synths/other stem with slow low-pass filter sweeps, and drop in short, filtered vocal chops from Track A's highest-energy chorus every 16 bars.",
  djtool: "Create a tight 96-bar peak-time DJ tool: 8-bar drum intro from Track B, straight into Track A's highest-energy chorus layered over Track B's groove, an 8-bar breakdown with a rising high-pass sweep, a final full-energy drop, and an 8-bar mix-out.",
  mashup: "Use Track B's drums, bass, and synths as the full instrumental bed, and lay Track A's vocals cleanly on top. Give a 16-bar instrumental DJ intro before the vocals enter, slightly lower Track B's synths (-3 dB) whenever Track A's vocals are active, and end with a 16-bar instrumental outro.",
  extended: "Using only Track A's stems, create a DJ-friendly extended edit. Build a 16-bar DJ intro by looping Track A's cleanest drum section with a gradual low-pass filter opening, transition smoothly into the original song's verse and chorus structure, and add a 16-bar drum-only mix-out at the end.",
  breakbeat: "Build a punchy breakbeat/electro club rework. Start with a 16-bar stripped drum intro from Track B, bring in Track B's bassline at bar 17, and chop Track A's vocals and synths into tight 4-bar and 8-bar stabs over the groove. Drop the drums completely for 2 bars before every major chorus hit, use sharp high-pass filter sweeps on transitions, and close with a 16-bar beat-only outro.",
  disco12: "Transform Track A into a classic extended 12-inch disco mix. Open with a 32-bar groove intro layering Track B's drums with Track A's bass and a slow low-pass filter opening on Track A's synths. Let Track A's main verse and chorus breathe, then build an extended 32-bar mid-track breakdown—16 bars of just vocals, bass, and synths, followed by a 16-bar drum rebuild—before launching into a final double chorus and a 24-bar groove outro.",
};

function rxPresetText(key) {
  return RX_PRESETS[key] || "";
}

function rxSourcesByRole() {
  const sources = (S.project && Array.isArray(S.project.sources)) ? S.project.sources : [];
  const rev = [...sources].reverse();
  const primary = rev.find((s) => s.role === "primary") || null;
  const donor = rev.find((s) => s.role === "donor") || null;
  const active = [primary, donor].filter(Boolean);
  return { primary, donor, all: active.length ? active : sources };
}

function rxSetCardState(role, badgeText, badgeKind, statusText, statusKind) {
  const cap = role === "primary" ? "Primary" : "Donor";
  const badge = $(`#rxBadge${cap}`);
  const state = $(`#rxState${cap}`);
  if (badge && badgeText !== null) {
    badge.textContent = badgeText;
    badge.className = `rxbadge${badgeKind ? ` ${badgeKind}` : ""}`;
  }
  if (state && statusText !== null) {
    state.textContent = statusText;
    state.className = `rxcardstatus small mono${statusKind ? ` ${statusKind}` : ""}`;
  }
}

function rxRenderCard(role, src) {
  const cap = role === "primary" ? "Primary" : "Donor";
  const drop = $(`#rxDrop${cap}`);
  const stats = $(`#rxStats${cap}`);
  const secs = $(`#rxSecs${cap}`);
  const hls = $(`#rxHl${cap}`);
  if (!drop || !stats || !secs) return;
  if (!src) {
    drop.textContent = role === "primary" ? "Drop Track A audio here (or click to choose)" : "Drop Track B audio here (or click to choose)";
    stats.innerHTML = "";
    secs.innerHTML = "";
    if (hls) hls.innerHTML = "";
    rxSetCardState(role, "Empty", "", "", "");
    return;
  }
  drop.textContent = `${src.label || src.source_id} (${src.source_id})`;
  const stemKeys = Object.keys(src.stems || {}).filter((k) => k !== "model");
  const secList = Array.isArray(src.sections) ? src.sections : [];
  const isReady = stemKeys.length > 0 && secList.length > 0;
  if (isReady) {
    rxSetCardState(role, "✓ Ready", "ready", `${stemKeys.length} stems · ${secList.length} sections ready`, "");
  } else if (stemKeys.length > 0) {
    rxSetCardState(role, "Stems done", "loaded", "Run Prep All to finish section detection", "");
  } else {
    rxSetCardState(role, "✓ Loaded", "loaded", "Analyzed & warped · click Prep All for stems & sections", "");
  }
  const chips = [
    `<span class="chip mono">${src.original_bpm ? `${Number(src.original_bpm).toFixed(1)} BPM` : "BPM ?"}</span>`,
    `<span class="chip">${esc(src.original_key || "Key ?")}</span>`,
    `<span class="chip">${esc(src.beat_engine || "engine ?")}</span>`,
    stemKeys.length
      ? `<span class="chip ok">Stems: ${stemKeys.length} (${esc(src.stems.model || "ok")})</span>`
      : `<span class="chip">No stems yet</span>`,
  ];
  stats.innerHTML = chips.join("");
  secs.innerHTML = secList.length
    ? secList.map((s) => `<span class="rxpill" title="Bars ${s.start_bar}–${s.end_bar} · Energy ${s.energy ?? ""}">${esc(s.label)} ${s.start_bar}–${s.end_bar}</span>`).join("")
    : `<span class="dim small">No sections detected yet</span>`;
  if (hls) {
    const hlList = Array.isArray(src.highlights) ? src.highlights : [];
    const hlIcon = { spoken_word: "🗣 Spoken", vocal_hook: "🎤 Hook", chant: "📣 Chant", ad_lib: "✨ Ad-lib", instrumental_hook: "🎹 Riff" };
    hls.innerHTML = hlList.map((h) => {
      const tip = [h.transcript_or_desc || "", h.remix_tip ? `Tip: ${h.remix_tip}` : ""].filter(Boolean).join(" · ");
      const lbl = hlIcon[h.type] || h.type;
      return `<span class="rxhl ${esc(h.type || "")}" title="${esc(tip)}">${lbl} ${h.start_bar}–${h.end_bar}</span>`;
    }).join("");
  }
}

function renderRemix() {
  if (!S.project) return;
  const { primary, donor } = rxSourcesByRole();
  rxRenderCard("primary", primary);
  rxRenderCard("donor", donor);
  const master = S.project.master;
  const meta = $("#rxMeta");
  if (meta && master) {
    meta.textContent = `Project: ${S.project.id} · ${master.key || "—"} · ${master.total_bars || 160} bars`;
  }
  const bpmIn = $("#rmMasterBpm");
  if (bpmIn && master && master.bpm && document.activeElement !== bpmIn) {
    bpmIn.value = Number(master.bpm);
  }
  const btnA = $("#rmBpmA");
  const btnB = $("#rmBpmB");
  if (btnA) {
    btnA.classList.toggle("hidden", !(primary && primary.original_bpm));
    if (primary && primary.original_bpm) btnA.title = `Match Master BPM to Track A (${Number(primary.original_bpm).toFixed(1)} BPM)`;
  }
  if (btnB) {
    btnB.classList.toggle("hidden", !(donor && donor.original_bpm));
    if (donor && donor.original_bpm) btnB.title = `Match Master BPM to Track B (${Number(donor.original_bpm).toFixed(1)} BPM)`;
  }
  rxRenderCompat();
  rxRenderPickers();
  rxRenderPinnedChops();
}

function rxRenderPinnedChops() {
  const el = $("#rxPinned");
  if (!el) return;
  const samples = (S.project && S.project.samples) || {};
  const pinned = Object.entries(samples).filter(([, s]) => s && s.include_in_remix);
  if (!pinned.length) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }
  el.classList.remove("hidden");
  el.innerHTML = `<span class="lbl">PINNED CHOPS</span>` + pinned.map(([sid, s]) => {
    const bars = (s.start_bar && s.end_bar) ? ` ${s.start_bar}–${s.end_bar}` : "";
    const stem = s.stem || s.lane || "";
    return `<span class="rxpinchip" title="${esc(`${s.name || sid} · ${stem}${bars}`)}">${esc(s.name || sid)}<small class="dim">${esc(stem ? ` · ${stem}` : "")}${bars}</small><button data-unpin="${esc(sid)}" title="Remove from Remix AI">×</button></span>`;
  }).join("");
  el.querySelectorAll("[data-unpin]").forEach((b) => {
    b.onclick = async () => {
      try {
        const sid = b.dataset.unpin;
        await api("PATCH", `/api/projects/${S.project.id}/samples/${encodeURIComponent(sid)}/remix`, { include_in_remix: false });
        if (S.project.samples && S.project.samples[sid]) S.project.samples[sid].include_in_remix = false;
        rxRenderPinnedChops();
      } catch (e) { alertErr(e); }
    };
  });
}

async function rxApplyMasterBpm(bpmVal) {
  if (!S.project) return;
  const bpm = parseFloat(bpmVal);
  if (isNaN(bpm) || bpm < 60 || bpm > 200) {
    flash("Master BPM must be between 60 and 200");
    return;
  }
  const status = $("#rxStatus");
  const btn = $("#rmMasterApply");
  if (btn) btn.disabled = true;
  if (status) status.textContent = `Updating Master BPM to ${bpm} and re-warping…`;
  try {
    const updated = await api("PATCH", `/api/projects/${S.project.id}/master`, { bpm, rewarp: true });
    S.project = updated;
    renderRemix();
    const presetSel = $("#rxPreset");
    if (presetSel && presetSel.value && $("#rxPrompt")) {
      $("#rxPrompt").value = rxPresetText(presetSel.value);
    }
    const n = (updated.rewarped_sources || []).length;
    if (status) status.textContent = `Master BPM set to ${bpm}${n ? ` (re-warped ${n} source(s))` : ""}.`;
    flash(`Master BPM: ${bpm}`);
  } catch (e) {
    if (status) status.textContent = `BPM error: ${e.message || e}`;
    alertErr(e);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function rxRefreshKeyStatus() {
  try {
    const st = await api("GET", "/api/settings");
    const ok = !!st.has_gemini_key;
    const badge = $("#rxKeyBadge");
    const form = $("#rxKeyForm");
    if (badge) {
      badge.textContent = ok ? `Gemini key: configured (${st.gemini_model || "gemini-3.5-flash-lite"})` : "Gemini key: not set";
      badge.classList.toggle("ok", ok);
      badge.classList.toggle("warn", !ok);
    }
    if (form) form.classList.toggle("hidden", ok);
  } catch (_) {}
}

async function rxSaveKey() {
  const inp = $("#rxKeyInput");
  const key = inp ? inp.value.trim() : "";
  if (!key) return flash("Paste a GEMINI_API_KEY first");
  try {
    await api("PATCH", "/api/settings", { gemini_api_key: key });
    if (inp) inp.value = "";
    await rxRefreshKeyStatus();
    flash("Gemini API key saved");
  } catch (e) {
    alertErr(e);
  }
}

async function rxGenerateRemix() {
  if (!S.project) return;
  const promptText = ($("#rxPrompt") && $("#rxPrompt").value.trim()) || "";
  if (!promptText) return flash("Select a starter prompt or enter remix instructions first");
  const status = $("#rxStatus");
  const btn = $("#rxGenerate");
  const selModel = ($("#rxModel") && $("#rxModel").value) || "gemini-3.5-flash";
  const t0 = Date.now();
  const timer = setInterval(() => {
    const secs = Math.floor((Date.now() - t0) / 1000);
    if (status) status.textContent = `Generating with ${selModel} & exporting .als… (${secs}s)`;
  }, 1000);
  if (btn) btn.disabled = true;
  if (status) status.textContent = `Generating with ${selModel} & exporting .als… (0s)`;
  try {
    const ctrl = new AbortController();
    const abortId = setTimeout(() => ctrl.abort(), 75000);
    const resp = await fetch(`/api/projects/${S.project.id}/remix-generate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: promptText, auto_export: true, model: selModel }),
      signal: ctrl.signal,
    });
    clearTimeout(abortId);
    if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).detail || resp.statusText);
    const r = await resp.json();
    S.project = await api("GET", `/api/projects/${S.project.id}`);
    renderRemix();
    const parts = [`Generated ${r.lane_count} lane(s), ${r.clip_count} clip(s)`];
    if (r.als_path) parts.push(`→ ${r.als_path}`);
    if (status) status.textContent = parts.join(" ");
    flash(`Generated ${r.lane_count} lanes / ${r.clip_count} clips`);
  } catch (e) {
    const msg = e && e.name === "AbortError"
      ? `Timed out after 75s on ${selModel}. Try switching to gemini-3.5-flash-lite (fast).`
      : (e.message || e);
    if (status) status.textContent = `Generate error: ${msg}`;
    alertErr(new Error(msg));
  } finally {
    clearInterval(timer);
    if (btn) btn.disabled = false;
  }
}

async function openRemix() {
  if (!S.project) return;
  setScreen("remix");
  try {
    S.project = await api("GET", `/api/projects/${S.project.id}`);
  } catch (_) {}
  renderRemix();
  rxRefreshKeyStatus();
  rxLoadProjects();
}

let _rxUploading = 0;
function rxSyncPrepBtn() {
  const btn = $("#rxPrepAll");
  if (!btn) return;
  if (_rxUploading > 0) {
    btn.disabled = true;
    btn.textContent = "Analyzing tracks…";
  } else {
    btn.disabled = false;
    btn.textContent = "Prep All (Warp + Stems + Sections)";
  }
}

async function rxUploadSource(role, file) {
  if (!S.project || !file) return;
  const status = $("#rxStatus");
  const trackName = role === "primary" ? "Track A" : "Track B";
  const cap = role === "primary" ? "Primary" : "Donor";
  const drop = $(`#rxDrop${cap}`);
  if (drop) drop.textContent = file.name;
  _rxUploading++;
  rxSyncPrepBtn();
  rxSetCardState(role, "Analyzing…", "busy", `Uploading, tracking beats & warping ${file.name}…`, "busy");
  if (status) status.textContent = `Uploading & analyzing ${trackName} (${file.name})…`;
  try {
    const fd = new FormData();
    fd.append("file", file);
    const r = await fetch(`/api/projects/${S.project.id}/sources?role=${encodeURIComponent(role)}`, {
      method: "POST",
      body: fd,
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    const data = await r.json();
    S.project = await api("GET", `/api/projects/${S.project.id}`);
    renderRemix();
    if (status) status.textContent = `Loaded ${trackName}: ${data.source.source_id} (${data.source.label}) — ${data.source.original_bpm} BPM, ${data.source.original_key || "key ?"}`;
  } catch (e) {
    rxSetCardState(role, "Error", "busy", `Failed: ${e.message || e}`, "err");
    if (status) status.textContent = `Error: ${e.message || e}`;
    alertErr(e);
  } finally {
    _rxUploading = Math.max(0, _rxUploading - 1);
    rxSyncPrepBtn();
  }
}

async function rxPrepAll() {
  if (!S.project) return;
  const { all } = rxSourcesByRole();
  if (!all.length) {
    flash("Upload Track A or Track B first");
    return;
  }
  const quality = ($("#rxQuality") && $("#rxQuality").value) || "fast";
  const status = $("#rxStatus");
  const btn = $("#rxPrepAll");
  if (btn) btn.disabled = true;
  try {
    const qualityModels = { demucs: "htdemucs", demucs_ft: "htdemucs_ft", fast: "v1-Small", clean: "v1-Large", fission_cloud: "v1-Large (Modal)", inst: "deformer" };
    const wantModel = qualityModels[quality] || quality;
    let prepped = 0;
    for (const s of all) {
      const stemKeys = Object.keys(s.stems || {}).filter((k) => k !== "model");
      const secList = Array.isArray(s.sections) ? s.sections : [];
      const curModel = (s.stems && s.stems.model) || "";
      if (stemKeys.length > 0 && secList.length > 0 && curModel === wantModel) continue; // already ready at this quality
      const role = s.role === "primary" ? "primary" : "donor";
      const label = role === "primary" ? "Track A" : "Track B";
      rxSetCardState(role, "Prepping…", "busy", `Splitting stems (${quality}) & detecting sections…`, "busy");
      if (status) status.textContent = `Prepping ${label} (${s.label}): stems (${quality}) + sections…`;
      const res = await api("POST", `/api/projects/${S.project.id}/sources/${encodeURIComponent(s.source_id)}/prep`, { quality });
      if (res && res.job) {
        await runJob(res.job, `Prepping ${label} · ${s.label}`);
      }
      S.project = await api("GET", `/api/projects/${S.project.id}`);
      renderRemix();
      prepped++;
    }
    if (status) status.textContent = prepped ? `✓ Prep complete for ${prepped} source(s).` : "✓ Both tracks are already ready.";
    flash(prepped ? "Prep complete" : "Already prepped");
  } catch (e) {
    if (status) status.textContent = `Prep error: ${e.message || e}`;
    alertErr(e);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function rxCopyPrompt() {
  if (!S.project) return;
  const { primary, donor } = rxSourcesByRole();
  const promptText = ($("#rxPrompt") && $("#rxPrompt").value.trim()) || "";
  const lines = [
    `Razormatic v2 Project ID: ${S.project.id}`,
    `Master: ${S.project.master ? `${S.project.master.bpm} BPM, ${S.project.master.key || "—"}` : "default"}`,
  ];
  for (const [label, src] of [["Track A (primary)", primary], ["Track B (donor)", donor]]) {
    if (!src) continue;
    const secs = (src.sections || []).map((s) => `${s.label} (${s.start_bar}-${s.end_bar})`).join(", ");
    lines.push(`${label}: ${src.source_id} (${src.label}) — ${src.original_bpm} BPM, ${src.original_key || "?"}, stems: ${Object.keys(src.stems || {}).filter((k) => k !== "model").join("/") || "none"}`);
    if (secs) lines.push(`  Sections: ${secs}`);
  }
  lines.push("", "Instructions:", promptText || "(Enter arrangement instructions)");
  const full = lines.join("\n");
  try {
    await navigator.clipboard.writeText(full);
    flash("MCP prompt copied to clipboard");
    if ($("#rxStatus")) $("#rxStatus").textContent = "Copied MCP prompt to clipboard.";
  } catch (_) {
    if ($("#rxStatus")) $("#rxStatus").textContent = full;
  }
}

async function rxExportAls() {
  if (!S.project) return;
  const status = $("#rxStatus");
  if (status) status.textContent = "Exporting Ableton Live 12 .als…";
  try {
    const r = await api("POST", `/api/projects/${S.project.id}/export-als`, {});
    if (status) status.textContent = `Exported: ${r.output_als_path}`;
    flash("Exported .als");
  } catch (e) {
    if (status) status.textContent = `Export error: ${e.message || e}`;
    alertErr(e);
  }
}

async function rxOpenAls() {
  if (!S.project) return;
  const status = $("#rxStatus");
  try {
    const r = await api("POST", `/api/projects/${S.project.id}/open-als`, { mode: "reveal" });
    if (status) status.textContent = `Revealed: ${r.path}`;
  } catch (e) {
    if (status) status.textContent = `Reveal error: ${e.message || e}`;
    alertErr(e);
  }
}

function rxBindCard(cardId, inputId, btnId, dropId, role) {
  const card = $(cardId);
  const input = $(inputId);
  const btn = $(btnId);
  const dropEl = $(dropId);
  const openPicker = () => {
    if (!S.project) return alertErr(new Error("Open a project first before adding Track A or Track B."));
    if (input) input.click();
  };
  if (btn) btn.addEventListener("click", openPicker);
  if (dropEl) {
    dropEl.addEventListener("click", openPicker);
    dropEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openPicker(); }
    });
  }
  if (input) {
    input.addEventListener("change", () => {
      if (input.files && input.files[0]) rxUploadSource(role, input.files[0]);
      input.value = "";
    });
  }
  if (card) {
    let depth = 0;
    const onDragEnter = (e) => {
      e.preventDefault();
      e.stopPropagation();
      depth++;
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      card.classList.add("over");
    };
    const onDragOver = (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      card.classList.add("over");
    };
    const onDragLeave = (e) => {
      e.preventDefault();
      e.stopPropagation();
      depth = Math.max(0, depth - 1);
      if (depth === 0) card.classList.remove("over");
    };
    const onDrop = (e) => {
      e.preventDefault();
      e.stopPropagation();
      depth = 0;
      card.classList.remove("over");
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) rxUploadSource(role, f);
    };
    card.addEventListener("dragenter", onDragEnter);
    card.addEventListener("dragover", onDragOver);
    card.addEventListener("dragleave", onDragLeave);
    card.addEventListener("drop", onDrop);
  }
}

rxBindCard("#rxCardPrimary", "#rxFilePrimary", "#rxBtnPrimary", "#rxDropPrimary", "primary");
rxBindCard("#rxCardDonor", "#rxFileDonor", "#rxBtnDonor", "#rxDropDonor", "donor");
if ($("#rxPickPrimary")) {
  $("#rxPickPrimary").addEventListener("change", (e) => {
    const pid = e.target.value;
    e.target.value = "";
    if (pid) rxPickPrevious("primary", pid);
  });
}
if ($("#rxPickDonor")) {
  $("#rxPickDonor").addEventListener("change", (e) => {
    const pid = e.target.value;
    e.target.value = "";
    if (pid) rxPickPrevious("donor", pid);
  });
}
if ($("#rxPreset")) {
  $("#rxPreset").addEventListener("change", (e) => {
    const val = e.target.value;
    if (val && $("#rxPrompt")) $("#rxPrompt").value = rxPresetText(val);
  });
}
if ($("#rmMasterApply")) {
  $("#rmMasterApply").onclick = () => {
    const inp = $("#rmMasterBpm");
    if (inp) rxApplyMasterBpm(inp.value);
  };
}
if ($("#rmMasterBpm")) {
  $("#rmMasterBpm").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); rxApplyMasterBpm(e.target.value); }
  });
}
if ($("#rmBpmA")) {
  $("#rmBpmA").onclick = () => {
    const { primary } = rxSourcesByRole();
    if (primary && primary.original_bpm) rxApplyMasterBpm(Math.round(Number(primary.original_bpm) * 10) / 10);
  };
}
if ($("#rmBpmB")) {
  $("#rmBpmB").onclick = () => {
    const { donor } = rxSourcesByRole();
    if (donor && donor.original_bpm) rxApplyMasterBpm(Math.round(Number(donor.original_bpm) * 10) / 10);
  };
}
if ($("#newRemixBtn")) {
  $("#newRemixBtn").onclick = async () => {
    try {
      const p = await api("POST", "/api/projects/remix", {});
      S.project = p;
      S.loaded = null;
      await openRemix();
    } catch (e) {
      alertErr(e);
    }
  };
}
if ($("#rxPrepAll")) $("#rxPrepAll").onclick = () => rxPrepAll();
if ($("#rxGenerate")) $("#rxGenerate").onclick = () => rxGenerateRemix();
if ($("#rxKeySave")) $("#rxKeySave").onclick = () => rxSaveKey();
if ($("#rxCopyPrompt")) $("#rxCopyPrompt").onclick = () => rxCopyPrompt();
if ($("#rxExportAls")) $("#rxExportAls").onclick = () => rxExportAls();
if ($("#rxRevealAls")) $("#rxRevealAls").onclick = () => rxOpenAls();

// ------------------------------------------------------------ frameless window controls
(function initWinControls() {
  const pinBtn = $("#winPinBtn");
  const closeBtn = $("#winCloseBtn");
  const hasApi = () => !!(window.pywebview && window.pywebview.api);
  if (pinBtn) {
    pinBtn.onclick = async () => {
      if (!hasApi()) return flash("Pin toggle works in the desktop app window");
      try {
        const on = await window.pywebview.api.toggle_on_top();
        pinBtn.classList.toggle("on", !!on);
        pinBtn.title = on ? "Always on top: ON (click to unpin)" : "Always on top: OFF (click to pin)";
      } catch (_) {}
    };
  }
  if (closeBtn) {
    closeBtn.onclick = async () => {
      if (hasApi()) {
        try { await window.pywebview.api.close(); return; } catch (_) {}
      }
      window.close();
    };
  }
  document.addEventListener("keydown", (e) => {
    if (e.metaKey && (e.key === "q" || e.key === "w" || e.key === "Q" || e.key === "W")) {
      if (hasApi()) {
        e.preventDefault();
        window.pywebview.api.close().catch(() => {});
      }
    }
  });
})();
