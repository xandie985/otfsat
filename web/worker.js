// Module Web Worker: loads @relate/relate-wasm@1.6.0 and the exported Shuttle FDIR graph,
// running all diagnosis, two-failure cascade, and read-only Cypher queries in-browser.

const WASM_URL = "https://cdn.jsdelivr.net/npm/@relate/relate-wasm@1.6.0/relate.js";

const QUERIES = {
  LOOKUP: `
    MATCH (s:Signal)
    SEARCH s IN (FULLTEXT INDEX signal_fts FOR $q LIMIT $k) SCORE AS score
    RETURN s.name AS signal, score
    ORDER BY score DESC, signal`,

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
    MATCH (t:Bus)<-[:FEEDS]-(x:Bus)
    WHERE NOT t.name IN $lost
    WITH t, collect(x.name) AS supplies
    WITH t, [s IN supplies WHERE s IN $lost] AS gone, [s IN supplies WHERE NOT s IN $lost] AS left
    WHERE size(gone) > 0
    RETURN t.name AS bus, gone, left ORDER BY bus`,

  WHATIF_TOTALS: `
    MATCH (b:Bus) WHERE b.name IN $lost
    OPTIONAL MATCH (b)-[:POWERS]->(e:Equipment)
    WITH collect(DISTINCT e) AS eq
    UNWIND $lost AS n
    OPTIONAL MATCH (:Bus {name: n})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
    RETURN size(eq) AS equipment, count(DISTINCT s) AS signals`,
};

let db = null;
let hasFulltext = false;
let fallbackSignals = null; // built only if WASM SEARCH is unavailable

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

function buildDiagnosisGraph(cands, obs, explainedByUpstream, impactFeeds) {
  if (!cands.length) return { nodes: [], edges: [] };
  const top = cands[0];
  const nodeMap = new Map();
  const edgeMap = new Map();

  const addNode = (id, kind, label, meta = {}) => {
    if (!nodeMap.has(id)) {
      nodeMap.set(id, { id, kind, label, ...meta });
    }
  };
  const addEdge = (source, target, type, meta = {}) => {
    const id = `${source}__${type}__${target}`;
    if (!edgeMap.has(id)) {
      edgeMap.set(id, { id, source, target, type, ...meta });
    }
  };

  // 1. Candidate buses + observed signal links
  const indRows = queryRows(
    `UNWIND $cands AS cname
     MATCH (b:Bus {name: cname})-[r:INDICATES]->(i:Indication)-[:OF_SIGNAL]->(s:Signal)
     WHERE s.name IN $obs
     RETURN b.name AS bus, b.ssr AS ssr, i.text AS ind, s.name AS sig, r.page_label AS page`,
    { cands, obs }
  );

  for (const cname of cands) {
    addNode(`bus:${cname}`, cname === top ? "bus_top" : "bus_cand", cname, {
      rank: cands.indexOf(cname) + 1,
    });
  }

  for (const r of indRows) {
    const sid = `sig:${r.sig}`;
    addNode(sid, "signal", r.sig);
    addEdge(`bus:${r.bus}`, sid, "INDICATES", {
      page: r.page,
      indication: r.ind,
      highlight: r.bus === top,
    });
  }

  // 2. Direct upstream suppliers of top bus + explaining-away supplier if distinct
  const upRows = queryRows(
    `MATCH (u:Bus)-[r:SUPPLIES]->(b:Bus {name: $top})
     RETURN u.name AS up, r.basis AS basis, r.page_label AS page
     ORDER BY u.name LIMIT 6`,
    { top }
  );
  for (const r of upRows) {
    const uid = `bus:${r.up}`;
    addNode(uid, "bus_up", r.up);
    addEdge(uid, `bus:${top}`, "SUPPLIES", { page: r.page, basis: r.basis, highlight: true });
  }
  for (const u of explainedByUpstream.slice(0, 1)) {
    if (u.chain && u.chain.length >= 2) {
      for (let i = 0; i < u.chain.length - 1; i++) {
        const a = u.chain[i];
        const b = u.chain[i + 1];
        addNode(`bus:${a}`, i === 0 ? "bus_up" : "bus_cand", a);
        addNode(`bus:${b}`, b === top ? "bus_top" : "bus_cand", b);
        addEdge(`bus:${a}`, `bus:${b}`, "SUPPLIES", {
          page: (u.pages && u.pages[i]) || u.page,
          highlight: true,
        });
      }
    }
  }

  // 3. Redundant FEEDS targets from top bus
  for (const f of impactFeeds.slice(0, 6)) {
    const fid = `bus:${f.target}`;
    addNode(fid, "bus_fed", f.target, { other_supplies: f.other_supplies });
    addEdge(`bus:${top}`, fid, "FEEDS", { page: f.page });
  }

  // 4. Sample lost equipment powered by top bus (kept bounded for visual clarity)
  const eqRows = queryRows(
    `MATCH (b:Bus {name: $top})-[r:POWERS]->(e:Equipment)
     RETURN e.name AS name, coalesce(r.panel, '') AS panel, r.page_label AS page
     ORDER BY panel, page, name LIMIT 10`,
    { top }
  );
  for (const r of eqRows) {
    const eid = `eq:${r.name}`;
    addNode(eid, "equipment", r.name, { panel: r.panel });
    addEdge(`bus:${top}`, eid, "POWERS", { page: r.page, panel: r.panel });
  }

  return { nodes: [...nodeMap.values()], edges: [...edgeMap.values()] };
}

function runDiagnose(alarms, k = 5) {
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
  const top = ranked.length ? ranked[0].bus : null;
  const cands = ranked.slice(0, 3).map((r) => r.bus);

  const explain = top ? timed("explain", () => queryRows(QUERIES.EXPLAIN, { bus: top, obs })) : [];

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

  const impact = top
    ? timed("impact", () => ({
        equipment: queryRows(QUERIES.IMPACT_EQUIPMENT, { bus: top }),
        feeds: queryRows(QUERIES.IMPACT_FEEDS, { bus: top }),
      }))
    : { equipment: [], feeds: [] };

  const upstream = top ? timed("upstream", () => queryRows(QUERIES.UPSTREAM, { bus: top })) : [];

  const hits = new Map(allRanked.map((r) => [r.bus, r]));
  const ups = new Map();
  for (const u of upstream) {
    if (!ups.has(u.chain[0])) ups.set(u.chain[0], u);
  }
  const explained_by_upstream = [];
  if (top && hits.has(top)) {
    const topHit = hits.get(top).hit;
    for (const [uName, uInfo] of ups.entries()) {
      const h = hits.get(uName);
      if (h && h.hit > topHit) {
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

  const graph = buildDiagnosisGraph(cands, obs, explained_by_upstream, impact.feeds);
  steps.total = Math.round((performance.now() - tStart) * 10) / 10;

  return {
    alarms: resolved,
    observed_signals: obs,
    candidates: ranked,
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

  // Probe whether WASM 1.6.0 supports FULLTEXT INDEX + SEARCH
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

  const nodeCount = queryRows("MATCH (n) RETURN count(n) AS n")[0].n;
  const relCount = queryRows("MATCH ()-[r]->() RETURN count(r) AS n")[0].n;
  const loadMs = Math.round(performance.now() - t0);

  return {
    wasmVersion: "1.6.0",
    nodes: nodeCount,
    relationships: relCount,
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
    if (msg.type === "diagnose") {
      return reply({ ok: true, result: runDiagnose(msg.alarms || [], msg.k || 5) });
    }
    if (msg.type === "whatif") {
      return reply({ ok: true, result: runWhatIf(msg.failed || []) });
    }
    if (msg.type === "cypher") {
      const r = execRO(msg.query, msg.params || null);
      return reply({ ok: true, result: { columns: r.columns, rows: r.rows, ms: Math.round(r.ms * 100) / 100 } });
    }
    throw new Error(`Unknown worker message: ${msg.type}`);
  } catch (err) {
    reply({ ok: false, error: String(err?.message || err), ms: err?.ms });
  }
};
