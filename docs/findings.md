# Findings log

Newest first. Each entry gives the date, what was found, the evidence, and whether it's **verified** or **unverified**.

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
