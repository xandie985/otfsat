"""CelesTrak SOCRATES Plus CSV -> close-approach overlay.

Format: https://celestrak.org/SOCRATES/socrates-format.php. SOCRATES screens active payloads (object 1) against the
full catalogue (object 2) with a 5 km threshold over 7 days, so each row becomes
    (:Object {norad_id: NORAD_CAT_ID_1})-[:CLOSE_APPROACH {...}]->(:Object {norad_id: NORAD_CAT_ID_2})

The overlay goes onto a task copy of the master, never onto the master itself.

Objects missing from the master (a newer catalogue entry, for example) are added as stub nodes with `stub: true`
and the name SOCRATES reports, so no conjunction is dropped silently. The count is in `notes`.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

from ..model import GraphData
from .satcat import _int, _num


def _name(v: str | None) -> str:
    """SOCRATES appends an operational-status marker to names: "STARLINK-32589 [+]". Drop it."""
    return re.sub(r"\s*\[[^\]]*\]\s*$", "", (v or "").strip())


def _tca(v: str | None) -> str | None:
    """SOCRATES doesn't document the TCA string format. Normalise "YYYY-MM-DD hh:mm:ss.sss" to ISO 'T' form."""
    v = (v or "").strip()
    return v.replace(" ", "T", 1) if v else None


def load(path: str | Path, known_norad_ids: set[int] | None = None) -> GraphData:
    g = GraphData()
    ca = g.rel_batch("CLOSE_APPROACH", "Object", "Object")
    stubs: dict[int, str] = {}
    skipped = 0
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            a, b = _int(row.get("NORAD_CAT_ID_1")), _int(row.get("NORAD_CAT_ID_2"))
            if a is None or b is None:
                skipped += 1
                continue
            for nid, col in ((a, "OBJECT_NAME_1"), (b, "OBJECT_NAME_2")):
                if known_norad_ids is not None and nid not in known_norad_ids:
                    stubs.setdefault(nid, _name(row.get(col)))
            ca.add(
                a, b,
                tca=_tca(row.get("TCA")),
                min_range_km=_num(row.get("TCA_RANGE")),
                rel_speed_kms=_num(row.get("TCA_RELATIVE_SPEED")),
                max_prob=_num(row.get("MAX_PROB")),
                dilution_km=_num(row.get("DILUTION")),
                dse_1=_num(row.get("DSE_1")),
                dse_2=_num(row.get("DSE_2")),
            )
    if stubs:
        g.add_nodes("Object", "norad_id", [{"norad_id": i, "name": n, "stub": True} for i, n in stubs.items()])
    g.notes.update({"source": str(path), "close_approaches": len(ca.rows), "stub_objects": len(stubs),
                    "rows_skipped": skipped})
    return g
