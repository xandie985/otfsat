"""Summarize results/*.jsonl: correct answers and failure buckets per (model, arm).

    python experiments/llm-arms/summarize.py
"""
import json
from collections import Counter
from pathlib import Path
from statistics import median

R = Path(__file__).with_name("results")
MODELS = ["deepseek", "glm", "lfm3", "qwen27b"]
ARMS = ["A", "E", "EL", "M", "H"]


def load(model: str, arm: str) -> list[dict]:
    f = R / f"{model}__{arm}.jsonl"
    return [json.loads(line) for line in f.open()] if f.exists() else []


def main() -> None:
    print(f"{'model':9} {'arm':3} {'correct':>8}  {'median s':>8}  buckets")
    for m in MODELS:
        for a in ARMS:
            rows = load(m, a)
            if not rows:
                continue
            ok = sum(r["bucket"] == "correct" for r in rows)
            secs = [r.get("wall_s") or 0 for r in rows] if a != "EL" else \
                [(r.get("repair_wall_s") or 0) + (r.get("lens_s") or 0) for r in rows]
            b = Counter(r["bucket"] for r in rows if r["bucket"] != "correct")
            extra = ""
            if a == "EL":
                extra = f"  repairs={sum(r['repair_calls'] for r in rows)} changed={sum(r['changed'] for r in rows)}"
            print(f"{m:9} {a:3} {ok:>3}/{len(rows):<4} {median(secs):>8.2f}  {dict(b)}{extra}")
    print("\nPer question type, arm E (correct / n):")
    types = sorted({r["type"] for r in load("deepseek", "E")})
    print(f"{'model':9} " + " ".join(f"{t:>11}" for t in types))
    for m in MODELS:
        rows = load(m, "E")
        if rows:
            print(f"{m:9} " + " ".join(f"{sum(r['bucket'] == 'correct' for r in rows if r['type'] == t):>5}/"
                                       f"{sum(r['type'] == t for r in rows):<5}" for t in types))


if __name__ == "__main__":
    main()
