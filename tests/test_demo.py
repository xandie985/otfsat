"""The judge path: the committed store opens read-only, stays unchanged, and the demo scenarios find their bus."""
import json
import subprocess
import sys

import pytest

from otfsat import demo
from otfsat.copilot import Copilot, fulltext_query
from otfsat.loaders.shuttle_mal import signal
from otfsat.store import verify_master

pytestmark = pytest.mark.skipif(not demo.MASTER.exists(), reason="committed store missing")


def test_signal_joins_wordings():
    assert signal("HYD QTY 2 ind – 0%") == signal("HYD QTY 2 – 0%") == "HYD QTY 2"
    assert signal("If IMU Fan A ON: ‘S66 IMU FAN DP’") == "S66 IMU FAN DP"
    assert signal("C/W O2 PRESS lt – on") == "C/W O2 PRESS"
    assert signal("AC2 ΦB AC volts < 90") == signal("AC2 ΦB AC volts ind – < 90")
    assert signal("LDG GEAR L, NOSE") == signal("LDG GEAR L,NOSE")


def test_fulltext_query_is_words_only():
    assert fulltext_query("CAB dP/dT (AND) 'x':") == "cab dp dt and x"
    assert fulltext_query("–") == ""


@pytest.mark.parametrize("name", [n for n, s in demo.SCENARIOS.items() if s["expect"]])
def test_scenarios_rank_their_bus_first(name):
    s = demo.SCENARIOS[name]
    r = demo.run(s["alarms"])
    assert all(a["match"] for a in r["alarms"])
    top = r["candidates"][0]
    if top["bus"] != s["expect"]:  # F1 prefers a small table; the stated supplier that covers everything is flagged
        top = next(u for u in r["explained_by_upstream"] if u["bus"] == s["expect"])
    assert top["bus"] == s["expect"] and top["hit"] == len(r["observed_signals"])
    assert all(e["page"] for e in r["explain"])  # every stated fact has its page
    assert r["impact"]["equipment"] and all(e["page"] for e in r["impact"]["equipment"])


def test_differential_offers_checks_per_candidate():
    r = demo.run(demo.SCENARIOS["ac2"]["alarms"])
    by_bus = {d["bus"]: d["checks"] for d in r["check_next"]}
    assert set(by_bus) == {c["bus"] for c in r["candidates"][:3]}
    assert any(ch["signal"].startswith("AC2 ΦB AC VOLTS") for ch in by_bus["AC2 B"])


def test_store_is_read_only_and_unchanged():
    verify_master(demo.MASTER)
    with Copilot(demo.MASTER) as c, pytest.raises(Exception):
        c.db.execute("CREATE (:Probe)").fetchall()
    verify_master(demo.MASTER)


def test_demo_cli_json():
    out = subprocess.run([sys.executable, "-m", "otfsat.cli", "demo", "one-alarm", "--json"],
                         capture_output=True, text=True, check=True).stdout
    r = json.loads(out)["one-alarm"]
    assert r["observed_signals"] == ["PL BAY DOORS"] and len(r["candidates"]) > 1


def test_supply_targets_read_the_books_wording():
    from otfsat.loaders.shuttle_mal import supply_targets as st
    assert st("MNA MMC1 and MNA MMC3 Bus pwr", "MNA MPC1") == ["MNA MMC1", "MNA MMC3"]
    assert st("MNB MMC1,2,3,4 Bus pwr", "MNB MPC2") == ["MNB MMC1", "MNB MMC2", "MNB MMC3", "MNB MMC4"]
    assert st("AC3 FMC3 Bus pwr: AMC3 Bus pwr", "AC3 A") == ["AC3 FMC3", "AC3 AMC3"]
    assert st("MNA FLC1, MNA FMC1, AC1", "MNA FPC1", bare_systems=True) == ["MNA FLC1", "MNA FMC1", "AC1"]
    assert st("If bus shorted: AC2 payload 3Φ Bus pwr (pwrs MS, PS Patch panel)", "AC2 A") == []


def test_supplies_are_stated_and_chain():
    with Copilot(demo.MASTER) as c:
        chains = [u["chain"] for u in c.upstream("AC1 MMC1")]
        assert ["MNA FPC1", "AC1", "AC1 MMC1"] in chains  # "MNA FPC1 (Includes ... AC1)" p. 7-105, then AC1's
        bases = {r["b"] for r in c.q("MATCH ()-[r:SUPPLIES]->() RETURN DISTINCT r.basis AS b")}
        assert bases <= {"title", "title: all sub-buses", "bus pwr item"}
        assert not c.q("MATCH ()-[r:SUPPLIES]->() WHERE r.page_label IS NULL RETURN r LIMIT 1")


def test_whatif_two_main_buses():
    with Copilot(demo.MASTER) as c:
        one = c.whatif(["MNA FPC1"])
        assert {"AC1", "AC1 MMC1", "MNA FMC1"} <= set(one["lost"])
        r = c.combination(["MNA DA1", "MNB DA2"])
        assert {"CNTLAB1", "CNTLAB2", "CNTLAB3"} <= set(r["only_together"])  # each keeps a supply alone
        assert "CNTLAB1" not in c.whatif(["MNA DA1"])["lost"]
        assert any(p["bus"] == "CNTLBC1" and p["left"] for p in r["partial"])  # MNC still feeds it
        with pytest.raises(ValueError):
            c.whatif(["NO SUCH BUS"])


def test_sts93_replay_real_incident():
    """STS-93 (NSTS-37425, STS-93-V-01): the report's symptoms point at AC1 A, and the book lists the FC1 pH
    sensor (which self-tested on the undervoltage) under that bus."""
    from otfsat.copilot import Copilot, fulltext_query
    assert fulltext_query("AC1 phase A volts") == "ac1 φa volts"
    r = demo.run(demo.SCENARIOS["sts-93"]["alarms"])
    top = r["candidates"][0]
    assert top["bus"] == "AC1 A" and top["hit"] == 2
    c = Copilot(demo.MASTER)
    rows = c.q("MATCH (:Bus {name: 'AC1 A'})-[r:POWERS]->(e:Equipment) WHERE e.name = 'FC1 pH Snsr' "
               "RETURN r.page_label AS page")
    assert [x["page"] for x in rows] == ["7–249"]


def test_web_export_matches_master():
    """web/data is exported from the committed store (scripts/export_web_graph.py); rerun it after a rebuild."""
    import hashlib
    from pathlib import Path
    meta = json.loads(Path("web/data/meta.json").read_text())
    assert meta["master_sha256"] == hashlib.sha256(demo.MASTER.read_bytes()).hexdigest()


def test_whatif_in_rolled_back_transaction_matches_and_leaves_no_trace():
    """sandbox.whatif_rollback writes the failure into a task copy inside a transaction: same lost buses as the
    read-only fixpoint, and after ROLLBACK the file hash is unchanged and no bus carries a mark."""
    from otfsat.sandbox import whatif_rollback
    fail = ["MNA DA1", "MNB DA2"]
    with Copilot(demo.MASTER) as c:
        ro = c.whatif(fail)
    tx = whatif_rollback(demo.MASTER, fail)
    assert {r["bus"] for r in tx["lost"]} == set(ro["lost"]) and len(ro["lost"]) == 72
    p = tx["proof"]
    assert p["unchanged"] and p["copy_sha_after"] == p["copy_sha_before"] and p["lost_marks_after_rollback"] == 0
    verify_master(demo.MASTER)
    with pytest.raises(ValueError):
        whatif_rollback(demo.MASTER, ["NO SUCH BUS"])


def test_second_fault_diagnosed_against_degraded_state():
    """MNA DA1 already down (its alarms on): plain diagnosis says MNA DA1 again; in the degraded state the new
    alarms point to AC2 B."""
    r = demo.second_fault(["MNA DA1"], ["air temp av bay 3", "hyd qty 2", "mission and event timers blank"])
    assert r["plain"][0]["bus"] == "MNA DA1"
    assert r["tx"]["candidates"][0]["bus"] == "AC2 B" and r["tx"]["candidates"][0]["hit"] == 3
    assert r["tx"]["proof"]["unchanged"]


def test_shortest_chain_and_classify_gate():
    with Copilot(demo.MASTER) as c:
        chains = c.whatif(["MNA DA1"])["chains"]
        assert ["MNA DA1", "MNA FPC1", "AC1", "AC1 MMC1"] in [ch["chain"] for ch in chains]
        assert c.check("MATCH (b:Bus) RETURN count(b)")["allowed"]
        assert c.check("MATCH (b:Bus) DETACH DELETE b") == {"query_type": "w", "allowed": False, "reason": "writes"}
        assert not c.check("CREATE INDEX x IF NOT EXISTS FOR (n:Bus) ON (n.ssr)")["allowed"]
        assert c.ask("MATCH (b:Bus) SET b.x = 1")["rows"] is None
    verify_master(demo.MASTER)
    out = subprocess.run([sys.executable, "-m", "otfsat.cli", "cypher", "MATCH (b:Bus) DETACH DELETE b"],
                         capture_output=True, text=True)
    assert out.returncode == 2 and "classifies this statement as 'w'" in out.stderr
