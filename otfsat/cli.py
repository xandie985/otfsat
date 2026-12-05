"""otfsat command line.

    otfsat datasets                      list registered datasets and what's downloaded
    otfsat fetch satcat|socrates         download one (respects the source's update interval)
    otfsat build                         SATCAT -> immutable master graph + manifest
    otfsat queries                       list the SSA query pack
    otfsat bench [--no-overlay]          task copy + SOCRATES overlay + query pack -> timings and result hashes
    otfsat query "CYPHER" [-p k=v ...]   one ad-hoc read-only query on a task copy
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import bench, datasets, store
from .backends import get as get_backend
from .loaders import satcat, socrates
from .queries.ssa import PACK

DEFAULT_MASTER = store.GRAPHS / "ssa-master.rl"


def _param(s: str) -> tuple[str, Any]:
    k, _, v = s.partition("=")
    try:
        return k, json.loads(v)
    except json.JSONDecodeError:
        return k, v


def _overlay_loader(path: Path | None):
    if path is None:
        return None
    if not path.exists():
        sys.exit(f"overlay file not found: {path} (run `otfsat fetch socrates` or pass --socrates)")
    return lambda ids: socrates.load(path, known_norad_ids=ids)


def cmd_datasets(a) -> int:
    for d in datasets.DATASETS.values():
        m = datasets.manifest(d.name)
        have = f"downloaded {m['downloaded_utc']} ({m['bytes']:,} B)" if m else "not downloaded"
        print(f"{d.name:12} {d.status:8} {have}\n{'':12} {d.url or d.docs}\n{'':12} terms: {d.terms}")
    return 0


def cmd_fetch(a) -> int:
    print(json.dumps(datasets.fetch(a.name, force=a.force), indent=2))
    return 0


def cmd_build(a) -> int:
    src = Path(a.satcat) if a.satcat else datasets.raw_path("satcat")
    if not src.exists():
        sys.exit(f"SATCAT file not found: {src} (run `otfsat fetch satcat` or pass --satcat)")
    g = satcat.load(src, min_series=a.min_series)
    m = store.build_master(g, Path(a.out), get_backend(a.backend), force=a.force)
    print(json.dumps({k: m[k] for k in ("path", "bytes", "build_seconds", "sha256", "loaded", "notes")}, indent=2))
    return 0


def cmd_queries(a) -> int:
    for q in PACK:
        print(f"{q.id:32} hops={q.hops} overlay={'yes' if q.overlay else 'no ':3}  {q.question}")
    return 0


def cmd_bench(a) -> int:
    sock = None if a.no_overlay else Path(a.socrates) if a.socrates else datasets.raw_path("socrates")
    if sock is not None and not sock.exists() and not a.socrates:
        print(f"note: {sock} not found, running without overlay", file=sys.stderr)
        sock = None
    params = dict(_param(p) for p in a.param)
    qs = [q for q in PACK if not a.only or q.id in a.only]
    r = bench.run(get_backend(a.backend), Path(a.master), qs, overlay_loader=_overlay_loader(sock),
                  warm=a.warm, timeout_s=a.timeout, params=params, keep_task=a.keep_task)
    path = bench.save(r)
    print(bench.table(r))
    if r["overlay"]:
        print(f"\noverlay: {r['overlay']['loaded']} in {r['overlay']['seconds']} s")
    print(f"peak RSS {r['peak_rss_mb']} MB (whole process) · saved {path}")
    return 1 if any(q.get("error") for q in r["queries"]) else 0


def cmd_query(a) -> int:
    backend = get_backend(a.backend)
    loader = _overlay_loader(Path(a.socrates)) if a.socrates else None
    with store.task_copy(Path(a.master)) as task:
        if loader:
            s = backend.open(task, read_only=False)
            try:
                ids = {r[0] for r in s.run("MATCH (o:Object) RETURN o.norad_id").rows}
                s.add(loader(ids))
            finally:
                s.close()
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="otfsat", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="relate")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("datasets").set_defaults(fn=cmd_datasets)

    p = sub.add_parser("fetch")
    p.add_argument("name", choices=[d.name for d in datasets.DATASETS.values() if d.status == "ready"])
    p.add_argument("--force", action="store_true", help="ignore the source's update interval")
    p.set_defaults(fn=cmd_fetch)

    p = sub.add_parser("import", help="register a file you downloaded yourself")
    p.add_argument("name", choices=[d.name for d in datasets.DATASETS.values() if d.status == "ready"])
    p.add_argument("path")
    p.set_defaults(fn=lambda a: print(json.dumps(datasets.import_file(a.name, Path(a.path)), indent=2)) or 0)

    p = sub.add_parser("build")
    p.add_argument("--satcat", help="SATCAT CSV (default: data/raw/satcat/satcat.csv)")
    p.add_argument("--out", default=str(DEFAULT_MASTER))
    p.add_argument("--min-series", type=int, default=10)
    p.add_argument("--force", action="store_true", help="replace an existing master")
    p.set_defaults(fn=cmd_build)

    sub.add_parser("queries").set_defaults(fn=cmd_queries)

    for name, fn in (("bench", cmd_bench), ("query", cmd_query)):
        p = sub.add_parser(name)
        p.add_argument("--master", default=str(DEFAULT_MASTER))
        p.add_argument("--socrates", help="SOCRATES CSV (bench default: data/raw/socrates/sort-minRange.csv)")
        p.add_argument("-p", "--param", action="append", default=[], help="query parameter k=v (v parsed as JSON)")
        p.add_argument("--timeout", type=float, default=30.0, help="per-statement timeout, seconds")
        p.set_defaults(fn=fn)
        if name == "bench":
            p.add_argument("--no-overlay", action="store_true")
            p.add_argument("--warm", type=int, default=5)
            p.add_argument("--only", nargs="*", help="query ids to run")
            p.add_argument("--keep-task", action="store_true", help="keep the task copy for inspection")
        else:
            p.add_argument("cypher")
            p.add_argument("--limit", type=int, default=20)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
