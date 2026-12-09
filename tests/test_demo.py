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
