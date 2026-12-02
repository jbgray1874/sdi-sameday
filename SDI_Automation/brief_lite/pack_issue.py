"""Export the selected design and its costing evidence for a single brief."""
import base64
import hashlib
import json
import os
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Spacer

import pdf_pack as pdf


def inputs(session, label, render, ga, model, figures, estimate, markup):
    brief = session["brief"]
    visuals = [v for v in session.get("visuals", []) if v.get("from_option") == label
               and v.get("kind") == "view"]
    assets = [v.get("path") for v in [render, ga or {}, *visuals]]
    logo = pdf._client_logo(session)
    stamps = {}
    for path in [*assets, logo]:
        if path and os.path.isfile(path):
            st = os.stat(path)
            stamps[str(path)] = [st.st_size, st.st_mtime_ns]
    return {"pack_version": 2, "session": session["id"], "option": label, "brief": {k: v for k, v in brief.items() if not k.startswith("_")},
            "story": brief["_dirs"].get(label, {}) if isinstance(brief.get("_dirs"), dict) else {}, "assets": stamps, "references": session.get("refs", []),
            "render": render.get("path"), "ga": (ga or {}).get("path"), "model": model,
            "figures": figures, "estimate": estimate, "customer_markup": markup}


def revision(data):
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def viewer(path, model, name, context="", hero=None):
    # Use the same projection and interaction code as the live viewer. The export runs offline.
    src = Path(__file__).with_name("lite_page.html").read_text(encoding="utf-8")
    js = src[src.index("function m3dFaces("):src.index("function exportTurntable(")]
    data = json.dumps(model, ensure_ascii=True).replace("<", "\\u003c")
    from string import Template
    dimensions = "".join(f"<div><dt>{axis}</dt><dd>{value:,.0f} <small>mm</small></dd></div>"
                         for axis, value in zip(("Height", "Width", "Depth"), model["size"]))
    folder = Path(__file__).parent
    mark = base64.b64encode((folder / "brand" / "studio-mark-white.png").read_bytes()).decode("ascii")
    switch, reference = "", ""
    if hero:
        from io import BytesIO
        from PIL import Image, ImageOps
        try:
            with Image.open(hero) as original:
                visual = ImageOps.exif_transpose(original)
                visual.thumbnail((1440, 1080), Image.Resampling.LANCZOS)
                output = BytesIO()
                if "A" in visual.getbands():
                    background = Image.new("RGB", visual.size, "white")
                    background.paste(visual, mask=visual.getchannel("A"))
                    visual = background
                visual.convert("RGB").save(output, format="JPEG", quality=88)
            encoded = base64.b64encode(output.getvalue()).decode("ascii")
            switch = '<button id="compare" aria-expanded="false" aria-controls="reference" type="button">Show concept image</button>'
            reference = f'<figure id="reference" hidden><img src="data:image/jpeg;base64,{encoded}" alt="Selected concept image"><figcaption>Selected concept</figcaption></figure>'
        except (OSError, ValueError):
            pass  # Vector or unreadable preview; the scale model still opens.
    page = Template((folder / "scale_model.html").read_text(encoding="utf-8"))
    path.write_text(page.substitute(name=escape(name), context=escape(context), dimensions=dimensions, mark=mark, js=js, model=data, switch=switch, reference=reference), encoding="utf-8")


def analysis(path, data):
    brief, estimate = data["brief"], data["estimate"]
    name = f"{brief.get('client') or 'Client'} | {brief.get('project_name') or brief.get('unit_type') or 'Design'}"
    p, h = pdf._p, pdf.H2
    story = [p("Design costing review", pdf.H1), p(name, h), p(f"Option {data['option']}   |   SDI internal analysis"),
             p("Order quantity: " + str(brief.get("volume_qty") or "to confirm"))]
    if estimate and estimate.get("kind") == "quick":
        story.append(p("Historical pricing scenarios. Confirm the production quantity and validate the design differences before quoting."))
    if estimate:
        story.extend(pdf.estimate_story(dict(estimate, customer_markup=None)))
    else:
        story.extend([p("Costing status", h), p("No priced estimate is available for this option. Record the material take-off, bought-in quotations and manufacturing route before setting a budget.")])
    if data["customer_markup"] is not None and data["figures"]:
        import client_pack
        budget = client_pack.budget(data["figures"], data["customer_markup"])
        if budget and budget["rows"]:
            story += [p("Client budget reconciliation", h), p(f"Applied markup: {data['customer_markup']:g}%."),
                      pdf._table(["Order quantity", "Client price per unit", "Client order total"],
                                 [[r["qty"], f"GBP{r['unit']:,.2f}", f"GBP{r['total']:,.2f}"] for r in budget["rows"]], [44,65,65])]
    detail = (estimate or {}).get("data") or {}
    plan = detail.get("plan") or {}
    purchases = []
    for group, unit, field in (("other_sheet", "sheet", "cost_per_sheet"), ("bought_in", "item", "price_gbp")):
        for item in plan.get(group) or []:
            rate = item.get(field)
            purchases.append([item.get("description") or item.get("material"), item.get("qty", 1),
                              f"£{float(rate):,.2f} per {unit}" if isinstance(rate, (int, float)) and rate > 0 else "Price to confirm"])
    if purchases:
        story += [p("Purchase assumptions in the estimate", h),
                  pdf._table(["Panel or purchased item", "Qty per fixture", "Indicative input rate"],
                             purchases, [82,40,52])]
    if plan.get("operations"):
        story += [p("Proposed manufacturing route", h),
                  pdf._table(["Operation", "Component", "Cycles per unit", "Cycles per hour"],
                             [[r.get("operation"), r.get("part"), r.get("qty"), r.get("per_hour")]
                              for r in plan["operations"]], [43,69,31,31])]
    if detail.get("benchmarks"):
        story += [p("Historical workbook cross-check", h), pdf._table(
            ["Job / revision", "Historical date", "Qty", "Materials", "Labour", "Unit cost"],
            [[f"{r['job']} / {r['rev']}", r["date"], r["qty"], *[f"GBP{r[k]:,.2f}" for k in ("material","labour","unit_cost")]]
             for r in detail["benchmarks"]], [36,34,18,28,28,30])]
    parts = (data.get("model") or {}).get("parts") or []
    if parts:
        story += [p("Fixture geometry", h), p("Envelope dimensions from the selected scale model. Confirm panel thicknesses, joint allowances and cutting sizes during technical design."),
                  pdf._table(["Model component", "Width (mm)", "Height (mm)", "Depth (mm)"],
                  [[r["name"], r["w"], r["h"], r["d"]] for r in parts], [72,34,34,34])]
    takeoff = detail.get("takeoff") or []
    if takeoff:
        story += [p("Component take-off", h), pdf._table(["Component", "Per fixture", "Procurement basis"],
                  [[r["part"], r["quantity"], r["basis"]] for r in takeoff], [52,34,88])]
    labour = detail.get("labour_study") or []
    if labour:
        variable = sum(r["minutes"] * r["hourly"] / 60 for r in labour)
        setup = sum(r["setup_minutes"] * r["hourly"] / 60 for r in labour)
        story += [p("Workshop labour scenario", h),
                  p("Times per fixture are planning assumptions. Setup is applied once per batch. Confirm routing and cycle times with the workshop."),
                  pdf._table(["Process", "Rate / h", "Min / unit", "Cost / unit", "Setup min", "Setup cost"],
                  [[r["operation"], f"£{r['hourly']:.2f}", r["minutes"], f"£{r['minutes']*r['hourly']/60:.2f}",
                    r["setup_minutes"], f"£{r['setup_minutes']*r['hourly']/60:.2f}"] for r in labour], [45,27,25,26,23,28]),
                  p(f"Modelled labour: £{variable:.2f} per unit plus £{setup:.2f} setup per batch. Materials, purchased parts and other project costs are additional.")]
    evidence = detail.get("cost_evidence") or []
    if evidence:
        story += [p("Costing basis and exclusions", h)] + [p(x) for x in evidence]
    if not takeoff:
        story += [Spacer(1, 4*mm), p("Drawing and specification checks", h)]
        for key, caption in (("size","Envelope"),("materials","Materials"),("lighting","Lighting"),
                             ("colours_graphics","Graphics"),("other_notes","Construction notes")):
            if brief.get(key):
                story.append(p(f"{caption}: {brief[key]}"))
    doc = SimpleDocTemplate(str(path), pagesize=A4, title=f"SDI internal | {name}", author="SDI Displays",
                            leftMargin=18*mm,rightMargin=18*mm,topMargin=24*mm,bottomMargin=19*mm)
    def decorate(canvas, document):
        pdf.header_footer(canvas, document, name, None)
    for element in story:
        if getattr(element, "style", None) is h:
            element.keepWithNext = True
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)


def build(session, data, render, ga, directory):
    """Create audience-specific artifacts locally; callers decide where the copies are filed."""
    root = Path(directory)
    client, internal = root / "Client", root / "Internal"
    client.mkdir(parents=True, exist_ok=True)
    internal.mkdir(exist_ok=True)
    label = data["option"]
    pack = pdf.client_sheet(session, [render] + ([ga] if ga else []), str(client), estimate=data["figures"],
                            markup_pct=data["customer_markup"], story=data["story"], model=data["model"], with_viewer=True)
    stem = Path(pack).stem
    report = internal / f"SDI_Costing_{stem}.pdf"
    analysis(report, data)
    evidence = report.with_suffix(".json")
    evidence.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    files = {"client pack": pack, "internal costing": str(report), "costing data": str(evidence)}
    if data["model"]:
        path = client / f"{stem}_3D.html"
        brief = data["brief"]
        chosen = render.get("path")
        known = any(v.get("kind") == "render" and v.get("path") == chosen and (v.get("label") or "A") == label
                    for v in session.get("visuals", []))
        hero = chosen if known and os.path.normcase(os.path.abspath(chosen)) not in pdf._reference_paths(session) else None
        viewer(path, data["model"], brief.get("project_name") or brief.get("unit_type") or "Display",
               f"{brief.get('client') or 'Concept'} · Option {label}", hero)
        files["scale model"] = str(path)
    return files
