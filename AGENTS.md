# Agent guide: Shuttle fault graph

This repository ships a Relate store, `data/graphs/fdir-master.rl`: NASA's Space Shuttle bus-loss tables (Malfunction Procedures JSC-48027, Rev F) as a graph.

**Use it to answer:**
- "these alarms are on; which electrical bus loss explains them?"
- "what should the crew check next?"
- "what does that loss take out?"

**Cite the page.** Every relationship carries `page_label` (the book's page, e.g. "7–255") and `source_page` (1-based PDF page). Cite `page_label` for every fact you state.

## Connect

- **MCP:** the `shuttle-fdir` server in `.mcp.json`. It opens the store `--read-only` and gives two tools:
  - `read_cypher`, which rejects writes
  - `get_schema`
- **CLI:** `relate --database data/graphs/fdir-master.rl --read-only --mode envelope "<statement>"`.
  - Pass values with `--param name=<value>`; don't paste them into the statement.
- **Install Relate:** `curl -sSfL https://relatedb.ai/install.sh | bash`. It checks the release signature and installs to `~/.local/bin`.
- **Help:** `relate agent-context`.

Open the store read-only. Never write to the master. To experiment, copy the file first.

## Schema

```
(:Bus {name, ssr, has_ssr})                 a bus at one location: "MNA DA1" = main bus A at distribution assembly 1
  -[:POWERS {text, page_label, source_page, panel?, qualifier?, note_refs?}]->  (:Equipment {key, name})
  -[:INDICATES {text, page_label, source_page, panel?, category?}]->            (:Indication {key, text})
  -[:INDICATES_IF {condition, text, page_label, ...}]->                         (:Indication)   only if the condition holds
  -[:FEEDS {text, page_label}]->                                                (:Bus)  one of the target's supplies
  -[:SUPPLIES {basis, text, page_label}]->                                      (:Bus)  this loss takes that bus down
(:Indication)-[:OF_SIGNAL]->(:Signal {name})  one measurement, however each table words it
```

**Full-text indexes**, used with Relate's `SEARCH` clause:
- `signal_fts` on `Signal.name`
- `indication_fts` on `Indication.text`
- `equipment_fts` on `Equipment.name`

**How to read it:**
- An alarm an operator reports is a **Signal**.
- Map their words to signals with `signal_fts` first; names are terse ("FC2 COOL PUMP ∆P", "HYD QTY 2").
- A table lists *all* equipment lost and crew indications for that bus loss (book, page 7-92).
- A FEEDS target (ESS2CA, CNTLAB1, ...) has several supplies, so one bus loss removes only one of them.
- `SUPPLIES` holds only links the book states. Its `basis` is one of three:
  - `title`: "BUS LOSS: MNA FPC1 (Includes MNA FLC1, MNA FMC1, AC1)"
  - `title: all sub-buses`: "MNB DA2 (Includes all MNB sub–buses and AC2)", read as every `MNB <location>` table
  - `bus pwr item`: "MNA FMC1 Bus pwr" listed as lost on the MNA DA1 table

  Chains go up to 4 links deep, e.g. MNA DA1 → MNA FPC1 → AC1 → AC1 C → AC1 MMC1.

## Queries

The same statements are used in `otfsat/copilot.py`.

```cypher
// 1. words -> signals
MATCH (s:Signal) SEARCH s IN (FULLTEXT INDEX signal_fts FOR $q LIMIT 5) SCORE AS score
RETURN s.name AS signal, score ORDER BY score DESC

// 2. signals -> ranked bus losses (F1 of alarms covered vs. alarms the table lists); $n = size($obs)
UNWIND $obs AS o
MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(b:Bus)
WITH b, count(DISTINCT o) AS hit
MATCH (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
WITH b, hit, count(DISTINCT s) AS total
RETURN b.name AS bus, hit, total, 2.0 * hit / ($n + total) AS score ORDER BY score DESC LIMIT 5

// 3. why this bus: its indications, seen or not, with pages
MATCH (b:Bus {name: $bus})-[r:INDICATES|INDICATES_IF]->(i)-[:OF_SIGNAL]->(s)
RETURN s.name IN $obs AS seen, i.text, type(r) AS rel, r.condition, r.page_label ORDER BY seen DESC

// 4. what to check next: unseen signals only one candidate predicts
UNWIND $cands AS c
MATCH (b:Bus {name: c})-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) WHERE NOT s.name IN $obs
WITH s, collect(DISTINCT b.name) AS holders, collect(DISTINCT r.page_label) AS pages WHERE size(holders) = 1
RETURN holders[0] AS confirms, s.name AS signal, pages ORDER BY confirms, signal

// 5. what the loss takes out, and which fed buses keep another supply
MATCH (b:Bus {name: $bus})-[r:POWERS]->(e) RETURN e.name, r.panel, r.page_label ORDER BY r.page_label
MATCH (b:Bus {name: $bus})-[:FEEDS]->(t)<-[:FEEDS]-(o) WHERE o <> b RETURN t.name, collect(o.name) AS other_supplies
```

```cypher
// 6. what could have taken this bus down (stated chains)
MATCH p = (u:Bus)-[:SUPPLIES*1..4]->(:Bus {name: $bus})
RETURN [n IN nodes(p) | n.name] AS chain, [r IN relationships(p) | r.page_label] AS pages ORDER BY length(p)

// 7. one what-if round ($lost = failed buses so far): buses taken down, then fed buses with no supply left.
//    Repeat with the union until nothing new (otfsat/copilot.py whatif()).
MATCH (b:Bus)-[r:SUPPLIES]->(d:Bus) WHERE b.name IN $lost AND NOT d.name IN $lost
RETURN d.name AS bus, b.name AS via, r.basis, r.page_label
MATCH (t:Bus)<-[:FEEDS]-() WHERE NOT t.name IN $lost
WITH DISTINCT t, [(t)<-[:FEEDS]-(x) | x.name] AS supplies WHERE all(s IN supplies WHERE s IN $lost)
RETURN t.name AS bus, supplies
```

```cypher
// 8. procedure audit: tables alarms alone can never point to (no unconditional indication)
MATCH (b:Bus) WHERE b.has_ssr AND NOT (b)-[:INDICATES]->() RETURN b.name, b.ssr ORDER BY b.name

// 9. procedure audit: tables no alarm can tell apart (identical signal sets)
MATCH (b:Bus)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
WITH b, collect(DISTINCT s.name) AS sig
WITH sig, collect(b.name) AS tables WHERE size(tables) > 1
RETURN tables, sig
```

```cypher
// 10. the stated chain from one bus to another (SHORTEST path selector)
MATCH p = SHORTEST 1 (a:Bus {name: $from})-[:SUPPLIES]->+(b:Bus {name: $to})
RETURN [n IN nodes(p) | n.name] AS chain, [r IN relationships(p) | r.page_label] AS pages
```

**Before running your own Cypher** outside MCP, `otfsat cypher "<statement>"` asks Relate's `classify()` (a plan-only `EXPLAIN`) for the query type and refuses anything but a read. Over MCP the server is `--read-only` and rejects writes itself.

**What-if with a known failure:** `otfsat demo --fail "MNA DA1" --alarm "<new alarm>" ...` writes the failure into a task copy inside a transaction, diagnoses the new alarms against that state, and rolls back (`otfsat/sandbox.py`).

Or run it: `otfsat demo --fail "MNA DA1" --fail "MNB DA2"`. This lists what is lost and why, including the buses lost only in combination (CNTLAB1–3, CABPL1–3, ESS3AB).

Write new queries freely; the schema above is the whole graph. Examples:
- "which equipment is listed under both AC2 and MNB DA2?"
- "which buses have the most indications in common with MNA DA1?"

## Limits

Say these when they matter:
- **Unconditional only:** the scoring uses unconditional indications. Conditional ones (`INDICATES_IF`) depend on switch positions the graph doesn't know.
- **Some tables can't be told apart.** AC1 MMC3, AC3 MMC2 and AC3 MMC4 list the same single indication, so no alarm separates them.
- **Bus order is only partly known.** `SUPPLIES` holds what the book states, and nothing is inferred from overlapping equipment lists.
  - Reading "all MNB sub–buses" as every `MNB <location>` table, including `MNB R1A1`, is this project's reading of the title.
  - It decides some two-failure answers. The what-if output names the basis for each lost bus; say so when it matters.
- **Parser accuracy:** about 99.3–99.9% of edges match an independent text extraction (`docs/04-fdir-prototype.md`).
