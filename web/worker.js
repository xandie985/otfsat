// Module Web Worker: loads @relate/relate-wasm@1.6.0 and the exported Shuttle FDIR graph,
// running all diagnosis, two-failure cascade, and read-only Cypher queries in-browser.

const WASM_URL = "https://cdn.jsdelivr.net/npm/@relate/relate-wasm@1.6.0/relate.js";

const QUERIES = {
  LOOKUP: `
    MATCH (s:Signal)
    SEARCH s IN (FULLTEXT INDEX signal_fts FOR $q LIMIT $k) SCORE AS score
    RETURN s.name AS signal, score
    ORDER BY score DESC, signal`,

  SIGNAL_PAGES: `
    UNWIND $sigs AS name
    OPTIONAL MATCH (:Signal {name: name})<-[:OF_SIGNAL]-(:Indication)<-[r:INDICATES|INDICATES_IF]-(:Bus)
    RETURN name, min(r.page_label) AS page`,

  DIAGNOSE: `
    UNWIND $obs AS o
    MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(b:Bus)
    WITH b, count(DISTINCT o) AS hit
    MATCH (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
    WITH b, hit, count(DISTINCT s) AS total
    RETURN b.name AS bus, b.ssr AS ssr, hit, total, 2.0 * hit / ($n + total) AS score
    ORDER BY score DESC, bus
    LIMIT $k`,

  EXPLAIN: `
    MATCH (b:Bus {name: $bus})-[r:INDICATES|INDICATES_IF]->(i:Indication)-[:OF_SIGNAL]->(s:Signal)
    RETURN s.name AS signal, i.text AS text, type(r) AS rel, r.condition AS condition, r.panel AS panel,
           r.page_label AS page, s.name IN $obs AS seen
    ORDER BY seen DESC, rel, page, text`,

  DIFFERENTIAL: `
    UNWIND $cands AS c
    MATCH (b:Bus {name: c})-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
    WHERE NOT s.name IN $obs
    WITH s, collect(DISTINCT b.name) AS holders, collect(DISTINCT r.page_label) AS pages
    WHERE size(holders) = 1
    WITH holders[0] AS bus, s, pages, COUNT { (s)<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(:Bus) } AS tables
    ORDER BY bus, tables, s.name
    WITH bus, collect({signal: s.name, pages: pages, tables: tables})[..$per] AS checks
    RETURN bus, checks`,

  IMPACT_EQUIPMENT: `
    MATCH (b:Bus {name: $bus})-[r:POWERS]->(e:Equipment)
    RETURN coalesce(r.panel, '') AS panel, e.name AS equipment, r.page_label AS page
    ORDER BY panel, page, equipment`,

  IMPACT_FEEDS: `
    MATCH (b:Bus {name: $bus})-[f:FEEDS]->(t:Bus)
    OPTIONAL MATCH (t)<-[:FEEDS]-(o:Bus) WHERE o <> b
    RETURN t.name AS target, f.page_label AS page, collect(o.name) AS other_supplies
    ORDER BY target`,

  UPSTREAM: `
    MATCH p = (u:Bus)-[:SUPPLIES*1..4]->(:Bus {name: $bus})
    RETURN [n IN nodes(p) | n.name] AS chain, [r IN relationships(p) | r.page_label] AS pages,
           [r IN relationships(p) | r.basis] AS basis
    ORDER BY length(p), chain[0]`,

  WHATIF_SUPPLIES: `
    MATCH (b:Bus)-[r:SUPPLIES]->(d:Bus)
    WHERE b.name IN $lost AND NOT d.name IN $lost
    RETURN d.name AS bus, b.name AS via, r.basis AS basis, r.page_label AS page
    ORDER BY bus, via`,

  WHATIF_FEEDS: `
    MATCH (t:Bus)<-[:FEEDS]-(:Bus)
    WHERE NOT t.name IN $lost
    WITH DISTINCT t, [(t)<-[f:FEEDS]-(x:Bus) | {name: x.name, page: f.page_label}] AS supplies
    WHERE all(s IN supplies WHERE s.name IN $lost)
    RETURN t.name AS bus, [s IN supplies | s.name] AS via, 'all supplies lost' AS basis,
           [s IN supplies | s.page][0] AS page`,

  WHATIF_PARTIAL: `
    MATCH (t:Bus)<-[f:FEEDS]-(x:Bus)
    WHERE NOT t.name IN $lost
    WITH t, collect({name: x.name, page: f.page_label}) AS supplies
    WITH t, [s IN supplies WHERE s.name IN $lost | s.name] AS gone,
            [s IN supplies WHERE NOT s.name IN $lost | s.name] AS left,
            [s IN supplies | s.page][0] AS page
    WHERE size(gone) > 0
    RETURN t.name AS bus, gone, left, page ORDER BY bus`,

  WHATIF_TOTALS: `
    MATCH (b:Bus) WHERE b.name IN $lost
    OPTIONAL MATCH (b)-[:POWERS]->(e:Equipment)
    WITH collect(DISTINCT e) AS eq
    UNWIND $lost AS n
    OPTIONAL MATCH (:Bus {name: n})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
    RETURN size(eq) AS equipment, count(DISTINCT s) AS signals`,

  WHATIF_EQUIP_LIST: `
    MATCH (b:Bus)-[r:POWERS]->(e:Equipment)
    WHERE b.name IN $lost
    RETURN DISTINCT e.name AS equipment, b.name AS via, r.page_label AS page
    ORDER BY equipment, via
    LIMIT 400`,
};

// Mirrored from otfsat/sandbox.py: the what-if written into the graph inside a transaction, then rolled back.
const TX = {
  MARK: `MATCH (b:Bus) WHERE b.name IN $failed
SET b.lost = true, b.lost_round = 0, b.lost_basis = 'failed' RETURN count(b) AS n`,
  SUPPLIES: `MATCH (b:Bus)-[r:SUPPLIES]->(d:Bus) WHERE b.lost = true AND d.lost IS NULL
WITH d, min(b.name) AS via, min(r.basis) AS basis, min(r.page_label) AS page
SET d.lost = true, d.lost_round = $round, d.lost_via = via, d.lost_basis = basis, d.lost_page = page
RETURN count(d) AS n`,
  FEEDS: `MATCH (t:Bus) WHERE t.lost IS NULL AND EXISTS { (t)<-[:FEEDS]-(:Bus) }
WITH t, [(t)<-[:FEEDS]-(x:Bus) | x] AS supplies
WHERE all(x IN supplies WHERE x.lost = true)
SET t.lost = true, t.lost_round = $round, t.lost_basis = 'all supplies lost'
RETURN count(t) AS n`,
  LOST: `MATCH (b:Bus) WHERE b.lost = true RETURN b.name AS bus, b.lost_round AS round ORDER BY round, bus`,
  SPLIT: `UNWIND $obs AS o
OPTIONAL MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(l:Bus) WHERE l.lost = true
WITH o, collect(DISTINCT l.name) AS by RETURN o AS signal, by ORDER BY signal`,
  DIAGNOSE: `UNWIND $fresh AS o
MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(b:Bus) WHERE b.lost IS NULL
WITH b, count(DISTINCT o) AS hit
MATCH (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
WITH b, hit, count(DISTINCT s) AS total
RETURN b.name AS bus, b.ssr AS ssr, hit, total, 2.0 * hit / ($n + total) AS score
ORDER BY score DESC, bus LIMIT 5`,
  FINGERPRINT: `MATCH (n) RETURN count(n) AS nodes, sum(size(keys(n))) AS props`,
  SHORTEST: `MATCH p = SHORTEST 1 (a:Bus)-[:SUPPLIES]->+(b:Bus {name: $bus})
WHERE a.name IN $failed
RETURN [n IN nodes(p) | n.name] AS chain, [r IN relationships(p) | r.page_label] AS pages
ORDER BY size(chain) LIMIT 1`,
};

let db = null;
let hasFulltext = false;
let fallbackSignals = null;

function fulltextQuery(text) {
  const normalized = String(text || "").replace(
    /\b(?:phase|ph)\s*([abc])\b/gi,
    (_, ph) => "Φ" + ph.toUpperCase()
  );
  const matches = normalized.match(/[A-Za-z0-9Φφ]+/g);
  return matches ? matches.map((w) => w.toLowerCase()).join(" ") : "";
}

function execRO(query, params = null) {
  const t0 = performance.now();
  const raw = db.execute(query, params ? JSON.stringify(params) : null, { readOnly: true });
  const env = JSON.parse(raw);
  const ms = performance.now() - t0;
  if (env.error) {
    const err = new Error(env.error);
    err.wire = env;
    err.ms = ms;
    throw err;
  }
  return { columns: env.columns || [], rows: env.rows || [], ms, stats: env.stats || null };
}

// Writes, for the rolled-back transaction only.
function execTx(query, params = null) {
  const env = JSON.parse(db.execute(query, params ? JSON.stringify(params) : null, null));
  if (env.error) throw new Error(env.error);
  return env.rows || [];
}

// Free Cypher gate: Relate plans the statement (EXPLAIN, nothing runs) and reports r / w / rw / s.
function classify(query, params = null) {
  const env = JSON.parse(db.classify(query, params ? JSON.stringify(params) : null));
  if (env.error) {
    const err = new Error(env.error);
    err.classify = true;
    throw err;
  }
  return env.queryType;
}

// Failed buses (+ observed signals) -> lost buses and the diagnosis of the alarms the failure doesn't explain,
// computed with writes inside BEGIN ... ROLLBACK. Returns proof: graph fingerprint before/after, marks left.
function whatIfInTransaction(failed, obs = []) {
  const t0 = performance.now();
  const before = queryRows(TX.FINGERPRINT)[0];
  let lost = [], split = [], fresh = [], candidates = [], rounds = 0;
  db.begin();
  try {
    execTx(TX.MARK, { failed });
    for (let rnd = 1; rnd <= 10; rnd++) {
      const n = execTx(TX.SUPPLIES, { round: rnd })[0].n + execTx(TX.FEEDS, { round: rnd })[0].n;
      if (!n) break;
      rounds = rnd;
    }
    lost = execTx(TX.LOST);
    if (obs.length) {
      split = execTx(TX.SPLIT, { obs });
      fresh = split.filter((r) => !r.by.length).map((r) => r.signal);
      if (fresh.length) candidates = execTx(TX.DIAGNOSE, { fresh, n: fresh.length });
    }
  } finally {
    db.rollback();
  }
  const after = queryRows(TX.FINGERPRINT)[0];
  const marksLeft = queryRows("MATCH (b:Bus) WHERE b.lost IS NOT NULL RETURN count(b) AS n")[0].n;
  return {
    failed, rounds, lost, explained: split.filter((r) => r.by.length), fresh, candidates,
    proof: { before, after, unchanged: before.nodes === after.nodes && before.props === after.props, marksLeft },
    ms: Math.round((performance.now() - t0) * 10) / 10,
  };
}

function runSecondFault(failed, alarms) {
  const t0 = performance.now();
  const resolved = resolveAlarms(alarms);
  const obs = [...new Set(resolved.filter((r) => r.match).map((r) => r.match.signal))].sort();
  const flood = queryRows(
    `MATCH (b:Bus)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) WHERE b.name IN $f RETURN DISTINCT s.name AS s`,
    { f: failed }
  ).map((r) => r.s);
  const allOn = [...new Set([...obs, ...flood])].sort();
  const plain = queryRows(QUERIES.DIAGNOSE, { obs: allOn, n: allOn.length, k: 3 });
  const tx = whatIfInTransaction(failed, obs);
  return { failed, resolved, obs, flood: flood.length, plain, plainN: allOn.length, tx,
           ms: Math.round((performance.now() - t0) * 10) / 10 };
}

function queryRows(query, params = null) {
  return execRO(query, params).rows;
}

function buildFallbackBm25(signals) {
  const docs = signals.map((sig) => {
    const tokens = fulltextQuery(sig).split(" ").filter(Boolean);
    const tf = new Map();
    for (const t of tokens) tf.set(t, (tf.get(t) || 0) + 1);
    return { signal: sig, len: tokens.length || 1, tf };
  });
  const df = new Map();
  let totalLen = 0;
  for (const d of docs) {
    totalLen += d.len;
    for (const term of d.tf.keys()) df.set(term, (df.get(term) || 0) + 1);
  }
  const N = docs.length || 1;
  const avgdl = totalLen / N;
  const k1 = 1.2;
  const b = 0.75;
  return (qText, k) => {
    const terms = [...new Set(qText.split(" ").filter(Boolean))];
    if (!terms.length) return [];
    const scored = [];
    for (const d of docs) {
      let score = 0;
      for (const term of terms) {
        const f = d.tf.get(term) || 0;
        if (!f) continue;
        const nq = df.get(term) || 0;
        const idf = Math.log((N - nq + 0.5) / (nq + 0.5) + 1);
        score += idf * ((f * (k1 + 1)) / (f + k1 * (1 - b + (b * d.len) / avgdl)));
      }
      if (score > 0) scored.push({ signal: d.signal, score });
    }
    scored.sort((a, b2) => b2.score - a.score || a.signal.localeCompare(b2.signal));
    return scored.slice(0, k);
  };
}

function lookupSignal(text, k = 5) {
  const q = fulltextQuery(text);
  if (!q) return [];
  if (hasFulltext) {
    return queryRows(QUERIES.LOOKUP, { q, k });
  }
  return fallbackSignals(q, k);
}

function lookupWithPages(text, k = 8) {
  const hits = lookupSignal(text, k);
  if (!hits.length) return [];
  const sigs = hits.map((h) => h.signal);
  const pageMap = new Map(
    queryRows(QUERIES.SIGNAL_PAGES, { sigs }).map((r) => [r.name, r.page])
  );
  return hits.map((h) => ({ ...h, page: pageMap.get(h.signal) || null }));
}

function resolveAlarms(alarms) {
  return alarms.map((typed) => {
    const hits = lookupSignal(typed, 2);
    return {
      typed,
      match: hits[0] || null,
      next: hits[1] || null,
    };
  });
}

function busDetailsMap(names) {
  if (!names.length) return new Map();
  const rows = queryRows(
    `UNWIND $names AS name
     MATCH (b:Bus {name: name})
     OPTIONAL MATCH (b)-[ri:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
     WITH b, count(DISTINCT s) AS predicts, min(ri.page_label) AS p1
     OPTIONAL MATCH (b)-[rp:POWERS]->(e:Equipment)
     WITH b, predicts, p1, count(DISTINCT e) AS powers, min(rp.page_label) AS p2
     OPTIONAL MATCH (b)-[rf:FEEDS|SUPPLIES]->(:Bus)
     WITH b, predicts, p1, powers, p2, min(rf.page_label) AS p3
     RETURN b.name AS name, b.ssr AS ssr, b.first_page AS first_page,
            predicts, powers, coalesce(p1, p2, p3) AS page`,
    { names }
  );
  return new Map(rows.map((r) => [r.name, r]));
}

function buildDiagnosisGraph(focusBus, rivals, obs, explainedByUpstream, impactFeeds) {
  if (!focusBus) return { nodes: [], edges: [] };
  const cands = [focusBus, ...rivals.filter((r) => r !== focusBus)];
  const nodeMap = new Map();
  const edgeMap = new Map();

  const addNode = (id, kind, label, meta = {}) => {
    const prev = nodeMap.get(id);
    if (!prev || (prev.kind === "bus_cand" && kind === "bus_up")) {
      nodeMap.set(id, { ...(prev || {}), id, kind, label, ...meta });
    }
  };
  const addEdge = (source, target, type, meta = {}) => {
    const id = `${source}__${type}__${target}`;
    if (!edgeMap.has(id)) {
      edgeMap.set(id, { id, source, target, type, ...meta });
    }
  };

  // Fetch metadata for all bus nodes we'll display
  const upRows = queryRows(
    `MATCH (u:Bus)-[r:SUPPLIES]->(b:Bus {name: $top})
     RETURN u.name AS up, r.basis AS basis, r.page_label AS page
     ORDER BY u.name LIMIT 6`,
    { top: focusBus }
  );
  const allBusNames = new Set([
    ...cands,
    ...upRows.map((r) => r.up),
    ...impactFeeds.slice(0, 6).map((f) => f.target),
  ]);
  for (const u of explainedByUpstream.slice(0, 1)) {
    for (const nm of u.chain || []) allBusNames.add(nm);
  }
  const bMeta = busDetailsMap([...allBusNames]);

  for (const cname of cands) {
    const bm = bMeta.get(cname) || {};
    addNode(`bus:${cname}`, cname === focusBus ? "bus_top" : "bus_cand", cname, {
      rank: cands.indexOf(cname) + 1,
      ssr: bm.ssr ? `SSR-${bm.ssr}` : null,
      page: bm.page || null,
      predicts: bm.predicts || 0,
      powers: bm.powers || 0,
    });
  }

  // 1. Observed signals + INDICATES edges
  const indRows = queryRows(
    `UNWIND $cands AS cname
     MATCH (b:Bus {name: cname})-[r:INDICATES]->(i:Indication)-[:OF_SIGNAL]->(s:Signal)
     WHERE s.name IN $obs
     RETURN b.name AS bus, i.text AS ind, s.name AS sig, r.page_label AS page`,
    { cands, obs }
  );
  const sigPages = new Map();
  const sigBuses = new Map();
  for (const r of indRows) {
    if (!sigPages.has(r.sig) && r.page) sigPages.set(r.sig, r.page);
    if (!sigBuses.has(r.sig)) sigBuses.set(r.sig, new Set());
    sigBuses.get(r.sig).add(r.bus);
  }
  for (const r of indRows) {
    const sid = `sig:${r.sig}`;
    addNode(sid, "signal", r.sig, {
      page: sigPages.get(r.sig) || null,
      predicted_by: [...(sigBuses.get(r.sig) || [])],
    });
    addEdge(`bus:${r.bus}`, sid, "INDICATES", {
      page: r.page,
      indication: r.ind,
      highlight: r.bus === focusBus,
    });
  }

  // 2. Direct upstream suppliers of focused bus + explaining-away chains
  for (const r of upRows) {
    const uid = `bus:${r.up}`;
    const bm = bMeta.get(r.up) || {};
    addNode(uid, "bus_up", r.up, {
      ssr: bm.ssr ? `SSR-${bm.ssr}` : null,
      page: bm.page || r.page,
      predicts: bm.predicts || 0,
      powers: bm.powers || 0,
    });
    addEdge(uid, `bus:${focusBus}`, "SUPPLIES", { page: r.page, basis: r.basis, highlight: true });
  }
  for (const u of explainedByUpstream.slice(0, 1)) {
    if (u.chain && u.chain.length >= 2) {
      for (let i = 0; i < u.chain.length - 1; i++) {
        const a = u.chain[i];
        const b = u.chain[i + 1];
        const bma = bMeta.get(a) || {};
        const bmb = bMeta.get(b) || {};
        addNode(`bus:${a}`, i === 0 ? "bus_up" : "bus_cand", a, {
          ssr: bma.ssr ? `SSR-${bma.ssr}` : null,
          page: bma.page || null,
          predicts: bma.predicts || 0,
          powers: bma.powers || 0,
        });
        addNode(`bus:${b}`, b === focusBus ? "bus_top" : "bus_cand", b, {
          ssr: bmb.ssr ? `SSR-${bmb.ssr}` : null,
          page: bmb.page || null,
          predicts: bmb.predicts || 0,
          powers: bmb.powers || 0,
        });
        addEdge(`bus:${a}`, `bus:${b}`, "SUPPLIES", {
          page: (u.pages && u.pages[i]) || u.page,
          highlight: true,
        });
      }
    }
  }

  // 3. Redundant FEEDS targets from focused bus
  for (const f of impactFeeds.slice(0, 6)) {
    const fid = `bus:${f.target}`;
    const bm = bMeta.get(f.target) || {};
    addNode(fid, "bus_fed", f.target, {
      ssr: bm.ssr ? `SSR-${bm.ssr}` : null,
      page: bm.page || f.page,
      other_supplies: f.other_supplies,
      predicts: bm.predicts || 0,
      powers: bm.powers || 0,
    });
    addEdge(`bus:${focusBus}`, fid, "FEEDS", { page: f.page });
  }

  // 4. Sample lost equipment powered by focused bus (kept bounded for visual clarity)
  const eqRows = queryRows(
    `MATCH (b:Bus {name: $top})-[r:POWERS]->(e:Equipment)
     RETURN e.name AS name, coalesce(r.panel, '') AS panel, r.page_label AS page
     ORDER BY panel, page, name LIMIT 10`,
    { top: focusBus }
  );
  for (const r of eqRows) {
    const eid = `eq:${r.name}`;
    addNode(eid, "equipment", r.name, { panel: r.panel, page: r.page });
    addEdge(`bus:${focusBus}`, eid, "POWERS", { page: r.page, panel: r.panel });
  }

  return { nodes: [...nodeMap.values()], edges: [...edgeMap.values()] };
}

function runDiagnose(alarms, k = 5, focusBus = null) {
  const tStart = performance.now();
  const steps = {};
  const timed = (name, fn) => {
    const t = performance.now();
    const res = fn();
    steps[name] = Math.round((performance.now() - t) * 100) / 100;
    return res;
  };

  const resolved = timed("lookup", () => resolveAlarms(alarms));
  const obs = [...new Set(resolved.filter((a) => a.match).map((a) => a.match.signal))].sort();

  const allRanked = obs.length
    ? timed("diagnose", () =>
        queryRows(QUERIES.DIAGNOSE, { obs, n: obs.length * 1.0, k: 200 }).map((r) => ({
          ...r,
          score: Math.round(r.score * 1000) / 1000,
        }))
      )
    : [];
  const ranked = allRanked.slice(0, k);
  const topCandidate = ranked.length ? ranked[0].bus : null;
  const focusEntry = (focusBus && allRanked.find((r) => r.bus === focusBus)) || ranked[0] || null;
  const focus = focusEntry ? focusEntry.bus : null;

  const top3 = ranked.slice(0, 3).map((r) => r.bus);
  const cands = focus && !top3.includes(focus) ? [focus, ...top3.slice(0, 2)] : top3;

  const explain = focus ? timed("explain", () => queryRows(QUERIES.EXPLAIN, { bus: focus, obs })) : [];

  let check_next = [];
  if (cands.length > 1) {
    check_next = timed("differential", () => {
      const byBus = new Map();
      for (const r of queryRows(QUERIES.DIFFERENTIAL, { cands, obs, per: 4 })) {
        byBus.set(r.bus, r.checks);
      }
      return cands.map((c) => ({ bus: c, checks: byBus.get(c) || [] }));
    });
  }

  const impact = focus
    ? timed("impact", () => ({
        equipment: queryRows(QUERIES.IMPACT_EQUIPMENT, { bus: focus }),
        feeds: queryRows(QUERIES.IMPACT_FEEDS, { bus: focus }),
      }))
    : { equipment: [], feeds: [] };

  const upstream = focus ? timed("upstream", () => queryRows(QUERIES.UPSTREAM, { bus: focus })) : [];

  const hits = new Map(allRanked.map((r) => [r.bus, r]));
  const ups = new Map();
  for (const u of upstream) {
    if (!ups.has(u.chain[0])) ups.set(u.chain[0], u);
  }
  const explained_by_upstream = [];
  if (focus && hits.has(focus)) {
    const focusHit = hits.get(focus).hit;
    for (const [uName, uInfo] of ups.entries()) {
      const h = hits.get(uName);
      if (h && h.hit > focusHit) {
        explained_by_upstream.push({
          ...h,
          page: uInfo.pages[0],
          pages: uInfo.pages,
          chain: uInfo.chain,
        });
      }
    }
    explained_by_upstream.sort((a, b) => b.hit - a.hit || b.score - a.score || a.bus.localeCompare(b.bus));
  }

  const graph = buildDiagnosisGraph(focus, cands, obs, explained_by_upstream, impact.feeds);
  steps.total = Math.round((performance.now() - tStart) * 10) / 10;

  return {
    alarms: resolved,
    observed_signals: obs,
    candidates: ranked,
    focus: focusEntry,
    top_bus: topCandidate,
    explain,
    check_next,
    impact,
    upstream,
    explained_by_upstream,
    graph,
    timings_ms: steps,
    search_mode: hasFulltext ? "relate-fts" : "bm25-fallback",
  };
}

function runWhatIfSingle(failed) {
  const unknown = failed.filter((f) => !queryRows("MATCH (b:Bus {name: $n}) RETURN 1 AS ok", { n: f }).length);
  if (unknown.length) {
    throw new Error(`Unknown bus: ${unknown.join(", ")}`);
  }
  const lost = new Map();
  for (const f of failed) {
    lost.set(f, { via: null, basis: "failed", page: null, round: 0 });
  }
  for (let rnd = 1; rnd <= 10; rnd++) {
    const names = [...lost.keys()].sort();
    const fresh = [
      ...queryRows(QUERIES.WHATIF_SUPPLIES, { lost: names }),
      ...queryRows(QUERIES.WHATIF_FEEDS, { lost: names }),
    ].filter((r) => !lost.has(r.bus));
    if (!fresh.length) break;
    for (const r of fresh) {
      if (!lost.has(r.bus)) {
        lost.set(r.bus, { via: r.via, basis: r.basis, page: r.page, round: rnd });
      }
    }
  }
  const names = [...lost.keys()].sort();
  const totals = queryRows(QUERIES.WHATIF_TOTALS, { lost: names })[0] || { equipment: 0, signals: 0 };
  const partial = queryRows(QUERIES.WHATIF_PARTIAL, { lost: names });
  const lostObj = {};
  for (const [k, v] of lost.entries()) lostObj[k] = v;
  return { failed, lost: lostObj, partial, ...totals };
}

function runWhatIf(failed) {
  const t0 = performance.now();
  const clean = [...new Set(failed.map((s) => s.trim()).filter(Boolean))];
  if (!clean.length) throw new Error("Select at least one bus.");
  const both = runWhatIfSingle(clean);
  if (clean.length > 1) {
    const alone = new Set();
    for (const f of clean) {
      const single = runWhatIfSingle([f]);
      for (const b of Object.keys(single.lost)) alone.add(b);
    }
    const only_together = {};
    for (const [b, why] of Object.entries(both.lost)) {
      if (!alone.has(b)) only_together[b] = why;
    }
    const onlyKeys = Object.keys(only_together).sort();
    const extra = onlyKeys.length
      ? queryRows(
          "MATCH (b:Bus)-[:POWERS]->(e:Equipment) WHERE b.name IN $only RETURN count(DISTINCT e) AS equipment",
          { only: onlyKeys }
        )[0].equipment
      : 0;
    both.only_together = only_together;
    both.only_together_equipment = extra;
  }
  both.equipment_rows = queryRows(QUERIES.WHATIF_EQUIP_LIST, { lost: Object.keys(both.lost).sort() });
  both.chains = Object.entries(both.lost)
    .filter(([, why]) => why.round >= 2 && why.basis !== "all supplies lost")
    .flatMap(([bus]) => queryRows(TX.SHORTEST, { bus, failed: clean }))
    .sort((a, b) => b.chain.length - a.chain.length || a.chain.join().localeCompare(b.chain.join()));
  const tx = whatIfInTransaction(clean);
  both.tx = { ...tx, sameLost: tx.lost.length === Object.keys(both.lost).length &&
                     tx.lost.every((r) => r.bus in both.lost) };
  both.ms = Math.round((performance.now() - t0) * 10) / 10;
  return both;
}

async function initEngine(dataUrl) {
  const t0 = performance.now();
  const { default: init, RelateDb } = await import(WASM_URL);
  await init();
  const res = await fetch(dataUrl);
  if (!res.ok) throw new Error(`Failed to fetch graph (${res.status})`);
  const script = await new Response(res.body.pipeThrough(new DecompressionStream("gzip"))).text();
  db = new RelateDb();
  const envelopes = db.executeScript(script, null);
  for (const raw of envelopes) {
    const env = JSON.parse(raw);
    if (env.error) throw new Error(`Graph load failed: ${env.error}`);
  }

  try {
    const test = execRO(QUERIES.LOOKUP, { q: "hyd qty 2", k: 2 });
    hasFulltext = test.rows.length > 0;
  } catch {
    hasFulltext = false;
  }
  if (!hasFulltext) {
    const sigs = queryRows("MATCH (s:Signal) RETURN s.name AS name ORDER BY name").map((r) => r.name);
    fallbackSignals = buildFallbackBm25(sigs);
  }

  const labelCounts = Object.fromEntries(
    queryRows("MATCH (n) RETURN labels(n)[0] AS l, count(*) AS c").map((r) => [r.l, r.c])
  );
  const relCounts = Object.fromEntries(
    queryRows("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c").map((r) => [r.t, r.c])
  );
  const ssrTables = queryRows("MATCH (b:Bus) WHERE b.has_ssr RETURN count(b) AS c")[0].c;
  const nodeCount = Object.values(labelCounts).reduce((a, b) => a + b, 0);
  const relCount = Object.values(relCounts).reduce((a, b) => a + b, 0);
  const loadMs = Math.round(performance.now() - t0);

  return {
    wasmVersion: "1.6.0",
    nodes: nodeCount,
    relationships: relCount,
    ssrTables,
    labelCounts,
    relCounts,
    loadMs,
    hasFulltext,
  };
}

self.onmessage = async ({ data: msg }) => {
  const reply = (payload) => self.postMessage({ id: msg.id, ...payload });
  try {
    if (msg.type === "init") {
      return reply({ ok: true, result: await initEngine(msg.dataUrl) });
    }
    if (!db) throw new Error("Relate WASM is still initializing.");
    if (msg.type === "lookup") {
      return reply({ ok: true, result: lookupWithPages(msg.q || "", msg.k || 8) });
    }
    if (msg.type === "diagnose") {
      return reply({ ok: true, result: runDiagnose(msg.alarms || [], msg.k || 5, msg.focusBus || null) });
    }
    if (msg.type === "whatif") {
      return reply({ ok: true, result: runWhatIf(msg.failed || []) });
    }
    if (msg.type === "secondfault") {
      return reply({ ok: true, result: runSecondFault(msg.failed || [], msg.alarms || []) });
    }
    if (msg.type === "cypher") {
      const queryType = classify(msg.query, msg.params || null);
      if (queryType !== "r") {
        const what = { w: "writes", rw: "reads and writes", s: "changes the schema" }[queryType] || queryType;
        throw new Error(`Refused before running: Relate classifies this statement as '${queryType}' (${what}). ` +
                        "This console only runs reads.");
      }
      const r = execRO(msg.query, msg.params || null);
      return reply({ ok: true, result: { columns: r.columns, rows: r.rows, queryType,
                                         ms: Math.round(r.ms * 100) / 100 } });
    }
    throw new Error(`Unknown worker message: ${msg.type}`);
  } catch (err) {
    reply({ ok: false, error: String(err?.message || err), ms: err?.ms });
  }
};
