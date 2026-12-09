"""Relate (embedded, in-memory, single `.rl` file) backend.

Facts this relies on, checked against relate-db 1.5.0 (see docs/findings.md):
- `relate.connect(path, read_only=True)` refuses writes.
- A second connection can't open a store while a writer holds it ("storage locked").
- `Connection.statement_timeout` cancels long statements and keeps the connection usable.
- Connections are bound to the thread that opened them.
"""
from __future__ import annotations

import math
import time
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any

import relate

from ..model import GraphData
from . import Result, ident

BATCH = 5000


def plain(v: Any) -> Any:
    """Relate values -> JSON-friendly Python values, so results compare across backends."""
    if v is None or isinstance(v, (bool, str, int)):
        return v
    if isinstance(v, float):
        return None if math.isnan(v) else v
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def _chunks(rows: list, n: int = BATCH):
    for i in range(0, len(rows), n):
        yield rows[i:i + n]


class RelateSession:
    def __init__(self, path: Path, read_only: bool, timeout_s: float | None) -> None:
        self.db = relate.connect(str(path), read_only=read_only)
        if timeout_s:
            self.db.statement_timeout = timeout_s

    def run(self, query: str, params: dict[str, Any] | None = None) -> Result:
        t = time.perf_counter()
        try:
            cur = self.db.execute(query, params or {})
            cols = list(cur.columns or [])
            rows = [[plain(rec[c]) for c in cols] for rec in cur.fetchall()]
            return Result(cols, rows, ms=(time.perf_counter() - t) * 1000)
        except Exception as e:  # noqa: BLE001 - every engine error becomes a result, so a bench run continues
            return Result([], [], ms=(time.perf_counter() - t) * 1000, error=f"{type(e).__name__}: {str(e)[:300]}")

    def _exec(self, query: str, params: dict[str, Any]) -> int:
        rows = self.db.execute(query, params).fetchall()
        return int(next(iter(rows[0].values()))) if rows else 0

    def add(self, g: GraphData) -> dict[str, Any]:
        """Create GraphData's nodes and relationships. Endpoints are matched on key properties."""
        created_nodes, created_rels, missing = 0, 0, {}
        # Explicit property maps, not `SET n = r`: on 71k catalogue objects that is 1.7 s instead of 6.5 s
        # (relate-db 1.5.0, docs/findings.md). A key missing from a row evaluates to null, and null isn't stored.
        for label, rows in g.nodes.items():
            props = _props_map(rows, "r")
            for chunk in _chunks(rows):
                created_nodes += self._exec(f"UNWIND $rows AS r CREATE (n:{ident(label)} {props}) RETURN count(n)",
                                            {"rows": chunk})
        # Constraints after the nodes (cheaper than maintaining them row by row), before the relationships,
        # whose endpoint MATCHes need the index. A duplicate key makes constraint creation fail.
        for label, key in g.keys.items():
            self.db.execute(f"CREATE CONSTRAINT {ident(label.lower())}_{ident(key)} IF NOT EXISTS "
                            f"FOR (n:{ident(label)}) REQUIRE n.{ident(key)} IS UNIQUE").consume()
        for b in g.rels:
            sk, dk = ident(g.keys.get(b.src_label) or _key_of(self, b.src_label)), ident(g.keys.get(b.dst_label) or _key_of(self, b.dst_label))
            props = _props_map([r["props"] for r in b.rows], "r.props")
            q = (f"UNWIND $rows AS r MATCH (a:{ident(b.src_label)} {{{sk}: r.src}}) "
                 f"MATCH (z:{ident(b.dst_label)} {{{dk}: r.dst}}) "
                 f"CREATE (a)-[x:{ident(b.type)} {props}]->(z) RETURN count(x)")
            n = sum(self._exec(q, {"rows": chunk}) for chunk in _chunks(b.rows))
            created_rels += n
            if n != len(b.rows):
                missing[f"{b.src_label}-{b.type}->{b.dst_label}"] = len(b.rows) - n
        for name, (label, props) in g.fulltext.items():  # BM25 word search over these properties (SEARCH clause)
            on = ", ".join(f"n.{ident(k)}" for k in props)
            self.db.execute(f"CREATE FULLTEXT INDEX {ident(name)} IF NOT EXISTS FOR (n:{ident(label)}) ON EACH [{on}]").consume()
        return {"nodes_created": created_nodes, "relationships_created": created_rels,
                "relationships_missing_endpoint": missing}

    def close(self) -> None:
        self.db.close()


def _props_map(rows: list[dict[str, Any]], var: str) -> str:
    """`{a: r.a, b: r.b}` over every key any row has ("" when there are none)."""
    keys = sorted({k for r in rows for k in r})
    return "{" + ", ".join(f"{ident(k)}: {var}.{ident(k)}" for k in keys) + "}" if keys else ""


def _key_of(session: RelateSession, label: str) -> str:
    """Key property of a label that's already in the store (overlays reference master labels)."""
    for row in session.db.execute("SHOW CONSTRAINTS").fetchall():
        if (row.get("labelsOrTypes") or [None])[0] == label and row.get("properties"):
            return row["properties"][0]
    raise ValueError(f"no key constraint for label {label} in the store")


class RelateBackend:
    name = "relate"
    suffix = ".rl"

    def version(self) -> str:
        return _pkg_version("relate-db")

    def build(self, g: GraphData, path: Path) -> dict[str, Any]:
        if path.exists():
            raise FileExistsError(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        s = RelateSession(path, read_only=False, timeout_s=None)
        try:
            stats = s.add(g)
        finally:
            s.close()
        return stats

    def open(self, path: Path, read_only: bool = True, timeout_s: float | None = None) -> RelateSession:
        return RelateSession(path, read_only, timeout_s)
