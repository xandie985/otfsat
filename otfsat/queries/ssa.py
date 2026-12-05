"""Query pack for the space-situational-awareness scenario (catalogue master + SOCRATES overlay).

Each query has a plain-English question (for later LLM / Text2Cypher evaluation), a hop count (shallow queries are the
control group: the study says graphs help multi-hop questions, not shallow ones), and a fully ordered result, with
tie-breakers, so result hashes compare across engines and runs. Rule: every ORDER BY that feeds a LIMIT must end in
keys that make rows unique (ids, plus `tca` where the same pair can meet twice in a week).

`cypher` is the reference semantics and runs on every engine, so a wrong answer shows up as a hash mismatch.
`variants` holds an engine-specific rewrite of the same question where an engine can't run the reference correctly
(a bug or a dialect gap). The bench runs it as an extra row `<id>@<engine>`, so the engine's speed can still be
compared without hiding the failure.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

DEFAULT_PARAMS: dict[str, Any] = {"norad_id": 25544, "series": "STARLINK"}  # ISS (ZARYA); Starlink series


@dataclass(frozen=True)
class Query:
    id: str
    question: str
    hops: int
    cypher: str
    overlay: bool = False  # needs the SOCRATES overlay
    params: dict[str, Any] = field(default_factory=dict)
    variants: dict[str, str] = field(default_factory=dict)  # engine name -> rewrite of the same question


PACK: list[Query] = [
    Query("q01_counts_by_type", "How many catalogued objects are there of each type?", 0, """
        MATCH (o:Object) WHERE o.stub IS NULL
        RETURN o.type AS type, count(*) AS objects ORDER BY objects DESC, type"""),
    Query("q02_object_card", "Who owns object $norad_id, and when and where was it launched?", 2, """
        MATCH (o:Object {norad_id: $norad_id})
        OPTIONAL MATCH (o)-[:LAUNCHED_ON]->(l:Launch)
        OPTIONAL MATCH (l)-[:FROM_SITE]->(s:LaunchSite)
        OPTIONAL MATCH (o)-[:OWNED_BY]->(w:Owner)
        RETURN o.name AS name, o.type AS type, l.id AS launch, l.date AS launch_date, s.code AS site,
               w.code AS owner""", params={"norad_id": None}),
    Query("q03_owners_in_orbit", "Which owners have the most objects still in orbit?", 1, """
        MATCH (o:Object {in_orbit: true})-[:OWNED_BY]->(w:Owner)
        RETURN w.code AS owner, count(o) AS in_orbit ORDER BY in_orbit DESC, owner LIMIT 10"""),
    Query("q04_largest_breakups", "Which objects broke up into the most catalogued fragments, and how many remain in orbit?", 1, """
        MATCH (d:Object)-[:FRAGMENT_OF]->(p:Object)
        RETURN p.name AS parent, p.norad_id AS norad_id, count(d) AS fragments,
               sum(CASE WHEN d.in_orbit THEN 1 ELSE 0 END) AS in_orbit
        ORDER BY fragments DESC, norad_id LIMIT 10"""),
    Query("q05_launch_siblings", "What else went up on the same launch as object $norad_id?", 2, """
        MATCH (o:Object {norad_id: $norad_id})-[:LAUNCHED_ON]->(:Launch)<-[:LAUNCHED_ON]-(s:Object)
        WHERE s <> o
        RETURN s.type AS type, count(s) AS objects ORDER BY objects DESC, type""", params={"norad_id": None}),
    Query("q06_riskiest_approaches", "What are the ten riskiest close approaches this week, and who owns each object?", 3, """
        MATCH (a:Object)-[c:CLOSE_APPROACH]->(b:Object)
        WITH a, b, c ORDER BY coalesce(c.max_prob, 0.0) DESC, c.min_range_km, c.tca, a.norad_id, b.norad_id LIMIT 10
        OPTIONAL MATCH (a)-[:OWNED_BY]->(oa:Owner)
        OPTIONAL MATCH (b)-[:OWNED_BY]->(ob:Owner)
        RETURN a.name AS primary_object, oa.code AS primary_owner, b.name AS secondary_object, b.type AS secondary_type,
               ob.code AS secondary_owner, c.tca AS tca, c.min_range_km AS range_km, c.max_prob AS max_prob
        ORDER BY coalesce(max_prob, 0.0) DESC, range_km, tca, a.norad_id, b.norad_id""", overlay=True),
    Query("q07_series_vs_breakup_debris", "Which breakups' debris come close to $series satellites this week?", 3, """
        MATCH (:Series {name: $series})<-[:IN_SERIES]-(a:Object)-[c:CLOSE_APPROACH]-(d:Object)-[:FRAGMENT_OF]->(p:Object)
        RETURN p.name AS breakup_parent, count(DISTINCT a) AS members_at_risk, count(c) AS approaches,
               min(c.min_range_km) AS closest_km
        ORDER BY approaches DESC, breakup_parent LIMIT 10""", overlay=True, params={"series": None},
        # Kuzu 0.11.3 returns 0/null for count(c) and min() when count(DISTINCT a) shares the grouped RETURN.
        # Grouping by (parent name, member) first and then by name needs no DISTINCT. Group by the *name*, not the
        # node: several parents share a name ("CZ-4 R/B"), and the reference groups by name.
        variants={"kuzu": """
        MATCH (:Series {name: $series})<-[:IN_SERIES]-(a:Object)-[c:CLOSE_APPROACH]-(d:Object)-[:FRAGMENT_OF]->(p:Object)
        WITH p.name AS parent, a, count(c) AS n, min(c.min_range_km) AS m
        RETURN parent AS breakup_parent, count(a) AS members_at_risk, sum(n) AS approaches, min(m) AS closest_km
        ORDER BY approaches DESC, breakup_parent LIMIT 10"""}),
    Query("q08_cross_owner_pairs", "Which pairs of different owners have the most close approaches between their objects?", 3, """
        MATCH (oa:Owner)<-[:OWNED_BY]-(:Object)-[c:CLOSE_APPROACH]->(:Object)-[:OWNED_BY]->(ob:Owner)
        WHERE oa <> ob
        RETURN oa.code AS primary_owner, ob.code AS secondary_owner, count(c) AS approaches
        ORDER BY approaches DESC, primary_owner, secondary_owner LIMIT 10""", overlay=True),
    Query("q09_repeat_offenders", "Which objects are involved in the most close approaches?", 1, """
        MATCH (b:Object)-[c:CLOSE_APPROACH]-()
        RETURN b.name AS object, b.norad_id AS norad_id, b.type AS type, count(c) AS approaches
        ORDER BY approaches DESC, norad_id LIMIT 10""", overlay=True),
    Query("q10_two_step_exposure", "How many objects are within two close-approach steps of object $norad_id?", 2, """
        MATCH (a:Object {norad_id: $norad_id})-[:CLOSE_APPROACH*1..2]-(b:Object)
        WHERE b <> a
        RETURN count(DISTINCT b) AS objects""", overlay=True, params={"norad_id": None}),
    Query("q11_series_triage", "Which $series satellites have the riskiest approaches this week, with what, owned by whom, from which breakup?", 3, """
        MATCH (:Series {name: $series})<-[:IN_SERIES]-(a:Object)-[c:CLOSE_APPROACH]-(b:Object)
        WITH a, b, c ORDER BY coalesce(c.max_prob, 0.0) DESC, c.min_range_km, a.norad_id, b.norad_id, c.tca LIMIT 20
        OPTIONAL MATCH (b)-[:OWNED_BY]->(ob:Owner)
        OPTIONAL MATCH (b)-[:FRAGMENT_OF]->(p:Object)
        RETURN a.name AS member, b.name AS other, b.type AS other_type, ob.code AS other_owner, p.name AS breakup_parent,
               c.tca AS tca, c.min_range_km AS range_km, c.max_prob AS max_prob
        ORDER BY coalesce(max_prob, 0.0) DESC, range_km, a.norad_id, b.norad_id, tca""", overlay=True, params={"series": None}),
]


def params_for(q: Query, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """Fill a query's parameters from overrides, then DEFAULT_PARAMS."""
    merged = {**DEFAULT_PARAMS, **(overrides or {})}
    return {k: merged[k] for k in q.params}
