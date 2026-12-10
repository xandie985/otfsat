"""FDIR copilot: the operator questions, each one Cypher statement on the read-only fault graph.

    lookup       free text an operator types ("fc2 cool pump")  -> signals (full-text index, BM25)
    diagnose     observed indications                          -> ranked bus losses that explain them (F1)
    explain      one candidate bus + the observations          -> which alarms it covers, which it predicts but
                                                                  weren't seen, its conditional ones, with pages
    differential the top candidates                            -> for each, unseen signals only it predicts:
                                                                  what to check next to tell them apart
    impact       one bus loss                                  -> equipment lost by panel, buses that lose one of
                                                                  their supplies and what still feeds them
    upstream     one bus                                       -> stated SUPPLIES chains that end at it
    check        any Cypher statement                          -> refused unless Relate's classify() (EXPLAIN,
                                                                  nothing executed) says it only reads
    whatif       one or more failed buses                      -> everything lost, to a fixpoint over SUPPLIES
                                                                  and fully de-supplied FEEDS targets; what is
                                                                  lost only when the failures combine

Every row that states a fact from the book carries `page_label` (the book's page, e.g. "7-131"), so an answer can
be checked against NASA's procedure. The same statements work from the Relate CLI and over MCP (README).
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Signals, not indications: the same measurement is worded differently on different tables (loader.signal()).
LOOKUP = """
MATCH (s:Signal)
SEARCH s IN (FULLTEXT INDEX signal_fts FOR $q LIMIT $k) SCORE AS score
RETURN s.name AS signal, score
ORDER BY score DESC, signal"""

# F1 over signals: hits = observed signals the bus's table lists (unconditionally); total = signals it lists.
DIAGNOSE = """
UNWIND $obs AS o
MATCH (:Signal {name: o})<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(b:Bus)
WITH b, count(DISTINCT o) AS hit
MATCH (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
WITH b, hit, count(DISTINCT s) AS total
RETURN b.name AS bus, b.ssr AS ssr, hit, total, 2.0 * hit / ($n + total) AS score
ORDER BY score DESC, bus
LIMIT $k"""

EXPLAIN = """
MATCH (b:Bus {name: $bus})-[r:INDICATES|INDICATES_IF]->(i:Indication)-[:OF_SIGNAL]->(s:Signal)
RETURN s.name AS signal, i.text AS text, type(r) AS rel, r.condition AS condition, r.panel AS panel,
       r.page_label AS page, s.name IN $obs AS seen
ORDER BY seen DESC, rel, page, text"""

# For each candidate: unseen signals that only it predicts (among the candidates), the most specific first (listed
# on the fewest bus tables in the whole book). Seeing one confirms that candidate; its absence counts against it.
DIFFERENTIAL = """
UNWIND $cands AS c
MATCH (b:Bus {name: c})-[r:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
WHERE NOT s.name IN $obs
WITH s, collect(DISTINCT b.name) AS holders, collect(DISTINCT r.page_label) AS pages
WHERE size(holders) = 1
WITH holders[0] AS bus, s, pages, COUNT { (s)<-[:OF_SIGNAL]-(:Indication)<-[:INDICATES]-(:Bus) } AS tables
ORDER BY bus, tables, s.name
WITH bus, collect({signal: s.name, pages: pages, tables: tables})[..$per] AS checks
RETURN bus, checks"""

IMPACT_EQUIPMENT = """
MATCH (b:Bus {name: $bus})-[r:POWERS]->(e:Equipment)
RETURN coalesce(r.panel, '') AS panel, e.name AS equipment, r.page_label AS page
ORDER BY panel, page, equipment"""

# A FEEDS target (ESS2CA, CNTLAB1, ...) has several supplies; losing one bus removes one of them.
IMPACT_FEEDS = """
MATCH (b:Bus {name: $bus})-[f:FEEDS]->(t:Bus)
OPTIONAL MATCH (t)<-[:FEEDS]-(o:Bus) WHERE o <> b
RETURN t.name AS target, f.page_label AS page, collect(o.name) AS other_supplies
ORDER BY target"""

# Who could have taken this bus down: stated SUPPLIES chains ending at it, shortest first.
UPSTREAM = """
MATCH p = (u:Bus)-[:SUPPLIES*1..4]->(:Bus {name: $bus})
RETURN [n IN nodes(p) | n.name] AS chain, [r IN relationships(p) | r.page_label] AS pages,
       [r IN relationships(p) | r.basis] AS basis
ORDER BY length(p), chain[0]"""

# One round of a what-if: buses the lost set takes down (stated SUPPLIES) ...
WHATIF_SUPPLIES = """
MATCH (b:Bus)-[r:SUPPLIES]->(d:Bus)
WHERE b.name IN $lost AND NOT d.name IN $lost
RETURN d.name AS bus, b.name AS via, r.basis AS basis, r.page_label AS page
ORDER BY bus, via"""

# ... and fed buses (FEEDS targets) whose every supply is now lost.
WHATIF_FEEDS = """
MATCH (t:Bus)<-[:FEEDS]-(:Bus)
WHERE NOT t.name IN $lost
WITH DISTINCT t, [(t)<-[f:FEEDS]-(x:Bus) | {name: x.name, page: f.page_label}] AS supplies
WHERE all(s IN supplies WHERE s.name IN $lost)
RETURN t.name AS bus, [s IN supplies | s.name] AS via, 'all supplies lost' AS basis,
       [s IN supplies | s.page][0] AS page"""

WHATIF_PARTIAL = """
MATCH (t:Bus)<-[:FEEDS]-(x:Bus)
WHERE NOT t.name IN $lost
WITH t, collect(x.name) AS supplies
WITH t, [s IN supplies WHERE s IN $lost] AS gone, [s IN supplies WHERE NOT s IN $lost] AS left
WHERE size(gone) > 0
RETURN t.name AS bus, gone, left ORDER BY bus"""

WHATIF_TOTALS = """
MATCH (b:Bus) WHERE b.name IN $lost
OPTIONAL MATCH (b)-[:POWERS]->(e:Equipment)
WITH collect(DISTINCT e) AS eq
UNWIND $lost AS n
OPTIONAL MATCH (:Bus {name: n})-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal)
RETURN size(eq) AS equipment, count(DISTINCT s) AS signals"""

# The shortest stated chain from any failed bus to a lost one (Relate's GQL-style SHORTEST path selector).
SHORTEST_CHAIN = """
MATCH p = SHORTEST 1 (a:Bus)-[:SUPPLIES]->+(b:Bus {name: $bus})
WHERE a.name IN $failed
RETURN [n IN nodes(p) | n.name] AS chain, [r IN relationships(p) | r.page_label] AS pages
ORDER BY size(chain)
LIMIT 1"""

_WORD = re.compile(r"[A-Za-z0-9Φφ]+")  # Φ: AC phases ("ΦA") are indexed as words


def fulltext_query(text: str) -> str:
    """Operator text -> a safe full-text query: words only, so '(', ':', '/' and quotes can't break the parser,
    and an upper-case AND/OR/NOT typed in an alarm stays a word."""
    # The book writes AC phases as "ΦA"; an operator types "phase A" or "ph A".
    text = re.sub(r"(?i)\b(?:phase|ph)\s*([abc])\b", lambda m: "Φ" + m.group(1).upper(), text)
    return " ".join(w.lower() for w in _WORD.findall(text))


class Copilot:
    """Read-only session on a fault-graph master. Relate only: the SEARCH clause is Relate's."""

    def __init__(self, master: str | Path, timeout_s: float = 10.0) -> None:
        import relate

        self.db = relate.connect(str(master), read_only=True)
        self.db.statement_timeout = timeout_s

    def q(self, statement: str, **params: Any) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(statement, params).fetchall()]

    def lookup(self, text: str, k: int = 5) -> list[dict[str, Any]]:
        query = fulltext_query(text)
        return self.q(LOOKUP, q=query, k=k) if query else []

    def resolve(self, alarms: list[str]) -> list[dict[str, Any]]:
        """Each typed alarm -> its best full-text match (or None), keeping the runner-up for the operator to see."""
        out = []
        for a in alarms:
            hits = self.lookup(a, k=2)
            out.append({"typed": a, "match": hits[0] if hits else None, "next": hits[1] if len(hits) > 1 else None})
        return out

    def diagnose(self, obs: list[str], k: int = 5) -> list[dict[str, Any]]:
        obs = sorted(set(obs))
        rows = self.q(DIAGNOSE, obs=obs, n=float(len(obs)), k=k)
        for r in rows:
            r["score"] = round(r["score"], 3)
        return rows

    def explain(self, bus: str, obs: list[str]) -> list[dict[str, Any]]:
        return self.q(EXPLAIN, bus=bus, obs=obs)

    def differential(self, cands: list[str], obs: list[str], per: int = 3) -> list[dict[str, Any]]:
        """[{bus, checks: [{signal, pages, tables}]}] in the candidates' rank order."""
        if len(cands) < 2:
            return []
        rows = {r["bus"]: r["checks"] for r in self.q(DIFFERENTIAL, cands=cands, obs=obs, per=per)}
        return [{"bus": c, "checks": rows.get(c, [])} for c in cands]

    def impact(self, bus: str) -> dict[str, list[dict[str, Any]]]:
        return {"equipment": self.q(IMPACT_EQUIPMENT, bus=bus), "feeds": self.q(IMPACT_FEEDS, bus=bus)}

    def upstream(self, bus: str) -> list[dict[str, Any]]:
        return self.q(UPSTREAM, bus=bus)

    def whatif(self, failed: list[str], max_rounds: int = 10) -> dict[str, Any]:
        """Failed buses -> everything lost, to a fixpoint: stated SUPPLIES, then fed buses with no supply left,
        then what those supply, ... Each lost bus records why (the bus or supplies it lost) and the page."""
        unknown = [f for f in failed if not self.q("MATCH (b:Bus {name: $n}) RETURN 1 AS ok", n=f)]
        if unknown:
            raise ValueError(f"no such bus: {', '.join(unknown)}")
        lost = {f: {"via": None, "basis": "failed", "page": None, "round": 0} for f in failed}
        for rnd in range(1, max_rounds + 1):
            names = sorted(lost)
            new = self.q(WHATIF_SUPPLIES, lost=names) + self.q(WHATIF_FEEDS, lost=names)
            new = [r for r in new if r["bus"] not in lost]
            if not new:
                break
            for r in new:
                lost.setdefault(r["bus"], {"via": r["via"], "basis": r["basis"], "page": r["page"], "round": rnd})
        names = sorted(lost)
        totals = self.q(WHATIF_TOTALS, lost=names)[0]
        chains = [c for b, why in lost.items() if why["round"] >= 2 and why["basis"] != "all supplies lost"
                  for c in self.q(SHORTEST_CHAIN, bus=b, failed=failed)]
        chains.sort(key=lambda c: (-len(c["chain"]), c["chain"]))
        return {"failed": failed, "lost": lost, "partial": self.q(WHATIF_PARTIAL, lost=names), "chains": chains,
                **totals}

    def combination(self, failed: list[str]) -> dict[str, Any]:
        """What the failures do together that none does alone: buses lost only in combination."""
        both = self.whatif(failed)
        alone = set().union(*(self.whatif([f])["lost"] for f in failed))
        only = {b: why for b, why in both["lost"].items() if b not in alone}
        extra = self.q("""MATCH (b:Bus)-[:POWERS]->(e:Equipment) WHERE b.name IN $only
                          RETURN count(DISTINCT e) AS equipment""", only=sorted(only))[0]["equipment"]
        return {**both, "only_together": only, "only_together_equipment": extra}

    def check(self, statement: str, **params: Any) -> dict[str, Any]:
        """Gate for free Cypher (an agent's or an operator's): Relate plans it with EXPLAIN and reports whether it
        reads ('r'), writes ('w'/'rw') or changes the schema ('s'). Nothing executes. Only reads pass."""
        summary = self.db.classify(statement, params) if params else self.db.classify(statement)
        kind = summary.query_type
        return {"query_type": kind, "allowed": kind == "r",
                "reason": None if kind == "r" else {"w": "writes", "rw": "reads and writes", "s": "changes the schema"}
                .get(kind, f"query type {kind!r}")}

    def ask(self, statement: str, **params: Any) -> dict[str, Any]:
        """check() first; run it only if it reads. The session is read-only anyway: this refuses before running."""
        verdict = self.check(statement, **params)
        if not verdict["allowed"]:
            return {**verdict, "rows": None}
        return {**verdict, "rows": self.q(statement, **params)}

    def subgraph(self, bus: str, obs: list[str]):
        """The diagnosis as graph objects (observed alarms, the bus, what it powers and feeds) for relate.viz."""
        return self.db.execute("""
            MATCH (b:Bus {name: $bus})
            OPTIONAL MATCH p1 = (b)-[:INDICATES]->(:Indication)-[:OF_SIGNAL]->(s:Signal) WHERE s.name IN $obs
            OPTIONAL MATCH p2 = (b)-[:POWERS]->(:Equipment)
            OPTIONAL MATCH p3 = (b)-[:FEEDS]->(:Bus)
            RETURN b, collect(DISTINCT p1) AS seen, collect(DISTINCT p2) AS powers, collect(DISTINCT p3) AS feeds""",
                               {"bus": bus, "obs": obs})

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Copilot":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
