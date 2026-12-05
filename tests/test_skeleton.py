from __future__ import annotations

import json
from pathlib import Path

import pytest

from otfsat import bench, opencost, store
from otfsat.backends import get as get_backend
from otfsat.cli import main as cli
from otfsat.loaders import satcat, socrates
from otfsat.model import subgraph
from otfsat.queries.ssa import PACK, params_for

FIX = Path(__file__).parent / "fixtures"
SATCAT = FIX / "satcat_sample.csv"
SOCRATES = FIX / "socrates_sample.csv"
ENGINES = ["relate", "kuzu"]
# Kuzu 0.11.3 gets q07 wrong (count(DISTINCT) + other aggregates in one grouped RETURN). Its variant must be right.
KNOWN_ENGINE_BUGS = {"kuzu": {"q07_series_vs_breakup_debris"}}


@pytest.fixture(autouse=True)
def _tasks(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store, "TASKS", tmp_path / "tasks")


def build(engine: str, tmp_path: Path) -> Path:
    b = get_backend(engine)
    p = tmp_path / "graphs" / f"m{b.suffix}"
    store.build_master(satcat.load(SATCAT, min_series=3), p, b)
    return p


@pytest.fixture(params=ENGINES)
def engine(request) -> str:
    return request.param


@pytest.fixture()
def master(engine: str, tmp_path: Path) -> Path:
    return build(engine, tmp_path)


# ---------------------------------------------------------------- loaders and graph model

def test_satcat_loader_derives_edges():
    g = satcat.load(SATCAT, min_series=3)
    assert len(g.nodes["Object"]) == 15 and g.notes["rows_skipped_no_norad_id"] == 1
    frag = {(r["src"], r["dst"]) for b in g.rels if b.type == "FRAGMENT_OF" for r in b.rows}
    # 90013 "CZ-4 R/B DEB" matches the rocket body by name ("CZ-4 R/B")
    assert frag == {(90010, 25730), (90011, 25730), (90012, 25730), (90013, 25731)}
    # "ISS DEB" -> parent name "ISS" doesn't exist (the payload is "ISS (ZARYA)"); "MYSTERY DEB" has no parent
    assert g.notes["debris_unmatched_parent"] == 2
    assert {r["name"]: r["members"] for r in g.nodes["Series"]} == {"STARLINK": 3}  # IRIDIUM: 1 member
    iss = next(o for o in g.nodes["Object"] if o["norad_id"] == 25544)
    assert iss["in_orbit"] is True and "decay_date" not in iss and iss["type"] == "PAYLOAD"
    assert g.declared == {"Object": {"stub": bool}}


def test_rocket_body_debris_rule(tmp_path: Path):
    hdr = SATCAT.read_text().splitlines()[0]
    rows = [
        "TIROS 2,1960-016A,63,PAY,D,US,1960-11-23,AFETR,,,,,,,,EA,ORB",
        "DELTA 1 R/B,1960-016B,64,R/B,D,US,1960-11-23,AFETR,,,,,,,,EA,ORB",
        "DELTA 1 DEB,1960-016C,65,DEB,D,US,1960-11-23,AFETR,,,,,,,,EA,ORB",
        "MOLNIYA 1-2,1965-080A,1700,PAY,D,CIS,1965-10-14,TYMSC,,,,,,,,EA,ORB",
        "SL-6 R/B(1),1965-080B,1701,R/B,D,CIS,1965-10-14,TYMSC,,,,,,,,EA,ORB",
        "SL-6 R/B(2),1965-080C,1702,R/B,D,CIS,1965-10-14,TYMSC,,,,,,,,EA,ORB",
        "SL-6 DEB,1965-080D,1703,DEB,D,CIS,1965-10-14,TYMSC,,,,,,,,EA,ORB",
    ]
    p = tmp_path / "s.csv"
    p.write_text("\n".join([hdr, *rows]) + "\n")
    g = satcat.load(p)
    assert [r for b in g.rels if b.type == "FRAGMENT_OF" for r in b.rows] == [
        {"src": 65, "dst": 64, "props": {"rule": "rocket_body"}}]
    assert g.notes["debris_ambiguous_parent"] == 1


def test_socrates_loader_and_stubs():
    g = socrates.load(SOCRATES, known_norad_ids={25544, 44713, 44714, 44715, 90010, 90011, 90013, 41917})
    ca = g.rels[0].rows
    assert len(ca) == 6 and ca[0]["props"]["tca"] == "2026-12-06T13:45:12.345"
    assert "max_prob" not in ca[4]["props"]  # blank MAX_PROB is absent, not 0
    assert g.nodes["Object"] == [{"norad_id": 99999, "name": "NEW OBJECT", "stub": True}]


def test_subgraph_follows_outgoing_edges_only():
    g = satcat.load(SATCAT, min_series=3)
    sub = subgraph(g, {"Object": {90010}}, {"FRAGMENT_OF", "OWNED_BY", "LAUNCHED_ON", "FROM_SITE"}, depth=3)
    ids = {o["norad_id"] for o in sub.nodes["Object"]}
    assert ids == {90010, 25730}  # the fragment and its parent, not the parent's other fragments
    assert {o["code"] for o in sub.nodes["Owner"]} == {"PRC"}
    assert {s["code"] for s in sub.nodes["LaunchSite"]} == {"TSC"}  # depth 2: fragment -> launch -> site
    assert sub.counts()["relationships"]["Object-FRAGMENT_OF->Object"] == 1


def test_every_query_declares_its_params():
    for q in PACK:
        assert set(params_for(q)) == set(q.params)
        for name in ("$norad_id", "$series"):
            assert (name in q.cypher) == (name[1:] in q.params), (q.id, name)


# ---------------------------------------------------------------- stores, on every engine

def test_master_manifest_and_counts(master: Path):
    m = json.loads(store.manifest_path(master).read_text())
    assert m["loaded"]["relationships_missing_endpoint"] == {}
    assert m["loaded"]["nodes_created"] == sum(m["input"]["nodes"].values())
    assert store.verify_master(master)["sha256"] == m["sha256"]


def test_read_only_session_refuses_writes(engine: str, master: Path):
    s = get_backend(engine).open(master, read_only=True)
    try:
        r = s.run("CREATE (:Object {norad_id: 1, name: 'intruder'})")
        assert r.error and "read" in r.error.lower()
    finally:
        s.close()
    store.verify_master(master)  # opening read-only didn't change the file


def test_task_copy_isolates_writes_and_is_deleted(engine: str, master: Path, tmp_path: Path):
    b = get_backend(engine)
    with store.task_copy(master, tasks_dir=tmp_path / "tasks") as task:
        s = b.open(task, read_only=False)
        assert not s.run("CREATE (:Object {norad_id: 1, name: 'scratch'})").error
        s.close()
        s = b.open(task)
        assert s.run("MATCH (n:Object {norad_id: 1}) RETURN count(n) AS n").rows == [[1]]
        s.close()
    assert not task.exists()
    s = b.open(master)
    assert s.run("MATCH (n:Object {norad_id: 1}) RETURN count(n) AS n").rows == [[0]]
    s.close()


def test_task_copy_detects_tampered_master(master: Path, tmp_path: Path):
    with master.open("ab") as f:
        f.write(b"x")
    with pytest.raises(store.MasterChanged):
        with store.task_copy(master, tasks_dir=tmp_path / "tasks"):
            pass


def test_overlay_without_stubs_uses_master_key(engine: str, master: Path, tmp_path: Path):
    """No stub nodes -> the overlay carries no label keys, so endpoint keys come from the store's schema."""
    g = socrates.load(SOCRATES, known_norad_ids=None)
    assert g.keys == {}
    with store.task_copy(master, tasks_dir=tmp_path / "tasks") as task:
        s = get_backend(engine).open(task, read_only=False)
        stats = s.add(g)
        s.close()
    assert stats["relationships_created"] == 5  # the row pointing at unknown 99999 has no endpoint
    assert stats["relationships_missing_endpoint"] == {"Object-CLOSE_APPROACH->Object": 1}


# ---------------------------------------------------------------- bench and engine agreement

def _bench(engine: str, master: Path, **kw) -> dict:
    return bench.run(engine, master, PACK, overlay_path=SOCRATES, warm=1, isolate=False, **kw)


def test_bench_answers(engine: str, master: Path):
    r = _bench(engine, master)
    by = {q["id"]: q for q in r["queries"]}
    assert not [q for q in r["queries"] if q.get("error") or q.get("skipped")]
    assert r["overlay"]["loaded"]["relationships_created"] == 6
    assert r["overlay"]["notes"]["stub_objects"] == 1
    assert by["q02_object_card"]["sample"] == [["ISS (ZARYA)", "PAYLOAD", "1998-067", "1998-11-20", "TTMTR", "ISS"]]
    assert by["q04_largest_breakups"]["sample"][0] == ["FENGYUN 1C", 25730, 3, 2]
    assert by["q06_riskiest_approaches"]["sample"][0][:3] == ["STARLINK-1007", "US", "FENGYUN 1C DEB"]
    q07 = by.get(f"q07_series_vs_breakup_debris@{engine}", by["q07_series_vs_breakup_debris"])
    assert q07["sample"] == [["FENGYUN 1C", 2, 3, 0.412]]
    assert by["q09_repeat_offenders"]["sample"][0][1] == 25544  # 25544, 44713, 90011 tie at 2; lowest id wins
    assert by["q10_two_step_exposure"]["sample"] == [[2]]  # ISS -> CZ-4 R/B DEB, STARLINK-1009; nothing further
    q11 = by["q11_series_triage"]
    assert q11["rows"] == 4
    assert q11["sample"][0] == ["STARLINK-1007", "FENGYUN 1C DEB", "DEBRIS", "PRC", "FENGYUN 1C",
                                "2026-12-06T13:45:12.345", 0.412, 0.00012]
    assert r["phases"]["session"]["errors"] == 0


def test_engines_agree_except_known_bugs(tmp_path: Path):
    runs = {e: _bench(e, build(e, tmp_path / e)) for e in ENGINES}
    ref = {q["id"]: q["hash"] for q in runs["relate"]["queries"]}
    for e in ENGINES[1:]:
        got = {q["id"]: q["hash"] for q in runs[e]["queries"]}
        wrong = {qid for qid, h in ref.items() if got[qid] != h}
        assert wrong == KNOWN_ENGINE_BUGS.get(e, set()), e
        for qid in wrong:  # every known bug has a variant that gets the reference answer
            assert got[f"{qid}@{e}"] == ref[qid]
    assert bench.compare([[runs["relate"]], [runs["kuzu"]]]).count("kuzu:NO") == 1  # q07 only
    for r in runs.values():
        assert r["hash_mismatch_between_phases"] == []  # same answer in the queries and the session phase


def test_bench_without_overlay_skips_overlay_queries(engine: str, master: Path):
    r = bench.run(engine, master, PACK, warm=0, isolate=False)
    assert {q["id"] for q in r["queries"] if q.get("skipped")} == {q.id for q in PACK if q.overlay}


def test_bench_isolated_phases_report_engine_memory(tmp_path: Path):
    r = bench.run("relate", build("relate", tmp_path), PACK[:2], overlay_path=SOCRATES, warm=0, isolate=True)
    for phase in ("overlay", "queries", "session"):
        mem = r["phases"][phase]["memory"]
        assert mem["python_mb"] > 0 and mem["peak_mb"] >= mem["python_mb"]
    assert not any(q.get("error") for q in r["queries"])


# ---------------------------------------------------------------- open-cost experiment

def test_opencost_full_and_subgraph_agree(engine: str, master: Path, tmp_path: Path):
    r = opencost.run(engine, master, SATCAT, SOCRATES, "STARLINK", isolate=False, tasks_dir=tmp_path / "tasks")
    assert r["service"]["series_members"] == 3 and r["service"]["task_overlay"]["close_approaches"] == 4
    assert all(r["same_answers"].values()), r["same_answers"]
    assert r["full"]["results"]["q11_series_triage"]["rows"] == 4
    nodes = r["service"]["subgraph"]["nodes"]
    assert nodes["Object"] < 15  # members, partners and parents only
    assert not list((tmp_path / "tasks").iterdir())  # both task stores deleted


# ---------------------------------------------------------------- CLI

def test_cli_build_and_query(tmp_path: Path, capsys):
    out = tmp_path / "m.rl"
    assert cli(["--in-process", "build", "--satcat", str(SATCAT), "--out", str(out), "--min-series", "3"]) == 0
    with pytest.raises(FileExistsError):
        cli(["build", "--satcat", str(SATCAT), "--out", str(out)])
    capsys.readouterr()
    assert cli(["query", "--master", str(out), "--socrates", str(SOCRATES),
                "MATCH ()-[c:CLOSE_APPROACH]->() RETURN count(c) AS n"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == [[6]]


def test_cli_build_isolated_records_memory(tmp_path: Path, capsys):
    out = tmp_path / "m.kuzu"
    assert cli(["--backend", "kuzu", "build", "--satcat", str(SATCAT), "--out", str(out)]) == 0
    m = json.loads(store.manifest_path(out).read_text())
    assert m["backend"] == "kuzu" and m["memory"]["peak_mb"] > 0 and "parse_mb" in m["memory"]


def test_q07_variant_handles_shared_parent_names(tmp_path: Path):
    """Two different rocket bodies both named "CZ-4 R/B"; one Starlink comes close to debris from each.
    The reference counts that member once for the name; the Kuzu rewrite must too (it once counted twice)."""
    hdr = SATCAT.read_text().splitlines()[0]
    cat = tmp_path / "cat.csv"
    cat.write_text("\n".join([hdr,
        "CZ-4 R/B,1999-025E,25731,R/B,-,PRC,1999-05-10,TSC,,,,,,,,EA,ORB",
        "CZ-4 R/B DEB,1999-025F,90013,DEB,-,PRC,1999-05-10,TSC,,,,,,,,EA,ORB",
        "CZ-4 R/B,2005-001B,30001,R/B,-,PRC,2005-01-01,TSC,,,,,,,,EA,ORB",
        "CZ-4 R/B DEB,2005-001C,30002,DEB,-,PRC,2005-01-01,TSC,,,,,,,,EA,ORB",
        *[f"STARLINK-{i},2019-074{c},{n},PAY,+,US,2019-11-11,AFETR,,,,,,,,EA,ORB"
          for i, c, n in ((1007, "A", 44713), (1008, "B", 44714), (1009, "C", 44715))],
    ]) + "\n")
    soc = tmp_path / "soc.csv"
    soc.write_text("\n".join([SOCRATES.read_text().splitlines()[0],
        "44713,STARLINK-1007,1,90013,CZ-4 R/B DEB,1,2026-12-06 00:00:00.000,1.0,10,1E-5,0.1",
        "44713,STARLINK-1007,1,30002,CZ-4 R/B DEB,1,2026-12-07 00:00:00.000,2.0,10,1E-6,0.1",
    ]) + "\n")
    hashes = {}
    for e in ENGINES:
        b = get_backend(e)
        m = tmp_path / e / f"m{b.suffix}"
        store.build_master(satcat.load(cat, min_series=3), m, b)
        r = bench.run(e, m, [q for q in PACK if q.id == "q07_series_vs_breakup_debris"], overlay_path=soc, warm=0,
                      isolate=False)
        by = {q["id"]: q for q in r["queries"]}
        q = by.get(f"q07_series_vs_breakup_debris@{e}", by["q07_series_vs_breakup_debris"])
        assert q["sample"] == [["CZ-4 R/B", 1, 2, 1.0]], e
        hashes[e] = q["hash"]
    assert len(set(hashes.values())) == 1


def test_opencost_runs_one_correct_query_per_task_question():
    """Engines with a rewrite run it instead of the reference, so every engine runs the same number of queries."""
    for e in ENGINES:
        specs = opencost.task_specs(e, "STARLINK")
        assert len(specs) == len(opencost.TASK_QUERIES)
    assert [s["id"] for s in opencost.task_specs("kuzu", "X")] == ["q07_series_vs_breakup_debris@kuzu", "q11_series_triage"]
    assert [s["id"] for s in opencost.task_specs("relate", "X")] == ["q07_series_vs_breakup_debris", "q11_series_triage"]


# ---------------------------------------------------------------- metric integrity

def test_result_hash_precision():
    assert bench.result_hash(["p"], [[2e-08]]) != bench.result_hash(["p"], [[0.0]])  # tiny values stay distinct
    assert bench.result_hash(["p"], [[0.1 + 0.2]]) == bench.result_hash(["p"], [[0.3]])  # last-bit noise ignored
    assert bench.result_hash(["n"], [[3]]) != bench.result_hash(["n"], [[3.0]])  # int vs float is a real difference


def test_aggregate_flags_unstable_answers_and_reports_ranges():
    def fake(h, ms):
        return {"backend": "x", "backend_version": "0", "queries": [{"id": "q", "hash": h, "warm_median_ms": ms}],
                "phases": {"session": {"ttfa_ms": ms}}, "master": {}}
    a = bench.aggregate([fake("h1", 10.0), fake("h1", 14.0), fake("h1", 12.0)])
    assert a["queries"]["q"]["stable"] and a["queries"]["q"]["warm"] == {"median": 12.0, "min": 10.0, "max": 14.0, "n": 3}
    assert a["metrics"]["time to first answer ms"]["median"] == 12.0
    assert not bench.aggregate([fake("h1", 1.0), fake("h2", 1.0)])["queries"]["q"]["stable"]
    assert "UNSTABLE" in bench.compare([[fake("h1", 1.0), fake("h2", 1.0)]])


def test_compare_warns_when_runs_werent_on_mains_power():
    def fake(power):
        return {"backend": "x", "backend_version": "0", "power": power, "master": {}, "phases": {},
                "queries": [{"id": "q", "hash": "h", "warm_median_ms": 1.0}]}
    assert "WARNING: power" in bench.compare([[fake("AC"), fake("battery")]])
    assert "WARNING" not in bench.compare([[fake("AC"), fake("AC")]])
    assert bench.power_source() in {"AC", "battery", "unknown"}


def test_phases_record_cpu_wall_and_first_answer(tmp_path: Path):
    r = bench.run("relate", build("relate", tmp_path), PACK[:3], warm=1, isolate=False)
    s = r["phases"]["session"]
    assert s["ttfa_ms"] >= s["open_ms"] and s["first_query"] == PACK[0].id
    for phase in ("queries", "session"):
        p = r["phases"][phase]
        assert p["wall_s"] > 0 and p["cpu_s"] >= 0 and p["t_end"] >= p["t_start"] and "import_mb" in p["memory"]
    q = r["queries"][0]
    assert len(q["warm_ms"]) == 1 and q["warm_min_ms"] <= q["warm_median_ms"] <= q["warm_max_ms"]


def test_opencost_refuses_a_different_catalogue(tmp_path: Path):
    from otfsat.bench import phase_build
    m = tmp_path / "m.rl"
    phase_build("relate", str(SATCAT), str(m), min_series=3)
    other = tmp_path / "other.csv"
    other.write_text(SATCAT.read_text().replace("ISS (ZARYA)", "ISS (RENAMED)"))
    with pytest.raises(ValueError, match="checksum"):
        opencost.run("relate", m, other, SOCRATES, "STARLINK", isolate=False, tasks_dir=tmp_path / "tasks")


def test_cgmon_slices_samples_by_phase():
    from otfsat import cgmon
    MB = 1 << 20
    # t, current, anon, file, cpu_usec: anon rises 100 MB during the phase, CPU runs 2 cores
    samples = [[0.0, 0, 50 * MB, 0, 0], [1.0, 0, 60 * MB, 0, 1_000_000], [2.0, 0, 160 * MB, 0, 3_000_000],
               [3.0, 0, 150 * MB, 0, 5_000_000], [4.0, 0, 55 * MB, 0, 5_500_000]]
    result = {"backend": "x", "phases": {"session": {"t_start": 1.0, "t_end": 3.0, "memory": {"engine_peak_mb": 90},
                                                     "cores": 1.9}}}
    (row,) = cgmon.slice_phases({"samples": samples}, result)
    assert row["anon_peak_mb"] == 160 and row["anon_rise_mb"] == 100 and row["cores"] == 2.0


def _child_peak() -> float:
    return bench.peak_rss_mb()


def test_child_peak_rss_doesnt_inherit_parents_peak():
    # Linux ru_maxrss carries the parent's peak into a spawned child; peak_rss_mb must not.
    big = bytearray(300 << 20)
    big[::4096] = b"x" * len(big[::4096])
    assert bench.peak_rss_mb() > 300
    assert bench.in_child(_child_peak) < 200
    del big
