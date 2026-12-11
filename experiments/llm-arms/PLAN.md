# Experiment plan: small local LLMs, with and without the Relate graph

**Question:** can a 1–2B model on a laptop GPU answer fault-procedure questions as well as a large cloud model, if it is given the Relate graph? And does RelateLens's query checking and repair help the small models?

**Framing:** a small demonstration (15 questions), not a benchmark. A Mac with Metal is not flight hardware, so it's described as "a 1–2B model on a laptop GPU".

**Deadline:** Fri 11 Dec 2026, 18:00 PST. **Hard stop:** at Fri 15:00 PST, freeze whatever JSONL logs are complete and go to Phase 6.

## Models

| Model | Where | Role |
|---|---|---|
| `LiquidAI/LFM3-1.7B-GGUF:Q4_K_M` | local llama-server router, port 9931, ctx 8192 | small local model |
| `openbmb/MiniCPM5-1B-GGUF:Q4_K_M` | same | small local model |
| `perplexity/deepseek-v4.1-flash` | `https://api.perplexity.ai/orchestrator/v1`, key `PERPLEXITY_API_KEY` | cloud reference |
| `perplexity/glm-5.3-flash` | same | only if a 5-call smoke test clears without 429s |

## Arms

| Arm | Context | Model produces | Phase |
|---|---|---|---|
| A | the question only | an answer | 2–3 |
| E | the graph schema | one Cypher query, gated by `classify()`, run read-only | 2–3 |
| E+L | as E, plus RelateLens checks and repairs the query before it runs | Cypher | 4 |
| B | top BM25 chunks of the PDF page text, same budget | an answer, with pages | 5 (stretch) |

Dropped: SQLite and Kuzu arms (the Kuzu comparison already exists), per-arm Docker containers and cgroup stats. The data layer is measured natively (bytes, open time, memory).

## Questions and scoring

- 15 questions in `questions.jsonl`, tagged: lookup, count, comparison, chain, cross-table.
- **Gold comes from reference Cypher over the graph.** No empty gold, and every gold answer has a page. The graph is the answer key, so arm E has a home advantage; the report says so.
- **Every arm answers in a fixed format** so grading is automatic: arms A and B end with `ANSWER: <JSON list>`; arms E and E+L return a query whose rows are compared.
- **Buckets:** `correct`, `wrong`, `format_fail`, `length_cutoff` (finish reason `length`), `query_error`, `refused` (not a read).

## Settings

- Temperature 0. One independent request per question (no chat history), `cache_prompt: false` for comparable latency.
- No `--context-shift`: it would silently drop the middle of the prompt. The harness counts prompt tokens and keeps prompt + `max_tokens` ≤ 8192; an overflow ends as `length_cutoff`.
- Local models run one at a time, one request at a time, after one uncounted warm-up call.
- Same prompt template for every arm except the context block. No per-model prompt tuning after seeing results; any prompt change reruns every model.

## Phases (stop after any phase and go to Phase 6)

| Phase | Scope | Calls |
|---|---|---|
| 0 | `.env` ignored and committed; llama-server settings checked; tests pass | 0 |
| 1 | Freeze `questions.jsonl` with gold and pages; 3-question pilot on both local models to fix the thinking / token-cap failures | ~12 |
| 2 | `run.py` (resumable JSONL, scorer, gate); DeepSeek on A and E | 30 |
| 3 | LFM3 then MiniCPM5 on A and E | 60 |
| 4 | Arm E+L on all three models; deterministic fixes and LLM retries logged apart | 45 |
| 5 | Arm B on all three models (stretch) | 45 |
| 6 | `REPORT.md`, committed `results/*.jsonl`, README section with provider and model disclosure, story bullet, fresh-clone check | 0 |

The core `otfsat` demo, tests and CI stay untouched and keep working with no key.
