"""Graph engines behind one interface, so the same GraphData and query pack run on each.

A backend builds a store from GraphData and opens it for querying. Only Relate exists today. Kuzu, SQLite/DuckDB and
networkx go here next, each with its own `build` and `open`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..model import GraphData

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def ident(name: str) -> str:
    """Labels, types and keys are spliced into queries, so only plain identifiers are allowed."""
    if not _IDENT.match(name):
        raise ValueError(f"not a plain identifier: {name!r}")
    return name


@dataclass
class Result:
    columns: list[str]
    rows: list[list[Any]]
    ms: float = 0.0
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class Session(Protocol):
    def run(self, query: str, params: dict[str, Any] | None = None) -> Result: ...
    def add(self, g: GraphData) -> dict[str, Any]: ...
    def close(self) -> None: ...


class Backend(Protocol):
    name: str
    suffix: str  # store file extension

    def build(self, g: GraphData, path: Path) -> dict[str, Any]: ...
    def open(self, path: Path, read_only: bool = True, timeout_s: float | None = None) -> Session: ...
    def version(self) -> str: ...


def get(name: str) -> Backend:
    if name == "relate":
        from .relate_backend import RelateBackend

        return RelateBackend()
    raise ValueError(f"unknown backend {name!r} (available: relate)")
