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


def _route_for(plan, description):
    """Prefer a named bill-of-materials part. Allow an abbreviation only when it identifies one part."""
    def normal(name):
        return " ".join(str(name or "").casefold().split())

    wanted = normal(description)
    names = {normal(p.get("description")) for group in ("sheet_parts", "wire_parts", "other_sheet", "bought_in")
             for p in plan.get(group) or [] if p.get("description")}
    matched = []
    for row in plan.get("operations") or []:
        part = normal(row.get("part"))
        if not part:
            continue
        if part in names:
            targets = {part}
        else:
            targets = {name for name in names if part in name or name in part}
        if targets == {wanted}:
            matched.append(row)
    return matched


# The engine's concept-read contract (ClaudeVision src/concept_scan.py, checked 29 Nov 2026 against main-2026):
# kind is one of CONCEPT_KINDS; operations is a LIST of names from SIGHTABLE_OPERATIONS - "any other word is
# discarded"; stock.form says sheet, wire, board...; folds and cut-outs have their own fields. Review finding 4: the
# first adapter sent its own kind words and yes/no flags, which the real engine read as unknown parts with no work.
CONCEPT_KINDS = ("fabricated", "bought_in", "graphic")
ENGINE_OPERATIONS = ("saw", "cnc_routing", "edge_banding", "laminating", "glue", "wet_spray", "bench_work",
                     "hole_machining", "assembly", "laser_cutting", "folding", "welding", "powder_coating",
                     "deburring", "plating", "polishing", "rolling")
_BOARD = ("mdf", "mfmdf", "ply", "plywood", "chipboard", "timber", "wood", "oak", "foamex", "pvc", "dibond", "card")
_GRAPHIC = ("graphic", "print", "vinyl", "decal", "sticker", "header card", "poster")


def _folds_for(route, qty):
    """How many press-brake folds ONE of this part has: the AI's Folding line is 'parts x bends' per unit."""
    for o in route:
        name = str(o.get("operation") or "").lower()
        if "fold" in name or "brake" in name:
            return max(0, int(round(_num(o.get("qty")) / max(1, qty))))
    return 0


def answer_from_plan(plan, brief_text="", size_mm=None):
    """SDI Live's bill of materials and route (ai_estimate.SHEET_PROMPT's JSON) as the engine's concept read returns
    it, so concept_scan.parts_from_concept takes it exactly as it takes its own read."""
    parts = []
    for p in plan.get("sheet_parts") or []:
        qty = max(1, int(_num(p.get("qty"), 1)))
        desc = str(p.get("description") or "steel part")[:80]
        route = _route_for(plan, p.get("description"))
        ops = [str(o.get("operation") or "").lower() for o in route]
        folds = _folds_for(route, qty)
        work = ["laser_cutting"] + (["folding"] if folds or any("fold" in o for o in ops) else []) \
            + (["welding"] if any("weld" in o for o in ops) else []) + ["deburring"] \
            + (["powder_coating"] if p.get("powder_coat", True) else [])
        holes = int(_num(p.get("holes")))
        parts.append({
            "name": desc.upper(), "kind": "fabricated", "sighted_material": "sheet steel",
            "material_guess": "MILD STEEL", "quantity": qty, "quantity_basis": "SDI Live AI estimate",
            "assumed_blank_mm": {"length": int(_num(p.get("length_mm"))), "width": int(_num(p.get("width_mm"))),
                                 "thickness": _num(p.get("gauge_mm"), 1.0)},
            "stock": {"form": "sheet", "section_mm": [], "wall_mm": 0, "length_mm": 0, "aperture_mm": [], "wire_mm": 0},
            "operations": work, "folds": folds, "flange_mm": 0, "blank_basis": "developed",
            "cutouts": ([{"what": "hole", "count": holes, "length_mm": 8, "width_mm": 8}] if holes else []),
            "why_size": "from SDI Live's AI bill of materials"})
    for p in plan.get("wire_parts") or []:
        gauge, length = _num(p.get("gauge_mm"), 4.0), int(_num(p.get("length_mm")))
        parts.append({
            "name": str(p.get("description") or "wire part")[:80].upper(), "kind": "fabricated",
            "sighted_material": "steel wire", "material_guess": "MILD STEEL WIRE",
            "quantity": max(1, int(_num(p.get("qty"), 1))), "quantity_basis": "SDI Live AI estimate",
            "assumed_blank_mm": {"length": length, "width": 0, "thickness": 0},
            "stock": {"form": "wire", "section_mm": [], "wall_mm": 0, "length_mm": length, "aperture_mm": [],
                      "wire_mm": gauge},
            "operations": ["welding", "powder_coating"], "folds": 0, "flange_mm": 0, "blank_basis": "finished",
            "cutouts": [], "why_size": "from SDI Live's AI bill of materials"})
    for p in plan.get("other_sheet") or []:
        mat = str(p.get("material") or "")
        board = any(w in mat.lower() for w in _BOARD)
        parts.append({
            "name": str(p.get("description") or "sheet part")[:80].upper(), "kind": "fabricated",
            "sighted_material": mat[:60], "material_guess": mat[:60].upper(),
            "quantity": max(1, int(_num(p.get("qty"), 1))), "quantity_basis": "SDI Live AI estimate",
            "assumed_blank_mm": {"length": int(_num(p.get("length_mm"))), "width": int(_num(p.get("width_mm"))),
                                 "thickness": _num(p.get("thickness_mm"), 3.0)},
            "stock": {"form": "board" if board else "sheet", "section_mm": [], "wall_mm": 0, "length_mm": 0,
                      "aperture_mm": [], "wire_mm": 0},
            "operations": ["saw", "cnc_routing"] if board else ["cnc_routing"], "folds": 0, "flange_mm": 0,
            "blank_basis": "finished", "cutouts": [], "why_size": "from SDI Live's AI bill of materials"})
    for p in plan.get("bought_in") or []:
        desc = str(p.get("description") or "bought-in item")[:80]
        graphic = any(w in desc.lower() for w in _GRAPHIC)
        parts.append({"name": desc.upper(), "kind": "graphic" if graphic else "bought_in",
                      "sighted_material": desc[:60], "material_guess": "PRINTED_PAPER" if graphic else desc[:60].upper(),
                      "quantity": max(1, int(_num(p.get("qty"), 1))), "quantity_basis": "SDI Live AI estimate",
                      "assumed_blank_mm": {"length": 0, "width": 0, "thickness": 0}, "operations": [],
                      "folds": 0, "flange_mm": 0, "blank_basis": "finished", "cutouts": []})
    names = " ".join(str(o.get("operation") or "").lower() for o in plan.get("operations") or [])
    unit_ops = ["assembly"] if ("assembl" in names or "build" in names or parts) else []
    h, w, d = (list(size_mm or []) + [0, 0, 0])[:3]
    product = {"name": (brief_text or "display unit")[:80], "scale_cue": "the brief's own size", "variants": 1,
               "assumed_overall_mm": {"height": int(_num(h)), "width": int(_num(w)), "depth": int(_num(d))}}
    return {"product": product, "parts": parts, "unit_operations": unit_ops, "print_sets": [], "not_visible": []}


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
        if not out.get("unknown"):
            out["unknown"] = [str(p.get("description") or p.get("name") or "") for p in parts
                              if str(p.get("concept_kind") or "").lower() == "unknown"]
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


def run(plan, brief_text, quantities, stem="sdilive", timeout=None, size_mm=None):
    """-> (result, '') or (None, why). result: {"quantities": [{"qty", "unit_gbp", "lines"}], "unpriced": [...]}"""
    if any(op.get("blank_for") for op in plan.get("operations") or []):
        return None, "the concept engine cannot price a punch-cut blank; use the sheet-based estimate"
    src = os.path.join(engine_dir(), "src")
    if not os.path.isdir(src):
        return None, f"the estimating engine isn't at {engine_dir()}"
    job = {"answer": answer_from_plan(plan, brief_text, size_mm), "brief": brief_text, "stem": stem,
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
    if got.get("unknown"):
        return None, ("the engine couldn't place " + ", ".join(got["unknown"][:5]) + " - so no figure")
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
