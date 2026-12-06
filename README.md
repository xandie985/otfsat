# on-the-fly-satellite

Using [Relate](https://relatedb.ai), Neo4j's embedded in-memory graph database, to improve satellite workflows. The idea is small graphs that are built, queried and thrown away on the fly, on board or in the ground segment.

Status: two scenarios, both on Relate and Kuzu.

- **SSA:** real CelesTrak data (catalogue plus one week of conjunctions), with a side-by-side comparison and an open-cost experiment.
- **Fault isolation (Direction A):** a fault graph parsed from NASA's Shuttle bus-loss tables, which answers "which bus loss explains these alarms?".

Results are in [`docs/findings.md`](docs/findings.md).

## Docs

- [`docs/00-baseline.md`](docs/00-baseline.md): what Relate is and isn't, design rules, reusable assets, open questions.
- [`docs/01-brainstorm.md`](docs/01-brainstorm.md): project directions scored against Relate's strengths, with a recommendation.
- [`docs/findings.md`](docs/findings.md): dated log of verified facts and measurements.
- [`docs/02-metrics-audit.md`](docs/02-metrics-audit.md): every metric, how it's measured, what it includes, known caveats.
- [`docs/03-small-datasets.md`](docs/03-small-datasets.md): small, graph-shaped public datasets (and agency licences); why the Shuttle Malfunction Procedures.
- [`docs/04-fdir-prototype.md`](docs/04-fdir-prototype.md): the bus-loss parser, its quality checks, the root-cause evaluation and engine costs.

## Setup

```bash
uv venv --python 3.12 && uv pip install -e ".[dev]"     # dev includes Kuzu + pyarrow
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
otfsat --backend kuzu build        # the same master for another engine (data/graphs/ssa-master.kuzu)
otfsat compare --backends relate,kuzu,kuzu:1 --repeat 3   # engines interleaved; medians ± range, answer hashes
otfsat report results/compare-*.json          # re-print a saved result
otfsat opencost --series STARLINK ONEWEB       # full task copy vs extracted task subgraph
otfsat query "MATCH (o:Object {norad_id: 25544}) RETURN o.name" --socrates data/raw/socrates/sort-minRange.csv

otfsat fetch shuttle-mal           # NASA JSC-48027 Malfunction Procedures PDF (4.9 MB)
otfsat --backend relate fdir build # bus-loss tables -> data/graphs/fdir-master.rl (likewise --backend kuzu)
otfsat fdir eval                   # alarms -> root-cause bus on both engines: top-1/top-3 sweep, latency, memory
```

### Docker (resource usage under limits)

```bash
docker/run.sh                       # 4 CPUs, 4 GB, swap off; one container per engine
CPUS=1 MEM=1g TAG=small docker/run.sh   # constrained profile; OOM kills are recorded
```

Each container runs build + compare + opencost under `otfsat.cgmon`, which samples the kernel's cgroup accounting (memory.peak, anon vs page cache, CPU). The script then prints, per phase, the cgroup figures next to the in-process ones (`results/docker/<TAG>/summary.txt`).

Every result records the power source; `compare` and `opencost` warn when a laptop isn't on AC (battery made runs ~2× slower here).

`fetch` won't download again before the source's update interval has passed, and it stops on any non-200 response, as CelesTrak's usage policy asks.

## Layout

| Path | Role |
|---|---|
| `otfsat/datasets.py` | Dataset register (URL, terms, update interval) and polite downloader |
| `otfsat/model.py` | `GraphData`, the backend-neutral graph that every loader produces and every backend builds from |
| `otfsat/loaders/` | One loader per dataset: `satcat` (master graph), `socrates` (close-approach overlay), `shuttle_mal` (bus-loss tables from the PDF, with an independent cross-check) |
| `otfsat/store.py` | Immutable master + manifest; `task_copy()` makes a disposable copy and verifies the master's checksum before and after |
| `otfsat/backends/` | Engine interface: `relate`, `kuzu` (schema inferred from GraphData, bulk `COPY` from Arrow) |
| `otfsat/queries/ssa.py` | Query pack: question, hop count, reference Cypher, fully ordered results, engine-specific `variants` |
| `otfsat/bench.py` | Runs a pack on a task copy, each phase in its own process: timings, engine memory, result hashes |
| `otfsat/opencost.py` | Full task copy vs extracted task subgraph, with an answer-equality check |
| `otfsat/fdir.py` | Root-cause scores (shared Cypher), inverse-problem evaluation, a pure-Python reference scorer |
| `otfsat/cgmon.py` | cgroup v2 monitor for containers, and per-phase slicing of its samples |
| `docker/` | Pinned image (`requirements.lock`) and `run.sh` |

## Graph (SSA scenario)

```
(:Object)-[:LAUNCHED_ON]->(:Launch)-[:FROM_SITE]->(:LaunchSite)
(:Object)-[:OWNED_BY]->(:Owner)
(:Object)-[:FRAGMENT_OF]->(:Object)          derived from debris names
(:Object)-[:IN_SERIES]->(:Series)            derived from payload names
(:Object)-[:CLOSE_APPROACH {tca, min_range_km, max_prob, ...}]->(:Object)   overlay, task copy only
```

## Graph (fault isolation, Shuttle bus-loss tables)

```
(:Bus {name, ssr})-[:POWERS]->(:Equipment)
(:Bus)-[:INDICATES]->(:Indication)          unconditional crew indications
(:Bus)-[:INDICATES_IF {condition}]->(:Indication)
(:Bus)-[:FEEDS]->(:Bus)                     "MNA pwr to ESS2CA"; fed buses have redundant supplies
```

Every edge carries `source_page` and `page_label`, the book's own page number.

Earlier work: the Relate hackathon project RelateLens at `~/Documents/hackathon/relate-hackathon/relatelens`.
