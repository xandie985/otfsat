"""Run a query pack against one backend on a disposable task copy and record comparable numbers.

Per query: rows, a result hash (floats rounded, so engines that differ in the last bit still match), cold time (first
run on a freshly opened read-only session) and warm times (median and min of N repeats).
Per run: master manifest, overlay load time, open time, process peak memory, backend version.

Process peak memory (`ru_maxrss`) covers the whole Python process, loaders included. It's an upper bound, not the
engine's own footprint. Measuring each engine in its own process comes with the second backend.
"""
from __future__ import annotations

import hashlib
import json
import platform
import resource
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backends import Backend
from .datasets import ROOT
from .model import GraphData
from .queries.ssa import Query, params_for
from .store import task_copy, verify_master

RESULTS = ROOT / "results"


def result_hash(columns: list[str], rows: list[list[Any]]) -> str:
    def norm(v: Any) -> Any:
        if isinstance(v, float):
            return round(v, 6)
        if isinstance(v, list):
            return [norm(x) for x in v]
        return v

    blob = json.dumps({"c": columns, "r": [norm(r) for r in rows]}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def peak_rss_mb() -> float:
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(r / (1 << 20) if sys.platform == "darwin" else r / 1024, 1)


def run(backend: Backend, master: Path, queries: list[Query], overlay: GraphData | None = None,
        overlay_loader=None, warm: int = 5, timeout_s: float = 30.0, params: dict[str, Any] | None = None,
        keep_task: bool = False) -> dict[str, Any]:
    """`overlay_loader(known_norad_ids) -> GraphData` is called inside the task, so stubs are computed against it."""
    m = verify_master(master)
    out: dict[str, Any] = {
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "backend": backend.name, "backend_version": backend.version(),
        "machine": f"{platform.system()} {platform.machine()} py{platform.python_version()}",
        "master": {k: m[k] for k in ("path", "sha256", "bytes", "build_seconds", "input")},
        "overlay": None, "queries": [],
    }
    with task_copy(master, keep=keep_task) as task:
        if overlay is not None or overlay_loader is not None:
            s = backend.open(task, read_only=False)
            try:
                if overlay is None:
                    ids = {r[0] for r in s.run("MATCH (o:Object) RETURN o.norad_id").rows}
                    overlay = overlay_loader(ids)
                t = time.perf_counter()
                stats = s.add(overlay)
                out["overlay"] = {"seconds": round(time.perf_counter() - t, 3), "loaded": stats, "notes": overlay.notes}
            finally:
                s.close()
        has_overlay = out["overlay"] is not None
        for q in queries:
            rec: dict[str, Any] = {"id": q.id, "hops": q.hops, "overlay": q.overlay}
            if q.overlay and not has_overlay:
                out["queries"].append({**rec, "skipped": "needs overlay"})
                continue
            p = params_for(q, params)
            t = time.perf_counter()
            s = backend.open(task, read_only=True, timeout_s=timeout_s)
            rec["open_ms"] = round((time.perf_counter() - t) * 1000, 2)
            try:
                first = s.run(q.cypher, p)
                rec.update(cold_ms=round(first.ms, 2), rows=len(first.rows), hash=result_hash(first.columns, first.rows),
                           columns=first.columns, sample=first.rows[:3])
                if first.error:
                    rec["error"] = first.error
                else:
                    times = [s.run(q.cypher, p).ms for _ in range(warm)]
                    if times:
                        rec.update(warm_median_ms=round(statistics.median(times), 2), warm_min_ms=round(min(times), 2))
            finally:
                s.close()
            out["queries"].append(rec)
    out["peak_rss_mb"] = peak_rss_mb()
    return out


def save(result: dict[str, Any], results_dir: Path = RESULTS) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    stamp = result["started_utc"].replace(":", "").replace("-", "")
    p = results_dir / f"bench-{result['backend']}-{stamp}.json"
    p.write_text(json.dumps(result, indent=2, default=str) + "\n")
    return p


def table(result: dict[str, Any]) -> str:
    lines = [f"{'query':32} {'hops':>4} {'rows':>6} {'cold ms':>9} {'warm ms':>9}  hash / note",
             "-" * 86]
    for q in result["queries"]:
        if "skipped" in q:
            note = q["skipped"]
            lines.append(f"{q['id']:32} {q['hops']:>4} {'':>6} {'':>9} {'':>9}  {note}")
            continue
        note = q.get("error") or q.get("hash", "")
        warm = q.get("warm_median_ms", "")
        lines.append(f"{q['id']:32} {q['hops']:>4} {q.get('rows', ''):>6} {q.get('cold_ms', ''):>9} {warm:>9}  {note}")
    return "\n".join(lines)
