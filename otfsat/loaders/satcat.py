"""CelesTrak SATCAT CSV -> master SSA graph.

Format: https://celestrak.org/satcat/satcat-format.php. Columns are read by header name, so column order doesn't matter.

Schema
    (:Object {norad_id, name, intl_des, type, ops_status, launch_date, decay_date, period_min, inclination_deg,
              apogee_km, perigee_km, rcs_m2, data_status, orbit_center, orbit_type, in_orbit})
    (:Object)-[:LAUNCHED_ON]->(:Launch {id, date})-[:FROM_SITE]->(:LaunchSite {code})
    (:Object)-[:OWNED_BY]->(:Owner {code})
    (:Object)-[:FRAGMENT_OF]->(:Object)          derived, see below
    (:Object)-[:IN_SERIES]->(:Series {name})     derived, see below

Derived edges are heuristics. Their counts and the unmatched cases go into `GraphData.notes` so they can be audited:
- FRAGMENT_OF {rule}: a DEB object named "<prefix> DEB..." links to the non-debris object of the same launch named
  <prefix> (rule "name", e.g. "FENGYUN 1C DEB" -> "FENGYUN 1C"), else to that launch's single rocket body named
  "<prefix> R/B" (rule "rocket_body", e.g. "DELTA 1 DEB" -> "DELTA 1 R/B"). Several matching stages = ambiguous, unlinked.
  Debris not named "... DEB" (e.g. "SL-6 PLAT", "WESTFORD NEEDLES") stays unlinked.
- IN_SERIES: payloads whose names are "<word(s)><sep><number>" (STARLINK-1007, IRIDIUM 106, COSMOS 2251) are grouped
  by the prefix when the group has at least `min_series` members. A series is a naming family, not necessarily an
  operational constellation (COSMOS is a series, not a constellation).
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path

from ..model import GraphData

TYPES = {"PAY": "PAYLOAD", "R/B": "ROCKET_BODY", "DEB": "DEBRIS", "UNK": "UNKNOWN"}
_LAUNCH = re.compile(r"^(\d{4}-\d{3})[A-Z]*$")
_SERIES = re.compile(r"^([A-Z][A-Z]*(?: [A-Z]+)?)[- ](\d+)[A-Z]?$")
_DEB = re.compile(r"^(.+?)\s+DEB\b")


def _num(v: str | None) -> float | None:
    v = (v or "").strip()
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _int(v: str | None) -> int | None:
    n = _num(v)
    return int(n) if n is not None else None


def _date(v: str | None) -> str | None:
    v = (v or "").strip()
    return v[:10] if v else None


def load(path: str | Path, min_series: int = 10) -> GraphData:
    g = GraphData()
    objects: list[dict] = []
    launches: dict[str, dict] = {}
    sites: set[str] = set()
    owners: set[str] = set()
    by_launch_name: dict[tuple[str, str], int] = {}
    rocket_bodies: dict[str, list[tuple[str, int]]] = defaultdict(list)
    skipped = 0

    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            norad = _int(row.get("NORAD_CAT_ID"))
            if norad is None:
                skipped += 1
                continue
            name = (row.get("OBJECT_NAME") or "").strip()
            intl = (row.get("OBJECT_ID") or "").strip()
            otype = TYPES.get((row.get("OBJECT_TYPE") or "").strip(), (row.get("OBJECT_TYPE") or "").strip() or None)
            decay = _date(row.get("DECAY_DATE"))
            obj = {
                "norad_id": norad,
                "name": name,
                "intl_des": intl,
                "type": otype,
                "ops_status": (row.get("OPS_STATUS_CODE") or "").strip(),
                "launch_date": _date(row.get("LAUNCH_DATE")),
                "decay_date": decay,
                "period_min": _num(row.get("PERIOD")),
                "inclination_deg": _num(row.get("INCLINATION")),
                "apogee_km": _num(row.get("APOGEE")),
                "perigee_km": _num(row.get("PERIGEE")),
                "rcs_m2": _num(row.get("RCS")),
                "data_status": (row.get("DATA_STATUS_CODE") or "").strip(),
                "orbit_center": (row.get("ORBIT_CENTER") or "").strip(),
                "orbit_type": (row.get("ORBIT_TYPE") or "").strip(),
                "in_orbit": decay is None,
            }
            objects.append(obj)

            m = _LAUNCH.match(intl)
            if m:
                lid = m.group(1)
                launches.setdefault(lid, {"id": lid, "date": obj["launch_date"], "site": (row.get("LAUNCH_SITE") or "").strip()})
                g.rel_batch("LAUNCHED_ON", "Object", "Launch").add(norad, lid)
                if otype != "DEBRIS":
                    by_launch_name.setdefault((lid, name), norad)
                    if otype == "ROCKET_BODY":
                        rocket_bodies[lid].append((name, norad))
            owner = (row.get("OWNER") or "").strip()
            if owner:
                owners.add(owner)
                g.rel_batch("OWNED_BY", "Object", "Owner").add(norad, owner)

    g.add_nodes("Object", "norad_id", objects)
    g.declare("Object", stub=bool)  # set on overlay stubs; declared so schema-first engines have the column
    for lid, l in launches.items():
        if l["site"]:
            sites.add(l["site"])
            g.rel_batch("FROM_SITE", "Launch", "LaunchSite").add(lid, l["site"])
    g.add_nodes("Launch", "id", [{"id": l["id"], "date": l["date"]} for l in launches.values()])
    g.add_nodes("LaunchSite", "code", [{"code": s} for s in sorted(sites)])
    g.add_nodes("Owner", "code", [{"code": o} for o in sorted(owners)])

    # FRAGMENT_OF
    frag = g.rel_batch("FRAGMENT_OF", "Object", "Object")
    unmatched_deb, ambiguous_deb, by_rule = 0, 0, {"name": 0, "rocket_body": 0}
    for o in objects:
        if o["type"] != "DEBRIS":
            continue
        m, lm = _DEB.match(o["name"]), _LAUNCH.match(o["intl_des"])
        if not (m and lm):
            unmatched_deb += 1
            continue
        lid, prefix = lm.group(1), m.group(1).strip()
        parent, rule = by_launch_name.get((lid, prefix)), "name"
        if parent is None:
            # "DELTA 1 DEB" comes from the stage "DELTA 1 R/B" of the same launch. Several stages
            # ("SL-6 R/B(1)", "SL-6 R/B(2)") make the parent ambiguous, so those stay unlinked.
            rb = [n for name, n in rocket_bodies[lid] if name == f"{prefix} R/B" or name.startswith(f"{prefix} R/B(")]
            if len(rb) == 1:
                parent, rule = rb[0], "rocket_body"
            elif len(rb) > 1:
                ambiguous_deb += 1
                continue
        if parent is None:
            unmatched_deb += 1
        elif parent != o["norad_id"]:
            frag.add(o["norad_id"], parent, rule=rule)
            by_rule[rule] += 1

    # IN_SERIES
    members: dict[str, list[int]] = defaultdict(list)
    for o in objects:
        if o["type"] == "PAYLOAD":
            m = _SERIES.match(o["name"])
            if m:
                members[m.group(1)].append(o["norad_id"])
    series = {s: ids for s, ids in members.items() if len(ids) >= min_series}
    g.add_nodes("Series", "name", [{"name": s, "members": len(ids)} for s, ids in sorted(series.items())])
    ser = g.rel_batch("IN_SERIES", "Object", "Series")
    for s, ids in series.items():
        for i in ids:
            ser.add(i, s)

    debris = sum(1 for o in objects if o["type"] == "DEBRIS")
    g.notes.update({
        "source": str(path),
        "rows_skipped_no_norad_id": skipped,
        "debris_total": debris,
        "debris_linked_to_parent": len(frag.rows),
        "debris_linked_by_rule": by_rule,
        "debris_ambiguous_parent": ambiguous_deb,
        "debris_unmatched_parent": unmatched_deb,
        "series": len(series),
        "series_min_members": min_series,
    })
    return g
