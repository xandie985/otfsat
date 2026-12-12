# Shuttle FDIR copilot on Relate

**Alarm flood → root-cause bus → what to check next → what's lost, with the NASA page for every claim.**

> **Live Browser Demo (zero install):** **[xandie985.github.io/otfsat](https://xandie985.github.io/otfsat/)** — loads the Shuttle FDIR graph into `@relate/relate-wasm@1.6.0` directly in your browser (alarm diagnosis, interactive subgraph, two-failure what-if cascade, and read-only Cypher console).
>
> **2-min Demo Video:** **[youtu.be/McRU1YieRc8](https://youtu.be/McRU1YieRc8)**

A 2 MB single-file [Relate](https://relatedb.ai) graph, parsed deterministically from NASA's flown Space Shuttle Malfunction Procedures. An operator, or an AI agent over Relate's MCP server, queries it read-only.

## For judges

| To see | Do this | Time |
|---|---|---|
| It working, no install | Open the [live demo](https://xandie985.github.io/otfsat/): Relate 1.6.0 in WebAssembly, store loaded in your browser, read-only | 1 min |
| A real flight | Preset **STS-93**, or `otfsat demo sts-93`: the 1999 AC1 phase A short, from the mission report's symptoms | 1 min |
| The hard case, not tuned away | Preset **MNB DA2**: F1 picks a small table; the stated `SUPPLIES` link points to the one bus that explains everything | 1 min |
| Multi-hop | **02 Cascade** tab, MNA DA1 + MNB DA2: 7 buses lost only in combination, round by round, each with its page | 1 min |
| A second fault, in a rolled-back transaction | **02 Cascade** tab, MNA DA1 alone, then **Diagnose new alarms**: the failure is written into the graph, the new alarms point to AC2 B, the transaction is rolled back. Or `otfsat demo --fail "MNA DA1" --alarm "air temp av bay 3" --alarm "hyd qty 2" --alarm "mission and event timers blank"` | 1 min |
| The store itself | [`data/graphs/fdir-master.rl`](data/graphs/fdir-master.rl): 2.2 MB, SHA-256 in its manifest. Query it with the Relate CLI or MCP ([below](#query-it-with-the-relate-cli)) | 3 min |
| Install and test | `pip install -e ".[viz]" pytest`, `otfsat demo`, `pytest` (CI runs the same on every push) | 3 min |
| Can AI models use it? | [`experiments/llm-arms/SUMMARY.md`](experiments/llm-arms/SUMMARY.md): 4 models, cloud and laptop, with and without the graph; every answer logged ([below](#can-ai-models-use-the-graph)) | 5 min |

**What is real and what is simulated:**
- **Real:** the store, every page citation, the STS-93 symptoms, and the procedure audit below.
- **Simulated:** the 3,780-case accuracy sweep, which draws alarm sets from the same tables the scorer reads. It measures how the ranking copes with missing and stray alarms, not real-world diagnosis.

## Use case

When a power bus fails on a spacecraft, dozens of alarms and readings change at once, across cooling, hydraulics, fuel cells and life support. The crew and flight controllers have to work out four things:

1. **Which single bus loss explains what they see.** The candidates are often a whole bus (`AC2`) against one of its phases (`AC2 B`).
2. **What to check next** to tell the candidates apart.
3. **What equipment that loss has taken away**, and which other buses lost one of their supplies.
4. **What two failures do together** that neither does alone.

NASA's answer was paper: the *Bus Loss* tables in the Shuttle Malfunction Procedures (JSC-48027, Rev F, 2004). There are 120 tables, one per bus at one location. Each lists *all* the equipment lost and the crew indications that loss produces (book, page 7-92). People use them by flipping pages and matching by eye.

That book is a graph, and the relationships that matter are these:

- **Bus → indications.** What the crew would see.
- **Bus → equipment.** What is lost.
- **Bus → bus.** Which buses supply which: partial supplies (`FEEDS`) and whole-bus dependencies the book states (`SUPPLIES`). For example, "MNA FPC1 (Includes … AC1)" and the AC1 table's "AC1 MMC1 Bus pwr" chain into MNA FPC1 → AC1 → AC1 MMC1.
- **Indication → signal.** The same measurement worded differently on different tables: "HYD QTY 2 ind – 0%" and "HYD QTY 2 – 0%".

Diagnosis follows those relationships backwards, from the alarms to the bus. Checking means comparing the relationships of rival candidates. Every relationship keeps the page it came from, so any answer can be checked against NASA's text.

**Who uses this, and why the Shuttle:**
- **Why the Shuttle.** The Shuttle flew its last mission in 2011. Its Malfunction Procedures are still the only complete, flown crewed-vehicle procedure book that is public, which makes it a test bed whose answers anyone can check against the page.
- **Procedure authors and maintainers, today.** The same graph audits the book itself, with queries in [`AGENTS.md`](AGENTS.md):
  - 20 of the 120 tables list no unconditional indication, so alarms alone can never point to them.
  - AC1 MMC3, AC3 MMC2 and AC3 MMC4 list the identical indication, so no alarm separates them.
  - 42 "Bus pwr" items don't resolve to a table. Most are self-references or partial supplies, and one is a typo in the book ("AC2 MNC1" for AC2 MMC1).

  A flown, revised NASA book still has these gaps. Any team that keeps procedures as failure → effects tables can run the same checks on their own books, before a crew or an operator needs them.
- **Instructors and simulator teams.** The sweep's generator turns any table into graded alarm sets (missing alarms, stray alarms), and the copilot's answer comes with pages to grade against.
- **Operators of current vehicles and satellite ground segments: the next step, not yet tested.** Only the loader ([`shuttle_mal.py`](otfsat/loaders/shuttle_mal.py)) is specific to this book. The schema, queries, MCP server and web console take any procedures shaped as source → effects, with pages. Proving that needs a second, public procedure set, and I haven't tried one.
- **Agents.** Over MCP, an agent gets grounded, cited facts and a store it cannot write to, instead of recall.

## How it uses Relate

- **Mode: single file.** The store is `data/graphs/fdir-master.rl`, 2.2 MB, committed in this repository.
- **Why a single file:**
  - **One artifact.** The graph is one file you can checksum, ship to a console or a flight laptop, and open **read-only** from Python, the Relate CLI or the MCP server.
  - **Verified untouched.** Its SHA-256 is in `fdir-master.rl.manifest.json`. The tests check that it is unchanged after every read.
  - **Disposable copies.** For experiments, `otfsat.store.task_copy()` makes a throw-away copy per incident and verifies the master before and after. That "immutable master + disposable copy" pattern is the project's thesis.
- **What the graph models:**

  ```
  (:Bus {name, ssr})-[:POWERS {page_label, source_page, panel?}]->(:Equipment {name})
  (:Bus)-[:INDICATES {page_label, source_page}]->(:Indication {text})
  (:Bus)-[:INDICATES_IF {condition, page_label}]->(:Indication)      only if a switch/mode condition holds
  (:Bus)-[:FEEDS {page_label}]->(:Bus)                               one of the target bus's supplies
  (:Bus)-[:SUPPLIES {basis, page_label}]->(:Bus)                     stated: this loss takes that bus down
  (:Indication)-[:OF_SIGNAL]->(:Signal {name})                       one measurement, however each table words it
  ```

  - **Size:** 3,477 nodes and 6,172 relationships.
  - **Indexes:** full-text indexes on `Signal.name`, `Indication.text` and `Equipment.name`, plus key constraints.

**Relate capabilities used:**

| Capability | Where |
|---|---|
| Embedded Python (`relate-db`), single-file store, `read_only=True`, `statement_timeout` | [`otfsat/copilot.py`](otfsat/copilot.py), every query |
| Full-text index + `SEARCH` clause (BM25) | Typed alarm text → signals (`signal_fts`); built in [`relate_backend.py`](otfsat/backends/relate_backend.py) |
| Multi-hop Cypher with `COUNT {}` subqueries, `UNWIND`, variable relationship types | Diagnose (Signal ← Indication ← Bus → Indication → Signal), differential, impact ([`copilot.py`](otfsat/copilot.py)) |
| Variable-length paths (`[:SUPPLIES*1..4]`), pattern comprehensions, `all()` | Upstream chains; two-failure what-if iterated to a fixpoint (`otfsat demo --fail`) |
| `SHORTEST` path selector | The stated supply chain behind each deeply lost bus (MNA DA1 → MNA FPC1 → AC1 → AC1 MMC1) |
| Transactions: `autocommit = False` / `begin()`, `rollback()` | What-if written into a task copy with `SET`, the second fault diagnosed against that state, then rolled back; file hash checked unchanged in Python ([`sandbox.py`](otfsat/sandbox.py)); node/property counts and zero leftover `lost` marks checked in browser WASM |
| `classify()` (plan-only `EXPLAIN`: reads `r`, writes `w`, schema `s`) | Free Cypher is refused before it runs unless it only reads (`otfsat cypher`, the web console) |
| MCP server (`relate serve --mcp stdio --read-only`) | [`.mcp.json`](.mcp.json): an agent gets `read_cypher` + `get_schema`; writes are rejected |
| Relate CLI (envelope JSON, table, `--param`) | Query the store with no Python ([below](#query-it-with-the-relate-cli)) |
| Browser WASM (`@relate/relate-wasm@1.6.0`, Web Worker) | [`web/`](web/): zero-backend interactive FDIR console on GitHub Pages |
| `relate.viz` → neo4j-viz | `otfsat demo --html`: the diagnosis as an interactive graph page |
| Key constraints, batched `UNWIND` loads | [`relate_backend.py`](otfsat/backends/relate_backend.py) |

## Setup and run

You need Python 3.11+. No API keys and no network are needed after the install.

```bash
git clone https://github.com/xandie985/otfsat.git && cd otfsat
python3 -m venv .venv && .venv/bin/pip install -e ".[viz]" pytest     # or: uv venv && uv pip install -e ".[viz]" pytest
.venv/bin/otfsat demo                                          # four scenarios (one a real flight), ~0.5 s, offline
```

What you'll see, trimmed:

```
[ac2] Cooling, hydraulic and fuel-cell alarms at once
1. What the operator typed -> signals in the procedures (full-text index, BM25)
   'fc2 cool pump dp'           -> FC2 COOL PUMP ∆P   (next: FC1 COOL PUMP ∆P)
   ...
2. Bus losses that explain them (F1: alarms covered vs. alarms the table lists)
   1. AC2            SSR-120   covers 5/5 alarms, lists  38   score 0.233
   2. AC2 B          SSR-122   covers 3/5 alarms, lists  22   score 0.222
3. Why AC2: the book's words for each alarm
   seen      FC2 COOL PUMP ∆P tb – bp                                     p. 7–256
4. What to check next: indications only one candidate predicts (seeing one confirms it)
   AC2 B:
      AC2 ΦB AC VOLTS                                          p. 7–261
5. If it is AC2: 66 equipment items lost
   lost      AV Bay 1 Fan B                                               p. 7–255
   Relate, read-only single file: lookup 1.3 ms, diagnose 5.8 ms, explain 0.3 ms, differential 0.7 ms, impact 0.3 ms
```

What-if, trimmed (`otfsat demo --fail "MNA DA1" --fail "MNB DA2"`):

```
72 buses down, 997 equipment items lost, 360 crew signals expected
Only in combination (no single failure does this): 7 buses, 188 equipment items
   CNTLAB1      every supply lost: MNB R1A1, MNB DA2, MNA DA1
   ...
Still powered, with fewer supplies:
   CNTLBC1      lost MNB R1A1, MNB DA2; still fed by MNC R1A1, MNC DA3
```

**More:**

```bash
.venv/bin/otfsat demo --alarm "hyd qty 2" --alarm "freon flow loop 2"   # your own alarms, as you'd type them
.venv/bin/otfsat demo ac2 --html diagnosis.html                         # open diagnosis.html in a browser
.venv/bin/otfsat demo --fail "MNA DA1" --fail "MNB DA2"                 # what-if: two failures, and what only both do
.venv/bin/otfsat demo --fail "MNA DA1" --alarm "hyd qty 2" --alarm "air temp av bay 3"   # second fault, rolled-back tx
.venv/bin/otfsat cypher 'MATCH (b:Bus {name: $n})-[:POWERS]->(e) RETURN e.name' --param "n=AC1"   # gated free Cypher
.venv/bin/otfsat demo one-alarm --json                                  # machine-readable
.venv/bin/python -m pytest -q tests/test_demo.py                        # the judge path, as tests
```

### Query it with the Relate CLI

```bash
curl -sSfL https://relatedb.ai/install.sh | bash     # checks the release signature; installs to ~/.local/bin
relate --database data/graphs/fdir-master.rl --read-only --param 'q=fc2 cool pump' \
  "MATCH (s:Signal) SEARCH s IN (FULLTEXT INDEX signal_fts FOR \$q LIMIT 3) SCORE AS score
   MATCH (s)<-[:OF_SIGNAL]-(:Indication)<-[r:INDICATES]-(b:Bus)
   RETURN s.name AS signal, b.name AS bus, r.page_label AS page ORDER BY score DESC, bus"
```

### Ask an agent (MCP)

With the Relate CLI on your `PATH`, open this folder in Claude Code (or any MCP client) and approve the project's `shuttle-fdir` server from [`.mcp.json`](.mcp.json). The server is read-only.

[`AGENTS.md`](AGENTS.md) gives the agent the schema, ten query templates and the rule to cite `page_label`. Try:

> HYD QTY 2 reads 0%, the FC2 coolant pump ΔP talkback is barberpole and freon flow loop 2 is low. Which bus loss is it, what should I check to be sure, and what have we lost? Cite pages.

> Which equipment appears under both the AC2 and MNB DA2 bus-loss tables?

The agent writes its own Cypher against the same file, including questions the CLI has no command for.

## Where the data lives

- **`data/graphs/fdir-master.rl`:** the Relate store, single file, read-only in use. It comes with `fdir-master.rl.manifest.json`:
  - SHA-256
  - node and relationship counts
  - Relate version (1.6.0)
  - parser statistics
- **Source:** NASA JSC, Flight Data File, *Malfunction Procedures*, JSC-48027, Generic Rev F (9 Feb 2004): 917 pages, 4.9 MB PDF, hosted on ibiblio's Apollo/Shuttle archive.
- **Rights:** authored by NASA JSC (Mission Operations Directorate), with no copyright, export-control or distribution notice on any page, so it is probably public domain as a US Government work (17 USC 105). Whether a contractor helped prepare it is unconfirmed. The PDF isn't in this repository; `otfsat fetch` downloads it.
- **To rebuild the store from the PDF:**

  ```bash
  otfsat fetch shuttle-mal
  .venv/bin/pip install -e ".[docs]"
  otfsat --backend relate fdir build --force
  ```

  The PDF is 4.9 MB and the parse takes about 16 s. The parser is deterministic: word positions plus layout rules, no LLM.
- **Parser quality:** 99.3–99.9% of edges agree with an independent text extraction. Known errors are listed in [`docs/04-fdir-prototype.md`](docs/04-fdir-prototype.md).

## How well does it diagnose?

[`docs/04`](docs/04-fdir-prototype.md) reports an evaluation over the 100 tables with unconditional indications: 3,780 simulated alarm sets with missing alarms and distractors.

- With 40% or more of a table's indications observed, the right bus is ranked first in 95–100% of cases.
- With 20% observed plus 10 unrelated alarms, it's 74%.
- Relate, Kuzu and a pure-Python scorer give the same answers on every case.
- **This sweep is circular by construction.** The alarm sets come from the same tables the scorer reads, so it tests the ranking's robustness, not real diagnosis. The STS-93 replay below is the one independent check. We looked for more: other public mission reports describe pad power faults, single-phase losses or single loads, not an in-flight bus loss with symptoms, so STS-93 stays the only real case ([`docs/findings.md`](docs/findings.md)).

**A real flight, replayed.** About 5 s after the STS-93 liftoff (23 July 1999), a wire shorted on AC bus 1 phase A for 0.44 s. The mission report (NSTS-37425, flight problem STS-93-V-01) records two symptoms: the phase-A voltage dropped from 114 to 21.5 Vac, and an H2O loop light came on.

```bash
otfsat demo sts-93
```

Given only those two symptoms, the copilot ranks AC1 A first (2 of 2). It cites the book's AC1 A table, which predicts loop 2 effects (the report blames the loop 2 signal conditioner) and lists the FC1 pH sensor as equipment on p. 7–249 (the report saw it self-test).

This replay has limits, and the demo prints them. It was a transient, not a sustained loss. The voltage reading already names the bus, so the replay shows consistency, not blind diagnosis. The SSME controller losses fall outside this book.

**A second fault, against the degraded state.** Once one bus is known to be down, its alarm flood swamps the ranking. With MNA DA1's 117 alarms on, three new alarms from AC2 B leave plain F1 answering MNA DA1 again.

The copilot instead writes the known failure into the graph inside a transaction on a task copy (`SET b.lost = true`, propagated over `SUPPLIES` and `FEEDS`). It sets aside the alarms a lost bus already predicts, ranks only buses still up, and rolls back. Over 297 simulated second faults (4 first failures, 70% of their alarms on, 2–3 new alarms each), plain F1 finds the second bus 0 times and the degraded-state diagnosis 248 times (84%). Like the sweep, this simulation is drawn from the tables themselves. Rerun it with `python scripts/second_fault_sim.py` ([`docs/findings.md`](docs/findings.md)).

**The hard case is in the demo on purpose.** In `otfsat demo mnb-da2`, F1 ranks the small MNB O15 table (2 of 5 alarms) above MNB DA2 (5 of 5, but 103 indications). The copilot then flags the fix: the book states that MNB O15 loses power whenever MNB DA2 is lost, so one MNB DA2 loss explains every alarm.

It flags rather than re-ranks, for a measured reason. Promoting such upstream buses, or switching to coverage-first or F-beta scores, raises top-1 accuracy when every alarm is real but lowers it when unrelated alarms are mixed in. Over the sweep, plain F1 scores 0.93 against 0.87 for upstream promotion ([`docs/findings.md`](docs/findings.md)).

**Limits:**
- **Some tables can't be told apart.** Three tables list the identical single indication, so no alarm separates them.
- **Conditional indications aren't scored**, because they depend on switch positions the graph doesn't know.
- **Bus order covers only what the book states.** `SUPPLIES` has 179 links from table titles and "Bus pwr" items, and nothing is inferred from overlapping lists. Inference fails here: AC1 supplies everything MNA FPC1 does, but isn't upstream of it.
  - Reading "all MNB sub–buses" as every `MNB <location>` table is this project's interpretation. The what-if output names this basis wherever it decides an answer.

## Can AI models use the graph?

A separate experiment ([`experiments/llm-arms/`](experiments/llm-arms/), plain-language write-up in
[`SUMMARY.md`](experiments/llm-arms/SUMMARY.md)) asked four models 15 questions about the bus-loss tables, each
answer checked against the graph. Two models ran in the cloud (DeepSeek V4.1 Flash and GLM 5.3 Flash) and two on a
laptop (Qwen3.8-27B and LFM3-1.7B).

| Model | No graph | Writes its own Cypher | Menu, check, then its own Cypher |
|---|---|---|---|
| DeepSeek (cloud) | 0/15 | 13/15 | 14/15 |
| GLM (cloud) | 0/15 | 13/15 | 15/15 |
| Qwen 27B (laptop) | 0/15 | 14/15 | 14/15 |
| LFM3 1.7B (laptop) | 0/15 | 1/15 | 7/15 |

- **Without the graph, no model can answer.** The facts are too specific to recall.
- **With it, a 27B model on a laptop does as well as the cloud models**, with no data leaving the machine.
- **The "menu" workflow** comes from [RelateLens](https://github.com/xandie985/relatelens), my earlier Text2Cypher
  tool for Relate, extended with a menu generator during this experiment. The menu is built from the graph's schema,
  with nothing written for this book. The model picks an option, code writes the query, and the model writes its
  own Cypher only when the menu doesn't fit. That takes a 1.7B model from 1 to 7 correct and holds back none of
  the larger ones.
- **The same workflows ran on 120 questions from the public CypherBench benchmark** (NBA and aviation graphs). The
  combined workflow scored 56 and 58 of 60 with DeepSeek, and 52 and 52 with Qwen 27B.
- **Limits:** 15 questions make a demonstration, not a benchmark. The combined workflow was designed after the
  menu's weak points were seen, and tuned only on 20 separate practice questions. The experiment uses LLMs. The
  copilot itself doesn't.

## Engine notes

The same graph was built in Relate and Kuzu 0.11.3 and measured under Docker and cgroups ([`docs/02`](docs/02-metrics-audit.md), [`docs/findings.md`](docs/findings.md)).

| | Relate | Kuzu |
|---|---|---|
| Engine memory | 60 MB | 687 MB |
| Store size (before the full-text indexes and Signal nodes) | 2.0 MB | 13.4 MB |
| Median query time (Python dict: 0.03 ms) | ~3 ms | ~2 ms |

At these sizes the case for a graph database isn't query speed. It's a small, inspectable, single-file artifact that people, scripts and agents can all query, including with questions nobody coded in advance, and where every answer carries its provenance.

There is also a second, earlier scenario on real CelesTrak data (satellite catalogue + conjunctions); it is described below.

**Upstream feedback to Relate:**
- **[relatedb/relate#1634](https://github.com/relatedb/relate/issues/1634), reported and fixed:** `CREATE FULLTEXT INDEX ... IF NOT EXISTS` silently did nothing when a uniqueness constraint already used the same name, failing later at `SEARCH` time with a bare `WrongIndexType` (avoided here with an `_fts` suffix). Filed 9 Dec 2026; the Relate team reproduced it and merged two fixes on `main` the next day ([#1689](https://github.com/relatedb/relate/pull/1689): the skip now reports a notification; [#1700](https://github.com/relatedb/relate/pull/1700): `SEARCH` names the index's actual type). Not yet in a release; v1.6.0 predates the fixes.
- **[relatedb/relate#695](https://github.com/relatedb/relate/pull/695#issuecomment-7571867304):** 15-cycle open/`close()` RSS retention measurement on Relate 1.6.0 added as evidence for per-thread allocator heap cleanup.

## Tools and AI disclosure

- **Relate** 1.6.0 (`relate-db`, the CLI, MCP, and `@relate/relate-wasm`).
- **Third-party:**
  - pdfplumber and pypdf (parsing)
  - neo4j-viz (graph page)
  - Kuzu (comparison only)
  - httpx, psutil, pytest
- **AI:** developed with Claude Code (Anthropic) as a pair programmer: code, tests, docs and the data checks. Every parser rule was checked against the PDF pages, and every number here comes from a run recorded in `docs/`.
- The copilot uses no LLM at run time. The MCP section uses *your* agent, if you want to try it.
- **The LLM experiment** (`experiments/llm-arms/`) calls DeepSeek V4.1 Flash and GLM 5.3 Flash through Perplexity's API, and Qwen3.8-27B and LFM3-1.7B locally through llama.cpp. It uses CypherBench's questions and graphs (Apache-2.0, derived from Wikidata).
- **Earlier work:** [RelateLens](https://github.com/xandie985/relatelens), my Text2Cypher tool for Relate, started 20 Nov 2026. It is a separate repository, installed only by the experiment (`pip install -e ".[experiments]"`), pinned to a commit. Its menu generator (`relatelens/menu.py`) was written during this project. Dataset research was also reused from my RelateLens notes. All code in this repository was written from 5 Dec 2026.
- **License:** Apache-2.0 ([`LICENSE`](LICENSE)).

## Earlier research

The project began as "on-the-fly satellite graphs" on CelesTrak data, which is where the repo name `otfsat` comes from. That work includes the Relate-vs-Kuzu measurements under Docker limits, and is recorded in [`docs/02-metrics-audit.md`](docs/02-metrics-audit.md) and [`docs/findings.md`](docs/findings.md).
