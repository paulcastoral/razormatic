/* Flip Sequencer (ported from Spool-01) — Melody · Chords · Rhythm with Harvest & Sample integration */
(() => {
  const FL = {
    pid: null,
    mode: "rhythm",
    srcTab: "harvest",
    targetLane: 0,
    playing: false,
    stepIdx: -1,
    timer: null,
    swing: 18,
    melodyGrid: null,
    chordsGrid: null,
    drumLanes: null,
    velocities: null,
    melodySource: { type: "synth", name: "Built-in synth", ref: null },
    chordsSource: { type: "synth", name: "Built-in synth", ref: null },
    samples: [],
    saveT: null,
    ctx: null,
    master: null,
    bufCache: new Map(),
    songBars: [],
    songBarIdx: -1,
  };

  const CAMELOT_SCALE = {
    "1A": { root: "Ab", minor: true, midi: 56 }, "1B": { root: "B", minor: false, midi: 59 },
    "2A": { root: "Eb", minor: true, midi: 51 }, "2B": { root: "F#", minor: false, midi: 54 },
    "3A": { root: "Bb", minor: true, midi: 58 }, "3B": { root: "Db", minor: false, midi: 49 },
    "4A": { root: "F", minor: true, midi: 53 }, "4B": { root: "Ab", minor: false, midi: 56 },
    "5A": { root: "C", minor: true, midi: 48 }, "5B": { root: "Eb", minor: false, midi: 51 },
    "6A": { root: "G", minor: true, midi: 55 }, "6B": { root: "Bb", minor: false, midi: 58 },
    "7A": { root: "D", minor: true, midi: 50 }, "7B": { root: "F", minor: false, midi: 53 },
    "8A": { root: "A", minor: true, midi: 57 }, "8B": { root: "C", minor: false, midi: 48 },
    "9A": { root: "E", minor: true, midi: 52 }, "9B": { root: "G", minor: false, midi: 55 },
    "10A": { root: "B", minor: true, midi: 59 }, "10B": { root: "D", minor: false, midi: 50 },
    "11A": { root: "F#", minor: true, midi: 54 }, "11B": { root: "A", minor: false, midi: 57 },
    "12A": { root: "Db", minor: true, midi: 49 }, "12B": { root: "E", minor: false, midi: 52 },
  };
  const NOTE_NAMES = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"];
  const MINOR_STEPS = [0, 2, 3, 5, 7, 8, 10];
  const MAJOR_STEPS = [0, 2, 4, 5, 7, 9, 11];

  function midiToFreq(m) { return 440 * Math.pow(2, (m - 69) / 12); }

  function projectKey() {
    const k = (S.project && S.project.out && S.project.out.key) || (S.project && S.project.grid && S.project.grid.key) || "8A";
    return { code: k, ...(CAMELOT_SCALE[k] || CAMELOT_SCALE["8A"]) };
  }

  function projectBpm() {
    const b = (S.project && S.project.out && S.project.out.bpm) || (S.project && S.project.grid && S.project.grid.bpm) || 120;
    return Math.max(40, Math.min(240, Number(b) || 120));
  }

  function scaleNotes() {
    const k = projectKey();
    const steps = k.minor ? MINOR_STEPS : MAJOR_STEPS;
    // Top-to-bottom piano roll order (highest note at row 0)
    return steps.slice().reverse().map((st) => {
      const midi = k.midi + st;
      return { name: NOTE_NAMES[midi % 12], midi, freq: midiToFreq(midi) };
    });
  }

  function defaultState() {
    return {
      mode: "rhythm",
      swing: 18,
      melodyGrid: Array.from({ length: 7 }, (_, r) =>
        Array.from({ length: 16 }, (_, c) => (r === 5 && [0, 1, 2, 6, 7, 10, 11, 14].includes(c)) || (r === 3 && [4, 12].includes(c)))
      ),
      chordsGrid: Array.from({ length: 7 }, (_, r) =>
        Array.from({ length: 16 }, (_, c) => (r === 1 || r === 3 || r === 5) && [0, 6, 10, 14].includes(c))
      ),
      drumLanes: [
        { name: "KICK", src: "synth", muted: false, solo: false, source: null, steps: [true, false, false, false, false, false, true, false, true, false, false, false, false, false, false, false] },
        { name: "SNARE", src: "synth", muted: false, solo: false, source: null, steps: [false, false, false, false, true, false, false, false, false, false, false, false, true, false, false, false] },
        { name: "HAT", src: "synth", muted: false, solo: false, source: null, steps: [true, false, true, false, true, false, true, false, true, false, true, false, true, false, true, true] },
        { name: "PERC", src: "synth", muted: false, solo: false, source: null, steps: [false, false, false, true, false, false, false, false, false, false, true, false, false, false, true, false] },
      ],
      velocities: [92, 64, 74, 80, 72, 82, 70, 76, 94, 66, 78, 80, 86, 68, 74, 84],
      melodySource: { type: "synth", name: "Built-in synth", ref: null },
      chordsSource: { type: "synth", name: "Built-in synth", ref: null },
    };
  }

  function applyState(st) {
    const d = defaultState();
    FL.mode = ["melody", "chords", "rhythm"].includes(st.mode) ? st.mode : d.mode;
    FL.swing = Number.isFinite(Number(st.swing)) ? Math.max(0, Math.min(60, Number(st.swing))) : d.swing;
    FL.melodyGrid = Array.isArray(st.melodyGrid) && st.melodyGrid.length === 7 ? st.melodyGrid : d.melodyGrid;
    FL.chordsGrid = Array.isArray(st.chordsGrid) && st.chordsGrid.length === 7 ? st.chordsGrid : d.chordsGrid;
    FL.drumLanes = Array.isArray(st.drumLanes) && st.drumLanes.length === 4 ? st.drumLanes : d.drumLanes;
    FL.velocities = Array.isArray(st.velocities) && st.velocities.length === 16 ? st.velocities : d.velocities;
    FL.melodySource = st.melodySource && st.melodySource.type ? st.melodySource : d.melodySource;
    FL.chordsSource = st.chordsSource && st.chordsSource.type ? st.chordsSource : d.chordsSource;
  }

  function scheduleSave() {
    if (!S.project) return;
    clearTimeout(FL.saveT);
    const pid = S.project.id;
    FL.saveT = setTimeout(() => {
      api("PUT", `/api/projects/${pid}/flip`, {
        mode: FL.mode,
        swing: FL.swing,
        melodyGrid: FL.melodyGrid,
        chordsGrid: FL.chordsGrid,
        drumLanes: FL.drumLanes,
        velocities: FL.velocities,
        melodySource: FL.melodySource,
        chordsSource: FL.chordsSource,
      }).catch(() => {});
    }, 280);
  }

  function setStatus(msg) {
    const el = $("#flStatus");
    if (el) el.textContent = msg || "";
  }

  function ensureAudio() {
    if (!FL.ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      FL.ctx = new AC();
      FL.master = FL.ctx.createGain();
      FL.master.gain.value = 0.85;
      FL.master.connect(FL.ctx.destination);
    }
    if (FL.ctx.state === "suspended") FL.ctx.resume().catch(() => {});
    return FL.ctx;
  }

  function bufKey(src) {
    if (!src) return null;
    if (src.kind === "harvest") return `h:${src.lane}:${src.t0}:${src.t1}`;
    if (src.kind === "sample") return `s:${src.sid}`;
    return null;
  }

  async function loadSourceBuffer(src) {
    const key = bufKey(src);
    if (!key || !S.project) return null;
    if (FL.bufCache.has(key)) return FL.bufCache.get(key);
    const ctx = ensureAudio();
    let arrBuf;
    if (src.kind === "harvest") {
      const r = await fetch(`/api/projects/${S.project.id}/audition`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lane: src.lane, t0: src.t0, t1: src.t1, wav: true }),
      });
      if (!r.ok) throw new Error("Failed to load harvest audio");
      arrBuf = await r.arrayBuffer();
    } else if (src.kind === "sample") {
      const info = await api("GET", `/api/projects/${S.project.id}/samples/${src.sid}`);
      const url = info.preview_url || info.url || `/api/projects/${S.project.id}/file/samples/${src.sid}.wav`;
      const r = await fetch(url);
      if (!r.ok) throw new Error("Failed to load sample audio");
      arrBuf = await r.arrayBuffer();
    } else {
      return null;
    }
    const decoded = await ctx.decodeAudioData(arrBuf);
    FL.bufCache.set(key, decoded);
    return decoded;
  }

  function triggerSynthDrum(ctx, dest, laneIdx, vel, when) {
    const g = ctx.createGain();
    g.connect(dest);
    if (laneIdx === 0) {
      const osc = ctx.createOscillator();
      osc.type = "sine";
      osc.frequency.setValueAtTime(145, when);
      osc.frequency.exponentialRampToValueAtTime(42, when + 0.11);
      g.gain.setValueAtTime(vel * 0.92, when);
      g.gain.exponentialRampToValueAtTime(0.001, when + 0.28);
      osc.connect(g);
      osc.start(when);
      osc.stop(when + 0.3);
    } else if (laneIdx === 1) {
      const nb = ctx.createBuffer(1, Math.floor(ctx.sampleRate * 0.2), ctx.sampleRate);
      const d = nb.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
      const ns = ctx.createBufferSource();
      ns.buffer = nb;
      const bp = ctx.createBiquadFilter();
      bp.type = "bandpass";
      bp.frequency.value = 1750;
      g.gain.setValueAtTime(vel * 0.62, when);
      g.gain.exponentialRampToValueAtTime(0.001, when + 0.18);
      ns.connect(bp);
      bp.connect(g);
      ns.start(when);
      const body = ctx.createOscillator();
      body.type = "triangle";
      body.frequency.setValueAtTime(195, when);
      body.frequency.exponentialRampToValueAtTime(110, when + 0.08);
      const bg = ctx.createGain();
      bg.gain.setValueAtTime(vel * 0.52, when);
      bg.gain.exponentialRampToValueAtTime(0.001, when + 0.11);
      body.connect(bg);
      bg.connect(dest);
      body.start(when);
      body.stop(when + 0.12);
    } else if (laneIdx === 2) {
      const nb = ctx.createBuffer(1, Math.floor(ctx.sampleRate * 0.09), ctx.sampleRate);
      const d = nb.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
      const ns = ctx.createBufferSource();
      ns.buffer = nb;
      const hp = ctx.createBiquadFilter();
      hp.type = "highpass";
      hp.frequency.value = 6800;
      g.gain.setValueAtTime(vel * 0.42, when);
      g.gain.exponentialRampToValueAtTime(0.001, when + 0.07);
      ns.connect(hp);
      hp.connect(g);
      ns.start(when);
    } else {
      const osc = ctx.createOscillator();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(520, when);
      osc.frequency.exponentialRampToValueAtTime(240, when + 0.09);
      g.gain.setValueAtTime(vel * 0.5, when);
      g.gain.exponentialRampToValueAtTime(0.001, when + 0.11);
      osc.connect(g);
      osc.start(when);
      osc.stop(when + 0.12);
    }
  }

  function triggerDrum(ctx, dest, laneIdx, vel, when) {
    const lane = FL.drumLanes[laneIdx];
    if (!lane) return;
    if (lane.src === "sample" && lane.source) {
      const buf = FL.bufCache.get(bufKey(lane.source));
      if (buf) {
        const src = ctx.createBufferSource();
        src.buffer = buf;
        const g = ctx.createGain();
        g.gain.setValueAtTime(Math.min(1.0, vel * 0.96), when);
        src.connect(g);
        g.connect(dest);
        src.start(when);
        return;
      }
      loadSourceBuffer(lane.source).catch(() => {});
    }
    triggerSynthDrum(ctx, dest, laneIdx, vel, when);
  }

  function triggerPitched(ctx, dest, mode, note, vel, when) {
    const voice = mode === "melody" ? FL.melodySource : FL.chordsSource;
    const baseFreq = scaleNotes()[6].freq || 220;
    const rate = Math.max(0.25, Math.min(4.0, note.freq / baseFreq));
    const dur = mode === "chords" ? 0.42 : 0.24;

    if (voice && voice.type === "sample" && voice.ref) {
      const buf = FL.bufCache.get(bufKey(voice.ref));
      if (buf) {
        const src = ctx.createBufferSource();
        src.buffer = buf;
        src.playbackRate.setValueAtTime(rate, when);
        const g = ctx.createGain();
        g.gain.setValueAtTime(vel * (mode === "chords" ? 0.36 : 0.72), when);
        g.gain.exponentialRampToValueAtTime(0.001, when + Math.min(buf.duration / rate, dur * 1.6));
        src.connect(g);
        g.connect(dest);
        src.start(when);
        return;
      }
      loadSourceBuffer(voice.ref).catch(() => {});
    }

    const osc = ctx.createOscillator();
    osc.type = mode === "chords" ? "triangle" : "sawtooth";
    osc.frequency.setValueAtTime(note.freq, when);
    const lp = ctx.createBiquadFilter();
    lp.type = "lowpass";
    lp.frequency.setValueAtTime(mode === "chords" ? 1800 : 2400, when);
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.001, when);
    g.gain.linearRampToValueAtTime(vel * (mode === "chords" ? 0.22 : 0.26), when + 0.008);
    g.gain.exponentialRampToValueAtTime(0.001, when + dur);
    osc.connect(lp);
    lp.connect(g);
    g.connect(dest);
    osc.start(when);
    osc.stop(when + dur + 0.02);
  }

  function stepDelayMs(stepIdx) {
    const base = (60 / projectBpm() / 4) * 1000;
    const sw = (stepIdx % 2 === 0 ? 1 : -1) * (FL.swing / 100) * (base * 0.35);
    return Math.max(25, base + sw);
  }

  function tick() {
    if (!FL.playing) return;
    FL.stepIdx = (FL.stepIdx + 1) % 16;
    const ctx = ensureAudio();
    const now = ctx.currentTime;
    const vel = (FL.velocities[FL.stepIdx] || 80) / 100;

    // Play all 3 layers if Rhythm has active steps or active mode is sounding
    const anySolo = FL.drumLanes.some((l) => l.solo);
    if (FL.mode === "rhythm") {
      FL.drumLanes.forEach((lane, li) => {
        const audible = anySolo ? lane.solo : !lane.muted;
        if (audible && lane.steps[FL.stepIdx]) triggerDrum(ctx, FL.master, li, vel, now);
      });
    } else {
      const notes = scaleNotes();
      const grid = FL.mode === "melody" ? FL.melodyGrid : FL.chordsGrid;
      grid.forEach((row, r) => {
        if (row[FL.stepIdx]) triggerPitched(ctx, FL.master, FL.mode, notes[r], vel * 0.85, now);
      });
    }
    highlightPlayhead();
    FL.timer = setTimeout(tick, stepDelayMs(FL.stepIdx));
  }

  function startPlay() {
    if (FL.playing) return;
    try { P.stop(true); } catch {}
    try { SPlay.stop(); } catch {}
    ensureAudio();
    FL.playing = true;
    FL.stepIdx = -1;
    $("#flPlay").textContent = "■";
    $("#flPlay").classList.add("on");
    tick();
  }

  function stopPlay() {
    FL.playing = false;
    FL.stepIdx = -1;
    clearTimeout(FL.timer);
    FL.timer = null;
    const b = $("#flPlay");
    if (b) { b.textContent = "▶"; b.classList.remove("on"); }
    highlightPlayhead();
  }
  window.flipStop = stopPlay;

  function highlightPlayhead() {
    $$("#flGrid .play-col").forEach((el) => el.classList.remove("play-col"));
    if (!FL.playing || FL.stepIdx < 0) return;
    $$(`#flGrid [data-c="${FL.stepIdx}"]`).forEach((el) => el.classList.add("play-col"));
  }

  function bindVelDrag(velEl) {
    velEl.querySelectorAll(".fl-vel-col").forEach((col) => {
      const apply = (e) => {
        const rect = col.getBoundingClientRect();
        const pct = Math.max(10, Math.min(100, Math.round(((rect.bottom - e.clientY) / rect.height) * 100)));
        const step = Number(col.dataset.vc);
        FL.velocities[step] = pct;
        const stem = col.querySelector(".fl-vel-stem");
        if (stem) stem.style.height = `${Math.max(4, Math.round((pct / 100) * 30))}px`;
        scheduleSave();
      };
      col.onpointerdown = (e) => {
        col.setPointerCapture(e.pointerId);
        apply(e);
        const move = (ev) => apply(ev);
        const up = () => {
          col.removeEventListener("pointermove", move);
          col.removeEventListener("pointerup", up);
        };
        col.addEventListener("pointermove", move);
        col.addEventListener("pointerup", up);
      };
    });
  }

  function renderRoll() {
    const grid = $("#flGrid");
    const vel = $("#flVel");
    if (!grid || !vel) return;

    $$("#flModes button").forEach((b) => b.classList.toggle("active", b.dataset.mode === FL.mode));
    const badge = $("#flVoiceBadge");
    if (FL.mode === "rhythm") {
      badge.classList.add("hidden");
      $("#flTargetHint").innerHTML = `Target lane: <b>${esc(FL.drumLanes[FL.targetLane].name)}</b> — click Assign to load`;
      grid.className = "fl-drum-grid";
      const anySolo = FL.drumLanes.some((l) => l.solo);
      let html = "";
      FL.drumLanes.forEach((lane, r) => {
        const dim = anySolo ? !lane.solo : lane.muted;
        const isSample = lane.src === "sample" && lane.source;
        const tag = isSample ? "SMPL" : "SYNTH";
        const tagTitle = isSample ? `${lane.source.name || "Sample"} (click to toggle Synth)` : "Built-in synth (assign a sample or click to toggle)";
        html += `<div class="fl-lane-head">
          <span class="fl-src-tag ${isSample ? "" : "synth"}" data-src-lane="${r}" title="${esc(tagTitle)}">${tag}</span>
          <span class="fl-lane-name ${FL.targetLane === r ? "target" : ""}" data-aud-lane="${r}" title="Click to audition & target for Harvest sounds">${esc(lane.name)}</span>
          <button class="fl-ms ${lane.muted ? "muted" : ""}" data-mute="${r}" type="button" title="Mute">M</button>
          <button class="fl-ms ${lane.solo ? "soloed" : ""}" data-solo="${r}" type="button" title="Solo">S</button>
        </div>`;
        for (let c = 0; c < 16; c++) {
          const on = lane.steps[c];
          html += `<div class="fl-drum-cell ${Math.floor(c / 4) % 2 ? "shade" : ""} ${on ? "on-" + r : ""} ${FL.playing && FL.stepIdx === c ? "play-col" : ""} ${dim ? "row-muted" : ""}" data-r="${r}" data-c="${c}"></div>`;
        }
      });
      grid.innerHTML = html;

      grid.querySelectorAll(".fl-drum-cell").forEach((cell) => {
        cell.onclick = () => {
          const r = Number(cell.dataset.r), c = Number(cell.dataset.c);
          FL.drumLanes[r].steps[c] = !FL.drumLanes[r].steps[c];
          if (FL.drumLanes[r].steps[c]) {
            const ctx = ensureAudio();
            triggerDrum(ctx, FL.master, r, (FL.velocities[c] || 80) / 100, ctx.currentTime);
          }
          scheduleSave();
          renderRoll();
        };
      });
      grid.querySelectorAll("[data-mute]").forEach((b) => (b.onclick = () => {
        const i = Number(b.dataset.mute);
        FL.drumLanes[i].muted = !FL.drumLanes[i].muted;
        scheduleSave(); renderRoll();
      }));
      grid.querySelectorAll("[data-solo]").forEach((b) => (b.onclick = () => {
        const i = Number(b.dataset.solo);
        FL.drumLanes[i].solo = !FL.drumLanes[i].solo;
        scheduleSave(); renderRoll();
      }));
      grid.querySelectorAll("[data-src-lane]").forEach((b) => (b.onclick = () => {
        const i = Number(b.dataset.srcLane);
        const lane = FL.drumLanes[i];
        if (!lane.source) {
          setStatus(`Assign a Harvest hit or Sample to ${lane.name} first.`);
          return;
        }
        lane.src = lane.src === "sample" ? "synth" : "sample";
        const ctx = ensureAudio();
        triggerDrum(ctx, FL.master, i, 0.85, ctx.currentTime);
        scheduleSave(); renderRoll();
        setStatus(`${lane.name}: ${lane.src === "sample" ? lane.source.name : "Built-in synth"}`);
      }));
      grid.querySelectorAll("[data-aud-lane]").forEach((b) => (b.onclick = () => {
        const i = Number(b.dataset.audLane);
        FL.targetLane = i;
        const ctx = ensureAudio();
        triggerDrum(ctx, FL.master, i, 0.85, ctx.currentTime);
        renderRoll();
      }));

      vel.style.gridTemplateColumns = "136px repeat(16, minmax(26px, 1fr))";
      let vHtml = `<div class="fl-roll-lbl">VEL</div>`;
      for (let c = 0; c < 16; c++) {
        const has = FL.drumLanes.some((l) => l.steps[c]);
        const h = has ? Math.max(4, Math.round((FL.velocities[c] / 100) * 30)) : 0;
        vHtml += `<div class="fl-vel-col" data-vc="${c}">${has ? `<div class="fl-vel-stem" style="height:${h}px"></div>` : ""}</div>`;
      }
      vel.innerHTML = vHtml;
      bindVelDrag(vel);
      return;
    }

    // Melody or Chords mode
    const voice = FL.mode === "melody" ? FL.melodySource : FL.chordsSource;
    badge.classList.remove("hidden");
    const isSample = voice && voice.type === "sample" && voice.ref;
    $("#flVoiceTag").textContent = isSample ? "SMPL" : "SYNTH";
    $("#flVoiceTag").classList.toggle("synth", !isSample);
    $("#flVoiceName").textContent = isSample ? voice.name : "Built-in synth";
    $("#flTargetHint").innerHTML = `Target voice: <b>${FL.mode === "melody" ? "MELODY" : "CHORDS"}</b> — click Assign to load`;

    grid.className = "fl-roll-grid";
    const notes = scaleNotes();
    const src = FL.mode === "melody" ? FL.melodyGrid : FL.chordsGrid;
    const cls = FL.mode === "melody" ? "on-melody" : "on-chords";
    let html = "";
    notes.forEach((n, r) => {
      html += `<div class="fl-roll-lbl" data-note="${r}" title="Click to audition ${n.name}">${n.name}</div>`;
      for (let c = 0; c < 16; c++) {
        html += `<div class="fl-roll-cell ${Math.floor(c / 4) % 2 ? "shade" : ""} ${src[r][c] ? cls : ""} ${FL.playing && FL.stepIdx === c ? "play-col" : ""}" data-r="${r}" data-c="${c}"></div>`;
      }
    });
    grid.innerHTML = html;

    grid.querySelectorAll(".fl-roll-lbl").forEach((lbl) => (lbl.onclick = () => {
      const ctx = ensureAudio();
      triggerPitched(ctx, FL.master, FL.mode, notes[Number(lbl.dataset.note)], 0.85, ctx.currentTime);
    }));
    grid.querySelectorAll(".fl-roll-cell").forEach((cell) => {
      cell.onclick = () => {
        const r = Number(cell.dataset.r), c = Number(cell.dataset.c);
        src[r][c] = !src[r][c];
        if (src[r][c]) {
          const ctx = ensureAudio();
          triggerPitched(ctx, FL.master, FL.mode, notes[r], (FL.velocities[c] || 80) / 100, ctx.currentTime);
        }
        scheduleSave(); renderRoll();
      };
    });

    vel.style.gridTemplateColumns = "46px repeat(16, minmax(26px, 1fr))";
    let vHtml = `<div class="fl-roll-lbl">VEL</div>`;
    for (let c = 0; c < 16; c++) {
      const has = src.some((row) => row[c]);
      const h = has ? Math.max(4, Math.round((FL.velocities[c] / 100) * 30)) : 0;
      vHtml += `<div class="fl-vel-col" data-vc="${c}">${has ? `<div class="fl-vel-stem" style="height:${h}px"></div>` : ""}</div>`;
    }
    vel.innerHTML = vHtml;
    bindVelDrag(vel);
  }

  async function assignSource(srcObj) {
    try {
      setStatus(`Loading ${srcObj.name}…`);
      await loadSourceBuffer(srcObj);
      if (FL.mode === "rhythm") {
        const lane = FL.drumLanes[FL.targetLane];
        lane.source = srcObj;
        lane.src = "sample";
        const ctx = ensureAudio();
        triggerDrum(ctx, FL.master, FL.targetLane, 0.9, ctx.currentTime);
        setStatus(`Assigned "${srcObj.name}" to ${lane.name}`);
      } else if (FL.mode === "melody") {
        FL.melodySource = { type: "sample", name: srcObj.name, ref: srcObj };
        const ctx = ensureAudio();
        triggerPitched(ctx, FL.master, "melody", scaleNotes()[3], 0.85, ctx.currentTime);
        setStatus(`Assigned "${srcObj.name}" to Melody`);
      } else {
        FL.chordsSource = { type: "sample", name: srcObj.name, ref: srcObj };
        const ctx = ensureAudio();
        triggerPitched(ctx, FL.master, "chords", scaleNotes()[3], 0.85, ctx.currentTime);
        setStatus(`Assigned "${srcObj.name}" to Chords`);
      }
      scheduleSave();
      renderRoll();
    } catch (e) {
      setStatus(`Could not load sound: ${e.message || e}`);
    }
  }

  async function previewSource(srcObj) {
    try {
      const buf = await loadSourceBuffer(srcObj);
      if (!buf) return;
      const ctx = ensureAudio();
      const s = ctx.createBufferSource();
      s.buffer = buf;
      s.connect(FL.master);
      s.start(ctx.currentTime);
    } catch (e) {
      setStatus(`Preview failed: ${e.message || e}`);
    }
  }

  function renderPicker() {
    const list = $("#flPickList");
    if (!list) return;
    $$("#flSrcFilt button").forEach((b) => b.classList.toggle("on", b.dataset.src === FL.srcTab));
    if (FL.srcTab === "harvest") {
      const items = (typeof hvAll === "function" ? hvAll() : []) || [];
      if (!items.length) {
        list.innerHTML = `<span class="dim">Click <b>Scan song</b> or <b>Auto-Pull Harvest</b> to find hits, bass, riffs and vocals.</span>`;
        return;
      }
      list.innerHTML = items.slice(0, 60).map((it, idx) => {
        const name = (it.label || it.kind || "hit").split(" · ")[0];
        const info = `${it.lane || ""} · ${((it.t1 - it.t0) * 1000).toFixed(0)} ms`;
        return `<div class="fl-pick-row" data-hi="${idx}">
          <div class="fl-pick-meta" title="Click to preview"><b>${esc(name)}</b><span>${esc(info)}</span></div>
          <button class="btn mini" data-assign="${idx}">Assign</button>
        </div>`;
      }).join("");
      list.querySelectorAll(".fl-pick-meta").forEach((el) => (el.onclick = () => {
        const it = items[Number(el.parentElement.dataset.hi)];
        previewSource({ kind: "harvest", lane: it.lane, t0: it.t0, t1: it.t1, name: it.label.split(" · ")[0] });
      }));
      list.querySelectorAll("[data-assign]").forEach((btn) => (btn.onclick = () => {
        const it = items[Number(btn.dataset.assign)];
        assignSource({ kind: "harvest", lane: it.lane, t0: it.t0, t1: it.t1, name: it.label.split(" · ")[0] });
      }));
      return;
    }

    // Samples tab
    if (!FL.samples.length) {
      list.innerHTML = `<span class="dim">No kept samples yet. Keep sounds in the Sampler tab or import files.</span>`;
      return;
    }
    list.innerHTML = FL.samples.map((s, idx) => {
      return `<div class="fl-pick-row" data-si="${idx}">
        <div class="fl-pick-meta" title="Click to preview"><b>${esc(s.name)}</b><span>sample</span></div>
        <button class="btn mini" data-assign="${idx}">Assign</button>
      </div>`;
    }).join("");
    list.querySelectorAll(".fl-pick-meta").forEach((el) => (el.onclick = () => {
      const s = FL.samples[Number(el.parentElement.dataset.si)];
      previewSource({ kind: "sample", sid: s.id, name: s.name });
    }));
    list.querySelectorAll("[data-assign]").forEach((btn) => (btn.onclick = () => {
      const s = FL.samples[Number(btn.dataset.assign)];
      assignSource({ kind: "sample", sid: s.id, name: s.name });
    }));
  }

  async function autoPullHarvest() {
    if (!S.project) return;
    if (typeof HV !== "undefined" && !HV.items) {
      await scanHarvest();
    }
    const items = (typeof hvAll === "function" ? hvAll() : []) || [];
    if (!items.length) {
      setStatus("No Harvest sounds found yet — try running Scan song.");
      return;
    }
    const pick = (fn) => items.find(fn);
    const hits = items.filter((it) => it.kind === "hit");
    const byName = (re) => hits.find((it) => re.test((it.label || "").toLowerCase()));
    const kick = byName(/kick|bd|bass drum/) || hits[0];
    const snare = byName(/snare|clap|rim/) || hits[1];
    const hat = byName(/hat|hh|cymbal|shaker/) || hits[2];
    const perc = byName(/perc|tom|conga|bongo|fx/) || hits.find((h) => h !== kick && h !== snare && h !== hat);
    const melodic = pick((it) => it.kind === "melody" || it.kind === "bass") || pick((it) => it.kind === "vocal");

    const assigned = [];
    const pairs = [[0, kick], [1, snare], [2, hat], [3, perc]];
    for (const [idx, it] of pairs) {
      if (!it) continue;
      const srcObj = { kind: "harvest", lane: it.lane, t0: it.t0, t1: it.t1, name: (it.label || "hit").split(" · ")[0] };
      try {
        await loadSourceBuffer(srcObj);
        FL.drumLanes[idx].source = srcObj;
        FL.drumLanes[idx].src = "sample";
        assigned.push(FL.drumLanes[idx].name);
      } catch {}
    }
    if (melodic) {
      const mObj = { kind: "harvest", lane: melodic.lane, t0: melodic.t0, t1: melodic.t1, name: (melodic.label || "riff").split(" · ")[0] };
      try {
        await loadSourceBuffer(mObj);
        FL.melodySource = { type: "sample", name: mObj.name, ref: mObj };
        FL.chordsSource = { type: "sample", name: mObj.name, ref: mObj };
        assigned.push("MELODY/CHORDS");
      } catch {}
    }
    scheduleSave();
    renderPicker();
    renderRoll();
    setStatus(assigned.length ? `Loaded from Harvest: ${assigned.join(", ")}` : "Could not load Harvest clips.");
  }

  function randomize() {
    if (FL.mode === "rhythm") {
      const p = 0.55;
      FL.drumLanes[0].steps = Array.from({ length: 16 }, (_, c) => c === 0 || (c % 4 === 0 && Math.random() < 0.65) || Math.random() < p * 0.25);
      FL.drumLanes[1].steps = Array.from({ length: 16 }, (_, c) => c === 4 || c === 12 || Math.random() < p * 0.16);
      FL.drumLanes[2].steps = Array.from({ length: 16 }, (_, c) => (c % 2 === 0 && Math.random() < 0.78) || Math.random() < p * 0.35);
      FL.drumLanes[3].steps = Array.from({ length: 16 }, () => Math.random() < p * 0.28);
    } else if (FL.mode === "melody") {
      FL.melodyGrid = Array.from({ length: 7 }, () => Array(16).fill(false));
      for (let c = 0; c < 16; c++) {
        if (Math.random() < (c % 4 === 0 ? 0.8 : 0.4)) {
          FL.melodyGrid[Math.floor(Math.random() * 7)][c] = true;
        }
      }
    } else {
      FL.chordsGrid = Array.from({ length: 7 }, () => Array(16).fill(false));
      const rootChoices = [4, 5, 6];
      [0, 6, 10, 14].forEach((c) => {
        const base = rootChoices[Math.floor(Math.random() * rootChoices.length)];
        FL.chordsGrid[base][c] = true;
        FL.chordsGrid[Math.max(0, base - 2)][c] = true;
        FL.chordsGrid[Math.max(0, base - 4)][c] = true;
      });
    }
    FL.velocities = Array.from({ length: 16 }, (_, c) => Math.round(58 + (c % 4 === 0 ? 28 : 0) + Math.random() * 14));
    scheduleSave();
    renderRoll();
    setStatus(`Randomized ${FL.mode} pattern`);
  }

  function clearMode() {
    if (FL.mode === "rhythm") FL.drumLanes.forEach((l) => l.steps.fill(false));
    else if (FL.mode === "melody") FL.melodyGrid.forEach((r) => r.fill(false));
    else FL.chordsGrid.forEach((r) => r.fill(false));
    scheduleSave();
    renderRoll();
    setStatus(`Cleared ${FL.mode}`);
  }

  function audioBufferToWavBlob(buf) {
    const numCh = buf.numberOfChannels, sr = buf.sampleRate, len = buf.length;
    const dataBytes = len * numCh * 2;
    const out = new ArrayBuffer(44 + dataBytes);
    const v = new DataView(out);
    const str = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
    str(0, "RIFF"); v.setUint32(4, 36 + dataBytes, true); str(8, "WAVE");
    str(12, "fmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true);
    v.setUint16(22, numCh, true); v.setUint32(24, sr, true);
    v.setUint32(28, sr * numCh * 2, true); v.setUint16(32, numCh * 2, true);
    v.setUint16(34, 16, true); str(36, "data"); v.setUint32(40, dataBytes, true);
    let pos = 44;
    for (let i = 0; i < len; i++) {
      for (let ch = 0; ch < numCh; ch++) {
        const s = Math.max(-1, Math.min(1, buf.getChannelData(ch)[i]));
        v.setInt16(pos, s < 0 ? s * 0x8000 : s * 0x7fff, true);
        pos += 2;
      }
    }
    return new Blob([out], { type: "audio/wav" });
  }

  function sliceAudioBuffer(buf, startFrame, numFrames) {
    const out = new AudioBuffer({
      length: numFrames,
      numberOfChannels: buf.numberOfChannels,
      sampleRate: buf.sampleRate,
    });
    for (let ch = 0; ch < buf.numberOfChannels; ch++) {
      const src = buf.getChannelData(ch);
      out.getChannelData(ch).set(src.subarray(startFrame, startFrame + numFrames));
    }
    return out;
  }

  async function bounceLoop() {
    if (!S.project) return;
    setStatus("Rendering 1-bar loop…");
    const bpm = projectBpm();
    const six = 60 / bpm / 4;
    const barDur = 16 * six;
    const sr = 44100;
    const barFrames = Math.round(barDur * sr);
    // Render 2 bars and keep bar 2 so tails from beat 4 wrap cleanly onto beat 1.
    const off = new OfflineAudioContext(2, barFrames * 2, sr);
    const notes = scaleNotes();
    const anySolo = FL.drumLanes.some((l) => l.solo);

    for (let pass = 0; pass < 2; pass++) {
      const offset = pass * barDur;
      for (let c = 0; c < 16; c++) {
        const when = offset + c * six + (c % 2 ? (FL.swing / 100) * six * 0.35 : 0);
        const vel = (FL.velocities[c] || 80) / 100;
        if (FL.mode === "rhythm") {
          FL.drumLanes.forEach((lane, li) => {
            const audible = anySolo ? lane.solo : !lane.muted;
            if (audible && lane.steps[c]) triggerDrum(off, off.destination, li, vel, when);
          });
        } else {
          const grid = FL.mode === "melody" ? FL.melodyGrid : FL.chordsGrid;
          grid.forEach((row, r) => {
            if (row[c]) triggerPitched(off, off.destination, FL.mode, notes[r], vel * 0.85, when);
          });
        }
      }
    }
    const rendered = await off.startRendering();
    const looped = sliceAudioBuffer(rendered, barFrames, barFrames);
    const wav = audioBufferToWavBlob(looped);
    const fd = new FormData();
    const bpmLabel = Number.isInteger(bpm) ? String(bpm) : bpm.toFixed(2).replace(/\.?0+$/, "");
    const fname = `Flip_${FL.mode}_${bpmLabel}bpm.wav`;
    fd.append("files", wav, fname);
    const r = await fetch(`/api/projects/${S.project.id}/samples/import`, { method: "POST", body: fd });
    if (!r.ok) throw new Error(await r.text());
    FL.samples = await api("GET", `/api/projects/${S.project.id}/samples`);
    renderPicker();
    setStatus(`Saved exact 1-bar loop "${fname}" to Samples`);
  }

  async function sendToArrange() {
    if (!S.project) return;
    setStatus("Sending Rhythm pattern to Arrange…");
    const rows = [];
    for (const lane of FL.drumLanes) {
      let sid = null;
      if (lane.source && lane.source.kind === "sample") {
        sid = lane.source.sid;
      } else if (lane.source && lane.source.kind === "harvest") {
        const res = await api("POST", `/api/projects/${S.project.id}/samples`, {
          lane: lane.source.lane, t0: lane.source.t0, t1: lane.source.t1, name: lane.source.name || lane.name,
        });
        sid = res.sample.id;
        lane.source = { kind: "sample", sid, name: res.sample.name };
      }
      if (!sid) continue;
      rows.push({
        sid,
        gain_db: 0,
        choke: true,
        mute: !!lane.muted,
        steps: lane.steps.map((on, c) => (on ? Math.round(((FL.velocities[c] || 80) / 100) * 1000) / 1000 : 0)),
      });
    }
    if (!rows.length) {
      setStatus("Assign at least one Harvest hit or Sample to a Rhythm lane first.");
      return;
    }
    const created = await api("POST", `/api/projects/${S.project.id}/steps`, { name: "Flip Rhythm" });
    const lane = created.lane || (created.lanes && created.lanes[created.lanes.length - 1]);
    const lid = lane ? lane.id : created.id;
    await api("PATCH", `/api/projects/${S.project.id}/steps/${lid}`, {
      name: "Flip Rhythm",
      bars: 1,
      swing: Math.round((FL.swing / 100) * 0.75 * 1000) / 1000,
      rows,
    });
    setStatus(`Added "Flip Rhythm" (${rows.length} rows) to Arrange!`);
    scheduleSave();
  }

  async function copyPatternFromSong() {
    if (!S.project) return;
    let body = {};
    if (FL.songBars.length > 0) {
      FL.songBarIdx = (FL.songBarIdx + 1) % FL.songBars.length;
      body = { bar: FL.songBars[FL.songBarIdx] };
    }
    setStatus("Analyzing drums from song…");
    const res = await api("POST", `/api/projects/${S.project.id}/flip/drum-pattern`, body);
    if (Array.isArray(res.candidate_bars) && res.candidate_bars.length) {
      FL.songBars = res.candidate_bars;
      const pos = FL.songBars.indexOf(res.bar);
      FL.songBarIdx = pos >= 0 ? pos : 0;
    }
    res.steps.forEach((row, i) => {
      if (FL.drumLanes[i]) FL.drumLanes[i].steps = row.map(Boolean);
    });
    if (Array.isArray(res.velocities) && res.velocities.length === 16) {
      FL.velocities = res.velocities.map((v) => Math.max(10, Math.min(100, Math.round(v))));
    }
    FL.mode = "rhythm";
    scheduleSave();
    renderRoll();
    const srcLabel = res.source === "drums" ? "drums stem" : "full mix";
    const more = FL.songBars.length > 1 ? ` · click again for another bar (${FL.songBarIdx + 1}/${FL.songBars.length})` : "";
    setStatus(`Copied drum pattern from bar ${res.bar_display}/${res.total_bars} (${srcLabel})${more}`);
  }

  function wire() {
    $("#flPlay").onclick = () => (FL.playing ? stopPlay() : startPlay());
    $("#flSwing").oninput = (e) => {
      FL.swing = Number(e.target.value);
      $("#flSwingVal").textContent = `${FL.swing}%`;
      scheduleSave();
    };
    $$("#flModes button").forEach((b) => (b.onclick = () => {
      FL.mode = b.dataset.mode;
      scheduleSave();
      renderRoll();
    }));
    $("#flVoiceBadge").onclick = () => {
      const voice = FL.mode === "melody" ? FL.melodySource : FL.chordsSource;
      if (!voice.ref) {
        setStatus(`Assign a Harvest clip or Sample to ${FL.mode} first.`);
        return;
      }
      voice.type = voice.type === "sample" ? "synth" : "sample";
      scheduleSave();
      renderRoll();
    };
    $$("#flSrcFilt button").forEach((b) => (b.onclick = () => {
      FL.srcTab = b.dataset.src;
      renderPicker();
    }));
    $("#flScan").onclick = async () => {
      await scanHarvest();
      FL.srcTab = "harvest";
      renderPicker();
    };
    $("#flAutoPull").onclick = () => autoPullHarvest().catch((e) => setStatus(e.message || String(e)));
    $("#flCopySong").onclick = () => copyPatternFromSong().catch((e) => setStatus(`Copy failed: ${e.message || e}`));
    $("#flDice").onclick = randomize;
    $("#flClear").onclick = clearMode;
    const expBtn = $("#flExportBtn"), expMenu = $("#flExportMenu");
    if (expBtn && expMenu) {
      expBtn.onclick = (e) => { e.stopPropagation(); expMenu.classList.toggle("hidden"); };
      document.addEventListener("click", (e) => { if (!e.target.closest(".fl-export-wrap")) expMenu.classList.add("hidden"); });
    }
    $("#flBounce").onclick = () => {
      expMenu?.classList.add("hidden");
      bounceLoop().catch((e) => setStatus(`Bounce failed: ${e.message || e}`));
    };
    $("#flToArrange").onclick = () => {
      expMenu?.classList.add("hidden");
      sendToArrange().catch((e) => setStatus(`Send failed: ${e.message || e}`));
    };
  }

  window.openFlip = async function () {
    if (!S.project) return;
    if (FL.pid !== S.project.id) {
      stopPlay();
      FL.pid = S.project.id;
      FL.bufCache.clear();
      FL.songBars = [];
      FL.songBarIdx = -1;
      const saved = await api("GET", `/api/projects/${S.project.id}/flip`).catch(() => ({}));
      applyState(saved || {});
    }
    FL.samples = await api("GET", `/api/projects/${S.project.id}/samples`).catch(() => []);
    const k = projectKey();
    $("#flBpm").textContent = projectBpm().toFixed(2).replace(/\.00$/, "");
    $("#flKey").textContent = `${k.code} · ${k.root} ${k.minor ? "min" : "maj"}`;
    $("#flSwing").value = FL.swing;
    $("#flSwingVal").textContent = `${FL.swing}%`;
    setScreen("flip");
    steps(4);
    renderPicker();
    renderRoll();
  };

  window.flipKey = function (e) {
    if (e.code === "Space") {
      e.preventDefault();
      FL.playing ? stopPlay() : startPlay();
    }
  };

  wire();
})();
