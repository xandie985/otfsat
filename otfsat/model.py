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

    def counts(self) -> dict[str, Any]:
        return {
            "nodes": {label: len(rows) for label, rows in self.nodes.items()},
            "relationships": {f"{b.src_label}-{b.type}->{b.dst_label}": len(b.rows) for b in self.rels},
        }
