# Can a small, local AI model answer questions about the Shuttle fault graph?

A plain-language summary of the experiment in this folder. Run on 11 December 2026.

## The question we asked

This project turns NASA's Space Shuttle bus-loss tables into a graph database (Relate). The tables are part of the
Malfunction Procedures book. A typical question is "if this electrical bus fails, what equipment is lost?", and every
answer can be traced to a page of the book.

We wanted to know three things:

1. Can AI language models answer these questions from memory, without the graph?
2. If they're given the graph, can they look the answers up themselves?
3. Can **small models that run on a laptop** do this, or does it take large cloud models?

## The models

| Model | Size | Where it runs |
|---|---|---|
| DeepSeek V4.1 Flash | large | cloud (via Perplexity's API) |
| GLM 5.3 Flash | large | cloud (via Perplexity's API) |
| Qwen3.8-27B | 27 billion parameters (medium) | locally, on the laptop |
| LFM3-1.7B | 1.7 billion parameters (small) | locally, on the laptop |

The local models run with the same limits throughout:
- an 8,000-token memory window ("context"), with no tricks to stretch it;
- a cap on how long an answer may be;
- the reply is started for the model (for example with the opening of a code block), so it gets straight to the
  answer instead of thinking aloud until it runs out of room.

## The questions

- **15 test questions** about the Shuttle graph, in five kinds: looking up one fact, counting, comparing two tables,
  following a chain of buses, and searching across all tables. Each was run **once** for the final numbers.
- **20 separate practice questions** of the same kinds, using different buses and signals. All tuning was done on
  these, never on the test questions.
- **120 questions from CypherBench**, a public benchmark written by other people: 60 about an NBA basketball graph
  and 60 about an aviation-accident graph. These check whether a method works on graphs we never designed for.

The correct answer to every question comes from running a checked reference query on the graph. A model's answer
counts as correct only if it matches exactly: no missing items and no extra ones.

## The ways of answering we compared ("workflows")

**A: no graph.** The model answers from its own knowledge.

**E: the model writes its own database query.** The model is shown the graph's structure and writes a query in
Cypher, the graph's query language. The system checks that the query only reads (it can never change the graph),
runs it, and compares the result with the correct answer.

**E+L: the same, plus automatic repair.** RelateLens (a companion tool) checks the query for common mistakes. If it
finds one, it sends the error back to the model to fix, up to two times.

**M: the model picks from a menu.** Writing a query from scratch is hard for a small model, so here it only makes
choices:
1. The system finds the names in the question (a bus, a signal, a team, a player), using RelateLens's name finder.
2. The system builds a short menu of things that can be looked up from those names, such as "the equipment powered
   by this bus" or "the buses that feed this bus". **The menu is generated automatically from the graph's
   structure**, so nothing in it is written by hand for the Shuttle book.
3. Before showing the menu, the system runs every option against the graph. It removes options that return nothing
   and shows a preview of real results next to each remaining one.
4. The model picks one option (for example "list them" or "count them"), or says **"none of these"** if nothing fits.
5. The system writes and runs the query itself.

**H: menu first, then check, then write a query if needed.** This combines M and E to keep the strengths of both:
1. The model picks from the menu, exactly as in M.
2. It is shown the question, the option it picked and a sample of the result, and answers one yes/no question:
   "does this answer the question exactly as asked, including every filter, year, number and order?"
3. If it says no, or picked "none of these", or the menu result was empty, the same model writes its own query,
   exactly as in E. On the CypherBench graphs it is given that graph's structure as RelateLens reads it.
4. Safety rule: if the model's own query fails or finds nothing, the menu's answer is kept. A broken query never
   replaces a working answer.

H was designed after M's weak points were seen (the cautious menu and the missing "none of these" judgement), and
tuned on the practice questions only. The test and CypherBench questions were then each run once.

*Set aside:* an earlier version of the menu was written by hand for the Shuttle questions. It scored well, but that
mostly measured the care that went into writing it, not the models, so those results are left out (they are kept in
`archive/handbuilt/`). A 1-billion-parameter model (MiniCPM5) was also tried and replaced by Qwen 27B. It is in
`archive/minicpm5/`.

## Results

### Shuttle test questions (number correct out of 15)

| Model | A: no graph | E: writes query | E+L: query + repair | M: menu | **H: menu, check, query** |
|---|---|---|---|---|---|
| DeepSeek (cloud) | 0 | 13 | 13 | 12 | **14** |
| GLM (cloud) | 0 | 13 | 14 | 14 | **15** |
| Qwen 27B (laptop) | 0 | 14 | 14 | 11 | **14** |
| LFM3 1.7B (laptop) | 0 | 1 | 1 | 7 | **7** |

### Graphs never designed for (CypherBench, number correct out of 60)

| Model | NBA: E | NBA: M | **NBA: H** | Aviation: E | Aviation: M | **Aviation: H** |
|---|---|---|---|---|---|---|
| DeepSeek (cloud) | 54 | 9 | **56** | 56 | 18 | **58** |
| Qwen 27B (laptop) | 51 | 8 | **52** | 50 | 20 | **52** |
| LFM3 1.7B (laptop) | 8 | 8 | **12** | 2 | 17 | **18** |

GLM was not run on CypherBench. The menu on its own can answer at most 18 of the NBA questions and 26 of the aviation
questions; the rest need filters or multi-step conditions it doesn't offer. Writing a query has no such limit.

## What we learned

1. **Without the graph, no model can answer.** Every model scored 0. The facts are too specific to recall from
   memory; the cloud models usually reasoned until they ran out of room.

2. **With the graph, large and medium models look the answers up well.** The cloud models wrote correct queries for
   13 of 15 Shuttle questions. **Qwen 27B, running on the laptop, wrote 14**, with no data leaving the machine.

3. **A 1.7B model can't write the queries,** on any graph (1/15, 8/60, 2/60). Automatic repair of its queries didn't
   help: error messages don't teach a small model how to write one.

4. **The menu on its own helps the small model and limits the big ones.** It took LFM3 from 1 to 7 on the Shuttle
   questions and from 2 to 17 on aviation. But it covers only simple questions, so larger models scored far lower
   with it than writing their own queries (Qwen: 8 vs 51 on NBA).

5. **Combining them (H) gave the best or equal-best score for every model on every graph.**
   - GLM got all 15 Shuttle questions right, DeepSeek 14, and DeepSeek 56 and 58 of 60 on the CypherBench graphs.
   - Qwen 27B didn't lose anything by having the menu: 14/15, and 1–2 more than writing queries alone on CypherBench.
   - LFM3 keeps the menu's gains, and the fallback adds a few more on NBA (8 → 12).
   - The gains over writing queries alone are 1–2 questions per graph. With 15 or 60 questions that is a consistent
     pattern, not proof.

6. **The yes/no check only works for capable models.** LFM3 answered "no" almost every time, even when the menu's
   answer was right. Without the safety rule (keep the menu answer if the fallback query fails) it dropped to 1 of
   20 on the practice questions. Qwen 27B and the cloud models used the check sensibly: GLM trusted the menu on 10
   Shuttle questions, Qwen on only 2, writing its own query for the rest.

7. **In short:** the graph is what makes any model useful; a laptop-sized 27B model is enough to use it well; and a
   menu generated from the graph, with a fallback to writing queries, is a safe default that helps the smallest
   models without holding the larger ones back.

## Things to keep in mind

- **15 test questions make a demonstration, not a benchmark.** A difference of one question is within chance.
- **The practice and test questions were written by the project author.** The CypherBench questions were not, which
  is why they're included.
- **From CypherBench we kept only questions whose answer is a single column of values**, and the order of the
  answers was ignored when scoring.
- **A mistake in two of our reference answers was found and fixed during the work.** Two questions asked which
  signals two tables have in common. The reference queries were written as one connected pattern, and the database
  (correctly) never uses the same link twice in one pattern. Signals that both tables reach through the same shared
  record were dropped, giving 4 signals instead of 28 (and 3 instead of 33). Both answers were corrected and every
  recorded result was rescored (`rescore.py`).
- **Timings are not comparable between local runs**: two local servers ran Qwen 27B, one of them several times
  slower, and runs were split across them to finish in time (in the Qwen aviation H log, the `server` field says which).
- **The cloud models were reached through Perplexity's API**, which reports no cost. The local models ran through
  llama.cpp on one laptop, and Qwen 27B also on a second local server with the same model file.

## Where things are

| What | File |
|---|---|
| The harness that runs every workflow | `run.py` |
| Test and practice questions | `questions.jsonl`, `dev.jsonl` (built by `build_questions.py`, `build_dev.py`) |
| CypherBench samples | `cypherbench/` (built by `build_cypherbench.py`) |
| Every model's answer to every question | `results/`, `dev-results/`, `results-nba/`, `results-flight_accident/` |
| Results table | `python summarize.py` |
| The menu generator | `relatelens/menu.py` in the RelateLens repository |
| CypherBench graphs (NBA, aviation) as Relate stores | `cypherbench/graphs/` |

## How to rerun

From the repository root:

```bash
pip install -e ".[experiments]" pytest
```

This installs RelateLens from its own repository ([xandie985/relatelens](https://github.com/xandie985/relatelens)),
pinned to the commit used here. RelateLens is the author's earlier Text2Cypher tool for Relate, started on
20 November 2026, before this project. The menu generator (`relatelens/menu.py`) was added to it during this
experiment.

Print the results table from the logged runs (no model needed):

```bash
python experiments/llm-arms/summarize.py
```

Run a workflow yourself. Local models need an OpenAI-compatible server (llama.cpp, as used here); the model names
and addresses are in `MODELS` at the top of `run.py`. Cloud models need `PERPLEXITY_API_KEY` in the environment.
Runs resume where they stopped; delete a results file to start it again.

```bash
python experiments/llm-arms/run.py --model qwen27b --arm H
```

```bash
python experiments/llm-arms/run.py --model qwen27b --arm H --graph experiments/llm-arms/cypherbench/graphs/nba.rl --qset experiments/llm-arms/cypherbench/nba.jsonl
```

Useful options: `--endpoint` and `--endpoint-model` (a different server for the same model), `--workers` (parallel
calls, cloud models only), `--no-think` (switch the local model's reasoning off; used for arm M).

## Data and licences

The CypherBench questions, gold queries and graphs come from
[megagonlabs/cypherbench](https://github.com/megagonlabs/cypherbench) (Apache-2.0), derived from Wikidata (CC0).
The Shuttle questions are this project's own, over NASA's JSC-48027 bus-loss tables.
