"""Freeze questions.jsonl: each question, its type, reference Cypher, gold answer (from the graph) and pages.

    python experiments/llm-arms/build_questions.py
"""
import json
from pathlib import Path

import relate

ROOT = Path(__file__).resolve().parents[2]
STORE = ROOT / "data/graphs/fdir-master.rl"
OUT = Path(__file__).with_name("questions.jsonl")

# (id, type, question, reference Cypher returning `answer` and `pages`)
Q = [
    ("q01", "lookup", "On which page of the bus-loss tables is 'FC1 pH Snsr' listed as equipment lost with bus AC1 A?",
     "MATCH (:Bus {name:'AC1 A'})-[r:POWERS]->(:Equipment {name:'FC1 pH Snsr'}) RETURN r.page_label AS answer, r.page_label AS pages"),
    ("q02", "lookup", "What is the SSR number of the bus-loss table for MNB DA2?",
     "MATCH (b:Bus {name:'MNB DA2'}) OPTIONAL MATCH (b)-[r:INDICATES]->() RETURN b.ssr AS answer, min(r.page_label) AS pages"),
    ("q03", "lookup", "Which equipment does the AC2 MMC2 bus-loss table list as lost?",
     "MATCH (:Bus {name:'AC2 MMC2'})-[r:POWERS]->(e:Equipment) RETURN e.name AS answer, r.page_label AS pages"),
    ("q04", "lookup", "Which crew indications does the AC2 MMC2 bus-loss table list (unconditional only)?",
     "MATCH (:Bus {name:'AC2 MMC2'})-[r:INDICATES]->(i:Indication) RETURN i.text AS answer, r.page_label AS pages"),
    ("q05", "count", "How many distinct equipment items does the AC2 bus-loss table list as lost?",
     "MATCH (:Bus {name:'AC2'})-[r:POWERS]->(e:Equipment) RETURN count(DISTINCT e) AS answer, collect(DISTINCT r.page_label) AS pages"),
    ("q06", "count", "How many bus-loss tables (tables with an SSR number) list no unconditional crew indication at all?",
     "MATCH (b:Bus) WHERE b.has_ssr AND NOT (b)-[:INDICATES]->() RETURN count(b) AS answer, [] AS pages"),
    ("q07", "count", "Which bus loss lists the most unconditional crew indications?",
     "MATCH (b:Bus)-[r:INDICATES]->(i:Indication) WITH b, count(i) AS n, collect(DISTINCT r.page_label) AS p ORDER BY n DESC LIMIT 1 RETURN b.name AS answer, p AS pages"),
    ("q08", "comparison", "Which equipment items are listed as lost under both the AC2 MMC2 and the MNB MMC2 bus-loss tables?",
     "MATCH (:Bus {name:'AC2 MMC2'})-[r:POWERS]->(e:Equipment)<-[:POWERS]-(:Bus {name:'MNB MMC2'}) RETURN DISTINCT e.name AS answer, r.page_label AS pages"),
    ("q09", "comparison", "Which crew indications (by signal) do the AC2 and MNB DA2 bus-loss tables have in common?",
     "MATCH (:Bus {name:'AC2'})-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) MATCH (:Bus {name:'MNB DA2'})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s) RETURN DISTINCT s.name AS answer, r.page_label AS pages"),
    ("q10", "chain", "According to the bus-loss table titles, which buses are taken down directly when MNA FPC1 is lost?",
     "MATCH (:Bus {name:'MNA FPC1'})-[r:SUPPLIES]->(d:Bus) RETURN d.name AS answer, r.page_label AS pages"),
    ("q11", "chain", "Give the bus names, in order, along the shortest stated supply chain from MNA DA1 to AC1 MMC1.",
     "MATCH p = SHORTEST 1 (:Bus {name:'MNA DA1'})-[:SUPPLIES]->+(:Bus {name:'AC1 MMC1'}) UNWIND nodes(p) AS n RETURN n.name AS answer, [r IN relationships(p) | r.page_label] AS pages"),
    ("q12", "chain", "Which buses directly supply (take down when lost) the AC1 bus, according to the tables?",
     "MATCH (u:Bus)-[r:SUPPLIES]->(:Bus {name:'AC1'}) RETURN u.name AS answer, r.page_label AS pages"),
    ("q13", "cross-table", "Which bus losses list a 'HYD QTY 2' indication unconditionally?",
     "MATCH (b:Bus)-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(:Signal {name:'HYD QTY 2'}) RETURN DISTINCT b.name AS answer, r.page_label AS pages"),
    ("q14", "cross-table", "Which bus losses list the 'C/W H2O LOOP' caution light unconditionally?",
     "MATCH (b:Bus)-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(:Signal {name:'C/W H2O LOOP'}) RETURN DISTINCT b.name AS answer, r.page_label AS pages"),
    ("q15", "cross-table", "Which buses feed the control bus CNTLAB1?",
     "MATCH (b:Bus)-[r:FEEDS]->(:Bus {name:'CNTLAB1'}) RETURN b.name AS answer, r.page_label AS pages"),
]


def build(questions: list, out: Path, ordered: set[str]) -> None:
    db = relate.connect(str(STORE), read_only=True)
    with out.open("w") as f:
        for qid, kind, text, cypher in questions:
            rows = db.execute(cypher).fetchall()
            gold = [r["answer"] for r in rows] if qid in ordered else \
                sorted({r["answer"] for r in rows if r["answer"] is not None}, key=str)
            pages = set()
            for r in rows:
                p = r["pages"]
                pages.update(p if isinstance(p, list) else [p] if p else [])
            assert gold, f"{qid}: empty gold"
            f.write(json.dumps({"id": qid, "type": kind, "question": text, "reference_cypher": cypher,
                                "gold": gold, "ordered": qid in ordered, "pages": sorted(pages)}, ensure_ascii=False) + "\n")
            print(f"{qid} {kind:11} n={len(gold):2} pages={sorted(pages)[:3]} gold={gold[:4]}")
    db.close()


if __name__ == "__main__":
    build(Q, OUT, {"q11"})
