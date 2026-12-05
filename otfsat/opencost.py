"""Open-cost experiment: give a task the whole catalogue, or only the part it needs?

Task: "triage this week's close approaches for one satellite series" (queries q07 and q11).

A long-lived service process holds the parsed sources (the catalogue and this week's conjunctions) and an
outgoing-edge index of the catalogue. Their build times are reported but not charged to either strategy; the
per-task subgraph extraction is charged to the subgraph strategy. The catalogue must be the one the master was built
from (checked by checksum). It selects the conjunctions that touch the series once, and both
strategies receive that same overlay, so they differ only in the base graph:

- `full`: copy the master store file, open the copy, load the overlay, run the queries in the same session.
- `subgraph`: cut the series members, their conjunction partners and what those link to (breakup parent, owner,
  launch, site) out of the parsed catalogue, build a fresh store from it, load the overlay, and run the queries.

Each strategy runs in its own spawned process (memory is per strategy). Both must give the same result hashes;
otherwise the subgraph cut is missing something.
"""
from __future__ import annotations

import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from .bench import Meter, in_child, result_hash
from .model import GraphData, edge_index, subgraph
from .queries.ssa import PACK, params_for
from .store import TASKS, verify_master

FOLLOW = {"IN_SERIES", "FRAGMENT_OF", "OWNED_BY", "LAUNCHED_ON", "FROM_SITE"}
TASK_QUERIES = ("q07_series_vs_breakup_debris", "q11_series_triage")


def _run_queries(s, specs: list[dict]) -> tuple[float, dict[str, Any]]:
    t = time.perf_counter()
    out = {}
    for q in specs:
        r = s.run(q["cypher"], q["params"])
        out[q["id"]] = {"hash": result_hash(r.columns, r.rows), "rows": len(r.rows), "error": r.error}
    return (time.perf_counter() - t) * 1000, out


def phase_full(backend: str, master: str, overlay: GraphData, specs: list[dict], tasks_dir: str) -> dict[str, Any]:
    meter = Meter()
    b = meter.import_engine(backend)
    copy = Path(tasks_dir) / f"task-{uuid.uuid4().hex[:8]}{Path(master).suffix}"
    copy.parent.mkdir(parents=True, exist_ok=True)
    stages: dict[str, float] = {}
    t = time.perf_counter()
    shutil.copy2(master, copy)
    stages["copy_ms"] = (time.perf_counter() - t) * 1000
    try:
        t = time.perf_counter()
        s = b.open(copy, read_only=False)
        stages["open_ms"] = (time.perf_counter() - t) * 1000
        try:
            t = time.perf_counter()
            loaded = s.add(overlay)
            stages["overlay_ms"] = (time.perf_counter() - t) * 1000
            stages["queries_ms"], results = _run_queries(s, specs)
        finally:
            s.close()
        size = copy.stat().st_size
    finally:
        copy.unlink(missing_ok=True)
    return {"stages": {k: round(v, 1) for k, v in stages.items()}, "total_ms": round(sum(stages.values()), 1),
            "store_bytes": size, "overlay_loaded": loaded, "results": results, **meter.done()}


def phase_subgraph(backend: str, sub: GraphData, overlay: GraphData, specs: list[dict], tasks_dir: str) -> dict[str, Any]:
    meter = Meter()
    b = meter.import_engine(backend)
    path = Path(tasks_dir) / f"task-{uuid.uuid4().hex[:8]}{b.suffix}"
    path.parent.mkdir(parents=True, exist_ok=True)
    stages: dict[str, float] = {}
    try:
        t = time.perf_counter()
        s = b.open(path, read_only=False)
        stages["open_ms"] = (time.perf_counter() - t) * 1000
        try:
            t = time.perf_counter()
            built = s.add(sub)
            stages["build_ms"] = (time.perf_counter() - t) * 1000
            t = time.perf_counter()
            loaded = s.add(overlay)
            stages["overlay_ms"] = (time.perf_counter() - t) * 1000
            stages["queries_ms"], results = _run_queries(s, specs)
        finally:
            s.close()
        size = path.stat().st_size
    finally:
        path.unlink(missing_ok=True)
    return {"stages": {k: round(v, 1) for k, v in stages.items()}, "total_ms": round(sum(stages.values()), 1),
            "store_bytes": size, "built": built, "overlay_loaded": loaded, "results": results, **meter.done()}


def task_specs(backend: str, series: str) -> list[dict]:
    """The task's queries, each run once. Where an engine has a rewrite (`Query.variants`) because it gets the
    reference wrong, the rewrite *replaces* the reference here, so every engine runs the same number of queries and
    all of them answer correctly. (The bench, not this experiment, is where reference failures are reported.)"""
    base = backend.split(":")[0]
    specs = []
    for q in PACK:
        if q.id in TASK_QUERIES:
            v = q.variants.get(base)
            specs.append({"id": f"{q.id}@{base}" if v else q.id, "hops": q.hops, "overlay": q.overlay,
                          "variant": bool(v), "cypher": v or q.cypher, "params": params_for(q, {"series": series})})
    return specs


def task_overlay(full_overlay: GraphData, members: set[int]) -> GraphData:
    """Only the conjunctions that touch a series member, plus the stub nodes they reference."""
    ov = GraphData(declared=full_overlay.declared)
    rows = [r for b in full_overlay.rels if b.type == "CLOSE_APPROACH" for r in b.rows
            if r["src"] in members or r["dst"] in members]
    ov.rel_batch("CLOSE_APPROACH", "Object", "Object").rows.extend(rows)
    ends = {r["src"] for r in rows} | {r["dst"] for r in rows}
    stubs = [n for n in full_overlay.nodes.get("Object", []) if n["norad_id"] in ends]
    if stubs:
        ov.add_nodes("Object", "norad_id", stubs)
    ov.notes = {"close_approaches": len(rows), "stub_objects": len(stubs)}
    return ov


def run(backend: str, master: Path, satcat_path: Path, overlay_path: Path, series: str, isolate: bool = True,
        tasks_dir: Path | None = None) -> dict[str, Any]:
    from .loaders import satcat, socrates

    from .datasets import sha256

    m = verify_master(master)
    if m.get("input_sha256") and m["input_sha256"] != sha256(Path(satcat_path)):
        raise ValueError(f"{satcat_path} isn't the catalogue {master.name} was built from (checksum differs)")
    service: dict[str, Any] = {}
    t = time.perf_counter()
    g = satcat.load(satcat_path, min_series=m["notes"]["series_min_members"])  # same series cut as the master
    service["parse_catalogue_s"] = round(time.perf_counter() - t, 3)
    known = {o["norad_id"] for o in g.nodes["Object"]}
    t = time.perf_counter()
    full_ov = socrates.load(overlay_path, known_norad_ids=known)
    service["parse_overlay_s"] = round(time.perf_counter() - t, 3)

    members = {r["src"] for b in g.rels if b.type == "IN_SERIES" for r in b.rows if r["dst"] == series}
    if not members:
        raise ValueError(f"no series named {series!r} in the catalogue")
    t = time.perf_counter()
    ov = task_overlay(full_ov, members)
    service["select_overlay_ms"] = round((time.perf_counter() - t) * 1000, 1)
    partners = ({r["src"] for r in ov.rels[0].rows} | {r["dst"] for r in ov.rels[0].rows}) & known
    t = time.perf_counter()
    index = edge_index(g, FOLLOW)  # built once per service, reused by every task
    service["edge_index_ms"] = round((time.perf_counter() - t) * 1000, 1)
    t = time.perf_counter()
    sub = subgraph(g, {"Object": members | partners, "Series": {series}}, FOLLOW, depth=3, index=index)
    service["extract_ms"] = round((time.perf_counter() - t) * 1000, 1)
    service["subgraph"] = sub.counts()
    service["task_overlay"] = ov.notes
    service["series_members"] = len(members)

    specs = task_specs(backend, series)
    tdir = str(tasks_dir or TASKS)
    full = in_child(phase_full, backend, str(master), ov, specs, tdir, isolate=isolate)
    part = in_child(phase_subgraph, backend, sub, ov, specs, tdir, isolate=isolate)
    part["total_with_extract_ms"] = round(part["total_ms"] + service["extract_ms"], 1)
    verify_master(master)
    same = {qid: full["results"][qid]["hash"] == part["results"][qid]["hash"] and not full["results"][qid]["error"]
            for qid in full["results"]}
    from .bench import power_source
    return {"backend": backend, "series": series, "power": power_source(), "service": service, "full": full, "subgraph": part,
            "same_answers": same}


def report(r: dict[str, Any]) -> str:
    f, s, sv = r["full"], r["subgraph"], r["service"]
    nodes = sum(sv["subgraph"]["nodes"].values())
    rels = sum(sv["subgraph"]["relationships"].values())
    lines = [
        *([f"WARNING: power source {r.get('power')} (times are only comparable on AC)"] if r.get("power") != "AC" else []),
        f"{r['backend']} · series {r['series']} ({sv['series_members']:,} members, "
        f"{sv['task_overlay']['close_approaches']:,} conjunctions touching them)",
        f"service (not charged): parse catalogue {sv['parse_catalogue_s']} s, conjunctions {sv['parse_overlay_s']} s, "
        f"edge index {sv['edge_index_ms']} ms",
        "",
        f"{'':26} {'full copy':>12} {'subgraph':>12}",
        f"{'base graph':26} {'master':>12} {f'{nodes:,}n/{rels:,}r':>12}",
        f"{'extract (service) ms':26} {'-':>12} {sv['extract_ms']:>12}",
        f"{'copy ms':26} {f['stages']['copy_ms']:>12} {'-':>12}",
        f"{'open ms':26} {f['stages']['open_ms']:>12} {s['stages']['open_ms']:>12}",
        f"{'build ms':26} {'-':>12} {s['stages']['build_ms']:>12}",
        f"{'overlay ms':26} {f['stages']['overlay_ms']:>12} {s['stages']['overlay_ms']:>12}",
        f"{'queries ms':26} {f['stages']['queries_ms']:>12} {s['stages']['queries_ms']:>12}",
        f"{'total ms':26} {f['total_ms']:>12} {s['total_with_extract_ms']:>12}",
        f"{'store MB':26} {round(f['store_bytes'] / (1 << 20), 1):>12} {round(s['store_bytes'] / (1 << 20), 1):>12}",
        f"{'engine peak MB':26} {f['memory']['engine_peak_mb']:>12} {s['memory']['engine_peak_mb']:>12}",
        f"{'cores (CPU/wall)':26} {f['cores']:>12} {s['cores']:>12}",
        "",
        "same answers: " + ", ".join(f"{k}: {'yes' if v else 'NO'}" for k, v in r["same_answers"].items()),
    ]
    return "\n".join(lines)
