"""December M&S call replay through the HTTP handlers, with local jobs and no external providers."""
import json
from unittest.mock import Mock

import pytest

import test_any_order_and_noise as harness

L = harness.L
OFFER = "Nice, LED lighting it is. Shall I make the visual now?"
YES = "Please sign this please fine, yeah, visual, are you going to do an estimate as well?"


@pytest.fixture(autouse=True)
def exports_anywhere_off_windows(monkeypatch):
    """pdf_pack refuses to write anywhere but the server's C: drive; on a Linux test machine there is no C:."""
    import os
    from pathlib import Path
    if os.name != "nt":
        import pdf_pack
        monkeypatch.setattr(pdf_pack, "_safe_output", lambda out, name: str(Path(out) / name))


@pytest.fixture
def call(monkeypatch, tmp_path):
    client = L.app.test_client()
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    monkeypatch.setattr(L, "budget_gate", lambda *a: None)
    import requests
    handshake = Mock(return_value=Mock(ok=True, json=lambda: {"value": "offline"}))
    monkeypatch.setattr(requests, "post", handshake)
    who = harness.new_chat().removeprefix("web:")
    def connect(sid=None):
        response = client.post("/api/rt/session", json={"who": who, "session": sid, "new": not sid,
                                                        "character": "ray", "mobile": True})
        assert response.status_code == 200, response.data
        cfg = handshake.call_args.kwargs["json"]["session"]
        assert cfg["audio"]["output"]["speed"] == 0.96
        assert "Ray here" in cfg["instructions"] and "Sid here" not in cfg["instructions"]
        import characters
        assert cfg["audio"]["output"]["voice"] == characters.CHARACTERS["ray"]["rt_voice"]
        return response.get_json()["session"]

    sid = connect()
    def line(text, role="user", item=None):
        resp = client.post("/api/rt/log", json={"session": sid, "role": role, "text": text, "item_id": item})
        assert resp.status_code == 200, resp.data
        return resp.get_json()
    def tool(kind="make_concepts", event=None):
        resp = client.post("/api/rt/tool", json={"session": sid, "name": kind, "call_id": event, "arguments": {"design_route": "new"}})
        assert resp.status_code == 200, resp.data
        return json.loads(resp.get_json()["output"])
    # Keep the real scheduler, briefing handler and asset persistence. Stand in for the image provider.
    renders = []
    def render(session, kind, label=None, **kwargs):
        import client_pack
        import model3d
        model = model3d.model(session["brief"])
        path = client_pack.model_pictures(model, str(tmp_path), label, [("sample", 30, 12)])[0][0]
        job = L.voice_render_state(sid)[1].split(":")[-1]
        renders.append((job, session["brief"].copy()))
        session["visuals"].append({"kind": kind, "label": label, "path": path, "check": {"ok": True}})
        return path, ""
    monkeypatch.setattr(L, "make_visual", render)
    monkeypatch.setattr(L, "find_past", lambda s: [])
    monkeypatch.setattr(L, "design_directions", lambda *a: {})
    monkeypatch.setattr(L, "mood_card", lambda *a: None)
    monkeypatch.setattr(L, "auto_estimate_start", lambda *a: None)
    monkeypatch.setattr(L, "start_brief_worker", lambda fn: fn())
    monkeypatch.setattr(L, "_busy_until_done", lambda *args: None)
    session = L._session_by_id(sid)
    session["brief"].update(_pack="both", design_route="new", _render_q_done=1)
    L.save_session(session)
    for phrase, fields in (
        ("It's a test for M&S freestanding display, six foot high, two foot wide, eighteen inches deep.",
         {"client": "M&S", "unit_type": "freestanding display", "size": "1829 x 610 x 457 mm"}),
        ("It's going to be by the counter.", {"placement": "by the counter"}),
        ("Uh, MDF", {"materials": "MDF"}),
        ("Emma's logo Tennis TUD colors", {"colours_graphics": "M&S logo and standard colours"}),
        ("Instore good to go sandwiches and wraps.", {"products_held": "sandwiches and wraps"}),
        ("Yeah. Fairly delighting please.", {"lighting": "LED lighting"}),
    ):
        monkeypatch.setitem(harness.SAID, phrase, (fields, "answer"))
        line(phrase)
    line(OFFER, "assistant", "offer-1")
    phrase = "Uh, actually can we have a plinth with levelling feet?"
    monkeypatch.setitem(harness.SAID, phrase, ({"unit_type": "plinth"}, "answer"))
    line(phrase)
    assert not renders
    return sid, line, tool, connect, renders


def test_ms_yes_reconnect_and_separate_option(call):
    sid, line, tool, connect, starts = call
    reply = line(YES, item="yes-1")
    tool(event="draw-1")
    assert len(starts) == 1
    job, brief = starts[0]
    assert job == reply["turn"] and L.JOBS[job]["done"] and not L.JOBS[job]["error"]
    assert brief["unit_type"] == "freestanding display"
    assert "plinth with levelling feet" in brief["other_notes"]
    assert brief["colours_graphics"].startswith("M&S") and "LED" in brief["lighting"]
    assert brief["placement"] == "by the counter" and brief["_character"] == "ray"
    assert connect(sid) == sid
    for item in ("yes-1", "yes-2", None):
        assert line(YES, item=item)["existing_turn"] == job
        assert tool(event="draw-1")["existing_turn"] == job
    assert tool("more_options")["existing_turn"] == job
    assert len(starts) == 1
    line("Make another option please.", item="another")
    assert tool("more_options", "draw-2")["started"]
    assert len(starts) == 2 and starts[1][0] != job
    assert line(YES, item="yes-1")["existing_turn"] == job
    assert tool(event="draw-1")["existing_turn"] == job
    assert tool("more_options", "draw-2")["existing_turn"] == starts[1][0]


@pytest.mark.parametrize("phrase", ["Can you price it first, please?", "Yeah, forget it.", "What would it cost?",
                                     "Show me the price of this render.", "Yeah, can you give me an estimate?"])
def test_price_or_cancel_never_draws(call, phrase):
    sid, line, tool, connect, starts = call
    line(phrase, item="decline")
    assert not tool().get("started")
    connect(sid)
    assert L.rt.stage_now(L._session_by_id(sid)) == "listen"
    line("Warm white lighting.")
    line(phrase, item="decline")
    line("Yeah", item="different")
    assert not tool("more_options").get("started") and not tool().get("started")
    assert starts == []


def test_offer_is_quiet_after_lighting_plinth_and_reconnect(call):
    sid, line, tool, connect, starts = call
    for phrase in ("The plinth needs levelling feet.", "Warm white LED lighting.", "No mains feed."):
        line(phrase)
        s = L._session_by_id(sid)
        result = json.loads(L.rt.tool_result(s, [{"role": "ask", "text": OFFER}]))
        assert not result["suggested_next"]
        assert result["stage"] == "listen" and "Shall I" not in result["now_do"]
    connect(sid)
    assert "STAGE NOW: listen" in L.rt.instructions(L._session_by_id(sid))
    assert starts == []


@pytest.mark.parametrize("comparison,expected", [("", "comparison unavailable"), ('{"base_job":"8358","adjustments":[]}', "no cost differences identified"),
    ('{"base_job":"8358","adjustments":[{"what":"LED","gbp":30}]}', "biggest: LED"),
    ('{"base_job":"8358","adjustments":[{"what":"LED","gbp":"NaN"}]}', "comparison unavailable")])
def test_pricing_evidence(comparison, expected):
    import ballpark
    q = ballpark.quick({"client": "M&S"}, [{"job": "8358", "unit_cost": 477, "date": "2024", "why": "same kind of unit (freestanding)"}],
                       lambda _: comparison)
    q["visual_jobs"] = ["9269", "10720", "9590"]
    spoken = ballpark.say_quick(q)
    for phrase in (expected, "historic quantity is unknown", "How many units", "8358", "same kind of unit", "9269, 10720, 9590"):
        assert phrase in spoken
    assert "past job's quantity of 1" not in spoken


def test_first_offer_sent_once(call):
    sid, _, _, _, starts = call
    s = L._session_by_id(sid)
    s["brief"].pop("_offer_asked", None)
    L.save_session(s)
    assert json.loads(L.rt.tool_result(s, []))["stage"] == "offer"
    assert json.loads(L.rt.tool_result(L._session_by_id(sid), []))["stage"] == "listen"
    assert starts == []


def test_hold_through_lighting_then_go(call):
    sid, line, tool, connect, starts = call
    line("Hold off.")
    line("What lighting should it have?", "assistant")
    line("Warm white lighting.")
    assert not tool().get("started")
    connect(sid)
    job = line("Go ahead.", item="release")["turn"]
    assert line("Go ahead.", item="release")["existing_turn"] == job
    assert tool()["existing_turn"] == job and len(starts) == 1

def test_pack_contains_the_rendered_brief(call, tmp_path):
    import client_pack
    import model3d
    from pathlib import Path
    sid, line, tool, _, starts = call
    line(YES, item="yes")
    tool()
    session = L._session_by_id(sid)
    assert len(starts) == len(session["visuals"]) == 1
    path = session["visuals"][0]["path"]
    assert Path(path).is_file()
    model = model3d.model(session["brief"])
    assert model["size"] == [1829, 610, 457]
    pdf, pages = client_pack.build(str(tmp_path / "concept.pdf"), session, path, model=model)
    assert pages >= 4 and Path(pdf).read_bytes().startswith(b"%PDF")

def test_pause_gives_way_to_more_speech_and_reconnect():
    import subprocess
    page = (harness.SRC / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
    fn = page[page.index("function scheduleVoiceReply("):page.index("async function rtHeard")]
    js = """
const assert=require('node:assert/strict');
let rt={phrase:1}, sent=0, tick, wait;
function rtSay(){sent++}
function setTimeout(fn,ms){tick=fn;wait=ms;return 1} function clearTimeout(){}
""" + fn + """
scheduleVoiceReply(rt,1);assert.equal(wait,1650);
rt.phrase=2;tick();assert.equal(sent,0);
scheduleVoiceReply(rt,2);rt={phrase:1};tick();assert.equal(sent,0);
scheduleVoiceReply(rt,1);tick();assert.equal(sent,1);
rt.inTurn=true;scheduleVoiceReply(rt,1);assert.equal(sent,1);
"""
    subprocess.run(["node", "-e", js], check=True)


@pytest.mark.parametrize("retailer", ["M&S", "Tesco"])
def test_issue_selected_option_and_revise_price(call, tmp_path, monkeypatch, retailer):
    from pathlib import Path
    import subprocess
    from PIL import Image
    sid, line, tool, _, starts = call
    line(YES, item="once")
    tool()
    session = L._session_by_id(sid)
    session["brief"].update(client=retailer, output="Render only", _price_for="internal", _no_more_q=True)
    other = tmp_path / "new-option.png"
    Image.new("RGB", (96, 120), "blue").save(other)
    session["visuals"].append(dict(kind="render", label="B", path=str(other)))
    session["brief"]["_ai_estimate"] = dict(label="B", prices=[dict(qty=10, unit_gbp=467.89)],
                                           per_unit=[dict(group="finish", what="Private finishing rate", gbp=17.25)],
                                           plan={"bought_in":[dict(description="Adjuster", qty=4, price_gbp=2)]})
    L.save_session(session)
    monkeypatch.setattr(L, "client_pack_settings", lambda: dict(views=False, customer_markup=35, markup=35))
    monkeypatch.setattr(L, "real3d_start", lambda *a: None)
    monkeypatch.setattr(L, "auto_estimate_start", lambda *a: {})
    monkeypatch.setattr(L, "packs_folder", lambda: "")
    monkeypatch.setattr(L.craft, "remember_look", lambda *a: None)
    def issue():
        _, saved = L.handle(session["number"], "Tester", "Use option B", sid=sid,
                            t_override={"intent": "approve_visual", "updates": {}, "reply": ""})
        return saved["brief"]
    one = issue()
    files = one["_issued_files"]
    assert all(Path(p).is_file() for p in files.values())
    assert Path(files["client pack"]).parent.name == "Client"
    assert Path(files["costing data"]).parent.name == "Internal"
    data = json.loads(Path(files["costing data"]).read_text(encoding="utf-8"))
    assert "data:image/jpeg;base64," in Path(files["scale model"]).read_text(encoding="utf8")
    assert Path(files["scale model"]).name.encode() in Path(files["client pack"]).read_bytes()
    assert data["render"] == str(other) and data["option"] == "B"
    assert data["brief"]["client"] == retailer
    assert data["model"]["size"] == [1829, 610, 457]
    assert data["estimate"]["data"]["per_unit"][0]["what"] == "Private finishing rate"
    assert issue()["_sheet_pdf"] == files["client pack"]
    saved = L._session_by_id(sid)
    saved["brief"]["_price_for"] = "customer"
    L.save_session(saved)
    revised = issue()
    assert revised["_sheet_sig"] != one["_sheet_sig"] and revised["_sheet_pdf"] != files["client pack"]
    import shutil
    if shutil.which("pdftotext"):
        def pdf_text(path):
            return subprocess.check_output(["pdftotext", "-enc", "UTF-8", path, "-"]).decode("utf-8")
        assert "Private finishing rate" in pdf_text(files["internal costing"])
        assert "Adjuster" in pdf_text(files["internal costing"])
        for path in (files["client pack"], revised["_sheet_pdf"]):
            text = pdf_text(path)
            assert "Private finishing rate" not in text and "467.89" not in text
            assert "Scale model at the briefed dimensions" in text
    assert len(starts) == 1


def test_legacy_quick_estimate_cannot_price_two_options():
    s = {"brief": {"_quick_estimate": {"prices": [1]}}, "visuals": [{"kind": "render", "label": "A"}]}
    assert L.quick_for_option(s, "A")["prices"]
    s["visuals"].append({"kind":"render","label":"B"})
    assert not L.quick_for_option(s, "B")
    s["brief"]["_quick_estimate"]["label"] = "A"
    assert not L.quick_for_option(s, "B") and L.quick_for_option(s, "A")

def test_hero_and_model_survive_photographic_gallery(tmp_path, monkeypatch):
    import client_pack
    import model3d
    import pdf_pack
    from PIL import Image
    brief = {"client": "Example", "size": "1800 x 600 x 450 mm"}
    visuals = []
    for name, kind, owner in (("A", "render", "A"), ("B", "render", "B"),
                              ("B In store", "view", "B"), ("B Rear", "view", "B"),
                              ("GA", "technical", "A")):
        path = tmp_path / (name + ".png")
        Image.new("RGB", (48, 64), "teal").save(path)
        visuals.append(dict(label=name, kind=kind, from_option=owner, path=str(path)))
    painted = []
    original = client_pack.image
    def record(canvas, path, *args, **kwargs):
        painted.append((canvas.getPageNumber(), str(path)))
        return original(canvas, path, *args, **kwargs)
    monkeypatch.setattr(client_pack, "image", record)
    pdf_pack.client_sheet({"id":"test", "brief": brief, "visuals":visuals}, [visuals[1], visuals[-1]],
                          str(tmp_path), model=model3d.model(brief))
    assert (1, visuals[1]["path"]) in painted
    assert not any(path in (visuals[0]["path"], visuals[-1]["path"]) for _, path in painted)
    assert any(page > 2 and path == visuals[2]["path"] for page, path in painted)
    assert any("_model_front.png" in path for _, path in painted)


def test_studio_portraits_and_custom_priority(tmp_path, monkeypatch):
    root = harness.WORK / "brief_lite"
    import shutil
    shutil.copytree(root / "brand" / "studio_portraits", tmp_path / "brand" / "studio_portraits")
    monkeypatch.setattr(L, "HERE", str(tmp_path))
    client = L.app.test_client()
    for key in ("sid", "beth", "ray", "isla"):
        response = client.get("/api/avatar/" + key)
        assert response.status_code == 200 and response.data.startswith(b"\x89PNG")
        assert response.headers.get("X-SDI-Portrait-Rig") == key + "-v1"
    custom = tmp_path / "brand" / "avatars"
    custom.mkdir()
    override = (tmp_path / "brand" / "studio_portraits" / "beth.png").read_bytes()
    (custom / "sid.png").write_bytes(override)
    (custom / "ray.png").write_bytes(override)
    # 2 Dec 2026: old installed pictures no longer hide the studio portraits...
    for key in ("ray", "sid"):
        r = client.get("/api/avatar/" + key)
        assert r.headers.get("X-SDI-Portrait-Rig") == key + "-v1"
        assert r.data == (tmp_path / "brand" / "studio_portraits" / f"{key}.png").read_bytes()
    # ...unless SDI asks for them
    monkeypatch.setattr(L, "BASE", str(tmp_path))
    (tmp_path / "studio_data").mkdir()
    (tmp_path / "studio_data" / "ai_switch.json").write_text('{"custom_portraits": true}')
    installed = client.get("/api/avatar/ray")
    assert installed.data == override and "X-SDI-Portrait-Rig" not in installed.headers
    custom_sid = client.get("/api/avatar/sid")
    assert custom_sid.data == override and "X-SDI-Portrait-Rig" not in custom_sid.headers
    assert client.get("/api/avatar/unknown").status_code == 404

def test_component_finishes_follow_each_brief():
    import model3d
    brief = {"size":"1550 x 900 x 500 mm", "shelves":"three shelves", "materials":"MDF",
             "colours_graphics":"Navy sides, birch shelves and header in white with a red logo."}
    model = model3d.model(brief)
    parts = {p["name"]: p["colour"] for p in model["parts"]}
    assert model["shelves"] == 3 and parts["right side"] == "#203349"
    assert parts["shelf 2"] == "#DBC39D" and parts["header"] == "#F4F4F2"
    brief["colours_graphics"] = "Header in #395547, white sides."
    changed = {p["name"]: p["colour"] for p in model3d.model(brief)["parts"]}
    assert changed["header"] == "#395547" and changed["left side"] == "#F4F4F2"
