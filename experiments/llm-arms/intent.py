"""Arm T: the model fills a small typed form (JSON, schema-constrained); code links the names and writes the Cypher.

The form's operations follow the graph schema (one relationship, a direction, list or count, plus a few graph-wide
forms), not any particular question. The test set's question types were known when it was written; the report says so.
"""
from __future__ import annotations

import json
import re

from rapidfuzz import fuzz, process

OPS = {
    "out": "things the entity points to through rel (e.g. equipment a bus powers, buses it takes down)",
    "in": "things that point to the entity through rel (e.g. buses that take it down, feed it, or list a signal)",
    "count_out": "how many things the entity points to through rel",
    "count_in": "how many things point to the entity through rel",
    "common_out": "things both entity and entity2 point to through rel",
    "common_in": "things that point to both entity and entity2 through rel",
    "page": "the book page of the entity's rel entries (entity2 = a specific item, if named)",
    "ssr": "the SSR number of the entity's bus-loss table",
    "chain": "bus names in order on the shortest SUPPLIES chain from entity to entity2",
    "upstream": "buses that can take the entity down through 1 to 4 SUPPLIES links",
    "most": "the bus with the most rel entries",
    "none": "how many bus-loss tables have no rel entries at all",
}
RELS = {
    "POWERS": "bus -> equipment lost when the bus is lost",
    "INDICATES": "bus -> unconditional crew indication / signal (e.g. 'HYD QTY 2', a caution light)",
    "SUPPLIES": "bus -> bus it takes down when lost (stated in the table titles)",
    "FEEDS": "bus -> bus it is one of the supplies of",
    "none": "no relationship needed (ssr, chain, upstream)",
}

SCHEMA = {
    "type": "object",
    "properties": {
        "op": {"type": "string", "enum": list(OPS)},
        "rel": {"type": "string", "enum": list(RELS)},
        "entity": {"type": "string"},
        "entity2": {"type": "string"},
    },
    "required": ["op", "rel", "entity", "entity2"],
}

EXAMPLES = [  # entities not used in the dev or test questions
    ("Which equipment is lost with MNC MMC4?", {"op": "out", "rel": "POWERS", "entity": "MNC MMC4", "entity2": ""}),
    ("How many buses feed CNTLCA3?", {"op": "count_in", "rel": "FEEDS", "entity": "CNTLCA3", "entity2": ""}),
    ("Which bus losses list 'S69 FC PUMP 3'?", {"op": "in", "rel": "INDICATES", "entity": "S69 FC PUMP 3",
                                                "entity2": ""}),
    ("Shortest supply chain from MNB DA2 to AC2 B?", {"op": "chain", "rel": "none", "entity": "MNB DA2",
                                                       "entity2": "AC2 B"}),
]


def prompt(question: str, linked: str = "") -> str:
    ops = "\n".join(f"  {k}: {v}" for k, v in OPS.items())
    rels = "\n".join(f"  {k}: {v}" for k, v in RELS.items())
    ex = "\n".join(f"Q: {q}\nA: {json.dumps(a)}" for q, a in EXAMPLES)
    return (
        "You turn a question about the Space Shuttle bus-loss tables (NASA JSC-48027) into a JSON form. "
        "Do not answer the question; fill the form.\n\n"
        f"op (what to compute):\n{ops}\n\nrel (which relationship):\n{rels}\n\n"
        "entity / entity2: names copied from the question (bus names like 'MNA DA1', 'AC1 A', 'CNTLAB1'; "
        "signal names like 'HYD QTY 2'). Use \"\" when not needed.\n"
        + (f"\nNames found in the graph for this question: {linked}\n" if linked else "")
        + f"\nExamples:\n{ex}\n\nQ: {question}\nA:"
    )


class Linker:
    """Snap a model-written name to an existing node name: buses first, then signals, then equipment."""

    def __init__(self, db) -> None:
        q = lambda s: [r["n"] for r in db.q(s)]
        self.names = {"Bus": q("MATCH (b:Bus) RETURN b.name AS n"),
                      "Signal": q("MATCH (s:Signal) RETURN s.name AS n"),
                      "Equipment": q("MATCH (e:Equipment) RETURN DISTINCT e.name AS n")}

    def snap(self, text: str, labels: tuple[str, ...]) -> tuple[str | None, str | None, float]:
        best = (None, None, 0.0)
        for lab in labels:
            hit = process.extractOne(text, self.names[lab], scorer=fuzz.WRatio, processor=str.upper)
            if hit and hit[1] > best[2]:
                best = (hit[0], lab, hit[1])
        return best

    def mentions(self, question: str, k: int = 4) -> list[str]:
        """Names quoted or bus-like in the question, linked: given to the model as hints."""
        cands = re.findall(r"'([^']+)'", question) + re.findall(r"\b(?:MN[ABC]|AC\d|ESS\w+|CNTL\w+|CABPL\d|MNB/C)"
                                                              r"(?:\s+[A-Z0-9/&]+)?\b", question)
        out = []
        for c in cands[:k]:
            name, lab, score = self.snap(c, ("Bus", "Signal", "Equipment"))
            if name and score >= 85 and f"{lab} '{name}'" not in out:
                out.append(f"{lab} '{name}'")
        return out


def compose(form: dict, linker: Linker) -> tuple[str | None, dict]:
    """Form -> (Cypher, params). None if the form can't be turned into a query."""
    op, rel = form.get("op"), form.get("rel")
    e1, e2 = (form.get("entity") or "").strip(), (form.get("entity2") or "").strip()
    target_labels = {"POWERS": ("Equipment",), "INDICATES": ("Signal",), "SUPPLIES": ("Bus",), "FEEDS": ("Bus",)}
    p: dict = {}

    def bus(x):
        return linker.snap(x, ("Bus",))[0]

    if op in ("out", "count_out", "common_out", "page", "ssr", "most", "chain", "upstream", "none"):
        p["a"] = bus(e1) if e1 else None
    if op in ("in", "count_in", "common_in"):
        labs = ("Bus",) if rel in ("SUPPLIES", "FEEDS") else target_labels.get(rel, ("Bus",))
        p["a"] = linker.snap(e1, labs)[0] if e1 else None
    tgt = {"POWERS": "(t:Equipment)", "INDICATES": "(:Indication)-[:OF_SIGNAL]->(t:Signal)",
           "SUPPLIES": "(t:Bus)", "FEEDS": "(t:Bus)"}.get(rel)
    ret_out = {"POWERS": "t.name", "SUPPLIES": "t.name", "FEEDS": "t.name"}

    if op == "out" and tgt:
        if rel == "INDICATES":
            return "MATCH (:Bus {name:$a})-[:INDICATES]->(i:Indication) RETURN DISTINCT i.text", p
        return f"MATCH (:Bus {{name:$a}})-[:{rel}]->{tgt} RETURN DISTINCT {ret_out[rel]}", p
    if op == "count_out" and tgt:
        node = "(t:Indication)" if rel == "INDICATES" else tgt
        return f"MATCH (:Bus {{name:$a}})-[:{rel}]->{node} RETURN count(DISTINCT t)", p
    if op in ("in", "count_in") and rel in ("SUPPLIES", "FEEDS", "INDICATES", "POWERS"):
        if rel == "INDICATES":
            pat = "(b:Bus)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(:Signal {name:$a})"
        elif rel == "POWERS":
            pat = "(b:Bus)-[:POWERS]->(:Equipment {name:$a})"
        else:
            pat = f"(b:Bus)-[:{rel}]->(:Bus {{name:$a}})"
        return (f"MATCH {pat} RETURN DISTINCT b.name" if op == "in" else f"MATCH {pat} RETURN count(DISTINCT b)"), p
    if op == "common_out" and tgt:
        p["b"] = bus(e2)
        tgt2 = tgt.replace("(t:", "(t:").replace("->(t", "->(t")
        back = {"POWERS": "<-[:POWERS]-", "SUPPLIES": "<-[:SUPPLIES]-", "FEEDS": "<-[:FEEDS]-"}.get(rel)
        if rel == "INDICATES":
            return ("MATCH (:Bus {name:$a})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(t:Signal)"
                    "<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(:Bus {name:$b}) RETURN DISTINCT t.name"), p
        return f"MATCH (:Bus {{name:$a}})-[:{rel}]->{tgt2}{back}(:Bus {{name:$b}}) RETURN DISTINCT t.name", p
    if op == "common_in" and rel in ("SUPPLIES", "FEEDS"):
        p["b"] = bus(e2)
        return (f"MATCH (:Bus {{name:$a}})<-[:{rel}]-(x:Bus)-[:{rel}]->(:Bus {{name:$b}}) "
                "RETURN DISTINCT x.name"), p
    if op == "page" and rel in ("POWERS", "INDICATES", "SUPPLIES", "FEEDS"):
        if e2:
            name, lab, _ = linker.snap(e2, target_labels.get(rel, ("Equipment",)) + ("Equipment", "Bus"))
            p["b"] = name
            node = {"Equipment": "(:Equipment {name:$b})", "Bus": "(:Bus {name:$b})",
                    "Signal": "(:Indication)-[:OF_SIGNAL]->(:Signal {name:$b})"}[lab]
            return f"MATCH (:Bus {{name:$a}})-[r:{rel}]->{node} RETURN DISTINCT r.page_label", p
        return f"MATCH (:Bus {{name:$a}})-[r:{rel}]->() RETURN DISTINCT r.page_label", p
    if op == "ssr":
        return "MATCH (b:Bus {name:$a}) RETURN b.ssr", p
    if op == "chain":
        p["b"] = bus(e2)
        return ("MATCH p = SHORTEST 1 (:Bus {name:$a})-[:SUPPLIES]->+(:Bus {name:$b}) "
                "RETURN [n IN nodes(p) | n.name]"), p
    if op == "upstream":
        return "MATCH (u:Bus)-[:SUPPLIES*1..4]->(:Bus {name:$a}) RETURN DISTINCT u.name", p
    if op == "most" and rel in ("POWERS", "INDICATES", "SUPPLIES", "FEEDS"):
        node = {"POWERS": "(t:Equipment)", "INDICATES": "(t:Indication)"}.get(rel, "(t:Bus)")
        return f"MATCH (b:Bus)-[:{rel}]->{node} WITH b, count(DISTINCT t) AS n ORDER BY n DESC LIMIT 1 RETURN b.name", {}
    if op == "none" and rel in ("POWERS", "INDICATES", "SUPPLIES", "FEEDS"):
        return f"MATCH (b:Bus) WHERE b.has_ssr AND NOT (b)-[:{rel}]->() RETURN count(b)", {}
    return None, p


# ---------------------------------------------------------------------------------------------------------------
# T2: the model only picks a named operation; the entities are found in the question by code.
# One operation per (relationship, direction, list|count), named in the book's own words.
OPS2 = {
    # name: (compose op, rel, slots, description)
    "equipment_lost_with_bus": ("out", "POWERS", "bus", "equipment lost when a bus is lost"),
    "count_equipment_lost_with_bus": ("count_out", "POWERS", "bus", "how many equipment items a bus loss takes out"),
    "indications_of_bus": ("out", "INDICATES", "bus", "crew indications listed for a bus loss"),
    "count_indications_of_bus": ("count_out", "INDICATES", "bus", "how many crew indications a bus loss lists"),
    "bus_losses_listing_signal": ("in", "INDICATES", "item", "which bus losses list a given indication or signal"),
    "bus_losses_losing_equipment": ("in", "POWERS", "item", "which bus losses take out a given equipment item"),
    "buses_taken_down_by_loss_of": ("out", "SUPPLIES", "bus", "buses that go down when a given bus is lost"),
    "count_buses_taken_down_by_loss_of": ("count_out", "SUPPLIES", "bus",
                                          "how many buses go down when a given bus is lost"),
    "bus_losses_that_take_down": ("in", "SUPPLIES", "bus", "which bus losses take a given bus down"),
    "supplies_of_bus": ("in", "FEEDS", "bus", "the buses that feed / supply a given bus"),
    "count_supplies_of_bus": ("count_in", "FEEDS", "bus", "how many buses feed / supply a given bus"),
    "buses_fed_by": ("out", "FEEDS", "bus", "the buses that a given bus feeds"),
    "equipment_common_to_two_buses": ("common_out", "POWERS", "bus2", "equipment listed under both of two buses"),
    "signals_common_to_two_buses": ("common_out", "INDICATES", "bus2",
                                    "indications / signals listed under both of two buses"),
    "supplies_common_to_two_buses": ("common_in", "FEEDS", "bus2", "buses that feed both of two buses"),
    "page_of_item_on_bus_table": ("page", "POWERS", "bus+item", "the page where an item is listed on a bus's table"),
    "page_of_bus_table": ("page", "POWERS", "bus", "the page of a bus's bus-loss table"),
    "ssr_of_bus": ("ssr", "none", "bus", "the SSR number of a bus's table"),
    "shortest_supply_chain": ("chain", "none", "bus2", "the buses in order on the supply chain from one bus to "
                                                      "another"),
    "all_upstream_losses": ("upstream", "none", "bus", "every bus that can take a given bus down through a chain"),
    "bus_with_most_equipment": ("most", "POWERS", "", "the bus loss that lists the most equipment"),
    "bus_with_most_indications": ("most", "INDICATES", "", "the bus loss that lists the most crew indications"),
    "count_tables_without_indications": ("none", "INDICATES", "",
                                         "how many bus-loss tables list no crew indication"),
}
SCHEMA2 = {"type": "object", "properties": {"op": {"type": "string", "enum": list(OPS2)}}, "required": ["op"]}
EXAMPLES2 = [  # entities and wording not used in the dev or test questions
    ("What is lost with MNC MMC4?", "equipment_lost_with_bus"),
    ("Which buses supply CNTLCA3?", "supplies_of_bus"),
    ("Which losses list 'S69 FC PUMP 3'?", "bus_losses_listing_signal"),
    ("Losing MNB DA2 takes down which buses?", "buses_taken_down_by_loss_of"),
]


def prompt2(question: str, examples: bool = True) -> str:
    ops = "\n".join(f"  {k}: {v[3]}" for k, v in OPS2.items())
    ex = "\n".join(f"Q: {q}\nA: {{\"op\": \"{a}\"}}" for q, a in EXAMPLES2) if examples else ""
    return ("Pick the one operation that answers this question about the Space Shuttle bus-loss tables. "
            "Do not answer the question.\n\nOperations:\n" + ops + "\n\n"
            + (f"Examples:\n{ex}\n\n" if ex else "") + f"Q: {question}\nA:")


def mentions_ordered(question: str, linker: Linker) -> list[tuple[str, str]]:
    """(label, name) in the order they appear: bus names matched literally (longest first), quoted names snapped
    to a signal, equipment item or bus."""
    spans = []
    for name in sorted(linker.names["Bus"], key=len, reverse=True):
        for m in re.finditer(r"(?<![\w/&])" + re.escape(name) + r"(?![\w/&])", question):
            if not any(a < m.end() and m.start() < b for a, b, *_ in spans):
                spans.append((m.start(), m.end(), "Bus", name))
    for m in re.finditer(r"'([^']+)'", question):
        if any(a <= m.start() < b for a, b, *_ in spans):
            continue
        name, lab, score = linker.snap(m.group(1), ("Signal", "Equipment", "Bus"))
        if name and score >= 85:
            spans.append((m.start(), m.end(), lab, name))
    return [(lab, name) for _, _, lab, name in sorted(spans)]


def compose2(op_name: str, question: str, linker: Linker) -> tuple[str | None, dict, list]:
    if op_name not in OPS2:
        return None, {}, []
    op, rel, slots, _ = OPS2[op_name]
    found = mentions_ordered(question, linker)
    buses = [n for lab, n in found if lab == "Bus"]
    items = [n for lab, n in found if lab != "Bus"]
    form = {"op": op, "rel": rel, "entity": "", "entity2": ""}
    if slots == "bus" and buses:
        form["entity"] = buses[0]
    elif slots == "item" and (items or buses):
        form["entity"] = (items or buses)[0]
    elif slots == "bus2" and len(buses) >= 2:
        form["entity"], form["entity2"] = buses[0], buses[1]
    elif slots == "bus+item" and buses:
        form["entity"], form["entity2"] = buses[0], (items[0] if items else "")
    elif slots:
        return None, {}, found
    cy, p = compose(form, linker)
    return cy, p, found


# ---------------------------------------------------------------------------------------------------------------
# T3: as T2, but the menu is narrowed to the operations that fit what the question names (by graph type), and the
# item operations are merged: the found item's label decides INDICATES (signal) or POWERS (equipment).
OPS3 = {k: v for k, v in OPS2.items() if k not in ("bus_losses_listing_signal", "bus_losses_losing_equipment")}
OPS3["bus_losses_listing_item"] = ("in", "*", "item", "which bus losses list a given indication, signal or "
                                                      "equipment item")


def menu3(found: list[tuple[str, str]]) -> list[str]:
    buses = sum(lab == "Bus" for lab, _ in found)
    items = sum(lab != "Bus" for lab, _ in found)
    def fits(slots: str) -> bool:
        if slots == "":
            return not found  # graph-wide operations only when the question names nothing
        if slots == "item":
            return items >= 1
        if slots == "bus+item":
            return buses >= 1 and items >= 1
        if slots == "bus2":
            return buses >= 2
        return buses >= 1 and items == 0 and (slots == "bus") and buses == 1
    return [k for k, v in OPS3.items() if fits(v[2])]


def prompt3(question: str, menu: list[str], examples: bool = True) -> str:
    ops = "\n".join(f"  {k}: {OPS3[k][3]}" for k in menu)
    ex = [(q, a if a in menu else None) for q, a in EXAMPLES2]
    ex = [(q, "bus_losses_listing_item" if a is None and "list" in q else a) for q, a in ex]
    ex_txt = "\n".join(f"Q: {q}\nA: {{\"op\": \"{a}\"}}" for q, a in ex if a in menu) if examples else ""
    return ("Pick the one operation that answers this question about the Space Shuttle bus-loss tables. "
            "Do not answer the question.\n\nOperations:\n" + ops + "\n\n"
            + (f"Examples:\n{ex_txt}\n\n" if ex_txt else "") + f"Q: {question}\nA:")


def schema3(menu: list[str]) -> dict:
    return {"type": "object", "properties": {"op": {"type": "string", "enum": menu}}, "required": ["op"]}


def compose3(op_name: str, question: str, linker: Linker) -> tuple[str | None, dict, list]:
    found = mentions_ordered(question, linker)
    if op_name == "bus_losses_listing_item":
        items = [(lab, n) for lab, n in found if lab != "Bus"]
        if not items:
            return None, {}, found
        lab, name = items[0]
        return compose({"op": "in", "rel": "INDICATES" if lab == "Signal" else "POWERS", "entity": name,
                        "entity2": ""}, linker) + (found,)
    return compose2(op_name, question, linker)
