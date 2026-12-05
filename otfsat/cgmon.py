"""Container resource monitor: the kernel's own accounting (cgroup v2), independent of our in-process numbers.

    python -m otfsat.cgmon --out FILE [--interval 0.05] -- COMMAND ...     (inside a container)
    python -m otfsat.cgmon slice CGROUP.json RESULT.json ...               (anywhere: per-phase view)

Runs COMMAND, samples the container's cgroup every `interval` seconds until it exits, and writes:
- `memory.current` (all memory charged to the container, page cache included), and from `memory.stat` the `anon`
  part (process heap: what the engines actually allocate) and the `file` part (page cache: store files and CSVs read).
- `memory.peak` (kernel-tracked peak of `memory.current`; sampling can miss short spikes, this can't),
  `memory.max` and `cpu.max` (the limits), and `memory.events` `oom_kill` count.
- `cpu.stat` `usage_usec` (CPU time of everything in the container), so cores = delta CPU / delta wall.

Inside a container the cgroup is the container. Everything in it is counted: the bench's orchestrating parent
process and each phase's child process. `slice` uses the phase timestamps the bench records to report, per phase,
the peak anon memory and its rise above the level at phase start (≈ the phase's child), plus average cores.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

CG = Path("/sys/fs/cgroup")
MB = 1 << 20


def _read(name: str) -> str | None:
    try:
        return (CG / name).read_text().strip()
    except OSError:
        return None


def _kv(name: str) -> dict[str, int]:
    out = {}
    for line in (_read(name) or "").splitlines():
        k, _, v = line.partition(" ")
        if v.isdigit():
            out[k] = int(v)
    return out


def sample() -> tuple[float, int, int, int, int]:
    st = _kv("memory.stat")
    return (time.time(), int(_read("memory.current") or 0), st.get("anon", 0), st.get("file", 0),
            _kv("cpu.stat").get("usage_usec", 0))


def monitor(cmd: list[str], out: Path, interval: float) -> int:
    if _read("memory.current") is None:
        sys.exit("no cgroup v2 files at /sys/fs/cgroup: run this inside a Linux container")
    samples: list[tuple] = [sample()]
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            samples.append(sample())
            stop.wait(interval)

    th = threading.Thread(target=loop, daemon=True)
    th.start()
    t0 = time.time()
    rc = subprocess.call(cmd)
    stop.set()
    th.join()
    samples.append(sample())
    wall = time.time() - t0
    cpu = (samples[-1][4] - samples[0][4]) / 1e6
    res = {
        "command": cmd, "exit_code": rc, "oom_killed": rc == 137 or _kv("memory.events").get("oom_kill", 0) > 0,
        "memory_events": _kv("memory.events"),
        "limits": {"memory_max": _read("memory.max"), "cpu_max": _read("cpu.max")},
        "wall_s": round(wall, 3), "cpu_s": round(cpu, 3), "cores": round(cpu / wall, 2) if wall else None,
        "memory_peak_mb": round(int(_read("memory.peak") or 0) / MB, 1) if _read("memory.peak") else None,
        "sampled_peak_current_mb": round(max(s[1] for s in samples) / MB, 1),
        "sampled_peak_anon_mb": round(max(s[2] for s in samples) / MB, 1),
        "sampled_peak_file_mb": round(max(s[3] for s in samples) / MB, 1),
        "interval_s": interval,
        "samples": [[round(s[0], 3), s[1], s[2], s[3], s[4]] for s in samples],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res) + "\n")
    return rc


def _phases(result: dict[str, Any]) -> list[tuple[str, dict]]:
    """(label, phase) pairs with timestamps, from a bench run, compare file or opencost file."""
    found = []
    runs = []
    if "groups" in result:
        for g in result["groups"].values():
            runs += g
    elif "runs" in result:
        runs = result["runs"]
    else:
        runs = [result]
    seen_builds = set()
    for i, r in enumerate(runs):
        name = f"{r.get('backend', '?')}#{i}"
        m = r.get("master") or {}
        if "t_start" in m and m["t_start"] not in seen_builds:  # the build appears in every repeat; count it once
            seen_builds.add(m["t_start"])
            found.append((f"{r.get('backend', '?')} build", m))
        for pname, p in (r.get("phases") or {}).items():
            if isinstance(p, dict) and "t_start" in p:
                found.append((f"{name} {pname}", p))
        for strat in ("full", "subgraph"):
            if isinstance(r.get(strat), dict) and "t_start" in r[strat]:
                found.append((f"{name} {r.get('series', '')} {strat}", r[strat]))
    return found


def slice_phases(cg: dict[str, Any], result: dict[str, Any]) -> list[dict[str, Any]]:
    samples = cg["samples"]
    out = []
    for label, p in _phases(result):
        win = [s for s in samples if p["t_start"] <= s[0] <= p["t_end"]]
        before = [s for s in samples if s[0] <= p["t_start"]]
        if len(win) < 2 or not before:
            out.append({"phase": label, "note": "too few samples"})
            continue
        base = before[-1]
        dt, dcpu = win[-1][0] - win[0][0], (win[-1][4] - win[0][4]) / 1e6
        out.append({
            "phase": label, "samples": len(win), "wall_s": round(p["t_end"] - p["t_start"], 2),
            "anon_peak_mb": round(max(s[2] for s in win) / MB, 1),
            "anon_rise_mb": round((max(s[2] for s in win) - base[2]) / MB, 1),
            "current_peak_mb": round(max(s[1] for s in win) / MB, 1),
            "cores": round(dcpu / dt, 2) if dt > 0 else None,
            "in_process": {"engine_peak_mb": p.get("memory", {}).get("engine_peak_mb"),
                           "peak_mb": p.get("memory", {}).get("peak_mb"), "cores": p.get("cores")},
        })
    return out


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "slice":
        ap = argparse.ArgumentParser(prog="otfsat.cgmon slice")
        ap.add_argument("cgroup")
        ap.add_argument("results", nargs="+")
        a = ap.parse_args(argv[1:])
        cg = json.loads(Path(a.cgroup).read_text())
        print(f"container: exit {cg['exit_code']} · oom {cg['oom_killed']} · limits {cg['limits']} · "
              f"{cg['wall_s']} s · {cg['cores']} cores avg · memory.peak {cg['memory_peak_mb']} MB · "
              f"sampled peak anon {cg['sampled_peak_anon_mb']} MB, page cache {cg['sampled_peak_file_mb']} MB")
        print(f"{'phase':34} {'anon peak':>10} {'anon rise':>10} {'cores':>6} | {'in-process peak':>15} {'engine':>7} {'cores':>6}")
        for f in a.results:
            for row in slice_phases(cg, json.loads(Path(f).read_text())):
                if "note" in row:
                    print(f"{row['phase']:34} {row['note']}")
                    continue
                ip = row["in_process"]
                print(f"{row['phase']:34} {row['anon_peak_mb']:>10} {row['anon_rise_mb']:>10} {row['cores']!s:>6} | "
                      f"{ip['peak_mb']!s:>15} {ip['engine_peak_mb']!s:>7} {ip['cores']!s:>6}")
        return 0
    if "--" not in argv:
        sys.exit("usage: python -m otfsat.cgmon --out FILE [--interval S] -- COMMAND ...")
    i = argv.index("--")
    ap = argparse.ArgumentParser(prog="otfsat.cgmon")
    ap.add_argument("--out", required=True)
    ap.add_argument("--interval", type=float, default=0.05)
    a = ap.parse_args(argv[:i])
    return monitor(argv[i + 1:], Path(a.out), a.interval)


if __name__ == "__main__":
    raise SystemExit(main())
