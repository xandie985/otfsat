# on-the-fly-satellite

Using [Relate](https://relatedb.ai), Neo4j's embedded in-memory graph database, to improve satellite workflows. The idea is small graphs that are built, queried and thrown away on the fly, on board or in the ground segment.

Status: the skeleton runs end to end on real CelesTrak data (catalogue plus one week of conjunctions). Only the Relate backend exists so far.

## Docs

- [`docs/00-baseline.md`](docs/00-baseline.md): what Relate is and isn't, design rules, reusable assets, open questions.
- [`docs/01-brainstorm.md`](docs/01-brainstorm.md): project directions scored against Relate's strengths, with a recommendation.
- [`docs/findings.md`](docs/findings.md): dated log of verified facts and measurements.

## Setup

```bash
uv venv --python 3.12 && uv pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

## Workflow

```bash
otfsat datasets                    # what's registered, where it comes from, its terms, what's downloaded
otfsat fetch satcat                # CelesTrak catalogue -> data/raw/satcat/ (+ manifest: URL, time, SHA-256)
otfsat fetch socrates              # CelesTrak SOCRATES conjunctions -> data/raw/socrates/
otfsat import satcat ~/Downloads/satcat.csv   # or register a file you downloaded yourself
otfsat build                       # catalogue -> data/graphs/ssa-master.rl (immutable, checksummed manifest)
otfsat queries                     # the SSA query pack
otfsat bench                       # task copy + conjunction overlay + query pack -> table + results/*.json
otfsat query "MATCH (o:Object {norad_id: 25544}) RETURN o.name" --socrates data/raw/socrates/sort-minRange.csv
```

`fetch` won't download again before the source's update interval has passed, and it stops on any non-200 response, as CelesTrak's usage policy asks.

## Layout

| Path | Role |
|---|---|
| `otfsat/datasets.py` | Dataset register (URL, terms, update interval) and polite downloader |
| `otfsat/model.py` | `GraphData`, the backend-neutral graph that every loader produces and every backend builds from |
| `otfsat/loaders/` | One loader per dataset: `satcat` (master graph), `socrates` (close-approach overlay) |
| `otfsat/store.py` | Immutable master + manifest; `task_copy()` makes a disposable copy and verifies the master's checksum before and after |
| `otfsat/backends/` | Engine interface. `relate` today; Kuzu, SQLite/DuckDB and networkx go here for comparisons |
| `otfsat/queries/ssa.py` | Query pack: question, hop count, reference Cypher, fully ordered results |
| `otfsat/bench.py` | Runs a pack on a task copy: cold/warm timings, result hashes that compare across engines |

## Graph (SSA scenario)

```
(:Object)-[:LAUNCHED_ON]->(:Launch)-[:FROM_SITE]->(:LaunchSite)
(:Object)-[:OWNED_BY]->(:Owner)
(:Object)-[:FRAGMENT_OF]->(:Object)          derived from debris names
(:Object)-[:IN_SERIES]->(:Series)            derived from payload names
(:Object)-[:CLOSE_APPROACH {tca, min_range_km, max_prob, ...}]->(:Object)   overlay, task copy only
```

Earlier work: the Relate hackathon project RelateLens at `~/Documents/hackathon/relate-hackathon/relatelens`.
