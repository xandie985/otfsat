# Findings log

Newest first. Each entry gives the date, what was found, the evidence, and whether it's **verified** or **unverified**.

## 2026-12-10 · Looking for a second real flight to replay: none found
**The question.** Is there another public Shuttle mission report with an in-flight bus loss whose symptoms could be typed in blind, as with STS-93? Time-boxed; searched the ibiblio and NTRS mission reports.

| Report | Event | Usable? |
|---|---|---|
| STS-116 (2006) | Main Bus A and AC1 lost on the pad when the ground power supply tripped at 40 V (report p. 38) | No: ground equipment; the report names the buses and lists no symptoms |
| STS-105 (2001) | AC2 phase A missing at CB7 to mid motor controller assembly 2 (report p. 19) | No: one phase lost, nothing stopped. MPM, port door drive, starboard aft bulkhead latch and C/L latch 13–16 motors 2 all ran on two phases in normal time; the book's AC2 MMC2 table (7–265) predicts single-motor run time, which didn't happen |
| STS-5, STS-75, STS-107 | AC phase transients or an inverter dropping off | No: phase-level, not a bus loss |
| STS-115 (2006) | Phase A of AC1 lost to the FC1 coolant pump: a connector left unmated | No: one load, not a bus |

**Side check from STS-105.** The four motors the report names are all listed under AC2 MMC2 on 7–265 ("Stbd Aft Bkhd" is the book's spelling there; "Blkhd" elsewhere). So the `POWERS` edges agree with the report, though this isn't a diagnosis test.

**Conclusion.** STS-93 remains the only real case. The other evaluations stay labelled as drawn from the tables. **Verified** (the reports' text read directly).

## 2026-12-10 · Parser: a value printed slightly above its label split into its own indication
**The bug.** On three tables a reading's value sits up to 3.7 pt above its label: a 10 pt "↓" and an 8 pt "∼0" next to "Pallet Volts MNA". The line grouper compared each word with the line's *first* word, so "∼0 ↓" became an indication of its own ("∼0 ↓" on MNA DA1, 7–98), or was glued to the line above ("168 PALLET V A: ∼0 ↓" on MNA PPC1, 7–127; a conditional "If ADTA 2 … pwrd: ∼0 ↓" on MNB DA2, 7–129).

**The fix.** Each word is compared with the previous word on the line (still < 3 pt). Rows are 8.7 pt apart, so the chain can't join two rows.

**Checked edge by edge.** Every Bus edge in the old and new store was diffed: only these three tables changed, each now reading "Pallet Volts MNx ∼0 ↓" as printed. Store: 3,484 → 3,477 nodes, 6,179 → 6,172 relationships, 936 → 932 indications, 725 → 722 signals. MNA DA1 lists 117 unconditional alarms (was 118). All tests, the STS-93 replay and the AC2 B second-fault demo give the same answers. **Verified.**

## 2026-12-10 · Transactions, classify() and SHORTEST in 1.6.0; second-fault diagnosis measured
**Relate features, checked on a task copy and in the browser build.** **Verified.**
- **Transactions.** Python `autocommit = False` + `rollback()` and WASM `begin()` / `rollback()` both work. A `SET` is visible inside the transaction and gone after it; the copy's SHA-256 is identical before and after.
- **`classify()`.** It plans the statement (EXPLAIN) without running it and returns `r`, `w`, `rw` or `s`. A syntax error is reported with the caret, as `execute` reports it.
- **`SHORTEST 1 (a)-[:SUPPLIES]->+(b)`.** It returns MNA DA1 → MNA FPC1 → AC1 → AC1 MMC1.

**What-if with writes.** The fixpoint done as `SET b.lost` rounds inside a transaction finds the same lost buses as the read-only version: 31 for MNA DA1, 72 for MNA DA1 + MNB DA2. It takes about 20 ms, including the task copy. **Verified** (tests/test_demo.py).

**Second fault, against the degraded state.** Setup:
- 4 first failures: MNA DA1, MNB DA2, AC1, MNC FPC3.
- 70% of each first failure's signals on, plus 2–3 signals from a second bus that the lost buses don't predict.
- 297 cases.

| Ranking | Second bus ranked first |
|---|---|
| Plain F1 on everything that is on | 0 / 297 (the first failure always wins) |
| F1 in the degraded state (explained alarms set aside, lost buses excluded) | 248 / 297 (84%) |

Like the sweep, this simulation is drawn from the tables themselves, so it shows the method works, not field accuracy. Script: `scripts/second_fault_sim.py`, with stable seeds; the first run seeded with Python's `hash()`, which changes per process. Rerun on the store after the line-grouping fix below, with the same result. **Verified.**

## 2026-12-09 · STS-93 replay from the mission report
**Source.** STS-93 Space Shuttle Mission Report, NSTS-37425, read from its text layer. Flight problem STS-93-V-01 (pp. 15, 20–21):
- a 0.44 s short on AC bus 1 phase A, about 5 s after liftoff
- voltage 114 → 21.5 Vac
- a momentary H2O loop light on C/W panel F7, traced to the loop 2 signal conditioner
- a fuel cell 1 pH sensor self-test
- SSME 1 DCU A and SSME 3 DCU B disqualified

**Lookup fix.** The lookup sent "AC1 phase A volts" to ΦB: the query tokenizer dropped "Φ", and "phase" never matched "ΦA". The query now rewrites "phase/ph A" to "ΦA" and keeps Φ, which the index tokenizes as a word. **Verified.**

**Result.** The two stated symptoms give AC1 A 2/2, with AC3 A next at 1/2. The book's AC1 A table predicts the loop 2 pump pressure and lists "FC1 pH Snsr" (7–249).

**Not tested.** My first replay also typed "C/W AC VOLT". The report never mentions that light, so I removed it.

**Limits.**
- A transient is not a sustained loss.
- The phase voltage names the bus directly, so this shows consistency, not blind diagnosis.
- The SSME controllers aren't in JSC-48027.

## 2026-12-09 · Review fixes; F1 vs coverage-first vs upstream explaining-away, measured
**Parser.** A crew item "Possible" followed by "'S88 EVAP OUT T 1(2)'" was split in two:
- On 7–261 both lines start at the column's base x.
- Elsewhere "5 Possible" (note 5) was read as a one-word category heading.

Both are fixed, and no bare "Possible" indication remains (INDICATES 1,453 → 1,452). `signal()` now folds CABIN into CAB, so "CABIN dP/dT" (MNB O15) and "CAB dP/dT" (MNB DA2) are one signal: 726 → 725 signals. **Verified.**

**The CAB fold changed a demo answer, so three rankings were measured** on the 3,780-case sweep, with the pure-Python scorer that matches the engines:

| Ranking | Top-1, all cases | 20%, clean | 20% + 10 unrelated alarms |
|---|---|---|---|
| F1 (current) | **0.927** | 0.864 | **0.729** |
| F1.5 | 0.935 | 0.931 | 0.698 |
| Coverage-first (hits, F1 tie-break) | n/a | **0.948** | 0.390 |
| F1, then promote a stated upstream supplier that covers more alarms | 0.868 | 0.898 | 0.569 |

- F3 also ranks MNB DA2 first in the `mnb-da2` demo, but it scores 0.906 overall.
- **Conclusion:** coverage-weighted rankings win when every alarm is real and lose when unrelated alarms are present, because big tables (DA1–3, ~100 indications) soak up stray alarms.
- **Decision:** F1 stays as the ranking. The copilot *shows* the upstream explanation without re-ranking: "MNB O15 loses power whenever MNB DA2 is lost (7–128), and MNB DA2 covers 5/5".
- `mnb-da2` is kept as the hard case rather than swapped for an easier alarm set. **Verified.**
- **Rerun 2026-12-10, after the line-grouping fix:** F1 top-1 is 0.929 over all cases (was 0.927), 0.864 at 20% clean (unchanged) and 0.736 with 10 unrelated alarms (was 0.729). The other rows weren't rerun; the conclusion doesn't depend on a 0.002 shift.

## 2026-12-09 · Bus order from what the book states: SUPPLIES, upstream chains, two-failure what-if
**Overlaps are not order.** Inferring order from overlapping equipment lists fails in two ways:
- **Too weak.** Even where the book states a link, the upstream table lists only part of the downstream one: MNA DA1 holds 57% of MNA FMC1's items, MNB DA2 holds 0% of MNB MMC1's.
- **Wrong.** AC1 supplies a superset of what MNA FPC1 supplies, yet isn't upstream of it.

So nothing is inferred. **Verified.**

**What the book states.** There are two sources:
- **Titles,** in a small font under the big-font title (missed until now). Examples: "BUS LOSS: MNA FPC1 (Includes MNA FLC1, MNA FMC1, AC1)" and "MNB DA2 (Includes all MNB sub–buses and AC2)". There are 20 such titles.
- **"<bus> Bus pwr" items** in the equipment column, e.g. "MNA FMC1 Bus pwr" on the MNA DA1 table (7–103).

`(:Bus)-[:SUPPLIES {basis, page_label}]->(:Bus)` holds 179 links:

| Basis | Links |
|---|---|
| "all sub-buses" titles | 96 |
| Other titles | 40 |
| "Bus pwr" items | 43 |

Hand-checked on rendered pages 7–103, 7–109, 7–135 and 7–124. **Verified.**

All 42 unresolved "Bus pwr" items were checked:
- self-references (the AC1 AMC1 table lists "AC1 AMC1 Bus pwr")
- items with no bus name ("3Φ Bus pwr (pwrs MS, PS Patch pnl)")
- partial supplies (AUX PLA)
- a typo in the book ("AC2 MNC1" for MMC1)

The MNA DA1 title says "and AC" without a number; AC1 is reached anyway through MNA FPC1.

**Interpretation, flagged.** "All MNB sub–buses" is read as every `MNB <location>` table, including `MNB R1A1`. The R1A1 page (7–124) doesn't settle it. The what-if output gives the basis for every lost bus.

**Multi-hop result.** Chains go up to 4 links deep, e.g. MNA DA1 → MNA FPC1 → AC1 → AC1 C → AC1 MMC1.

A what-if for MNA DA1 + MNB DA2 iterates two queries to a fixpoint: the SUPPLIES targets, then FEEDS targets with every supply lost.
- **Total:** 72 buses down, 997 equipment items, 367 crew signals.
- **Only in combination:** 7 buses (CNTLAB1–3, CABPL1–3, ESS3AB) and 188 equipment items are lost only when both fail.
- **Correction:** my earlier answer to this question, "CNTLAB1 still fed by MNB R1A1", was wrong. It left out the stated "all MNB sub–buses". **Verified** (tests/test_demo.py).

## 2026-12-09 · Copilot on Relate 1.6.0: full-text alarm lookup, Signal nodes, MCP, committed store

**Signals.** The book words one measurement differently on different tables:
- "HYD QTY 2 ind – 0%" on the AC2 table, "HYD QTY 2 – 0%" on another
- "If IMU Fan A ON: 'S66 IMU FAN DP'"

`signal()` in the loader strips the condition prefix, quotes, the reading after " – " and trailing ind/tb/lt. It joins 938 indications into 732 `(:Signal)` nodes via `OF_SIGNAL`. Diagnosis by signal ranks AC2 first with all 5 typed alarms covered; by indication text it covered fewer, because the typed alarm matched another table's wording. **Verified** (tests/test_demo.py).

**Full-text.** `CREATE FULLTEXT INDEX` and `SEARCH ... SCORE AS` work in relate-db 1.6.0, the CLI and over MCP. Operator text such as "fc2 cool pump dp" or "cab dP/dT" maps to the right signal in every demo scenario. Input is reduced to words first, so "(", ":" and "/" can't break the query parser. **Verified.**

**Relate pitfall: index names share one namespace with constraint indexes.**
- The key constraint on `Signal.name` creates a RANGE index named `signal_name`.
- `CREATE FULLTEXT INDEX signal_name IF NOT EXISTS ...` then silently does nothing, because a different index with that name exists.
- The `SEARCH` fails later with `WrongIndexType: signal_name`.
- Fix: suffix full-text indexes `_fts`. Worth reporting upstream: `IF NOT EXISTS` could check the index kind. **Verified** (1.6.0).

**Store and surfaces.**
- The master was rebuilt on 1.6.0: 3,493 nodes, 6,003 relationships, 2.2 MB.
- A 1.5.0-built store also opened read-only under the 1.6.0 CLI.
- Read-only opens from Python, the CLI and MCP leave the file's SHA-256 unchanged.
- `relate serve --mcp stdio --read-only` exposes `read_cypher` and `get_schema`; a `CREATE` is rejected ("Only MATCH queries are allowed").
- `otfsat demo` runs three scenarios in ~0.45 s wall time, 12–33 ms of it in Relate. **Verified.**

## 2026-12-05 · Direction A prototype: Shuttle bus-loss graph, alarm → root cause on Relate and Kuzu
Full write-up in [04-fdir-prototype.md](04-fdir-prototype.md).

**Graph.** A deterministic parser (no LLM) reads NASA JSC-48027's 120 bus-loss tables (215 table bands on 184 pages) into 128 Bus, 1,695 Equipment and 938 Indication nodes, plus 5,065 edges, each with its source page. **Verified:**
- An independent parser (pypdf) finds 99.3–99.9% of edge texts on the cited page; every miss I read is pypdf's ordering, not a parse error.
- 13 full tables were checked against rendered pages, with 2 known residual errors.

**Evaluation.** 3,780 inverse-problem cases (observe 20/40/70% of a bus's indications plus 0/3/10 distractors).
- The right bus is top-1 in 95–100% of cases once 40% is observed.
- With 2 observed alarms and 10 distractors, it is top-1 in 74% and top-3 in 95% (F1 score). TF-IDF wins only with few, clean observations.
- The cases come from the same tables, so this measures separability, not flight performance. **Verified.**

**Engines.**
- Relate and Kuzu return identical ranked answers on every case, and a pure-Python scorer agrees with both.
- Per query: Relate 3.4 / 9.2 ms (F1 / TF-IDF), Kuzu 1.8 / 4.0 ms.
- Engine peak memory: Relate **60 MB**, Kuzu 687 MB. Master store: Relate 2.0 MB, Kuzu 13.4 MB.
- A Python dict answers in 0.03 ms: at this size, an engine has to earn its place through provenance and ad-hoc or multi-hop questions, not speed. **Verified.**

**Relate costs found.** Reading a relationship property costs about 0.6 µs per edge, and a redundant end-node label check about 0.5 µs per row. Hence a separate `INDICATES_IF` relationship type instead of a `conditional` flag. Fixed per-query overhead is 10 µs (Kuzu: 85 µs). **Verified.**

## 2026-12-05 · Docker cross-check + metrics audit, all re-run on AC power (supersedes the numbers in the entries below)
Full audit in [02-metrics-audit.md](02-metrics-audit.md): 14 flaws found and fixed or documented, the checks that came out clean, and the Docker cross-check. The ones that changed numbers:
- **The first runs were on battery** (15–23% charge), which made times ~1.5–2× slower. Engine ratios held because the runs were interleaved. Every result now records its power source and warns when it isn't AC. **Verified** (`pmset -g log`).
- **On Linux, `ru_maxrss` inherits the parent's peak** across spawn, so in-process peaks inside Docker were floored at the orchestrator's RSS. Fixed (`VmHWM`). macOS numbers were unaffected. **Verified.**
- **Relate's file size tracks allocated capacity, not content.** The same 142,619 conjunctions add 3.7 MB to a master copy but 47 MB to a subgraph store. **Verified.**
- Opencost charged the subgraph strategy for indexing the whole catalogue on every task. Kuzu's lazy open hid load cost, so time to first answer is now reported. The result hash treated 2e-08 as 0. q11 had ties in its sort order.

**Kernel cross-check (Docker, cgroup v2).**
- CPU per phase matches the in-process figures to ±0.02 cores.
- Memory matches to within ~3–10% for Relate. Kuzu's in-process RSS reads 35–130 MB above the kernel's anon figure, consistent with file-backed pages counted in RSS.
- No OOM kill at 4 GB or at 1 GB. At 1 GB, both containers touched the limit, mostly through the harness's own parsed data plus page cache.
- **Relate's open is multithreaded:** 481 ms with 4 CPUs vs 728 ms with 1 (+51%). Its queries and Kuzu's don't change between 1 and 4 CPUs. **Verified.**

Native compare on AC, 3 interleaved repeats, warm medians in ms (spreads mostly ≤5%; no unstable hashes; no phase mismatches):

| Query | Relate | Kuzu | kuzu:1 |
|---|---|---|---|
| q01 counts by type | 18.2 | **2.05** | 1.89 |
| q02 object card (lookup by id) | **0.058** | 8.94 | 8.23 |
| q03 | 5.44 | **3.58** | 3.30 |
| q04 | 20.6 | **9.47** | 9.13 |
| q05 launch siblings | **0.43** | 2.74 | 2.50 |
| q06 | 251.0 | **77.8** | 76.8 |
| q07 (reference) | 26.8 | 18.5 wrong | 17.9 wrong |
| q07@kuzu (rewrite) | – | 19.2 | 18.8 |
| q08 | 244.7 | **31.4** | 30.7 |
| q09 | 76.3 | **11.3** | 12.9 |
| q10 two-step exposure | **0.11** | 1.19 | 0.86 |
| q11 series triage | 243.8 | **127.3** | 124.0 |

| Metric (native, AC) | Relate | Kuzu | kuzu:1 |
|---|---|---|---|
| master build s (1 sample) | 4.41 | 0.63 | |
| master file MB (disk, incl. slack) | 66.1 | 23.2 | |
| overlay load s (143k-row week) | 3.62 | 0.46 | 0.51 |
| first open, fresh process ms | 411 | 17 | 17 |
| **time to first answer ms** | 435 | 27 | 26 |
| one session: open + all 11 ms | 1,394 | 355 | 352 |
| one session: MB after open | 372 | 96 | 96 |
| **one session: engine peak MB** | 483 | 205 | 192 |
| one session: cores | 1.54 | 1.11 | 1.03 |

What this shows:
- Relate wins only on indexed point lookups (q02, q05, q10: 6–150× faster).
- Kuzu is 1.5–8× faster on everything that scans or aggregates, reaches its first answer ~16× sooner, and uses less than half the memory.

Open cost on AC, totals in ms (subgraph totals include the per-task extraction):

| Engine · series | Full copy | Subgraph | Engine peak MB, full / subgraph |
|---|---|---|---|
| Relate · ONEWEB (656 members, 2.3k conj.) | 411 | **148** | 253 / **48** |
| Relate · STARLINK (12.4k members, 143k conj.) | **3,269** | 3,771 | 391 / 253 |
| Kuzu · ONEWEB | **170** | 357 | 282 / 413 |
| Kuzu · STARLINK | **551** | 873 | 329 / 453 |

The conclusion holds. For a small task, a Relate subgraph is 2.8× faster than opening the full copy and uses 5× less memory. Relate's overlay load dominates big tasks. Kuzu should open the big store. Answers are the same in every cell.

Evidence:
- `results/compare-relate+kuzu+kuzu-1-20261205T033144+0000.json`
- `results/opencost-{relate,kuzu}-20261205T0333*.json`
- `results/docker/cpus4-mem4g/summary.txt`, `results/docker/cpus1-mem1g/summary.txt`
- Battery-era runs: `results/archive/on-battery/`

Status: verified.

## 2026-12-05 · corrections from a second review (Gemini) of the engine comparison
The review checked the comparison for errors. Its main question was whether Kuzu's speed came from returning wrong results. It doesn't: 10 of 11 reference queries have identical result hashes, and the counts match the raw CSV. Four distortions it reported, each re-checked here:
- **Relate keeps memory after `close()`.** Opening and closing the 66 MB master six times in one process: RSS after close stayed at 210–277 MB and crept up each cycle. The bench's per-query cold-open phase (11 open/close cycles) therefore overstated Relate's footprint (699 MB). The one-session phase gives the steady state: **375 MB after open, 481 MB peak**, vs Kuzu's 119 / 192–207. The compare table now leads with the session rows, and the entry above uses them. Design consequence: a long-lived on-board process that runs many Relate tasks holds on to that memory, so run each task in its own process if memory must come back. **Verified.**
- **Kuzu skips its primary-key index for parameters.** `MATCH (o:Object {norad_id: 25544})` uses `PRIMARY_KEY_SCAN` (0.18 ms). The same lookup with `$id` scans all 71k nodes (3.3 ms, 19× slower). `WHERE o.norad_id = $id` is no better. q02 falls from 16.6 to 11.2 ms with a literal, still 150× slower than Relate's 0.07 ms. The pack keeps parameters because applications and LLM tools send parameters, but Kuzu's lookup numbers include this planner gap. **Verified.**
- **The open-cost experiment ran q07 twice on Kuzu** (reference + rewrite) and once on Relate. Fixed: the rewrite now replaces the reference there (`opencost.task_specs`, tested), and cross-engine answers are checked too. Totals moved by under 6%. **Verified.**
- **The build and overlay speeds compare different load paths:** Kuzu bulk-loads with `COPY` from Arrow, while Relate inserts through Cypher `UNWIND … CREATE`, because its `LOAD CSV` refuses local files. That's Relate's best available path today, but the 6× and 9× load gaps measure the load paths as much as the storage engines. Kuzu's bulk load also costs memory: 419–448 MB peak even for the 12 MB OneWeb task store. **Verified** (the setup is as described).
- The review also reported, from `PROFILE`, that Kuzu plans q02's `OPTIONAL MATCH`es as hash joins that scan all 71,518 `OWNED_BY` relationships to find one owner. That fits the numbers, but I haven't re-run the profile: **unverified.**

## 2026-12-05 · E1 · open cost: full task copy vs extracted task subgraph
- Task: triage one series' close approaches for the week (q07 + q11). Both strategies get the same conjunction overlay (only the conjunctions touching the series), so they differ only in the base graph. Each strategy runs in its own process. Every engine runs one correct query per task question (Kuzu runs its q07 rewrite *instead of* the reference). Both strategies give **identical result hashes**, on both engines and across engines, so the subgraph cut (members + partners → parent, owner, launch, site) is complete.
- Total task time in ms. Subgraph totals include the service-side extraction (about 250–300 ms, mostly indexing the whole catalogue's edges, which a long-lived service would do once):

  | Engine · series | Full copy | Subgraph | Engine peak MB, full / subgraph | Store MB, full / subgraph |
  |---|---|---|---|---|
  | Relate · ONEWEB (656 members, 2.3k conj.) | 696 | **512** | 253 / **47** | 66 / 2.3 |
  | Relate · STARLINK (12.4k members, 143k conj.) | **6,069** | 7,230 | 403 / 252 | 70 / 72 |
  | Kuzu · ONEWEB | **284** | 791 | 276 / 419 | 24 / 12 |
  | Kuzu · STARLINK | **1,026** | 1,640 | 338 / 448 | 41 / 32 |

- Relate: for a small task, the subgraph is faster (no 560 ms open) and uses **5× less memory** (47 MB). For a big task the overlay load dominates (5 s for 143k conjunctions), so the base graph barely matters.
- Kuzu: opening is cheap (about 40 ms), so a full copy always wins on time. Building a new store costs more than opening a big one, and Kuzu's bulk load also raises peak memory.
- Conclusion: **with Relate, small extracted task graphs are the right shape** for on-the-fly work, especially where memory is tight (on board). With Kuzu, open the big store and query it.
- Rerun after a review found Kuzu ran q07 twice (reference + rewrite) while Relate ran it once. Fixing that moved Kuzu's totals by under 6% and changed no conclusion.
- Evidence: `results/opencost-relate-20261205T024548+0000.json`, `results/opencost-kuzu-20261205T024557+0000.json`.
- Status: verified.

## 2026-12-05 · E1 · Relate vs Kuzu on the real catalogue + one week of conjunctions
- Same GraphData, same query pack, same machine. Each phase (build, overlay, cold/warm queries, one-session run) ran in its own spawned process. "Engine MB" = peak RSS minus the interpreter's RSS before the engine was imported. Engines: relate-db 1.5.0; kuzu 0.11.3 (the last release, 2025-10-10; the project looks unmaintained), with default threads and with 1 thread.
- **Answers:** all 11 reference queries return identical result hashes on both engines, except q07 on Kuzu (bug below).
- **Kuzu correctness bug (0.11.3):** in a grouped `RETURN`, combining `count(DISTINCT x)` with any other aggregate returns 0/null for the others. Even `count(*)` returns 0. Reproduction on the fixtures:

  ```
  MATCH (:Series {name:'STARLINK'})<-[:IN_SERIES]-(a)-[c:CLOSE_APPROACH]-(d)-[:FRAGMENT_OF]->(p)
  RETURN p.name, count(DISTINCT a), count(c)   →  ['FENGYUN 1C', 2, 0]   (correct: 2, 3)
  ```

  Each aggregate alone is right. The rewrite in `Query.variants["kuzu"]` matches the reference. My first rewrite grouped by parent node instead of parent name: it passed on the fixtures but failed on real data (many parents are named "CZ-4 R/B"). The hash comparison caught it, and `test_q07_variant_handles_shared_parent_names` now covers it.
- Build, load, storage and memory:

  | | Relate | Kuzu |
  |---|---|---|
  | Master build (78,775 nodes / 200,655 rels) | 8.0 s | **1.3 s** |
  | Master file | 66 MB | **23 MB** |
  | Overlay load (189k rels) | 6.9 s | **0.75 s** |
  | Open read-only | 630–680 ms | **23 ms** |
  | One session: open + all 11 queries | 2.5–2.7 s | **0.7 s** |
  | One session: engine MB after open / peak (master + overlay) | 375 / 481 | **119 / 192–207** |

- Queries (warm median ms) split cleanly by workload:

  | Workload | Queries | Relate | Kuzu |
  |---|---|---|---|
  | Point lookup / short traversal | q02, q05, q10 | **0.08–0.72** | 1.6–17 (q02: 11 with a literal key, see below) |
  | Scan + aggregate over 71k objects | q01, q03, q04 | 10–37 | **4–17** |
  | Scan + aggregate over 189k conjunctions | q06, q08, q09, q11 | 156–492 | **22–250** |
  | 3-hop selective | q07 | 46 | 33 (variant 36) |

  Relate is 20–200× faster on lookups and traversals (in-memory, pointer-chasing). Kuzu is 2–9× faster on scans and aggregations (columnar). Kuzu with 1 thread is no slower, so parallelism isn't the reason.
- **Relate loading finding:** `UNWIND $rows AS r CREATE (n:L) SET n = r` is **3.7× slower** than `CREATE (n:L {a: r.a, ...})`: 6.5 s vs 1.7 s for 71k objects with about 15 properties each. A unique constraint created before the load costs about 15% more than one created after. With both changes, the master build dropped from 13.2 s to 8.0 s and the file from 76 to 66 MB. Batch size (1k–50k rows) makes no difference. `LOAD CSV` exists but refuses local files ("file unavailable").
- Relate's open cost and memory point the same way: it loads the whole store into memory, at about 5.7× the file size in RSS right after opening (375 MB for the 66 MB task copy). So the study's claim that Relate's footprint is far below Kuzu's (unverified, from another dataset) **doesn't hold here**: Relate's file is 2.8× bigger and its steady-state memory about 2.3× higher (481 vs 207 MB peak).
- Memory figures vary by about 15% between runs. Treat them as ranges.
- Evidence: `results/compare-relate+kuzu+kuzu-1-20261205T020359+0000.json`, masters' manifests in `data/graphs/`.
- Status: verified.

## 2026-12-05 · correction and store open cost (prompted by a Gemini review)
- Correction: every measurement in this log ran on **relate-db 1.5.0** (this project's venv). Earlier entries said 1.2.0, the hackathon venv's version. The bench and manifest files always recorded 1.5.0.
- Opening a store costs time in proportion to its size, because Relate loads the whole file into memory. Read-only open, median of 5:

  | Store | Size | Open | First point query |
  |---|---|---|---|
  | Test fixture graph | 68 KB | 0.7 ms | 0.14 ms |
  | Real SSA master | 76 MB | 523 ms | 0.5 ms |

  Writable opens cost the same (524 ms). The E1 bench recorded 624–815 ms per open, because it opens a fresh session for every query on purpose, to time cold runs.
- Design consequence: for on-the-fly use, opening the store can cost more than all the queries together. So either (a) a task graph should be a small **extracted subgraph**, not a copy of the whole catalogue, or (b) one session should stay open for the whole task. The bench should report both.
- Status: verified.

## 2026-12-05 · E1 · first run on real CelesTrak data
- Data, downloaded by hand and registered with `otfsat import` (manifests in `data/raw/*/manifest.json`):
  - `satcat.csv`: 6.8 MB, 71,518 objects, SHA-256 `53548408…`
  - `sort-minRange.csv`: 21.4 MB, 189,056 conjunctions over 7 days, SHA-256 `dc0258d8…`
- Master build: **78,775 nodes and 200,655 relationships in 13.2 s**. File **76 MB**. No missing endpoints.
- The `.rl` size was byte-identical (76,136,448) before and after adding 13k `FRAGMENT_OF` edges. Relate seems to grow the file in large fixed steps, so file size is a coarse measure. Compare engines on data size after a compaction step, if Relate has one (check).
- Debris → parent links (`FRAGMENT_OF`): matching names only ("FENGYUN 1C DEB" → "FENGYUN 1C") links **52%**. Adding the rocket-body rule ("DELTA 1 DEB" → "DELTA 1 R/B") raises it to **88%**: 18,625 by name, 12,955 by rocket body, 1,234 ambiguous (several stages, e.g. `SL-6 R/B(1)` and `R/B(2)`), and 3,147 not named "… DEB" (e.g. `SL-6 PLAT`, `WESTFORD NEEDLES`).
- Sanity checks against known history: the largest breakups come out as FENGYUN 1C (3,532 fragments, 2,310 still in orbit), COSMOS 1408 (1,806 fragments, 3 in orbit, consistent with the 2021 ASAT test debris having decayed) and COSMOS 2251 (1,714). The breakups whose debris come closest to Starlink most often are CZ-6A R/B, FENGYUN 1C and COSMOS 2251.
- Data quirks to remember:
  - The ISS "launch" `1998-067` has 418 sibling payloads, because CelesTrak gives satellites deployed from the ISS the ISS's designator. `LAUNCHED_ON` means "shares an international designator", not "rode the same rocket".
  - SOCRATES `MAX_PROB` reaches 0.48 for Starlink–Starlink pairs. It assumes nobody manoeuvres, so it overstates risk for manoeuvrable fleets. Don't present it as real collision risk.
  - 315 conjunction objects aren't in the catalogue (newer than the SATCAT snapshot) and were added as stub nodes.
- Overlay of 189,056 `CLOSE_APPROACH` edges onto a task copy: **9.0 s**.
- Queries (warm median): lookups and 2-hop traversals take 0.1–0.7 ms. Scans over all conjunctions take 147–481 ms (q06 riskiest, q08 owner pairs, q09 repeat offenders). The 3-hop Starlink → debris → breakup query (q07) takes 68 ms.
- Peak RSS for the whole process: **1.0 GB**. Most of it is probably Python holding 189k parsed rows plus the loader. Relate's own footprint is still unmeasured, and it matters for any on-board claim.
- Evidence: `results/bench-relate-20261205T010704+0000.json`, master manifest `data/graphs/ssa-master.manifest.json`.
- Status: verified.

## 2026-12-05 · skeleton · first scale run on a synthetic catalogue
- Setup: a synthetic SATCAT in the real column layout with 76,563 objects (55,578 debris), and 40,000 synthetic SOCRATES rows. Generated in the scratchpad, not real data. MacBook (darwin arm64), Python 3.12, relate-db 1.5.0.
- Master build: 83,694 nodes and 220,332 relationships in **13.9 s**. No missing endpoints.
- `.rl` file size: **77 MB**. That's far above what the study suggests (it reports 4.7 MB for 34,628 nodes and 77,724 rels, unverified). Our objects carry about 15 properties each. Check against the real catalogue, and test whether reopening the file and closing it cleanly shrinks it.
- Overlay of 40,000 `CLOSE_APPROACH` edges onto a task copy: **1.9 s**.
- Query pack, warm median: point lookups and 2-hop traversals take under 1 ms. Full scans with aggregation take 12–184 ms.
- q06 (riskiest approaches) went from **461 ms to 117 ms** with an identical result hash. The change: rank and `LIMIT` before the `OPTIONAL MATCH` owner lookups. Query shape matters in Relate. The planner doesn't push `LIMIT` below `OPTIONAL MATCH`.
- Peak RSS for the whole process (loader, build, bench): 545 MB. It's an upper bound, not Relate's own footprint.
- Status: verified (synthetic data). Repeat on real data.

## 2026-12-05 · Relate 1.5.0 behaviour (probe scripts in the session scratchpad, now covered by `tests/test_skeleton.py`)
- `relate.connect(path, read_only=True)` refuses writes: `WriteOnReadOnlyAccessDatabase`. Opening read-only leaves the file's checksum unchanged. **Verified.**
- A read-only connection **can't** open while a writer holds the store: `OperationalError: storage locked`. So readers and the writer must take turns, even in the same process. **Verified.**
- `Connection.statement_timeout` (seconds) cancels a long statement with `OperationalError: query timed out` and keeps the connection usable. RelateLens assumed there was no timeout and runs queries in a killable child process. That's no longer needed for timeouts. **Verified.**
- `shortestPath((a)-[:R*..10]->(b))` works. The study's "no shortest path" holds only for GDS-style algorithm libraries, not for Cypher's `shortestPath`. **Verified.**
- `CREATE CONSTRAINT ... REQUIRE n.k IS UNIQUE`, `CREATE INDEX`, `SHOW INDEXES` and `SHOW CONSTRAINTS` all work. **Verified.**
- `UNWIND $rows AS r CREATE (n:L) SET n = r` bulk-creates nodes from parameter maps. 50k nodes take 0.6 s, 50k relationships matched on a unique key take 0.9 s. **Verified.**
- A `.rl` store is one file. No WAL sidecar file appeared, so copying the file is a full copy. **Verified** (on a cleanly closed store).
