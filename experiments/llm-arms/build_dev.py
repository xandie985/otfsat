"""Dev questions for tuning the small-model workflow: same five types as questions.jsonl, different buses,
signals and phrasing. Variants are compared on these; the test set (questions.jsonl) is run once at the end.

    python experiments/llm-arms/build_dev.py
"""
from pathlib import Path

from build_questions import build

D = [
    ("d01", "lookup", "Which equipment is lost when the MNA FLC1 bus is lost?",
     "MATCH (:Bus {name:'MNA FLC1'})-[r:POWERS]->(e:Equipment) RETURN e.name AS answer, r.page_label AS pages"),
    ("d02", "lookup", "List the unconditional crew indications for a loss of MNA MMC3.",
     "MATCH (:Bus {name:'MNA MMC3'})-[r:INDICATES]->(i:Indication) RETURN i.text AS answer, r.page_label AS pages"),
    ("d03", "lookup", "What SSR number does the AC3 FMC3 bus-loss table have?",
     "MATCH (b:Bus {name:'AC3 FMC3'}) OPTIONAL MATCH (b)-[r:POWERS]->() RETURN b.ssr AS answer, min(r.page_label) AS pages"),
    ("d04", "lookup", "On what page is the equipment lost with ESS3AB O13 listed?",
     "MATCH (:Bus {name:'ESS3AB O13'})-[r:POWERS]->() RETURN DISTINCT r.page_label AS answer, r.page_label AS pages"),
    ("d05", "count", "How many unconditional crew indications does the MNA MMC1 table list?",
     "MATCH (:Bus {name:'MNA MMC1'})-[r:INDICATES]->(i:Indication) RETURN count(DISTINCT i) AS answer, collect(DISTINCT r.page_label) AS pages"),
    ("d06", "count", "How many equipment items are lost with MNB FMC2?",
     "MATCH (:Bus {name:'MNB FMC2'})-[r:POWERS]->(e:Equipment) RETURN count(DISTINCT e) AS answer, collect(DISTINCT r.page_label) AS pages"),
    ("d07", "count", "How many buses does a loss of MNC FPC3 take down directly, per the table titles?",
     "MATCH (:Bus {name:'MNC FPC3'})-[r:SUPPLIES]->(d:Bus) RETURN count(DISTINCT d) AS answer, collect(r.page_label) AS pages"),
    ("d08", "count", "Which bus loss lists the most equipment items?",
     "MATCH (b:Bus)-[r:POWERS]->(e:Equipment) WITH b, count(DISTINCT e) AS n, collect(DISTINCT r.page_label) AS p ORDER BY n DESC LIMIT 1 RETURN b.name AS answer, p AS pages"),
    ("d09", "comparison", "Which equipment appears under both AC2 B and AC2?",
     "MATCH (:Bus {name:'AC2 B'})-[r:POWERS]->(e:Equipment)<-[:POWERS]-(:Bus {name:'AC2'}) RETURN DISTINCT e.name AS answer, r.page_label AS pages"),
    ("d10", "comparison", "Which signals do the MNA FPC1 and AC1 bus losses both indicate unconditionally?",
     "MATCH (:Bus {name:'MNA FPC1'})-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) MATCH (:Bus {name:'AC1'})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s) RETURN DISTINCT s.name AS answer, r.page_label AS pages"),
    ("d11", "comparison", "Which buses feed both CNTLAB1 and CNTLAB2?",
     "MATCH (:Bus {name:'CNTLAB1'})<-[r:FEEDS]-(b:Bus)-[:FEEDS]->(:Bus {name:'CNTLAB2'}) RETURN DISTINCT b.name AS answer, r.page_label AS pages"),
    ("d12", "chain", "Which buses go down directly when MNB MPC2 is lost?",
     "MATCH (:Bus {name:'MNB MPC2'})-[r:SUPPLIES]->(d:Bus) RETURN d.name AS answer, r.page_label AS pages"),
    ("d13", "chain", "Which bus losses take down AC3 A directly?",
     "MATCH (u:Bus)-[r:SUPPLIES]->(:Bus {name:'AC3 A'}) RETURN u.name AS answer, r.page_label AS pages"),
    ("d14", "chain", "List the buses, in order, on the shortest stated supply chain from MNC DA3 to AC3 A.",
     "MATCH p = SHORTEST 1 (:Bus {name:'MNC DA3'})-[:SUPPLIES]->+(:Bus {name:'AC3 A'}) UNWIND nodes(p) AS n RETURN n.name AS answer, [r IN relationships(p) | r.page_label] AS pages"),
    ("d15", "chain", "Which buses can take down MNA FLC1 through one to four stated supply links?",
     "MATCH (u:Bus)-[r:SUPPLIES*1..4]->(:Bus {name:'MNA FLC1'}) RETURN DISTINCT u.name AS answer, [x IN r | x.page_label] AS pages"),
    ("d16", "cross-table", "Which bus losses show 'HYD QTY 1' unconditionally?",
     "MATCH (b:Bus)-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(:Signal {name:'HYD QTY 1'}) RETURN DISTINCT b.name AS answer, r.page_label AS pages"),
    ("d17", "cross-table", "Which bus losses list the 'C/W FC REAC' caution light without conditions?",
     "MATCH (b:Bus)-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(:Signal {name:'C/W FC REAC'}) RETURN DISTINCT b.name AS answer, r.page_label AS pages"),
    ("d18", "cross-table", "What are the supplies of the essential bus ESS2CA?",
     "MATCH (b:Bus)-[r:FEEDS]->(:Bus {name:'ESS2CA'}) RETURN b.name AS answer, r.page_label AS pages"),
    ("d19", "cross-table", "Which buses list 'AIR TEMP AV BAY 2' as an unconditional indication?",
     "MATCH (b:Bus)-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(:Signal {name:'AIR TEMP AV BAY 2'}) RETURN DISTINCT b.name AS answer, r.page_label AS pages"),
    ("d20", "count", "How many buses feed CABPL1?",
     "MATCH (b:Bus)-[r:FEEDS]->(:Bus {name:'CABPL1'}) RETURN count(DISTINCT b) AS answer, collect(r.page_label) AS pages"),
]

if __name__ == "__main__":
    build(D, Path(__file__).with_name("dev.jsonl"), {"d14"})
