# Direction A prototype: alarm → root cause on the Shuttle bus-loss graph (2026-12-05)

*Snapshot note: this document records the initial 2026-12-05 v1 prototype (before adding `Signal` nodes, `SUPPLIES` links, and the "Possible" parser fix). For current committed store counts (`3,477` nodes, `6,172` relationships, `2.2 MB`), see [`README.md`](../README.md) and [`docs/findings.md`](findings.md).*

Question: a set of crew indications appears together. Which single bus loss explains them? The graph comes from NASA's own fault tables, not from a model we invented. Both engines answer the question in Cypher.

Code: `otfsat/loaders/shuttle_mal.py` (parser), `otfsat/fdir.py` (scores, evaluation), `tests/test_shuttle_mal.py`.

```bash
otfsat fetch shuttle-mal                       # JSC-48027 PDF -> data/raw/shuttle-mal/ (+ manifest, SHA-256)
otfsat --backend relate fdir build             # PDF -> data/graphs/fdir-master.rl
otfsat --backend kuzu fdir build               #     -> data/graphs/fdir-master.kuzu
otfsat fdir eval --backends relate,kuzu        # sweep; --frac 0.2,0.4,0.7 --distractors 0,3,10 --trials 5
```

## 1. Source and graph

**Source.** *Malfunction Procedures*, JSC-48027, Generic Rev F, 2004. Rights and provenance are in the README, under "Where the data lives".

**Tables used.** The EPS bus-loss tables: SSR-10 to SSR-148, which is 215 table bands on 184 pages. Each table is one bus at one location. For example, "MNA DA1" is main bus A lost at distribution assembly 1, and "AC2 MMC4" is AC bus 2 at mid motor controller 4. That gives 120 tables in all.

**Graph.**

```
(:Bus {name, ssr})-[:POWERS {text, panel, qualifier, note_refs}]->(:Equipment {key, name})
(:Bus)-[:INDICATES {text, panel, category}]->(:Indication {key, text})
(:Bus)-[:INDICATES_IF {text, condition, panel, category}]->(:Indication)    "If ...:", "During ...:", "When ...:"
(:Bus)-[:FEEDS {text}]->(:Bus)                                              "MNA pwr to ESS2CA, ESS3AB"
```

**Provenance.** Every edge carries `source_page` (PDF page) and `page_label` (the book's page, e.g. "7-96").

**Counts.**

| Element | Count |
|---|---|
| Bus | 128 (120 with their own table; 8 named only as feed targets) |
| Equipment | 1,695 |
| Indication | 938 |
| POWERS | 3,183 |
| INDICATES | 1,453 |
| INDICATES_IF | 369 |
| FEEDS | 60 |

Master files are 2.0 MB on Relate and 13.4 MB on Kuzu. They take 0.15 s and 0.29 s to build, from a 22 s PDF parse.

**Not loaded yet:** the ACTIONS and NOTES columns, the decision-tree procedures, and the C&W book.

## 2. How the parser works, and how good it is

The parser is deterministic: word positions from pdfplumber, then layout rules read off the pages. No LLM is involved. Every rule has a synthetic test in `tests/test_shuttle_mal.py`.

**Layout rules found along the way**, each confirmed on rendered pages:

- **Column base x.** All tables share one layout. Item text starts 2.9 pt right of the column border (210.0 for EQUIP, 332.9 for CREW), so the base is measured from the header word.
  - Guessing it per page failed in both obvious ways. The minimum is moved by stray panel labels; the mode is wrong where wrapped lines outnumber items.
- **Line roles by indent:**
  - A hanging indent of about 5.8 pt continues the line above.
  - An indent of 11.5 pt or more is a sub-item.
  - Lines after "Heading:" are separate items, and they can nest ("ROEU" > "AC1 PBM MMC 1 pwr to:" > items).
- **Ditto lines.** These are printed indented, with the repeated prefix as invisible text. The text layer keeps the prefix, so an item comes out whole: "Port Lat 7–12 Mtr 1" / "[Port] Dpy/Sto Mtr 1".
- **Note numbers** sit left of the column (x 195.6/199.9). A number *at* the base x is content ("6 Ku–Band Temp Meas").
- **Panel lines and qualifiers.** In EQUIP, panel lines ("(R2)", "(MA73C)") head a box of items. "(OV105 only)" qualifies one item. In CREW, panel lines and category lines ("(COMM LOST)") head blocks.
- **Stacked tables.** Some pages hold two or three tables (SSR-49a/b/c, SSR-90/91), so each title starts its own band. Before this fix, 32 tables were missed or mixed into a neighbour.

**Quality checks:**

- **Cross-check against an independent parser (pypdf).** Each edge's text, alphanumerics only, must occur in pypdf's text of the cited page.
  - Results: POWERS 99.87% (3,179/3,183), INDICATES 99.31%, INDICATES_IF 99.19%, FEEDS 95% (57/60; the 3 misses are one item expanded to 3 targets).
  - I read every miss: pypdf puts a note number mid-phrase ("Sig\n35 Condr", "CABPL1,2,3\n3 Buses"), so the parser is right.
  - What this check can't catch: two items wrongly joined into one, if the joined text is still contiguous on the page.
- **Hand checks against rendered pages.** Full tables on pages 467, 473, 489, 494, 502, 506, 547, 548, 552, 566, 572, 578 and 579 were checked. Each discrepancy found became a rule above.
- **Known remaining errors:**
  - 7-100: "WCS Sep Fan" / "1 Mtr Relay" is split. It's a hand-broken ditto line; pages 7-125 and 7-159 print it as one item.
  - 7-179: a note reference "(2)" is glued into an indication.
  - 25 duplicate edges were dropped (same bus, same item, repeated on a continuation page).

## 3. Scores

Both scores are computed by the engine, in shared Cypher (`fdir.SCORES`), over unconditional indications (INDICATES) only.

- **`f1` = 2 · matched / (observed + bus's indications).** It rewards explaining everything that was seen, and nothing more.
- **`tfidf`: cosine between the observation and the bus's indications.** Each indication is weighted by log10(buses / buses showing it). "MASTER ALARM lt/tone – on" is on dozens of tables and says little.
  - The query leaves out the observation's own norm; it's the same for every bus, so the ranking doesn't change.
  - It recomputes each indication's weight and each bus's norm on every query. Both are fixed by the master, so storing them at build time would let it start from the observed keys, as `f1` does. That isn't measured yet.

**Ranking.** The engines return every candidate's score. Python rounds scores to 9 digits and breaks ties by name, so both engines rank identically when they compute the same numbers.

**Why FEEDS isn't followed.** The fed buses have redundant supplies. ESS2CA is fed by MNC and MNA, and the CNTL buses by two mains each. Losing one main bus doesn't take them down, and each table already lists the effects of its own loss. Adding a fed bus's indications to its feeder would be physically wrong.

## 4. Evaluation

**This is an inverse problem built from the same tables.** It measures how separable the 120 bus losses are under partial, noisy observation. It does not measure performance on a real flight.

**Cases.**

- **Which buses.** The 84 buses with at least 3 unconditional indications.
- **What's observed.** In each setting, the share of the bus's indications given below, chosen at random, plus d indications of other buses as distractors.
- **Volume.** 5 trials per bus per setting, with a fixed seed. Every engine gets the same 3,780 cases.

**Twins.** One group of buses can't be told apart because they have identical indication sets: AC1 MMC3, AC3 MMC2 and AC3 MMC4. Each has a single indication, "SM (BFS SM 63) PL BAY DOORS", so all three fall below the 3-indication cut.

**Coverage.** Only 100 of the 120 tables have any unconditional indication; the other 20 list equipment only, or only conditional indications. The IDF weight uses N = 100.

**Quality** (identical on both engines; run `results/fdir-multi-20261205T052618+0000.json`, AC power):

| Setting (observed + distractors) | Median observed | f1 top-1 | f1 top-3 | tfidf top-1 | tfidf top-3 |
|---|---|---|---|---|---|
| 20% + 0 | 2 | 0.864 | 0.988 | **0.914** | 0.995 |
| 20% + 3 | 5 | **0.836** | 0.983 | 0.788 | 0.943 |
| 20% + 10 | 12 | **0.738** | 0.948 | 0.619 | 0.907 |
| 40% + 0 | 4 | 0.974 | 0.995 | 0.971 | 0.998 |
| 40% + 3 | 7 | 0.986 | 1.000 | 0.960 | 0.991 |
| 40% + 10 | 14 | 0.983 | 1.000 | 0.952 | 0.993 |
| 70% + 0/3/10 | 7–17 | 1.000 | 1.000 | 0.998 | 1.000 |

At most 3% of top-1 hits in any setting are won only by the name tie-break.

What it shows:

- **The tables are highly separable.** With 40% of a bus's indications seen, the right bus is first 95–99% of the time, even with 10 unrelated indications mixed in.
- **With few clean observations, TF-IDF does better:** two alarms, no noise.
- **Once distractors appear, F1 does better.** A rare distractor gets a large TF-IDF weight and pulls the ranking toward the wrong bus.

**Cost** (median and p95 per query, ms; one read-only session per engine, in its own process):

| Engine | f1 median | f1 p95 | tfidf median | tfidf p95 | Open ms | Engine peak MB | Agreement |
|---|---|---|---|---|---|---|---|
| Relate 1.5.0 | 3.42 | 8.94 | 9.22 | 9.90 | 11 | **60** | reference |
| Kuzu 0.11.3 | **1.83** | **2.09** | **4.04** | **4.63** | 18 | 687 | 100% / 100% |
| Plain Python dicts | 0.03 | 0.06 | 0.04 | 0.08 | – | – | 100% / 100% |

Build engine peak was 34 MB for Relate and 280 MB for Kuzu.

**Answer checks.** A pure-Python implementation of both scores (`fdir.py_answers`) agrees with both engines on all 3,780 cases. It is an independent check that the Cypher computes what it claims to.

## 5. Engine findings (all verified on this graph)

**Relate:**

- **Reading a relationship property costs about 0.6 µs per edge.** Counting 1,822 INDICATES edges takes 8 µs; filtering them on `r.conditional` takes 1.1 ms. Kuzu takes 0.23 ms either way.
  - Hence `INDICATES_IF` as its own relationship type rather than a boolean flag. It's the same graph and the same queries for both engines.
- **A label check on an endpoint the schema already fixes costs about 0.5 µs per row.** Dropping `:Indication` from `(b)-[:INDICATES]->(j)` took F1 from 2.8 ms to 1.9 ms. Kuzu didn't change.
- **Fixed per-query overhead is tiny.** `RETURN 1` takes 10 µs on Relate vs 85 µs on Kuzu, and nine point lookups take 31 µs vs 318 µs. Relate loses on aggregation over a few thousand rows because of per-row property access (about 1 µs per value read), not because of query setup.

**Kuzu 0.11.3:**

- It rejects `sum()` over a value derived from an earlier `count()` ("nested aggregation"); the fix is a `COUNT { MATCH ... }` subquery.
- It needs the `MATCH` keyword inside `COUNT {}`.
- Its `log()` is base 10, while Relate's is natural, so the queries use `log10`.
- It rejects parameters a query doesn't use.
- Its RSS grows to about 690 MB across 7,560 queries on a 13 MB store. Part of that is likely file-backed pages (see 02-metrics-audit.md, Docker cross-check).

**pdfplumber** caches every page it has read. Parsing 917 pages peaked at 2.9 GB until each page is closed after use; it now peaks at 68 MB.

## 6. What this says about Relate for this use

- **Memory fits the "on board, in memory" story.** The whole fault graph is a 2 MB store, and a session needs about 60 MB of engine memory, 11× less than Kuzu.
- **Speed doesn't need a graph engine at this size.** Both engines are 50–300× slower than a Python dict for this one-hop question. An engine has to earn its place with things a dict doesn't give for free:
  - **provenance:** every answer can cite its source page
  - **ad-hoc questions** over the same data: "what equipment do these alarms imply is lost?" is a two-hop POWERS/INDICATES join
  - **multi-fault reasoning over FEEDS with redundancy:** "which buses lose *all* their feeds if MNA DA1 and MNB DA2 both fail?"
  - **a read-only query service** (MCP) over a verified graph

## 7. Next steps

1. **Real incidents.** Find two or three documented Shuttle EPS anomalies on NTRS (STS-93's AC short at launch is a candidate) and replay their observed indications. That is the only non-circular test.
2. **Multi-fault query.** Use FEEDS plus redundancy ("lost when all feeders are lost") as the first question that needs more than one hop.
3. **More of the book.** Load the ACTIONS column (crew actions per bus loss) and the EPS decision-tree procedures: alarm → procedure → diagnosis.
4. **Query service.** Optionally, expose the master read-only over MCP. Any agent-built graph stays separate and labelled unverified.
