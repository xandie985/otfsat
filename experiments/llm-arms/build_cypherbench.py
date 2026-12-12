"""Sample CypherBench questions (questions and gold Cypher written by the benchmark's authors) for one of its graphs.
Kept: gold queries whose result has one column (the harness scores the first column). Seed fixed.

The samples used in the experiment are committed (cypherbench/nba.jsonl, cypherbench/flight_accident.jsonl), so
this only needs rerunning to rebuild them. The question pool is RelateLens's CypherBench log
(eval/results/qwen27b_all844.jsonl in https://github.com/xandie985/relatelens); point RELATELENS_DIR at a checkout.

    RELATELENS_DIR=~/src/relatelens python build_cypherbench.py nba 60
"""
import json
import os
import pathlib
import random
import sys

import relate

RL = pathlib.Path(os.environ.get("RELATELENS_DIR", "relatelens")).expanduser()
GRAPHS = pathlib.Path(__file__).parent / "cypherbench" / "graphs"  # CypherBench graphs as Relate stores (Apache-2.0)
graph, n = sys.argv[1], int(sys.argv[2])
seen, pool = set(), []
for line in open(RL / "eval/results/qwen27b_all844.jsonl"):
    r = json.loads(line)
    if r["graph"] == graph and r["qid"] not in seen:
        seen.add(r["qid"])
        pool.append(r)
pool.sort(key=lambda r: r["qid"])
db = relate.connect(str(GRAPHS / f"{graph}.rl"), read_only=True)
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
