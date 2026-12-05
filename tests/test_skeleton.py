from __future__ import annotations

import json
from pathlib import Path

import pytest

from otfsat import bench, store
from otfsat.backends import get as get_backend
from otfsat.cli import main as cli
from otfsat.loaders import satcat, socrates
from otfsat.queries.ssa import PACK, params_for

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture()
def master(tmp_path: Path) -> Path:
    g = satcat.load(FIX / "satcat_sample.csv", min_series=3)
    p = tmp_path / "graphs" / "m.rl"
    store.build_master(g, p, get_backend("relate"))
    return p


def test_satcat_loader_derives_edges():
    g = satcat.load(FIX / "satcat_sample.csv", min_series=3)
    assert len(g.nodes["Object"]) == 15 and g.notes["rows_skipped_no_norad_id"] == 1
    frag = {(r["src"], r["dst"]) for b in g.rels if b.type == "FRAGMENT_OF" for r in b.rows}
    assert frag == {(90010, 25730), (90011, 25730), (90012, 25730), (90013, 25731)}
    # "ISS DEB" -> parent name "ISS" doesn't exist (the payload is "ISS (ZARYA)"); "MYSTERY DEB" has no parent
    assert g.notes["debris_unmatched_parent"] == 2
    series = {r["name"]: r["members"] for r in g.nodes["Series"]}
    assert series == {"STARLINK": 3}  # IRIDIUM has 1 member, below min_series
    iss = next(o for o in g.nodes["Object"] if o["norad_id"] == 25544)
    assert iss["in_orbit"] is True and "decay_date" not in iss and iss["type"] == "PAYLOAD"


def test_socrates_loader_and_stubs():
    g = socrates.load(FIX / "socrates_sample.csv", known_norad_ids={25544, 44713, 44714, 44715, 90010, 90011, 90013, 41917})
    ca = g.rels[0].rows
    assert len(ca) == 6 and ca[0]["props"]["tca"] == "2026-12-06T13:45:12.345"
    assert "max_prob" not in ca[4]["props"]  # blank MAX_PROB is absent, not 0
    assert g.nodes["Object"] == [{"norad_id": 99999, "name": "NEW OBJECT", "stub": True}]


def test_master_manifest_and_counts(master: Path):
    m = json.loads(store.manifest_path(master).read_text())
    assert m["loaded"]["relationships_missing_endpoint"] == {}
    assert m["loaded"]["nodes_created"] == sum(m["input"]["nodes"].values())
    assert store.verify_master(master)["sha256"] == m["sha256"]


def test_read_only_session_refuses_writes(master: Path):
    s = get_backend("relate").open(master, read_only=True)
    try:
        r = s.run("CREATE (:Intruder)")
        assert r.error and "read" in r.error.lower()
    finally:
        s.close()
    store.verify_master(master)  # opening read-only didn't change the file


def test_task_copy_isolates_writes_and_is_deleted(master: Path, tmp_path: Path):
    b = get_backend("relate")
    with store.task_copy(master, tasks_dir=tmp_path / "tasks") as task:
        s = b.open(task, read_only=False)
        s.run("CREATE (:Scratch {x: 1})")
        s.close()
        s = b.open(task)
        assert s.run("MATCH (n:Scratch) RETURN count(n)").rows == [[1]]
        s.close()
    assert not task.exists()
    s = b.open(master)
    assert s.run("MATCH (n:Scratch) RETURN count(n)").rows == [[0]]
    s.close()


def test_task_copy_detects_tampered_master(master: Path, tmp_path: Path):
    with master.open("ab") as f:
        f.write(b"x")
    with pytest.raises(store.MasterChanged):
        with store.task_copy(master, tasks_dir=tmp_path / "tasks"):
            pass


def test_bench_runs_whole_pack_with_overlay(master: Path, monkeypatch, tmp_path: Path):
    monkeypatch.setattr(store, "TASKS", tmp_path / "tasks")
    r = bench.run(get_backend("relate"), master, PACK,
                  overlay_loader=lambda ids: socrates.load(FIX / "socrates_sample.csv", known_norad_ids=ids), warm=2)
    by = {q["id"]: q for q in r["queries"]}
    assert not [q for q in r["queries"] if q.get("error") or q.get("skipped")]
    assert r["overlay"]["loaded"]["relationships_created"] == 6
    assert r["overlay"]["notes"]["stub_objects"] == 1
    assert by["q02_object_card"]["sample"] == [["ISS (ZARYA)", "PAYLOAD", "1998-067", "1998-11-20", "TTMTR", "ISS"]]
    assert by["q04_largest_breakups"]["sample"][0] == ["FENGYUN 1C", 25730, 3, 2]
    assert by["q06_riskiest_approaches"]["sample"][0][:3] == ["STARLINK-1007", "US", "FENGYUN 1C DEB"]
    assert by["q07_series_vs_breakup_debris"]["sample"] == [["FENGYUN 1C", 2, 3, 0.412]]
    assert by["q09_repeat_offenders"]["sample"][0][1] == 25544  # 25544, 44713, 90011 tie at 2; lowest id wins
    # ISS -> CZ-4 R/B DEB, STARLINK-1009 (step 1); nothing further from those two
    assert by["q10_two_step_exposure"]["sample"] == [[2]]
    # Hashes are stable across runs
    r2 = bench.run(get_backend("relate"), master, PACK,
                   overlay_loader=lambda ids: socrates.load(FIX / "socrates_sample.csv", known_norad_ids=ids), warm=0)
    assert [q["hash"] for q in r2["queries"]] == [q["hash"] for q in r["queries"]]


def test_bench_without_overlay_skips_overlay_queries(master: Path, monkeypatch, tmp_path: Path):
    monkeypatch.setattr(store, "TASKS", tmp_path / "tasks")
    r = bench.run(get_backend("relate"), master, PACK, warm=0)
    skipped = {q["id"] for q in r["queries"] if q.get("skipped")}
    assert skipped == {q.id for q in PACK if q.overlay}


def test_every_query_declares_its_params():
    for q in PACK:
        assert set(params_for(q)) == set(q.params)
        for name in ("$norad_id", "$series"):
            assert (name in q.cypher) == (name[1:] in q.params), (q.id, name)


def test_cli_build_and_query(tmp_path: Path, capsys, monkeypatch):
    monkeypatch.setattr(store, "TASKS", tmp_path / "tasks")
    out = tmp_path / "m.rl"
    assert cli(["build", "--satcat", str(FIX / "satcat_sample.csv"), "--out", str(out), "--min-series", "3"]) == 0
    with pytest.raises(FileExistsError):
        cli(["build", "--satcat", str(FIX / "satcat_sample.csv"), "--out", str(out)])
    capsys.readouterr()
    assert cli(["query", "--master", str(out), "--socrates", str(FIX / "socrates_sample.csv"),
                "MATCH ()-[c:CLOSE_APPROACH]->() RETURN count(c) AS n"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == [[6]]


def test_overlay_without_stubs_uses_master_key_constraint(master: Path, tmp_path: Path):
    """No stub nodes -> the overlay carries no label keys, so endpoint keys come from the master's constraints."""
    g = socrates.load(FIX / "socrates_sample.csv", known_norad_ids=None)
    assert g.keys == {}
    b = get_backend("relate")
    with store.task_copy(master, tasks_dir=tmp_path / "tasks") as task:
        s = b.open(task, read_only=False)
        stats = s.add(g)
        s.close()
    assert stats["relationships_created"] == 5  # the row pointing at unknown 99999 has no endpoint
    assert stats["relationships_missing_endpoint"] == {"Object-CLOSE_APPROACH->Object": 1}


def test_rocket_body_debris_rule(tmp_path: Path):
    hdr = (FIX / "satcat_sample.csv").read_text().splitlines()[0]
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
    frag = [r for b in g.rels if b.type == "FRAGMENT_OF" for r in b.rows]
    assert frag == [{"src": 65, "dst": 64, "props": {"rule": "rocket_body"}}]
    assert g.notes["debris_ambiguous_parent"] == 1
