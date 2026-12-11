"""Sample CypherBench questions (questions and gold Cypher written by the benchmark's authors) for a RelateLens
example graph. Kept: gold queries whose result has one column (the harness scores the first column). Seed fixed.

    python build_cypherbench.py nba 60
"""
import json
import pathlib
import random
import sys

import relate

RL = pathlib.Path.home() / "Documents/hackathon/relate-hackathon/relatelens"
graph, n = sys.argv[1], int(sys.argv[2])
seen, pool = set(), []
for line in open(RL / "eval/results/qwen27b_all844.jsonl"):
    r = json.loads(line)
    if r["graph"] == graph and r["qid"] not in seen:
        seen.add(r["qid"])
        pool.append(r)
pool.sort(key=lambda r: r["qid"])
db = relate.connect(str(RL / f"examples/{graph}.rl"), read_only=True)
out = []
for r in random.Random(20261211).sample(pool, len(pool)):
    try:
        rows = [dict(x) for x in db.execute(r["gold_cypher"]).fetchall()]
    except Exception:
        continue
    if not rows or len(rows[0]) != 1 or len(rows) > 200:
        continue
    gold = [next(iter(x.values())) for x in rows]
    if len(gold) == 1 and isinstance(gold[0], list):
        gold = gold[0]
    out.append({"id": r["qid"][:8], "type": graph, "question": r["question"], "gold": gold,
                "gold_cypher": r["gold_cypher"], "ordered": False})
    if len(out) == n:
        break
path = pathlib.Path(__file__).parent / "cypherbench" / f"{graph}.jsonl"
path.write_text("".join(json.dumps(q, ensure_ascii=False, default=str) + "\n" for q in out))
print(f"{path.name}: {len(out)} questions (pool {len(pool)})")
