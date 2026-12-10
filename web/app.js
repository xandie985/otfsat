// OTFSAT Mission Control UI — powered exclusively by @relate/relate-wasm@1.6.0 in worker.js.

const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => Number(n).toLocaleString("en-US");
const pg = (p) => (p ? `p. ${p}` : "—");
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const SCENARIOS = [
  {
    id: "sts93",
    code: "STS-93",
    tag: "Real Flight Replay",
    color: "var(--amber)",
    title: "AC1 Phase A launch short (23 July 1999)",
    desc: "NSTS-37425 symptoms: AC1 phase A volts drop + H2O loop C/W light.",
    alarms: ["AC1 phase A volts", "C/W H2O LOOP"],
    source:
      "<b>Source:</b> STS-93 Space Shuttle Mission Report, NSTS-37425 (Sept 1999), flight problem STS-93-V-01, pp. 15, 20–21: AC1 phase A fell from 114 to 21.5 Vac; momentary H2O loop light on C/W panel F7; fuel cell 1 pH sensor self-test (high pH).",
    caveat:
      "<b>Honest caveat:</b> this was a 0.44 s transient, not a sustained bus loss, and the phase-A reading already names the bus. What the graph proves is structural provenance: tying the H2O loop light, loop 2 conditioner, and FC1 pH sensor directly to AC1 A (p. 7–249). SSME engine controllers are in ascent procedures, not this book.",
  },
  {
    id: "ac2",
    code: "AC2",
    tag: "Multi-System",
    color: "var(--cyan)",
    title: "Cooling, hydraulic & fuel-cell alarms",
    desc: "5 cross-subsystem symptoms resolve cleanly to AC2 over phase AC2 B.",
    alarms: ["freon flow loop 2", "hyd qty 2", "fc2 cool pump dp", "imu fan dp", "air temp av bay 3"],
    source:
      "<b>Source:</b> JSC-48027 AC2 bus-loss table (SSR-120, pp. 7–255–256) vs phase table AC2 B (SSR-122, p. 7–261). Five symptoms span freon cooling, hydraulics, fuel-cell pump ΔP, IMU fan, and avionics bay air temp — AC2 covers all 5/5.",
    caveat: null,
  },
  {
    id: "mnbda2",
    code: "MNB DA2",
    tag: "Hard Case",
    color: "var(--magenta)",
    title: "Cabin pressure & life support dropout",
    desc: "F1 favors smaller MNB O15 (2/5); SUPPLIES flags upstream MNB DA2 (5/5).",
    alarms: ["cab dP/dT", "ppo2 snsr b,c", "o2/n2 flow sys 2", "h2o pump out press", "freon flow loop 2"],
    source:
      "<b>Source:</b> JSC-48027 MNB DA2 (SSR-30, pp. 7–128–131) and MNB O15 (SSR-45, p. 7–155). Both tables share cabin life-support signals, while MNB DA2 states 'Includes all MNB sub-buses' on p. 7–128.",
    caveat:
      "<b>Why it's hard:</b> F1 rewards the small 18-signal MNB O15 table (2/5 covered) over the 103-signal upstream MNB DA2 table (5/5 covered). Follow the magenta SUPPLIES flag to see one upstream fault explain all 5 alarms.",
  },
  {
    id: "one",
    code: "1-ALARM",
    tag: "Triage",
    color: "var(--green)",
    title: "Single symptom differential check",
    desc: "Starts from 'pl bay doors' and isolates exact next checks per candidate.",
    alarms: ["pl bay doors"],
    source:
      "<b>Source:</b> JSC-48027 payload bay door indications across AC2 MMC2 (p. 7–265), MNB MMC2 (p. 7–151), MNB MPC2 (p. 7–141), and MNC DA3. Differential checks pinpoint the fastest confirming gauge.",
    caveat: null,
  },
];

const CY_SAMPLES = [
  {
    label: "4-Hop Supply Chain",
    q: `MATCH p = (u:Bus)-[:SUPPLIES*1..4]->(:Bus {name: 'AC1 MMC1'})
RETURN [n IN nodes(p) | n.name] AS chain,
       [r IN relationships(p) | r.basis] AS basis,
       [r IN relationships(p) | r.page_label] AS pages
ORDER BY length(p), chain[0]`,
  },
  {
    label: "Shortest Supply Path",
    q: `MATCH p = SHORTEST 1 (a:Bus {name: 'MNA DA1'})-[:SUPPLIES]->+(b:Bus {name: 'AC1 MMC1'})
RETURN [n IN nodes(p) | n.name] AS chain,
       [r IN relationships(p) | r.page_label] AS pages`,
  },
  {
    label: "Shared Equipment (AC2 ∩ MNB DA2)",
    q: `MATCH (:Bus {name: 'AC2'})-[r1:POWERS]->(e:Equipment)<-[r2:POWERS]-(:Bus {name: 'MNB DA2'})
RETURN e.name AS shared_equipment, r1.page_label AS ac2_page, r2.page_label AS da2_page
ORDER BY shared_equipment
LIMIT 25`,
  },
  {
    label: "Full-Text Search (BM25)",
    q: `MATCH (s:Signal)
SEARCH s IN (FULLTEXT INDEX signal_fts FOR 'fc2 cool pump' LIMIT 5) SCORE AS score
MATCH (s)<-[:OF_SIGNAL]-(:Indication)<-[r:INDICATES]-(b:Bus)
RETURN s.name AS signal, round(score, 2) AS bm25, b.name AS bus, r.page_label AS page
ORDER BY bm25 DESC, bus`,
  },
  {
    label: "Top Buses by Equipment Lost",
    q: `MATCH (b:Bus)-[r:POWERS]->(e:Equipment)
RETURN b.name AS bus, b.ssr AS ssr, count(DISTINCT e) AS lost_items, min(r.page_label) AS first_page
ORDER BY lost_items DESC
LIMIT 15`,
  },
  {
    label: "Blocked Write Test",
    q: `CREATE (:Intruder {note: 'Read-only WASM mode rejects writes'})`,
    danger: true,
  },
];

const CASC_PRESETS = [
  { label: "MNA DA1 + MNB DA2", a: "MNA DA1", b: "MNB DA2" },
  { label: "MNA FPC1 + MNB FPC2", a: "MNA FPC1", b: "MNB FPC2" },
  { label: "AC1 + AC2", a: "AC1", b: "AC2" },
  { label: "Single: MNA DA1 only", a: "MNA DA1", b: "" },
];

const state = {
  ready: false,
  meta: null,
  initInfo: null,
  alarms: [],
  scenario: null,
  focus: null,
  result: null,
  ws: "diagnose",
  queries: 0,
  cypherLast: null,
  cypherHist: [],
  sg: { x: 0, y: 0, k: 1, labels: true },
  casc: null,
  sugSel: -1,
  sugHits: [],
  diagSeq: 0,
};

// ---------------------------------------------------------------- Web Worker Bridge

const worker = new Worker("./worker.js", { type: "module" });
let reqSeq = 0;
const pending = new Map();

function callWorker(type, payload = {}) {
  return new Promise((resolve, reject) => {
    const id = ++reqSeq;
    pending.set(id, { resolve, reject });
    worker.postMessage({ id, type, ...payload });
  });
}

worker.onmessage = ({ data }) => {
  const entry = pending.get(data.id);
  if (!entry) return;
  pending.delete(data.id);
  if (data.ok) entry.resolve(data.result);
  else entry.reject(new Error(data.error || "Worker error"));
};

// ---------------------------------------------------------------- Console Audio (optional)

const AudioSys = {
  ctx: null,
  master: null,
  on: localStorage.getItem("otfsat_snd") !== "off",
  unlock() {
    if (!this.ctx) {
      try {
        this.ctx = new (window.AudioContext || window.webkitAudioContext)();
        this.master = this.ctx.createGain();
        this.master.gain.value = 0.14;
        this.master.connect(this.ctx.destination);
      } catch {
        // AudioContext unavailable
      }
    }
    if (this.ctx && this.ctx.state === "suspended") this.ctx.resume();
  },
  blip(f, d, type, v, delay) {
    if (!this.on || reduced || !this.ctx || this.ctx.state !== "running") return;
    const t = this.ctx.currentTime + (delay || 0);
    const o = this.ctx.createOscillator();
    const g = this.ctx.createGain();
    o.type = type || "sine";
    o.frequency.setValueAtTime(f, t);
    g.gain.setValueAtTime(0, t);
    g.gain.linearRampToValueAtTime(v || 0.5, t + 0.012);
    g.gain.exponentialRampToValueAtTime(0.001, t + d);
    o.connect(g);
    g.connect(this.master);
    o.start(t);
    o.stop(t + d + 0.05);
  },
  tick() { this.blip(720, 0.07, "square", 0.25); },
  add() { this.blip(660, 0.09, "sine", 0.5); this.blip(990, 0.1, "sine", 0.35, 0.06); },
  confirm() { this.blip(880, 0.1, "sine", 0.45); this.blip(1320, 0.14, "sine", 0.4, 0.09); },
  alarm() { this.blip(554, 0.12, "square", 0.3); this.blip(440, 0.16, "square", 0.3, 0.13); },
  error() { this.blip(140, 0.22, "sawtooth", 0.4); this.blip(110, 0.2, "sawtooth", 0.3, 0.08); },
  round(i) { this.blip(300 + i * 90, 0.09, "triangle", 0.4); },
  boot() { this.blip(520, 0.12, "sine", 0.35); this.blip(780, 0.12, "sine", 0.35, 0.1); this.blip(1040, 0.2, "sine", 0.35, 0.2); },
};

document.addEventListener("pointerdown", () => AudioSys.unlock(), { passive: true });
document.addEventListener("keydown", () => AudioSys.unlock());

function syncSnd() {
  const b = $("sndBtn");
  b.classList.toggle("on", AudioSys.on);
  b.setAttribute("aria-pressed", String(AudioSys.on));
  $("sndTxt").textContent = AudioSys.on ? "SND ON" : "SND OFF";
  b.querySelector(".snd-waves").style.opacity = AudioSys.on ? "1" : ".2";
}

$("sndBtn").addEventListener("click", () => {
  AudioSys.on = !AudioSys.on;
  localStorage.setItem("otfsat_snd", AudioSys.on ? "on" : "off");
  syncSnd();
  if (AudioSys.on) {
    AudioSys.unlock();
    AudioSys.tick();
  }
});
syncSnd();

// ---------------------------------------------------------------- Toast, Clock, Starfield, Animations

function toast(msg, kind, actionLabel, actionFn, ttl) {
  const box = $("toasts");
  while (box.children.length >= 3) box.firstChild.remove();
  const el = document.createElement("div");
  el.className = "toast " + (kind || "info");
  const icons = { ok: "✓", err: "✕", info: "◆" };
  el.innerHTML = `<span class="ic">${icons[kind] || icons.info}</span><span>${esc(msg)}</span>`;
  if (actionLabel) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = actionLabel;
    b.addEventListener("click", () => {
      actionFn && actionFn();
      kill();
    });
    el.appendChild(b);
  }
  box.appendChild(el);
  let killed = false;
  function kill() {
    if (killed) return;
    killed = true;
    el.classList.add("out");
    setTimeout(() => el.remove(), 320);
  }
  setTimeout(kill, ttl || 4200);
}

function tickClock() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  $("clock").textContent = `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())} GMT`;
}
tickClock();
setInterval(tickClock, 1000);

(function () {
  const cv = $("stars");
  const cx = cv.getContext("2d");
  let W = 0, H = 0, stars = [], raf = null, running = true;
  const DPR = Math.min(window.devicePixelRatio || 1, 1.5);
  function size() {
    W = window.innerWidth;
    H = window.innerHeight;
    cv.width = W * DPR;
    cv.height = H * DPR;
    cv.style.width = W + "px";
    cv.style.height = H + "px";
    cx.setTransform(DPR, 0, 0, DPR, 0, 0);
    const n = Math.min(150, Math.floor((W * H) / 11000));
    stars = Array.from({ length: n }, () => ({
      x: Math.random() * W,
      y: Math.random() * H,
      r: Math.random() * 1.3 + 0.3,
      s: Math.random() * 0.14 + 0.03,
      tw: Math.random() * Math.PI * 2,
      c: Math.random() < 0.08 ? "#ffb02e" : Math.random() < 0.16 ? "#3fd6ff" : "#c9d6f5",
    }));
  }
  function frame(t) {
    cx.clearRect(0, 0, W, H);
    const sy = window.scrollY * 0.12;
    for (const st of stars) {
      st.y += st.s;
      st.x -= st.s * 0.4;
      if (st.y > H + 4) { st.y = -4; st.x = Math.random() * W; }
      if (st.x < -4) st.x = W + 4;
      cx.globalAlpha = Math.max(0.08, 0.35 + 0.4 * Math.sin(t * 0.001 + st.tw));
      cx.fillStyle = st.c;
      cx.beginPath();
      cx.arc(st.x, ((st.y - (sy % H)) + H) % H, st.r, 0, 6.283);
      cx.fill();
    }
    cx.globalAlpha = 1;
    if (running) raf = requestAnimationFrame(frame);
  }
  size();
  window.addEventListener("resize", size);
  document.addEventListener("visibilitychange", () => {
    running = !document.hidden;
    if (running && !reduced) raf = requestAnimationFrame(frame);
    else if (raf) cancelAnimationFrame(raf);
  });
  if (!reduced) raf = requestAnimationFrame(frame);
  else { frame(0); running = false; }
})();

const io = new IntersectionObserver(
  (es) => es.forEach((e) => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }),
  { threshold: 0.12 }
);
document.querySelectorAll(".rv").forEach((el, i) => {
  el.style.transitionDelay = (i % 6) * 70 + "ms";
  io.observe(el);
});

function countUp(el, target, dec) {
  if (reduced) {
    el.textContent = dec ? target.toFixed(dec) : fmt(target);
    return;
  }
  const t0 = performance.now();
  const dur = 900;
  function step(t) {
    const p = Math.min(1, (t - t0) / dur);
    const e = 1 - Math.pow(1 - p, 3);
    const v = target * e;
    el.textContent = dec ? v.toFixed(dec) : fmt(Math.round(v));
    if (p < 1) requestAnimationFrame(step);
  }
  requestAnimationFrame(step);
}

// ---------------------------------------------------------------- Tabs & Drawer & Shortcuts

const wsTabs = [...document.querySelectorAll(".ws-tab")];
const wsPanels = [...document.querySelectorAll(".workspace")];

function setWs(ws, scroll, focusTab = false) {
  state.ws = ws;
  wsTabs.forEach((b) => {
    const active = b.dataset.ws === ws;
    b.classList.toggle("on", active);
    b.setAttribute("aria-selected", String(active));
    b.tabIndex = active ? 0 : -1;
    if (active && focusTab) b.focus();
  });
  wsPanels.forEach((s) => {
    const active = s.id === "ws-" + ws;
    s.classList.toggle("on", active);
    s.hidden = !active;
  });
  history.replaceState(null, "", "#" + ws);
  if (scroll) {
    const sec = $("ws-" + ws);
    const hdrH = parseInt(getComputedStyle(document.documentElement).getPropertyValue("--hdr")) || 64;
    const y = sec.getBoundingClientRect().top + window.scrollY - (hdrH + 44);
    window.scrollTo({ top: Math.max(0, y), behavior: reduced ? "auto" : "smooth" });
  }
  if (ws === "cascade" && state.ready && !state.casc) {
    runCascade();
  }
  AudioSys.tick();
}

wsTabs.forEach((b, idx) => {
  b.addEventListener("click", () => setWs(b.dataset.ws, true));
  b.addEventListener("keydown", (e) => {
    let next = -1;
    if (e.key === "ArrowRight") next = (idx + 1) % wsTabs.length;
    else if (e.key === "ArrowLeft") next = (idx - 1 + wsTabs.length) % wsTabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = wsTabs.length - 1;
    if (next >= 0) {
      e.preventDefault();
      setWs(wsTabs[next].dataset.ws, false, true);
    }
  });
});

$("heroCypher").addEventListener("click", () => setWs("cypher", true));

function openDrawer() { $("drawer").classList.add("on"); $("scrim").classList.add("on"); AudioSys.tick(); }
function closeDrawer() { $("drawer").classList.remove("on"); $("scrim").classList.remove("on"); }
$("manualBtn").addEventListener("click", openDrawer);
$("drawerClose").addEventListener("click", closeDrawer);
$("scrim").addEventListener("click", closeDrawer);

document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
  if (e.key === "Escape") {
    closeDrawer();
    $("suggestBox").classList.remove("on");
    return;
  }
  if (typing) return;
  if (e.key === "1") setWs("diagnose", true);
  if (e.key === "2") setWs("cascade", true);
  if (e.key === "3") setWs("cypher", true);
  if (e.key === "/") {
    e.preventDefault();
    setWs("diagnose", true);
    setTimeout(() => $("alarmInput").focus(), 300);
  }
});

function bumpQueries() {
  $("stripQueries").textContent = String(++state.queries);
}

function download(name, text, mime) {
  const b = new Blob([text], { type: mime || "text/plain" });
  const u = URL.createObjectURL(b);
  const a = document.createElement("a");
  a.href = u;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(u), 800);
}

// ---------------------------------------------------------------- Workspace 01: Scenarios & Composer

function renderScenarios() {
  $("scenarioCards").innerHTML = SCENARIOS.map(
    (s) => `
    <button type="button" class="scn${state.scenario === s.id ? " on" : ""}" data-id="${s.id}" style="--sc:${s.color}">
      <div class="code">${esc(s.code)}</div>
      <div class="tag">${esc(s.tag)}</div>
      <div class="tt">${esc(s.title)}</div>
      <div class="ds">${esc(s.desc)}</div>
      <div class="ct">${s.alarms.length} ALARM${s.alarms.length > 1 ? "S" : ""} → DIAGNOSE</div>
    </button>`
  ).join("");
  document.querySelectorAll(".scn").forEach((b) =>
    b.addEventListener("click", () => loadScenario(b.dataset.id))
  );
}

function loadScenario(id, silent = false) {
  const s = SCENARIOS.find((x) => x.id === id);
  if (!s) return;
  state.scenario = id;
  state.alarms = s.alarms.slice();
  state.focus = null;
  renderScenarios();
  renderChips();
  renderCallout();
  if (state.ready) runDiagnose();
  if (!silent) {
    AudioSys.alarm();
    toast(`${s.code} scenario loaded — ${s.alarms.length} alarm${s.alarms.length > 1 ? "s" : ""} in stream`, "info");
  }
}

function renderCallout() {
  const s = SCENARIOS.find((x) => x.id === state.scenario);
  const el = $("srcCallout");
  if (!s || !state.alarms.length) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  el.innerHTML = s.source + (s.caveat ? `<span class="cav">${s.caveat}</span>` : "");
}

$("heroRun").addEventListener("click", () => {
  loadScenario("sts93");
  setWs("diagnose", true);
});
$("emptyLoad").addEventListener("click", () => loadScenario("sts93"));

function renderChips() {
  const box = $("alarmChips");
  box.innerHTML = state.alarms.length
    ? state.alarms
        .map(
          (a, i) =>
            `<span class="chip">${esc(a)}<button type="button" class="x" data-i="${i}" aria-label="Remove ${esc(a)}">×</button></span>`
        )
        .join("")
    : '<span class="none">// no alarms in stream — add a symptom or load a scenario</span>';
  $("alarmCount").textContent = `${state.alarms.length} ACTIVE`;
  box.querySelectorAll(".x").forEach((b) =>
    b.addEventListener("click", () => {
      state.alarms.splice(+b.dataset.i, 1);
      state.focus = null;
      renderChips();
      renderCallout();
      if (state.ready) runDiagnose();
      AudioSys.tick();
    })
  );
}

function addAlarm(text) {
  const t = String(text || "").trim();
  if (!t) return;
  if (state.alarms.some((a) => a.toLowerCase() === t.toLowerCase())) {
    toast("Alarm already in stream", "info");
    return;
  }
  state.alarms.push(t);
  state.focus = null;
  state.scenario = null;
  renderScenarios();
  renderChips();
  renderCallout();
  if (state.ready) runDiagnose();
  AudioSys.add();
}

$("addBtn").addEventListener("click", () => {
  addAlarm($("alarmInput").value);
  $("alarmInput").value = "";
  $("suggestBox").classList.remove("on");
});

$("clearBtn").addEventListener("click", () => {
  if (!state.alarms.length) return;
  const prev = state.alarms.slice();
  const prevSc = state.scenario;
  state.alarms = [];
  state.scenario = null;
  state.focus = null;
  renderScenarios();
  renderChips();
  renderCallout();
  if (state.ready) runDiagnose();
  AudioSys.tick();
  toast(
    "Alarm stream cleared",
    "info",
    "UNDO",
    () => {
      state.alarms = prev;
      state.scenario = prevSc;
      renderScenarios();
      renderChips();
      renderCallout();
      if (state.ready) runDiagnose();
    },
    7000
  );
});

const sugBox = $("suggestBox");
const alarmInput = $("alarmInput");
let sugTimer = null;
let sugReq = 0;

function drawSuggest() {
  if (!state.sugHits.length) {
    sugBox.classList.remove("on");
    return;
  }
  sugBox.innerHTML = state.sugHits
    .map(
      (h, i) =>
        `<button type="button" data-name="${esc(h.signal)}" class="${i === state.sugSel ? "sel" : ""}"><span>${esc(h.signal)}</span><span class="pg">${pg(h.page)}</span></button>`
    )
    .join("");
  sugBox.classList.add("on");
  sugBox.querySelectorAll("button").forEach((b) =>
    b.addEventListener("click", () => {
      addAlarm(b.dataset.name);
      alarmInput.value = "";
      sugBox.classList.remove("on");
      state.sugHits = [];
    })
  );
}

alarmInput.addEventListener("input", () => {
  state.sugSel = -1;
  clearTimeout(sugTimer);
  const q = alarmInput.value.trim();
  if (q.length < 2 || !state.ready) {
    state.sugHits = [];
    sugBox.classList.remove("on");
    return;
  }
  const seq = ++sugReq;
  sugTimer = setTimeout(async () => {
    try {
      const hits = await callWorker("lookup", { q, k: 8 });
      if (seq !== sugReq) return;
      state.sugHits = hits;
      drawSuggest();
    } catch {
      state.sugHits = [];
      sugBox.classList.remove("on");
    }
  }, 85);
});

alarmInput.addEventListener("keydown", (e) => {
  const btns = [...sugBox.querySelectorAll("button")];
  if (e.key === "ArrowDown" && btns.length) {
    e.preventDefault();
    state.sugSel = (state.sugSel + 1) % btns.length;
    drawSuggest();
  } else if (e.key === "ArrowUp" && btns.length) {
    e.preventDefault();
    state.sugSel = (state.sugSel - 1 + btns.length) % btns.length;
    drawSuggest();
  } else if (e.key === "Enter") {
    e.preventDefault();
    if (state.sugSel >= 0 && btns[state.sugSel]) {
      addAlarm(btns[state.sugSel].dataset.name);
    } else {
      addAlarm(alarmInput.value);
    }
    alarmInput.value = "";
    state.sugHits = [];
    sugBox.classList.remove("on");
    state.sugSel = -1;
  } else if (e.key === "Escape") {
    sugBox.classList.remove("on");
  }
});

document.addEventListener("click", (e) => {
  if (!e.target.closest(".alarm-field")) sugBox.classList.remove("on");
});

// ---------------------------------------------------------------- Workspace 01: Live Diagnosis

async function runDiagnose() {
  const has = state.alarms.length > 0;
  $("emptyState").style.display = has ? "none" : "block";
  $("resultsWrap").hidden = !has;
  $("timingStrip").hidden = !has;
  if (!has) {
    $("emptyMsg").textContent = "Load a flight scenario above, or type symptoms into the alarm stream. Relate WASM resolves, ranks and cites every candidate bus loss in milliseconds.";
    state.result = null;
    return;
  }
  const seq = ++state.diagSeq;
  try {
    const r = await callWorker("diagnose", { alarms: state.alarms, k: 5, focusBus: state.focus });
    if (seq !== state.diagSeq) return;
    state.result = r;
    bumpQueries();
    renderDiagnoseResult(r);
  } catch (err) {
    if (seq !== state.diagSeq) return;
    toast(`Diagnosis error: ${err.message}`, "err");
  }
}

function renderDiagnoseResult(r) {
  const T = r.timings_ms || {};
  $("timingStrip").innerHTML =
    '<span class="lbl">PIPELINE</span>' +
    ["lookup", "diagnose", "explain", "differential", "impact", "upstream"]
      .filter((k) => T[k] !== undefined)
      .map((k) => `<span>${k} <b>${Number(T[k]).toFixed(1)} ms</b></span>`)
      .join("") +
    `<span>total <span class="tot">${Number(T.total || 0).toFixed(1)} ms</span></span>`;

  if (T.total != null) {
    $("statMs").textContent = Number(T.total).toFixed(1);
  }

  $("searchModeTag").textContent = r.search_mode === "relate-fts" ? "RELATE FULLTEXT · BM25" : "BM25 FALLBACK";

  // 1. Signal Grounding
  $("groundBody").innerHTML = r.alarms
    .map((a) => {
      const m = a.match;
      const low = !m || m.score < 2;
      return `<div class="ground-row">
        <span class="q">‘${esc(a.typed)}’</span>
        <span class="arr">→</span>
        <span class="hit">${esc(m ? m.signal : "NO MATCH")}</span>
        <span class="score${low ? " low" : ""}">${m ? m.score.toFixed(2) : "0"}${low ? " LOW" : ""}</span>
        ${a.next ? `<span class="ru">runner-up: ${esc(a.next.signal)}</span>` : ""}
      </div>`;
    })
    .join("");

  // 2. Candidate Bus Losses
  const obsCount = r.observed_signals.length;
  const focusName = r.focus ? r.focus.bus : null;
  const maxF1 = r.candidates.length ? Math.max(...r.candidates.map((c) => c.score), 0.001) : 1;

  let candHtml = "";
  const shownList = r.candidates.slice(0, 5);
  if (r.focus && !shownList.some((c) => c.bus === r.focus.bus)) {
    shownList.push(r.focus);
  }

  if (!shownList.length) {
    candHtml = '<div class="p-note">No bus loss table unconditionally lists those signals.</div>';
  } else {
    candHtml = shownList
      .map((c, i) => {
        const isF = focusName && c.bus === focusName;
        const rk = i < 5 ? i + 1 : "UP";
        let html = `<button type="button" class="cand${isF ? " focus" : ""}" data-name="${esc(c.bus)}">
          <div class="r1">
            <span class="rk">${rk}</span>
            <span class="nm">${esc(c.bus)}</span>
            <span class="ssr">SSR-${esc(c.ssr)}</span>
            <span class="f1">F1 ${c.score.toFixed(3)}</span>
          </div>
          <div class="r2">
            <div class="bar"><i style="width:${Math.max(4, (c.score / maxF1) * 100)}%"></i></div>
            <span class="meta"><span class="cov">covers ${c.hit}/${obsCount}</span> · lists ${c.total}</span>
          </div>
        </button>`;
        if (isF && r.explained_by_upstream && r.explained_by_upstream.length) {
          html += r.explained_by_upstream
            .slice(0, 2)
            .map(
              (u) =>
                `<button type="button" class="upflag" data-name="${esc(u.bus)}">⚠ SUPPLIES → upstream ${esc(u.bus)} covers ${u.hit}/${obsCount} (${esc(u.chain.join(" → "))}) · ${pg(u.page)}</button>`
            )
            .join("");
        }
        return html;
      })
      .join("");

    if (r.candidates.length > 1 && r.candidates[0].hit > r.candidates[1].hit && r.candidates[0].score - r.candidates[1].score < 0.02) {
      const c0 = r.candidates[0], c1 = r.candidates[1];
      candHtml += `<div class="close-note">Close F1 scores: ${esc(c0.bus)} covers ${c0.hit} alarms vs ${esc(c1.bus)} (${c1.hit}), because F1 divides by table size (${c0.total} indications). Differential checks settle it.</div>`;
    }
  }
  $("candBody").innerHTML = candHtml;

  $("candBody").querySelectorAll(".cand").forEach((b) =>
    b.addEventListener("click", () => {
      state.focus = b.dataset.name;
      runDiagnose();
      AudioSys.tick();
    })
  );
  $("candBody").querySelectorAll(".upflag").forEach((b) =>
    b.addEventListener("click", () => {
      state.focus = b.dataset.name;
      runDiagnose();
      AudioSys.confirm();
      toast(`Focused upstream supplier ${b.dataset.name}`, "ok");
    })
  );

  // 3. What to Check Next
  $("diffBody").innerHTML = r.check_next.length
    ? r.check_next
        .map(
          (g, i) => `<div class="diff-group">
        <div class="diff-bus"><span class="rk">#${i + 1}</span>${esc(g.bus)}</div>
        ${
          g.checks.length
            ? g.checks
                .map(
                  (c) =>
                    `<button type="button" class="diff-item" data-name="${esc(c.signal)}"><span class="plus">+</span><span>${esc(c.signal)}</span><span class="pg">${(c.pages || []).map(pg).join(", ")}</span></button>`
                )
                .join("")
            : '<div class="p-note">No unique unconditional indications vs the other candidates.</div>'
        }
      </div>`
        )
        .join("")
    : '<div class="p-note">Need at least two candidates to compute differential checks.</div>';

  $("diffBody").querySelectorAll(".diff-item").forEach((b) =>
    b.addEventListener("click", () => {
      addAlarm(b.dataset.name);
      AudioSys.confirm();
      toast(`Check reported: ${b.dataset.name}`, "ok");
    })
  );

  // 4. Explain
  const seen = r.explain.filter((e) => e.seen);
  const expected = r.explain.filter((e) => !e.seen && e.rel === "INDICATES");
  const cond = r.explain.filter((e) => !e.seen && e.rel === "INDICATES_IF");
  const directUps = (r.upstream || []).filter((u) => u.chain.length === 2);

  $("whyBody").innerHTML =
    seen
      .map(
        (e) => `<div class="why-row">
      <span class="badge seen">SEEN</span>
      <span>${esc(e.text)}</span>
      <span class="pg">${pg(e.page)}</span>
    </div>`
      )
      .join("") +
    `<div class="why-counts">Also predicted on this table: <b>${expected.length}</b> unconditional + <b>${cond.length}</b> conditional indications (not yet reported).</div>` +
    expected
      .slice(0, 3)
      .map(
        (e) => `<div class="why-row">
      <span class="badge expect">EXPECT</span>
      <span>${esc(e.text)}</span>
      <span class="pg">${pg(e.page)}</span>
    </div>`
      )
      .join("") +
    `<div class="up-chips"><span>Upstream suppliers:</span>${
      directUps.length
        ? directUps
            .slice(0, 6)
            .map(
              (u) =>
                `<button type="button" class="up-chip" data-name="${esc(u.chain[0])}">${esc(u.chain[0])}<span class="pg">${pg(u.pages[0])}</span></button>`
            )
            .join("")
        : '<span style="color:var(--dim)">none listed — root feed</span>'
    }</div>`;

  $("whyBody").querySelectorAll(".up-chip").forEach((b) =>
    b.addEventListener("click", () => {
      state.focus = b.dataset.name;
      runDiagnose();
      AudioSys.tick();
    })
  );

  // 5. Blast Radius & Interactive Subgraph
  $("blastFilter").value = "";
  renderBlast();
  renderSubgraph();
}

function renderBlast() {
  const r = state.result;
  if (!r || !r.focus) return;
  const filter = $("blastFilter").value.trim().toLowerCase();
  const rows = r.impact.equipment.filter(
    (e) => !filter || e.equipment.toLowerCase().includes(filter) || (e.panel || "").toLowerCase().includes(filter)
  );
  $("blastCount").innerHTML = `<b>${rows.length}</b> of ${r.impact.equipment.length} equipment items powered by ${esc(r.focus.bus)}`;

  const hl = (t) => {
    if (!filter) return esc(t);
    const i = t.toLowerCase().indexOf(filter);
    return i < 0 ? esc(t) : `${esc(t.slice(0, i))}<mark>${esc(t.slice(i, i + filter.length))}</mark>${esc(t.slice(i + filter.length))}`;
  };

  $("blastBody").innerHTML =
    rows
      .slice(0, 200)
      .map(
        (e) => `<tr>
      <td class="dim">${e.panel ? hl(e.panel) : "—"}</td>
      <td>${hl(e.equipment)}</td>
      <td class="pg">${pg(e.page)}</td>
    </tr>`
      )
      .join("") +
    (rows.length > 200 ? `<tr><td colspan="3" class="dim">… ${rows.length - 200} more items (filter or export CSV)</td></tr>` : "") ||
    '<tr><td colspan="3" class="dim">No equipment matches the filter.</td></tr>';

  $("fedRow").innerHTML =
    '<span style="font-family:var(--mono);font-size:11px;color:var(--mut)">FED BUSES IMPACTED:</span>' +
    (r.impact.feeds.length
      ? r.impact.feeds
          .map((f) => {
            const others = (f.other_supplies || []).join(", ") || "none listed";
            return `<span class="fed-chip">${esc(f.target)}<span class="live">still fed: ${esc(others)}</span><span class="pg">${pg(f.page)}</span></span>`;
          })
          .join("")
      : '<span style="font-family:var(--mono);font-size:11px;color:var(--dim)">none — this table feeds no redundant downstream buses</span>');
}

$("blastFilter").addEventListener("input", renderBlast);
$("blastCsv").addEventListener("click", () => {
  const r = state.result;
  if (!r || !r.focus) return;
  const filter = $("blastFilter").value.trim().toLowerCase();
  const rows = r.impact.equipment.filter(
    (e) => !filter || e.equipment.toLowerCase().includes(filter) || (e.panel || "").toLowerCase().includes(filter)
  );
  const csv =
    "panel,equipment,nasa_page\n" +
    rows.map((e) => `"${(e.panel || "").replace(/"/g, '""')}","${e.equipment.replace(/"/g, '""')}","${pg(e.page)}"`).join("\n");
  download(`otfsat_blast_${r.focus.bus.replace(/[^\w]+/g, "_")}.csv`, csv, "text/csv");
  toast(`Blast radius exported — ${rows.length} rows`, "ok");
  AudioSys.tick();
});

// ---------------------------------------------------------------- Interactive Pan/Zoom Fault Subgraph + Inspector

const SVGNS = "http://www.w3.org/2000/svg";
function sgEl(tag, attrs) {
  const el = document.createElementNS(SVGNS, tag);
  for (const k in attrs) el.setAttribute(k, attrs[k]);
  return el;
}

function showTip(ev, html) {
  const tp = $("tooltip");
  tp.innerHTML = html;
  tp.style.opacity = "1";
  moveTip(ev);
}
function moveTip(ev) {
  const tp = $("tooltip");
  const x = Math.min(ev.clientX + 14, window.innerWidth - 300);
  const y = Math.min(ev.clientY + 14, window.innerHeight - 90);
  tp.style.left = x + "px";
  tp.style.top = y + "px";
}
function hideTip() { $("tooltip").style.opacity = "0"; }

function renderSubgraph() {
  const r = state.result;
  const svg = $("subgraphSvg");
  svg.innerHTML = "";
  if (!r || !r.graph || !r.graph.nodes.length || !r.focus) return;

  const root = sgEl("g", { id: "sgRoot" });
  svg.appendChild(root);

  const gData = r.graph;
  const ups = gData.nodes.filter((n) => n.kind === "bus_up").slice(0, 4);
  const topNodes = gData.nodes.filter((n) => n.kind === "bus_top").slice(0, 1);
  const rivals = gData.nodes.filter((n) => n.kind === "bus_cand").slice(0, 2);
  const obs = gData.nodes.filter((n) => n.kind === "signal").slice(0, 5);
  const fed = gData.nodes.filter((n) => n.kind === "bus_fed").slice(0, 5);
  const eq = gData.nodes.filter((n) => n.kind === "equipment").slice(0, 10);

  const placed = new Map();
  const addPos = (n, x, y) => {
    placed.set(n.id, { ...n, x, y });
  };

  ups.forEach((n, i) => addPos(n, 98, 210 + (i - (ups.length - 1) / 2) * 76));
  if (topNodes[0]) addPos(topNodes[0], 330, 205);
  rivals.forEach((n, i) => addPos(n, 240 + i * 175, 365));
  obs.forEach((n, i) => addPos(n, 585, 50 + i * 48));
  fed.forEach((n, i) => addPos(n, 585, 290 + i * 38));
  eq.forEach((n, i) => addPos(n, 815, 42 + i * 36));

  const totalEq = r.impact.equipment.length;
  if (totalEq > eq.length && eq.length) {
    const moreId = "eq:__more__";
    placed.set(moreId, {
      id: moreId,
      kind: "equipment",
      label: `+${totalEq - eq.length} more…`,
      page: r.focus.page || (eq[0] && eq[0].page),
      x: 815,
      y: 42 + eq.length * 36,
      synthetic: true,
    });
  }

  const edgeColors = { SUPPLIES: "#ffb02e", INDICATES: "#35f19c", FEEDS: "#3fd6ff", POWERS: "#ff5ad1" };
  for (const e of gData.edges) {
    const a = placed.get(e.source);
    const b = placed.get(e.target);
    if (!a || !b) continue;
    const g = sgEl("g", {});
    const d = `M${a.x},${a.y} C${(a.x + b.x) / 2},${a.y} ${(a.x + b.x) / 2},${b.y} ${b.x},${b.y}`;
    const thin = e.type === "POWERS" || e.highlight === false;
    const color = edgeColors[e.type] || "#8b7bff";
    const p = sgEl("path", {
      d,
      fill: "none",
      stroke: color,
      "stroke-width": thin ? "1.1" : "1.9",
      opacity: thin ? ".48" : ".86",
      "stroke-dasharray": e.type === "POWERS" ? "3 5" : "6 6",
      class: "flow",
    });
    const hit = sgEl("path", { d, fill: "none", stroke: "transparent", "stroke-width": "12" });
    g.appendChild(p);
    g.appendChild(hit);
    const extra = e.indication ? `<br><span style="color:#94a1c2">${esc(e.indication)}</span>` : "";
    hit.addEventListener("pointerenter", (ev) =>
      showTip(ev, `<span class="tk">${esc(e.type)}</span><br>${esc(a.label)} → ${esc(b.label)}${extra}<br><span class="tp">${pg(e.page)}</span>`)
    );
    hit.addEventListener("pointermove", moveTip);
    hit.addEventListener("pointerleave", hideTip);
    root.appendChild(g);
  }

  const nodeColors = {
    bus_up: "#ffb02e",
    bus_top: "#ff4d55",
    signal: "#35f19c",
    bus_fed: "#3fd6ff",
    equipment: "#ff5ad1",
    bus_cand: "#8b7bff",
  };
  const kindLabels = {
    bus_up: "UPSTREAM BUS",
    bus_top: "FOCUSED BUS",
    signal: "OBSERVED SIGNAL",
    bus_fed: "FED BUS",
    equipment: "LOST EQUIPMENT",
    bus_cand: "RIVAL CANDIDATE",
  };

  placed.forEach((n) => {
    const col = nodeColors[n.kind] || "#8b7bff";
    const kLabel = kindLabels[n.kind] || "NODE";
    const g = sgEl("g", { transform: `translate(${n.x},${n.y})`, style: "cursor:pointer" });
    const w = n.kind === "equipment" ? 154 : n.kind === "signal" ? 176 : 124;
    const h = n.kind === "bus_top" ? 44 : 30;
    const rect = sgEl("rect", {
      x: -w / 2,
      y: -h / 2,
      width: w,
      height: h,
      rx: n.kind === "signal" ? 15 : 7,
      fill: "#0d1528",
      stroke: col,
      "stroke-width": n.kind === "bus_top" ? "2.2" : "1.3",
    });
    if (n.kind === "bus_top") rect.setAttribute("filter", "drop-shadow(0 0 8px rgba(255,77,85,.6))");
    if (n.kind === "signal") rect.setAttribute("filter", "drop-shadow(0 0 6px rgba(53,241,156,.4))");
    g.appendChild(rect);

    const lbl = n.label.length > 22 ? n.label.slice(0, 21) + "…" : n.label;
    const t = sgEl("text", {
      x: 0,
      y: n.kind === "bus_top" ? -2 : 4,
      "text-anchor": "middle",
      fill: "#e9eefb",
      "font-family": "IBM Plex Mono, monospace",
      "font-size": n.kind === "bus_top" ? "12" : "10",
      "font-weight": n.kind === "bus_top" ? "600" : "400",
      class: "sg-label",
    });
    t.textContent = lbl;
    g.appendChild(t);

    if (n.kind === "bus_top" && r.focus) {
      const sub = sgEl("text", {
        x: 0,
        y: 13,
        "text-anchor": "middle",
        fill: "#94a1c2",
        "font-family": "IBM Plex Mono, monospace",
        "font-size": "8.5",
        class: "sg-label",
      });
      sub.textContent = `SSR-${r.focus.ssr} · F1 ${r.focus.score.toFixed(3)}`;
      g.appendChild(sub);
    } else if (n.kind === "bus_cand") {
      const candInfo = r.candidates.find((c) => c.bus === n.label);
      if (candInfo) {
        const sub = sgEl("text", {
          x: 0,
          y: 25,
          "text-anchor": "middle",
          fill: "#8b7bff",
          "font-family": "IBM Plex Mono, monospace",
          "font-size": "8.5",
          class: "sg-label",
        });
        sub.textContent = `covers ${candInfo.hit}/${r.observed_signals.length}`;
        g.appendChild(sub);
      }
    }

    g.addEventListener("pointerenter", (ev) =>
      showTip(ev, `<span class="tk">${esc(kLabel)}</span><br>${esc(n.label)}<br><span class="tp">${pg(n.page)}</span>`)
    );
    g.addEventListener("pointermove", moveTip);
    g.addEventListener("pointerleave", hideTip);
    g.addEventListener("click", (ev) => {
      ev.stopPropagation();
      pinInspector(n, kLabel, col);
      AudioSys.tick();
    });
    root.appendChild(g);
  });

  applySgTransform();
  applyLabels();
}

function pinInspector(n, kindLabel, color) {
  const box = $("sgInspector");
  let rows = `<div class="row"><span class="k">Kind</span><span class="v">${esc(kindLabel)}</span></div>
              <div class="row"><span class="k">NASA page</span><span class="v pg">${pg(n.page)}</span></div>`;

  const isBus = n.kind.startsWith("bus_");
  if (isBus) {
    if (n.ssr) rows += `<div class="row"><span class="k">Table</span><span class="v">${esc(n.ssr)}</span></div>`;
    rows += `<div class="row"><span class="k">Predicts</span><span class="v">${fmt(n.predicts || 0)} signals</span></div>`;
    rows += `<div class="row"><span class="k">Powers</span><span class="v">${fmt(n.powers || 0)} items</span></div>`;
    if (n.other_supplies) {
      rows += `<div class="row"><span class="k">Other feeds</span><span class="v">${esc(n.other_supplies.join(", ") || "none")}</span></div>`;
    }
  } else if (n.kind === "signal") {
    const preds = n.predicted_by || [];
    rows += `<div class="row"><span class="k">Matched candidates</span><span class="v">${esc(preds.join(", "))}</span></div>`;
  } else if (n.kind === "equipment" && n.panel) {
    rows += `<div class="row"><span class="k">Panel</span><span class="v">${esc(n.panel)}</span></div>`;
  }

  let actions = "";
  if (isBus && !n.synthetic) {
    actions += `<button type="button" class="sg-btn" id="inspFocus">FOCUS THIS BUS</button>`;
  } else if (n.kind === "signal") {
    actions += `<button type="button" class="sg-btn" id="inspAdd">+ REPORT AS ALARM</button>`;
  }

  box.innerHTML = `<span class="insp-kind" style="color:${color};border:1px solid ${color};background:rgba(255,255,255,.03)">${esc(kindLabel)}</span>
    <div class="insp-name">${esc(n.label)}</div>
    <div class="insp-rows">${rows}</div>
    <div class="insp-actions">${actions}</div>`;

  const fBtn = $("inspFocus");
  if (fBtn) fBtn.addEventListener("click", () => { state.focus = n.label; runDiagnose(); AudioSys.tick(); });
  const aBtn = $("inspAdd");
  if (aBtn) aBtn.addEventListener("click", () => { addAlarm(n.label); AudioSys.confirm(); });
}

function applySgTransform() {
  const root = $("sgRoot");
  if (root) root.setAttribute("transform", `translate(${state.sg.x},${state.sg.y}) scale(${state.sg.k})`);
}
function applyLabels() {
  document.querySelectorAll("#subgraphSvg .sg-label").forEach((t) => {
    t.style.display = state.sg.labels ? "" : "none";
  });
}

(function () {
  const svg = $("subgraphSvg");
  let drag = null;
  svg.addEventListener("pointerdown", (e) => {
    if (e.target.closest("g[style]")) return;
    drag = { x: e.clientX, y: e.clientY, ox: state.sg.x, oy: state.sg.y };
    svg.setPointerCapture(e.pointerId);
  });
  svg.addEventListener("pointermove", (e) => {
    if (!drag) return;
    state.sg.x = drag.ox + (e.clientX - drag.x);
    state.sg.y = drag.oy + (e.clientY - drag.y);
    applySgTransform();
  });
  svg.addEventListener("pointerup", () => (drag = null));
  svg.addEventListener("pointercancel", () => (drag = null));
  svg.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const rect = svg.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const k2 = Math.min(3, Math.max(0.4, state.sg.k * Math.exp(-e.deltaY * 0.0012)));
      state.sg.x = mx - (mx - state.sg.x) * (k2 / state.sg.k);
      state.sg.y = my - (my - state.sg.y) * (k2 / state.sg.k);
      state.sg.k = k2;
      applySgTransform();
    },
    { passive: false }
  );
  $("sgZoomIn").addEventListener("click", () => { state.sg.k = Math.min(3, state.sg.k * 1.25); applySgTransform(); AudioSys.tick(); });
  $("sgZoomOut").addEventListener("click", () => { state.sg.k = Math.max(0.4, state.sg.k / 1.25); applySgTransform(); AudioSys.tick(); });
  $("sgFit").addEventListener("click", () => { state.sg = { x: 0, y: 0, k: 1, labels: state.sg.labels }; applySgTransform(); AudioSys.tick(); });
  $("sgLabels").addEventListener("click", () => {
    state.sg.labels = !state.sg.labels;
    $("sgLabels").classList.toggle("on", state.sg.labels);
    applyLabels();
    AudioSys.tick();
  });
  $("sgExport").addEventListener("click", () => {
    const clone = svg.cloneNode(true);
    clone.setAttribute("xmlns", SVGNS);
    clone.setAttribute("width", "920");
    clone.setAttribute("height", "430");
    clone.setAttribute("viewBox", "0 0 920 430");
    const bg = document.createElementNS(SVGNS, "rect");
    bg.setAttribute("width", "920");
    bg.setAttribute("height", "430");
    bg.setAttribute("fill", "#080d1a");
    clone.insertBefore(bg, clone.firstChild);
    download("otfsat_subgraph.svg", '<?xml version="1.0" encoding="UTF-8"?>\n' + clone.outerHTML, "image/svg+xml");
    toast("Subgraph exported as SVG", "ok");
    AudioSys.tick();
  });
})();

// ---------------------------------------------------------------- Workspace 02: Two-Failure Cascade

function buildBusSelects(buses) {
  const groups = [
    ["AC1 FAMILY", (n) => n.startsWith("AC1")],
    ["AC2 FAMILY", (n) => n.startsWith("AC2")],
    ["AC3 FAMILY", (n) => n.startsWith("AC3")],
    ["ESSENTIAL BUSES", (n) => n.startsWith("ESS")],
    ["MAIN BUS A", (n) => n.startsWith("MNA")],
    ["MAIN BUS B", (n) => n.startsWith("MNB")],
    ["MAIN BUS C", (n) => n.startsWith("MNC")],
    ["PAYLOAD / CABIN", (n) => /^(AUX|CABPL|CNTL)/.test(n)],
  ];
  ["cascA", "cascB"].forEach((id) => {
    const sel = $(id);
    let html = id === "cascB" ? '<option value="">(none — single failure)</option>' : "";
    groups.forEach(([label, pred]) => {
      const items = buses.filter(pred);
      if (items.length) {
        html += `<optgroup label="${label}">${items.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("")}</optgroup>`;
      }
    });
    sel.innerHTML = html;
  });
  $("cascA").value = "MNA DA1";
  $("cascB").value = "MNB DA2";
}

function renderCascPresets() {
  $("cascPresets").innerHTML = CASC_PRESETS.map(
    (p, i) => `<button type="button" class="preset" data-i="${i}">${esc(p.label)}</button>`
  ).join("");
  $("cascPresets").querySelectorAll(".preset").forEach((b) =>
    b.addEventListener("click", () => {
      const p = CASC_PRESETS[+b.dataset.i];
      $("cascA").value = p.a;
      $("cascB").value = p.b;
      markCascPreset();
      if (state.ready) runCascade();
      AudioSys.alarm();
    })
  );
}

function markCascPreset() {
  const a = $("cascA").value;
  const b = $("cascB").value;
  $("cascPresets").querySelectorAll(".preset").forEach((el, i) => {
    const p = CASC_PRESETS[i];
    el.classList.toggle("on", p.a === a && p.b === b);
  });
}

function renderTxProof(c) {
  const box = $("txProofBox");
  if (!c.tx) { box.hidden = true; return; }
  const p = c.tx.proof;
  box.hidden = false;
  box.innerHTML = `<strong>✓ Cross-checked in a rolled-back transaction (${c.tx.ms} ms):</strong>
    the failures were written into the graph with <code>SET b.lost = true</code> and propagated round by round.
    ${c.tx.sameLost ? "Same" : "DIFFERENT"} ${c.tx.lost.length} buses lost as the read-only fixpoint.
    After <code>ROLLBACK</code>: ${fmt(p.after.nodes)} nodes and ${fmt(p.after.props)} properties, as before
    (${p.unchanged ? "unchanged" : "CHANGED"}); ${p.marksLeft} <code>lost</code> marks left.`;
}

function renderChains(c) {
  const panel = $("chainsPanel");
  const seen = new Set();
  const rows = (c.chains || []).filter((ch) => {
    const end = ch.chain[ch.chain.length - 1];
    if (seen.has(end) || seen.size >= 5) return false;
    seen.add(end);
    return true;
  });
  panel.hidden = !rows.length;
  $("chainsOut").innerHTML = `<p class="p-note">Shortest stated path from a failed bus to each deeply lost one,
    found with <code>MATCH p = SHORTEST 1 (a)-[:SUPPLIES]-&gt;+(b)</code>.</p>` + rows
    .map((ch) => `<div class="chain">${ch.chain.map(esc).join(" → ")} <span class="pg">pp. ${ch.pages.map(esc).join(", ")}</span></div>`)
    .join("");
}

async function runSecondFault() {
  if (!state.ready) return;
  const failed = [$("cascA").value, $("cascB").value].filter(Boolean);
  const alarms = $("sfInput").value.split(/[;\n]/).map((s) => s.trim()).filter(Boolean);
  if (!failed.length || !alarms.length) return;
  try {
    const r = await callWorker("secondfault", { failed, alarms });
    bumpQueries();
    const tx = r.tx;
    const lostNames = new Set(tx.lost.map((x) => x.bus));
    const plainTop = r.plain[0];
    $("sfOut").innerHTML = `
      <div class="sf-sig">${r.resolved.map((x) => `'${esc(x.typed)}' → <b>${esc(x.match ? x.match.signal : "no match")}</b>`).join("<br>")}</div>
      <div class="sf-cols">
        <div class="sf-box"><h6>Without the failure in the graph</h6>
          <p class="p-note">Its ${r.flood} alarms plus the new ones (${r.plainN} signals):</p>
          <ol>${r.plain.map((c) => `<li class="${lostNames.has(c.bus) ? "old" : ""}">${esc(c.bus)} · ${c.hit}/${r.plainN}</li>`).join("")}</ol>
          ${plainTop && lostNames.has(plainTop.bus) ? `<p class="p-note old">→ ${esc(plainTop.bus)}: already known to be down.</p>` : ""}
        </div>
        <div class="sf-box"><h6>Inside the transaction (${tx.lost.length} buses down)</h6>
          ${tx.explained.map((e) => `<div class="sf-sig">explained: ${esc(e.signal)} by ${esc(e.by.slice(0, 3).join(", "))}</div>`).join("")}
          ${tx.fresh.map((f) => `<div class="sf-sig">new: <b>${esc(f)}</b></div>`).join("")}
          <ol>${tx.candidates.map((c, i) => `<li class="${i === 0 ? "win" : ""}">${esc(c.bus)} · covers ${c.hit}/${tx.fresh.length}, lists ${c.total} · ${c.score.toFixed(3)}</li>`).join("") || "<li>no candidate still up predicts these</li>"}</ol>
        </div>
      </div>
      <p class="p-note">Rolled back in ${tx.ms} ms: ${fmt(tx.proof.after.nodes)} nodes, ${fmt(tx.proof.after.props)} properties
        (${tx.proof.unchanged ? "unchanged" : "CHANGED"}), ${tx.proof.marksLeft} marks left.</p>`;
    AudioSys.confirm();
  } catch (err) {
    toast(`Second-fault diagnosis failed: ${err.message}`, "err");
  }
}

async function runCascade() {
  if (!state.ready) return;
  const a = $("cascA").value;
  const b = $("cascB").value;
  const failed = [a, b].filter(Boolean);
  if (!failed.length) return;
  markCascPreset();
  try {
    const c = await callWorker("whatif", { failed });
    state.casc = c;
    bumpQueries();
    renderCascadeResult(c);
  } catch (err) {
    toast(`Cascade failed: ${err.message}`, "err");
  }
}

function renderCascadeResult(c) {
  $("cascResults").hidden = false;
  const lostEntries = Object.entries(c.lost);
  const maxRound = Math.max(0, ...lostEntries.map(([, w]) => w.round));
  const onlySet = new Set(c.only_together ? Object.keys(c.only_together) : []);

  countUp($("csLost"), lostEntries.length);
  countUp($("csRounds"), maxRound);
  countUp($("csEquip"), c.equipment);
  countUp($("csSignals"), c.signals);
  renderTxProof(c);
  renderChains(c);

  // Only-together highlight banner
  const otBox = $("onlyTogetherBox");
  if (onlySet.size) {
    otBox.hidden = false;
    const onlySorted = [...onlySet].sort();
    otBox.innerHTML = `<strong>Lost ONLY in combination (${onlySorted.length} buses · ${fmt(c.only_together_equipment)} extra equipment items):</strong> Neither failure causes these alone — every redundant feed is lost together:
      <div class="ot-chips">${onlySorted
        .map(
          (b) =>
            `<span class="bus-chip only" title="Every feed lost: ${esc(c.only_together[b].via.join(" + "))}">${esc(b)} <span style="opacity:.75;font-weight:400">(${esc(c.only_together[b].via.join(" + "))})</span></span>`
        )
        .join("")}</div>`;
  } else {
    otBox.hidden = true;
  }

  // Group lost buses by round
  const byRound = new Map();
  for (const [bus, why] of lostEntries) {
    if (!byRound.has(why.round)) byRound.set(why.round, []);
    byRound.get(why.round).push([bus, why]);
  }
  const roundsSorted = [...byRound.keys()].sort((a, b) => a - b);
  const rc = ["var(--red)", "var(--magenta)", "var(--amber)", "var(--violet)", "var(--cyan)"];
  $("cascRounds").innerHTML = roundsSorted
    .map((rnd, i) => {
      const items = byRound.get(rnd).sort((a, b) => a[0].localeCompare(b[0]));
      return `<div class="round" style="--rc:${rc[Math.min(i, 4)]}">
        <div class="round-card">
          <div class="round-head">
            <span class="rn">${rnd === 0 ? "ROUND 0 · SEEDS" : "ROUND " + rnd}</span>
            <span class="rd">${rnd === 0 ? "injected failures" : "SUPPLIES / FEEDS propagation"}</span>
            <span class="ct">${items.length} bus${items.length > 1 ? "es" : ""}</span>
          </div>
          <div class="bus-chips">${items
            .map(([bus, why]) => {
              const cls = rnd === 0 ? "seed" : onlySet.has(bus) ? "only" : "dead";
              const via = Array.isArray(why.via) ? why.via.join(", ") : why.via;
              const title = rnd === 0 ? "Injected failure" : `${why.basis} via ${via} (${pg(why.page)})`;
              return `<span class="bus-chip ${cls}" title="${esc(title)}">${esc(bus)}</span>`;
            })
            .join("")}</div>
        </div>
      </div>`;
    })
    .join("");

  [...$("cascRounds").children].forEach((el, i) =>
    setTimeout(() => {
      el.classList.add("in");
      AudioSys.round(i);
    }, reduced ? 0 : 120 + i * 180)
  );

  // Still powered (reduced redundancy)
  $("cascStill").innerHTML = c.partial.length
    ? c.partial
        .map((s) => {
          const total = s.gone.length + s.left.length;
          return `<div class="still-row">
            <span class="nm">${esc(s.bus)}</span>
            <div class="feeds">
              <div class="feed-bar">
                <i class="live" style="width:${(s.left.length / total) * 100}%"></i>
                <i class="dead" style="width:${(s.gone.length / total) * 100}%"></i>
              </div>
              <span class="fr">${s.left.length}/${total} feeds live</span>
            </div>
            <span class="lost-src">lost: ${s.gone.map(esc).join(", ")} · still fed: ${s.left.map(esc).join(", ")} · ${pg(s.page)}</span>
          </div>`;
        })
        .join("")
    : '<div class="p-note">No multi-feed bus lost a source in this configuration.</div>';

  // Expandable equipment lost table
  const eqRows = c.equipment_rows || [];
  $("cascEquipCt").textContent = fmt(c.equipment);
  $("cascEquipBody").innerHTML =
    eqRows
      .map((e) => `<tr><td>${esc(e.equipment)}</td><td class="dim">${esc(e.via)}</td><td class="pg">${pg(e.page)}</td></tr>`)
      .join("") +
    (c.equipment > eqRows.length ? `<tr><td colspan="3" class="dim">… ${c.equipment - eqRows.length} more items</td></tr>` : "");

  AudioSys.confirm();
}

$("cascRun").addEventListener("click", runCascade);
$("sfRun").addEventListener("click", runSecondFault);
$("cascReset").addEventListener("click", () => {
  $("cascA").value = "MNA DA1";
  $("cascB").value = "MNB DA2";
  $("cascResults").hidden = true;
  state.casc = null;
  markCascPreset();
  AudioSys.tick();
});
["cascA", "cascB"].forEach((id) =>
  $(id).addEventListener("change", () => {
    markCascPreset();
    if (!$("cascResults").hidden) runCascade();
  })
);
$("cascCopy").addEventListener("click", () => {
  const c = state.casc;
  if (!c) return;
  const lines = [
    "OTFSAT CASCADE REPORT (Relate 1.6.0 WASM)",
    `Seeds: ${c.failed.join(" + ")}`,
    `Buses down: ${Object.keys(c.lost).length}`,
    `Equipment lost: ${c.equipment}`,
    `Expected signals: ${c.signals}`,
  ];
  if (c.only_together) {
    lines.push(`Only in combination: ${Object.keys(c.only_together).sort().join(", ")}`);
  }
  if (navigator.clipboard) {
    navigator.clipboard.writeText(lines.join("\n")).then(
      () => toast("Cascade report copied to clipboard", "ok"),
      () => toast("Clipboard unavailable", "err")
    );
  }
  AudioSys.tick();
});

// ---------------------------------------------------------------- Workspace 03: Live Cypher Console

function renderSamples() {
  $("cySamples").innerHTML = CY_SAMPLES.map(
    (s, i) => `<button type="button" class="cy-sample${s.danger ? " danger" : ""}" data-i="${i}">${esc(s.label)}</button>`
  ).join("");
  $("cySamples").querySelectorAll(".cy-sample").forEach((b) =>
    b.addEventListener("click", () => {
      const s = CY_SAMPLES[+b.dataset.i];
      $("cyEditor").value = s.q;
      syncEditor();
      $("cySamples").querySelectorAll(".cy-sample").forEach((x) => x.classList.remove("on"));
      b.classList.add("on");
      if (state.ready) runCypher();
    })
  );
}

function highlight(src) {
  const re = /(\/\/[^\n]*)|('(?:[^'\\]|\\.)*')|\b(MATCH|OPTIONAL|RETURN|WHERE|ORDER|BY|LIMIT|SKIP|AS|DISTINCT|UNWIND|WITH|SEARCH|IN|FULLTEXT|INDEX|FOR|SCORE|CREATE|MERGE|SET|DELETE|DETACH|DROP|REMOVE|FOREACH|AND|OR|NOT|CONTAINS|ASC|DESC)\b|\b(count|min|max|sum|round|coalesce|length|nodes|relationships|collect|toLower)(?=\s*\()|(:\w+)|(\b\d+(?:\.\.\d+)?\b)|([A-Za-z_]\w*(?=\.))/gi;
  let out = "", last = 0, m;
  while ((m = re.exec(src))) {
    out += esc(src.slice(last, m.index));
    const cls = m[1] ? "tok-cm" : m[2] ? "tok-str" : m[3] ? "tok-kw" : m[4] ? "tok-fn" : m[5] ? "tok-rel" : m[6] ? "tok-num" : "tok-var";
    out += `<span class="${cls}">${esc(m[0])}</span>`;
    last = m.index + m[0].length;
  }
  return out + esc(src.slice(last));
}

function syncEditor() {
  const ta = $("cyEditor"), v = ta.value;
  $("cyHighlight").innerHTML = highlight(v) + "\n";
  const lines = v.split("\n").length;
  $("cyLines").textContent = Array.from({ length: lines }, (_, i) => i + 1).join("\n");
}

$("cyEditor").addEventListener("input", syncEditor);
$("cyEditor").addEventListener("scroll", () => {
  $("cyHighlight").scrollTop = $("cyEditor").scrollTop;
  $("cyHighlight").scrollLeft = $("cyEditor").scrollLeft;
  $("cyLines").scrollTop = $("cyEditor").scrollTop;
});
$("cyEditor").addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && state.ready) {
    e.preventDefault();
    runCypher();
  }
});

async function runCypher() {
  if (!state.ready) return;
  const q = $("cyEditor").value.trim();
  if (!q) return;
  bumpQueries();
  $("cyError").hidden = true;
  $("cyResultWrap").hidden = true;
  $("cyStatus").hidden = true;

  try {
    const r = await callWorker("cypher", { query: q });
    state.cypherLast = r;
    $("cyStatus").hidden = false;
    $("cyStatus").innerHTML = `<span class="ok">● OK</span><span class="rc">${r.rows.length} rows</span><span class="ms">${r.ms.toFixed(1)} ms</span><span class="ro">classify: '${esc(r.queryType)}' · { readOnly: true }</span>`;
    $("cyResultHead").innerHTML = `<tr>${r.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
    $("cyResultBody").innerHTML =
      r.rows
        .slice(0, 200)
        .map(
          (row) =>
            `<tr>${r.columns
              .map((c) => {
                const v = row[c];
                const txt = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "null");
                return `<td${typeof v === "number" ? ' class="pg"' : ""}>${esc(txt)}</td>`;
              })
              .join("")}</tr>`
        )
        .join("") || `<tr><td colspan="${Math.max(1, r.columns.length)}" class="dim">Query returned 0 rows.</td></tr>`;
    $("cyResultWrap").hidden = false;
    $("cyCsv").disabled = false;
    pushHistory(q);
    AudioSys.confirm();
  } catch (err) {
    state.cypherLast = null;
    $("cyCsv").disabled = true;
    const isRo = /read access|write|forbidden|Refused before running/i.test(err.message);
    $("cyError").hidden = false;
    const gated = /Refused before running/.test(err.message);
    $("cyError").innerHTML = `<div class="et">✕ ${gated ? "Refused by Relate classify() · nothing ran" : isRo ? "Relate ReadOnly Guard" : "Relate Engine Error"}</div>
      <div class="em">${esc(err.message)}</div>
      <div class="eh">${isRo ? "Relate's classify() planned it with EXPLAIN and found a write, so nothing ran. The session is also opened { readOnly: true }. Try MATCH … RETURN instead." : "Check labels/properties in the schema cards below."}</div>`;
    pushHistory(q);
    AudioSys.error();
    toast(isRo ? "Write blocked — Relate session is read-only" : "Query error", "err");
  }
}

$("cyRun").addEventListener("click", runCypher);

function pushHistory(q) {
  const t = q.replace(/\s+/g, " ").trim();
  state.cypherHist = state.cypherHist.filter((h) => h !== t);
  state.cypherHist.unshift(t);
  state.cypherHist = state.cypherHist.slice(0, 6);
  $("cyHistory").innerHTML =
    '<span class="hl">HISTORY</span>' +
    state.cypherHist.map((h, i) => `<button type="button" class="cy-hist" data-i="${i}" title="${esc(h)}">${esc(h)}</button>`).join("");
  $("cyHistory").querySelectorAll(".cy-hist").forEach((b) =>
    b.addEventListener("click", () => {
      $("cyEditor").value = state.cypherHist[+b.dataset.i];
      syncEditor();
      runCypher();
    })
  );
}

$("cyCsv").addEventListener("click", () => {
  const r = state.cypherLast;
  if (!r) return;
  const csv =
    r.columns.join(",") +
    "\n" +
    r.rows
      .map((row) =>
        r.columns
          .map((c) => {
            const v = row[c];
            const s = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "");
            return `"${s.replace(/"/g, '""')}"`;
          })
          .join(",")
      )
      .join("\n");
  download("otfsat_query.csv", csv, "text/csv");
  toast(`Query result exported — ${r.rows.length} rows`, "ok");
  AudioSys.tick();
});

// ---------------------------------------------------------------- Boot Sequence

function appendBoot(cls, html, pct) {
  const log = $("bootLog");
  const idx = log.children.length;
  const d = document.createElement("div");
  d.className = "ln";
  d.innerHTML = `<span class="t">${String(idx).padStart(2, "0")}</span><span class="${cls}">${html}</span>`;
  log.appendChild(d);
  if (pct != null) $("bootBar").style.transform = `scaleX(${pct})`;
}

function applyCounts(info, meta) {
  const lc = info.labelCounts || {};
  const rc = info.relCounts || {};
  const gzKb = meta ? Math.round(meta.gz_bytes / 1024) : 143;

  countUp($("statNodes"), info.nodes);
  $("statEdges").textContent = fmt(info.relationships);
  $("statTables").textContent = fmt(info.ssrTables);
  $("statSignals").textContent = fmt(lc.Signal || 0);
  $("statSupplies").textContent = fmt(rc.SUPPLIES || 0);
  $("statGz").textContent = `${gzKb} KB`;

  $("scBusCt").textContent = `${fmt(lc.Bus || 0)} nodes`;
  $("scSigCt").textContent = `${fmt(lc.Signal || 0)} nodes`;
  $("scIndCt").textContent = `${fmt(lc.Indication || 0)} nodes`;
  $("scEqCt").textContent = `${fmt(lc.Equipment || 0)} nodes`;
  $("scSupCt").textContent = `${fmt(rc.SUPPLIES || 0)} edges`;
  $("scFedCt").textContent = `${fmt(rc.FEEDS || 0)} edges`;
  $("scIndRelCt").textContent = `${fmt(rc.INDICATES || 0)} edges`;
  $("scCondCt").textContent = `${fmt(rc.INDICATES_IF || 0)} edges`;
  $("scPowCt").textContent = `${fmt(rc.POWERS || 0)} edges`;
  $("scSigRelCt").textContent = `${fmt(rc.OF_SIGNAL || 0)} edges`;

  $("drTables").textContent = fmt(info.ssrTables);
  $("drBuses").textContent = fmt(lc.Bus || 0);
  $("drSignals").textContent = fmt(lc.Signal || 0);
  $("drIndications").textContent = fmt(lc.Indication || 0);
  $("drEquip").textContent = fmt(lc.Equipment || 0);
  $("drSupplies").textContent = fmt(rc.SUPPLIES || 0);
  $("drFeeds").textContent = fmt(rc.FEEDS || 0);
  $("drTotals").textContent = `${fmt(info.nodes)} / ${fmt(info.relationships)}`;
  $("drPack").textContent = `2.2 MB / ${gzKb} KB`;
}

async function boot() {
  renderScenarios();
  renderChips();
  renderCascPresets();
  renderSamples();
  $("cyEditor").value = CY_SAMPLES[0].q;
  syncEditor();

  const h = location.hash.replace("#", "");
  if (["diagnose", "cascade", "cypher"].includes(h)) setWs(h, false);

  try {
    appendBoot("t", "fetch metadata &amp; web graph pack (fdir.cypher.gz)…", 0.2);
    const metaRes = await fetch("./data/meta.json");
    if (metaRes.ok) {
      state.meta = await metaRes.json();
      buildBusSelects(state.meta.buses);
      markCascPreset();
    }

    appendBoot("t", "booting @relate/relate-wasm@1.6.0 Web Worker…", 0.45);
    const info = await callWorker("init", { dataUrl: "./data/fdir.cypher.gz" });
    state.initInfo = info;
    state.ready = true;

    if (!info.hasFulltext) {
      CY_SAMPLES[2] = {
        label: "Signal Text Match",
        q: `MATCH (s:Signal)<-[:OF_SIGNAL]-(:Indication)<-[r:INDICATES]-(b:Bus)
WHERE toLower(s.name) CONTAINS 'cool pump'
RETURN s.name AS signal, b.name AS bus, r.page_label AS page
ORDER BY signal, bus`,
      };
      renderSamples();
    }

    appendBoot(
      "ok",
      `loaded ${fmt(info.nodes)} nodes · ${fmt(info.relationships)} edges in ${info.loadMs} ms <span class="cy">(${info.hasFulltext ? "signal_fts BM25" : "BM25 fallback"})</span>`,
      0.75
    );
    appendBoot("t", "open session { readOnly: true } … <span class='ok'>ok</span>", 0.88);

    // Real STS-93 self-test + auto-load
    const selfDiag = await callWorker("diagnose", { alarms: SCENARIOS[0].alarms, k: 5 });
    const top = selfDiag.candidates[0];
    appendBoot(
      "wr",
      `self-test STS-93 … ${Number(selfDiag.timings_ms.total).toFixed(1)} ms · top: ${esc(top.bus)} (F1 ${top.score.toFixed(3)})`,
      1.0
    );

    $("engineLed").classList.add("ok");
    $("engineTxt").textContent = `RELATE ${info.wasmVersion} · ${fmt(info.nodes)} NODES · ${info.loadMs} MS`;
    $("stripGraph").textContent = `LOADED · ${fmt(info.nodes)} NODES / ${fmt(info.relationships)} EDGES`;
    $("emptyLoad").disabled = false;
    applyCounts(info, state.meta);

    // Populate Workspace 01 immediately with STS-93 using the self-test result
    state.scenario = "sts93";
    state.alarms = SCENARIOS[0].alarms.slice();
    state.focus = null;
    state.result = selfDiag;
    renderScenarios();
    renderChips();
    renderCallout();
    $("emptyState").style.display = "none";
    $("resultsWrap").hidden = false;
    $("timingStrip").hidden = false;
    bumpQueries();
    renderDiagnoseResult(selfDiag);

    if (state.ws === "cascade" && !state.casc) {
      runCascade();
    }
    AudioSys.boot();
    toast(`Relate ${info.wasmVersion} WASM ready (${info.loadMs} ms) — STS-93 replay loaded`, "ok");
  } catch (err) {
    $("engineLed").classList.add("err");
    $("engineTxt").textContent = "RELATE WASM · ERROR";
    $("stripGraph").textContent = "FAILED TO LOAD";
    $("emptyMsg").textContent = `Could not initialize Relate WASM: ${err.message}`;
    appendBoot("er", `✕ ${esc(err.message)}`, 1.0);
    toast(`Boot failed: ${err.message}`, "err");
  }
}

boot();
