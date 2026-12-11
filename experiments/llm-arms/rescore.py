"""Rescore logged rows after a gold fix: reruns each stored query (read-only, gated) against the current gold.

q09 and d10 originally used a single path pattern, which never reuses a relationship and so dropped signals that
both buses reach through the same shared Indication node (4 instead of 28, 3 instead of 33). Fixed 11 Dec 2026.

    python rescore.py q09 d10
"""
import json
import pathlib
import sys

import run

ids = set(sys.argv[1:])
here = pathlib.Path(__file__).parent
golds = {}
for f in ("questions.jsonl", "dev.jsonl"):
    for line in open(here / f):
        q = json.loads(line)
        golds[q["id"]] = q
for d in ("results", "dev-results"):
    for f in sorted((here / d).glob("*.jsonl")):
        rows = [json.loads(x) for x in open(f)]
        changed = []
        for r in rows:
            if r["id"] not in ids or r.get("bucket") not in ("correct", "wrong"):
                continue
            q = golds[r["id"]]
            if r.get("query"):
                res = run.execute(r["query"], q, r.get("params"))
            elif "answer" in r:  # arm A: a list answer, no query
                ok, p, rc = run.compare(r["answer"] or [], q)
                res = {"bucket": "correct" if ok else "wrong", "precision": p, "recall": rc}
            else:
                continue
            if res["bucket"] != r["bucket"]:
                changed.append(f"{r['id']} {r['bucket']}->{res['bucket']}")
            r.update({k: v for k, v in res.items() if k != "rows"}, rescored="gold-fix-2026-12-11")
        if changed:
            f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
            print(f"{d}/{f.name}: {', '.join(changed)}")
