// Rebuild tab: a blank timeline for putting the song back together (rebuild.py renders it).
// Loaded after app.js and uses its helpers ($, api, P, Sound, layer, fit, ...).
// A block: { id, sid, lane, at, off, len }. len past the end of its sound loops it. Seconds from bar 1.
const RB = { pid: null, bpm: 120, name: "", lanes: [], clips: [], info: {}, sel: new Set(), gaps: [], view: null, snap: 4, undo: [], redo: [],
  loop: null, clipboard: null, tray: "parts", samples: [], saving: Promise.resolve(), pos: 0 };
const RB_HEAD = 190;
const RB_PALETTE = ["#c4a2ff", "#ffd38a", "#6fe0ff", "#ff8fc8", "#b4e36b", "#ffb35c", "#7cf0b0"];
const rbId = () => Math.random().toString(36).slice(2, 10);
const rbBeat = () => 60 / RB.bpm, rbBar = () => 240 / RB.bpm;
const rbLen = (c) => (c.len != null ? c.len : Math.max(0.01, (RB.info[c.sid] || { secs: 1 }).secs - (c.off || 0)));
const rbTo = (c) => c.at + rbLen(c);
const rbCeil = (t, g = rbBar()) => Math.ceil(t / g - 1e-3) * g;
const rbEnd = () => rbCeil(Math.max(0, ...RB.clips.map(rbTo)));
const rbSnap = (t) => { const g = RB.snap * rbBeat(); return g ? Math.round(t / g) * g : t; };
const rbPos = (t) => { const b = Math.floor(t / rbBeat() + 1e-3); return `bar ${Math.floor(b / 4) + 1}${b % 4 ? `.${(b % 4) + 1}` : ""}`; };
const rbSel = () => RB.clips.filter((c) => RB.sel.has(c.id));
const rbLane = (id) => RB.lanes.find((l) => l.id === id);
function rbColor(l) { return l.src && l.src !== "samples" ? laneColor(l.src) : RB_PALETTE[RB.lanes.indexOf(l) % RB_PALETTE.length]; }
function rbView() {
  const all = Math.max(rbEnd() + 4 * rbBar(), 32 * rbBar()), v = RB.view;
  if (!v) return [0, all];
  const len = Math.max(rbBar(), Math.min(all * 1.5, v[1] - v[0])), a = Math.max(0, v[0]);
  return [a, a + len];
}

async function rbLoad() {
  if (RB.pid === S.project.id) {               // still here: pick up samples edited or deleted in the Sampler meanwhile
    await RB.saving;
    const r = await api("GET", `/api/projects/${RB.pid}/rebuild`), gone = RB.clips.filter((c) => !r.info[c.sid]).map((c) => c.sid);
    Object.assign(RB.info, r.info); RB.songBpm = r.song_bpm;
    if (gone.length) { gone.forEach((sid) => delete RB.info[sid]); RB.clips = RB.clips.filter((c) => RB.info[c.sid]); }
    if (!RB.clips.length) RB.bpm = r.bpm;
    return;
  }
  const r = await api("GET", `/api/projects/${S.project.id}/rebuild?prune=true`);
  RB.songBpm = r.song_bpm;
  Object.assign(RB, { pid: S.project.id, bpm: r.bpm, name: r.name, lanes: r.lanes, clips: r.clips, info: r.info,
    sel: new Set(), view: null, undo: [], redo: [], loop: null, clipboard: null, samples: [], pos: 0 });
}
async function openRebuild() {
  if (S.loaded !== S.project.id) await showMain();
  setScreen("rebuild"); steps(4);
  await rbLoad();
  await RB.saving;
  await P.load("rebuild");
  P.pos = Math.min(RB.pos, rbEnd()); if (P.pos) await P.seek(P.pos);
  $("#rbName").value = RB.name;
  rbBuild(); await rbTray();
}
// what the player needs besides the audio (called by P.load too)
const rbSetting = (l) => P.lane(`rb:${l.id}`, { gain_db: l.gain_db, mute: l.mute, solo: l.solo, eq_low: l.eq_low, eq_mid: l.eq_mid, eq_high: l.eq_high });
function rbSettings() { RB.lanes.forEach(rbSetting); }

// ---- changes: snapshot, change, save. Saves go one after another
const rbShot = () => JSON.stringify({ lanes: RB.lanes, clips: RB.clips });
function rbDone(before) {
  if (before) { if (before === rbShot()) return RB.saving; RB.undo.push(before); if (RB.undo.length > 60) RB.undo.shift(); RB.redo = []; }
  RB.gaps = [];
  rbDraw(); rbPanel();
  const pid = RB.pid, body = { name: RB.name, lanes: RB.lanes, clips: RB.clips.map(({ id, sid, lane, at, off, len, rev }) => ({ id, sid, lane, at, off: off || 0, len: len ?? null, rev: !!rev })) };
  const text = JSON.stringify(body);
  RB.saving = RB.saving.then(async () => {
    await api("PUT", `/api/projects/${pid}/rebuild`, JSON.parse(text));
    if (S.screen !== "rebuild" || S.project.id !== pid) return;
    if (P.fallback) { const a = $("#fallbackAudio"), t = a.currentTime, on = P.playing; a.src = `/api/projects/${pid}/rebuild.wav?v=${Date.now()}`; a.currentTime = t; if (on) a.play().catch(() => {}); }
    else rbSettings();
  }).catch(alertErr);
  return RB.saving;
}
function rbStep(from, to) {
  if (!from.length) return flash(from === RB.undo ? "Nothing to undo" : "Nothing to redo");
  to.push(rbShot());
  Object.assign(RB, JSON.parse(from.pop()));
  RB.clips = RB.clips.filter((c) => RB.info[c.sid]);              // its sample may be gone by now
  RB.sel = new Set([...RB.sel].filter((id) => RB.clips.some((c) => c.id === id)));
  rbBuild(); rbDone();
}

// ---- adding
function rbNewLane(name, src, set) {
  const l = { id: rbId(), name, src: src || null, gain_db: 0, eq_low: 0, eq_mid: 0, eq_high: 0, ...set, mute: false, solo: false };
  RB.lanes.push(l);
  return l;
}
// stretches of the song, each onto the lane for its stem: items [{ lane, t0, t1 }], all moved together so the first lands on `at` (default: the end)
async function rbAddSong(items, part, at) {
  await rbLoad();
  const got = await api("POST", `/api/projects/${S.project.id}/rebuild/blocks`, { items, part });
  if (!got.length) { flash("That stretch is silent"); return []; }
  const before = rbShot(), t0 = Math.min(...items.map((x) => x.t0)), base = at === undefined ? rbEnd() : at, ids = [];
  for (const g of got) {
    RB.info[g.sid] = g.info;
    const l = RB.lanes.find((x) => x.src === g.lane) || rbNewLane(g.label, g.lane, (({ gain_db = 0, eq_low = 0, eq_mid = 0, eq_high = 0 }) => ({ gain_db, eq_low, eq_mid, eq_high }))(S.lanes[g.lane] || {}));
    const c = { id: rbId(), sid: g.sid, lane: l.id, at: base + (g.t0 - t0), off: 0, len: null };
    RB.clips.push(c); ids.push(c.id);
  }
  RB.sel = new Set(ids);
  if (S.screen === "rebuild") rbBuild();
  rbDone(before);
  if (Math.abs(RB.songBpm - RB.bpm) > 0.01) return flash(`Added, but the song is at ${RB.songBpm} BPM now and this rebuild is at ${RB.bpm}, so it won't line up`), ids;
  flash(`${part || (got.length > 1 ? `${got.length} blocks` : got[0].info.name)} → ${rbPos(base)}${S.screen === "rebuild" ? "" : " of the rebuild (5 opens it)"}`);
  return ids;
}
// the lanes you're hearing in Arrange
function rbHeard() {
  const names = laneNames(), solo = names.some((n) => S.lanes[n] && S.lanes[n].solo);
  return names.filter((n) => S.lanes[n] && (solo ? S.lanes[n].solo : !S.lanes[n].mute));
}
const rbAddPart = (bl, name, at) => rbAddSong(rbHeard().map((lane) => ({ lane, t0: bl.a, t1: bl.b })), name, at);
const rbAddRange = () => (S.range ? rbAddSong(selAll().map((r) => ({ lane: r.lane, t0: r.t0, t1: r.t1 }))) : Promise.resolve(flash("Select part of a lane first")));
async function rbAddSample(sid, at, lane) {
  if (!RB.info[sid]) RB.info[sid] = await api("GET", `/api/projects/${S.project.id}/rebuild/info/${sid}`);
  const before = rbShot(), i = RB.info[sid];
  const l = lane || rbNewLane(shortName(i.name).slice(0, 40), null);
  const c = { id: rbId(), sid, lane: l.id, at: at === undefined ? rbSnap(P.now()) : at, off: 0, len: null };
  RB.clips.push(c); RB.sel = new Set([c.id]);
  rbBuild();
  return rbDone(before);
}

// ---- editing what's selected
// the empty stretches of a lane: before, between (not after) its blocks
function rbGapsOf(lane) {
  const out = []; let end = 0;
  for (const c of RB.clips.filter((k) => k.lane === lane).sort((a, b) => a.at - b.at)) {
    if (c.at - end > 0.005) out.push({ lane, a: end, b: c.at });
    end = Math.max(end, rbTo(c));
  }
  return out;
}
// close the selected gaps: what follows on that lane moves up against the block before it (all: every lane moves along)
function rbCloseGaps(all) {
  const before = rbShot(), n = RB.gaps.length;
  if (all) {
    const g = { a: Math.max(...RB.gaps.map((x) => x.a)), b: Math.min(...RB.gaps.map((x) => x.b)) };
    if (RB.clips.some((c) => c.at < g.b - 0.005 && rbTo(c) > g.a + 0.005)) return flash("Another lane is playing there. Delete without ⇧ closes it on this lane only.");
    for (const c of RB.clips) if (c.at >= g.b - 0.005) c.at = Math.max(0, c.at - (g.b - g.a));
  } else for (const g of [...RB.gaps].sort((x, y) => y.a - x.a)) for (const c of RB.clips) if (c.lane === g.lane && c.at >= g.b - 0.005) c.at = Math.max(0, c.at - (g.b - g.a));
  rbDone(before);
  flash(n > 1 && !all ? `${n} gaps closed` : "Gap closed");
}
// backwards, and forwards again: each block in place, just the part of it you hear
function rbReverse() {
  const s = rbSel(); if (!s.length) return flash("Select a block to reverse it");
  const before = rbShot();
  for (const c of s) {
    const secs = RB.info[c.sid].secs, off = c.off || 0, len = rbLen(c);
    let o = (secs - ((off + len) % secs)) % secs;
    if (o < 1e-4 || secs - o < 1e-4) o = 0;
    if (off || c.len != null) c.len = len;
    c.off = o; c.rev = !c.rev;
  }
  rbDone(before);
}
function rbDelete(close) {
  if (!RB.sel.size && RB.gaps.length) return rbCloseGaps(close);
  const s = rbSel(); if (!s.length) return;
  const before = rbShot(), a = Math.min(...s.map((c) => c.at)), b = Math.max(...s.map(rbTo));
  RB.clips = RB.clips.filter((c) => !RB.sel.has(c.id));
  if (close) for (const c of RB.clips) if (c.at >= b - 1e-3) c.at = Math.max(0, c.at - (b - a));       // pull the rest up
  RB.sel = new Set(); rbDone(before);
}
function rbCopies(list, at) {
  const t0 = Math.min(...list.map((c) => c.at)), made = [];
  for (const c of list) {
    if (!rbLane(c.lane) || !RB.info[c.sid]) continue;
    const n = { ...c, id: rbId(), at: Math.max(0, at + c.at - t0) }; RB.clips.push(n); made.push(n);
  }
  RB.sel = new Set(made.map((c) => c.id));
  return made;
}
function rbDuplicate() {
  const s = rbSel(); if (!s.length) return;
  const before = rbShot(), a = Math.min(...s.map((c) => c.at)), b = Math.max(...s.map(rbTo));
  const beat = Math.round((b - a) / rbBeat()) * rbBeat();              // right up against it (a hair off the beat goes on the beat)
  rbCopies(s, a + (beat > 0 && Math.abs(beat - (b - a)) < 0.012 ? beat : b - a)); rbDone(before);
}
function rbCopy(cut) { const s = rbSel(); if (!s.length) return; RB.clipboard = s.map((c) => ({ ...c })); if (cut) rbDelete(); else flash(`${s.length} block${s.length > 1 ? "s" : ""} copied · ⌘V pastes at the playhead`); }
function rbPaste() { if (!RB.clipboard) return; const before = rbShot(); rbCopies(RB.clipboard, rbSnap(P.now())); rbDone(before); }
function rbSplit() {
  const t = rbSnap(P.now()), before = rbShot();
  const hit = (RB.sel.size ? rbSel() : RB.clips).filter((c) => t > c.at + 0.01 && t < rbTo(c) - 0.01);
  if (!hit.length) return flash("Put the playhead inside a block to split it");
  for (const c of hit) {
    const secs = RB.info[c.sid].secs, end = rbTo(c), n = { ...c, id: rbId(), at: t, off: ((c.off || 0) + t - c.at) % secs, len: end - t };
    c.len = t - c.at; RB.clips.push(n); if (RB.sel.size) RB.sel.add(n.id);
  }
  rbDone(before);
}
function rbNudge(dir) {
  const s = rbSel(); if (!s.length) return;
  const before = rbShot(), d = Math.max(-Math.min(...s.map((c) => c.at)), dir * (RB.snap || 0.25) * rbBeat());
  s.forEach((c) => (c.at += d)); rbDone(before);
}
function rbSetLoop(r) {
  RB.loop = r && r[1] - r[0] > 0.02 ? r : null;
  P.setLoop(RB.loop, null); rbDraw(); rbButtons();
}
async function rbLoopToggle() {
  if (RB.loop) return rbSetLoop(null);
  const s = rbSel(), at = Math.floor(P.now() / rbBar() + 1e-3) * rbBar();
  const r = s.length ? [Math.min(...s.map((c) => c.at)), Math.max(...s.map(rbTo))] : [at, Math.min(at + 4 * rbBar(), rbEnd())];
  if (r[1] - r[0] < 0.02) return flash("Nothing there to loop");
  rbSetLoop(r);
  const t = P.now(); if (t < r[0] || t >= r[1]) await P.seek(r[0]);
  if (!P.playing) await P.play();
  rbButtons();
}
async function rbPlay() {
  if (P.playing) P.stop();
  else {
    if (!RB.clips.length) return flash("Add a part of the song or a sample first");
    if (P.now() >= rbEnd() - 0.05) await P.seek(0);
    await P.play();
  }
  updatePlayButtons();
}

// ---- drawing
function rbButtons() {
  $("#rbPlay").textContent = P.playing ? "❚❚" : "▶"; $("#rbPlay").classList.toggle("on", P.playing);
  $("#rbLoop").classList.toggle("looping", !!RB.loop);
  $("#rbUndo").disabled = !RB.undo.length; $("#rbRedo").disabled = !RB.redo.length;
  const none = !RB.clips.length;
  ["#rbExport", "#rbSong"].forEach((q) => ($(q).disabled = none));
  $("#rbSec").textContent = none ? "empty" : `${Math.round(rbEnd() / rbBar())} bars · ${fmtTime(rbEnd())}`;
}
function rbBuild() {
  const box = $("#rbLanes");
  box.innerHTML = RB.lanes.map((l) => `<div class="rblane" data-id="${l.id}">
      <div class="rbhead"><i style="background:${rbColor(l)}"></i><b title="Double-click to rename">${esc(l.name)}</b>
        ${l.eq_low || l.eq_mid || l.eq_high ? `<em class="rbeq" title="Has the EQ this lane had in Arrange. Click to clear it.">EQ</em>` : ""}
        <button class="ms rm" title="Mute">M</button><button class="ms rs" title="Solo">S</button><button class="rbx" title="Remove this lane">×</button>
        <input type="range" min="-24" max="6" step="0.5" value="${l.gain_db}" title="Volume (double-click: 0 dB)"><span class="mono dim">${l.gain_db > 0 ? "+" : ""}${l.gain_db}</span></div>
      <div class="canvaswrap"></div></div>`).join("") + `<div class="rbdrop" id="rbDrop">${RB.lanes.length ? "Drop here for a new lane" : ""}</div><div id="rbLine" class="rbline hidden"></div>`;
  $$("#rbLanes .rblane").forEach((el) => {
    const l = rbLane(el.dataset.id), q = (x) => el.querySelector(x);
    q("b").ondblclick = () => {
      q("b").innerHTML = `<input class="sname-in" value="${esc(l.name)}" spellcheck="false">`;
      const i = q("b input"); i.focus(); i.select();
      const end = (ok) => { if (!i.isConnected) return; const v = i.value.trim(), before = rbShot(); if (ok && v) l.name = v; rbBuild(); rbDone(before); };
      i.onblur = () => end(true); i.onkeydown = (e) => { e.stopPropagation(); if (e.key === "Enter") end(true); if (e.key === "Escape") end(false); };
    };
    q(".rm").onclick = () => { const b = rbShot(); l.mute = !l.mute; rbStates(); rbDone(b); };
    q(".rs").onclick = () => { const b = rbShot(); l.solo = !l.solo; rbStates(); rbDone(b); };
    if (q(".rbeq")) q(".rbeq").onclick = () => { const b = rbShot(); l.eq_low = l.eq_mid = l.eq_high = 0; rbBuild(); rbDone(b); };
    q(".rbx").onclick = () => { const b = rbShot(); RB.lanes = RB.lanes.filter((x) => x !== l); RB.clips = RB.clips.filter((c) => c.lane !== l.id); RB.sel = new Set(); rbBuild(); rbDone(b); flash(`${l.name} removed · ⌘Z brings it back`); };
    const g = q("input[type=range]"); let b0 = null;
    g.oninput = () => { b0 = b0 || rbShot(); l.gain_db = +g.value; q("span").textContent = `${l.gain_db > 0 ? "+" : ""}${l.gain_db}`; rbSetting(l); };
    g.onchange = () => { const b = b0; b0 = null; g.blur(); if (b) rbDone(b); };
    g.ondblclick = () => { const b = rbShot(); l.gain_db = 0; rbBuild(); rbDone(b); };
  });
  rbStates(); rbDraw(); rbPanel();
}
function rbStates() {
  const solo = RB.lanes.some((l) => l.solo);
  for (const l of RB.lanes) {
    const el = $(`.rblane[data-id="${l.id}"]`); if (!el) continue;
    el.querySelector(".rm").classList.toggle("on", l.mute); el.querySelector(".rs").classList.toggle("on", l.solo);
    el.classList.toggle("off", solo ? !l.solo : l.mute);
  }
}
let rbRaf = 0;
function rbDraw() { cancelAnimationFrame(rbRaf); rbRaf = requestAnimationFrame(rbPaint); }
function rbPaint() {
  if (S.screen !== "rebuild" || RB.pid !== S.project.id) return;
  const [v0, v1] = rbView(), bar = rbBar();
  $("#rbHint").classList.toggle("hidden", RB.clips.length > 0);
  const rul = layer($("#rbRuler"), "g");
  drawGridLines(rul, v0, v1, RB.bpm, 0, { labels: true, soft: true });
  const o = fit(layer($("#rbRuler"), "o")), px = (t, w) => ((t - v0) / (v1 - v0)) * w;
  if (v0 < 0.01) { o.ctx.fillStyle = "#c9cfdb"; o.ctx.font = "10px JetBrains Mono, Menlo, monospace"; o.ctx.fillText("1.1", 4, 11); }
  if (RB.loop) { o.ctx.fillStyle = "rgba(255,122,46,.35)"; o.ctx.fillRect(px(RB.loop[0], o.w), 0, px(RB.loop[1], o.w) - px(RB.loop[0], o.w), o.h); }
  const e = px(rbEnd(), o.w); if (RB.clips.length) { o.ctx.fillStyle = "#5fd38a"; o.ctx.fillRect(e - 1, 0, 2, o.h); }
  for (const l of RB.lanes) {
    const el = $(`.rblane[data-id="${l.id}"] .canvaswrap`); if (!el) continue;
    const { ctx, w, h } = fit(layer(el, "w")), x = (t) => px(t, w), off = el.parentElement.classList.contains("off");
    const bw = (bar / (v1 - v0)) * w, every = bw >= 14 ? 1 : bw >= 5 ? 4 : 16;
    for (let b = Math.floor(v0 / bar); b * bar <= v1; b++) if (b % every === 0) { ctx.fillStyle = b % (every * 4) ? "rgba(255,255,255,.05)" : "rgba(255,255,255,.12)"; ctx.fillRect(Math.round(x(b * bar)), 0, 1, h); }
    if (RB.loop) { ctx.fillStyle = "rgba(255,122,46,.07)"; ctx.fillRect(x(RB.loop[0]), 0, x(RB.loop[1]) - x(RB.loop[0]), h); }
    for (const g of RB.gaps) if (g.lane === l.id) {
      ctx.fillStyle = "rgba(59,130,246,.22)"; ctx.fillRect(x(g.a), 1, x(g.b) - x(g.a), h - 2);
      ctx.strokeStyle = "#6ea8ff"; ctx.lineWidth = 1; ctx.setLineDash([4, 3]); ctx.strokeRect(x(g.a) + 0.5, 1.5, Math.max(1, x(g.b) - x(g.a) - 1), h - 3); ctx.setLineDash([]);
    }
    for (const c of RB.clips) if (c.lane === l.id) rbPaintClip(ctx, w, h, c, x, off ? "#5b5e64" : rbColor(l));
    if (RB.box) { const y = el.getBoundingClientRect(); if (y.bottom > RB.box.y0 && y.top < RB.box.y1) { ctx.fillStyle = "rgba(59,130,246,.18)"; ctx.fillRect(x(RB.box.t0), 0, x(RB.box.t1) - x(RB.box.t0), h); } }
  }
  rbButtons();
}
function rbPaintClip(ctx, w, h, c, x, color) {
  const x0 = x(c.at), x1 = x(rbTo(c)), i = RB.info[c.sid], sel = RB.sel.has(c.id), strip = 15;
  if (x1 < 0 || x0 > w || !i) return;
  const W = Math.max(2, x1 - x0 - 1);
  ctx.fillStyle = color; ctx.fillRect(x0, 1, W, h - 2);
  ctx.fillStyle = "rgba(0,0,0,.18)"; ctx.fillRect(x0, 1, W, strip);
  const n = i.peak.length, len = rbLen(c), mid = strip + (h - strip) / 2, half = (h - strip) / 2 - 3, per = len / (x1 - x0);
  ctx.fillStyle = "rgba(17,18,20,.85)";
  for (let p = Math.max(0, Math.floor(x0)); p < Math.min(w, x0 + W); p++) {
    const s = (c.off || 0) + (p - x0) * per, a = (Math.max(0, s) % i.secs) / i.secs, k = Math.max(1, Math.ceil((per / i.secs) * n));
    let m = 0;
    for (let j = Math.floor(a * n); j < Math.min(n, Math.floor(a * n) + k); j++) m = Math.max(m, i.peak[c.rev ? n - 1 - j : j]);
    const amp = (m / 255) * half; if (amp > 0.3) ctx.fillRect(p, mid - amp, 1, amp * 2);
  }
  // where it goes around again
  for (let t = i.secs - (c.off || 0); t < len - 0.02; t += i.secs) { const q = x(c.at + t); ctx.fillStyle = "rgba(17,18,20,.55)"; ctx.fillRect(q, 1, 1, h - 2); ctx.fillRect(q - 3, 1, 7, 3); }
  ctx.save(); ctx.beginPath(); ctx.rect(x0, 0, W, strip); ctx.clip();
  ctx.fillStyle = "rgba(17,18,20,.92)"; ctx.font = "600 10.5px Inter, -apple-system, sans-serif";
  ctx.fillText((c.rev ? "◀ " : "") + (i.part || shortName(i.name)), Math.max(x0, 0) + 5, 12); ctx.restore();
  if (sel) { ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.strokeRect(x0 + 1, 2, Math.max(1, W - 2), h - 4); }
}
function rbPanel() {
  const s = rbSel(), el = $("#rbSelInfo"), one = s.length === 1 ? RB.info[s[0].sid] : null;
  $("#rbSelBar").classList.toggle("none", !s.length);
  if (!s.length && RB.gaps.length) {
    const g = RB.gaps[0], n = (g.b - g.a) / rbBeat();
    el.textContent = `${RB.gaps.length > 1 ? `${RB.gaps.length} gaps` : `Gap · ${rbPos(g.a)} · ${n >= 4 ? `${+(n / 4).toFixed(2)} bars` : `${+n.toFixed(2)} beats`}`} · Delete closes it, ⇧Delete moves every lane`; return;
  }
  if (!s.length) { el.textContent = RB.clips.length ? "Click or drag around blocks to select them" : ""; return; }
  const a = Math.min(...s.map((c) => c.at)), b = Math.max(...s.map(rbTo)), beats = (b - a) / rbBeat();
  el.textContent = `${one ? shortName(one.name) : `${s.length} blocks`} · ${rbPos(a)} · ${beats >= 4 ? `${+(beats / 4).toFixed(2)} bar${beats === 4 ? "" : "s"}` : `${+beats.toFixed(2)} beats`}`;
  $("#rbToSamp").disabled = !one;
}
function rbTick(t) {
  const [v0, v1] = rbView(), wrap = $("#rbRuler"), W = wrap.clientWidth, head = $("#rbHead");
  if (P.playing) RB.pos = t;
  if (P.playing && RB.view && (t > v0 + (v1 - v0) * 0.94 || t < v0)) { const a = Math.max(0, t - (v1 - v0) * 0.06); RB.view = [a, a + v1 - v0]; rbDraw(); }
  const x = ((t - v0) / (v1 - v0)) * W;
  head.style.display = x < 0 || x > W ? "none" : "block"; head.style.left = `${RB_HEAD + x}px`;
  const b = Math.floor(t / rbBeat() + 1e-3); $("#rbPos").textContent = `${Math.floor(b / 4) + 1}.${(b % 4) + 1}`;
  if (rbTick.was !== P.playing) { rbTick.was = P.playing; rbButtons(); }
}

// ---- the tray: parts of the song, and samples
function rbParts() {
  const seen = {};
  return secBlocks().map((bl) => {
    const name = bl.si < 0 ? bl.name : S.sections[bl.si].name;
    seen[name] = (seen[name] || 0) + 1;
    return { bl, name, color: bl.si < 0 ? "#9aa4b5" : SEC_COLORS[S.sections[bl.si].kind] || "#888", bars: Math.round((bl.b - bl.a) / (240 / S.project.out.bpm)) };
  });
}
async function rbTray() {
  $$("#rbTabs button").forEach((b) => b.classList.toggle("on", b.dataset.t === RB.tray));
  const box = $("#rbItems"), parts = RB.tray === "parts";
  $("#rbImport").classList.toggle("hidden", parts); $("#rbBank").classList.toggle("hidden", parts);
  if (parts) {
    const list = rbParts();
    box.innerHTML = list.map((p, i) => `<div class="tchip rbchip" draggable="true" data-i="${i}" title="${esc(p.name)} · ${p.bars} bars from ${barPos(p.bl.a + 1e-3)}. Click to hear it, drag it onto the timeline, or ＋ to add it at the end.">
      <i style="background:${p.color}"></i><b>${esc(p.name)}</b><small>${p.bars} bar${p.bars === 1 ? "" : "s"}</small><button class="rbadd" title="Add at the end">＋</button></div>`).join("") || `<span class="dim">No sections found. Copy selections over from Arrange with → Rebuild (R).</span>`;
    $$("#rbItems .rbchip").forEach((el) => {
      const p = list[+el.dataset.i];
      el.onclick = (e) => { if (e.target.closest(".rbadd")) return rbAddPart(p.bl, p.name).catch(alertErr); rbHear(el, { lane: "mix", t0: p.bl.a, t1: p.bl.b }); };
      el.ondragstart = (e) => { e.dataTransfer.setData("text/x-part", el.dataset.i); e.dataTransfer.effectAllowed = "copy"; };
    });
    return;
  }
  RB.samples = (await api("GET", `/api/projects/${S.project.id}/samples`)).samples;
  if (RB.tray === "parts") return;
  box.innerHTML = RB.samples.map((x) => `<div class="tchip rbchip" draggable="true" data-sid="${x.id}" title="${esc(x.name)} · ${esc(x.label)}. Click to hear it, drag it onto a lane, or ＋ to add it at the playhead.">
    <i style="background:${laneColor(x.lane === "import" ? "samples" : x.lane || "samples")}"></i><b>${esc(shortName(x.name))}</b><small>${esc(x.label)}</small><button class="rbadd" title="Add at the playhead, on a lane of its own">＋</button></div>`).join("")
    || `<span class="dim">No samples in this song yet. Import some, take them from the bank, or keep some in Stems or the Sampler.</span>`;
  $$("#rbItems .rbchip").forEach((el) => {
    el.onclick = (e) => { if (e.target.closest(".rbadd")) return rbAddSample(el.dataset.sid).catch(alertErr); if (Sound.shotOn()) return Sound.stop(); trayPlay(el.dataset.sid).catch(alertErr); };
    el.ondragstart = (e) => { e.dataTransfer.setData("text/x-sid", el.dataset.sid); e.dataTransfer.effectAllowed = "copy"; };
  });
}
function rbHear(el, it) {
  if (AU.it && AU.it.t0 === it.t0) return stopAudition();
  audition(it).catch(alertErr);
}

// ---- mouse: select, move (option: copy), stretch the right edge to loop or trim, box-select, click to put the playhead
const rbLaneAt = (y) => { const el = $$("#rbLanes .rblane").find((l) => { const r = l.getBoundingClientRect(); return y >= r.top && y < r.bottom; }); return el ? rbLane(el.dataset.id) : null; };
const rbTimeAt = (x) => { const r = $("#rbRuler").getBoundingClientRect(), [a, b] = rbView(); return a + ((x - r.left) / r.width) * (b - a); };
function rbHit(e) {
  const l = rbLaneAt(e.clientY), t = rbTimeAt(e.clientX);
  if (!l || !e.target.closest(".canvaswrap")) return {};
  const [a, b] = rbView(), slack = (7 / $("#rbRuler").clientWidth) * (b - a);
  const on = [...RB.clips].reverse().filter((c) => c.lane === l.id && t >= c.at && t < rbTo(c) + slack * 0.4), c = on[0];
  return { l, t, c, edge: !!c && rbTo(c) - t < Math.min(slack, rbLen(c) / 3) };
}
function rbDragging(move, up) {
  const m = (e) => move(e), u = (e) => { window.removeEventListener("mousemove", m); window.removeEventListener("mouseup", u); up(e); };
  window.addEventListener("mousemove", m); window.addEventListener("mouseup", u);
}
$("#rbLanes").addEventListener("mousemove", (e) => { if (e.buttons) return; const h = rbHit(e), w = e.target.closest(".canvaswrap"); if (w) w.style.cursor = h.edge ? "ew-resize" : h.c ? "grab" : "default"; });
$("#rbLanes").addEventListener("mousedown", (e) => {
  if (e.button !== 0 || !e.target.closest(".canvaswrap, .rbdrop")) return;
  e.preventDefault(); if (document.activeElement) document.activeElement.blur();
  const { l: onLane, t, c, edge } = rbHit(e), x0 = e.clientX, y0 = e.clientY, t0 = rbTimeAt(x0), before = rbShot();
  let moved = false;
  if (RB.gaps.length) { RB.gaps = []; rbDraw(); rbPanel(); }
  if (!c) {                                            // empty: click puts the playhead there, a drag selects
    const keep = e.shiftKey ? [...RB.sel] : [];
    return rbDragging((ev) => {
      if (!moved && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 4) return;
      moved = true;
      const t1 = rbTimeAt(ev.clientX), B = (RB.box = { t0: Math.max(0, Math.min(t0, t1)), t1: Math.max(t0, t1), y0: Math.min(y0, ev.clientY), y1: Math.max(y0, ev.clientY) });
      const lanes = new Set($$("#rbLanes .rblane").filter((l) => { const r = l.getBoundingClientRect(); return r.bottom > B.y0 && r.top < B.y1; }).map((l) => l.dataset.id));
      const under = (k) => k.a < B.t1 && k.b > B.t0;
      RB.sel = new Set(keep.concat(RB.clips.filter((k) => lanes.has(k.lane) && k.at < B.t1 && rbTo(k) > B.t0).map((k) => k.id)));
      RB.gaps = RB.sel.size ? [] : [...lanes].flatMap((id) => rbGapsOf(id).filter(under));     // only empty space: the gaps
      rbDraw(); rbPanel();
    }, () => { RB.box = null; if (!moved) { RB.sel = new Set(keep); if (onLane && !keep.length) RB.gaps = rbGapsOf(onLane.id).filter((g) => t0 >= g.a && t0 < g.b); RB.pos = Math.max(0, rbSnap(t0)); P.seek(RB.pos).catch(() => {}); } rbDraw(); rbPanel(); });
  }
  if (edge) {
    RB.sel = new Set([c.id]); rbDraw(); rbPanel();
    return rbDragging((ev) => {
      if (!moved && Math.abs(ev.clientX - x0) < 3) return;
      moved = true;
      const full = RB.info[c.sid].secs - (c.off || 0);
      c.len = Math.max(rbBeat() / 4, rbSnap(rbTimeAt(ev.clientX)) - c.at);
      if (Math.abs(c.len - full) < 0.004) c.len = null;               // back to exactly its own length
      rbDraw(); rbPanel();
    }, () => rbDone(before));
  }
  if (e.shiftKey) { RB.sel.has(c.id) ? RB.sel.delete(c.id) : RB.sel.add(c.id); rbDraw(); return rbPanel(); }
  const already = RB.sel.has(c.id);
  if (!already) RB.sel = new Set([c.id]);
  rbDraw(); rbPanel();
  let group = null, starts, lead = c;
  rbDragging((ev) => {
    if (!moved && Math.hypot(ev.clientX - x0, ev.clientY - y0) < 4) return;
    if (!moved) {
      moved = true;
      if (e.altKey) { const src = rbSel(), made = rbCopies(src, Math.min(...src.map((k) => k.at))); lead = made[src.indexOf(c)] || made[0]; }
      group = rbSel(); starts = new Map(group.map((k) => [k.id, { at: k.at, i: RB.lanes.findIndex((l) => l.id === k.lane) }]));
    }
    const s = starts.get(lead.id);
    const over = rbLaneAt(ev.clientY), is = [...starts.values()].map((v) => v.i);
    let dl = over ? RB.lanes.indexOf(over) - s.i : 0;
    dl = Math.max(-Math.min(...is), Math.min(RB.lanes.length - 1 - Math.max(...is), dl));
    // onto the grid, or up against a neighbour when that's within a few pixels
    const want = s.at + rbTimeAt(ev.clientX) - t, [va, vb] = rbView(), near = (9 / $("#rbRuler").clientWidth) * (vb - va), len = rbLen(lead);
    let to = rbSnap(want), best = RB.snap ? near : 0;
    for (const k of RB.clips) if (k.lane === RB.lanes[s.i + dl].id && !starts.has(k.id)) for (const q of [rbTo(k), k.at - len]) if (Math.abs(q - want) < best) { best = Math.abs(q - want); to = q; }
    const d = Math.max(-Math.min(...[...starts.values()].map((v) => v.at)), to - s.at);
    for (const k of group) { const v = starts.get(k.id); k.at = v.at + d; k.lane = RB.lanes[v.i + dl].id; }
    $("#rbDrop").classList.toggle("over", group.length === 1 && !over && ev.clientY > $("#rbDrop").getBoundingClientRect().top);
    rbDraw(); rbPanel();
  }, (ev) => {
    if (moved && $("#rbDrop").classList.contains("over")) { const i = RB.info[lead.sid]; lead.lane = rbNewLane(shortName(i.name).slice(0, 40), null).id; rbBuild(); }
    $("#rbDrop").classList.remove("over");
    if (!moved && already && RB.sel.size > 1) { RB.sel = new Set([c.id]); rbDraw(); rbPanel(); }
    if (moved) rbDone(before);
  });
});
$("#rbLanes").addEventListener("dblclick", (e) => { const { c } = rbHit(e); if (c) { RB.sel = new Set([c.id]); rbLoopToggle().catch(alertErr); } });
// ruler: click puts the playhead there, a drag loops that stretch
$("#rbRuler").addEventListener("mousedown", (e) => {
  if (e.button !== 0) return;
  e.preventDefault();
  const x0 = e.clientX, t0 = Math.max(0, rbTimeAt(x0)); let moved = false, r = null;
  rbDragging((ev) => {
    if (!moved && Math.abs(ev.clientX - x0) < 4) return;
    moved = true; const t1 = Math.max(0, rbTimeAt(ev.clientX)), g = rbBar();
    r = [Math.floor(Math.min(t0, t1) / g + 1e-3) * g, rbCeil(Math.max(t0, t1), g)]; RB.loop = r; rbDraw();
  }, () => { if (moved && r) rbSetLoop(r); else { RB.pos = rbSnap(t0); P.seek(RB.pos).catch(() => {}); } });
});
function rbZoom(f, at) { const [a, b] = rbView(); if (at === undefined) at = P.now() >= a && P.now() <= b ? P.now() : (a + b) / 2; RB.view = [at - (at - a) * f, at + (b - at) * f]; RB.view = rbView(); rbDraw(); }
$("#rbView").addEventListener("wheel", (e) => {
  const [a, b] = rbView(), ruler = !!e.target.closest("#rbRuler");
  if (e.ctrlKey || e.metaKey || (ruler && Math.abs(e.deltaY) > Math.abs(e.deltaX) && !e.shiftKey)) { e.preventDefault(); return rbZoom(Math.exp(e.deltaY * (e.ctrlKey ? 0.01 : 0.002)), rbTimeAt(e.clientX)); }
  if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) { e.preventDefault(); const d = ((e.deltaX || e.deltaY) / $("#rbRuler").clientWidth) * (b - a); RB.view = [Math.max(0, a + d), Math.max(0, a + d) + b - a]; rbDraw(); }
}, { passive: false });
// drops: song parts, samples, files
const rbView_ = $("#rbView"), rbTakes = (e) => ["text/x-part", "text/x-sid"].some((k) => e.dataTransfer.types.includes(k)) || hasFiles(e);
rbView_.addEventListener("dragover", (e) => {
  if (!rbTakes(e)) return;
  e.preventDefault(); e.stopPropagation();
  const [a, b] = rbView(), line = $("#rbLine"), over = rbLaneAt(e.clientY), part = e.dataTransfer.types.includes("text/x-part");
  if (line) { line.classList.remove("hidden"); line.style.left = `${RB_HEAD + ((Math.max(0, rbSnap(rbTimeAt(e.clientX))) - a) / (b - a)) * $("#rbRuler").clientWidth}px`; }
  $("#rbDrop").classList.toggle("over", !part && !over);
});
const rbDragEnd = () => { if ($("#rbLine")) $("#rbLine").classList.add("hidden"); if ($("#rbDrop")) $("#rbDrop").classList.remove("over"); };
rbView_.addEventListener("dragleave", (e) => { if (!rbView_.contains(e.relatedTarget)) rbDragEnd(); });
rbView_.addEventListener("drop", async (e) => {
  if (!rbTakes(e)) return;
  e.preventDefault(); e.stopPropagation(); rbDragEnd();
  const at = Math.max(0, rbSnap(rbTimeAt(e.clientX))), lane = rbLaneAt(e.clientY), part = e.dataTransfer.getData("text/x-part"), sid = e.dataTransfer.getData("text/x-sid"), files = e.dataTransfer.files;
  try {
    if (part !== "") { const p = rbParts()[+part]; await rbAddPart(p.bl, p.name, at); }
    else if (sid) await rbAddSample(sid, at, lane);
    else { let t = at; for (const x of await importFiles(files)) { await rbAddSample(x.id, t, lane || undefined); t = rbCeil(rbTo(RB.clips[RB.clips.length - 1]), rbBeat()); } rbTray(); }
  } catch (err) { alertErr(err); }
});

// ---- keys (from app.js's handler; space to stop is handled there)
function rbKey(e) {
  const mod = e.metaKey || e.ctrlKey, go = (f) => { e.preventDefault(); f(); };
  if (e.code === "Space") return go(() => rbPlay().catch(alertErr));
  if (mod && e.code === "KeyZ") return go(() => (e.shiftKey ? rbStep(RB.redo, RB.undo) : rbStep(RB.undo, RB.redo)));
  if (mod && e.code === "KeyA") return go(() => { RB.gaps = []; RB.sel = new Set(RB.clips.map((c) => c.id)); rbDraw(); rbPanel(); });
  if (mod && e.code === "KeyC") return go(() => rbCopy());
  if (mod && e.code === "KeyX") return go(() => rbCopy(true));
  if (mod && e.code === "KeyV") return go(rbPaste);
  if (mod && e.code === "KeyD") return go(rbDuplicate);
  if (mod) return;
  if (e.code === "Delete" || e.code === "Backspace") return go(() => rbDelete(e.shiftKey));
  if (e.code === "KeyS") return go(rbSplit);
  if (e.code === "KeyR") return go(rbReverse);
  if (e.code === "KeyL") return go(() => rbLoopToggle().catch(alertErr));
  if (e.code === "ArrowLeft" || e.code === "ArrowRight") return go(() => rbNudge(e.code === "ArrowRight" ? 1 : -1));
  if (e.code === "Escape") { if (RB.gaps.length) RB.gaps = []; else if (RB.sel.size) RB.sel = new Set(); else if (RB.loop) rbSetLoop(null); rbDraw(); rbPanel(); }
}
$("#rbPlay").onclick = () => rbPlay().catch(alertErr);
$("#rbHome").onclick = () => { RB.pos = 0; P.seek(0).catch(() => {}); if (RB.view) { const [a, b] = rbView(); RB.view = [0, b - a]; rbDraw(); } };
$("#rbLoop").onclick = () => rbLoopToggle().catch(alertErr);
$("#rbUndo").onclick = () => rbStep(RB.undo, RB.redo);
$("#rbRedo").onclick = () => rbStep(RB.redo, RB.undo);
$("#rbSnap").onchange = (e) => { RB.snap = +e.target.value; e.target.blur(); };
$("#rbIn").onclick = () => rbZoom(0.6); $("#rbOut").onclick = () => rbZoom(1.7); $("#rbFit").onclick = () => { RB.view = null; rbDraw(); };
$("#rbDup").onclick = rbDuplicate; $("#rbRev").onclick = rbReverse; $("#rbCut").onclick = rbSplit; $("#rbDel").onclick = (e) => rbDelete(e.shiftKey);
$("#rbClose").onclick = () => rbDelete(true);
$("#rbToSamp").onclick = async () => { const c = rbSel()[0]; if (!c) return; try { await api("POST", `/api/projects/${S.project.id}/rebuild/keep/${c.sid}`); await openSampler(c.sid); } catch (e) { alertErr(e); } };
$$("#rbTabs button").forEach((b) => (b.onclick = () => { RB.tray = b.dataset.t; rbTray().catch(alertErr); }));
$("#rbImport").onclick = () => $("#rbFiles").click();
$("#rbFiles").onchange = async (e) => { const f = [...e.target.files]; e.target.value = ""; try { await importFiles(f); await rbTray(); } catch (err) { alertErr(err); } };
$("#rbBank").onclick = () => openBank().catch(alertErr);
$("#rbName").onchange = (e) => { const v = e.target.value.trim(); if (v) RB.name = v; e.target.value = RB.name; e.target.blur(); rbDone(); };
$("#rbName").onkeydown = (e) => { if (e.key === "Enter") e.target.blur(); };
$("#rbExport").onclick = async () => {
  try {
    P.stop(); updatePlayButtons(); await RB.saving;
    const { job } = await api("POST", `/api/projects/${S.project.id}/rebuild/export`), r = await runJob(job, "Exporting the rebuild");
    flash(`Exported ${r.name}`); api("POST", "/api/exports/reveal", { path: r.path }).catch(() => {});
  } catch (e) { alertErr(e); }
};
$("#rbSong").onclick = async () => {
  try {
    P.stop(); updatePlayButtons(); await RB.saving;
    const { job } = await api("POST", `/api/projects/${S.project.id}/rebuild/song`), id = await runJob(job, `Making ${RB.name}`);
    await openProject(id); flash("Your rebuild is a song of its own now. The original is still on the home screen.");
  } catch (e) { alertErr(e); }
};
window.addEventListener("resize", () => { if (S.screen === "rebuild") rbDraw(); });
