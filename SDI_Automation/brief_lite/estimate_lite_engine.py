"""estimate_lite_engine.py - Estimate Lite: SDI's own estimating engine prices the design, in about a minute (29 Nov 2026).

James: "we have the llm one and we also have an estimate based on previous ones that we modify. the full estimate run
takes too long, so we need to build an estimate lite". The full run waits on the one runner PC (SOLIDWORKS + Excel)
behind whole drawing packs - up to 45 minutes. Most of that is the queue and Excel, not the costing.

Estimate Lite skips both. The AI estimate already writes the bill of materials and route from the render (ai_estimate.py).
Here that bill is handed to the estimating engine's own pure-Python costing - concept_scan.parts_from_concept ->
estimator.estimate_document -> costed_facts.job_totals - on the server, in a separate Python process that has the
engine's packages and SDI's price database (SDILive/UDEF over ODBC). Nothing in the engine is changed: it is imported,
read-only, from its own folder. Web price research is turned off for speed.

What it gives: the engine's sum per unit at each quantity, every line, and the engine's own warnings. It is the
engine's sum, not the figure Excel calculates in the full workbook, so it is labelled provisional. If any price is
missing (the database unreachable, a part with no catalogue price) there is NO figure - it says which parts, and the
AI estimate stands.

Configuration (all on the server, none in Git):
    studio_data/ai_switch.json   "estimate_lite_engine_on": true    - off until checked against a known job
    ESTIMATE_LITE_ENGINE_DIR     the estimating engine's folder (default C:\\ClaudeVision)
    ESTIMATE_LITE_PYTHON         its Python, with pyodbc (default: that folder's venv, else this Python)
    ESTIMATE_LITE_SECONDS        how long it may take (default 180)
"""
import json
import os
import subprocess
import sys

DEFAULT_DIR = r"C:\ClaudeVision"


def engine_dir():
    return os.environ.get("ESTIMATE_LITE_ENGINE_DIR", DEFAULT_DIR)


def engine_python():
    if os.environ.get("ESTIMATE_LITE_PYTHON"):
        return os.environ["ESTIMATE_LITE_PYTHON"]
    for rel in (r"venv\Scripts\python.exe", r".venv\Scripts\python.exe", "venv/bin/python", ".venv/bin/python"):
        p = os.path.join(engine_dir(), rel)
        if os.path.exists(p):
            return p
    return sys.executable


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _ops_for(plan, description):
    """The route lines that name this part (the AI writes "part": "side panels" etc.)."""
    d = (description or "").lower()
    out = set()
    for o in plan.get("operations") or []:
        part = str(o.get("part") or "").lower()
        name = str(o.get("operation") or "").lower()
        if part and (part in d or d in part or any(w in d for w in part.split() if len(w) > 3)):
            out.add(name)
    return out


def answer_from_plan(plan, brief_text=""):
    """SDI Live's bill of materials and route (ai_estimate.SHEET_PROMPT's JSON) in the shape the engine's concept read
    returns, so concept_scan.parts_from_concept takes it exactly as it takes its own read."""
    parts = []
    for p in plan.get("sheet_parts") or []:
        ops = _ops_for(plan, p.get("description"))
        parts.append({
            "name": str(p.get("description") or "steel part")[:80], "kind": "sheet_metal",
            "material_guess": "mild steel", "quantity": max(1, int(_num(p.get("qty"), 1))),
            "assumed_blank_mm": {"length": _num(p.get("length_mm")), "width": _num(p.get("width_mm")),
                                 "thickness": _num(p.get("gauge_mm"), 1.0)},
            # the engine's read lists each cut-out by size; the AI gives a count - taken as 8 mm holes
            "cutouts": [{"shape": "hole", "length_mm": 8, "width_mm": 8} for _ in range(min(int(_num(p.get("holes"))), 200))],
            "operations": {"laser_cutting": True, "folding": any("fold" in o or "brake" in o for o in ops),
                           "welding": any("weld" in o for o in ops),
                           "powder_coating": bool(p.get("powder_coat", True))}})
    for p in plan.get("wire_parts") or []:
        parts.append({
            "name": str(p.get("description") or "wire part")[:80], "kind": "wire", "material_guess": "mild steel wire",
            "quantity": max(1, int(_num(p.get("qty"), 1))),
            "assumed_blank_mm": {"length": _num(p.get("length_mm")), "width": _num(p.get("gauge_mm"), 4.0),
                                 "thickness": _num(p.get("gauge_mm"), 4.0)},
            "operations": {"bending": True, "welding": True, "powder_coating": True}})
    for p in plan.get("other_sheet") or []:
        parts.append({
            "name": str(p.get("description") or "sheet part")[:80], "kind": "sheet",
            "material_guess": str(p.get("material") or "")[:60], "quantity": max(1, int(_num(p.get("qty"), 1))),
            "assumed_blank_mm": {"length": _num(p.get("length_mm")), "width": _num(p.get("width_mm")),
                                 "thickness": _num(p.get("thickness_mm"), 3.0)},
            "operations": {"cnc_routing": True}})
    for p in plan.get("bought_in") or []:
        parts.append({"name": str(p.get("description") or "bought-in item")[:80], "kind": "bought_in",
                      "material_guess": str(p.get("description") or "")[:60],
                      "quantity": max(1, int(_num(p.get("qty"), 1))), "stock": "bought_in", "operations": {}})
    names = " ".join(str(o.get("operation") or "").lower() for o in plan.get("operations") or [])
    unit_ops = {"assembly": "assembl" in names or "build" in names, "packing": "pack" in names,
                "welding": "weld" in names}
    return {"product": (brief_text or "display unit")[:120], "parts": parts, "unit_operations": unit_ops,
            "not_visible": []}


# Run inside the engine's own Python, from its src folder. Reads {answer, brief, quantities} on stdin, writes one JSON
# line on stdout. Everything the engine prints goes to stderr so it can't spoil that line.
RUNNER = r'''
import contextlib, copy, json, os, sys
job = json.loads(sys.stdin.read())
out = {"ok": False, "quantities": [], "warnings": [], "unpriced": []}
with contextlib.redirect_stdout(sys.stderr):
    sys.path.insert(0, os.getcwd())
    import config, concept_scan, estimator, costed_facts
    try:
        config.FALLBACK_PRICING_POLICY["enable_web_ai_fallback"] = False   # web price research: minutes, not seconds
    except Exception:
        pass
    parts = concept_scan.parts_from_concept(job["answer"], job.get("stem") or "sdilive", brief=job.get("brief") or "")
    for q in job["quantities"]:
        os.environ["SDI_ORDER_QTY"] = str(int(q))
        summary = {"pages": [], "document_analysis": {}, "assumed_job_quantity": int(q), "quantity": int(q)}
        doc = estimator.estimate_document(copy.deepcopy(parts), summary)
        tot = costed_facts.job_totals(doc)
        lines = []
        for pe in doc.get("part_estimates") or []:
            src = ((pe.get("cost_breakdown") or {}).get("system_cost") or {}).get("source") or {}
            mat = ((pe.get("cost_breakdown") or {}).get("material") or {})
            name = pe.get("part_description") or pe.get("description") or ""
            unpriced = src.get("source_class") == "unpriced" and not mat.get("unit_material_cost_gbp")
            if unpriced and name not in out["unpriced"]:
                out["unpriced"].append(name)
            lines.append({"part": name, "unit_gbp": pe.get("unit_total_cost_gbp"),
                          "extended_gbp": pe.get("extended_total_cost_gbp"),
                          "labour_min": ((pe.get("cost_breakdown") or {}).get("labour") or {}).get("unit_time_min")})
        out["quantities"].append({"qty": int(q), "engine_part_sum_gbp": tot.get("engine_part_sum_gbp"),
                                  "status": doc.get("estimate_status"), "lines": lines})
    out["ok"] = True
print(json.dumps(out, default=str))
'''


def run(plan, brief_text, quantities, stem="sdilive", timeout=None):
    """-> (result, '') or (None, why). result: {"quantities": [{"qty", "unit_gbp", "lines"}], "unpriced": [...]}"""
    src = os.path.join(engine_dir(), "src")
    if not os.path.isdir(src):
        return None, f"the estimating engine isn't at {engine_dir()}"
    job = {"answer": answer_from_plan(plan, brief_text), "brief": brief_text, "stem": stem,
           "quantities": [int(q) for q in quantities if _num(q) > 0] or [1]}
    if not job["answer"]["parts"]:
        return None, "the AI estimate has no bill of materials to price"
    try:
        r = subprocess.run([engine_python(), "-c", RUNNER], input=json.dumps(job), capture_output=True, text=True,
                           cwd=src, timeout=timeout or int(os.environ.get("ESTIMATE_LITE_SECONDS", "180")))
    except subprocess.TimeoutExpired:
        return None, "the estimating engine took too long"
    except OSError as e:
        return None, f"the estimating engine couldn't start ({type(e).__name__})"
    line = next((x for x in reversed((r.stdout or "").splitlines()) if x.startswith("{")), "")
    try:
        got = json.loads(line)
    except ValueError:
        tail = " ".join((r.stderr or "").split()[-30:])
        return None, f"the estimating engine stopped ({tail[:200]})"
    if not got.get("ok"):
        return None, "the estimating engine stopped"
    if got.get("unpriced"):
        return None, ("the engine has no price for " + ", ".join(got["unpriced"][:5])
                      + (" and more" if len(got["unpriced"]) > 5 else "") + " - so no figure, rather than a wrong one")
    rows = []
    for q in got["quantities"]:
        total = _num(q.get("engine_part_sum_gbp"))
        if total <= 0:
            return None, "the engine priced it at nothing - its price database may be unreachable"
        rows.append({"qty": q["qty"], "unit_gbp": round(total, 2), "status": q.get("status"), "lines": q.get("lines")})
    return {"method": "engine_lite", "quantities": rows, "source": "engine_part_sum",
            "note": "SDI's estimating engine, from the AI's bill of materials - provisional: the engine's sum, not "
                    "the full workbook's calculated figure."}, ""


def say(res, label):
    q = res["quantities"]
    figs = "; ".join(f"£{r['unit_gbp']:,.0f} a unit at {r['qty']}" for r in q)
    return (f"Estimate Lite for Option {label} - internal, not for the client: {figs}. SDI's estimating engine priced "
            "the AI's bill of materials; provisional (the engine's sum, not the full workbook).")
