"""Kuzu (embedded, on-disk columnar, Cypher) backend, the comparison engine.

Kuzu is schema-first: node and relationship tables are declared with typed columns before loading. This backend
infers column types from GraphData (plus `GraphData.declared`), creates tables on first use, adds columns with
ALTER TABLE when an overlay brings new properties, and bulk-loads with `COPY ... FROM <arrow table>`.

Facts this relies on, checked against kuzu 0.11.3 (the last release, 2025-10-10, so the project looks unmaintained):
- `COPY` from an in-memory Arrow table needs `importlib.util` imported first (a Kuzu bug: AttributeError otherwise).
- `COPY` into a relationship table fails on a missing endpoint, so rows are filtered against existing keys first.
- `sum()` returns `Decimal`. `plain()` turns it back into int/float so result hashes match Relate's.
- Read-only databases refuse writes, and `Connection.set_query_timeout(ms)` interrupts long queries.
- Kuzu runs queries on several threads by default; `max_threads` pins it, to separate parallelism from engine design.
"""
from __future__ import annotations

import importlib.util  # noqa: F401 - must be loaded before kuzu scans Arrow tables (see module docstring)
import time
from decimal import Decimal
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any

import kuzu
import pyarrow as pa

from ..model import GraphData
from . import Result, ident
from .relate_backend import plain as _plain

_TYPES = {bool: ("BOOL", pa.bool_()), int: ("INT64", pa.int64()), float: ("DOUBLE", pa.float64()),
          str: ("STRING", pa.string())}
_ARROW = {"BOOL": pa.bool_(), "BOOLEAN": pa.bool_(), "INT64": pa.int64(), "DOUBLE": pa.float64(), "STRING": pa.string()}


def plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return _plain(v)


def _infer(rows: list[dict[str, Any]], declared: dict[str, type] | None = None, skip: tuple[str, ...] = ()) -> dict[str, str]:
    """Column name -> Kuzu type. int and float in the same column become DOUBLE."""
    seen: dict[str, set[type]] = {}
    for r in rows:
        for k, v in r.items():
            if k not in skip:
                seen.setdefault(k, set()).add(bool if isinstance(v, bool) else type(v))
    for k, t in (declared or {}).items():
        seen.setdefault(k, set()).add(t)
    out = {}
    for k, ts in seen.items():
        if ts <= {int, float} and float in ts:
            out[k] = "DOUBLE"
        elif len(ts) == 1 and next(iter(ts)) in _TYPES:
            out[k] = _TYPES[next(iter(ts))][0]
        else:
            out[k] = "STRING"
    return out


class KuzuSession:
    def __init__(self, path: Path, read_only: bool, timeout_s: float | None, max_threads: int | None) -> None:
        self.db = kuzu.Database(str(path), read_only=read_only)
        self.conn = kuzu.Connection(self.db)
        if max_threads:
            self.conn.set_max_threads_for_exec(max_threads)
        if timeout_s:
            self.conn.set_query_timeout(int(timeout_s * 1000))

    def run(self, query: str, params: dict[str, Any] | None = None) -> Result:
        t = time.perf_counter()
        try:
            r = self.conn.execute(query, params or {})
            cols = r.get_column_names()
            rows = [[plain(v) for v in row] for row in r.get_all()]
            return Result(cols, rows, ms=(time.perf_counter() - t) * 1000)
        except Exception as e:  # noqa: BLE001
            return Result([], [], ms=(time.perf_counter() - t) * 1000, error=f"{type(e).__name__}: {str(e)[:300]}")

    def _q(self, query: str) -> list[list[Any]]:
        return self.conn.execute(query).get_all()

    def _tables(self) -> dict[str, str]:
        return {name: kind for _, name, kind, *_ in self._q("CALL show_tables() RETURN *")}

    def _columns(self, table: str) -> list[tuple[str, str, bool]]:
        """(name, type, is_primary_key) in table order."""
        return [(r[1], r[2], bool(r[4]) if isinstance(r[4], bool) else False)
                for r in self._q(f"CALL table_info('{ident(table)}') RETURN *")]

    def _ensure_table(self, kind: str, table: str, cols: dict[str, str], key: str | None = None,
                      pair: tuple[str, str] | None = None) -> list[str]:
        tables = self._tables()
        if table not in tables:
            body = ", ".join(f"{ident(c)} {t}" for c, t in cols.items())
            if kind == "NODE":
                self.conn.execute(f"CREATE NODE TABLE {ident(table)}({body}, PRIMARY KEY({ident(key)}))")
            else:
                sep = ", " if body else ""
                self.conn.execute(f"CREATE REL TABLE {ident(table)}(FROM {ident(pair[0])} TO {ident(pair[1])}{sep}{body})")
        else:
            have = {c for c, _, _ in self._columns(table)}
            for c, t in cols.items():
                if c not in have:
                    self.conn.execute(f"ALTER TABLE {ident(table)} ADD {ident(c)} {t}")
        return [c for c, _, _ in self._columns(table)]

    def _key_of(self, label: str) -> str:
        for name, _, pk in self._columns(label):
            if pk:
                return name
        raise ValueError(f"no primary key for {label}")

    def add(self, g: GraphData) -> dict[str, Any]:
        created_nodes, created_rels, missing = 0, 0, {}
        for label, key in g.keys.items():
            rows = g.nodes.get(label, [])
            cols = _infer(rows, g.declared.get(label))
            cols = {key: cols.pop(key, "INT64"), **cols}
            order = self._ensure_table("NODE", label, cols, key=key)
            types = {c: t for c, t, _ in self._columns(label)}
            if rows:
                tbl = pa.table({c: pa.array([r.get(c) for r in rows], _ARROW.get(types[c], pa.string())) for c in order})
                self.conn.execute(f"COPY {ident(label)} FROM tbl")
                created_nodes += len(rows)
        keys_cache: dict[str, set] = {}

        def existing(label: str) -> set:
            if label not in keys_cache:
                k = g.keys.get(label) or self._key_of(label)
                keys_cache[label] = {r[0] for r in self._q(f"MATCH (n:{ident(label)}) RETURN n.{ident(k)}")}
            return keys_cache[label]

        for b in g.rels:
            src_ok, dst_ok = existing(b.src_label), existing(b.dst_label)
            rows = [r for r in b.rows if r["src"] in src_ok and r["dst"] in dst_ok]
            if len(rows) != len(b.rows):
                missing[f"{b.src_label}-{b.type}->{b.dst_label}"] = len(b.rows) - len(rows)
            props = [r["props"] for r in rows]
            order = self._ensure_table("REL", b.type, _infer(props), pair=(b.src_label, b.dst_label))
            types = {c: t for c, t, _ in self._columns(b.type)}
            if rows:
                skt = _ARROW.get(dict((c, t) for c, t, _ in self._columns(b.src_label))[g.keys.get(b.src_label) or self._key_of(b.src_label)], pa.int64())
                dkt = _ARROW.get(dict((c, t) for c, t, _ in self._columns(b.dst_label))[g.keys.get(b.dst_label) or self._key_of(b.dst_label)], pa.int64())
                data = {"from": pa.array([r["src"] for r in rows], skt), "to": pa.array([r["dst"] for r in rows], dkt)}
                for c in order:
                    data[c] = pa.array([p.get(c) for p in props], _ARROW.get(types[c], pa.string()))
                tbl = pa.table(data)
                self.conn.execute(f"COPY {ident(b.type)} FROM tbl")
                created_rels += len(rows)
        return {"nodes_created": created_nodes, "relationships_created": created_rels,
                "relationships_missing_endpoint": missing}

    def close(self) -> None:
        self.conn.close()
        self.db.close()


class KuzuBackend:
    name = "kuzu"
    suffix = ".kuzu"

    def __init__(self, max_threads: int | None = None) -> None:
        self.max_threads = max_threads
        self.name = f"kuzu:{max_threads}" if max_threads else "kuzu"

    def version(self) -> str:
        return _pkg_version("kuzu")

    def build(self, g: GraphData, path: Path) -> dict[str, Any]:
        if path.exists():
            raise FileExistsError(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        s = self.open(path, read_only=False)
        try:
            return s.add(g)
        finally:
            s.close()

    def open(self, path: Path, read_only: bool = True, timeout_s: float | None = None) -> KuzuSession:
        return KuzuSession(path, read_only, timeout_s, self.max_threads)
