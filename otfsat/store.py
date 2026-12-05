"""Immutable master stores and disposable task copies (baseline §4, rule 1).

    build_master(...)            -> data/graphs/<name><suffix> + <name>.manifest.json (checksum, counts, notes)
    with task_copy(master) as p: -> data/tasks/task-<id><suffix>, deleted on exit

`task_copy` checks the master's checksum before copying and again afterwards, and raises if it changed. Anything a
task writes (overlays, LLM writes) lands only in the copy.
"""
from __future__ import annotations

import json
import shutil
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .backends import Backend
from .datasets import ROOT, sha256
from .model import GraphData

GRAPHS = ROOT / "data" / "graphs"
TASKS = ROOT / "data" / "tasks"


class MasterChanged(RuntimeError):
    pass


def manifest_path(master: Path) -> Path:
    return master.with_name(master.name + ".manifest.json")  # ssa-master.rl.manifest.json, one per engine


def build_master(g: GraphData, path: Path, backend: Backend, force: bool = False) -> dict:
    if path.exists():
        if not force:
            raise FileExistsError(f"{path} exists; masters are immutable (use --force to replace it)")
        path.unlink()
    t = time.perf_counter()
    stats = backend.build(g, path)
    m = {
        "path": path.name,
        "backend": backend.name,
        "backend_version": backend.version(),
        "built_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "build_seconds": round(time.perf_counter() - t, 3),
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
        "input": g.counts(),
        "loaded": stats,
        "notes": g.notes,
    }
    manifest_path(path).write_text(json.dumps(m, indent=2) + "\n")
    return m


def verify_master(master: Path) -> dict:
    m = json.loads(manifest_path(master).read_text())
    actual = sha256(master)
    if actual != m["sha256"]:
        raise MasterChanged(f"{master} checksum {actual[:12]} != manifest {m['sha256'][:12]}")
    return m


@contextmanager
def task_copy(master: Path, tasks_dir: Path | None = None, task_id: str | None = None, keep: bool = False) -> Iterator[Path]:
    verify_master(master)
    tasks_dir = tasks_dir or TASKS  # read at call time, so tests can redirect it
    tasks_dir.mkdir(parents=True, exist_ok=True)
    copy = tasks_dir / f"task-{task_id or uuid.uuid4().hex[:8]}{master.suffix}"
    shutil.copy2(master, copy)
    try:
        yield copy
    finally:
        if not keep:
            copy.unlink(missing_ok=True)
        verify_master(master)
