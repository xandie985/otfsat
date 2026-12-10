"""Space Shuttle Malfunction Procedures (NASA JSC-48027, Generic Rev F, 2004): bus-loss tables -> fault graph.

The EPS section ends with the "Bus Loss SSRs" (EPS SSR-10 .. SSR-148): 120 tables, one per bus at one location
("MNA DA1" = main bus A at distribution assembly 1), each over part of a page, one page or several. Each is a
four-column table:

    ACTIONS (or BUS ISOLATION) | EQUIP/FUNCTION LOST | CREW INDICATIONS | NOTES

The book's own explanatory notes (page 7-92) say these tables "list all orbiter equipment lost and resultant onboard
crew indications for each bus loss". So the graph's edges come from NASA's tables, not from us:

    (:Bus {name, ssr})-[:POWERS {text, panel, qualifier, note_refs}]->(:Equipment {key, name})
    (:Bus)-[:INDICATES {text, panel, category}]->(:Indication {key, text})
    (:Bus)-[:INDICATES_IF {text, condition, panel, category}]->(:Indication)   "If ...:", "During ...:", "When ...:"
    (:Bus)-[:FEEDS {text}]->(:Bus)      from "MNA pwr to ESS2CA"-style equipment items
    (:Indication)-[:OF_SIGNAL]->(:Signal {name})   the measurement, however each table words it (see signal())
    (:Bus)-[:SUPPLIES {text, basis}]->(:Bus)    stated: this loss takes that bus's power ("MNA FMC1 Bus pwr")

`key` is the item's text normalised (case, dashes, spacing), so the same indication on two tables is one node.
Conditional indications get their own relationship type rather than a flag: Relate reads a relationship property
at ~0.6 us per edge, and a type is free to filter on (docs/04-fdir-prototype.md).

The ACTIONS and NOTES columns aren't loaded yet. Every edge carries `source_page` (1-based PDF page) and
`page_label` (the book's own page number, e.g. "7-96"), so any edge can be checked against the PDF by hand.

Extraction is deterministic: word positions from pdfplumber, columns from the header words' x positions, and
these layout rules, read off the pages (docs/04-fdir-prototype.md):
- A new item starts at the column's base x. A line indented ~6 pt continues the previous item.
- After a line ending in ':', indented lines are separate items of that group ("Port RMS:" -> "Port RMS: DPY/STO tb - bp").
- In CREW INDICATIONS, a line that is only "(F7)", "(R13L)", ... names the cockpit panel of the indications that
  follow; "(COMM LOST)"-style lines name a category.
- In EQUIP/FUNCTION LOST, a panel line ("(R2)", "(MA73C)") heads a box of items; another parenthesised line
  ("(OV105 only)") qualifies the next item. A number left of the column is a note reference.
- A line whose shared prefix repeats the line above is printed indented with the prefix in invisible text
  ("Port Lat 7-12 Mtr 1" / "[Port] Dpy/Sto Mtr 1"); the text layer keeps the prefix, so items come out whole.
- The column's base x comes from the header position (all tables share one layout); some pages stack 2-3 tables.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..model import GraphData

TITLE_RE = re.compile(r"SSR\s*[–−-]\s*(\d+[a-z]?)\s*(\(Cont\))?\s*BUS LOSS:\s*(.+)$")
PANEL_RE = re.compile(r"^\(\s*[A-Z]{1,2}\s*\d{1,3}\s*[A-Z]?\d*[A-Z]?(\s*[:,]\s*[A-Z0-9]+)*\s*\)$")
_PNL = r"[A-Z]{1,3}\d{1,3}[A-Z]?\d*[A-Z]?"
EQUIP_PANEL_RE = re.compile(rf"^{_PNL}(\s*[,/]\s*{_PNL})*$")  # "R2", "MA73C", "F6A5, F8A5", "FPC1/AW18H"
CATEGORY_RE = re.compile(r"^\([A-Z][A-Z0-9 /&,.–−-]{3,}\)$")
FEEDS_RE = re.compile(r"^(?P<src>[A-Z0-9 ]+?) pwr to (?P<dst>.+?)(?: bus(?:es)?)?$", re.I)
BUS_NAME_RE = re.compile(r"^(AUX PL[ABC]|[A-Z]{3,}\d?[A-Z]{0,2}\d?)$")  # CNTLAB1, ESS2CA, CABPL3, AUX PLA
HEADER_RE = re.compile(r"\b(EQUIP/FUNCTION LOST|CREW INDICATIONS|BUS ISOLATION)\b|^(ACTIONS|NOTES)$")
PAGE_LABEL_RE = re.compile(r"(?:SSR\s*)?(\d{1,2}\s*[–−-]\s*\d{1,3})\s+MAL/ALL/GEN F")
DASHES = str.maketrans({"−": "–", "-": "–"})


def norm(text: str) -> str:
    """One spelling per string: a single dash character, single spaces."""
    return re.sub(r"\s+", " ", text.translate(DASHES)).strip()


def canon(text: str) -> str:
    """Identity of an equipment item or indication across pages: case-insensitive, no space after '/', and the
    source's recurring capital-I typo for the light abbreviation ("It – on" for "lt – on") folded in."""
    t = re.sub(r"\bIt(?= – )", "lt", norm(text))
    return re.sub(r"/\s+", "/", t).casefold()


@dataclass
class Line:
    top: float
    x0: float
    text: str
    x1: float = 0.0       # right edge of the line
    first_w: float = 0.0  # width of its first word: would that word have fitted on the line above?
    x_text: float = 0.0   # where the text starts, after a leading note number (= x0 when there is none)


@dataclass
class Item:
    text: str
    page: int
    panel: str | None = None
    category: str | None = None
    qualifier: str | None = None
    note_refs: list[str] = field(default_factory=list)

    @property
    def conditional(self) -> bool:
        """Shown only in some configurations ("If cooling by FES B only: ...", "During MAN PLBD OP/CL ...")."""
        return bool(re.match(r"^(If|During|When)\b", self.text))


LINE_GAP = 11.0      # rows are 8.7 pt apart; a bigger gap starts a new paragraph, never a continuation
CHILD_INDENT = 9.0   # wraps are indented ~5.8 pt, sub-items ~11.5 pt
RIGHT_EDGE = {False: 322.0, True: 436.0}  # measured right text limit of EQUIP (False) and CREW (True) columns
STATUS_START = re.compile(r"^(–|\(|lt\b|It\b|tb\b|tbs\b|ind\b|blank|pwr\b|on\b|off\b)")
SINGLE_HEADING = re.compile(r"^[A-Z0-9/&]{2,12}$")  # "HYD/APU", "ECLSS": a category heading in CREW INDICATIONS


SHORT_WORD = re.compile(r"^[A-Z]?[a-z]{2,7}$")  # "Condr": the end of "Sig Condr", even when it has its own note number


def is_wrap(prev: Line, ln: Line, crew: bool, in_group: bool = False) -> bool:
    """Is `ln` the wrapped end of `prev`'s item, rather than a new item indented under the same note?"""
    if ln.top - prev.top > LINE_GAP:
        return False
    if re.search(r"(/|–|,|&|\(|\b(and|or|via|to|for|of|with|from|by))$", prev.text):  # stops mid-phrase
        return True
    if re.fullmatch(r"(?i)possible|possibly", prev.text):  # "Possible" / indented "'S88 EVAP OUT T 1(2)'"
        return True
    if prev.text.count("(") > prev.text.count(")"):  # an unclosed bracket: "(ODM mtr 1 – mate" / "A, demate A)"
        return True
    if ln.text[:1].islower() or STATUS_START.match(ln.text) or re.match(r"^\d+,", ln.text):  # "lt – on", "1,2,3 Buses"
        return True
    if SHORT_WORD.match(ln.text) and not (crew and re.search(r" – \S+$", prev.text)):
        return True
    if crew and re.search(r" – \S+$", prev.text):  # "TK ISOL 3/4/5 tb – bp": the indication is complete
        return False
    if ln.x0 <= prev.x0 + 3:  # same indent
        if in_group:  # inside "Heading:", each line is an item (7-99: PPO2 Snsr A)
            return False
        return prev.x1 + 2.5 + ln.first_w > RIGHT_EDGE[crew]  # the next word didn't fit on the line above
    if ln.x0 - prev.x0 < CHILD_INDENT:  # the book's ~6 pt hanging indent marks a wrapped line (7-126: Snsr 1)
        return not in_group or ln.x0 > prev.x0 + 3
    return False  # indented 9 pt or more: a sub-item (7-97: MCIU -> Mid MRL Mtr 1)


def items_from_lines(lines: list[Line], page: int, crew: bool, base: float | None = None) -> tuple[list[Item], dict]:
    """Turn one column's lines (sorted top to bottom) into items, following the layout rules in the module doc."""
    stats = {"stray_note_refs": 0, "wraps": 0, "siblings": 0, "children": 0}
    if not lines:
        return [], stats
    note_lead = re.compile(r"^(\d{1,2})\s+(.*)$")
    # The column's base x, where an item starts. The tables share one layout, so the caller passes it, measured from
    # the column header. Without it: the most common start of lines that don't begin with a number.
    if base is None:
        starts = [round(ln.x0, 1) for ln in lines if not ln.text[:1].isdigit()]
        base = max(set(starts), key=starts.count) if starts else lines[0].x0
    items: list[Item] = []
    panel = category = qualifier = None
    group: str | None = None       # text of a heading ending in ':' whose indented lines are its items
    parent: str | None = None      # last base-level item: lines indented >= CHILD_INDENT are its sub-items
    prev: Line | None = None       # previous line kept (for the wrap test)
    prev_level = "base"
    for ln in lines:
        text, x, refs = norm(HEADER_RE.sub("", ln.text)), ln.x0, []  # a header repeated mid-page
        if not text or re.fullmatch(r"\(?\d{1,2}\)?", text) or re.fullmatch(r"\((Continued|Cont)\)", text):
            stats["stray_note_refs"] += bool(re.fullmatch(r"\(?\d{1,2}\)?", text or ""))  # "(2)" under an item
            continue
        m = note_lead.match(text)
        # "1 MNA pwr to ESS2CA": note 1, then the item where its text starts. A note number sits left of the
        # column's text; a number that starts a wrapped line ("16 sec") doesn't.
        if m and x < base - 2:
            refs, text, x = [m.group(1)], m.group(2), max(base, ln.x_text or base)
        cur = Line(ln.top, x, text, ln.x1, ln.first_w)
        if crew and PANEL_RE.match(text):  # each heading opens a new block: panel and category reset each other
            panel, category, prev = re.sub(r"\s+", "", text.strip("()")), None, None
            continue
        if crew and x <= base + 6 and (CATEGORY_RE.match(text) or (text.startswith("(") and text.endswith(")"))
                                       or (SINGLE_HEADING.match(text) and x <= base + 4 and text != "NONE"
                                           and not re.fullmatch(r"(?i)possible|possibly", text))):
            category, panel, prev = text.strip("()").strip(), None, None
            continue
        if not crew and text.startswith("(") and text.endswith(")") and x <= base + 1:
            # "(R2)" heads a box of equipment behind one panel; "(OV105 only)" qualifies the next item.
            for part in re.findall(r"\(([^)]*)\)", text):
                if EQUIP_PANEL_RE.match(part.strip()):
                    panel, group, parent, prev = re.sub(r"\s+", "", part), None, None, None
                else:
                    qualifier = part.strip()
            continue
        indent = x - base
        hedge = prev is not None and re.fullmatch(r"(?i)possible|possibly", prev.text) and cur.top - prev.top <= LINE_GAP
        if indent <= 1.5 and not hedge:  # "Possible" / "'S88 EVAP OUT T 1(2)'" at the same x is one item (7–261)
            level = "base"
        elif (prev is not None and (not refs or SHORT_WORD.match(text)) and x >= prev.x0 - 1.5
              and is_wrap(prev, cur, crew, in_group=group is not None)):
            level = "wrap"
        elif group:
            level = "group"
        elif indent >= CHILD_INDENT and parent:
            level = "child"
        else:
            level = "sibling"
        if level == "wrap" and items:
            items[-1].text = norm(items[-1].text + ("" if items[-1].text.endswith("/") else " ") + text)
            stats["wraps"] += 1
        elif level == "group":
            items.append(Item(f"{group}: {text}", page, panel, category, qualifier, refs))
        elif level == "child":
            items.append(Item(f"{parent}: {text}", page, panel, category, qualifier, refs))
            stats["children"] += 1
        else:
            items.append(Item(text, page, panel, category, qualifier, refs))
            if level == "base":
                group, parent = None, text.rstrip(":").strip()
            stats["siblings"] += level == "sibling"
        if level != "wrap":
            qualifier = None
        if items[-1].text.endswith(":") and level in ("base", "sibling", "wrap", "child"):  # "ROEU" > "AC1 ... to:" > items
            group = items[-1].text[:-1].strip()
        prev, prev_level = cur, level
    # A group heading with children is not itself an item.
    kept = [i for i in items if not (i.text.endswith(":") and any(j.text.startswith(i.text[:-1].strip() + ": ")
                                                                    for j in items))]
    return kept, stats


def _lines(words: Iterable[dict], lo: float, hi: float, top_min: float, top_max: float,
           edge_refs: bool = True) -> tuple[list[Line], int]:
    """Words of one column grouped into lines. Digits alone at the column's right edge are note references to the
    NOTES column: dropped and counted. Glyphs like Φ sit up to ~2 pt off the line's baseline, hence the 3 pt."""
    ws = [w for w in words if lo <= w["x0"] < hi and top_min < w["top"] < top_max]
    # Only EQUIP has note numbers at its right edge (in the gutter before CREW). CREW's note numbers sit at its
    # left, outside the column; a digit at CREW's right edge is content ("MANF ISOL 5").
    refs = [w for w in ws if edge_refs and w["text"].isdigit() and len(w["text"]) <= 2 and w["x0"] >= hi - 15]
    ws = sorted((w for w in ws if w not in refs), key=lambda w: (w["top"], w["x0"]))
    out: list[list[dict]] = []
    for w in ws:
        # Compare with the previous word, not the line's first: "↓" (10 pt), "∼0" and "Pallet Volts MNA" sit at tops
        # 98, 100 and 101.7 on one row (7–98). Rows are 8.7 pt apart, so chaining by < 3 pt can't join two rows.
        if out and abs(out[-1][-1]["top"] - w["top"]) < 3:
            out[-1].append(w)
        else:
            out.append([w])
    lines = []
    for g in out:
        g.sort(key=lambda w: w["x0"])
        lead = g[0]["text"].isdigit() and len(g[0]["text"]) <= 2 and len(g) > 1
        first = g[1] if lead else g[0]
        lines.append(Line(g[0]["top"], g[0]["x0"], " ".join(w["text"] for w in g), max(w["x1"] for w in g),
                          first["x1"] - first["x0"], first["x0"]))
    return lines, len(refs)


def extract_pages(pdf_path: str | Path) -> list[dict[str, Any]]:
    """Read every bus-loss table: its title, page label and the lines of each column. Most pages hold one table;
    some hold two or three stacked (SSR-49a/b/c on one page), so each title starts a band of its own."""
    import logging

    import pdfplumber

    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    tables: list[dict[str, Any]] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for i, p in enumerate(pdf.pages):
            try:
                tables.extend(_page_tables(p, i))
            finally:
                p.close()  # pdfplumber caches every page's objects: ~3 GB for this book without this
    return tables


def _page_tables(p: Any, i: int) -> list[dict[str, Any]]:
    """The bus-loss tables on one pdfplumber page (index i)."""
    tables: list[dict[str, Any]] = []
    words = p.extract_words(x_tolerance=1.5, use_text_flow=True, extra_attrs=["size"])
    heads = sorted((w for w in words if w["text"] in ("EQUIP/FUNCTION", "CREW", "NOTES")), key=lambda w: w["top"])
    if not any(w["text"] == "EQUIP/FUNCTION" for w in heads):
        return tables
    big = [w for w in words if w["size"] >= 11.5 and not w["text"].startswith("(cid:")]
    title_tops = sorted({round(w["top"]) for w in big if re.match(r"SSR\s*[–−-]", w["text"])})
    if not title_tops:
        return tables
    label = PAGE_LABEL_RE.search(norm(p.extract_text() or ""))
    foot = [w["top"] for w in words if w["text"] == "MAL/ALL/GEN" and w["top"] > 600]
    page_bottom = min(foot) - 2 if foot else p.height - 50
    for k, t in enumerate(title_tops):
        band_bottom = title_tops[k + 1] - 2 if k + 1 < len(title_tops) else page_bottom
        title = norm(" ".join(w["text"] for w in big if t - 1 <= w["top"] < t + 20))
        # "BUS LOSS: MNA MPC1" is followed, in a smaller font, by "(Includes MNA MMC1 & MNA MMC3)".
        sub = norm(" ".join(w["text"] for w in words if w["size"] < 11.5 and t + 1 <= w["top"] < t + 20))
        includes = sub[sub.index("(Includes") + 10:].split(")")[0] if "(Includes" in sub else None
        m = TITLE_RE.search(title)
        hdr = {w["text"]: w for w in heads if t < w["top"] < t + 50}
        if not m or "EQUIP/FUNCTION" not in hdr or "CREW" not in hdr:
            continue
        top_min = hdr["CREW"]["bottom"] + 1
        notes_cont = [w["top"] for j, w in enumerate(words[:-1]) if w["text"] == "NOTES"
                      and top_min < w["top"] < band_bottom and words[j + 1]["text"].startswith("(Cont")]
        top_max = min([band_bottom] + [x - 2 for x in notes_cont])
        # Note numbers sit left of the EQUIP text (x ~ 195.7 for a header at 215.8), hence 24 pt, not 20.
        eq0, cr0 = hdr["EQUIP/FUNCTION"]["x0"] - 24, hdr["CREW"]["x0"] - 17
        nt0 = hdr["NOTES"]["x0"] - 30 if "NOTES" in hdr else cr0 + 110
        eq, n_eq = _lines(words, eq0, cr0, top_min, top_max)
        cr, n_cr = _lines(words, cr0, nt0, top_min, top_max, edge_refs=False)
        tables.append({
            "page": i + 1, "page_label": label.group(1).replace(" ", "") if label else None,
            "ssr": m.group(1), "bus": norm(m.group(3).replace("Φ", "")), "title": title, "includes": includes,
            "equip": eq, "crew": cr, "edge_note_refs": n_eq + n_cr,
            # Item text starts 2.9 pt right of the column border: 5.8 pt left of the EQUIP header and
            # 12.2 pt left of the CREW header (210.0 vs 215.8 and 332.9 vs 345.1 on every regular page).
            "equip_base": round(hdr["EQUIP/FUNCTION"]["x0"] - 5.8, 1),
            "crew_base": round(hdr["CREW"]["x0"] - 12.2, 1),
            "cut_words": sum(1 for w in words if nt0 - 8 <= w["x0"] < nt0 and top_min < w["top"] < top_max
                             and not w["text"].isdigit()),
        })
    return tables


ALL_SUB_RE = re.compile(r"\ball (\S+) sub[–−-]buses\b", re.I)
SUPPLY_ITEM_RE = re.compile(r"\bbus pwr\b", re.I)
SUPPLY_LIST_RE = re.compile(r"^(MN[ABC]|AC[123])\s+(?:[A-Z]{3}\s?\d,?\s*)+$")  # "MNB MMC1,MMC2,MMC3," (wrap cut)
_SUPPLY_TOKEN_RE = re.compile(r"\b(MN[ABC]|AC[123])\b|\b([A-Z]{3}) ?(\d)\b|,\s*(\d)\b")


def supply_targets(text: str, src: str, bare_systems: bool = False) -> list[str]:
    """Bus names an item or title clause states: "MNA MMC1 and MNA MMC3 Bus pwr" -> [MNA MMC1, MNA MMC3];
    "MNB MMC1,2,3,4 Bus pwr" -> MMC1..MMC4; "AC3 FMC3 Bus pwr: AMC3 Bus pwr" -> AC3 FMC3, AC3 AMC3. A unit without a
    system prefix takes the last one named, else the source bus's ("AMC1 Bus pwr" under the MNA DA1 table).
    bare_systems: a system named alone is the whole bus ("(Includes MNA FLC1, MNA FMC1, AC1)" -> AC1). Titles only:
    in an item, "AC2 payload 3Φ Bus pwr" names no bus."""
    prefix, unit, out, pending = src.split()[0], None, [], None
    text = re.sub(r"\b([A-Z]{3}) (\d)\b", r"\1\2", text)  # "MNA FMC 1" -> "MNA FMC1"
    for sys_, u, n, more in _SUPPLY_TOKEN_RE.findall(text):
        if sys_:
            if pending and bare_systems:
                out.append(pending)
            prefix, pending = sys_, sys_
        elif u:
            unit, pending = u, None
            out.append(f"{prefix} {u}{n}")
        elif more and unit:
            out.append(f"{prefix} {unit}{more}")
    if pending and bare_systems:
        out.append(pending)
    return list(dict.fromkeys(out))


_CONDITION_RE = re.compile(r"^(If|When|During|After)\b[^:]*:\s*|^Possible\s+", re.I)
_QUOTES_RE = re.compile(r"[‘’'\"“”]")


def signal(text: str) -> str:
    """The measurement an indication is about: no condition prefix, no quotes, nothing after ' – ' (the reading),
    no trailing 'ind'/'tb'/'lt'; upper case. "If IMU Fan A ON: 'S66 IMU FAN DP'" -> "S66 IMU FAN DP"."""
    s = _QUOTES_RE.sub("", _CONDITION_RE.sub("", text))
    s = re.split(r"\s+[–−-]\s+", s, maxsplit=1)[0].strip()
    s = re.sub(r"\s*[<>≤≥]\s*[\d.]+\s*\w*$", "", s)  # "AC2 ΦB AC volts < 90": the threshold is a reading too
    s = re.sub(r"\s+(ind|tb|lt)$", "", s, flags=re.I)
    s = re.sub(r"\bCABIN\b", "CAB", s, flags=re.I)  # "CABIN dP/dT ind" (MNB O15) = "CAB dP/dT ind" (MNB DA2)
    s = re.sub(r"\s*,\s*", ",", s)  # "LDG GEAR L, NOSE" and "LDG GEAR L,NOSE" are one signal
    return re.sub(r"\s+", " ", s).strip().upper() or text.upper()


def build(pages: list[dict[str, Any]]) -> GraphData:
    """Bus-loss pages -> GraphData. Pure (no PDF access), so tests can feed it synthetic pages."""
    g = GraphData()
    buses: dict[str, dict[str, Any]] = {}
    equipment: dict[str, str] = {}    # canonical key -> text as first printed
    indications: dict[str, str] = {}
    indicates_if = g.rel_batch("INDICATES_IF", "Bus", "Indication")
    powers, indicates, feeds = g.rel_batch("POWERS", "Bus", "Equipment"), g.rel_batch("INDICATES", "Bus", "Indication"), \
        g.rel_batch("FEEDS", "Bus", "Bus")
    seen: set[tuple] = set()
    supply_items: list[tuple] = []  # (bus, text, page, page_label, basis), resolved once every bus name is known
    stats = {"pages": len({pg["page"] for pg in pages}), "stray_note_refs": 0, "duplicate_edges": 0, "words_near_notes_column": 0,
             "tables": len(pages)}
    for pg in pages:
        bus = pg["bus"]
        b = buses.setdefault(bus, {"name": bus})
        if not b.get("has_ssr"):  # it may already exist as the target of a FEEDS edge
            b.update(ssr=pg["ssr"], has_ssr=True, first_page=pg["page"])
        b["pages"] = b.get("pages", 0) + 1
        stats["words_near_notes_column"] += pg.get("cut_words", 0)
        if pg.get("includes"):
            supply_items.append((bus, pg["includes"], pg["page"], pg["page_label"], "title"))
        stats["stray_note_refs"] += pg.get("edge_note_refs", 0)
        eq_items, s1 = items_from_lines(pg["equip"], pg["page"], crew=False, base=pg.get("equip_base"))
        cr_items, s2 = items_from_lines(pg["crew"], pg["page"], crew=True, base=pg.get("crew_base"))
        for k in ("stray_note_refs", "wraps", "siblings", "children"):
            stats[k] = stats.get(k, 0) + s1[k] + s2[k]
        for it in eq_items:
            m = FEEDS_RE.match(it.text)
            targets = _expand(m.group("dst")) if m and m.group("src").replace(" ", "") in bus.replace(" ", "") else []
            if targets and all(BUS_NAME_RE.match(t) for t in targets):  # otherwise it's ordinary lost equipment
                for dst in targets:
                    key = ("FEEDS", bus, dst)
                    if key in seen:
                        stats["duplicate_edges"] += 1
                        continue
                    seen.add(key)
                    buses.setdefault(dst, {"name": dst, "has_ssr": False})
                    feeds.add(bus, dst, source_page=pg["page"], page_label=pg["page_label"], text=it.text)
                continue
            if SUPPLY_ITEM_RE.search(it.text) or SUPPLY_LIST_RE.match(it.text):
                supply_items.append((bus, it.text, pg["page"], pg["page_label"], "bus pwr item"))
            key = ("POWERS", bus, canon(it.text))
            if key in seen:
                stats["duplicate_edges"] += 1
                continue
            seen.add(key)
            equipment.setdefault(canon(it.text), it.text)
            powers.add(bus, canon(it.text), text=it.text, source_page=pg["page"], page_label=pg["page_label"], panel=it.panel, qualifier=it.qualifier,
                       note_refs=",".join(it.note_refs) or None)
        for it in cr_items:
            if it.text.upper() == "NONE":  # the table says no crew indication
                stats["none_indications"] = stats.get("none_indications", 0) + 1
                continue
            rel = "INDICATES_IF" if it.conditional else "INDICATES"
            key = (rel, bus, canon(it.text))
            if key in seen:
                stats["duplicate_edges"] += 1
                continue
            seen.add(key)
            indications.setdefault(canon(it.text), it.text)
            props = dict(text=it.text, source_page=pg["page"], page_label=pg["page_label"], panel=it.panel,
                         category=it.category)
            if it.conditional:
                indicates_if.add(bus, canon(it.text), condition=it.text.split(":")[0].strip(), **props)
            else:
                indicates.add(bus, canon(it.text), **props)
    # SUPPLIES: the book states that a bus loss takes another bus's power with it ("MNA FMC1 Bus pwr" on the MNA DA1
    # table, "(Includes MNA MMC1 & MNA MMC3)" in the MNA MPC1 title). Only stated links; none inferred from overlaps.
    supplies = g.rel_batch("SUPPLIES", "Bus", "Bus")
    known = {n for n, b in buses.items() if b.get("has_ssr")}
    stats["supplies_unresolved"] = 0
    for src, text, page, label, basis in supply_items:
        if basis == "title" and (m := ALL_SUB_RE.search(text)):  # "(Includes all MNB sub–buses and AC2)"
            found = sorted(t for t in known if t.startswith(m.group(1) + " ") and t != src)
            found += [t for t in supply_targets(ALL_SUB_RE.sub("", text), src, True) if t in known and t != src]
            basis = "title: all sub-buses"
        else:
            found = [t for t in supply_targets(text, src, bare_systems=basis == "title") if t in known and t != src]
        if not found:
            stats["supplies_unresolved"] += 1
        for dst in found:
            if ("SUPPLIES", src, dst) in seen:
                continue
            seen.add(("SUPPLIES", src, dst))
            supplies.add(src, dst, text=text, basis=basis, source_page=page, page_label=label)
    # A bus named only as a FEEDS target may also have its own SSR under a longer name ("ESS2CA" vs "ESS2CA FP&LC2").
    g.add_nodes("Bus", "name", list(buses.values()))
    g.add_nodes("Equipment", "key", [{"key": k, "name": v} for k, v in sorted(equipment.items())])
    g.add_nodes("Indication", "key", [{"key": k, "text": v} for k, v in sorted(indications.items())])
    # The book writes one measurement differently on different tables ("HYD QTY 2 ind – 0%" / "HYD QTY 2 – 0%",
    # "If IMU Fan A ON: 'S66 IMU FAN DP'"). A Signal node joins them, so a typed alarm matches every table's wording.
    of_signal, signals = g.rel_batch("OF_SIGNAL", "Indication", "Signal"), set()
    for k, v in indications.items():
        signals.add(sg := signal(v))
        of_signal.add(k, sg)
    g.add_nodes("Signal", "name", [{"name": sg} for sg in sorted(signals)])
    stats["signals"] = len(signals)
    g.declare("Bus", ssr=str, has_ssr=bool, first_page=int, pages=int)
    stats["buses_with_ssr"] = sum(1 for b in buses.values() if b["has_ssr"])
    stats["feeds_targets_without_ssr"] = sum(1 for b in buses.values() if not b["has_ssr"])
    # Operators type alarms tersely and inconsistently ("fc2 cool pump"); full-text indexes map words to nodes.
    g.fulltext = {"signal_fts": ("Signal", ["name"]), "indication_fts": ("Indication", ["text"]),
                  "equipment_fts": ("Equipment", ["name"])}
    g.notes = stats
    return g


def _expand(dst: str) -> list[str]:
    """"CNTLAB1,2,3" -> CNTLAB1, CNTLAB2, CNTLAB3; "CABPL 1,2,3" -> CABPL1..3; "ESS2CA and ESS3AB" -> both."""
    out = []
    for part in re.split(r"\s*(?:,\s*(?=[A-Z])|\band\b)\s*", dst.strip()):
        m = re.fullmatch(r"([A-Z&]+?)\s?(\d+(?:\s*,\s*\d+)+)", part.strip())
        out += [f"{m.group(1)}{n.strip()}" for n in m.group(2).split(",")] if m else [part.strip()]
    return [o for o in out if o]


def load(pdf_path: str | Path) -> GraphData:
    return build(extract_pages(pdf_path))


def _alnum(text: str) -> str:
    """Letters and digits only: the two parsers order symbols (∼0 ↓) and spaces differently."""
    return re.sub(r"[^0-9A-Za-z]", "", text)


def cross_check(pdf_path: str | Path, g: GraphData) -> dict[str, Any]:
    """Check every edge's text against a second, independent PDF parser (pypdf): with whitespace removed, the item
    must occur in pypdf's text of the page the edge cites. Catches column mix-ups, lost words and joined items."""
    import logging

    from pypdf import PdfReader

    logging.getLogger("pypdf").setLevel(logging.ERROR)
    reader = PdfReader(str(pdf_path))
    cache: dict[int, str] = {}

    def page_text(n: int) -> str:
        if n not in cache:
            cache[n] = _alnum(reader.pages[n - 1].extract_text() or "")
        return cache[n]

    out: dict[str, Any] = {}
    for b in g.rels:
        ok, bad = 0, []
        for r in b.rows:
            text = r["props"].get("text", r["dst"])
            # Group children carry their heading ("Port RMS: DPY/STO tb - bp"); check each part separately.
            parts = [_alnum(p) for p in re.split(r":\s", text) if _alnum(p)]
            if all(p in page_text(r["props"]["source_page"]) for p in parts):
                ok += 1
            else:
                bad.append((r["props"]["source_page"], r["props"].get("page_label"), r["src"], text))
        out[b.type] = {"checked": len(b.rows), "found": ok, "share": round(ok / len(b.rows), 4) if b.rows else None,
                       "not_found": bad}
    return out
