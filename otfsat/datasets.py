"""Dataset register and polite downloader.

Every dataset records where it comes from, its terms and how often it changes. `fetch` writes the file to
`data/raw/<name>/` with a `manifest.json` (URL, UTC time, size, SHA-256), and refuses to download again before
the source's update interval has passed. CelesTrak asks for exactly this:
https://celestrak.org/usage-policy.php ("only download data once per update", stop on any non-200 response).
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Project root: data/ and results/ live here. OTFSAT_ROOT overrides it (the Docker image installs the package into
# site-packages, so the source location isn't the project root there).
ROOT = Path(os.environ.get("OTFSAT_ROOT") or Path(__file__).resolve().parent.parent)
RAW = ROOT / "data" / "raw"


@dataclass(frozen=True)
class Dataset:
    name: str
    url: str
    filename: str
    min_interval: timedelta
    terms: str
    docs: str
    status: str = "ready"  # "ready" = loader exists; "planned" = registered only


DATASETS: dict[str, Dataset] = {d.name: d for d in [
    Dataset(
        name="satcat",
        url="https://celestrak.org/pub/satcat.csv",
        filename="satcat.csv",
        min_interval=timedelta(hours=12),
        terms="No licence stated. CelesTrak usage policy applies (download once per update; SATCAT updates once or twice a day).",
        docs="https://celestrak.org/satcat/satcat-format.php",
    ),
    Dataset(
        name="socrates",
        url="https://celestrak.org/SOCRATES/sort-minRange.csv",
        filename="sort-minRange.csv",
        min_interval=timedelta(hours=14),
        terms="No licence stated. CelesTrak usage policy applies (SOCRATES Plus updates every 14+ hours).",
        docs="https://celestrak.org/SOCRATES/socrates-format.php",
    ),
    Dataset(
        name="shuttle-mal",
        url="https://ibiblio.org/apollo/Shuttle/Space%20Shuttle%20Malfunction%20Procedures.pdf",
        filename="JSC-48027-malfunction-procedures-rev-f.pdf",
        min_interval=timedelta(days=365),  # a 2004 document; it won't change
        terms="NASA JSC Flight Data File (JSC-48027, Generic Rev F, 2004). No copyright or distribution notice found "
              "in the text; a US Government work is not subject to US copyright (17 USC 105). Hosted by the "
              "ibiblio Virtual AGC archive. Rights: see README, Where the data lives.",
        docs="docs/04-fdir-prototype.md",
    ),
    Dataset(
        name="esa-adb",
        url="",
        filename="",
        min_interval=timedelta(days=365),
        terms="To check before download.",
        docs="ESA Anomaly Detection Benchmark (source URL to record)",
        status="planned",
    ),
    Dataset(
        name="nasa-eo-kg",
        url="",
        filename="",
        min_interval=timedelta(days=365),
        terms="To check before download.",
        docs="NASA Earth Observation Knowledge Graph, Neo4j export (source URL to record)",
        status="planned",
    ),
]}


def raw_path(name: str, raw_dir: Path = RAW) -> Path:
    d = DATASETS[name]
    return raw_dir / name / d.filename


def manifest(name: str, raw_dir: Path = RAW) -> dict | None:
    p = raw_dir / name / "manifest.json"
    return json.loads(p.read_text()) if p.exists() else None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def import_file(name: str, src: Path, raw_dir: Path = RAW) -> dict:
    """Register a file downloaded by hand. The manifest uses the file's modification time as the download time."""
    import shutil

    d = DATASETS[name]
    out = raw_path(name, raw_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, out)
    m = {
        "name": name,
        "url": d.url,
        "obtained": f"manual download, imported from {src.name}",
        "downloaded_utc": datetime.fromtimestamp(src.stat().st_mtime, timezone.utc).isoformat(timespec="seconds"),
        "bytes": out.stat().st_size,
        "sha256": sha256(out),
        "terms": d.terms,
    }
    (out.parent / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")
    return m


def fetch(name: str, raw_dir: Path = RAW, force: bool = False) -> dict:
    """Download one dataset unless a copy younger than its update interval exists. Returns the manifest."""
    import httpx

    d = DATASETS[name]
    if d.status != "ready" or not d.url:
        raise ValueError(f"{name} is registered but has no source URL or loader yet")
    old = manifest(name, raw_dir)
    if old and not force:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(old["downloaded_utc"])
        if age < d.min_interval:
            return {**old, "skipped": f"downloaded {age} ago; source updates every {d.min_interval} at most"}
    out = raw_path(name, raw_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".part")
    headers = {"User-Agent": "otfsat-research/0.0.1", "Accept-Encoding": "gzip, br"}
    with httpx.stream("GET", d.url, headers=headers, timeout=60, follow_redirects=False) as r:
        if r.status_code != 200:
            raise RuntimeError(f"{d.url} answered HTTP {r.status_code}; stopping (CelesTrak policy: stop on non-200)")
        with tmp.open("wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    tmp.replace(out)
    m = {
        "name": name,
        "url": d.url,
        "downloaded_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "bytes": out.stat().st_size,
        "sha256": sha256(out),
        "terms": d.terms,
    }
    (out.parent / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")
    return m
