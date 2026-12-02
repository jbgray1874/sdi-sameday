"""check_estimate_lite.py - try Estimate Lite on one known job, beside its approved workbook (2 Dec 2026). Read-only.

Before Estimate Lite is switched on for anyone, an estimator compares its figure with a job SDI has already estimated.
This runs Estimate Lite on a bill of materials you give it - the same shape the AI estimate writes - and prints the
engine's per-unit figure, every line it priced, and the difference from the workbook's unit cost. It does NOT turn
Estimate Lite on, change any setting or write any file; it only reads SDI's price database through the engine.

Run on the server, with SDI Live's own Python (it finds the engine at C:\\ClaudeVision as the app does):
    C:\\SDI_Automation\\.venv-gpu\\Scripts\\python.exe check_estimate_lite.py plan.json --qty 2 --workbook 75.24

plan.json (job data stays on the server - never in Git):
    {"sheet_parts": [{"description": "...", "qty": 1, "length_mm": 984, "width_mm": 282, "gauge_mm": 1.0,
                      "holes": 4, "powder_coat": true}],
     "operations":  [{"part": "...", "operation": "Folding", "qty": 4, "per_hour": 30}],
     "bought_in":   [{"description": "Misc packaging", "qty": 1}]}
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for cand in (os.path.join(HERE, "..", "SDI_Automation", "brief_lite"), r"C:\SDI_Automation\brief_lite"):
    if os.path.isfile(os.path.join(cand, "estimate_lite_engine.py")):
        sys.path.insert(0, os.path.abspath(cand))
        break


def main(argv=None):
    ap = argparse.ArgumentParser(description="Estimate Lite on one known job, beside its workbook")
    ap.add_argument("plan")
    ap.add_argument("--qty", type=int, default=1)
    ap.add_argument("--workbook", type=float, help="the approved workbook's unit cost at that quantity")
    ap.add_argument("--brief", default="")
    a = ap.parse_args(argv)
    import estimate_lite_engine as ele
    plan = json.load(open(a.plan, encoding="utf-8-sig"))   # PowerShell 5 writes a byte-order mark
    print(f"Engine folder: {ele.engine_dir()}   Python: {ele.engine_python()}")
    res, why = ele.run(plan, a.brief, [a.qty])
    if not res:
        print(f"NO FIGURE: {why}")
        return 1
    row = res["quantities"][0]
    print(f"\nEstimate Lite: £{row['unit_gbp']:,.2f} a unit at {row['qty']}   ({row.get('status') or 'no status'})")
    for ln in row.get("lines") or []:
        unit = ln.get("unit_gbp")
        mins = ln.get("labour_min")
        print(f"  {str(ln.get('part'))[:48]:48}  £{float(unit or 0):>9,.2f}" + (f"   {float(mins):.1f} min" if mins else ""))
    if a.workbook:
        diff = row["unit_gbp"] - a.workbook
        print(f"\nWorkbook:      £{a.workbook:,.2f} a unit")
        print(f"Difference:    £{diff:+,.2f}  ({diff / a.workbook:+.0%})")
    print("\nNothing was switched on or saved. Show this to an estimator before turning Estimate Lite on.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
