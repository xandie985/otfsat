"""otfsat command line.

    otfsat datasets                        list registered datasets and what's downloaded
    otfsat fetch satcat|socrates|shuttle-mal   download one (respects the source's update interval)
    otfsat import satcat|socrates FILE     register a file you downloaded yourself
    otfsat [--backend B] build             SATCAT -> immutable master for engine B + manifest
    otfsat queries                         list the SSA query pack
    otfsat [--backend B] bench             task copy + SOCRATES overlay + query pack -> timings and result hashes
    otfsat compare --backends relate,kuzu  bench each engine N times (--repeat), isolated processes, side by side
    otfsat report FILE...                  re-render saved results side by side (e.g. from separate containers)
    otfsat [--backend B] opencost          full task copy vs extracted task subgraph, for one series
    otfsat [--backend B] query "CYPHER"    one ad-hoc read-only query on a task copy
    otfsat [--backend B] fdir build        Shuttle bus-loss tables (PDF) -> fdir master for engine B
    otfsat fdir eval --backends relate,kuzu   alarms -> root-cause bus: top-1/top-3, latency, memory, agreement

Engines: relate (default), kuzu, kuzu:<threads>. Each engine has its own master: data/graphs/ssa-master<suffix>.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import bench, datasets, store
from .backends import get as get_backend
from .queries.ssa import PACK


def default_master(backend: str) -> Path:
    return store.GRAPHS / f"ssa-master{get_backend(backend).suffix}"


def _param(s: str) -> tuple[str, Any]:
    k, _, v = s.partition("=")
    try:
        return k, json.loads(v)
    except json.JSONDecodeError:
        return k, v


def _overlay_path(a, required: bool = False) -> Path | None:
    if getattr(a, "no_overlay", False):
        return None
    p = Path(a.socrates) if a.socrates else datasets.raw_path("socrates")
    if p.exists():
        return p
    if a.socrates or required:
        sys.exit(f"overlay file not found: {p} (run `otfsat fetch socrates` or pass --socrates)")
    print(f"note: {p} not found, running without overlay", file=sys.stderr)
    return None


def _satcat_path(a) -> Path:
    p = Path(a.satcat) if getattr(a, "satcat", None) else datasets.raw_path("satcat")
    if not p.exists():
        sys.exit(f"SATCAT file not found: {p} (run `otfsat fetch satcat` or pass --satcat)")
    return p


def cmd_datasets(a) -> int:
    for d in datasets.DATASETS.values():
        m = datasets.manifest(d.name)
        have = f"downloaded {m['downloaded_utc']} ({m['bytes']:,} B)" if m else "not downloaded"
        print(f"{d.name:12} {d.status:8} {have}\n{'':12} {d.url or d.docs}\n{'':12} terms: {d.terms}")
    return 0


def cmd_fetch(a) -> int:
    print(json.dumps(datasets.fetch(a.name, force=a.force), indent=2))
    return 0


def cmd_import(a) -> int:
    print(json.dumps(datasets.import_file(a.name, Path(a.path)), indent=2))
    return 0


def cmd_build(a) -> int:
    out = Path(a.out) if a.out else default_master(a.backend)
    if out.exists() and not a.force:
        raise FileExistsError(f"{out} exists; masters are immutable (use --force to replace it)")
    m = bench.in_child(bench.phase_build, a.backend, str(_satcat_path(a)), str(out), a.force, a.min_series,
                       isolate=not a.in_process)
    print(json.dumps({k: m.get(k) for k in ("path", "backend", "backend_version", "bytes", "parse_seconds",
                                             "build_seconds", "memory", "loaded", "notes")}, indent=2))
    return 0


def cmd_queries(a) -> int:
    for q in PACK:
        extra = f"  [variants: {', '.join(q.variants)}]" if q.variants else ""
        print(f"{q.id:32} hops={q.hops} overlay={'yes' if q.overlay else 'no ':3}  {q.question}{extra}")
    return 0


def _bench_one(a, backend: str) -> dict:
    qs = [q for q in PACK if not a.only or q.id in a.only]
    master = Path(a.master) if a.master else default_master(backend)
    return bench.run(backend, master, qs, overlay_path=_overlay_path(a), warm=a.warm, timeout_s=a.timeout,
                     params=dict(_param(p) for p in a.param), keep_task=a.keep_task, isolate=not a.in_process)


def cmd_bench(a) -> int:
    r = _bench_one(a, a.backend)
    path = bench.save(r)
    print(bench.table(r))
    print(f"saved {path}")
    return 1 if any(q.get("error") and not q.get("variant") for q in r["queries"]) and a.strict else 0


def cmd_compare(a) -> int:
    if a.master:
        sys.exit("compare uses each engine's default master; build them with `otfsat --backend <name> build`")
    names = a.backends.split(",")
    groups: dict[str, list[dict]] = {n: [] for n in names}
    for i in range(a.repeat):
        for name in names:  # interleave engines, so slow drift on the machine hits all of them alike
            print(f"repeat {i + 1}/{a.repeat}: {name} …", file=sys.stderr)
            groups[name].append(_bench_one(a, name))
    summary = bench.compare(list(groups.values()))
    first = groups[names[0]][0]
    out = {"started_utc": first["started_utc"], "backend": "+".join(names), "repeat": a.repeat,
           "groups": groups, "table": summary}
    path = bench.save(out, prefix="compare")
    print(summary)
    print(f"\nsaved {path}")
    return 0


def cmd_report(a) -> int:
    """Re-render saved compare results side by side (e.g. one file per engine from separate Docker containers)."""
    groups: list[list[dict]] = []
    for f in a.files:
        d = json.loads(Path(f).read_text())
        if "groups" in d:
            groups += list(d["groups"].values())
        elif "runs" in d:  # older single-repeat format
            groups += [[r] for r in d["runs"]]
        else:
            groups.append([d])
    print(bench.compare(groups))
    return 0


def cmd_opencost(a) -> int:
    from . import opencost

    master = Path(a.master) if a.master else default_master(a.backend)
    reports = []
    for series in a.series:
        r = opencost.run(a.backend, master, _satcat_path(a), _overlay_path(a, required=True), series,
                         isolate=not a.in_process)
        reports.append(r)
        print(opencost.report(r) + "\n")
    out = {"started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "backend": a.backend, "runs": reports}
    print(f"saved {bench.save(out, prefix='opencost')}")
    return 0 if all(all(r["same_answers"].values()) for r in reports) else 1


def cmd_query(a) -> int:
    backend = get_backend(a.backend)
    overlay = Path(a.socrates) if a.socrates else None
    master = Path(a.master) if a.master else default_master(a.backend)
    with store.task_copy(master) as task:
        if overlay:
            bench.phase_overlay(a.backend, str(task), str(overlay))
        s = backend.open(task, read_only=True, timeout_s=a.timeout)
        try:
            res = s.run(a.cypher, dict(_param(p) for p in a.param))
        finally:
            s.close()
    if res.error:
        print(res.error, file=sys.stderr)
        return 1
    print(json.dumps({"columns": res.columns, "rows": res.rows[: a.limit], "total_rows": len(res.rows),
                      "ms": round(res.ms, 2)}, indent=2, default=str))
    return 0


def cmd_fdir(a) -> int:
    from . import fdir

    if a.action == "build":
        pdf = Path(a.pdf) if a.pdf else datasets.raw_path("shuttle-mal")
        if not pdf.exists():
            sys.exit(f"PDF not found: {pdf} (run `otfsat fetch shuttle-mal` or pass --pdf)")
        out = Path(a.out) if a.out else fdir.default_master(a.backend)
        if out.exists() and not a.force:
            raise FileExistsError(f"{out} exists; masters are immutable (use --force to replace it)")
        m = bench.in_child(fdir.phase_build, a.backend, str(pdf), str(out), a.force, isolate=not a.in_process)
        print(json.dumps({k: m.get(k) for k in ("path", "backend", "backend_version", "bytes", "parse_seconds",
                                                 "build_seconds", "memory", "input", "loaded", "notes")}, indent=2))
        return 0
    names = a.backends.split(",")
    masters = {b: fdir.default_master(b) for b in names}
    missing = [str(p) for p in masters.values() if not p.exists()]
    if missing:
        sys.exit(f"no fdir master: {', '.join(missing)} (run `otfsat --backend B fdir build`)")
    r = fdir.run(names, masters, trials=a.trials, fracs=tuple(float(x) for x in a.frac.split(",")),
                 distractors=tuple(int(x) for x in a.distractors.split(",")), seed=a.seed, isolate=not a.in_process)
    r["started_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print(fdir.report(r))
    print(f"saved {bench.save(r, prefix='fdir')}")
    agree = [v for e in r["engines"].values() for k, d in e.items() if k.startswith("same_answers") for v in d.values()]
    return 0 if all(v == 1 for v in agree) and not any(e["n_errors"] for e in r["engines"].values()) else 1


def cmd_demo(a) -> int:
    from . import demo

    return demo.main(a.scenario, a.alarm, a.json, a.html, Path(a.store) if a.store else demo.MASTER, a.fail)


def cmd_cypher(a) -> int:
    """Free Cypher on the store, gated: Relate classifies it (EXPLAIN, nothing runs) and only reads go ahead."""
    import json as _json

    from . import demo
    from .copilot import Copilot

    params = {}
    for kv in a.param or []:
        k, _, v = kv.partition("=")
        params[k] = v
    with Copilot(Path(a.store) if a.store else demo.MASTER) as c:
        try:
            r = c.ask(a.statement, **params)
        except Exception as e:  # syntax or planning error, reported by classify before anything runs
            print(f"refused: {e}", file=sys.stderr)
            return 2
    if not r["allowed"]:
        print(f"refused before running: Relate classifies this statement as '{r['query_type']}' ({r['reason']}); "
              "this store is read-only.", file=sys.stderr)
        return 2
    print(_json.dumps(r["rows"], indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="otfsat", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="relate", help="relate, kuzu or kuzu:<threads>")
    ap.add_argument("--in-process", action="store_true", help="don't isolate phases in child processes (debugging)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("datasets").set_defaults(fn=cmd_datasets)
    ready = [d.name for d in datasets.DATASETS.values() if d.status == "ready"]

    p = sub.add_parser("fetch")
    p.add_argument("name", choices=ready)
    p.add_argument("--force", action="store_true", help="ignore the source's update interval")
    p.set_defaults(fn=cmd_fetch)

    p = sub.add_parser("import", help="register a file you downloaded yourself")
    p.add_argument("name", choices=ready)
    p.add_argument("path")
    p.set_defaults(fn=cmd_import)

    p = sub.add_parser("build")
    p.add_argument("--satcat", help="SATCAT CSV (default: data/raw/satcat/satcat.csv)")
    p.add_argument("--out", help="store path (default: data/graphs/ssa-master<suffix>)")
    p.add_argument("--min-series", type=int, default=10)
    p.add_argument("--force", action="store_true", help="replace an existing master")
    p.set_defaults(fn=cmd_build)

    sub.add_parser("queries").set_defaults(fn=cmd_queries)

    p = sub.add_parser("report", help="re-render saved compare/bench JSON files side by side")
    p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_report)

    for name, fn in (("bench", cmd_bench), ("compare", cmd_compare), ("opencost", cmd_opencost), ("query", cmd_query)):
        p = sub.add_parser(name)
        p.add_argument("--master", help="master store (default: data/graphs/ssa-master<suffix>)")
        p.add_argument("--socrates", help="SOCRATES CSV (default: data/raw/socrates/sort-minRange.csv)")
        p.add_argument("-p", "--param", action="append", default=[], help="query parameter k=v (v parsed as JSON)")
        p.add_argument("--timeout", type=float, default=30.0, help="per-statement timeout, seconds")
        p.set_defaults(fn=fn)
        if name in ("bench", "compare"):
            p.add_argument("--no-overlay", action="store_true")
            p.add_argument("--warm", type=int, default=5)
            p.add_argument("--only", nargs="*", help="query ids to run")
            p.add_argument("--keep-task", action="store_true", help="keep the task copy for inspection")
            p.add_argument("--strict", action="store_true", help="exit 1 if a reference query errors")
        if name == "compare":
            p.add_argument("--backends", default="relate,kuzu", help="comma-separated; the first is the reference")
            p.add_argument("--repeat", type=int, default=3, help="full bench runs per engine (medians and ranges)")
        if name == "opencost":
            p.add_argument("--satcat", help="SATCAT CSV (default: data/raw/satcat/satcat.csv)")
            p.add_argument("--series", nargs="+", default=["STARLINK", "ONEWEB"])
        if name == "query":
            p.add_argument("cypher")
            p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("demo", help="alarms -> root-cause bus -> next check -> equipment lost, on the committed store")
    p.add_argument("scenario", nargs="?", choices=["sts-93", "ac2", "mnb-da2", "one-alarm"], help="default: all four")
    p.add_argument("--alarm", action="append", help="your own alarm text (repeatable), e.g. --alarm 'hyd qty 2'")
    p.add_argument("--fail", action="append", metavar="BUS",
                   help="what-if: these buses fail (repeatable), e.g. --fail 'MNA DA1' --fail 'MNB DA2'")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--html", metavar="PATH", help="also write the diagnosis graph as an HTML page (needs [viz])")
    p.add_argument("--store", help="fault-graph store (default data/graphs/fdir-master.rl)")
    p.set_defaults(fn=cmd_demo)

    p = sub.add_parser("cypher", help="run read-only Cypher on the store; Relate's classify() refuses writes first")
    p.add_argument("statement")
    p.add_argument("--param", action="append", metavar="NAME=VALUE", help="statement parameter (repeatable)")
    p.add_argument("--store", help="fault-graph store (default data/graphs/fdir-master.rl)")
    p.set_defaults(fn=cmd_cypher)

    p = sub.add_parser("fdir", help="alarm -> root cause on the Shuttle bus-loss graph (docs/04-fdir-prototype.md)")
    p.add_argument("action", choices=["build", "eval"])
    p.add_argument("--pdf", help="Malfunction Procedures PDF (default: data/raw/shuttle-mal/...)")
    p.add_argument("--out", help="master path (default: data/graphs/fdir-master<suffix>)")
    p.add_argument("--force", action="store_true", help="replace an existing master")
    p.add_argument("--backends", default="relate,kuzu", help="eval: comma-separated; the first is the reference")
    p.add_argument("--trials", type=int, default=5, help="eval: observations per bus")
    p.add_argument("--frac", default="0.2,0.4,0.7", help="eval: shares of a bus's indications observed (comma list)")
    p.add_argument("--distractors", default="0,3,10", help="eval: indications of other buses mixed in (comma list)")
    p.add_argument("--seed", type=int, default=1)
    p.set_defaults(fn=cmd_fdir)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
