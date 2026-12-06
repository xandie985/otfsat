"""Bus-loss table parser (layout rules on synthetic lines) and the fdir root-cause evaluation."""
from __future__ import annotations

from pathlib import Path

import pytest

from otfsat import fdir, store
from otfsat.backends import get as get_backend
from otfsat.loaders import shuttle_mal as m

EQ, CR = 210.0, 332.9  # column base x on every regular page (header x - 5.8, header x - 12.2)


@pytest.fixture(autouse=True)
def _tasks(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store, "TASKS", tmp_path / "tasks")


def L(top: float, x: float, text: str, x1: float | None = None, x_text: float | None = None) -> m.Line:
    """A line as _lines makes it: ~4.5 pt per character in this book's 8 pt Helvetica."""
    words = text.split()
    lead = words[0].isdigit() and len(words) > 1
    first = words[1] if lead else words[0]
    return m.Line(top, x, text, x1 if x1 is not None else x + 4.5 * len(text), 4.5 * len(first),
                  x_text if x_text is not None else x)


def texts(lines: list[m.Line], crew: bool = False) -> list[str]:
    items, _ = m.items_from_lines(lines, page=1, crew=crew, base=CR if crew else EQ)
    return [i.text for i in items]


def test_hanging_indent_continues_an_item_and_a_new_base_line_starts_one():
    lines = [L(100, EQ, "Cryo O2 Tk 3 Htr Current", x1=318), L(108.7, EQ + 5.8, "Snsr 1"),
             L(117.4, EQ, "IMU Fan A")]
    assert texts(lines) == ["Cryo O2 Tk 3 Htr Current Snsr 1", "IMU Fan A"]


def test_note_number_left_of_the_column_becomes_a_reference():
    items, _ = m.items_from_lines([L(100, 195.6, "34 H2O Loop 2 Byp Cntlr", x_text=EQ)], page=1, crew=False, base=EQ)
    assert [(i.text, i.note_refs) for i in items] == [("H2O Loop 2 Byp Cntlr", ["34"])]


def test_a_number_at_the_base_x_is_content_not_a_note():
    assert texts([L(100, EQ, "6 Ku–Band Temp Meas PA", x_text=EQ + 6.5)]) == ["6 Ku–Band Temp Meas PA"]


def test_group_heading_children_are_items_and_the_heading_is_not():
    lines = [L(100, EQ, "Port RMS:"), L(108.7, EQ + 5.8, "Primary pwr"), L(117.4, EQ + 5.8, "MCIU"),
             L(126.1, EQ + 5.8, "Htr A")]
    assert texts(lines) == ["Port RMS: Primary pwr", "Port RMS: MCIU", "Port RMS: Htr A"]


def test_nested_group_and_unclosed_bracket_wrap():
    # 7-210: ROEU > "AC1 PBM MMC 1 pwr to:" > items, one of them wrapped inside a bracket at the same indent
    lines = [L(100, EQ, "ROEU"), L(108.7, EQ + 11.5, "AC1 PBM MMC 1 pwr to:"),
             L(117.4, EQ + 17.3, "Orbiter arm drive mtr", x1=305), L(126.1, EQ + 28.8, "(ODM mtr 1 – mate", x1=310),
             L(134.8, EQ + 28.8, "A, demate A)"), L(143.5, EQ + 17.3, "ODA mtr 1 latch/"),
             L(152.2, EQ + 28.8, "release")]
    assert texts(lines) == ["ROEU", "ROEU: AC1 PBM MMC 1 pwr to: Orbiter arm drive mtr (ODM mtr 1 – mate A, demate A)",
                            "ROEU: AC1 PBM MMC 1 pwr to: ODA mtr 1 latch/release"]


def test_equipment_panel_heads_its_box_and_vehicle_note_qualifies_one_item():
    lines = [L(100, EQ, "(R2)"), L(108.7, EQ, "APU 1 Fu Tk Vlv A"), L(117.4, EQ, "(OV105 only)"),
             L(126.1, EQ, "APU 1 Cntlr Pwr Sply A"), L(134.8, EQ, "Hyd Main Pump 1 Depress"), L(143.5, EQ, "(C3A5)"),
             L(152.2, EQ, "L ADP Dpy Mtr 1")]
    items, _ = m.items_from_lines(lines, page=1, crew=False, base=EQ)
    assert [(i.text, i.panel, i.qualifier) for i in items] == [
        ("APU 1 Fu Tk Vlv A", "R2", None), ("APU 1 Cntlr Pwr Sply A", "R2", "OV105 only"),
        ("Hyd Main Pump 1 Depress", "R2", None), ("L ADP Dpy Mtr 1", "C3A5", None)]


def test_crew_panel_category_condition_and_inline_note():
    lines = [L(100, CR, "(F7)"), L(108.7, CR, "C/W FREON LOOP lt – on"), L(117.4, CR + 22, "(2)"),
             L(126.1, CR, "During Rad Dpy/Sto ops:"), L(134.8, CR, "(R13L)"),
             L(143.5, CR + 5.7, "RAD LAT CNTL tbs (two) indicate single mtr ops"), L(152.2, CR, "(COMM LOST)"),
             L(160.9, CR, "S–BD PM")]
    items, stats = m.items_from_lines(lines, page=1, crew=True, base=CR)
    got = [(i.text, i.panel, i.category, i.conditional) for i in items]
    assert got == [("C/W FREON LOOP lt – on", "F7", None, False),
                   ("During Rad Dpy/Sto ops: RAD LAT CNTL tbs (two) indicate single mtr ops", "R13L", None, True),
                   ("S–BD PM", None, "COMM LOST", False)]
    assert stats["stray_note_refs"] == 1


def page(n: int, bus: str, equip: list[m.Line], crew: list[m.Line], ssr: str = "10") -> dict:
    return {"page": n, "page_label": f"7-{n}", "ssr": ssr, "bus": bus, "title": f"SSR-{ssr} BUS LOSS: {bus}",
            "equip": equip, "crew": crew, "edge_note_refs": 0, "cut_words": 0, "equip_base": EQ, "crew_base": CR}


def test_build_feeds_powers_conditional_none_and_dedup():
    pages = [page(1, "MNA DA1",
                  [L(100, EQ, "MNA pwr to ESS2CA, ESS3AB"), L(108.7, EQ, "MNA pwr to CNTLAB1,2,3"), L(117.4, EQ, "Fan A")],
                  [L(100, CR, "C/W FREON LOOP lt – on"), L(108.7, CR, "If Sys 1 pwrd:"), L(117.4, CR + 11.5, "Loss of PL TLM")]),
             page(2, "MNA DA1", [L(100, EQ, "Fan A")], [L(100, CR, "c/w freon loop lt – on")], ssr="10"),
             page(3, "AC1 A", [L(100, EQ, "Fan A")], [L(100, CR, "NONE")], ssr="111")]
    g = m.build(pages)
    rels = {b.type: {(r["src"], r["dst"]) for r in b.rows} for b in g.rels}
    assert rels["FEEDS"] == {("MNA DA1", d) for d in ("ESS2CA", "ESS3AB", "CNTLAB1", "CNTLAB2", "CNTLAB3")}
    assert rels["POWERS"] == {("MNA DA1", "fan a"), ("AC1 A", "fan a")}  # one Equipment node, two buses
    assert rels["INDICATES"] == {("MNA DA1", "c/w freon loop lt – on")}  # case-folded key: page 2's copy is a duplicate
    assert rels["INDICATES_IF"] == {("MNA DA1", m.canon("If Sys 1 pwrd: Loss of PL TLM"))}
    cond = next(b for b in g.rels if b.type == "INDICATES_IF").rows[0]["props"]
    assert cond["condition"] == "If Sys 1 pwrd" and cond["source_page"] == 1
    assert g.notes["duplicate_edges"] == 2 and g.notes["none_indications"] == 1
    buses = {b["name"]: b for b in g.nodes["Bus"]}
    assert buses["MNA DA1"]["has_ssr"] and not buses["ESS2CA"]["has_ssr"] and buses["AC1 A"]["ssr"] == "111"


def test_make_cases_is_deterministic_and_distractors_are_foreign():
    ind = {"A": ["a1", "a2", "a3", "s"], "B": ["b1", "b2", "b3", "s"], "C": ["c1"]}
    c1 = fdir.make_cases(ind, trials=3, fracs=(0.5,), distractors=(2,), min_ind=3, seed=4)
    assert c1 == fdir.make_cases(ind, trials=3, fracs=(0.5,), distractors=(2,), min_ind=3, seed=4)
    assert {c["bus"] for c in c1} == {"A", "B"}  # C has fewer than min_ind indications
    for c in c1:
        own = set(ind[c["bus"]])
        assert len(c["obs"]) == 4 and len(set(c["obs"]) & own) == 2  # ceil(0.5 * 4) own + 2 foreign


def test_py_scores_rank_rare_matches_higher_with_tfidf():
    ind = {"A": ["common", "rareA"], "B": ["common", "b2", "b3"], "C": ["common", "c2"]}
    ans, _ = fdir.py_answers(ind, [{"bus": "A", "obs": ["common", "rareA"]}])
    assert ans["f1"][0][0] == ("A", 1.0)
    assert [b for b, _ in ans["tfidf"][0]] == ["A"]  # "common" is on every bus: weight log10(3/3) = 0


def test_fdir_engines_and_python_agree_end_to_end(tmp_path: Path):
    def crew(*xs: str) -> list[m.Line]:
        return [L(100 + 8.7 * i, CR, x) for i, x in enumerate(xs)]
    pages = [page(1, "MNA DA1", [L(100, EQ, "Fan A")], crew("MASTER ALARM lt – on", "FC PUMP lt – on", "AC VOLT lt – on"), "10"),
             page(2, "MNB DA2", [L(100, EQ, "Fan B")], crew("MASTER ALARM lt – on", "FREON tb – bp", "AC VOLT lt – on"), "30"),
             page(3, "MNC DA3", [L(100, EQ, "Fan C")], crew("MASTER ALARM lt – on", "H2O LOOP lt – on", "CRT 3 blanks",
                                                            "If Sys 1 pwrd: S62 BCE BYP"), "50")]
    g = m.build(pages)
    masters = {}
    for e in ("relate", "kuzu"):
        b = get_backend(e)
        masters[e] = tmp_path / e / f"fdir{b.suffix}"
        store.build_master(g, masters[e], b)
    r = fdir.run(["relate", "kuzu"], masters, trials=3, fracs=(0.4, 1.0), distractors=(0, 1), seed=2, isolate=False)
    assert r["setup"]["buses_with_indications"] == 3 and r["setup"]["cases"] == 3 * 3 * 4
    assert not r["engines"]["relate"]["n_errors"] and not r["engines"]["kuzu"]["n_errors"]
    assert r["engines"]["kuzu"]["same_answers_as_relate"] == {"f1": 1.0, "tfidf": 1.0}
    assert r["python"]["same_answers_as"]["relate"] == {"f1": 1.0, "tfidf": 1.0}
    assert r["engines"]["relate"]["quality"]["f1"]["100%+0"]["top1"] == 1.0
    assert "Quality" in fdir.report(r)
