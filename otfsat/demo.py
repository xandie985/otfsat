"""`otfsat demo`: an alarm flood -> root-cause bus -> what to check next -> what's lost, on the committed store.

Runs offline on data/graphs/fdir-master.rl (read-only, single file, in the repository). No PDF, no network.
Every fact printed carries the book page it comes from ("p. 7–255").
"""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .copilot import Copilot

MASTER = Path(__file__).resolve().parent.parent / "data" / "graphs" / "fdir-master.rl"

# Alarm sets as an operator would type them: lower case, abbreviated, no units. Each was chosen from one bus
# table's indications and is checked by tests/test_demo.py; the scenario never tells the copilot the answer.
SCENARIOS: dict[str, dict[str, Any]] = {
    "sts-93": {
        "title": "Real flight: STS-93, 23 July 1999, short on AC bus 1 phase A 5 s after liftoff",
        "alarms": ["AC1 phase A volts", "C/W H2O LOOP"],  # only what the report states
        "expect": "AC1 A",
        "source": "STS-93 Space Shuttle Mission Report, NSTS-37425 (Sept 1999), flight problem STS-93-V-01, "
                  "pp. 15, 20-21: AC1 phase A fell from 114 to 21.5 Vac; momentary H2O loop light on C/W panel F7; "
                  "fuel cell 1 pH sensor self-test (high pH).",
        "note": "A 0.44 s transient, not a sustained loss: the bus recovered, so most of the table never showed. "
                "The phase-A voltage already names the bus; the graph's part is tying the other effects to it with "
                "pages: the H2O loop light, loop 2 (report: loop 2 signal conditioner), and the FC1 pH sensor "
                "listed under AC1 A (p. 7–249). SSME controller losses aren't in this book (ascent procedures).",
    },
    "ac2": {
        "title": "Cooling, hydraulic and fuel-cell alarms at once",
        "alarms": ["freon flow loop 2", "hyd qty 2", "fc2 cool pump dp", "imu fan dp", "air temp av bay 3"],
        "expect": "AC2",
    },
    "mnb-da2": {
        "title": "Cabin pressure and life-support readings drop out (the hard case)",
        "alarms": ["cab dP/dT", "ppo2 snsr b,c", "o2/n2 flow sys 2", "h2o pump out press", "freon flow loop 2"],
        "expect": "MNB DA2",
    },
    "one-alarm": {
        "title": "A single alarm: which bus, and what should the crew check next?",
        "alarms": ["pl bay doors"],
        "expect": None,
    },
}


def run(alarms: list[str], master: Path = MASTER, k: int = 5) -> dict[str, Any]:
    t0 = time.perf_counter()
    with Copilot(master) as c:
        steps: dict[str, float] = {}

        def timed(name, fn, *a, **kw):
            t = time.perf_counter()
            out = fn(*a, **kw)
            steps[name] = round((time.perf_counter() - t) * 1000, 2)
            return out

        resolved = timed("lookup", c.resolve, alarms)
        obs = sorted({r["match"]["signal"] for r in resolved if r["match"]})
        allranked = timed("diagnose", c.diagnose, obs, k=200)
        ranked = allranked[:k]
        top = ranked[0]["bus"] if ranked else None
        cands = [r["bus"] for r in ranked[:3]]
        out = {
            "alarms": resolved, "observed_signals": obs, "candidates": ranked,
            "explain": timed("explain", c.explain, top, obs) if top else [],
            "check_next": timed("differential", c.differential, cands, obs) if len(cands) > 1 else [],
            "impact": timed("impact", c.impact, top) if top else {"equipment": [], "feeds": []},
            "upstream": timed("upstream", c.upstream, top) if top else [],
        }
        # Explaining away: a stated supplier of the top candidate that covers more alarms explains them with one
        # fault. Shown, not re-ranked: promoting it costs top-1 accuracy when unrelated alarms are mixed in
        # (0.927 -> 0.868 over the 3,780-case sweep, docs/findings.md).
        hits = {r["bus"]: r for r in allranked}
        ups = {u["chain"][0]: u for u in out["upstream"]}
        out["explained_by_upstream"] = sorted(
            ({**hits[u], "page": ups[u]["pages"][0], "chain": ups[u]["chain"]} for u in ups
             if u in hits and top and hits[u]["hit"] > hits[top]["hit"]),
            key=lambda r: (-r["hit"], -r["score"], r["bus"]))
    out["timings_ms"] = steps | {"total": round((time.perf_counter() - t0) * 1000, 1)}
    return out


def _p(page: str | None) -> str:
    return f"p. {page}" if page else ""


def render(r: dict[str, Any], title: str = "") -> str:
    L: list[str] = []
    if title:
        L += [title, "=" * len(title)]
    L.append("\n1. What the operator typed -> signals in the procedures (full-text index, BM25)")
    for a in r["alarms"]:
        m = a["match"]
        L.append(f"   {a['typed']!r:28} -> {m['signal'] if m else '(no match)'}"
                 + (f"   (next: {a['next']['signal']})" if a["next"] else ""))

    L.append("\n2. Bus losses that explain them (F1: alarms covered vs. alarms the table lists)")
    for i, c in enumerate(r["candidates"], 1):
        L.append(f"   {i}. {c['bus']:14} SSR-{c['ssr']:5} covers {c['hit']}/{len(r['observed_signals'])} alarms, "
                 f"lists {c['total']:3}   score {c['score']:.3f}")
    for u in r.get("explained_by_upstream", [])[:1]:
        top0 = r["candidates"][0]
        L.append(f"   But {top0['bus']} loses power whenever {u['bus']} is lost ({' -> '.join(u['chain'])}, "
                 f"{_p(u['page'])}), and {u['bus']} covers {u['hit']}/{len(r['observed_signals'])}: if every alarm "
                 f"is real, one {u['bus']} loss explains them all.")
    cs = r["candidates"]
    if len(cs) > 1 and cs[0]["hit"] > cs[1]["hit"] and cs[0]["score"] - cs[1]["score"] < 0.02:
        L.append(f"   (close scores, but {cs[0]['bus']} covers {cs[0]['hit']} alarms and {cs[1]['bus']} {cs[1]['hit']}: "
                 f"F1 also charges a table for the {cs[0]['total']} indications it lists. Step 4 settles it.)")
    if not r["candidates"]:
        L.append("   no bus loss lists these alarms")
        return "\n".join(L)
    top = r["candidates"][0]["bus"]

    seen = [e for e in r["explain"] if e["seen"]]
    expected = [e for e in r["explain"] if not e["seen"] and e["rel"] == "INDICATES"]
    cond = [e for e in r["explain"] if not e["seen"] and e["rel"] == "INDICATES_IF"]
    L.append(f"\n3. Why {top}: the book's words for each alarm")
    for e in seen:
        L.append(f"   seen      {e['text'][:60]:60} {_p(e['page'])}")
    L.append(f"   also predicted, not yet reported: {len(expected)} indication{'s' * (len(expected) != 1)}"
             f" (+{len(cond)} conditional)" + (", e.g." if expected else ""))
    for e in expected[:3]:
        L.append(f"   expect    {e['text'][:60]:60} {_p(e['page'])}")
    ups = [u for u in r.get("upstream", []) if len(u["chain"]) == 2][:6]
    if ups:
        L.append(f"   {top} also goes down if one of these is lost (book's 'Includes' / 'Bus pwr'):")
        L.append("      " + ", ".join(f"{u['chain'][0]} ({_p(u['pages'][0])})" for u in ups))

    if r["check_next"]:
        L.append("\n4. What to check next: indications only one candidate predicts (seeing one confirms it)")
        for d in r["check_next"]:
            L.append(f"   {d['bus']}:" + ("" if d["checks"] else " nothing the others don't also predict"))
            for ch in d["checks"]:
                L.append(f"      {ch['signal'][:56]:56} {', '.join(_p(p) for p in ch['pages'])}")

    imp = r["impact"]
    L.append(f"\n5. If it is {top}: {len(imp['equipment'])} equipment items lost")
    by_panel = Counter(e["panel"] for e in imp["equipment"] if e["panel"])
    if by_panel:
        L.append("   on panels: " + ", ".join(f"{p} ({n})" for p, n in by_panel.most_common(6)))
    for e in imp["equipment"][:4]:
        L.append(f"   lost      {e['equipment'][:60]:60} {_p(e['page'])}")
    for f in imp["feeds"]:
        rest = ", ".join(f["other_supplies"]) or "none listed"
        L.append(f"   {f['target']:10} loses this supply; still fed by: {rest}  {_p(f['page'])}")

    t = r["timings_ms"]
    L.append("\n" + "   Relate, read-only single file: " + ", ".join(f"{k} {v} ms" for k, v in t.items()))
    return "\n".join(L)


def render_whatif(r: dict[str, Any]) -> str:
    L = [f"What if {' + '.join(r['failed'])} fail?", "=" * 40]
    by_round: dict[int, list] = {}
    for bus, why in r["lost"].items():
        by_round.setdefault(why["round"], []).append((bus, why))
    for rnd in sorted(by_round):
        if rnd == 0:
            continue
        L.append(f"\nround {rnd}:")
        for bus, why in sorted(by_round[rnd]):
            via = ", ".join(why["via"]) if isinstance(why["via"], list) else why["via"]
            L.append(f"   {bus:12} lost: {why['basis']:22} via {via}  {_p(why['page'])}")
    L.append(f"\n{len(r['lost'])} buses down, {r['equipment']} equipment items lost, {r['signals']} crew signals expected")
    if "only_together" in r and len(r["failed"]) > 1:
        only = r["only_together"]
        L.append(f"\nOnly in combination (no single failure does this): {len(only)} buses, "
                 f"{r['only_together_equipment']} equipment items")
        for bus, why in sorted(only.items()):
            L.append(f"   {bus:12} every supply lost: {', '.join(why['via'])}")
    if r.get("chains"):
        L.append("\nLongest stated chains (SHORTEST path from a failed bus, over SUPPLIES):")
        seen: set[str] = set()
        for ch in r["chains"]:
            if ch["chain"][-1] in seen or len(seen) >= 4:
                continue
            seen.add(ch["chain"][-1])
            L.append(f"   {' -> '.join(ch['chain'])}   pp. {', '.join(ch['pages'])}")
    if r["partial"]:
        L.append("\nStill powered, with fewer supplies:")
        for p in r["partial"][:8]:
            L.append(f"   {p['bus']:12} lost {', '.join(p['gone'])}; still fed by {', '.join(p['left'])}")
    if r.get("tx"):
        t = r["tx"]["proof"]
        same = "same" if r["tx"]["same_lost"] else "DIFFERENT"
        L.append(f"\nCross-checked with writes in a transaction on a task copy ({r['tx']['ms']} ms): {same} "
                 f"{len(r['tx']['lost'])} buses lost; rolled back, file hash unchanged ({t['copy_sha_after'][:12]}), "
                 f"{t['lost_marks_after_rollback']} marks left, master verified.")
    L.append("\nSUPPLIES links are only those the book states (title 'Includes ...', '<bus> Bus pwr' items).")
    return "\n".join(L)


def render_second_fault(r: dict[str, Any]) -> str:
    known = " + ".join(r["failed"])
    L = [f"Known failure: {known}. Which bus explains the new alarms?", "=" * 60,
         "1. Typed alarms -> signals (full-text index)"]
    for x in r["resolved"]:
        m = x["match"]
        L.append(f"   {x['typed']!r:30} -> {m['signal'] if m else 'no match'}")
    L.append(f"\n2. Without the failure in the graph (its {r['flood']} unconditional alarms + the new ones):")
    for i, c in enumerate(r["plain"][:3], 1):
        L.append(f"   {i}. {c['bus']:14} covers {c['hit']}/{r['plain_n']}   score {c['score']:.3f}")
    L.append(f"   -> {r['plain'][0]['bus']}: the failure already known." if r["plain"] and r["plain"][0]["bus"] in
             r["lost_names"] else "")
    tx = r["tx"]
    L.append(f"\n3. Inside a transaction: {known} marked lost and propagated ({len(tx['lost'])} buses down, "
             f"{tx['rounds']} rounds)")
    for e in tx["explained"]:
        L.append(f"   explained   {e['signal']:32} by {', '.join(e['by'][:3])}")
    for f in tx["fresh"]:
        L.append(f"   new         {f}")
    L.append("\n4. Diagnosis of the new alarms, buses still up only:")
    for i, c in enumerate(tx["candidates"][:5], 1):
        L.append(f"   {i}. {c['bus']:14} SSR-{c['ssr'] or '?':<5} covers {c['hit']}/{len(tx['fresh'])}, "
                 f"lists {c['total']:3}   score {c['score']:.3f}")
    p = tx["proof"]
    L.append(f"\n5. Rolled back ({tx['ms']} ms): file hash {p['copy_sha_before'][:12]} -> {p['copy_sha_after'][:12]} "
             f"({'unchanged' if p['unchanged'] else 'CHANGED'}), {p['lost_marks_after_rollback']} 'lost' marks left; "
             f"master checksum verified.")
    return "\n".join(x for x in L if x is not None)


def second_fault(failed: list[str], alarms: list[str], master: Path = MASTER) -> dict[str, Any]:
    """A failure already known + new alarms -> diagnosis against the degraded state (sandbox.whatif_rollback),
    next to the plain diagnosis of everything that's on (the failure's own alarms plus the new ones)."""
    from .sandbox import whatif_rollback

    with Copilot(master) as c:
        resolved = c.resolve(alarms)
        obs = sorted({x["match"]["signal"] for x in resolved if x["match"]})
        flood = [x["s"] for x in c.q("""MATCH (b:Bus)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
                                        WHERE b.name IN $f RETURN DISTINCT s.name AS s""", f=failed)]
        allon = sorted(set(obs) | set(flood))
        plain = c.diagnose(allon)
        lost = set(c.whatif(failed)["lost"])
    tx = whatif_rollback(master, failed, obs)
    return {"failed": failed, "resolved": resolved, "observed_signals": obs, "flood": len(flood),
            "plain": plain, "plain_n": len(allon), "lost_names": sorted(lost), "tx": tx}


def html(alarms_result: dict[str, Any], path: Path, master: Path = MASTER) -> Path:
    """The diagnosis as an interactive graph page (relate.viz -> neo4j-viz): observed signals, the indications
    each top candidate's table words them as, the candidates, and what the top one powers and feeds."""
    from relate.viz import to_visualization_graph

    cands = [c["bus"] for c in alarms_result["candidates"][:3]]
    obs = alarms_result["observed_signals"]
    with Copilot(master) as c:
        res = c.db.execute("""
            UNWIND $cands AS name
            MATCH (b:Bus {name: name})
            OPTIONAL MATCH seen = (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) WHERE s.name IN $obs
            WITH b, collect(seen) AS seen
            OPTIONAL MATCH feeds = (b)-[:FEEDS]->(:Bus) WHERE b.name = $top
            WITH b, seen, collect(feeds) AS feeds
            OPTIONAL MATCH lost = (b)-[:POWERS]->(:Equipment) WHERE b.name = $top
            WITH b, seen, feeds, collect(lost)[..$max_lost] AS lost
            RETURN b, seen, feeds, lost""", {"cands": cands, "obs": obs, "top": cands[0], "max_lost": 15})
        vg = to_visualization_graph(res, node_caption={"Indication": "text", "Equipment": "name"})
    page = vg.render(height="760px", fit=True).data
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page)
    return path


def main(scenario: str | None, alarms: list[str] | None, as_json: bool, html_path: str | None,
         master: Path = MASTER, fail: list[str] | None = None) -> int:
    if not master.exists():
        raise SystemExit(f"store not found: {master}")
    if fail and alarms:
        try:
            r = second_fault(fail, alarms, master)
        except ValueError as e:
            raise SystemExit(str(e))
        print(json.dumps(r, indent=2, ensure_ascii=False) if as_json else render_second_fault(r))
        return 0
    if fail:
        from .sandbox import whatif_rollback

        with Copilot(master) as c:
            try:
                r = c.combination(fail) if len(fail) > 1 else c.whatif(fail)
            except ValueError as e:
                raise SystemExit(str(e))
        tx = whatif_rollback(master, fail)
        r["tx"] = {**tx, "same_lost": {x["bus"] for x in tx["lost"]} == set(r["lost"])}
        print(json.dumps(r, indent=2, ensure_ascii=False) if as_json else render_whatif(r))
        return 0
    if alarms:
        todo = [("custom", {"title": "Your alarms", "alarms": alarms})]
    elif scenario:
        todo = [(scenario, SCENARIOS[scenario])]
    else:
        todo = list(SCENARIOS.items())
    results = {}
    for name, s in todo:
        r = run(s["alarms"], master)
        results[name] = r
        if not as_json:
            out = render(r, f"[{name}] {s['title']}")
            if s.get("source"):
                head, _, rest = out.partition("\n\n")
                out = f"{head}\nSource: {s['source']}\nNote:   {s['note']}\n\n{rest}"
            print(out, end="\n\n")
        if html_path:
            p = Path(html_path)
            p = p if len(todo) == 1 else p.with_name(f"{p.stem}-{name}{p.suffix or '.html'}")
            print(f"graph page: {html(r, p, master)}")
    if as_json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0
