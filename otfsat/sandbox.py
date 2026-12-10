"""What-if inside a transaction that is always rolled back.

The copilot (copilot.py) only reads. Some questions are easier to ask of a changed graph, though: "MNA DA1 is down;
which bus explains the alarms that came on since?" Here the failure is written into the graph and propagated, the
diagnosis runs against that degraded state, and the transaction is rolled back:

    task copy of the master  ->  BEGIN  ->  SET failed buses lost, propagate (SUPPLIES, fully de-supplied FEEDS)
    ->  diagnose new alarms against the degraded state  ->  ROLLBACK  ->  same file hash; master verified

The master is never opened for writing (store.task_copy checks its checksum before and after). The propagation is the
same fixpoint as Copilot.whatif(), done with writes instead of a growing parameter list; a test checks they agree.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

from .store import task_copy

MARK_FAILED = """
MATCH (b:Bus) WHERE b.name IN $failed
SET b.lost = true, b.lost_round = 0, b.lost_basis = 'failed'
RETURN count(b) AS n"""

# One round: buses a lost bus SUPPLIES (as the book states) ...
PROPAGATE_SUPPLIES = """
MATCH (b:Bus)-[r:SUPPLIES]->(d:Bus) WHERE b.lost = true AND d.lost IS NULL
WITH d, min(b.name) AS via, min(r.basis) AS basis, min(r.page_label) AS page
SET d.lost = true, d.lost_round = $round, d.lost_via = via, d.lost_basis = basis, d.lost_page = page
RETURN count(d) AS n"""

# ... and fed buses whose every supply is now lost.
PROPAGATE_FEEDS = """
MATCH (t:Bus) WHERE t.lost IS NULL AND EXISTS { (t)<-[:FEEDS]-(:Bus) }
WITH t, [(t)<-[:FEEDS]-(x:Bus) | x] AS supplies
WHERE all(x IN supplies WHERE x.lost = true)
SET t.lost = true, t.lost_round = $round, t.lost_basis = 'all supplies lost',
    t.lost_via = reduce(s = '', x IN supplies | s + CASE s WHEN '' THEN '' ELSE ', ' END + x.name)
RETURN count(t) AS n"""

LOST = """
MATCH (b:Bus) WHERE b.lost = true
RETURN b.name AS bus, b.lost_round AS round, b.lost_basis AS basis, b.lost_via AS via, b.lost_page AS page
ORDER BY round, bus"""

# Alarms a lost bus already predicts are explained; the rest are new evidence.
SPLIT_ALARMS = """
UNWIND $obs AS o
OPTIONAL MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(l:Bus) WHERE l.lost = true
WITH o, collect(DISTINCT l.name) AS by
RETURN o AS signal, by ORDER BY signal"""

# Diagnosis against the degraded state: only buses still up are candidates, scored on the new alarms only.
DIAGNOSE_IN_STATE = """
UNWIND $fresh AS o
MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(b:Bus) WHERE b.lost IS NULL
WITH b, count(DISTINCT o) AS hit
MATCH (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
WITH b, hit, count(DISTINCT s) AS total
RETURN b.name AS bus, b.ssr AS ssr, hit, total, 2.0 * hit / ($n + total) AS score
ORDER BY score DESC, bus
LIMIT $k"""

STILL_MARKED = "MATCH (b:Bus) WHERE b.lost IS NOT NULL RETURN count(b) AS n"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def whatif_rollback(master: Path, failed: list[str], obs: list[str] | None = None, k: int = 5,
                    max_rounds: int = 10) -> dict[str, Any]:
    """Failed buses (+ optional observed signals) -> lost buses, and the diagnosis of the alarms the failure doesn't
    explain, computed inside a transaction on a task copy and rolled back. Returns the proof as well: the copy's hash
    before and after, and that no bus carries a `lost` mark once the transaction is gone."""
    import relate

    obs = sorted(set(obs or []))
    t0 = time.perf_counter()
    with task_copy(Path(master)) as copy:
        before = _sha(copy)
        db = relate.connect(str(copy))
        q = lambda st, **p: [dict(r) for r in db.execute(st, p).fetchall()]  # noqa: E731
        try:
            db.autocommit = False  # every statement below joins one transaction
            marked = q(MARK_FAILED, failed=failed)[0]["n"]
            if marked != len(set(failed)):
                known = {r["bus"] for r in q("MATCH (b:Bus) WHERE b.name IN $f RETURN b.name AS bus", f=failed)}
                raise ValueError(f"no such bus: {', '.join(sorted(set(failed) - known))}")
            rounds = 0
            for rnd in range(1, max_rounds + 1):
                n = q(PROPAGATE_SUPPLIES, round=rnd)[0]["n"] + q(PROPAGATE_FEEDS, round=rnd)[0]["n"]
                if not n:
                    break
                rounds = rnd
            lost = q(LOST)
            split = q(SPLIT_ALARMS, obs=obs) if obs else []
            fresh = [r["signal"] for r in split if not r["by"]]
            ranked = q(DIAGNOSE_IN_STATE, fresh=fresh, n=float(len(fresh)), k=k) if fresh else []
            for r in ranked:
                r["score"] = round(r["score"], 3)
        finally:
            db.rollback()
        marks_after = q(STILL_MARKED)[0]["n"]
        db.close()
        after = _sha(copy)
    return {
        "failed": failed, "rounds": rounds, "lost": lost,
        "explained": [r for r in split if r["by"]], "fresh": fresh, "candidates": ranked,
        "proof": {"copy_sha_before": before, "copy_sha_after": after, "unchanged": before == after,
                  "lost_marks_after_rollback": marks_after, "master_verified": True},
        "ms": round((time.perf_counter() - t0) * 1000, 1),
    }
