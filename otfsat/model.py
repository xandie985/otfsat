"""Backend-neutral graph data.

Loaders produce a `GraphData`; every backend (Relate today, others later) builds from the same object, so engine
comparisons start from identical input.

Conventions, chosen so the same data loads into engines with weaker type systems:
- Every node label has one key property, unique within the label.
- Property values are str, int, float or bool. `None` means "absent" and is dropped before loading.
- Dates and timestamps are ISO-8601 strings (`2026-12-05`, `2026-12-05T13:45:12.345`). They sort correctly as text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def clean(props: dict[str, Any]) -> dict[str, Any]:
    """Drop absent values so no backend stores an explicit null."""
    return {k: v for k, v in props.items() if v is not None and v != ""}


@dataclass
class RelBatch:
    """Relationships of one type between two labels, matched on each label's key property."""

    type: str
    src_label: str
    dst_label: str
    rows: list[dict[str, Any]] = field(default_factory=list)  # {"src": key, "dst": key, "props": {...}}

    def add(self, src: Any, dst: Any, **props: Any) -> None:
        self.rows.append({"src": src, "dst": dst, "props": clean(props)})


@dataclass
class GraphData:
    keys: dict[str, str] = field(default_factory=dict)  # label -> key property
    nodes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # label -> property maps
    rels: list[RelBatch] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)  # loader statistics and caveats, reported, not loaded
    # Properties a label may carry later (e.g. overlay stubs) though no row has them yet. Schema-first engines
    # (Kuzu) need them declared up front; schemaless ones (Relate) ignore this.
    declared: dict[str, dict[str, type]] = field(default_factory=dict)
    # Full-text indexes to create after loading: index name -> (label, [string properties]). Relate only for now.
    fulltext: dict[str, tuple[str, list[str]]] = field(default_factory=dict)

    def add_nodes(self, label: str, key: str, rows: list[dict[str, Any]]) -> None:
        if self.keys.setdefault(label, key) != key:
            raise ValueError(f"label {label} already keyed on {self.keys[label]}, not {key}")
        self.nodes.setdefault(label, []).extend(clean(r) for r in rows)

    def rel_batch(self, type: str, src_label: str, dst_label: str) -> RelBatch:
        for b in self.rels:
            if (b.type, b.src_label, b.dst_label) == (type, src_label, dst_label):
                return b
        b = RelBatch(type, src_label, dst_label)
        self.rels.append(b)
        return b

    def declare(self, label: str, **props: type) -> None:
        self.declared.setdefault(label, {}).update(props)

    def counts(self) -> dict[str, Any]:
        return {
            "nodes": {label: len(rows) for label, rows in self.nodes.items()},
            "relationships": {f"{b.src_label}-{b.type}->{b.dst_label}": len(b.rows) for b in self.rels},
        }


def edge_index(g: GraphData, follow: set[str]) -> dict[tuple[str, Any], list[tuple[RelBatch, dict]]]:
    """Outgoing-edge index for `subgraph`. A long-lived service builds it once and reuses it for every task."""
    out_edges: dict[tuple[str, Any], list[tuple[RelBatch, dict]]] = {}
    for b in g.rels:
        if b.type in follow:
            for r in b.rows:
                out_edges.setdefault((b.src_label, r["src"]), []).append((b, r))
    return out_edges


def subgraph(g: GraphData, seeds: dict[str, set], follow: set[str], depth: int, index=None) -> GraphData:
    """Cut a task graph out of a larger one.

    Keeps the seed nodes, then follows *outgoing* relationships whose type is in `follow`, up to `depth` steps, and
    keeps every node reached and every followed relationship. Declared properties carry over. Pass a prebuilt
    `edge_index(g, follow)` to keep its cost out of the per-task time.
    """
    out_edges = index if index is not None else edge_index(g, follow)
    keep: dict[str, set] = {label: set(keys) for label, keys in seeds.items()}
    kept_rels: dict[int, list[dict]] = {}
    frontier = [(label, k) for label, keys in seeds.items() for k in keys]
    for _ in range(depth):
        nxt = []
        for node in frontier:
            for b, r in out_edges.get(node, ()):
                kept_rels.setdefault(id(b), []).append(r)
                if r["dst"] not in keep.setdefault(b.dst_label, set()):
                    keep[b.dst_label].add(r["dst"])
                    nxt.append((b.dst_label, r["dst"]))
        frontier = nxt
    sub = GraphData(declared={k: dict(v) for k, v in g.declared.items()})
    for label, rows in g.nodes.items():
        key, wanted = g.keys[label], keep.get(label, set())
        sub.add_nodes(label, key, [r for r in rows if r.get(key) in wanted])
    for b in g.rels:
        rows = kept_rels.get(id(b))
        if rows:
            nb = sub.rel_batch(b.type, b.src_label, b.dst_label)
            seen = set()
            for r in rows:  # a relationship reached from two seeds is kept once
                if id(r) not in seen:
                    seen.add(id(r))
                    nb.rows.append(r)
    sub.notes = {"subgraph_of": g.notes.get("source"), "seeds": {k: len(v) for k, v in seeds.items()},
                 "follow": sorted(follow), "depth": depth}
    return sub
