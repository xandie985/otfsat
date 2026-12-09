// Mission Control UI for OTFSAT — communicates with Relate 1.6.0 WASM in worker.js.

const SCENARIOS = [
  {
    id: "sts-93",
    code: "STS-93",
    badge: "Real Flight Replay",
    badgeClass: "badge-green",
    title: "AC1 Phase A launch short (23 July 1999)",
    desc: "NSTS-37425 symptoms: AC1 phase A volts drop + H2O loop C/W light.",
    alarms: ["AC1 phase A volts", "C/W H2O LOOP"],
    source:
      "STS-93 Space Shuttle Mission Report, NSTS-37425 (Sept 1999), flight problem STS-93-V-01, pp. 15, 20–21: AC1 phase A fell from 114 to 21.5 Vac; momentary H2O loop light on C/W panel F7; fuel cell 1 pH sensor self-test.",
    note:
      "Honest caveat: this was a 0.44 s transient, not a sustained bus loss, and the phase-A reading already names the bus. What the graph proves is structural provenance: tying the H2O loop light, loop 2 conditioner, and FC1 pH sensor directly to AC1 A (p. 7–249). SSME engine controllers are in ascent procedures, not this book.",
  },
  {
    id: "ac2",
    code: "AC2",
    badge: "Multi-System",
    badgeClass: "badge-cyan",
    title: "Cooling, hydraulic & fuel-cell alarms",
    desc: "5 cross-subsystem symptoms resolve cleanly to AC2 over phase AC2 B.",
    alarms: ["freon flow loop 2", "hyd qty 2", "fc2 cool pump dp", "imu fan dp", "air temp av bay 3"],
  },
  {
    id: "mnb-da2",
    code: "MNB DA2",
    badge: "Hard Case",
    badgeClass: "badge-amber",
    title: "Cabin pressure & life support dropout",
    desc: "F1 favors smaller MNB O15 (2/5); SUPPLIES flags upstream MNB DA2 (5/5).",
    alarms: ["cab dP/dT", "ppo2 snsr b,c", "o2/n2 flow sys 2", "h2o pump out press", "freon flow loop 2"],
  },
  {
    id: "one-alarm",
    code: "1-ALARM",
    badge: "Triage",
    badgeClass: "badge-muted",
    title: "Single symptom differential check",
    desc: "Starts from 'pl bay doors' and isolates exact next checks per candidate.",
    alarms: ["pl bay doors"],
  },
];

const CYPHER_PRESETS = [
  {
    label: "4-Hop Supply Chain",
    query: `MATCH p = (u:Bus)-[:SUPPLIES*1..4]->(:Bus {name: 'AC1 MMC1'})
RETURN [n IN nodes(p) | n.name] AS chain,
       [r IN relationships(p) | r.basis] AS basis,
       [r IN relationships(p) | r.page_label] AS pages
ORDER BY length(p), chain[0]`,
  },
  {
    label: "Shared Equipment (AC1 ∩ AC2)",
    query: `MATCH (:Bus {name: 'AC1'})-[r1:POWERS]->(e:Equipment)<-[r2:POWERS]-(:Bus {name: 'AC2'})
RETURN e.name AS shared_equipment, r1.page_label AS ac1_page, r2.page_label AS ac2_page
ORDER BY shared_equipment
LIMIT 25`,
  },
  {
    label: "Full-Text Search (BM25)",
    query: `MATCH (s:Signal)
SEARCH s IN (FULLTEXT INDEX signal_fts FOR 'fc2 cool pump' LIMIT 5) SCORE AS score
MATCH (s)<-[:OF_SIGNAL]-(:Indication)<-[r:INDICATES]-(b:Bus)
RETURN s.name AS signal, round(score, 2) AS bm25, b.name AS bus, r.page_label AS page
ORDER BY bm25 DESC, bus`,
  },
  {
    label: "Top Buses by Equipment Lost",
    query: `MATCH (b:Bus)-[r:POWERS]->(e:Equipment)
RETURN b.name AS bus, b.ssr AS ssr, count(DISTINCT e) AS lost_items, min(r.page_label) AS first_page
ORDER BY lost_items DESC
LIMIT 15`,
  },
  {
    label: "Blocked Write Test",
    query: `CREATE (:Intruder {note: 'Read-only WASM mode rejects writes'})`,
  },
];

const state = {
  ready: false,
  meta: null,
  activeScenario: "sts-93",
  alarms: [...SCENARIOS[0].alarms],
  lastDiag: null,
  whatifLoaded: false,
  selectedGraphNode: null,
};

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

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function pageTag(page) {
  return page ? `<span class="page-tag">p. ${esc(page)}</span>` : "";
}

// ---------------------------------------------------------------- Tabs (Modern Web Guidance pattern)

const tabs = [...document.querySelectorAll('[role="tab"]')];
const panels = [...document.querySelectorAll('[role="tabpanel"]')];

function selectTab(targetTab, { focus = false } = {}) {
  for (let i = 0; i < tabs.length; i++) {
    const selected = tabs[i] === targetTab;
    tabs[i].setAttribute("aria-selected", String(selected));
    tabs[i].tabIndex = selected ? 0 : -1;
    if (selected) {
      panels[i].hidden = false;
      panels[i].tabIndex = 0;
    } else {
      panels[i].hidden = "until-found";
      panels[i].removeAttribute("tabindex");
    }
  }
  if (focus) targetTab.focus();
  if (targetTab.id === "tab-whatif" && state.ready && !state.whatifLoaded) {
    state.whatifLoaded = true;
    runWhatIfFromUI(["MNA DA1", "MNB DA2"]);
  }
}

for (const tab of tabs) {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (e) => {
    const idx = tabs.indexOf(tab);
    let next = -1;
    if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
    else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = tabs.length - 1;
    if (next >= 0) {
      e.preventDefault();
      selectTab(tabs[next], { focus: true });
    }
  });
}

panels.forEach((panel, i) => {
  panel.addEventListener("beforematch", () => selectTab(tabs[i]));
});

// ---------------------------------------------------------------- Scenario Cards & Alarm Chips

function renderScenarios() {
  const grid = document.getElementById("scenario-grid");
  grid.innerHTML = SCENARIOS.map(
    (s) => `
    <button type="button" class="scenario-btn ${state.activeScenario === s.id ? "active" : ""}" data-scenario="${s.id}">
      <div class="scenario-top">
        <span class="scenario-code">${esc(s.code)}</span>
        <span class="badge ${s.badgeClass}">${esc(s.badge)}</span>
      </div>
      <div class="scenario-title">${esc(s.title)}</div>
      <div class="scenario-desc">${esc(s.desc)}</div>
    </button>`
  ).join("");

  const active = SCENARIOS.find((s) => s.id === state.activeScenario);
  const banner = document.getElementById("scenario-banner");
  if (active && active.source) {
    banner.hidden = false;
    banner.innerHTML = `<strong>Source:</strong> ${esc(active.source)}<br><span class="muted">${esc(active.note)}</span>`;
  } else {
    banner.hidden = true;
  }
}

document.getElementById("scenario-grid").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-scenario]");
  if (!btn) return;
  const s = SCENARIOS.find((x) => x.id === btn.dataset.scenario);
  if (!s) return;
  state.activeScenario = s.id;
  state.alarms = [...s.alarms];
  renderScenarios();
  renderChips();
  if (state.ready) runDiagnosis();
});

function renderChips() {
  const wrap = document.getElementById("alarm-chips");
  if (!state.alarms.length) {
    wrap.innerHTML = `<span class="muted small">No alarms selected — add one below or click a scenario above.</span>`;
    return;
  }
  wrap.innerHTML = state.alarms
    .map(
      (a, idx) => `
      <span class="chip">
        <span>${esc(a)}</span>
        <button type="button" data-remove="${idx}" aria-label="Remove ${esc(a)}">&times;</button>
      </span>`
    )
    .join("");
}

document.getElementById("alarm-chips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-remove]");
  if (!btn) return;
  state.alarms.splice(Number(btn.dataset.remove), 1);
  state.activeScenario = null;
  renderScenarios();
  renderChips();
  if (state.ready) runDiagnosis();
});

document.getElementById("alarm-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const inp = document.getElementById("alarm-input");
  const val = inp.value.trim();
  if (val) {
    state.alarms.push(val);
    inp.value = "";
    state.activeScenario = null;
    renderScenarios();
    renderChips();
  }
  if (state.ready) runDiagnosis();
});

document.getElementById("btn-clear-alarms").addEventListener("click", () => {
  state.alarms = [];
  state.activeScenario = null;
  renderScenarios();
  renderChips();
  if (state.ready) runDiagnosis();
});

// ---------------------------------------------------------------- Diagnosis Rendering

async function runDiagnosis() {
  const resultsEl = document.getElementById("diag-results");
  const loadingEl = document.getElementById("diag-loading");
  if (!state.alarms.length) {
    resultsEl.hidden = true;
    loadingEl.hidden = false;
    loadingEl.textContent = "Add at least one alarm or choose a preset scenario above.";
    return;
  }
  try {
    const res = await callWorker("diagnose", { alarms: state.alarms, k: 5 });
    state.lastDiag = res;
    loadingEl.hidden = true;
    resultsEl.hidden = false;
    renderDiagnosis(res);
  } catch (err) {
    loadingEl.hidden = false;
    resultsEl.hidden = true;
    loadingEl.textContent = `Diagnosis failed: ${err.message}`;
  }
}

function renderDiagnosis(r) {
  document.getElementById("search-mode-badge").textContent =
    r.search_mode === "relate-fts" ? "Relate FULLTEXT BM25" : "BM25 fallback";

  const t = r.timings_ms || {};
  document.getElementById("diag-timings").innerHTML = Object.entries(t)
    .map(([k, v]) => `<span><strong>${esc(k)}</strong> ${esc(v)} ms</span>`)
    .join(" · ");
  if (t.total != null) {
    document.getElementById("metric-latency").textContent = `${t.total} ms`;
  }

  // 1. Signal matches
  document.getElementById("signal-matches").innerHTML = r.alarms
    .map(
      (a) => `
      <div class="sig-row">
        <span class="sig-typed">'${esc(a.typed)}'</span>
        <span class="sig-arrow">→ ${a.match ? esc(a.match.signal) : "(no match)"}</span>
        ${a.next ? `<span class="muted small">runner-up: ${esc(a.next.signal)}</span>` : ""}
      </div>`
    )
    .join("");

  // 2. Candidates
  const obsCount = r.observed_signals.length;
  const maxScore = r.candidates.length ? Math.max(...r.candidates.map((c) => c.score), 0.001) : 1;
  const candEl = document.getElementById("candidates-list");
  if (!r.candidates.length) {
    candEl.innerHTML = `<div class="muted">No bus loss table unconditionally lists those signals.</div>`;
  } else {
    candEl.innerHTML = r.candidates
      .map(
        (c, idx) => `
      <div class="cand-row ${idx === 0 ? "is-top" : ""}">
        <div class="cand-head">
          <span class="cand-name">${idx + 1}. ${esc(c.bus)} <span class="badge badge-muted">SSR-${esc(c.ssr)}</span></span>
          <span class="cand-stats">covers ${c.hit}/${obsCount} · lists ${c.total} · F1 ${c.score.toFixed(3)}</span>
        </div>
        <div class="score-bar"><div class="score-fill" style="width:${Math.round((c.score / maxScore) * 100)}%"></div></div>
      </div>`
      )
      .join("");
  }

  // Upstream explaining-away callout
  const upCallout = document.getElementById("upstream-callout");
  if (r.explained_by_upstream && r.explained_by_upstream.length) {
    const u = r.explained_by_upstream[0];
    const top0 = r.candidates[0];
    upCallout.hidden = false;
    upCallout.innerHTML = `<strong>Upstream explanation:</strong> <code>${esc(top0.bus)}</code> loses power whenever <code>${esc(u.bus)}</code> is lost (<code>${esc(u.chain.join(" → "))}</code>, ${pageTag(u.page)}), and <code>${esc(u.bus)}</code> covers <strong>${u.hit}/${obsCount}</strong> alarms — one upstream fault explains them all.`;
  } else {
    upCallout.hidden = true;
  }

  const closeNote = document.getElementById("close-score-note");
  const cs = r.candidates;
  if (cs.length > 1 && cs[0].hit > cs[1].hit && cs[0].score - cs[1].score < 0.02) {
    closeNote.hidden = false;
    closeNote.textContent = `Close F1 scores: ${cs[0].bus} covers ${cs[0].hit} alarms vs ${cs[1].bus} (${cs[1].hit}), because F1 divides by total table size (${cs[0].total} indications). Differential checks settle it.`;
  } else {
    closeNote.hidden = true;
  }

  // 3. Interactive SVG Fault Graph
  renderFaultGraph(r.graph);

  // 4. Differential checks
  const diffEl = document.getElementById("differential-list");
  if (!r.check_next.length) {
    diffEl.innerHTML = `<div class="muted small">Need at least two candidate buses to compute separating checks.</div>`;
  } else {
    diffEl.innerHTML = r.check_next
      .map(
        (d) => `
      <div class="diff-card">
        <div class="diff-bus">${esc(d.bus)}</div>
        ${
          d.checks.length
            ? d.checks
                .map(
                  (ch) => `
              <div class="diff-item">
                <span>${esc(ch.signal)}</span>
                <span>${(ch.pages || []).map(pageTag).join(" ")}</span>
              </div>`
                )
                .join("")
            : `<div class="muted small">No unique unconditional indications vs the other candidates.</div>`
        }
      </div>`
      )
      .join("");
  }

  // 5. Explain top bus
  const seen = r.explain.filter((e) => e.seen);
  const expected = r.explain.filter((e) => !e.seen && e.rel === "INDICATES");
  const cond = r.explain.filter((e) => !e.seen && e.rel === "INDICATES_IF");
  const directUps = (r.upstream || []).filter((u) => u.chain.length === 2).slice(0, 6);

  let expHtml = seen
    .map(
      (e) => `
    <div class="explain-row">
      <span><span class="badge badge-cyan">SEEN</span> ${esc(e.text)}</span>
      ${pageTag(e.page)}
    </div>`
    )
    .join("");

  if (expected.length || cond.length) {
    expHtml += `<div class="inline-note">Also predicted on this table: <strong>${expected.length}</strong> unconditional + <strong>${cond.length}</strong> conditional indications (not yet reported).</div>`;
    expHtml += expected
      .slice(0, 3)
      .map(
        (e) => `
      <div class="explain-row">
        <span><span class="badge badge-muted">EXPECT</span> ${esc(e.text)}</span>
        ${pageTag(e.page)}
      </div>`
      )
      .join("");
  }

  if (directUps.length) {
    expHtml += `<div class="inline-note"><strong>Upstream suppliers:</strong> ${directUps
      .map((u) => `<code>${esc(u.chain[0])}</code> ${pageTag(u.pages[0])}`)
      .join(", ")}</div>`;
  }
  document.getElementById("explain-list").innerHTML = expHtml;

  // 6. Impact: feeds + equipment
  const feedsEl = document.getElementById("feeds-list");
  feedsEl.innerHTML = r.impact.feeds
    .map((f) => {
      const others = (f.other_supplies || []).join(", ") || "none listed";
      return `
      <div class="feed-row">
        <div class="diff-item">
          <span><code>${esc(f.target)}</code> loses this supply · still fed by: <strong>${esc(others)}</strong></span>
          ${pageTag(f.page)}
        </div>
      </div>`;
    })
    .join("");

  document.getElementById("equip-filter").value = "";
  renderEquipmentTable(r.impact.equipment);
}

function renderEquipmentTable(items) {
  const q = document.getElementById("equip-filter").value.trim().toLowerCase();
  const filtered = q
    ? items.filter((e) => e.equipment.toLowerCase().includes(q) || (e.panel || "").toLowerCase().includes(q))
    : items;

  document.getElementById("equipment-summary").textContent = q
    ? `Showing ${filtered.length} of ${items.length} lost equipment items.`
    : `${items.length} equipment items powered by ${state.lastDiag?.candidates?.[0]?.bus || "this bus"}.`;

  const tbody = document.querySelector("#equipment-table tbody");
  tbody.innerHTML = filtered
    .slice(0, 120)
    .map(
      (e) => `
    <tr>
      <td class="mono">${esc(e.panel || "—")}</td>
      <td>${esc(e.equipment)}</td>
      <td>${pageTag(e.page)}</td>
    </tr>`
    )
    .join("");
}

document.getElementById("equip-filter").addEventListener("input", () => {
  if (state.lastDiag) renderEquipmentTable(state.lastDiag.impact.equipment);
});

// ---------------------------------------------------------------- Interactive SVG Graph

function renderFaultGraph(graph) {
  const svg = document.getElementById("fault-svg");
  const inspector = document.getElementById("graph-inspector");
  state.selectedGraphNode = null;

  if (!graph || !graph.nodes.length) {
    svg.innerHTML = "";
    inspector.textContent = "No graph elements for the current alarm set.";
    return;
  }

  const sigs = graph.nodes.filter((n) => n.kind === "signal");
  const ups = graph.nodes.filter((n) => n.kind === "bus_up");
  const top = graph.nodes.filter((n) => n.kind === "bus_top");
  const cands = graph.nodes.filter((n) => n.kind === "bus_cand");
  const feds = graph.nodes.filter((n) => n.kind === "bus_fed");
  const eqs = graph.nodes.filter((n) => n.kind === "equipment");

  const rightCount = Math.max(feds.length + eqs.length, sigs.length, ups.length + top.length + cands.length, 4);
  const H = Math.max(360, rightCount * 36 + 50);
  const W = 760;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);

  const pos = new Map();
  const placeCol = (list, x, yStart, yEnd) => {
    if (!list.length) return;
    const span = Math.max(40, yEnd - yStart);
    const step = span / (list.length + 1);
    list.forEach((n, i) => pos.set(n.id, { x, y: yStart + step * (i + 1) }));
  };

  placeCol(sigs, 115, 25, H - 25);
  // Middle column: upstream at top, top bus at center, rival candidates below
  placeCol(ups, 355, 20, Math.min(130, H * 0.34));
  placeCol(top, 355, H * 0.36, H * 0.62);
  placeCol(cands, 355, H * 0.66, H - 20);

  // Right column: fed buses top half, equipment bottom half
  if (feds.length && eqs.length) {
    const split = H * (feds.length / (feds.length + eqs.length));
    placeCol(feds, 625, 20, Math.max(120, split));
    placeCol(eqs, 625, Math.max(125, split), H - 15);
  } else {
    placeCol(feds, 625, 20, H - 20);
    placeCol(eqs, 625, 20, H - 20);
  }

  const colors = {
    bus_up: { fill: "#291d07", stroke: "#f59e0b", text: "#fcd34d" },
    bus_top: { fill: "#0a2a3d", stroke: "#38bdf8", text: "#e0f2fe" },
    bus_cand: { fill: "#162235", stroke: "#64748b", text: "#cbd5e1" },
    signal: { fill: "#221336", stroke: "#a855f7", text: "#e9d5ff" },
    bus_fed: { fill: "#092920", stroke: "#10b981", text: "#a7f3d0" },
    equipment: { fill: "#2b0d17", stroke: "#f43f5e", text: "#fecdd3" },
  };
  const edgeColors = {
    SUPPLIES: "#f59e0b",
    INDICATES: "#38bdf8",
    FEEDS: "#10b981",
    POWERS: "#f43f5e",
  };

  const trunc = (s, n = 22) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

  const edgeSvg = graph.edges
    .map((e) => {
      const a = pos.get(e.source);
      const b = pos.get(e.target);
      if (!a || !b) return "";
      const mx = (a.x + b.x) / 2;
      const d = `M ${a.x} ${a.y} C ${mx} ${a.y}, ${mx} ${b.y}, ${b.x} ${b.y}`;
      const col = edgeColors[e.type] || "#64748b";
      const dash = e.type === "SUPPLIES" ? 'stroke-dasharray="5 3"' : "";
      const w = e.highlight || e.type === "SUPPLIES" ? 2.1 : 1.3;
      const op = e.highlight === false ? 0.45 : 0.8;
      return `<path class="g-edge" data-eid="${esc(e.id)}" data-src="${esc(e.source)}" data-dst="${esc(e.target)}"
        d="${d}" fill="none" stroke="${col}" stroke-width="${w}" stroke-opacity="${op}" ${dash} />`;
    })
    .join("");

  const nodeSvg = graph.nodes
    .map((n) => {
      const p = pos.get(n.id);
      if (!p) return "";
      const c = colors[n.kind] || colors.bus_cand;
      const w = n.kind === "bus_top" ? 132 : 168;
      const h = n.kind === "bus_top" ? 32 : 25;
      return `<g class="g-node" data-nid="${esc(n.id)}" transform="translate(${p.x - w / 2}, ${p.y - h / 2})" style="cursor:pointer">
        <rect width="${w}" height="${h}" rx="7" fill="${c.fill}" stroke="${c.stroke}" stroke-width="${n.kind === "bus_top" ? 2.2 : 1.3}" />
        <text x="${w / 2}" y="${h / 2 + 4}" text-anchor="middle" fill="${c.text}" font-family="ui-monospace, monospace" font-size="${n.kind === "bus_top" ? 11.5 : 10}" font-weight="600">${esc(trunc(n.label, n.kind === "bus_top" ? 16 : 24))}</text>
      </g>`;
    })
    .join("");

  svg.innerHTML = `<g class="g-edges">${edgeSvg}</g><g class="g-nodes">${nodeSvg}</g>`;

  const describeNode = (nid) => {
    const n = graph.nodes.find((x) => x.id === nid);
    if (!n) return;
    const rels = graph.edges.filter((e) => e.source === nid || e.target === nid);
    const pages = [...new Set(rels.map((e) => e.page).filter(Boolean))].slice(0, 4);
    const extra = n.panel ? ` · panel ${n.panel}` : n.other_supplies ? ` · other supplies: ${n.other_supplies.join(", ") || "none"}` : "";
    inspector.textContent = `${n.kind.replace("_", " ").toUpperCase()}: ${n.label}${extra}${pages.length ? ` · NASA ${pages.map((p) => "p. " + p).join(", ")}` : ""}`;

    svg.querySelectorAll(".g-edge").forEach((el) => {
      const match = el.dataset.src === nid || el.dataset.dst === nid;
      el.setAttribute("stroke-opacity", match ? "1" : "0.14");
      el.setAttribute("stroke-width", match ? "2.6" : "1");
    });
  };

  svg.onmousemove = (ev) => {
    const gNode = ev.target.closest(".g-node");
    if (gNode) {
      describeNode(gNode.dataset.nid);
      return;
    }
    const gEdge = ev.target.closest(".g-edge");
    if (gEdge) {
      const e = graph.edges.find((x) => x.id === gEdge.dataset.eid);
      if (e) {
        const ind = e.indication ? ` ("${e.indication}")` : e.basis ? ` (${e.basis})` : "";
        inspector.textContent = `${e.source.split(":")[1]} —[${e.type}]→ ${e.target.split(":")[1]}${ind}${e.page ? ` · NASA p. ${e.page}` : ""}`;
      }
    }
  };

  svg.onclick = (ev) => {
    const gNode = ev.target.closest(".g-node");
    if (gNode) describeNode(gNode.dataset.nid);
    else {
      svg.querySelectorAll(".g-edge").forEach((el) => el.setAttribute("stroke-opacity", "0.75"));
    }
  };
}

// ---------------------------------------------------------------- Two-Failure What-If

function populateBusSelects(buses) {
  const s1 = document.getElementById("fail-bus-1");
  const s2 = document.getElementById("fail-bus-2");
  s1.innerHTML = buses.map((b) => `<option value="${esc(b)}">${esc(b)}</option>`).join("");
  s2.innerHTML =
    `<option value="">(none — single failure)</option>` +
    buses.map((b) => `<option value="${esc(b)}">${esc(b)}</option>`).join("");
  s1.value = "MNA DA1";
  s2.value = "MNB DA2";
}

async function runWhatIfFromUI(failed) {
  try {
    const res = await callWorker("whatif", { failed });
    renderWhatIf(res);
  } catch (err) {
    alert(`Cascade failed: ${err.message}`);
  }
}

function renderWhatIf(r) {
  const wrap = document.getElementById("whatif-results");
  wrap.hidden = false;

  const onlyKeys = r.only_together ? Object.keys(r.only_together).sort() : [];
  document.getElementById("whatif-kpis").innerHTML = `
    <div class="kpi"><div class="kpi-val">${Object.keys(r.lost).length}</div><div class="kpi-lbl">Buses down</div></div>
    <div class="kpi"><div class="kpi-val">${r.equipment}</div><div class="kpi-lbl">Equipment items lost</div></div>
    <div class="kpi"><div class="kpi-val">${r.signals}</div><div class="kpi-lbl">Expected signals</div></div>
    <div class="kpi"><div class="kpi-val">${r.ms} ms</div><div class="kpi-lbl">Fixpoint query time</div></div>
  `;

  const onlyBox = document.getElementById("only-together-box");
  if (onlyKeys.length) {
    onlyBox.hidden = false;
    onlyBox.innerHTML = `<strong>Lost ONLY in combination (${onlyKeys.length} buses · ${r.only_together_equipment} extra equipment items):</strong> Neither failure causes these alone — every redundant feed is lost together:<br>
      <div class="mt-md">${onlyKeys
        .map(
          (b) =>
            `<span class="badge badge-red">${esc(b)}</span> <span class="muted small">(${esc(r.only_together[b].via.join(" + "))})</span>`
        )
        .join(" &nbsp; ")}</div>`;
  } else {
    onlyBox.hidden = true;
  }

  const byRound = new Map();
  for (const [bus, why] of Object.entries(r.lost)) {
    if (why.round === 0) continue;
    if (!byRound.has(why.round)) byRound.set(why.round, []);
    byRound.get(why.round).push([bus, why]);
  }
  const roundsEl = document.getElementById("whatif-rounds");
  const sortedRounds = [...byRound.keys()].sort((a, b) => a - b);
  roundsEl.innerHTML = sortedRounds.length
    ? sortedRounds
        .map((rnd) => {
          const items = byRound.get(rnd).sort((a, b) => a[0].localeCompare(b[0]));
          return `<div class="round-block">
            <div class="diff-bus">Round ${rnd} (${items.length} buses)</div>
            ${items
              .map(([bus, why]) => {
                const via = Array.isArray(why.via) ? why.via.join(", ") : why.via;
                return `<div class="diff-item">
                  <span><code>${esc(bus)}</code> <span class="muted small">${esc(why.basis)} · via ${esc(via)}</span></span>
                  ${pageTag(why.page)}
                </div>`;
              })
              .join("")}
          </div>`;
        })
        .join("")
    : `<div class="muted small">No downstream buses lost from the stated SUPPLIES/FEEDS links.</div>`;

  const partEl = document.getElementById("whatif-partial");
  partEl.innerHTML = r.partial.length
    ? r.partial
        .map(
          (p) => `
      <div class="feed-row">
        <div class="diff-item">
          <span><code>${esc(p.bus)}</code> <span class="muted small">lost ${esc(p.gone.join(", "))}</span></span>
          <span class="badge badge-green">still fed: ${esc(p.left.join(", "))}</span>
        </div>
      </div>`
        )
        .join("")
    : `<div class="muted small">No partially degraded multi-feed buses remain powered.</div>`;
}

document.getElementById("whatif-presets").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-fail]");
  if (!btn) return;
  document.querySelectorAll("#whatif-presets .btn-chip").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  const buses = btn.dataset.fail.split(",");
  document.getElementById("fail-bus-1").value = buses[0];
  document.getElementById("fail-bus-2").value = buses[1] || "";
  if (state.ready) runWhatIfFromUI(buses);
});

document.getElementById("whatif-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const b1 = document.getElementById("fail-bus-1").value;
  const b2 = document.getElementById("fail-bus-2").value;
  if (state.ready) runWhatIfFromUI([b1, b2].filter(Boolean));
});

// ---------------------------------------------------------------- Live Cypher Console

function renderCypherPresets() {
  const wrap = document.getElementById("cypher-presets");
  wrap.innerHTML = CYPHER_PRESETS.map(
    (p, i) => `<button type="button" class="btn btn-chip ${i === 0 ? "active" : ""}" data-preset="${i}">${esc(p.label)}</button>`
  ).join("");
  document.getElementById("cypher-input").value = CYPHER_PRESETS[0].query;
}

document.getElementById("cypher-presets").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-preset]");
  if (!btn) return;
  document.querySelectorAll("#cypher-presets .btn-chip").forEach((b) => b.classList.remove("active"));
  btn.classList.add("active");
  const p = CYPHER_PRESETS[Number(btn.dataset.preset)];
  document.getElementById("cypher-input").value = p.query;
  if (state.ready) runCypher();
});

async function runCypher() {
  const query = document.getElementById("cypher-input").value.trim();
  const errEl = document.getElementById("cypher-error");
  const wrap = document.getElementById("cypher-table-wrap");
  const metaEl = document.getElementById("cypher-meta");
  if (!query) return;
  try {
    const r = await callWorker("cypher", { query });
    errEl.hidden = true;
    wrap.hidden = false;
    metaEl.textContent = `${r.rows.length} rows in ${r.ms} ms (read-only)`;
    const thead = document.querySelector("#cypher-table thead");
    const tbody = document.querySelector("#cypher-table tbody");
    thead.innerHTML = `<tr>${r.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
    tbody.innerHTML = r.rows
      .slice(0, 200)
      .map(
        (row) =>
          `<tr>${r.columns
            .map((c) => {
              const v = row[c];
              const text = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "");
              return `<td class="mono">${esc(text)}</td>`;
            })
            .join("")}</tr>`
      )
      .join("");
  } catch (err) {
    wrap.hidden = true;
    errEl.hidden = false;
    errEl.textContent = `Engine rejected query: ${err.message}`;
    metaEl.textContent = "Rejected by Relate read-only guard";
  }
}

document.getElementById("cypher-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (state.ready) runCypher();
});

document.getElementById("cypher-input").addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && state.ready) {
    e.preventDefault();
    runCypher();
  }
});

// ---------------------------------------------------------------- Boot

async function boot() {
  renderScenarios();
  renderChips();
  renderCypherPresets();

  const statusPill = document.getElementById("engine-status");
  const statusText = document.getElementById("engine-status-text");

  try {
    const metaRes = await fetch("./data/meta.json");
    if (metaRes.ok) {
      state.meta = await metaRes.json();
      document.getElementById("signal-datalist").innerHTML = state.meta.signals
        .map((s) => `<option value="${esc(s)}">`)
        .join("");
      populateBusSelects(state.meta.buses);
    }

    const info = await callWorker("init", { dataUrl: "./data/fdir.cypher.gz" });
    state.ready = true;
    statusPill.className = "status-pill status-ready";
    statusText.textContent = `Relate ${info.wasmVersion} WASM · ${info.nodes.toLocaleString()} nodes · ${info.relationships.toLocaleString()} edges · Read-Only · ${info.loadMs} ms`;
    document.getElementById("metric-graph").innerHTML = `${info.nodes.toLocaleString()} <span class="metric-subval">nodes · ${info.relationships.toLocaleString()} edges</span>`;

    // If WASM 1.6.0 does not have SEARCH, replace the FTS preset with a helpful Cypher fallback
    if (!info.hasFulltext) {
      CYPHER_PRESETS[2] = {
        label: "Signal Text Match",
        query: `MATCH (s:Signal)<-[:OF_SIGNAL]-(:Indication)<-[r:INDICATES]-(b:Bus)
WHERE toLower(s.name) CONTAINS 'cool pump'
RETURN s.name AS signal, b.name AS bus, r.page_label AS page
ORDER BY signal, bus`,
      };
      renderCypherPresets();
    }

    await runDiagnosis();
  } catch (err) {
    statusPill.className = "status-pill status-error";
    statusText.textContent = `WASM failed: ${err.message}`;
    const loadingEl = document.getElementById("diag-loading");
    loadingEl.hidden = false;
    loadingEl.textContent = `Could not initialize Relate WASM: ${err.message}`;
  }
}

boot();
