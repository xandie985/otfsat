"""Direction A prototype: from observed alarms to the bus loss that explains them.

The graph comes from the Shuttle Malfunction Procedures' bus-loss tables (loaders/shuttle_mal.py). Each table is a
fault location ("MNA DA1": main bus A lost at distribution assembly 1) with the crew indications it produces.

Question: given some indications seen together, which bus loss explains them best? Two scores, both computed in
Cypher by the engine, over unconditional indications only (INDICATES; the INDICATES_IF ones, "If ...", "During
...", "When ...", depend on the vehicle's state, so they are neither observed nor scored):

- `f1`: 2 * matched / (observed + bus's indications). Rewards explaining everything seen and nothing else.
- `tfidf`: cosine between the observation and the bus's indications, without the observation's norm (the same
  for every bus, so ranking is unchanged), each weighted by log10(buses / buses showing
  it). "MASTER ALARM lt/tone – on" appears in dozens of tables and says little; a rare tb reading says a lot.

FEEDS edges are not followed: the fed buses (ESS2CA, CNTLAB1, ...) have redundant supplies, so losing one main bus
doesn't take them down, and each table already lists what its loss produces.

Evaluation is an inverse problem built from the same tables, so it measures how separable the tables are under
partial, noisy observation, not how well this would do on a real flight: for each bus with at least `min_ind`
unconditional indications, observe a random `frac` of them plus `distractors` indications of other buses, and see
where the true bus ranks. Scores are rounded to 9 digits and ties broken by bus name, in Python, so both engines
rank identically when they compute the same numbers.
"""
from __future__ import annotations

import math
import random
import re
import statistics
import time
from pathlib import Path
from typing import Any

from .bench import Meter, in_child, rss_mb

# Shared by both engines. No label on endpoints the schema already fixes (INDICATES always ends at an Indication):
# Relate checks a label per row, ~0.5 us each (f1 2.8 -> 1.9 ms); Kuzu doesn't care.
SCORES: dict[str, str] = {
    "f1": """
UNWIND $obs AS k
MATCH (i:Indication {key: k})<-[:INDICATES]-(b:Bus)
WITH b, count(i) AS hit
MATCH (b)-[:INDICATES]->(j)
WITH b, hit, count(j) AS total
RETURN b.name AS bus, 2.0 * hit / (1.0 * $n + 1.0 * total) AS score""",
    # COUNT { MATCH ... } rather than an aggregate in an earlier WITH: Kuzu 0.11 rejects sum() over a value
    # derived from count() ("nested aggregation"), and needs the MATCH keyword inside. log10, not log: Kuzu's
    # log is base 10, Relate's is natural.
    "tfidf": """
MATCH (b:Bus)-[:INDICATES]->(j:Indication)
WITH b, j, COUNT { MATCH ()-[:INDICATES]->(j) } AS df
WITH b, j, log10(1.0 * $nbus / df) AS w
WITH b, sum(w * w) AS norm2, sum(CASE WHEN j.key IN $obs THEN w ELSE 0.0 END) AS dot
WHERE dot > 0
RETURN b.name AS bus, dot / sqrt(norm2) AS score""",
}

INDICATIONS = """
MATCH (b:Bus)-[r:INDICATES]->(i:Indication)
RETURN b.name AS bus, i.key AS key ORDER BY bus, key"""


def default_master(backend: str) -> Path:
    from .backends import get
    from .store import GRAPHS

    return GRAPHS / f"fdir-master{get(backend).suffix}"


def params(score: str, obs: list[str], nbus: int) -> dict[str, Any]:
    """Only the parameters the query uses: Kuzu rejects unknown ones."""
    p = {"obs": obs, "n": len(obs), "nbus": nbus}
    return {k: v for k, v in p.items() if re.search(rf"\${k}\b", SCORES[score])}


def rank(rows: list[list[Any]]) -> list[tuple[str, float]]:
    return sorted(((b, round(float(s), 9)) for b, s in rows), key=lambda r: (-r[1], r[0]))


# ---------------------------------------------------------------- phases (run in child processes)

def phase_build(backend: str, pdf: str, out: str, force: bool = False) -> dict[str, Any]:
    """Parse the bus-loss tables and build an immutable master, as bench.phase_build does for SATCAT."""
    import json

    meter = Meter()
    from .datasets import sha256
    from .loaders import shuttle_mal
    from .store import build_master, manifest_path

    t = time.perf_counter()
    g = shuttle_mal.load(pdf)
    parse_s = time.perf_counter() - t
    meter.extra["parse_mb"] = rss_mb() - meter.python_mb
    b = meter.import_engine(backend)
    m = build_master(g, Path(out), b, force=force)
    m["input_sha256"] = sha256(Path(pdf))
    m["parse_seconds"] = round(parse_s, 3)
    m.update(meter.done(engine_excludes=meter.extra["parse_mb"]))
    manifest_path(Path(out)).write_text(json.dumps(m, indent=2) + "\n")
    return m


def phase_indications(backend: str, master: str) -> dict[str, list[str]]:
    """Each bus's unconditional indication keys, read from the graph (the evaluation's ground truth)."""
    from .backends import get

    s = get(backend).open(Path(master), read_only=True)
    try:
        r = s.run(INDICATIONS)
    finally:
        s.close()
    if r.error:
        raise RuntimeError(r.error)
    out: dict[str, list[str]] = {}
    for bus, key in r.rows:
        out.setdefault(bus, []).append(key)
    return out


def phase_eval(backend: str, master: str, cases: list[dict], nbus: int, timeout_s: float = 30.0) -> dict[str, Any]:
    """Answer every case with every score in one read-only session; time each query."""
    from .store import task_copy

    meter = Meter()
    b = meter.import_engine(backend)
    with task_copy(Path(master)) as task:
        t = time.perf_counter()
        s = b.open(task, read_only=True, timeout_s=timeout_s)
        open_ms = (time.perf_counter() - t) * 1000
        answers: dict[str, list] = {sc: [] for sc in SCORES}
        ms: dict[str, list[float]] = {sc: [] for sc in SCORES}
        errors: list[str] = []
        try:
            for sc, q in SCORES.items():
                s.run(q, params(sc, cases[0]["obs"], nbus))  # warm-up, not timed
                for c in cases:
                    r = s.run(q, params(sc, c["obs"], nbus))
                    if r.error:
                        errors.append(f"{sc}: {r.error}")
                        answers[sc].append([])
                        continue
                    ms[sc].append(r.ms)
                    answers[sc].append(rank(r.rows))
        finally:
            s.close()
    return {"backend": backend, "backend_version": b.version(), "open_ms": round(open_ms, 1), "answers": answers,
            "ms": ms, "errors": errors[:5], "n_errors": len(errors), **meter.done()}


# ---------------------------------------------------------------- cases and scoring (parent process)

def make_cases(ind: dict[str, list[str]], trials: int = 5, fracs: tuple[float, ...] = (0.7,),
               distractors: tuple[int, ...] = (2,), min_ind: int = 3, seed: int = 1) -> list[dict]:
    """For each bus with >= min_ind indications and each (frac, d) setting: `trials` observations of
    ceil(frac * n) of its indications plus d drawn from indications its table doesn't show. Fixed seed, so every
    engine gets the same cases."""
    rng = random.Random(seed)
    universe = sorted({k for ks in ind.values() for k in ks})
    cases = []
    for frac in fracs:
        for d in distractors:
            for bus in sorted(ind):
                own = sorted(set(ind[bus]))
                if len(own) < min_ind:
                    continue
                others = [k for k in universe if k not in set(own)]
                for t in range(trials):
                    obs = rng.sample(own, math.ceil(frac * len(own))) + rng.sample(others, min(d, len(others)))
                    rng.shuffle(obs)
                    cases.append({"bus": bus, "trial": t, "frac": frac, "distractors": d, "obs": obs})
    return cases


def setting(c: dict) -> str:
    return f"{c['frac']:.0%}+{c['distractors']}"


def py_answers(ind: dict[str, list[str]], cases: list[dict]) -> tuple[dict[str, list], dict[str, list[float]]]:
    """Both scores in plain Python from the bus -> indications map: an independent check of the Cypher, and the
    baseline a graph engine has to justify itself against at this size."""
    sets = {b: set(ks) for b, ks in ind.items()}
    nbus = len(sets)
    df: dict[str, int] = {}
    for ks in sets.values():
        for k in ks:
            df[k] = df.get(k, 0) + 1
    w = {k: math.log10(nbus / n) for k, n in df.items()}
    norm = {b: math.sqrt(sum(w[k] ** 2 for k in ks)) for b, ks in sets.items()}
    answers: dict[str, list] = {"f1": [], "tfidf": []}
    ms: dict[str, list[float]] = {"f1": [], "tfidf": []}
    for c in cases:
        obs = set(c["obs"])
        t = time.perf_counter()
        f1 = [[b, 2.0 * len(obs & ks) / (len(c["obs"]) + len(ks))] for b, ks in sets.items() if obs & ks]
        answers["f1"].append(rank(f1))
        ms["f1"].append((time.perf_counter() - t) * 1000)
        t = time.perf_counter()
        tf = [[b, sum(w[k] for k in obs & ks) / norm[b]] for b, ks in sets.items()
              if sum(w[k] for k in obs & ks) > 0]
        answers["tfidf"].append(rank(tf))
        ms["tfidf"].append((time.perf_counter() - t) * 1000)
    return answers, ms


def twins(ind: dict[str, list[str]]) -> list[list[str]]:
    """Buses whose unconditional indication sets are identical: no observation can tell them apart."""
    by: dict[frozenset, list[str]] = {}
    for bus, ks in ind.items():
        by.setdefault(frozenset(ks), []).append(bus)
    return sorted(sorted(v) for v in by.values() if len(v) > 1)


def score_answers(cases: list[dict], answers: list[list[tuple[str, float]]]) -> dict[str, Any]:
    top1 = top1_strict = top3 = 0
    rr = []
    for c, ans in zip(cases, answers):
        names = [b for b, _ in ans]
        pos = names.index(c["bus"]) + 1 if c["bus"] in names else None
        rr.append(1 / pos if pos else 0.0)
        top1 += pos == 1
        top3 += bool(pos and pos <= 3)
        # strict: the true bus scores higher than every other bus (no tie it only wins by name)
        top1_strict += pos == 1 and (len(ans) == 1 or ans[1][1] < ans[0][1])
    n = len(cases)
    return {"cases": n, "top1": round(top1 / n, 4), "top1_strict": round(top1_strict / n, 4),
            "top3": round(top3 / n, 4), "mrr": round(sum(rr) / n, 4)}


def _lat(v: list[float]) -> dict[str, float] | None:
    if not v:
        return None
    s = sorted(v)
    return {"median_ms": round(statistics.median(s), 2), "p95_ms": round(s[int(0.95 * (len(s) - 1))], 2),
            "max_ms": round(s[-1], 2)}


def run(backends: list[str], masters: dict[str, Path], trials: int = 5, fracs: tuple[float, ...] = (0.7,),
        distractors: tuple[int, ...] = (2,), min_ind: int = 3, seed: int = 1, isolate: bool = True) -> dict[str, Any]:
    """Cases from the first engine's graph; every engine answers them; compare quality, cost and agreement."""
    from .bench import power_source
    from .store import verify_master

    ref = backends[0]
    ind = in_child(phase_indications, ref, str(masters[ref]), isolate=isolate)
    nbus = len(ind)
    cases = make_cases(ind, trials, fracs, distractors, min_ind, seed)
    groups: dict[str, list[int]] = {}
    for i, c in enumerate(cases):
        groups.setdefault(setting(c), []).append(i)
    out: dict[str, Any] = {
        "power": power_source(),
        "setup": {"trials": trials, "fracs": list(fracs), "distractors": list(distractors), "min_ind": min_ind,
                  "seed": seed, "buses_with_indications": nbus, "buses_evaluated": len({c["bus"] for c in cases}),
                  "cases": len(cases),
                  "obs_size_median": {g: statistics.median(len(cases[i]["obs"]) for i in ix) for g, ix in groups.items()}},
        "twins": twins(ind),
        "engines": {},
    }
    runs = {}
    for be in backends:
        m = verify_master(masters[be])
        r = in_child(phase_eval, be, str(masters[be]), cases, nbus, isolate=isolate)
        runs[be] = r
        out["engines"][be] = {
            "backend_version": r["backend_version"],
            "master": {"bytes": m["bytes"], "build_seconds": m["build_seconds"], "parse_seconds": m.get("parse_seconds"),
                       "build_memory": m.get("memory"), "input": m["input"]},
            "open_ms": r["open_ms"], "eval_wall_s": r["wall_s"], "cores": r["cores"], "memory": r["memory"],
            "n_errors": r["n_errors"], "errors": r["errors"],
            "quality": {sc: {g: score_answers([cases[i] for i in ix], [r["answers"][sc][i] for i in ix])
                             for g, ix in groups.items()} for sc in SCORES},
            "latency": {sc: _lat(r["ms"][sc]) for sc in SCORES},
        }
    # Agreement: same ranked (bus, score) lists, case by case, against the reference engine.
    for be in backends[1:]:
        out["engines"][be]["same_answers_as_" + ref] = {
            sc: sum(a == b for a, b in zip(runs[ref]["answers"][sc], runs[be]["answers"][sc])) / len(cases)
            for sc in SCORES}
    py, py_ms = py_answers(ind, cases)
    out["python"] = {"latency": {sc: _lat(py_ms[sc]) for sc in SCORES},
                     "same_answers_as": {be: {sc: sum(a == b for a, b in zip(py[sc], runs[be]["answers"][sc])) / len(cases)
                                              for sc in SCORES} for be in backends}}
    return out


def report(r: dict[str, Any]) -> str:
    st = r["setup"]
    ref = next(iter(r["engines"]))
    lines = []
    if r["power"] != "AC":
        lines.append(f"WARNING: power source during this run: {r['power']} (timings not comparable to AC runs)")
    lines += [f"{st['cases']} cases: {st['buses_evaluated']} buses (>= {st['min_ind']} unconditional indications) x "
              f"{st['trials']} trials x {len(st['obs_size_median'])} settings; seed {st['seed']}",
              f"indistinguishable bus groups (identical indication sets): {len(r['twins'])}"
              + (f" e.g. {r['twins'][:3]}" if r["twins"] else ""), "",
              f"Quality ({ref}'s answers; setting = share of the bus's indications observed + distractors):"]
    hdr = f"{'setting':<9} {'obs':>4} " + " ".join(f"{sc + ' ' + m:>11}" for sc in SCORES for m in ("top1", "top3", "MRR"))
    lines += [hdr, "-" * len(hdr)]
    q = r["engines"][ref]["quality"]
    for g, n_obs in st["obs_size_median"].items():
        lines.append(f"{g:<9} {n_obs:>4} " + " ".join(f"{q[sc][g][m]:>11.3f}" for sc in SCORES
                                                      for m in ("top1", "top3", "mrr")))
    strict = {sc: min(v["top1_strict"] / v["top1"] if v["top1"] else 1 for v in q[sc].values()) for sc in SCORES}
    lines += [f"(top-1 wins decided only by the name tie-break: at most "
              f"{max(1 - v for v in strict.values()):.1%} of top-1 hits in any setting)", "", "Cost per engine:"]
    hdr = f"{'engine':<8} " + " ".join(f"{sc + ' ' + m:>12}" for sc in SCORES for m in ("med ms", "p95 ms")) + \
        f" {'open ms':>8} {'eval s':>7} {'cores':>6} {'peak MB':>8}  agreement"
    lines += [hdr, "-" * len(hdr)]
    for be, e in r["engines"].items():
        lt = {sc: e["latency"][sc] or {} for sc in SCORES}
        agree = next((v for k, v in e.items() if k.startswith("same_answers")), None)
        lines.append(f"{be:<8} " + " ".join(f"{lt[sc].get(m, float('nan')):>12.2f}" for sc in SCORES
                                           for m in ("median_ms", "p95_ms"))
                     + f" {e['open_ms']:>8.1f} {e['eval_wall_s']:>7.2f} {e['cores']:>6} "
                       f"{e['memory']['engine_peak_mb']:>8.1f}  " + (str(agree) if agree else "(reference)")
                     + (f"  ERRORS {e['n_errors']}: {e['errors'][:1]}" if e["n_errors"] else ""))
    if "python" in r:
        lt = r["python"]["latency"]
        lines.append(f"{'python':<8} " + " ".join(f"{(lt[sc] or {}).get(m, float('nan')):>12.2f}" for sc in SCORES
                                                for m in ("median_ms", "p95_ms"))
                     + f"  plain dicts, no engine; agreement with each engine: {r['python']['same_answers_as']}")
    lines.append("")
    for be, e in r["engines"].items():
        m = e["master"]
        lines.append(f"{be} {e['backend_version']}: master {m['bytes'] / 1e6:.1f} MB, built in {m['build_seconds']} s "
                     f"(engine peak {(m.get('build_memory') or {}).get('engine_peak_mb')} MB); PDF parse "
                     f"{m['parse_seconds']} s")
    return "\n".join(lines)
