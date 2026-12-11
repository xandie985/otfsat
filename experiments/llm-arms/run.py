"""Run one (model, arm) over questions.jsonl and append one JSONL row per call to results/.

    python experiments/llm-arms/run.py --model deepseek --arm E
    python experiments/llm-arms/run.py --model lfm3 --arm A --ids q01,q06
    python experiments/llm-arms/run.py --model lfm3 --arm E --tag pilot --no-think

Resumable: questions already in the output file are skipped. API keys come from the environment (.env, never
logged). The master store is opened read-only, and every query passes Relate's classify() before it runs.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from otfsat import demo  # noqa: E402
from otfsat.copilot import Copilot  # noqa: E402
import intent  # noqa: E402

LOCAL = "http://localhost:9931/v1"
PPLX = "https://api.perplexity.ai/orchestrator/v1"
MODELS = {
    "lfm3": {"base": LOCAL, "model": "LiquidAI/LFM3-1.7B-GGUF:Q4_K_M", "local": True, "ctx": 8192},
    "minicpm5": {"base": LOCAL, "model": "openbmb/MiniCPM5-1B-GGUF:Q4_K_M", "local": True, "ctx": 8192},
    "qwen27b": {"base": LOCAL, "model": "unsloth/Qwen3.8-27B-GGUF:Q4_K_XL", "local": True, "ctx": 8192},
    "deepseek": {"base": PPLX, "model": "perplexity/deepseek-v4.1-flash", "local": False, "key": "PERPLEXITY_API_KEY"},
    "glm": {"base": PPLX, "model": "perplexity/glm-5.3-flash", "local": False, "key": "PERPLEXITY_API_KEY"},
}
API_MAX_TOKENS = 8000
# Local 1-2B reasoning models ramble past the 8k context when left to think (pilot: LFM3 used ~7,600 tokens on every
# question, with thinking on or off, and never answered). So local models answer directly: the request ends with the
# start of the reply, and generation stops at its end. Same for every arm and for repair calls.
PREFILL = {"A": "ANSWER: [", "E": "```cypher\n"}
STOP = {"A": ["\n"], "E": ["```"]}
LOCAL_MAX_TOKENS = 1024

SCHEMA = """Graph schema (Relate, Neo4j-compatible Cypher). Built from NASA's Space Shuttle Malfunction Procedures
(JSC-48027 Rev F), section 7 bus-loss tables. One Bus node per bus-loss table or bus.
(:Bus {name, ssr, has_ssr})   name like 'MNA DA1', 'AC1', 'AC1 A', 'CNTLAB1'; ssr = the table's SSR number (string);
                              has_ssr = true if the bus has its own bus-loss table
  -[:POWERS {text, page_label, source_page}]->(:Equipment {key, name})    equipment lost with this bus
  -[:INDICATES {text, page_label, source_page}]->(:Indication {key, text}) unconditional crew indication
  -[:INDICATES_IF {condition, text, page_label}]->(:Indication)           indication only if the condition holds
  -[:FEEDS {text, page_label}]->(:Bus)          this bus is one of the target bus's supplies
  -[:SUPPLIES {basis, text, page_label}]->(:Bus) losing this bus takes the target bus down (stated in the book)
(:Indication)-[:OF_SIGNAL]->(:Signal {name})    the measurement an indication is about; names are upper case,
                                                e.g. 'HYD QTY 2', 'C/W H2O LOOP'
page_label is the book's page, e.g. '7–249' (with an en dash). Supported: SHORTEST 1 (a)-[:R]->+(b), [:R*1..4]."""

TASK = {
    "A": "Answer from your own knowledge.",
    "E": "Write ONE read-only Cypher query (MATCH ... RETURN) against the graph below that returns the answer. "
         "Return only what is asked, as the first column. Reply with the query alone inside a ```cypher code block.",
}
FORMAT = {
    "A": "End your reply with one line of the form\nANSWER: <JSON list of the answer values>\n"
         "e.g. ANSWER: [\"MNA DA1\", \"AC1\"] or ANSWER: [12]. Use the procedures' own names.",
    "E": "",
}


def prompt(arm: str, q: dict) -> str:
    parts = ["You are helping a Space Shuttle flight controller with the Malfunction Procedures (JSC-48027) "
             "electrical bus-loss tables.", TASK[arm]]
    if arm == "E":
        parts.append(SCHEMA)
    parts.append(f"Question: {q['question']}")
    if FORMAT[arm]:
        parts.append(FORMAT[arm])
    return "\n\n".join(parts)


# ---------- scoring ----------
def norm(v) -> str:
    s = unicodedata.normalize("NFKC", str(v)).lower()
    s = s.replace("φ", "ph").replace("∆", "d").replace("δ", "d")
    s = re.sub(r"[–—−‐]", "-", s)
    s = re.sub(r"[\"'‘’“”`]", "", s)
    s = re.sub(r"\s+", " ", s).strip(" .;:")
    return s


def num(v):
    try:
        f = float(str(v).strip())
        return int(f) if f.is_integer() else f
    except ValueError:
        return None


def same(a, b) -> bool:
    na, nb = num(a), num(b)
    if na is not None and nb is not None:
        return na == nb
    return norm(a) == norm(b)


def compare(got: list, q: dict) -> tuple[bool, float, float]:
    """(exact match, precision, recall). Ordered questions must match in order."""
    gold = q["gold"]
    if q.get("ordered"):
        ok = len(got) == len(gold) and all(same(a, b) for a, b in zip(got, gold))
        return ok, float(ok), float(ok)
    hit_g = sum(any(same(g, x) for x in got) for g in gold)
    hit_x = sum(any(same(x, g) for g in gold) for x in got)
    prec = hit_x / len(got) if got else 0.0
    rec = hit_g / len(gold)
    return (hit_g == len(gold) and hit_x == len(got)), prec, rec


def flatten(rows: list[dict]) -> list:
    """First column of the rows; a single row holding a list (e.g. [n IN nodes(p) | n.name]) is unpacked."""
    if not rows:
        return []
    col = [next(iter(r.values())) for r in rows]
    if len(col) == 1 and isinstance(col[0], list):
        return col[0]
    return col


def extract_cypher(text: str) -> str:
    if text.lstrip().startswith("```") and text.count("```") == 1:  # prefilled reply cut at the closing fence
        return re.sub(r"^\s*```(?:cypher)?\s*", "", text).strip()
    m = re.findall(r"```(?:cypher|sql)?\s*\n?(.*?)```", text, re.S | re.I)
    if m:
        return m[-1].strip()
    m = re.search(r"((?:MATCH|WITH|UNWIND|OPTIONAL MATCH)\b.*)", text, re.S | re.I)
    return m.group(1).strip() if m else ""


def extract_answer(text: str):
    m = re.findall(r"ANSWER:\s*(\[.*?\])\s*$", text, re.S | re.M)
    if not m:
        return None
    try:
        v = json.loads(m[-1])
        return v if isinstance(v, list) else [v]
    except json.JSONDecodeError:  # unquoted list, e.g. [MNA DA1, AC1]: split on commas
        items = [x.strip().strip("\"'").strip() for x in m[-1][1:-1].split(",")]
        return [x for x in items if x]


# ---------- model call ----------
def call(cfg: dict, text: str, think: bool, arm: str = "E", schema: dict | None = None,
         temperature: float = 0.0, seed: int | None = None) -> dict:
    msgs = [{"role": "user", "content": text}]
    if cfg["local"] and arm in PREFILL:
        msgs.append({"role": "assistant", "content": PREFILL[arm]})
    body = {"model": cfg["model"], "messages": msgs, "temperature": temperature}
    if seed is not None:
        body["seed"] = seed
    headers = {}
    if cfg["local"]:
        est = len(text) // 3 + 64  # conservative prompt-token estimate; the true count is logged
        body |= {"max_tokens": min(LOCAL_MAX_TOKENS, cfg["ctx"] - est), "cache_prompt": False,
                 "chat_template_kwargs": {"enable_thinking": think}}
        if arm in STOP:
            body["stop"] = STOP[arm]
        if arm in ("T", "T2", "T3"):
            schema = schema or (intent.SCHEMA if arm == "T" else intent.SCHEMA2)
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "form", "schema": schema}}
            body["max_tokens"] = 256
    else:
        body["max_tokens"] = API_MAX_TOKENS
        headers["Authorization"] = f"Bearer {os.environ[cfg['key']]}"
    for attempt in range(6):
        t = time.time()
        try:
            r = httpx.post(cfg["base"] + "/chat/completions", json=body, headers=headers, timeout=900)
        except httpx.HTTPError as e:
            err = f"{type(e).__name__}: {e}"
            time.sleep(5 * (attempt + 1))
            continue
        wall = time.time() - t
        if r.status_code in (429, 500, 502, 503):
            err = f"HTTP {r.status_code}"
            time.sleep(min(60, 5 * 2 ** attempt))
            continue
        if r.status_code != 200:
            return {"error": f"HTTP {r.status_code}: {r.text[:300]}", "wall_s": wall, "max_tokens": body["max_tokens"]}
        j = r.json()
        c = j["choices"][0]
        msg = c.get("message") or {}
        u = j.get("usage") or {}
        tm = j.get("timings") or {}
        content = msg.get("content") or ""
        if cfg["local"] and arm in PREFILL and not content.startswith(PREFILL[arm]):
            content = PREFILL[arm] + content  # some servers return only the continuation
        if cfg["local"] and arm == "A" and not content.rstrip().endswith("]"):
            content = content.rstrip()
        return {"content": content, "reasoning_chars": len(msg.get("reasoning_content") or ""),
                "finish": c.get("finish_reason"), "prompt_tokens": u.get("prompt_tokens"),
                "completion_tokens": u.get("completion_tokens"),
                "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                "tok_per_s": tm.get("predicted_per_second"), "wall_s": round(wall, 2), "attempts": attempt + 1,
                "max_tokens": body["max_tokens"]}
    return {"error": f"gave up after retries: {err}", "max_tokens": body["max_tokens"]}


# ---------- one question ----------
_tls = threading.local()
GRAPH = str(demo.MASTER)
GROUND = True  # arm M: run each view first, drop empty ones, show previews (--no-ground switches it off)  # --graph overrides (arm M on other Relate stores)


def store() -> Copilot:
    """One read-only connection per thread: Relate connections are thread-affine."""
    if not hasattr(_tls, "db"):
        _tls.db = Copilot(GRAPH)
    return _tls.db


def execute(cy: str, q: dict, params: dict | None = None) -> dict:
    """Gate with classify(), run read-only, score the first column against the gold."""
    db = store()
    try:
        chk = db.check(cy, **(params or {}))
    except Exception as e:  # syntax errors surface here, before anything runs
        return {"bucket": "query_error", "error": str(e)[:300]}
    if not chk["allowed"]:
        return {"bucket": "refused", "query_type": chk["query_type"]}
    t = time.time()
    try:
        rows = db.q(cy, **(params or {}))
    except Exception as e:
        return {"bucket": "query_error", "error": str(e)[:300], "query_type": chk["query_type"]}
    ok, prec, rec = compare(flatten(rows), q)
    return {"query_type": chk["query_type"], "query_ms": round(1000 * (time.time() - t), 2), "rows": rows[:20],
            "n_rows": sum(next(iter(r.values()), None) not in (None, []) for r in rows),
            "bucket": "correct" if ok else "wrong", "precision": round(prec, 3), "recall": round(rec, 3)}


def lens():
    """One RelateLens per thread (its runner is a child process with a read-only connection)."""
    if not hasattr(_tls, "lens"):
        from relatelens import RelateLens
        _tls.lens = RelateLens(demo.MASTER, llm=None, max_repairs=2)
    return _tls.lens


def lens_issues(cy: str) -> list[str]:
    """RelateLens's checks, in the order its ask() loop applies them: static + EXPLAIN before running; execution
    failure; then the result-aware post-checks."""
    from relatelens import checks
    L = lens()
    if not cy:
        return ["No Cypher query was returned. Write one read-only query inside a ```cypher code block."]
    issues = L.check(cy)
    if issues:
        return issues
    res = L.runner.run(cy)
    if not res["ok"]:
        return [f"Execution failed: {res['error']}"]
    return checks.name_grouping_issues(cy, res["rows"], L.ctx) + checks.direction_issues(cy, res["rows"], L.ctx,
                                                                                         L.runner.run)


def run_el(cfg: dict, q: dict, think: bool, start: dict) -> dict:
    """Arm E+L: start from arm E's query for this model and question, then RelateLens check + repair (max 2)."""
    from relatelens.pipeline import REPAIR
    base = prompt("E", q)
    cy = start.get("query") or ""
    attempts, calls, extra_tokens, extra_s = [], 0, 0, 0.0
    t0 = time.time()
    for rnd in range(3):
        issues = lens_issues(cy)
        attempts.append({"query": cy, "issues": issues})
        if not issues or rnd == 2:
            break
        res = call(cfg, REPAIR.format(base=base, query=cy or "(none)", issues="\n".join(f"- {i}" for i in issues)),
                   think, "E")
        calls += 1
        extra_tokens += res.get("completion_tokens") or 0
        extra_s += res.get("wall_s") or 0
        if "error" in res or res.get("finish") == "length":
            attempts.append({"query": cy, "issues": [res.get("error") or "length_cutoff"]})
            break
        cy = extract_cypher(res["content"])
    row = {"id": q["id"], "type": q["type"], "arm": "EL", "model": cfg["model"], "think": think,
           "start_bucket": start.get("bucket"), "start_query": start.get("query"), "attempts": attempts,
           "repair_calls": calls, "repair_completion_tokens": extra_tokens, "repair_wall_s": round(extra_s, 2),
           "lens_s": round(time.time() - t0 - extra_s, 2), "query": cy, "changed": cy != (start.get("query") or ""),
           "unresolved": attempts[-1]["issues"], "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if not cy:
        row["bucket"] = "format_fail"
        return row
    row |= execute(cy, q)
    return row


def linker() -> intent.Linker:
    if not hasattr(_tls, "linker"):
        _tls.linker = intent.Linker(store())
    return _tls.linker


def run_t(cfg: dict, q: dict, think: bool, link: bool) -> dict:
    """Arm T: the model fills the typed form; names are linked and the Cypher is composed by code."""
    L = linker()
    hints = ", ".join(L.mentions(q["question"])) if link else ""
    res = call(cfg, intent.prompt(q["question"], hints), think, "T")
    row = {"id": q["id"], "type": q["type"], "arm": "T", "model": cfg["model"], "think": think, "hints": hints, **res,
           "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if "error" in res:
        return row | {"bucket": "api_error"}
    if res["finish"] == "length":
        return row | {"bucket": "length_cutoff"}
    txt = res["content"].strip()
    m = re.search(r"\{.*\}", txt, re.S)
    try:
        form = json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        form = None
    row["form"] = form
    if not isinstance(form, dict):
        return row | {"bucket": "format_fail"}
    cy, params = intent.compose(form, L)
    row |= {"query": cy, "params": params}
    if not cy or any(v is None for v in params.values()):
        return row | {"bucket": "form_unusable"}
    return row | execute(cy, q, params)


def run_t2(cfg: dict, q: dict, think: bool, examples: bool) -> dict:
    """Arm T2: the model only picks a named operation; code finds the entities and writes the Cypher."""
    res = call(cfg, intent.prompt2(q["question"], examples), think, "T2")
    row = {"id": q["id"], "type": q["type"], "arm": "T2", "model": cfg["model"], "think": think,
           "examples": examples, **res, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if "error" in res:
        return row | {"bucket": "api_error"}
    if res["finish"] == "length":
        return row | {"bucket": "length_cutoff"}
    m = re.search(r"\{.*\}", res["content"], re.S)
    try:
        op = json.loads(m.group(0)).get("op") if m else None
    except (json.JSONDecodeError, AttributeError):
        op = None
    row["op"] = op
    if op not in intent.OPS2:
        return row | {"bucket": "format_fail"}
    cy, params, found = intent.compose2(op, q["question"], linker())
    row |= {"query": cy, "params": params, "entities": found}
    if not cy or any(v is None for v in params.values()):
        return row | {"bucket": "form_unusable"}
    return row | execute(cy, q, params)


def run_t3(cfg: dict, q: dict, think: bool, examples: bool, samples: int = 1) -> dict:
    """Arm T3: as T2, with the menu narrowed to the operations that fit the names found in the question."""
    L = linker()
    found = intent.mentions_ordered(q["question"], L)
    menu = intent.menu3(found)
    text = intent.prompt3(q["question"], menu, examples)
    res = call(cfg, text, think, "T3", intent.schema3(menu))
    votes = []
    if samples > 1 and "error" not in res:
        votes = [res.get("content", "")]
        for i in range(samples - 1):
            r2 = call(cfg, text, think, "T3", intent.schema3(menu), temperature=0.8, seed=1000 + i)
            votes.append(r2.get("content", ""))
            res["wall_s"] = round((res.get("wall_s") or 0) + (r2.get("wall_s") or 0), 2)
        ops = []
        for v in votes:
            mm = re.search(r"\{.*\}", v, re.S)
            try:
                ops.append(json.loads(mm.group(0)).get("op") if mm else None)
            except (json.JSONDecodeError, AttributeError):
                ops.append(None)
        good = [o for o in ops if o in menu]
        if good:  # majority; ties go to the earliest (the temperature-0 pick comes first)
            best = max(good, key=lambda o: (good.count(o), -good.index(o)))
            res["content"] = json.dumps({"op": best})
        votes = ops
    row = {"id": q["id"], "type": q["type"], "arm": "T3", "votes": votes, "model": cfg["model"], "think": think,
           "examples": examples, "menu": menu, "entities": found, **res, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if "error" in res:
        return row | {"bucket": "api_error"}
    if res["finish"] == "length":
        return row | {"bucket": "length_cutoff"}
    m = re.search(r"\{.*\}", res["content"], re.S)
    try:
        op = json.loads(m.group(0)).get("op") if m else None
    except (json.JSONDecodeError, AttributeError):
        op = None
    if op is None:  # API models without the JSON constraint: the first menu item named in the reply
        hits = sorted((res["content"].find(k), k) for k in menu if k in res["content"])
        op = hits[0][1] if hits else None
    row["op"] = op
    if op not in menu:
        return row | {"bucket": "format_fail"}
    cy, params, _ = intent.compose3(op, q["question"], L)
    row |= {"query": cy, "params": params}
    if not cy or any(v is None for v in params.values()):
        return row | {"bucket": "form_unusable"}
    return row | execute(cy, q, params)


def run_one(cfg: dict, arm: str, q: dict, think: bool) -> dict:
    text = prompt(arm, q)
    res = call(cfg, text, think, arm)
    row = {"id": q["id"], "type": q["type"], "arm": arm, "model": cfg["model"], "think": think, **res,
           "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if "error" in res:
        row["bucket"] = "api_error"
        return row
    if res["finish"] == "length":
        row["bucket"] = "length_cutoff"
        return row
    out = res["content"]
    if arm == "A":
        got = extract_answer(out)
        row["answer"] = got
        if got is None:
            row["bucket"] = "format_fail"
            return row
    else:
        cy = extract_cypher(out)
        row["query"] = cy
        if not cy:
            row["bucket"] = "format_fail"
            return row
        row |= execute(cy, q)
        return row
    ok, prec, rec = compare(got, q)
    row |= {"bucket": "correct" if ok else "wrong", "precision": round(prec, 3), "recall": round(rec, 3),
            "cites_page": any(p in out for p in q["pages"]) if arm == "A" else None}
    return row


def menu() -> "Menu":
    if not hasattr(_tls, "menu"):
        from relatelens import GraphContext
        from relatelens.menu import Menu
        _tls.menu = Menu(GraphContext.from_db(GRAPH))
    return _tls.menu


def pick(cfg: dict, text: str, options: list[str], think: bool) -> tuple[str | None, dict]:
    """One constrained choice. Local: JSON schema enum. API: the longest option named in the reply."""
    schema = {"type": "object", "properties": {"pick": {"type": "string", "enum": options}}, "required": ["pick"]}
    res = call(cfg, text + '\n\nReply as JSON: {"pick": "<option>"}', think, "T3", schema)
    if "error" in res or res.get("finish") == "length":
        return None, res
    c = res["content"]
    m = re.search(r"\{.*\}", c, re.S)
    try:
        got = json.loads(m.group(0)).get("pick") if m else None
    except (json.JSONDecodeError, AttributeError):
        got = None
    if got not in options:
        named = [o for o in options if o in c]
        got = max(named, key=len) if named else None
    return got, res


def run_m(cfg: dict, q: dict, think: bool, tries: int = 2) -> dict:
    """Arm M: menus generated from the schema by RelateLens (relatelens.menu); the model picks a view, then a form.
    Code writes the Cypher. An empty result rejects the view and the model picks again (up to `tries` views)."""
    from relatelens import link
    M = menu()
    ents = link(q["question"], M.ctx).entities
    views = M.views(ents)
    if GROUND:
        views = M.ground(store().db, views, ents)
    row = {"id": q["id"], "type": q["type"], "arm": "M", "model": cfg["model"], "think": think, "entities": ents,
           "n_views": len(views), "picks": [], "calls": 0, "wall_s": 0.0, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    last = None
    for _ in range(tries):
        if not views:
            break
        by_text = {v.text: v for v in views}
        got, res = pick(cfg, M.view_prompt(q["question"], views, ents), list(by_text) + ["none of these"], think)
        row["calls"] += 1
        row["wall_s"] = round(row["wall_s"] + (res.get("wall_s") or 0), 2)
        if got is None:
            return row | {"bucket": "api_error" if "error" in res else "format_fail", "raw": res.get("content", "")[:200]}
        if got == "none of these":
            return row | {"bucket": last["bucket"] if last else "handoff"} | ({k: last[k] for k in last} if last else {})
        v = by_text[got]
        forms = M.forms(v, ents)
        f, res2 = pick(cfg, M.form_prompt(q["question"], v, forms), forms, think) if len(forms) > 1 else (forms[0], {})
        row["calls"] += 1 if len(forms) > 1 else 0
        row["wall_s"] = round(row["wall_s"] + (res2.get("wall_s") or 0), 2)
        if f is None:
            return row | {"bucket": "format_fail"}
        c = M.compose(v, f, ents)
        out = execute(c.cypher, q, c.params) | {"query": c.cypher, "params": c.params}
        row["picks"].append([got, f, out["bucket"], out.get("n_rows")])
        last = out
        if out.get("n_rows", 1) and out["bucket"] != "query_error":
            return row | out
        views = [x for x in views if x.text != got]  # empty or failed: drop this view, pick again
    return row | (last or {"bucket": "handoff"})


def generic_e_prompt(q: dict) -> str:
    """Arm E's prompt for a graph other than the Shuttle master: the schema as RelateLens reads it."""
    return "\n\n".join([
        "Answer the question by writing one read-only Cypher query over this graph database.",
        TASK["E"], menu().ctx.schema_text(), f"Question: {q['question']}", FORMAT["E"]])


def run_e_any(cfg: dict, q: dict, think: bool) -> dict:
    """Arm E on whichever graph is loaded (the Shuttle prompt on the master, the generic prompt elsewhere)."""
    if GRAPH == str(demo.MASTER):
        return run_one(cfg, "E", q, think)
    res = call(cfg, generic_e_prompt(q), think, "E")
    row = {**res}
    if "error" in res:
        return row | {"bucket": "api_error"}
    if res["finish"] == "length":
        return row | {"bucket": "length_cutoff"}
    cy = extract_cypher(res["content"])
    if not cy:
        return row | {"bucket": "format_fail"}
    return row | {"query": cy} | execute(cy, q)


VERIFY = ("Does this result answer the question exactly as asked? Check every condition in the question: names, "
          "filters, years, numbers, comparisons, and whether it asks for a list, a count or one item. "
          "Answer \"no\" if any condition is not applied.\n\nQuestion: {question}\nLooked up: {view} -> {form}\n"
          "Result ({n} rows): {sample}")


def run_h(cfg: dict, q: dict, verify: bool = True) -> dict:
    """Arm H: menu first (arm M); if it hands off, fails, comes back empty, or the model rejects the result,
    the same model writes its own Cypher (arm E's prompt and settings)."""
    m = run_m(cfg, q, False)
    row = {"id": q["id"], "type": q["type"], "arm": "H", "model": cfg["model"], "menu_bucket": m["bucket"],
           "menu_picks": m.get("picks"), "menu_query": m.get("query"), "verify": None,
           "wall_s": m.get("wall_s") or 0.0, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    use_menu = m["bucket"] in ("correct", "wrong") and m.get("n_rows")
    if use_menu and verify:
        view, form = m["picks"][-1][0], m["picks"][-1][1]
        sample = [next(iter(r.values())) for r in (m.get("rows") or [])[:5]]
        text = VERIFY.format(question=q["question"], view=view, form=form, n=m.get("n_rows"), sample=sample)
        ans, res = pick(cfg, text, ["yes", "no"], False)
        row["verify"] = ans
        row["wall_s"] = round(row["wall_s"] + (res.get("wall_s") or 0), 2)
        use_menu = ans != "no"
    if use_menu:
        return row | {"route": "menu", "bucket": m["bucket"], "query": m.get("query"), "params": m.get("params"),
                      "n_rows": m.get("n_rows")}
    e = run_e_any(cfg, q, True)
    row["wall_s"] = round(row["wall_s"] + (e.get("wall_s") or 0), 2)
    row |= {"cypher_bucket": e["bucket"], "cypher_query": e.get("query")}
    if row["verify"] == "no" and not (e["bucket"] in ("correct", "wrong") and e.get("n_rows")):
        # the model's own query failed or found nothing: a broken query never replaces a working menu answer
        return row | {"route": "menu (fallback failed)", "bucket": m["bucket"], "query": m.get("query"),
                      "params": m.get("params"), "n_rows": m.get("n_rows")}
    return row | {"route": "cypher", "bucket": e["bucket"], "query": e.get("query"), "error": e.get("error"),
                  "n_rows": e.get("n_rows")}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True, choices=MODELS)
    ap.add_argument("--arm", required=True, choices=["A", "E", "EL", "T", "T2", "T3", "M", "H"])
    ap.add_argument("--no-verify", action="store_true", help="arm H: skip the check of the menu's answer")
    ap.add_argument("--no-ground", action="store_true", help="arm M: no previews or pruning by running views")
    ap.add_argument("--endpoint", help="local models: another server for the same model, e.g. http://127.0.0.1:1112/v1")
    ap.add_argument("--endpoint-model", help="the model id that server expects")
    ap.add_argument("--graph", help="arm M: another Relate store (default: the Shuttle master)")
    ap.add_argument("--samples", type=int, default=1, help="arm T3: vote over this many picks")
    ap.add_argument("--no-examples", action="store_true", help="arm T2: no worked examples in the prompt")
    ap.add_argument("--qset", default="test", help="test, dev, or a path to a questions .jsonl")
    ap.add_argument("--no-link", action="store_true", help="arm T: no linked-name hints in the prompt")
    ap.add_argument("--ids", help="comma-separated question ids (default: all)")
    ap.add_argument("--tag", default="", help="suffix for the results file, e.g. pilot")
    ap.add_argument("--no-think", action="store_true", help="local models: switch reasoning off")
    ap.add_argument("--workers", type=int, default=1, help="API models only")
    a = ap.parse_args()

    cfg = dict(MODELS[a.model])
    if a.endpoint:
        cfg["base"] = a.endpoint
    if a.endpoint_model:
        cfg["model"] = a.endpoint_model
    think = not a.no_think
    global GRAPH, GROUND
    GROUND = not a.no_ground
    if a.graph:
        GRAPH = a.graph
    qpath = {"dev": HERE / "dev.jsonl", "test": HERE / "questions.jsonl"}.get(a.qset) or pathlib.Path(a.qset)
    qs = [json.loads(line) for line in qpath.open()]
    if a.ids:
        want = set(a.ids.split(","))
        qs = [q for q in qs if q["id"] in want]
    sub = {"test": "results", "dev": "dev-results"}.get(a.qset) or f"results-{pathlib.Path(a.qset).stem}"
    out = HERE / sub / f"{a.model}__{a.arm}{'__' + a.tag if a.tag else ''}.jsonl"
    out.parent.mkdir(exist_ok=True)
    done = {json.loads(line)["id"] for line in out.open()} if out.exists() else set()
    qs = [q for q in qs if q["id"] not in done]
    if not qs:
        print(f"{out.name}: nothing to do")
        return

    if cfg["local"]:
        call(cfg, "Reply with OK.", think)  # uncounted warm-up: loads the model
    workers = 1 if cfg["local"] else max(1, a.workers)

    starts = {}
    if a.arm == "EL":
        src = HERE / sub / f"{a.model}__E{'__' + a.tag if a.tag else ''}.jsonl"
        starts = {json.loads(line)["id"]: json.loads(line) for line in src.open()}

    def job(q):
        if a.arm == "EL":
            row = run_el(cfg, q, think, starts[q["id"]])
        elif a.arm == "T":
            row = run_t(cfg, q, think, not a.no_link)
        elif a.arm == "T2":
            row = run_t2(cfg, q, think, not a.no_examples)
        elif a.arm == "E" and a.graph:  # free Cypher on another graph: the schema as RelateLens reads it
            row = {"id": q["id"], "type": q["type"], "arm": "E", "model": cfg["model"], "think": think,
                   "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")} | run_e_any(cfg, q, think)
        elif a.arm == "H":
            row = run_h(cfg, q, not a.no_verify)
        elif a.arm == "M":
            row = run_m(cfg, q, think)
        elif a.arm == "T3":
            row = run_t3(cfg, q, think, not a.no_examples, a.samples)
        else:
            row = run_one(cfg, a.arm, q, think)
        with out.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        print(f"{q['id']} {q['type']:11} {row['bucket']:13} {row.get('wall_s', '')}s "
              f"out={row.get('completion_tokens')} {str(row.get('answer', row.get('query', '')))[:90]!r}", flush=True)
        return row

    if workers == 1:
        rows = [job(q) for q in qs]
    else:
        with ThreadPoolExecutor(workers) as ex:
            rows = list(ex.map(job, qs))
    n = sum(r["bucket"] == "correct" for r in rows)
    print(f"{out.name}: {n}/{len(rows)} correct this run")


if __name__ == "__main__":
    main()
