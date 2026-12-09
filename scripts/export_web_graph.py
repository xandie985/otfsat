"""Export the committed FDIR master graph (data/graphs/fdir-master.rl) for browser WASM.

Reads `data/graphs/fdir-master.rl` read-only and writes:
- `web/data/fdir.cypher.gz`: batched Cypher statements (nodes, constraints, relationships, fulltext indexes)
- `web/data/meta.json`: manifest metadata plus sorted bus and signal lists for UI autocomplete
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import relate

ROOT = Path(__file__).resolve().parent.parent
MASTER = ROOT / "data" / "graphs" / "fdir-master.rl"
MANIFEST = ROOT / "data" / "graphs" / "fdir-master.rl.manifest.json"
OUT_DIR = ROOT / "web" / "data"
BATCH = 400

NODE_KEYS: dict[str, str] = {
    "Bus": "name",
    "Equipment": "key",
    "Indication": "key",
    "Signal": "name",
}

REL_ENDPOINTS: dict[str, tuple[str, str, str, str]] = {
    "POWERS": ("Bus", "name", "Equipment", "key"),
    "INDICATES": ("Bus", "name", "Indication", "key"),
    "INDICATES_IF": ("Bus", "name", "Indication", "key"),
    "FEEDS": ("Bus", "name", "Bus", "name"),
    "SUPPLIES": ("Bus", "name", "Bus", "name"),
    "OF_SIGNAL": ("Indication", "key", "Signal", "name"),
}

FULLTEXT_INDEXES: dict[str, tuple[str, list[str]]] = {
    "signal_fts": ("Signal", ["name"]),
    "indication_fts": ("Indication", ["text"]),
    "equipment_fts": ("Equipment", ["name"]),
}


def _cypher_lit(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_cypher_lit(x) for x in v) + "]"
    if isinstance(v, dict):
        items = ", ".join(f"{k}: {_cypher_lit(val)}" for k, val in sorted(v.items()) if val is not None)
        return "{" + items + "}"
    raise TypeError(f"unsupported property type: {type(v)!r}")


def _chunks(rows: list[Any], n: int = BATCH):
    for i in range(0, len(rows), n):
        yield rows[i : i + n]


def export(master: Path = MASTER, manifest_path: Path = MANIFEST, out_dir: Path = OUT_DIR) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}

    db = relate.connect(str(master), read_only=True)
    stmts: list[str] = []
    buses: list[str] = []
    signals: list[str] = []

    try:
        for label, key_prop in NODE_KEYS.items():
            rows = [r["p"] for r in db.execute(f"MATCH (n:{label}) RETURN properties(n) AS p ORDER BY n.{key_prop}").fetchall()]
            if label == "Bus":
                buses = [r["name"] for r in rows]
            elif label == "Signal":
                signals = [r["name"] for r in rows]
            all_keys = sorted({k for r in rows for k in r})
            prop_tpl = "{" + ", ".join(f"{k}: r.{k}" for k in all_keys) + "}"
            for chunk in _chunks(rows):
                lit = "[" + ", ".join(_cypher_lit(r) for r in chunk) + "]"
                stmts.append(f"UNWIND {lit} AS r CREATE (:{label} {prop_tpl});")

        for label, key_prop in NODE_KEYS.items():
            cname = f"{label.lower()}_{key_prop}"
            stmts.append(f"CREATE CONSTRAINT {cname} IF NOT EXISTS FOR (n:{label}) REQUIRE n.{key_prop} IS UNIQUE;")

        for rel, (sl, sk, dl, dk) in REL_ENDPOINTS.items():
            rows = db.execute(
                f"MATCH (a:{sl})-[r:{rel}]->(b:{dl}) "
                f"RETURN a.{sk} AS src, b.{dk} AS dst, properties(r) AS p "
                f"ORDER BY src, dst"
            ).fetchall()
            all_keys = sorted({k for r in rows for k in r["p"]})
            prop_tpl = (" {" + ", ".join(f"{k}: r.p.{k}" for k in all_keys) + "}") if all_keys else ""
            for chunk in _chunks(rows):
                items = []
                for r in chunk:
                    if all_keys:
                        items.append(f"{{src: {_cypher_lit(r['src'])}, dst: {_cypher_lit(r['dst'])}, p: {_cypher_lit(r['p'])}}}")
                    else:
                        items.append(f"{{src: {_cypher_lit(r['src'])}, dst: {_cypher_lit(r['dst'])}}}")
                lit = "[" + ", ".join(items) + "]"
                stmts.append(
                    f"UNWIND {lit} AS r "
                    f"MATCH (a:{sl} {{{sk}: r.src}}), (b:{dl} {{{dk}: r.dst}}) "
                    f"CREATE (a)-[:{rel}{prop_tpl}]->(b);"
                )

        for idx_name, (label, props) in FULLTEXT_INDEXES.items():
            on = ", ".join(f"n.{p}" for p in props)
            stmts.append(f"CREATE FULLTEXT INDEX {idx_name} IF NOT EXISTS FOR (n:{label}) ON EACH [{on}];")
    finally:
        db.close()

    script = "\n".join(stmts) + "\n"
    gz_path = out_dir / "fdir.cypher.gz"
    with gzip.open(gz_path, "wb", compresslevel=9) as f:
        f.write(script.encode("utf-8"))

    meta = {
        "source": "NASA JSC-48027 Shuttle Malfunction Procedures, Generic Rev F (2004)",
        "master_sha256": manifest.get("sha256"),
        "relate_version": manifest.get("backend_version", "1.6.0"),
        "counts": manifest.get("input", {}),
        "statements": len(stmts),
        "cypher_bytes": len(script.encode("utf-8")),
        "gz_bytes": gz_path.stat().st_size,
        "buses": buses,
        "signals": signals,
    }
    meta_path = out_dir / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    return meta


if __name__ == "__main__":
    info = export()
    print(json.dumps({k: v for k, v in info.items() if k not in ("buses", "signals")}, indent=2))
