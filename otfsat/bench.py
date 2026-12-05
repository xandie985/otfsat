"""Run a query pack against one engine on a disposable task copy and record comparable numbers.

Every phase runs in its own freshly spawned Python process, so its resources belong to that phase alone:

- `overlay`: open the task copy for writing, parse the overlay file, load it.
- `queries` (cold/warm): for each query, open a fresh read-only session, run once (cold), then N more (warm).
- `session`: open one read-only session in a fresh process and run every query once, in order. This is the
  "keep the store open for the whole task" pattern, and the source of first-open, time-to-first-answer and
  steady-state memory.

Per phase (`Meter`): wall time, CPU time of the whole process (all threads) and `cores` = CPU/wall, so an engine
that parallelises shows cores > 1. Wall-clock timestamps let the Docker cgroup monitor (`otfsat.cgmon`) slice its
samples by phase.

Memory per phase (psutil RSS and getrusage peak):
- `python_mb`: RSS at phase start, before the engine module is imported (interpreter, this package, arguments).
- `import_mb`: RSS added by importing the engine (Kuzu's includes pyarrow).
- `peak_mb`: the process's peak RSS. `engine_peak_mb` = `peak_mb - python_mb`: engine library, open store, query
  working memory and the Python rows being returned. In `overlay` it also includes the parsed rows (`parse_mb`).
- Use `session` for steady state. The `queries` phase opens and closes the store once per query, and Relate keeps
  freed memory in the process after `close()` (relate-db 1.5.0), so that peak creeps up and overstates the footprint.

Timing caveats:
- "cold" is the first run in a fresh process on a freshly opened store. The OS file cache is *not* dropped (that
  needs root), so it isn't a cold-disk number.
- Kuzu opens lazily: part of its load cost lands in the first query. Compare `ttfa_ms` (open + first query), not
  open time alone.

Results: per query the rows, a result hash (floats compared to 9 significant digits), cold time, and every warm
sample. Engine-specific rewrites (`Query.variants`) run as extra rows `<id>@<engine>`.
"""
from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import platform
import resource
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .datasets import ROOT
from .queries.ssa import Query, params_for
from .store import task_copy, verify_master

RESULTS = ROOT / "results"
MB = 1 << 20


# ---------------------------------------------------------------- measurement helpers

def _norm(v: Any) -> Any:
    """Floats to 9 significant digits: tolerant of last-bit differences, but 2e-08 stays distinct from 0."""
    if isinstance(v, float):
        return float(f"{v:.9g}")
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    return v


def result_hash(columns: list[str], rows: list[list[Any]]) -> str:
    blob = json.dumps({"c": columns, "r": [_norm(r) for r in rows]}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def rss_mb() -> float:
    import psutil

    return psutil.Process().memory_info().rss / MB


def peak_rss_mb() -> float:
    """Peak RSS of this process. On Linux, `ru_maxrss` survives fork+exec: a spawned child starts with its
    parent's peak (a child using 18 MB reported 618 MB under a 618 MB parent; docs/02-metrics-audit.md #13).
    `VmHWM` belongs to the process's current address space, so it resets at exec. macOS `ru_maxrss` doesn't
    carry over (checked) and is in bytes."""
    if sys.platform.startswith("linux"):
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / MB if sys.platform == "darwin" else r / 1024


def cpu_s() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    return ru.ru_utime + ru.ru_stime


def power_source() -> str:
    """'AC', 'battery' or 'unknown'. A laptop on battery can run these workloads ~2x slower (docs/02-metrics-audit.md
    #14), so every result records it. Inside a container the host's state comes from OTFSAT_HOST_POWER."""
    import os
    import subprocess

    if os.environ.get("OTFSAT_HOST_POWER"):
        return os.environ["OTFSAT_HOST_POWER"]
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        return "AC" if "AC Power" in out else "battery" if "Battery Power" in out else "unknown"
    supplies = list(Path("/sys/class/power_supply").glob("*"))
    for d in supplies:
        if (d / "type").exists() and (d / "type").read_text().strip() == "Mains":
            return "AC" if (d / "online").read_text().strip() == "1" else "battery"
    return "unknown"


class Meter:
    """Resources of one phase, measured inside the phase's process."""

    def __init__(self) -> None:
        self.t_start, self.p0, self.cpu0 = time.time(), time.perf_counter(), cpu_s()
        self.python_mb = rss_mb()
        self.extra: dict[str, float] = {}

    def import_engine(self, backend: str):
        from .backends import get

        before = rss_mb()
        b = get(backend)
        self.extra["import_mb"] = rss_mb() - before
        return b

    def done(self, engine_excludes: float = 0.0) -> dict[str, Any]:
        wall, cpu, peak = time.perf_counter() - self.p0, cpu_s() - self.cpu0, peak_rss_mb()
        mem = {"python_mb": self.python_mb, "peak_mb": peak, "engine_peak_mb": peak - self.python_mb - engine_excludes,
               **self.extra}
        return {"t_start": self.t_start, "t_end": time.time(), "wall_s": round(wall, 3), "cpu_s": round(cpu, 3),
                "cores": round(cpu / wall, 2) if wall else None, "memory": {k: round(v, 1) for k, v in mem.items()}}


def in_child(fn: Callable, /, *args: Any, isolate: bool = True, **kwargs: Any) -> Any:
    """Run fn in a fresh spawned interpreter (isolate=True) or in this process (for fast tests)."""
    if not isolate:
        return fn(*args, **kwargs)
    with ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn")) as ex:
        return ex.submit(fn, *args, **kwargs).result()


# ---------------------------------------------------------------- phases (run in child processes)

def phase_build(backend: str, satcat_path: str, out: str, force: bool = False, min_series: int = 10) -> dict[str, Any]:
    """Parse the catalogue and build an immutable master. The manifest records this phase's resources and the
    source file's checksum (so later steps can check they read the same catalogue)."""
    meter = Meter()
    from .datasets import sha256
    from .loaders import satcat
    from .store import build_master, manifest_path

    t = time.perf_counter()
    g = satcat.load(satcat_path, min_series=min_series)
    parse_s = time.perf_counter() - t
    meter.extra["parse_mb"] = rss_mb() - meter.python_mb
    b = meter.import_engine(backend)
    m = build_master(g, Path(out), b, force=force)
    m["input_sha256"] = sha256(Path(satcat_path))
    m["parse_seconds"] = round(parse_s, 3)
    m.update({k: v for k, v in meter.done(engine_excludes=meter.extra["parse_mb"]).items()})
    manifest_path(Path(out)).write_text(json.dumps(m, indent=2) + "\n")
    return m


def phase_overlay(backend: str, task: str, overlay_path: str) -> dict[str, Any]:
    meter = Meter()
    from .loaders import socrates

    b = meter.import_engine(backend)
    t = time.perf_counter()
    s = b.open(Path(task), read_only=False)
    open_ms = (time.perf_counter() - t) * 1000
    try:
        ids = {r[0] for r in s.run("MATCH (o:Object) RETURN o.norad_id").rows}
        before_parse = rss_mb()
        t = time.perf_counter()
        g = socrates.load(overlay_path, known_norad_ids=ids)
        parse_s = time.perf_counter() - t
        meter.extra["parse_mb"] = rss_mb() - before_parse
        t = time.perf_counter()
        stats = s.add(g)
        load_s = time.perf_counter() - t
    finally:
        s.close()
    return {"open_ms": round(open_ms, 1), "parse_seconds": round(parse_s, 3), "load_seconds": round(load_s, 3),
            "loaded": stats, "notes": g.notes, **meter.done()}


def phase_queries(backend: str, task: str, queries: list[dict], warm: int, timeout_s: float) -> dict[str, Any]:
    meter = Meter()
    b = meter.import_engine(backend)
    out = []
    for q in queries:
        rec: dict[str, Any] = {k: q[k] for k in ("id", "hops", "overlay", "variant")}
        t = time.perf_counter()
        s = b.open(Path(task), read_only=True, timeout_s=timeout_s)
        rec["open_ms"] = round((time.perf_counter() - t) * 1000, 2)
        try:
            first = s.run(q["cypher"], q["params"])
            rec.update(cold_ms=round(first.ms, 3), rows=len(first.rows), hash=result_hash(first.columns, first.rows),
                       columns=first.columns, sample=first.rows[:3])
            if first.error:
                rec["error"] = first.error
            else:
                times = [s.run(q["cypher"], q["params"]).ms for _ in range(warm)]
                if times:
                    rec.update(warm_ms=[round(x, 3) for x in times], warm_median_ms=round(statistics.median(times), 3),
                               warm_min_ms=round(min(times), 3), warm_max_ms=round(max(times), 3))
        finally:
            s.close()
        out.append(rec)
    return {"queries": out, **meter.done()}


def phase_session(backend: str, task: str, queries: list[dict], timeout_s: float) -> dict[str, Any]:
    meter = Meter()
    b = meter.import_engine(backend)
    t0 = time.perf_counter()
    s = b.open(Path(task), read_only=True, timeout_s=timeout_s)
    open_ms = (time.perf_counter() - t0) * 1000
    meter.extra["after_open_mb"] = rss_mb() - meter.python_mb - meter.extra["import_mb"]
    per_query, errors = [], 0
    try:
        for q in queries:
            r = s.run(q["cypher"], q["params"])
            per_query.append({"id": q["id"], "ms": round(r.ms, 3), "hash": result_hash(r.columns, r.rows)})
            errors += bool(r.error)
    finally:
        s.close()
    total_ms = (time.perf_counter() - t0) * 1000
    return {"open_ms": round(open_ms, 1), "ttfa_ms": round(open_ms + per_query[0]["ms"], 1) if per_query else None,
            "first_query": per_query[0]["id"] if per_query else None,
            "queries_ms": round(total_ms - open_ms, 1), "total_ms": round(total_ms, 1), "queries": len(queries),
            "errors": errors, "per_query": per_query, **meter.done()}


# ---------------------------------------------------------------- orchestration (parent process)

def expand(queries: list[Query], backend: str, params: dict[str, Any] | None, has_overlay: bool) -> tuple[list[dict], list[dict]]:
    """Query specs to run (reference + this engine's variants) and the ones skipped for lack of an overlay."""
    base = backend.split(":")[0]
    run, skipped = [], []
    for q in queries:
        spec = {"id": q.id, "hops": q.hops, "overlay": q.overlay, "variant": False, "cypher": q.cypher,
                "params": params_for(q, params)}
        if q.overlay and not has_overlay:
            skipped.append({k: spec[k] for k in ("id", "hops", "overlay")} | {"skipped": "needs overlay"})
            continue
        run.append(spec)
        if base in q.variants:
            run.append({**spec, "id": f"{q.id}@{base}", "variant": True, "cypher": q.variants[base]})
    return run, skipped


def run(backend: str, master: Path, queries: list[Query], overlay_path: Path | None = None, warm: int = 5,
        timeout_s: float = 30.0, params: dict[str, Any] | None = None, keep_task: bool = False,
        isolate: bool = True) -> dict[str, Any]:
    from .backends import get

    b = get(backend)
    m = verify_master(master)
    out: dict[str, Any] = {
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "backend": b.name, "backend_version": b.version(),
        "machine": f"{platform.system()} {platform.machine()} py{platform.python_version()}",
        "power": power_source(), "isolated_phases": isolate, "warm_runs": warm,
        "master": {k: m.get(k) for k in ("path", "sha256", "bytes", "build_seconds", "input", "memory", "cpu_s",
                                         "cores", "wall_s", "input_sha256", "t_start", "t_end", "backend_version")},
        "phases": {}, "overlay": None, "queries": [],
    }
    specs, skipped = expand(queries, backend, params, overlay_path is not None)
    with task_copy(master, keep=keep_task) as task:
        if overlay_path is not None:
            out["overlay"] = out["phases"]["overlay"] = in_child(phase_overlay, backend, str(task), str(overlay_path),
                                                                 isolate=isolate)
        qp = in_child(phase_queries, backend, str(task), specs, warm, timeout_s, isolate=isolate)
        out["queries"] = qp.pop("queries") + skipped
        out["phases"]["queries"] = qp
        out["phases"]["session"] = in_child(phase_session, backend, str(task), [s for s in specs if not s["variant"]],
                                            timeout_s, isolate=isolate)
    # The same query must give the same answer in the queries phase and in the session phase.
    session_hash = {p["id"]: p["hash"] for p in out["phases"]["session"]["per_query"]}
    out["hash_mismatch_between_phases"] = sorted(q["id"] for q in out["queries"]
                                                 if q["id"] in session_hash and q.get("hash") != session_hash[q["id"]])
    return out


def save(result: dict[str, Any], prefix: str = "bench", results_dir: Path = RESULTS) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = result["started_utc"].replace(":", "").replace("-", "")
    name = result.get("backend", "multi").replace(":", "-")
    p = results_dir / f"{prefix}-{name}-{stamp}.json"
    p.write_text(json.dumps(result, indent=2, default=str) + "\n")
    return p


def table(result: dict[str, Any]) -> str:
    lines = [f"{'query':34} {'hops':>4} {'rows':>6} {'cold ms':>9} {'warm ms':>9} {'min-max':>15}  hash / note",
             "-" * 104]
    for q in result["queries"]:
        note = q.get("skipped") or q.get("error") or q.get("hash", "")
        mm = f"{q['warm_min_ms']}-{q['warm_max_ms']}" if "warm_min_ms" in q else ""
        lines.append(f"{q['id']:34} {q['hops']:>4} {q.get('rows', ''):>6} {q.get('cold_ms', ''):>9} "
                     f"{q.get('warm_median_ms', ''):>9} {mm:>15}  {note}")
    ph = result["phases"]
    lines.append("")
    if ph.get("overlay"):
        o = ph["overlay"]
        lines.append(f"overlay   open {o['open_ms']} ms · parse {o['parse_seconds']} s · load {o['load_seconds']} s · "
                     f"{o['loaded']['relationships_created']:,} rels · engine peak {o['memory']['engine_peak_mb']} MB "
                     f"(incl. {o['memory']['parse_mb']} MB parsed rows) · {o['cores']} cores")
    q = ph["queries"]
    lines.append(f"queries   engine peak {q['memory']['engine_peak_mb']} MB after one open/close per query · "
                 f"{q['cores']} cores")
    s = ph["session"]
    lines.append(f"session   open {s['open_ms']} ms · first answer {s['ttfa_ms']} ms · all {s['queries']} queries "
                 f"{s['total_ms']} ms · {s['memory']['after_open_mb']} MB after open, peak "
                 f"{s['memory']['engine_peak_mb']} MB · {s['cores']} cores")
    if result.get("hash_mismatch_between_phases"):
        lines.append(f"WARNING   different answers between phases: {result['hash_mismatch_between_phases']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- repeats and side-by-side comparison

def _stat(values: list[float]) -> dict[str, float] | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return {"median": round(statistics.median(vals), 3), "min": round(min(vals), 3), "max": round(max(vals), 3),
            "n": len(vals)}


def _get(d: dict, path: str) -> Any:
    for part in path.split("."):
        if d is None:
            return None
        d = d.get(part) if isinstance(d, dict) else None
    return d


METRICS = [  # (label, path in a run, unit)
    ("master build s", "master.build_seconds", ""),
    ("master file MB", "master.bytes", "MB"),
    ("master build engine peak MB", "master.memory.engine_peak_mb", ""),
    ("master build cores", "master.cores", ""),
    ("overlay load s", "phases.overlay.load_seconds", ""),
    ("overlay engine peak MB*", "phases.overlay.memory.engine_peak_mb", ""),
    ("engine import MB", "phases.session.memory.import_mb", ""),
    ("first open, fresh process ms", "phases.session.open_ms", ""),
    ("time to first answer ms", "phases.session.ttfa_ms", ""),
    ("one session: open + all ms", "phases.session.total_ms", ""),
    ("one session: MB after open", "phases.session.memory.after_open_mb", ""),
    ("one session: engine peak MB", "phases.session.memory.engine_peak_mb", ""),
    ("one session: cores", "phases.session.cores", ""),
    ("per-query opens: engine peak MB**", "phases.queries.memory.engine_peak_mb", ""),
]


def aggregate(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine repeated runs of one engine: medians and ranges, and whether every repeat gave the same answers."""
    first = runs[0]
    qids = [q["id"] for q in first["queries"]]
    queries = {}
    for qid in qids:
        recs = [next((q for q in r["queries"] if q["id"] == qid), {}) for r in runs]
        hashes = sorted({q.get("hash") for q in recs if q.get("hash")})
        queries[qid] = {"warm": _stat([q.get("warm_median_ms") for q in recs]),
                        "cold": _stat([q.get("cold_ms") for q in recs]),
                        "hash": hashes[0] if len(hashes) == 1 else None, "hashes": hashes,
                        "stable": len(hashes) <= 1, "error": next((q["error"] for q in recs if q.get("error")), None),
                        "skipped": next((q["skipped"] for q in recs if q.get("skipped")), None)}
    metrics = {}
    for label, path, unit in METRICS:
        vals = [_get(r, path) for r in runs]
        if unit == "MB":
            vals = [v / MB if v is not None else None for v in vals]
        metrics[label] = _stat(vals)
    return {"backend": first["backend"], "version": first["backend_version"], "repeats": len(runs),
            "queries": queries, "metrics": metrics,
            "phase_mismatches": sorted({x for r in runs for x in r.get("hash_mismatch_between_phases", [])})}


def _cell(st: dict | None, w: int, ranged: bool = False) -> str:
    if st is None:
        return f"{'-':>{w}}"
    med = st["median"]
    txt = f"{med:.1f}" if abs(med) >= 10 else f"{med:.2f}" if abs(med) >= 0.1 else f"{med:.3f}"
    if ranged and st["n"] > 1 and st["max"] != st["min"]:
        spread = (st["max"] - st["min"]) / med * 100 if med else 0
        txt += f" ±{spread / 2:.0f}%"
    return f"{txt:>{w}}"


def compare(groups: list[list[dict[str, Any]]]) -> str:
    """Side-by-side table of engines; each group is the repeated runs of one engine. The first is the reference.
    Cells are medians over repeats; `±x%` is half the min-max range relative to the median."""
    aggs = [aggregate(g) for g in groups]
    names = [a["backend"] for a in aggs]
    w = 16
    head = (f"{'query (warm ms, median over repeats)':38} " + " ".join(f"{n:>{w}}" for n in names) +
            f"  same answer as {names[0]}")
    reps = ", ".join(f"{a['backend']} x{a['repeats']}" for a in aggs)
    lines = [f"repeats: {reps}", head, "-" * len(head)]
    power = sorted({r.get("power", "unknown") for g in groups for r in g})
    if power != ["AC"]:
        lines.insert(0, f"WARNING: power source during these runs: {', '.join(power)} (times are only comparable on AC)")
    ref = aggs[0]["queries"]
    for qid in aggs[0]["queries"] | {k: None for a in aggs[1:] for k in a["queries"]}:
        cells, verdicts = [], []
        refq = ref.get(qid.split("@")[0])
        for i, a in enumerate(aggs):
            q = a["queries"].get(qid)
            if q is None:
                cells.append(f"{'':>{w}}")
                continue
            if q["error"]:
                cells.append(f"{'ERROR':>{w}}")
            elif q["skipped"]:
                cells.append(f"{'skipped':>{w}}")
            else:
                cells.append(_cell(q["warm"], w, ranged=True))
            if not q["stable"]:
                verdicts.append(f"{names[i]}:UNSTABLE")
            elif i > 0 and refq and not q["skipped"]:
                ok = q["hash"] is not None and q["hash"] == refq["hash"] and not q["error"]
                verdicts.append(f"{names[i]}:{'yes' if ok else 'NO'}")
        lines.append(f"{qid:38} " + " ".join(cells) + "  " + " ".join(verdicts))
    lines.append("")
    for label, _, _ in METRICS:
        lines.append(f"{label:38} " + " ".join(_cell(a["metrics"][label], w, ranged=True) for a in aggs))
    lines.append(f"{'version':38} " + " ".join(f"{a['version']:>{w}}" for a in aggs))
    lines += ["* includes the parsed overlay rows held in Python",
              "** after one open/close per query; Relate keeps freed memory after close(), so use the session rows",
              "±x% = half the min-max range over repeats, relative to the median"]
    for a in aggs:
        if a["phase_mismatches"]:
            lines.append(f"WARNING {a['backend']}: different answers between phases for {a['phase_mismatches']}")
    return "\n".join(lines)
