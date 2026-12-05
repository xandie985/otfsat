# Metrics audit (2026-12-05)

This audit covers every number the experiments report: how it is measured, what it includes, what it does not include, and what was checked. It was prompted by the question "is the workflow free of flaws?". Part 1 lists the flaws found and fixed. Part 2 defines each metric. Part 3 lists the caveats that remain. Part 4 is the Docker cross-check against the kernel's own accounting.

Machine for all native numbers: Apple M5, 10 cores, 32 GB, macOS (Darwin 25.5), Python 3.12, relate-db 1.5.0, kuzu 0.11.3, **on AC power** (see #14). Docker: Docker Desktop 29.10.1, Linux VM with 10 vCPUs and 7.7 GB, cgroup v2, image `python:3.12.13-slim-bookworm` with pinned dependencies.

## 1. Flaws found and fixed

| # | Flaw | Effect on earlier numbers | Fix | Check |
|---|---|---|---|---|
| 1 | Every result came from a single run | No way to tell noise from difference | `compare --repeat N` (default 3) interleaves engines (A, B, A, B…) so drift hits both. Reports median ± half-range %. | Spreads mostly ≤5%. Relate q02 is ±13%, but it takes 0.08 ms, so timer noise dominates. |
| 2 | Kuzu opens lazily, so its "open ms" hid load cost inside the first query | Overstated Kuzu's open advantage | New metric: time to first answer (`ttfa_ms` = open + first query) | Kuzu 17 ms open → 27 ms TTFA; Relate 411 → 435 ms (native, AC) |
| 3 | The result hash rounded floats to fixed decimals, so a 2e-08 collision probability hashed the same as 0 | Two different answers could count as "same" | Floats are now normalised to 9 significant digits | Test `hash precision` |
| 4 | q11 had ties in its `ORDER BY`, so row order could legally differ between engines or runs | Possible false "NO" on answers | `c.tca` tie-break in both `ORDER BY`s | Hashes stable across 3 repeats × 3 engine configs |
| 5 | No CPU measurement: an engine using 4 threads looked the same as one using 1 | Hid parallelism, which matters on a CPU-limited on-board computer | Per-phase CPU time (getrusage, all threads); `cores` = CPU / wall | Relate session 1.54 cores; Kuzu 1.11; kuzu:1 1.03 (sanity check: the single-thread config is ~1) |
| 6 | The memory cost of importing the engine library was mixed into "engine peak" | Unclear whether memory belonged to the library or the data | `import_mb` recorded on its own | Relate 4 MB, Kuzu 24 MB natively (34 MB on Linux; includes pyarrow) |
| 7 | Only the warm median was kept | Couldn't see outliers | Every warm sample kept, plus min/max | n/a |
| 8 | Opencost charged the subgraph strategy for indexing the *whole catalogue's* edges, on every task | Subgraph totals inflated by ~250 ms per task | The edge index is a service cost: it is built once and reported, not charged. The per-task extraction (`extract_ms`) is still charged. | Relate ONEWEB subgraph total: 148 ms on AC (was 512 before the fix, on battery) |
| 9 | Opencost re-parsed the catalogue without checking it was the one the master was built from | A new download would silently compare different graphs | Refuses when the catalogue's SHA-256 differs from the master manifest's `input_sha256` | Test `opencost refuses a different catalogue` |
| 10 | No check that the same query gave the same answer in different phases | A phase-dependent bug would go unnoticed | `hash_mismatch_between_phases` (queries phase vs session phase); `compare` warns | None in the current runs |
| 11 | **Relate's store file size tracks allocated capacity, not content** (found in this audit) | "Store MB" for Relate isn't a content measure. Opencost showed the STARLINK subgraph store (16.9k nodes, 188k rels) as *bigger* than the full copy (78.8k nodes, 343k rels): 72.2 vs 69.8 MB. | Documented; Relate file sizes are reported as "file on disk" only | Probe below |
| 13 | **On Linux, a spawned child's `ru_maxrss` starts at its parent's peak** (found by the Docker cross-check) | In Docker, every in-process peak was floored at the orchestrator's RSS. Relate OneWeb subgraph read 399 MB, while the kernel saw a 27 MB rise. macOS is not affected, so the native numbers stand. | `peak_rss_mb` reads `VmHWM` from `/proc/self/status` on Linux, which resets at exec | Probe: a child using 18 MB under a 618 MB parent reported `ru_maxrss` 618 and `VmHWM` 18. Same probe on macOS: 26 MB, correct. Test `child peak RSS doesn't inherit parent's peak`. |
| 14 | **The laptop was on battery (15–23% charge)** for the first native runs and the first two Docker runs | Every query, open and load time ~1.5–2× slower than on AC. The two engines were interleaved, so their ratios held. Memory is unaffected. A 1-CPU container on AC was faster than a 4-CPU container on battery, which is how this was found. | Each result records `power` (`pmset` on macOS, `/sys/class/power_supply` on Linux, `OTFSAT_HOST_POWER` passed in by `docker/run.sh`). `compare` and `opencost` print a warning when it isn't AC. All headline numbers re-run on AC; battery results kept in `results/archive/on-battery/`. | `pmset -g log`: switched to AC at 04:26:39. A pure-Python loop takes 0.66 s under `--cpus` 1, 4 and 10 alike, so the CPU limit itself wasn't the cause. Test `compare warns when runs weren't on mains power`. |
| 12 | `compare` repeats reuse the existing master, so "master build" is one sample shown as a median | Its ±0% range looks like stability but is one measurement | Documented here. A repeated build needs `otfsat build --force` per repeat. | n/a |

Probe for #11: a copy of the 66.1 MB master, with the 142,619 STARLINK conjunctions added, grows by only 3.7 MB, to 69.8 MB. The same conjunctions added to the 13.7 MB subgraph store grow it by 47 MB, to 60.6 MB in two sessions or 72.2 MB in one. Reopening and closing a store without changes leaves the size as it is. So the master file carries slack that later writes fill, and the size depends on write history. The Relate vs Kuzu master comparison (66 vs 23 MB) is still true as disk usage. It is not a measure of how compactly each engine encodes the data.

### Checked and found sound

- **No result caching.** Rotating query parameters give the same times as repeated identical parameters.
- **No sidecar files.** Neither engine leaves WAL or lock files next to the task copy after close, so file size is the whole store.
- **Copy cost is real.** `shutil.copy2` on APFS clones the file (18 ms for 66 MB vs 31 ms for a byte copy), so copy times are a lower bound on filesystems without cloning.
- **Answers match across engines.** All 11 reference queries give identical hashes on Relate, Kuzu and kuzu:1, except Kuzu's known `count(DISTINCT)` bug on q07. Kuzu's rewrite (`q07@kuzu`) matches Relate.
- **Opencost strategies give identical answers** (full copy vs subgraph), on both engines.
- **The master is unchanged by experiments.** Its checksum is verified before and after every task copy and every opencost run.
- **Phase isolation.** Each phase runs in a freshly spawned interpreter (`spawn`, not `fork`), so no engine state or freed-but-held memory carries between phases.

## 2. Metric definitions

All in-process metrics come from `otfsat/bench.py` (`Meter`) and `otfsat/opencost.py`. Timers are `time.perf_counter()`. Memory is psutil RSS plus the getrusage peak (`ru_maxrss`; bytes on macOS, KB on Linux, both handled).

| Metric | Measured as | Includes | Excludes / caveat |
|---|---|---|---|
| master build s | Wall time of `Backend.build` in its own process | Writing nodes, constraints and relationships | Parsing the CSV (`parse_seconds`, reported separately). One sample (#12). |
| master file MB | Size of the store file after close | Everything on disk | Relate: includes slack (#11) |
| build engine peak MB | Peak RSS − RSS at phase start − parsed rows (`parse_mb`) | Engine library, store, load buffers | |
| overlay load s / engine peak MB | Open the task copy read-write, parse SOCRATES, add | Parsed rows (marked `*`) | |
| engine import MB | RSS rise across the engine `import` | Shared libraries mapped and touched | Kuzu's includes pyarrow |
| first open, fresh process ms | `connect`/`Database` call in a new process | Relate loads the whole store into RAM here | Kuzu defers loading: use TTFA |
| time to first answer ms | Open + first query (q01) | What a task waits for before its first answer | OS file cache is warm (see §3) |
| one session: open + all ms | One read-only session, every query once, in order | Realistic "task keeps the store open" cost | |
| one session: MB after open | RSS after open − RSS at phase start | Store resident in memory | Kuzu's buffer pool fills as queries touch pages |
| one session: engine peak MB | Peak RSS − RSS at phase start | Store + query working memory + Python result rows | **Headline steady-state memory** |
| per-query opens: engine peak MB `**` | Same, in the phase that opens and closes once per query | | Overstates Relate: it keeps freed memory after `close()` |
| cold ms | First run of a query on a freshly opened store in a fresh process | | Not cold-disk |
| warm ms | Median of N further runs (default 5); all samples kept | | |
| cores | CPU time of the process (all threads) / wall | Engine threads | Includes the Python driver's own CPU |
| result hash | SHA-256 of columns + rows, floats to 9 significant digits | Row order (queries define order) | |
| opencost stages | copy / open / build / overlay / queries, each timed | | Service costs (parsing, edge index) are reported, not charged |

### Container metrics (`otfsat/cgmon.py`, Docker only)

The kernel's cgroup v2 accounting, sampled every 50 ms. This is independent of the in-process numbers and is the cross-check for them.

- `memory.peak`: the kernel-tracked peak for the whole container (orchestrator + phase processes). It can't miss short spikes.
- `anon` (from `memory.stat`): heap memory, the part comparable to RSS growth. `file` is page cache (store files and CSVs read), which RSS doesn't fully show.
- `cpu.stat usage_usec`: CPU of everything in the container. Divided by wall time, this gives cores.
- `memory.events oom_kill`: whether the memory limit killed anything. This matters for the constrained (1 GB) profile.
- `cgmon slice` cuts the samples by each phase's recorded `t_start`/`t_end` and prints, per phase, peak anon, rise above the phase's starting level, and cores, next to the in-process figures. Expected agreement: anon rise ≈ engine peak MB. Phases shorter than ~100 ms have too few samples and are marked as such.

## 3. Remaining caveats

1. **Docker times aren't native times.** Docker on macOS runs a Linux VM. Relate is ~1.2–1.5× slower there, while Kuzu is about the same or faster (§4). Use Docker for resource limits and the kernel cross-check, and native runs for speed.
2. **"Cold" is not cold-disk.** Dropping the OS file cache needs root (`purge` on macOS, `drop_caches` on Linux). On-board storage is slower than this laptop's SSD, so open and first-query times are optimistic for flight hardware.
3. **RSS counts shared library pages** the process has touched. That's why `import_mb` is reported separately.
4. **The peak RSS covers the whole process lifetime**, including unpickling the phase's arguments (the overlay or subgraph rows) before `Meter` starts. If unpickling briefly used more memory than it kept, engine peak would be slightly overstated. The overlay phase parses inside the meter, so it is unaffected.
5. **One machine and one dataset snapshot.** SATCAT 2026-12-05 (sha256 53548408…), SOCRATES (dc0258d8…). Scaling claims beyond ~79k nodes / 343k relationships need the synthetic scale run.
6. **Load paths differ.** Kuzu bulk-loads with `COPY` from Arrow. Relate inserts through `UNWIND … CREATE`, because its `LOAD CSV` refuses local files. Build and overlay times compare load paths as much as storage engines.
7. **Parameters are realistic but cost Kuzu.** Kuzu skips its primary-key index for `$param` lookups (3.3 ms vs 0.18 ms literal). The pack keeps parameters on purpose, because applications send them.
8. **Thermal and background load** on a laptop. Mitigated, not removed, by interleaving and repeats. Check the recorded `power` field.
9. **The container budget includes the harness.** The opencost orchestrator holds the parsed catalogue, overlay and subgraph in memory (~350–500 MB anon) while each phase's child runs. In the 1 GB profile, the container's `memory.peak` reached the limit (the kernel reclaimed page cache) and Kuzu's sampled anon peak was 1,007 MB. No OOM kill happened, but the budget was mostly harness. Per-phase rises, not container peaks, are the engines' own figures.

## 4. Docker cross-check (2026-12-05, on AC)

Run with `docker/run.sh` (4 CPUs / 4 GB) and `CPUS=1 MEM=1g docker/run.sh`. One container per engine runs build + 3-repeat compare + opencost (STARLINK, ONEWEB). Results are in `results/docker/cpus4-mem4g/` and `results/docker/cpus1-mem1g/` (each with `summary.txt`).

**Kernel vs in-process agreement** (per phase, all 3 repeats):

| | Relate | Kuzu |
|---|---|---|
| cores, cgroup vs in-process | equal to ±0.02 in every phase | equal to ±0.04 |
| session: anon rise vs engine peak MB | 395–399 vs 409 | 166–170 vs 204–210 |
| overlay | 542–545 vs 555–556 | 430–443 vs 476–477 |
| build | 404 vs 250 (the kernel figure includes the parsed rows, which `engine_peak` excludes as `parse_mb` 165) | 478 vs 349 (same) |
| opencost ONEWEB subgraph | 28 vs 39 | 200 vs 331 |

CPU figures agree exactly. Memory agrees to within ~3–10% for Relate. For Kuzu, in-process RSS reads 35–130 MB higher than the kernel's anon figure. That is consistent with RSS counting file-backed pages (the 34 MB of shared libraries, plus mapped store pages), which the cgroup files under page cache, not anon. Both measures rank engines and phases the same way.

**Limits.** No OOM kill in either profile. Peak anon for the whole container: Relate 891–909 MB, Kuzu 995–1,008 MB. In the 1 GB profile, both containers touched the limit through page cache, which the kernel reclaimed. See caveat 9.

**CPU limit (1 vs 4 CPUs, both on AC).** Query times are the same within noise for both engines; neither runs queries above ~1.4 cores. **Exception: Relate's store open is multithreaded.** First open takes 481 ms with 4 CPUs and 728 ms with 1 (+51%), and a whole session 1,525 vs 1,762 ms. Kuzu: 9.4 ms either way. On a single-core flight computer, Relate's open cost rises by half.

**Docker (4 CPUs) vs native macOS, on AC:**

| | Relate native | Relate Docker | Kuzu native | Kuzu Docker |
|---|---|---|---|---|
| master build s | 4.41 | 5.50 | 0.63 | 0.51 |
| first open ms | 411 | 481 | 16.9 | 9.4 |
| q01 warm ms | 18.2 | 27.4 | 2.05 | 2.45 |
| q11 warm ms | 244 | 258 | 127 | 109 |
| one session: engine peak MB | 483 | 409 | 205 | 205 |

