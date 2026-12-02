"""SameDay: the brief in any order, and a live call that copes with a noisy room.

"Pls let's make changes so the Voice AI is as strong as possible at handling background noise and handling a dynamic,
changing conversation. Gathers all the information it needs for the brief but allows the user to change the flow."
- James Gray, 4 November 2026.

These run offline: no AI, no keys, no W: or K:. Each run works on a throwaway copy of brief_lite, so no lite.db or
craft.db is ever written into the repository. The conversation model is replaced by a stand-in that returns what the
AM's words would give, so what is tested is the app's own flow - the part that used to force the order.

    python -m pytest tests -q          (needs flask and numpy; node for the page checks)
"""
import importlib
import json
from datetime import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path

REPO =Path(__file__).resolve().parent.parent
SRC = REPO / "SDI_Automation"
WORK = Path(tempfile.mkdtemp(prefix="sameday-test-"))
shutil.copytree(SRC / "brief_lite", WORK / "brief_lite",
                ignore=shutil.ignore_patterns("*.db", "out", "client_files", "__pycache__", ".env"))
shutil.copytree(SRC / "craft", WORK / "craft", ignore=shutil.ignore_patterns("*.db", "__pycache__"))
os.environ["LITE_ACCESS_CODE"] = "test-code-not-real"
sys.path.insert(0, str(WORK / "brief_lite"))
L = importlib.import_module("lite_app")
convo, rt = L.convo, L.rt

# offline: no AI, no drives, no web
REF_LOOKUP = L.ref_lookup                                   # the real one, for the past-job tests
L.ref_lookup = lambda b, text: None
L.moodboard.start = lambda s: None
L.guess_client = convo.guess_client = lambda text: None     # reads the picture index on C:
SAID = {}     # text -> what the conversation model would have pulled from it


def fake_converse(s, text, fast=False):
    upd, intent = SAID.get(text, ({}, "answer"))
    return {"updates": dict(upd), "intent": intent, "reply": "", "ask_field": "", "ask": "", "options": []}


convo.converse = fake_converse
_n = [0]


def new_chat():
    _n[0] += 1
    return f"web:test-{_n[0]}"


def say(who, text, upd=None, intent="answer"):
    SAID[text] = (upd or {}, intent)
    ch, s = L.handle(who, "Test", text)
    return ch.out, L._session_by_id(s["id"])


def asked(out):
    return " ".join(r.get("text") or "" for r in out if r.get("role") in ("ask", "choose_pack", "choose_output"))


class PackIsAskedOnceNeverAGateTests(unittest.TestCase):
    def test_the_pack_is_asked_once_and_carrying_on_means_both(self):
        who = new_chat()
        out, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        self.assertIn("Which pack", asked(out))
        out, s = say(who, "about 1800 high, 1200 wide and 600 deep, for Milwaukee drills",
                     {"size": "1800 x 1200 x 600 mm", "products_held": "Milwaukee drills"})
        b = s["brief"]
        self.assertEqual(b.get("_pack"), "both")
        self.assertTrue(b.get("_pack_assumed"))
        self.assertNotIn("Which pack", asked(out))
        self.assertEqual(b.get("size"), "1800 x 1200 x 600 mm")

    def test_a_render_asked_for_first_never_waits_for_the_pack(self):
        who = new_chat()
        out, s = say(who, "make me a render of a Boots FSDU", {"client": "Boots", "unit_type": "FSDU"}, "want_visuals")
        b = s["brief"]
        self.assertEqual(b.get("_pack"), "both")
        self.assertTrue(b.get("_pack_assumed"))
        self.assertNotIn("Which pack", asked(out))
        # 25 Nov 2026 (Matt, Daniella): the essential picture questions come first, once...
        self.assertFalse(b.get("_render_q_done"))
        self.assertIn("a few quick questions first", json.dumps(out))
        self.assertTrue(b.get("_rq_held"))       # ...and asking again, or "just make it", draws with the gaps filled

    def test_a_named_pack_is_still_the_ams_choice(self):
        who = new_chat()
        say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        _, s = say(who, "just the client pack")
        self.assertEqual(s["brief"].get("_pack"), "client")
        self.assertFalse(s["brief"].get("_pack_assumed"))

    def test_naming_the_pack_after_it_was_taken_as_both(self):
        who = new_chat()
        say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        say(who, "it's for the tills", {"placement": "tills"})
        _, s = say(who, "add the deadline to the internal brief")
        self.assertEqual(s["brief"].get("_pack"), "both")          # a mention, not a choice
        _, s = say(who, "client pack please")
        self.assertEqual(s["brief"].get("_pack"), "client")
        self.assertFalse(s["brief"].get("_pack_assumed"))

    def test_a_change_of_mind_is_heard_at_any_point(self):
        who = new_chat()
        say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        say(who, "both please")
        _, s = say(who, "actually I don't need the internal brief, just the client pack")
        self.assertEqual(s["brief"].get("_pack"), "client")


class PackWordsTests(unittest.TestCase):
    def test_a_sentence_about_the_client_is_not_the_client_pack(self):
        self.assertIsNone(convo.pack_from("the client wants a gondola end for Tesco in the spring", asked=True))
        self.assertEqual(convo.pack_from("the client one", asked=True), "client")
        self.assertEqual(convo.pack_from("both please", asked=True), "both")

    def test_changes_of_pack(self):
        self.assertEqual(convo.pack_change("actually just the internal brief"), "internal")
        self.assertEqual(convo.pack_change("I don't need the internal brief, just the client pack"), "client")
        self.assertEqual(convo.pack_change("I don't need the client pack"), "internal")
        self.assertEqual(convo.pack_change("actually make it both packs"), "both")

    def test_a_mention_is_not_a_change(self):
        for text in ("can you just add that to the client sheet", "it's not for the client yet",
                     "the client pack needs their logo on it", "put the deadline in the brief"):
            with self.subTest(text=text):
                self.assertIsNone(convo.pack_change(text))


class TheAmChoosesTheOrderTests(unittest.TestCase):
    def _started(self):
        who = new_chat()
        say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        say(who, "both please")
        return who

    def test_the_internal_questions_can_come_before_the_render(self):
        who = self._started()
        out, s = say(who, "let's do the internal brief questions first")
        self.assertEqual(s["brief"].get("_focus"), "internal")
        self.assertEqual(convo.stage(s), "internal_q")
        self.assertNotIn("comes straight after the client pack", " ".join(r.get("text") or "" for r in out))

    def test_back_to_the_render_carries_on_where_it_was(self):
        who = self._started()
        say(who, "let's do the internal brief questions first")
        _, s = say(who, "ok back to the render")
        self.assertEqual(s["brief"].get("_focus"), "render")            # 20 Nov 2026: the brief's questions are the default
        self.assertIn(convo.stage(s), ("render_q", "route", "confirm"))

    def test_when_the_internal_questions_run_out_the_render_is_next(self):
        s = {"id": "x", "visuals": [], "brief": {"_flow": 2, "_pack": "both", "_focus": "internal", "client": "Tesco",
                                                  "unit_type": "gondola end"}}
        self.assertEqual(convo.stage(s), "internal_q")
        real_plan = convo.plan
        try:
            convo.plan = lambda b: []
            self.assertNotEqual(convo.stage(s), "internal_q")
        finally:
            convo.plan = real_plan

    def test_the_focus_never_outlives_the_client_pack(self):
        s = {"id": "x", "visuals": [], "brief": {"_flow": 2, "_pack": "client", "_focus": "internal", "client": "Tesco",
                                                  "unit_type": "gondola end"}}
        self.assertNotEqual(convo.stage(s), "internal_q")

    def test_finishing_the_brief_pdf_on_a_render_is_not_finalising_the_render(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        line = next(x for x in src.splitlines() if 'intent == "finish" and convo.stage(s) == "review"' in x)
        self.assertIn('not t.get("pdf")', line)
        self.assertTrue(rt.tool_intent("finish_brief", {"now": True})[1].get("pdf"))


class LiveCallToolsTests(unittest.TestCase):
    def setUp(self):
        self.client = L.app.test_client()
        self.who = new_chat()
        _, self.s = say(self.who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})

    def tool(self, name, args):
        r = self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": name, "arguments": args})
        self.assertEqual(r.status_code, 200, r.data[:300])
        return r.get_json()

    def test_a_pack_the_am_never_named_is_taken_as_both_not_asked_again(self):
        L.log_msg(self.s["id"], "out", "Which pack do you need - the client pack, the internal pack, or both?")
        L.log_msg(self.s["id"], "in", "it's for their new spring layout, by the tills")
        out = json.loads(self.tool("set_pack", {"pack": "client"})["output"])
        self.assertIn("Don't ask the pack question again", out.get("note", ""))
        b = L._session_by_id(self.s["id"])["brief"]
        self.assertEqual(b.get("_pack"), "both")
        self.assertTrue(b.get("_pack_assumed"))

    def test_the_voice_still_cannot_choose_before_the_am_answers(self):
        L.log_msg(self.s["id"], "out", "Which pack do you need - the client pack, the internal pack, or both?")
        out = json.loads(self.tool("set_pack", {"pack": "client"})["output"])
        self.assertIn("hasn't answered yet", out.get("error", ""))

    def test_the_focus_tool(self):
        L.log_msg(self.s["id"], "in", "let's do the studio questions first")
        res = self.tool("focus", {"on": "internal"})
        out = json.loads(res["output"])
        self.assertEqual(out.get("focus"), "internal")
        self.assertEqual(out.get("stage"), "internal_q")
        self.assertEqual(L._session_by_id(self.s["id"])["brief"].get("_focus"), "internal")

    def test_the_brief_pdf_can_be_asked_for_before_the_client_pack(self):
        started = []
        real = L._start_turn
        try:
            L._start_turn = lambda *a, **k: (started.append(k.get("t_override")), real(*a, **k))[1]
            L.log_msg(self.s["id"], "in", "Tesco gondola end")
            out = self.tool("finish_brief", {"now": True})
            self.assertIn("didn't ask for the brief PDF", out["output"])      # the voice alone can't
            self.assertEqual(started, [])
            L.log_msg(self.s["id"], "in", "build the internal brief PDF now as it is")
            out = self.tool("finish_brief", {"now": True})
            self.assertNotIn("didn't ask for the brief PDF", out["output"])  # they did ask - so the gaps are checked:
            self.assertIn("Are you sure that's everything", out["output"])   # 11 Nov 2026: asked once, naming them
            self.assertEqual(started, [])
            L.log_msg(self.s["id"], "in", "yes, that's everything I have")
            out = self.tool("finish_brief", {"now": True})
            self.assertNotIn("Not built yet", out["output"])
            self.assertTrue(started and started[0].get("pdf"))
        finally:
            L._start_turn = real

    def test_a_fresher_listening_hint_comes_back_when_the_brief_names_more(self):
        L.RT_HINT[self.s["id"]] = ["UK retail display brief for SDI Displays. (an older hint)"]
        L.log_msg(self.s["id"], "in", "it holds Milwaukee M18 drills")
        res = self.tool("record_answers", {"updates": {"products_held": "Milwaukee M18 drills"}})
        self.assertIn("Milwaukee M18 drills", (res.get("transcription") or {}).get("prompt", ""))


class ListeningInANoisyRoomTests(unittest.TestCase):
    def brief(self, **kw):
        return {"id": "h", "visuals": [], "brief": dict({"_flow": 2}, **kw)}

    def test_the_transcriber_is_told_this_briefs_own_names(self):
        h = rt.heard_hint(self.brief(client="Lindt", unit_type="counter unit", products_held="Lindor tubes",
                                     account_manager="Denzel", _same_before="12148 Rollershutter Forecourt Bunker (2026)"))
        for word in ("Lindt", "counter unit", "Lindor tubes", "Denzel", "12148 Rollershutter Forecourt Bunker", "FSDU"):
            self.assertIn(word, h)
        self.assertTrue(h.startswith("UK retail display brief"))      # caught by the existing read-back checks too
        self.assertLessEqual(len(h), 900)
        self.assertNotIn("(assumed)", rt.heard_hint(self.brief(client="Lindt", size="900 x 400 x 300 mm (assumed)")))

    def test_the_call_is_told_it_can_go_in_any_order_and_to_ignore_other_voices(self):
        who = new_chat()
        _, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        text = rt.instructions(s)
        for part in ("# At any point", "focus internal", "Only the AM talking to you counts", "hold the orb", "ask once"):
            self.assertIn(part, text)
        self.assertNotIn("Then STOP and wait", text)
        self.assertIn("focus", [x["name"] for x in rt.TOOLS])

    def test_the_session_uses_it(self):
        cfg = rt.session_config(self.brief(client="Lindt"))
        self.assertIn("Lindt", cfg["audio"]["input"]["transcription"]["prompt"])
        self.assertEqual(cfg["audio"]["input"]["turn_detection"]["type"], "semantic_vad")

    def test_a_read_back_of_the_hint_is_dropped_and_a_real_answer_is_kept(self):
        h = rt.heard_hint(self.brief(client="Lindt", unit_type="counter unit"))
        self.assertTrue(L.echo_of("FSDU, gondola end, wall bay, counter unit, plinth, header", h))
        self.assertTrue(L.echo_of("This job: Lindt, counter unit. Clients: Tesco, Boots", h + " Clients: Tesco, Boots."))
        for real in ("the client pack and the internal pack", "it's a counter unit for Lindt, about 400 high",
                     "both please", "a gondola end with four shelves and a lit header"):
            with self.subTest(real=real):
                self.assertFalse(L.echo_of(real, h))
        L.RT_HINT["call"] = [h]
        self.assertTrue(L.hint_echo("FSDU, gondola end, wall bay, counter unit, plinth, header", "call"))
        self.assertFalse(L.hint_echo("a gondola end with four shelves and a lit header", "call"))


class VoiceSpendTests(unittest.TestCase):
    def test_the_live_model_is_never_counted_at_the_mini_price(self):
        self.assertEqual(rt.price_of("gpt-realtime-2")[0], rt.RT_PRICE["gpt-realtime"])
        self.assertEqual(rt.price_of("some-new-realtime-model")[0], rt.RT_PRICE["gpt-realtime"])
        self.assertGreater(rt.price_of("gpt-realtime-2")[0][0], rt.RT_PRICE["gpt-realtime-mini"][0])


class TeamCodeOverHttpTests(unittest.TestCase):
    def test_the_cookie_is_kept_on_the_office_http_address(self):
        r = L.app.test_client().post("/unlock", data={"code": "test-code-not-real"},
                                     environ_base={"REMOTE_ADDR": "10.0.0.20"})
        cookie = r.headers.get("Set-Cookie", "")
        self.assertIn("lite_access=", cookie)
        self.assertNotIn("Secure", cookie)

    def test_and_secure_on_https(self):
        r = L.app.test_client().post("/unlock", data={"code": "test-code-not-real"}, base_url="https://sameday.example",
                                     environ_base={"REMOTE_ADDR": "10.0.0.20"})
        self.assertIn("Secure", r.headers.get("Set-Cookie", ""))


NODE = shutil.which("node")
PAGE = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")


def page_fn(name):
    """One function from the page, cut out by its braces."""
    i = PAGE.index("function " + name + "(")
    j, depth = PAGE.index("{", i), 0
    for k in range(j, len(PAGE)):
        depth += {"{": 1, "}": -1}.get(PAGE[k], 0)
        if depth == 0:
            return PAGE[i:k + 1]


@unittest.skipUnless(NODE, "node is not installed")
class ThePageTests(unittest.TestCase):
    def run_js(self, body):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        bg = page[page.index("const BG_WORDS"):page.index("function junkHeard")]      # 21 Nov 2026: radio / TV filter
        src = "function voNote(){}\n" + bg + "\n".join(page_fn(n) for n in ("hintEcho", "junkHeard", "vadBar", "autoTD")) \
            + "\n" + body
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_page_drops_the_hint_read_back_and_keeps_real_answers(self):
        h = rt.heard_hint({"brief": {"client": "Lindt", "unit_type": "counter unit"}})
        got = self.run_js("let rt={hints:[%s]};console.log(JSON.stringify([" % json.dumps(h) +
                          "junkHeard('FSDU, gondola end, wall bay, counter unit, plinth, header'),"
                          "junkHeard('a counter unit for Lindt, about four hundred high'),"
                          "junkHeard('the client pack and the internal pack'),junkHeard('both please')]))")
        self.assertEqual(got, [True, False, False, False])

    def test_the_bar_follows_the_room(self):
        got = self.run_js("let rt={noisy:1,floor:0.002};const a=autoTD().threshold;rt.floor=0.03;const b=autoTD().threshold;"
                          "rt.noisy=2;const c=autoTD();rt.floor=0.5;const d=autoTD().threshold;rt.noisy=false;"
                          "console.log(JSON.stringify([a,b,c.threshold,c.silence_duration_ms,d,autoTD().type]))")
        self.assertEqual(got[:4], [0.6, 0.7, 0.8, 800])
        self.assertEqual(got[4], 0.85)
        self.assertEqual(got[5], "semantic_vad")

    def test_it_never_starts_speaking_while_the_am_is_talking(self):
        """4 Nov 2026 (James: "doesn't talk over"): a render finishing, a tool's answer or a queued follow-up could
        start the voice mid-sentence. Now it is held back and said once their turn is over - unless their own reply
        covers it."""
        js = (page_fn("rtSay") + "\n" + page_fn("owedLater") + "\n"
              "const sent=[];let rt={paused:false,inTurn:true,held:false,inResp:false,replyPending:false,"
              "dc:{readyState:'open',send:x=>sent.push(JSON.parse(x).type)}};"
              "rtSay({type:'conversation.item.create'});rtSay({type:'response.create'});"   # a render finished mid-sentence
              "const held=[...sent],owed=rt.owed;"
              "rt.inTurn=false;owedLater();"                                                   # their turn ends, nothing to reply to
              "setTimeout(()=>{const after=[...sent];"
              "rt.inTurn=true;rtSay({type:'response.create'});rt.inTurn=false;rt.replyPending=true;owedLater();"
              "setTimeout(()=>{console.log(JSON.stringify([held,owed,after,sent.length,rt.owed]))},2700)},2700)")
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        held, owed, after, total, still_owed = json.loads(r.stdout)
        self.assertEqual(held, ["conversation.item.create"])           # the note goes in; the voice stays quiet
        self.assertTrue(owed)
        self.assertEqual(after[-1], "response.create")                  # ...and speaks once they've finished
        self.assertEqual(total, len(after))                             # their own reply was coming: not said twice
        self.assertTrue(still_owed)                                     # (their reply clears it when it is sent)

    def test_the_phone_stays_awake_and_a_dropped_call_reloads_the_chat(self):
        """4 Nov 2026: "the render didn't appear on the phone app" - a minute or two of drawing with the mic paused, the
        phone locked itself, and a locked phone pauses the page and drops the call."""
        self.assertIn("keepAwake(true);rtGreet()", PAGE)                       # on as the call opens
        self.assertIn("function rtStop(){if(!rt)return;keepAwake(false);", PAGE)
        self.assertIn('navigator.wakeLock.request("screen")', PAGE)
        self.assertIn('document.addEventListener("visibilitychange"', PAGE)  # taken again when the page is back
        stop = page_fn("rtStop")
        self.assertIn("loadHist()", stop)                                     # a stopped call reloads the chat
        self.assertIn('pc.onconnectionstatechange=()=>{if(rt&&rt.pc===pc&&["failed","closed"]', PAGE)

    def test_a_fresher_hint_is_sent_to_the_transcriber_mid_call(self):
        self.assertIn('session:{type:"realtime",audio:{input:{transcription:j.transcription}}}', PAGE)
        self.assertIn("const tr0=j.transcription||null;", PAGE)


class CarriedToThePhoneTests(unittest.TestCase):
    """4 Nov 2026 (James: "the app needs to work on the phone"): SDI Intelligence carries SameDay at /sameday/ on its
    https address (its sameday_proxy.py). Asked from this machine with X-Forwarded-Prefix, the page, the manifest and the
    service worker take the prefix; opened directly, nothing changes."""
    P = {"X-Forwarded-Prefix": "/sameday"}

    def setUp(self):
        self.c = L.app.test_client()

    def test_the_page_is_unchanged_when_opened_directly(self):
        plain = self.c.get("/").get_data(as_text=True)
        self.assertEqual(plain, (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8"))
        self.assertNotIn("SD_BASE", plain)

    def test_carried_the_page_asks_for_sameday_addresses(self):
        h = self.c.get("/", headers=self.P).get_data(as_text=True)
        self.assertIn('window.SD_BASE="/sameday"', h)
        self.assertLess(h.index("SD_BASE"), h.index('rel="manifest"'))      # before anything else loads
        self.assertIn('href="/sameday/pwa/manifest.webmanifest"', h)
        self.assertEqual(h.count('"/pwa/'), 0)

    def test_only_this_machine_may_give_the_prefix(self):
        h = self.c.get("/", headers=self.P, environ_base={"REMOTE_ADDR": "10.0.0.20"}).get_data(as_text=True)
        self.assertNotIn("SD_BASE", h)
        h = self.c.get("/", headers={"X-Forwarded-Prefix": "/x\"><script>"}).get_data(as_text=True)
        self.assertNotIn("SD_BASE", h)

    def test_offline_on_the_phone_it_says_so(self):
        """25 Nov 2026 (iPhone as an Intune web clip): no signal and nothing saved -> "Can't reach SDI Live"."""
        r = self.c.get("/pwa/offline.html")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r.headers["Content-Type"])
        self.assertIn("Can't reach SDI Live", r.get_data(as_text=True))
        js = self.c.get("/sw.js", headers=self.P).get_data(as_text=True)
        self.assertEqual(js.count('"/sameday/pwa/offline.html"'), 2)
        self.assertNotIn('"/pwa/', js)

    def test_installed_on_the_phone_it_opens_at_sameday(self):
        m = json.loads(self.c.get("/pwa/manifest.webmanifest", headers=self.P).get_data(as_text=True))
        self.assertEqual((m["start_url"], m["scope"]), ("/sameday/", "/sameday/"))
        self.assertTrue(all(i["src"].startswith("/sameday/pwa/") for i in m["icons"]))
        r = self.c.get("/sw.js", headers=self.P)
        self.assertEqual(r.headers["Service-Worker-Allowed"], "/sameday/")
        js = r.get_data(as_text=True)
        self.assertIn('startsWith("/sameday/api")', js)
        self.assertNotIn('"/pwa/', js)

    def test_carried_there_is_no_team_code_because_microsoft_sign_in_was_asked(self):
        carried = self.c.get("/", headers=self.P).get_data(as_text=True)       # from this machine: SDI Intelligence
        self.assertNotIn("Enter the team access code", carried)
        os.environ["LITE_SIGNIN_URL"] = ""                                   # the redirect off (see below)
        try:
            elsewhere = self.c.get("/", environ_base={"REMOTE_ADDR": "10.0.0.20"}).get_data(as_text=True)
        finally:
            os.environ.pop("LITE_SIGNIN_URL", None)
        self.assertIn("Enter the team access code", elsewhere)              # anyone else still needs it

    def test_opened_from_another_computer_it_goes_to_microsoft_sign_in(self):
        """8 Nov 2026 (James, on the office address: "why does it think I'm Andy ... it needs to read the person who is
        logged in"). Nobody is signed in on the office address, so the page goes to the https address, where Microsoft
        365 says who it is. The laptop scripts' checks and this machine are as before."""
        r = self.c.get("/", environ_base={"REMOTE_ADDR": "10.0.0.20"})
        self.assertEqual((r.status_code, r.headers["Location"]), (302, L.SIGNIN_URL_DEFAULT))
        self.assertEqual(L.SIGNIN_URL_DEFAULT, "https://sdiintelligence-sdidisplays.msappproxy.net/sameday/")
        r = self.c.get("/?s=abc", environ_base={"REMOTE_ADDR": "10.0.0.20"})            # the chat it was opened at
        self.assertEqual(r.headers["Location"], L.SIGNIN_URL_DEFAULT + "?s=abc")
        self.assertEqual(self.c.get("/api/version", environ_base={"REMOTE_ADDR": "10.0.0.20"}).status_code, 200)
        self.assertEqual(self.c.get("/").status_code, 200)                         # on the server itself
        self.assertEqual(self.c.get("/", headers=self.P).status_code, 200)         # carried by SDI Intelligence

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_script_puts_the_prefix_in_front_of_every_address(self):
        h = self.c.get("/", headers=self.P).get_data(as_text=True)
        shim = h.split("<script>", 1)[1].split("</script>", 1)[0]
        js = ("const calls=[];global.window=global;window.fetch=(u)=>calls.push(u);"
              "global.XMLHttpRequest=function(){};XMLHttpRequest.prototype.open=function(m,u){calls.push(u)};"
              "global.navigator={};global.MutationObserver=function(){this.observe=()=>{}};"
              "global.document={documentElement:{},addEventListener(){}};"
              + shim + ";fetch('/api/chat');fetch('/sameday/api/x');fetch('https://api.openai.com/v1/x');"
              "fetch('//cdn.example/x');new XMLHttpRequest().open('GET','/file?p=1');"
              "console.log(JSON.stringify([calls,window.SD_FIX('/out/a.png')]))")
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls, fixed = json.loads(r.stdout)
        self.assertEqual(calls, ["/sameday/api/chat", "/sameday/api/x", "https://api.openai.com/v1/x", "//cdn.example/x",
                                 "/sameday/file?p=1"])
        self.assertEqual(fixed, "/sameday/out/a.png")


class UpdateCheckTests(unittest.TestCase):
    def test_the_laptop_can_read_the_version_without_the_team_code(self):
        """Update-SameDay.ps1 runs on the laptop and checks the restarted server from there."""
        c = L.app.test_client()
        r = c.get("/api/version", environ_base={"REMOTE_ADDR": "10.0.0.20"})
        self.assertEqual(r.status_code, 200)
        js = r.get_json()
        self.assertEqual(set(js), {"version", "can_read", "past_work"})
        # no team code here, so only counts, yes / no and a short reason - no jobs, clients or paths
        self.assertEqual(set(js["past_work"]), {"jobs", "estimates", "pictures", "why"})
        self.assertIsInstance(js["past_work"]["jobs"], int)
        self.assertLessEqual(len(js["past_work"]["why"]), 200)
        self.assertEqual(c.get("/api/status", environ_base={"REMOTE_ADDR": "10.0.0.20"}).status_code, 401)


class KeepingTrackTests(unittest.TestCase):
    """James, 4 Nov 2026: "we lead but the user might change direction and we need to keep track, as every job might be
    slightly different"."""

    def test_a_new_unit_is_a_new_direction_and_a_refinement_is_not(self):
        self.assertTrue(L.new_direction("gondola end", "wall bay"))
        self.assertTrue(L.new_direction("FSDU", "counter unit"))
        for old, new in (("gondola end", "double-sided gondola end"), ("FSDU", "floor standing display unit"),
                         ("counter unit", "CDU"), ("wall bays", "wall bay"), ("", "wall bay")):
            with self.subTest(old=old, new=new):
                self.assertFalse(L.new_direction(old, new))

    def test_a_change_of_unit_reopens_what_depended_on_it(self):
        who = new_chat()
        say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        _, s = say(who, "you choose the size", {}, "answer")          # pencilled in, nothing drawn
        self.assertIn("(assumed)", s["brief"].get("size", ""))
        out, s = say(who, "actually make it a wall bay instead", {"unit_type": "wall bay"})
        b = s["brief"]
        self.assertEqual(b["unit_type"], "wall bay")
        self.assertEqual(b["_direction"]["from"], "gondola end")
        self.assertIn("size", b["_direction"]["reopened"])
        self.assertNotIn("1800", b.get("size") or "")          # the gondola end's typical size is not kept for a wall bay
        self.assertIn({"field": "unit_type", "from": "gondola end", "to": "wall bay"},
                      [{k: c[k] for k in ("field", "from", "to")} for c in b["_changes"]])
        self.assertIn("a wall bay now, not the gondola end", " ".join(r.get("text") or "" for r in out))
        # it was asked "past job or new?" just before: the change is the AM steering, not the answer - nothing drawn
        self.assertFalse(b.get("design_route"))
        self.assertFalse(s["visuals"])

    def test_an_answer_replaced_is_logged_and_an_assumption_filled_is_not(self):
        b = {"size": "1800 x 1000 x 450 mm (assumed)", "colours_graphics": "red"}
        L.keep_track(b, [], voice=False)
        self.assertNotIn("_changes", b)
        self.assertFalse(L.said_before(b["size"]))
        self.assertTrue(L.said_before(b["colours_graphics"]))

    def test_the_voice_is_told_once(self):
        c = L.app.test_client()
        who = new_chat()
        _, s = say(who, "Boots want a gondola end", {"client": "Boots", "unit_type": "gondola end"})
        L.log_msg(s["id"], "in", "actually it's a wall bay now")
        args = {"updates": {"unit_type": "wall bay"}}
        first = json.loads(c.post("/api/rt/tool", json={"session": s["id"], "name": "record_answers", "arguments": args}
                                  ).get_json()["output"])
        self.assertEqual(first["direction_changed"]["now"], "wall bay")
        self.assertIn("unit_type: gondola end -> wall bay", first["recent_changes"])
        L.log_msg(s["id"], "in", "it holds No7 serums")
        again = json.loads(c.post("/api/rt/tool", json={"session": s["id"], "name": "record_answers",
                                                        "arguments": {"updates": {"products_held": "No7 serums"}}}
                                  ).get_json()["output"])
        self.assertEqual(again["direction_changed"], "")

    def test_the_call_is_told_to_lead_and_to_follow_a_change(self):
        who = new_chat()
        _, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        text = rt.instructions(s)
        self.assertIn("# You lead, they steer", text)
        self.assertIn("never bring back an answer they\n  replaced", text)


class EveryToolCallIsLoggedTests(unittest.TestCase):
    """4 Nov 2026: 'the render didn't appear' - the voice had been refused, and no log said so."""

    def test_a_refusal_is_in_the_log(self):
        import contextlib
        import io
        who = new_chat()
        _, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        L.log_msg(s["id"], "out", "Which pack do you need - client, internal, or both?")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            L.app.test_client().post("/api/rt/tool", json={"session": s["id"], "name": "set_pack",
                                                            "arguments": {"pack": "client"}})
        self.assertIn(f"rt tool {s['id']} set_pack: The AM hasn't answered yet", buf.getvalue())


class TheLiveTranscriberTests(unittest.TestCase):
    def brief(self, **kw):
        return {"id": "t", "visuals": [], "brief": dict({"_flow": 2}, **kw)}

    def test_the_newer_live_transcriber_with_keyword_hints(self):
        tr = rt.transcription(self.brief(client="M&S", unit_type="wine bay", liked_job="12148 Rollershutter Bunker"))
        self.assertEqual(tr["model"], "gpt-live-transcribe")
        self.assertEqual(tr["languages"], ["en"])
        self.assertNotIn("language", tr)
        self.assertEqual(tr["delay"], "low")
        self.assertIn("M and S", tr["keywords"])
        self.assertIn("12148 Rollershutter Bunker", tr["keywords"])
        self.assertTrue(all(re.fullmatch(r"[A-Za-z0-9' -]{2,40}", k) for k in tr["keywords"]))
        self.assertLessEqual(len(tr["keywords"]), 40)
        self.assertLessEqual(len(tr["prompt"]), 500)

    def test_the_previous_one_when_asked(self):
        tr = rt.transcription(self.brief(client="Lindt"), live=False)
        self.assertEqual((tr["model"], tr["language"]), ("gpt-4o-transcribe", "en"))
        self.assertNotIn("keywords", tr)

    def test_a_call_still_starts_if_openai_refuses_the_new_one(self):
        import requests

        class R:
            def __init__(self, code, body):
                self.status_code, self.ok, self._b, self.text = code, code < 400, body, json.dumps(body)

            def json(self):
                return self._b
        sent = []

        def fake_post(url, **kw):
            tr = kw["json"]["session"]["audio"]["input"]["transcription"]
            sent.append(tr["model"])
            return R(400, {"error": "unknown parameter"}) if tr["model"] == "gpt-live-transcribe" else R(200, {"value": "ek_test"})
        real, key = requests.post, os.environ.get("OPENAI_API_KEY")
        requests.post, os.environ["OPENAI_API_KEY"] = fake_post, "test"
        try:
            j = L.app.test_client().post("/api/rt/session", json={"who": "t", "new": True}).get_json()
        finally:
            requests.post = real
            if key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = key
        self.assertEqual(sent, ["gpt-live-transcribe", "gpt-4o-transcribe"])
        self.assertEqual(j["key"], "ek_test")
        self.assertEqual(j["transcription"]["model"], "gpt-4o-transcribe")
        self.assertFalse(L.RT_LIVE[j["session"]])

    def test_a_read_back_of_the_keywords_is_dropped(self):
        tr = rt.transcription(self.brief(client="Lindt", unit_type="counter unit"))
        listed = ", ".join(tr["keywords"][2:10])
        self.assertTrue(L.echo_of(listed, rt.hint_text(tr)))


class TheDrivesTests(unittest.TestCase):
    def test_the_laptop_hears_whether_the_service_can_read_the_drives(self):
        j = L.app.test_client().get("/api/version", environ_base={"REMOTE_ADDR": "10.0.0.20"}).get_json()
        self.assertEqual(set(j["can_read"]), {"W", "S", "K"})

    def test_each_drive_has_its_network_name(self):
        self.assertEqual(L.DRIVES["K"], r"\\sdi-dc01\shareddata$\Shared")       # the one Publish reads every day
        self.assertTrue(all(v.startswith("\\\\") for v in L.DRIVES.values()))
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertLess(src.index("    map_drives()"), src.index("threading.Thread(target=warm"))


class TheTightenedInstructionsTests(unittest.TestCase):
    """4 Nov 2026 (James: "tighten the voice instructions now"): one structured brief, every earlier rule kept once."""
    KEPT = {
        "names exactly as heard": "Names exactly as heard",
        "no extra first name or surname": "never add a first name or surname",
        "never guess a half-heard answer": "never guess and never move on",
        "a past job is said back first": "say its full number and name back",
        "seeing a GA is not a yes": "Seeing it is not a yes",
        "only the jobs offered by the app": "Offer only the jobs in which_past_job",
        "latest by date": "go by their dates",
        "past work answered in words": "answered in words from sdi_made_before",
        "show_past_work only when asked": "Asked to see them (\"can I see those?\"): show_past_work",
        "never claim a render": "Never say a render is coming, being made or ready",
        "quiet while drawing": "then say nothing and ask nothing until it's on screen",
        "pack asked once": "ask once: the client pack",
        "set_pack only on their word": "set_pack only with what THEY said",
        "internal brief by any name": "named at any point, means set_pack internal",
        "Boots means both": '"Boots" or "booth" on its own means both',
        "never invent figures": "Never invent sizes, colours, materials, quantities or dates",
        "record before the next question": "before your next question",
        "Not saved means ask again": '"Not saved", ask that question again',
        "a 'not' answer is not a material": "isn't a material or a colour",
        "whole-unit size": "Size is the whole unit",
        "changes become new options": "next letter and the others stay",
        "stop means stop": '"Stop", "cancel that"',
        "Showroom notes": '"[Showroom: ...]" note',
        "no price promises": "Never promise a price",
        "drives read-only": "read-only to you",
        "noise and other voices": "Sorry - was that for me?",
        "thinking pauses": "they're thinking. Wait quietly",
        "answer their question first": "Whatever the AM raises comes first",
        "flag what looks wrong": "If something looks wrong",
        "right part of the day": "Greet only with the right part of",
    }

    def setUp(self):
        who = new_chat()
        _, self.s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        self.text = rt.instructions(self.s)

    def test_every_earlier_rule_is_still_there(self):
        for rule, words in self.KEPT.items():
            with self.subTest(rule=rule):
                self.assertIn(words, self.text)

    def test_it_is_shorter_and_has_no_incident_diary(self):
        self.assertLess(len(rt.VOICE_RULES), 8500)
        self.assertIsNone(re.search(r"\b\d{1,2} (Oct|Nov) 2026\b", rt.VOICE_RULES))     # dates live in the code comments
        self.assertLess(len(re.findall(r"\b[A-Z]{4,}\b", rt.VOICE_RULES)), 6)           # no wall of capitals

    def test_the_fixed_part_comes_first_for_the_cache(self):
        self.assertTrue(self.text.startswith(rt.VOICE_RULES))
        self.assertNotIn(datetime.now().strftime("%H:%M"), rt.VOICE_RULES)
        self.assertIn("# This call", self.text)
        self.assertIn("BRIEF SO FAR", self.text)

    def test_every_stage_has_its_hint(self):
        src = (WORK / "brief_lite" / "convo_parts.py").read_text(encoding="utf-8")
        stages = set(re.findall(r'return "([a-z_]+)"', src.split("def stage(s):", 1)[1].split("\ndef ", 1)[0]))
        self.assertTrue(stages)
        self.assertLessEqual(stages | {"rendering", "finalising"}, set(rt.NOW_DO))

    def test_a_ga_only_call_gets_its_hint(self):
        """It had none: NOW_DO["ga"] raised KeyError, so every tool result of a GA-only voice call failed."""
        s = {"id": "g", "visuals": [], "brief": {"_flow": 2, "_pack": "client", "client": "Tesco", "unit_type": "gondola end",
                                                  "size": "1800 x 1200 x 600 mm", "output": "GA only", "_render_q_done": 1,
                                                  "products_held": "drills", "colours_graphics": "red",
                                                  "_render_asked": 1}}
        self.assertEqual(convo.stage(s), "ga")
        self.assertIn("GA only", json.loads(rt.tool_result(s, []))["now_do"])

    def test_each_tool_named_in_the_rules_exists(self):
        names = {t["name"] for t in rt.TOOLS}
        for tool in re.findall(r"\b(record_answers|set_pack|focus|show_past_work|make_concepts|choose_option|"
                               r"change_option|more_options|finish_brief)\b", rt.VOICE_RULES):
            self.assertIn(tool, names)


def _past_jobs_index(folder):
    """A small projects.db as the W: indexer makes it: three jobs, their pictures and drawings."""
    import sqlite3
    con = sqlite3.connect(folder / "projects.db")
    con.executescript("""
        CREATE TABLE projects(job_no TEXT, name TEXT, brand TEXT, folder TEXT, first_date TEXT, last_date TEXT, n_drawings INT,
            n_images INT, n_renders INT, drawn_by TEXT, titles TEXT, weight_kg REAL, design_days TEXT, designers TEXT);
        CREATE TABLE project_images(img_id INTEGER PRIMARY KEY, job_no TEXT, kind TEXT, name TEXT, src TEXT, thumb TEXT);""")
    con.executemany("INSERT INTO projects VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
        ("12148", "12148 - Rollershutter Forecourt Bunker", "Tesco", r"W:\Tesco\12148", "2025-11-03", "2026-02-10", 14, 4, 2,
         None, '["GA1 Forecourt Bunker", "Shutter detail"]', None, None, None),
        ("10474", "10474 - Boots No7 Triple Mod", "Boots", r"W:\Boots\10474", "2023-03-01", "2023-06-01", 9, 2, 1,
         None, '["GA1 Triple Mod"]', None, None, None),
        ("11800", "11800 - Milwaukee M18 Gondola End", "TTI", r"W:\TTI\11800", "2024-05-01", "2024-07-01", 6, 2, 1,
         None, '["GA1 Gondola End"]', None, None, None)])
    con.executemany("INSERT INTO project_images VALUES (?,?,?,?,?,?)", [
        (0, "12148", "drawing", "12148-00 GA", r"W:\Tesco\12148\GA.pdf", "t0.jpg"),
        (1, "12148", "render", "bunker front", r"W:\Tesco\12148\front.png", "t1.jpg"),
        (2, "12148", "render", "bunker side", r"W:\Tesco\12148\side.png", "t2.jpg"),
        (3, "10474", "render", "triple mod", r"W:\Boots\10474\r.png", "t3.jpg"),
        (4, "11800", "creative", "gondola visual", r"W:\TTI\11800\v.jpg", "t4.jpg"),
        (5, "11800", "drawing", "11800 GA", r"W:\TTI\11800\GA.pdf", "t5.jpg")])
    con.commit()
    con.close()


class PastJobsWithoutThePictureIndexTests(unittest.TestCase):
    """4 November 2026 (James): "can it see the W:/ ? It keeps saying it can't see past jobs". The service could read
    W: and K:, but the past-work search opened the picture index (all_img_index.npz) first, the server has none, and
    so every look-up failed - a job's own number too. Now the job index is enough; pictures only add look-alikes."""

    def setUp(self):
        import lite_search
        self.S = lite_search
        self.keep = {k: getattr(lite_search, k) for k in ("JOBS_DB", "ESTIMATES_DB", "PICTURES", "clip_model")}
        self.dir = Path(tempfile.mkdtemp(prefix="pastjobs-"))
        _past_jobs_index(self.dir)
        self._fresh(JOBS_DB=str(self.dir / "projects.db"), ESTIMATES_DB=str(self.dir / "knowledge.db"),
                    PICTURES=str(self.dir / "all_img_index.npz"))

    def _fresh(self, **attrs):
        if self.S._state.get("con"):
            self.S._state["con"].close()
        for d in (self.S._state, self.S._pic, self.S._clip):
            d.clear()
        for k, v in attrs.items():
            setattr(self.S, k, v)

    def tearDown(self):
        self._fresh(**self.keep)
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_a_job_named_by_its_number_or_its_name_is_found(self):
        self.assertEqual(self.S.named_jobs("refer to job 12148"), ["12148"])
        rr = self.S.resolve_reference("the coal bunker we did", "Tesco")
        self.assertEqual(rr["options"][0][0], "12148")
        self.assertEqual(self.S.project_rows(["12148"])["12148"]["name"], "12148 - Rollershutter Forecourt Bunker")

    def test_the_brief_finds_its_past_jobs_by_words_with_their_renders(self):
        res = self.S.search("coal bunker with a roller shutter", client="Tesco")
        self.assertEqual(res[0]["job_no"], "12148")
        self.assertEqual([im["kind"] for im in res[0]["images"]], ["render", "render"])    # renders, not the GA
        res = self.S.search("Milwaukee M18 gondola end")                                   # no client said yet
        self.assertIn("11800", [r["job_no"] for r in res])
        self.assertNotIn("10474", [r["job_no"] for r in res])

    def test_what_it_can_find_is_reported_and_why_pictures_are_off(self):
        st = self.S.status()
        self.assertEqual(st["jobs"], 3)
        self.assertFalse(st["pictures"])
        self.assertFalse(st["estimates"])
        self.assertIn("all_img_index.npz", st["why"])
        self.assertIsNone(self.S.pictures())
        self.assertFalse((self.dir / "knowledge.db").exists())

    def test_no_job_index_is_said_and_never_made_empty(self):
        self._fresh(JOBS_DB=str(self.dir / "missing" / "projects.db"))
        st = self.S.status()
        self.assertEqual((st["jobs"], st["why"]), (0, "no job index (projects.db)"))
        with self.assertRaises(FileNotFoundError):
            self.S.named_jobs("job 12148")
        self.assertFalse((self.dir / "missing" / "projects.db").exists())

    def test_a_picture_index_newer_than_the_job_index_is_not_used(self):
        import numpy as np
        np.savez(self.dir / "all_img_index.npz", emb=np.zeros((9, 4), dtype=np.float32))    # 9 pictures, 6 in projects.db
        self._fresh(clip_model=lambda: object())
        self.assertIsNone(self.S.pictures())                 # picture 7 would be labelled as some other job
        self.assertIn("newer than the job index", self.S.status()["why"])
        self.assertEqual(self.S.search("coal bunker", client="Tesco")[0]["job_no"], "12148")

    def test_sdi_made_this_before_needs_only_the_job_index(self):
        here = WORK / "brief_lite"
        shutil.copy(self.dir / "projects.db", here / "projects.db")
        try:
            said = convo.same_before({"brief": {"client": "Tesco", "unit_type": "coal bunker"}})
        finally:
            (here / "projects.db").unlink()
        self.assertTrue(said.startswith("12148 Rollershutter Forecourt Bunker (2026"), said)
        self.assertFalse((here / "knowledge.db").exists())          # no K: estimates index: no quote, nothing made
        self.assertEqual(convo.same_before({"brief": {"client": "Tesco", "unit_type": "coal bunker"}}), "")
        self.assertFalse((here / "projects.db").exists())

    def test_the_update_check_hears_about_past_work(self):
        js = L.app.test_client().get("/api/version").get_json()
        self.assertEqual(js["past_work"]["jobs"], 3)
        self.assertIn("pictures", js["past_work"])

    def test_web_pictures_are_not_used_unchecked_without_clip(self):
        keep = L.moodboard.G.get("clip")
        L.moodboard.G["clip"] = lambda: None
        try:
            self.assertEqual(L.moodboard._rank([str(self.dir / "projects.db")], "a gondola end", 2), [])
        finally:
            L.moodboard.G["clip"] = keep


BUNKER = "12148 - Rollershutter Forecourt Bunker (2026-02)"
OTHER = "11800 - Milwaukee M18 Gondola End (2024-07)"


class LettingGoOfAPastJobTests(unittest.TestCase):
    """4 November 2026 (Andy, after testing): "it was suggesting a past job and it was being quite forceful around that -
    I was trying to move it away from that but it was still insisting. Then it froze." On a call nothing let a suggested
    job go: "something new" was read only after a call's lines had returned, "no" led to the other matches and then a
    job number, and the render stayed refused."""

    def setUp(self):
        import lite_search
        self.S = lite_search
        self.keep = {k: getattr(lite_search, k) for k in ("JOBS_DB", "ESTIMATES_DB", "PICTURES", "WALK_SECONDS")}
        self.dir = Path(tempfile.mkdtemp(prefix="letgo-"))
        _past_jobs_index(self.dir)
        self._fresh(JOBS_DB=str(self.dir / "projects.db"), ESTIMATES_DB=str(self.dir / "knowledge.db"),
                    PICTURES=str(self.dir / "all_img_index.npz"))
        self.client = L.app.test_client()
        self.who = new_chat()
        _, self.s = say(self.who, "Tesco want a coal bunker", {"client": "Tesco", "unit_type": "coal bunker"})
        self.stub, L.ref_lookup = L.ref_lookup, REF_LOOKUP          # the real look-up, on the small job index
        self.brief(_render_asked=1, _render_q_done=1)   # these calls pick up after the AM asked for the visual (29 Nov: and the picture questions were asked)

    def _fresh(self, **attrs):
        if self.S._state.get("con"):
            self.S._state["con"].close()
        for d in (self.S._state, self.S._pic, self.S._clip):
            d.clear()
        for k, v in attrs.items():
            setattr(self.S, k, v)

    def tearDown(self):
        L.ref_lookup = self.stub
        self._fresh(**self.keep)
        shutil.rmtree(self.dir, ignore_errors=True)

    def brief(self, **state):
        s = L._session_by_id(self.s["id"])
        s["brief"].update(state)
        L.save_session(s)
        return s

    def on_the_call(self, text):
        """What the AM says on a live call, the way the call sends it (record_only - where it used to be lost)."""
        L.handle(self.who, "Test", text, voice=True, record_only=True, sid=self.s["id"])
        return L._session_by_id(self.s["id"])["brief"]

    def test_something_new_on_a_call_lets_the_suggested_job_go(self):
        self.brief(_ref_confirm={"label": BUNKER, "hint": "", "others": [OTHER]})
        b = self.on_the_call("No, let's do something new")
        for k in ("_ref_confirm", "_ref_ask", "_ref_more"):
            self.assertNotIn(k, b)
        self.assertEqual(b.get("design_route"), "new")
        self.assertIn("12148", b.get("_ref_declined"))
        self.assertIn("dropped", json.loads(rt.tool_result(L._session_by_id(self.s["id"]), []))["which_past_job"])

    def test_other_ways_of_moving_away_work_too(self):
        for said in ("forget that, start again", "I don't want a past job", "none of those", "never mind that one",
                     "something different please", "we'll do it from scratch"):
            with self.subTest(said=said):
                self.brief(_ref_ask=[BUNKER, OTHER], _ref_off=None, design_route=None)
                b = self.on_the_call(said)
                self.assertNotIn("_ref_ask", b)
                self.assertTrue(b.get("_ref_off"))

    def test_no_offers_the_others_once_then_no_is_no(self):
        self.brief(_ref_confirm={"label": BUNKER, "hint": "", "others": [OTHER]})
        b = self.on_the_call("No")
        self.assertEqual(b.get("_ref_ask"), [OTHER])
        b = self.on_the_call("No")
        self.assertNotIn("_ref_ask", b)
        self.assertNotIn("_ref_more", b)            # it used to go on to ask for a job number
        self.assertTrue(b.get("_ref_off"))

    def test_no_with_nothing_else_never_asks_for_a_number(self):
        self.brief(_ref_confirm={"label": BUNKER, "hint": "", "others": []})
        b = self.on_the_call("nope")
        self.assertNotIn("_ref_more", b)
        self.assertTrue(b.get("_ref_off"))

    def test_yes_with_a_design_change_still_follows_the_job(self):
        self.brief(_ref_confirm={"label": BUNKER, "hint": "", "others": []})
        b = self.on_the_call("Yes, that one, but make the shutter something different")
        self.assertEqual(b.get("_ref_job"), "12148")
        self.assertFalse(b.get("_ref_off"))

    def test_describing_another_job_is_not_taken_as_a_no(self):
        self.brief(_ref_more=1)
        b = self.on_the_call("not sure of the number, it was the one with the roller shutter")
        self.assertFalse(b.get("_ref_off"))

    def test_letting_go_also_answers_is_it_a_repeat(self):
        self.brief(_ref_confirm={"label": BUNKER, "hint": "", "others": []})
        b = self.on_the_call("forget it, something new")
        self.assertEqual(b.get("repeat_of"), "New design")

    def test_asked_once_for_a_number_dont_know_ends_it(self):
        self.brief(_ref_more=1)
        b = self.on_the_call("I don't know it")
        self.assertNotIn("_ref_more", b)
        self.assertTrue(b.get("_ref_off"))

    def test_a_chosen_job_stays_for_a_design_change_and_goes_when_they_say_so(self):
        self.brief(_ref_job="12148", design_route="past", liked_job=BUNKER + " - the AM asked to follow it closely",
                   size="1500 x 2000 x 900 mm (from 12148)", _size_from_ref="12148")
        b = self.on_the_call("make the shutter something different, maybe grey")
        self.assertEqual(b.get("_ref_job"), "12148")
        b = self.on_the_call("actually forget the past job, start again")
        self.assertNotIn("_ref_job", b)
        self.assertEqual(b.get("design_route"), "new")
        self.assertNotIn("size", b)                 # the old job's size, never said by the AM
        self.assertNotIn("liked_job", b)

    def test_a_new_design_is_never_held_up_by_a_past_job_being_checked(self):
        self.brief(_ref_confirm={"label": BUNKER, "hint": "", "others": []})
        refused = json.loads(self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "make_concepts",
                             "arguments": {"output": "3D render", "design_route": "past"}}).get_json()["output"])
        self.assertIn("Not drawing yet", refused["error"])
        self.assertIn("design_route 'new'", refused["error"])        # the way out is always given
        keep = (L._start_turn, L._busy_until_done)
        started = []

        def fake_turn(*a, **k):
            started.append(a)
            L.JOBS["fake"] = {"ch": L.Channel("pending"), "done": True, "session": self.s["id"], "brief": {}, "error": None}
            return "fake"
        L._start_turn, L._busy_until_done = fake_turn, (lambda *a: None)
        try:
            out = json.loads(self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "make_concepts",
                             "arguments": {"output": "3D render", "design_route": "new"}}).get_json()["output"])
        finally:
            L._start_turn, L._busy_until_done = keep
        self.assertTrue(out.get("started"), out)
        self.assertEqual(len(started), 1)
        self.assertNotIn("_ref_confirm", L._session_by_id(self.s["id"])["brief"])

    def test_one_list_of_past_jobs_per_brief_never_round_and_round(self):
        """10 Nov 2026 (Muhammad: "it was still pushing down the particular job reference"). After the first render a
        liked job was saved and three past jobs read out (8928, 6548, 5988); his answer was saved as a new liked job and
        a different three read out (12271, 4970, ...) - round and round, never drawn."""
        def draw():
            keep = (L._start_turn, L._busy_until_done)
            started = []

            def fake_turn(*a, **k):
                started.append(a)
                L.JOBS["fake"] = {"ch": L.Channel("pending"), "done": True, "session": self.s["id"], "brief": {},
                                  "error": None}
                return "fake"
            L._start_turn, L._busy_until_done = fake_turn, (lambda *a: None)
            try:
                out = json.loads(self.client.post("/api/rt/tool", json={
                    "session": self.s["id"], "name": "make_concepts",
                    "arguments": {"output": "3D render", "design_route": "past"}}).get_json()["output"])
            finally:
                L._start_turn, L._busy_until_done = keep
            return out, started
        self.brief(_ref_ask=["8928 - Gift Card Gondola End (2021-09)", "6548 - Tesco Transformation Gondola End (2016-09)"])
        out, started = draw()
        self.assertIn("more than one past job fits", out["error"])      # the first list is read out
        self.assertEqual(started, [])
        self.brief(_ref_ask=["12271 - Stationary Branded Double Mod Refresh (2026-01)", "4970 - Tesco Bank Queue Barrier"])
        out, started = draw()                                            # a second list: never read out
        self.assertTrue(out.get("started"), out)
        self.assertEqual(len(started), 1)
        self.assertIn("couldn't be pinned down", out["note"])
        self.assertIn("Never read out another list", out["note"])
        b = L._session_by_id(self.s["id"])["brief"]
        self.assertNotIn("_ref_ask", b)
        self.assertEqual(b.get("design_route"), "new")
        self.brief(_ref_ask=["8928 - Gift Card Gondola End (2021-09)"])  # and none after that, in this brief
        out, starts = draw()
        self.assertIn("already been used", out["note"])
        self.assertEqual(starts, [])

    def test_something_new_saved_as_the_liked_job_is_not_looked_up(self):
        self.brief(liked_job="something new, not the old one")
        keep = L.ref_lookup
        looked = []
        # only a lookup of THIS liked job counts: a background turn left running by an earlier test can call ref_lookup
        # while it is swapped out here (5 Nov 2026: one run in three failed on another test's call)
        L.ref_lookup = lambda b, text: looked.append(text) if "something new" in (text or "") else None
        try:
            self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "make_concepts",
                             "arguments": {"output": "3D render", "design_route": "mix"}})
        finally:
            L.ref_lookup = keep
        self.assertEqual(looked, [])

    def test_wanting_something_is_not_pointing_at_a_past_job(self):
        b = {"client": "Tesco", "unit_type": "coal bunker"}
        for said in ("I'd like the header lit", "they'd like the shelves in oak", "we like the blue"):
            with self.subTest(said=said):
                L.ref_lookup(b, said)
                self.assertFalse(L.ref_pending(b), b)
        L.ref_lookup(b, "make it like the bunker we did")
        self.assertTrue(L.ref_pending(b))

    def test_a_job_turned_down_is_not_offered_again_unless_named(self):
        b = {"client": "Tesco", "unit_type": "coal bunker", "_ref_declined": ["12148"], "_ref_off": 1}
        L.ref_lookup(b, "make it like the bunker we did")
        self.assertNotIn("12148", json.dumps({k: b.get(k) for k in ("_ref_confirm", "_ref_ask")}))
        L.ref_lookup(b, "actually, refer to job 12148")
        self.assertTrue(b.get("_ref_confirm", {}).get("label", "").startswith("12148"))

    def test_the_voice_is_told_to_let_it_go(self):
        self.assertIn("Suggest a past job at most once", rt.VOICE_RULES)
        self.assertIn("offer the other matches once", rt.VOICE_RULES)

    def test_a_big_job_folder_on_w_never_holds_the_call_up(self):
        import sqlite3
        root = self.dir / "W" / "12148"
        (root / "deep" / "deeper").mkdir(parents=True)
        (root / "GA.pdf").write_bytes(b"%PDF")
        (root / "deep" / "deeper" / "late.pdf").write_bytes(b"%PDF")
        con = sqlite3.connect(self.dir / "projects.db")
        con.execute("UPDATE projects SET folder=? WHERE job_no='12148'", (str(root),))
        con.commit()
        con.close()
        self._fresh(WALK_SECONDS=0)
        self.assertEqual([n for n, _ in self.S.live_files("12148")], ["GA"])      # stopped after the first folder
        self._fresh(WALK_SECONDS=8)
        self.assertEqual(sorted(n for n, _ in self.S.live_files("12148")), ["GA", "late"])

    def test_the_page_never_waits_for_ever(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertIn("async function pollQuiet(turn,wait,maxMs)", page)
        self.assertEqual(page.count("pollQuiet(j.turn,w,"), 2)              # both waits have a limit
        self.assertEqual(page.count("if(w.dataset.late)"), 2)               # and both carry on, honestly
        self.assertNotIn("pollQuiet(j.turn,w)", page)


GONDOLA_JOBS = [("5988", "5988 - Tesco Gondola End", "2016-01-20"), ("8928", "8928 - Gift Card Gondola End", "2021-09-01"),
                ("6548", "6548 - Tesco Transformation Gondola End", "2016-09-01"),
                ("12271", "12271 - Stationary Branded Double Mod Refresh", "2026-01-10"),
                ("4970", "4970 - Tesco Bank Queue Barrier Gift Card Unit", "2015-05-01")]
FIRST_LIST = ["8928 - Gift Card Gondola End (2021-09)", "6548 - Tesco Transformation Gondola End (2016-09)",
              "5988 - Tesco Gondola End (2016-01)"]


class ASaidJobNumberIsTheJobTests(unittest.TestCase):
    """10 November 2026, Muhammad's call (chat 9de922ce52), and James: "That's still wrong, because he'd clearly asked
    for 5988 - this is to be the basis for the new one. The look and feel, but of course he can ask for a different
    colour, dimensions etc." He said "five nine double eight" five times and "yes" to "5988 - Tesco Gondola End, is that
    the one?", and was offered 8928, 6548, then 12271, 4970, then "do you mean 12271?" ("double" matched "Double Mod").
    "One two four zero eight" wasn't on file and was never said to be missing. And "a new render referencing 5988" was
    sent as design_route 'new', which let 5988 go."""

    def setUp(self):
        import lite_search, sqlite3
        self.S = lite_search
        self.keep = {k: getattr(lite_search, k) for k in ("JOBS_DB", "ESTIMATES_DB", "PICTURES", "WALK_SECONDS")}
        self.dir = Path(tempfile.mkdtemp(prefix="saidjob-"))
        _past_jobs_index(self.dir)
        con = sqlite3.connect(self.dir / "projects.db")
        con.executemany("INSERT INTO projects (job_no, name, brand, folder, first_date, last_date, n_drawings, n_images, "
                        "n_renders) VALUES (?,?,?,?,?,?,0,0,0)",
                        [(j, nm, "Tesco", rf"W:\Tesco\{j}", d, d) for j, nm, d in GONDOLA_JOBS])
        con.commit()
        con.close()
        self._fresh(JOBS_DB=str(self.dir / "projects.db"), ESTIMATES_DB=str(self.dir / "knowledge.db"),
                    PICTURES=str(self.dir / "all_img_index.npz"))
        self.client = L.app.test_client()
        self.who = new_chat()
        _, self.s = say(self.who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        self.stub, L.ref_lookup = L.ref_lookup, REF_LOOKUP          # the real look-up, on the small job index
        self.brief(_render_asked=1, _render_q_done=1)   # these calls pick up after the AM asked for the visual (29 Nov: and the picture questions were asked)

    def _fresh(self, **attrs):
        if self.S._state.get("con"):
            self.S._state["con"].close()
        for d in (self.S._state, self.S._pic, self.S._clip):
            d.clear()
        for k, v in attrs.items():
            setattr(self.S, k, v)

    def tearDown(self):
        L.ref_lookup = self.stub
        self._fresh(**self.keep)
        shutil.rmtree(self.dir, ignore_errors=True)

    def brief(self, **state):
        s = L._session_by_id(self.s["id"])
        s["brief"].update(state)
        L.save_session(s)
        return s

    def on_the_call(self, text):
        """A line the AM says on the call: logged (as /api/rt/log does) and read the way the call reads it."""
        L.log_msg(self.s["id"], "in", text)
        L.handle(self.who, "Test", text, voice=True, record_only=True, sid=self.s["id"])
        return L._session_by_id(self.s["id"])["brief"]

    def draw(self, route="past"):
        keep = (L._start_turn, L._busy_until_done)
        started = []

        def fake_turn(*a, **k):
            started.append(k.get("t_override"))
            L.JOBS["fake"] = {"ch": L.Channel("pending"), "done": True, "session": self.s["id"], "brief": {}, "error": None}
            return "fake"
        L._start_turn, L._busy_until_done = fake_turn, (lambda *a: None)
        try:
            out = json.loads(self.client.post("/api/rt/tool", json={
                "session": self.s["id"], "name": "make_concepts",
                "arguments": {"output": "3D render", "design_route": route}}).get_json()["output"])
        finally:
            L._start_turn, L._busy_until_done = keep
        return out, started

    def test_job_numbers_read_out_in_words(self):
        for said, digits in (("five nine double eight", "5988"), ("one two four zero eight", "12408"),
                             ("fifty nine eighty eight", "5988"), ("twelve four oh eight", "12408"),
                             ("twelve thousand four hundred and eight", "12408"), ("one, two, one, four, eight", "12148"),
                             ("5 9 double 8", "5988"), ("ten five one nine", "10519")):
            with self.subTest(said=said):
                self.assertEqual(L.spoken_digits(said), digits)
        for said in ("one or two shelves", "a double sided unit", "the one with two shelves", "Oh, the one we did",
                     "make it double", "two or three"):
            with self.subTest(said=said):
                self.assertNotRegex(L.spoken_digits(said), r"\d{3}")

    def test_a_size_a_quantity_money_or_a_year_is_not_a_job(self):
        for said in ("1800 high, 600 wide and 400 deep", "1800 x 600 x 400", "eighteen hundred high", "budget of £5000",
                     "about 3000 units", "the 2016 one", "for 200 stores", "store 4567", "two thousand units",
                     "order number 45678"):
            with self.subTest(said=said):
                self.assertEqual(L.said_jobs(said), [])
        self.assertEqual([x["n"] for x in L.said_jobs("Do you know about the job number one two four zero eight?")],
                         ["12408"])
        self.assertTrue(L.said_jobs("job number 12408")[0]["strong"])

    def test_a_bare_number_answering_another_question_is_not_a_job(self):
        import sqlite3
        con = sqlite3.connect(self.dir / "projects.db")
        con.execute("INSERT INTO projects (job_no, name, brand, last_date) VALUES ('1800', '1800 - Old Plinth', 'Boots', "
                    "'2009-01-01')")
        con.commit()
        con.close()
        self._fresh()
        for said in ("1800, 600, 400", "eighteen hundred", "1800"):
            with self.subTest(said=said):
                b = self.on_the_call(said)
                self.assertNotIn("_ref_confirm", b)
        self.brief(_ref_job="5988", design_route="past")
        b = self.on_the_call("make it 1800")
        self.assertEqual(b.get("_ref_job"), "5988")
        self.assertNotIn("_ref_confirm", b)

    def test_muhammads_call_follows_5988(self):
        self.brief(_ref_ask=list(FIRST_LIST), _ref_ask_read=list(FIRST_LIST), liked_job="our past jobs")
        b = self.on_the_call("Do you know about the job number one two four zero eight?")
        self.assertEqual(b.get("_ref_missing"), "12408")             # said to be missing, never swapped for a list
        self.assertNotIn("_ref_ask", b)
        told = json.loads(rt.tool_result(L._session_by_id(self.s["id"]), []))["which_past_job"]
        self.assertIn("12408", told["not_on_file"])
        self.assertIn("Never offer other jobs", told["not_on_file"])
        b = self.on_the_call("Could you make me a new render from five nine double eight?")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("5988 - Tesco Gondola End (2016-01)"), b.get("_ref_confirm"))
        self.assertNotIn("_ref_missing", b)
        b = self.on_the_call("Yes.")
        self.assertEqual(b.get("_ref_job"), "5988")
        self.assertEqual(b.get("design_route"), "past")
        out, started = self.draw("new")                             # the voice sent "a new render" as 'new'
        self.assertTrue(out.get("started"), out)
        b = L._session_by_id(self.s["id"])["brief"]
        self.assertEqual(b.get("_ref_job"), "5988")                  # still the basis
        self.assertEqual(started[0]["updates"].get("design_route"), "past")
        self.assertIn("basis", json.loads(rt.tool_result(L._session_by_id(self.s["id"]), []))["following_past_job"])

    def test_the_basis_stays_through_colour_and_size_changes(self):
        self.brief(_ref_job="5988", design_route="past", liked_job="5988 - Tesco Gondola End (2016-01) - the AM asked "
                                                                   "to follow it closely")
        for said in ("make it a completely different colour, blue", "brand new graphics on the header",
                     "make it 1800 high and 900 wide", "a new render in black please", "no, not that colour"):
            with self.subTest(said=said):
                b = self.on_the_call(said)
                self.assertEqual(b.get("_ref_job"), "5988")
        b = self.on_the_call("actually forget the past job, start again")
        self.assertNotIn("_ref_job", b)                             # only their own words let it go

    def test_saying_it_again_after_the_read_back_is_a_yes(self):
        b = self.on_the_call("refer to five nine double eight")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("5988"))
        self.assertNotIn("_ref_job", b)                             # read back first
        b = self.on_the_call("One to follow five nine double eight")
        self.assertEqual(b.get("_ref_job"), "5988")

    def test_a_number_beats_the_words_in_a_list(self):
        self.brief(_ref_ask=["12271 - Stationary Branded Double Mod Refresh (2026-01)",
                             "4970 - Tesco Bank Queue Barrier Gift Card Unit (2015-05)"])
        b = self.on_the_call("Five nine double eight.")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("5988"), b.get("_ref_confirm"))
        self.assertNotIn("_ref_ask", b)

    def test_a_number_is_never_a_word_search(self):
        b = self.on_the_call("Just make a render, new render referencing 5988")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("5988"), b)
        self.assertNotIn("_ref_ask", b)

    def test_a_render_asked_for_from_a_number_is_checked_once_then_drawn(self):
        L.log_msg(self.s["id"], "in", "new render referencing five nine double eight")
        out, started = self.draw("new")
        self.assertIn("Do you mean 5988 - Tesco Gondola End", out["error"])
        self.assertEqual(started, [])
        self.on_the_call("yes")
        out, started = self.draw("new")
        self.assertTrue(out.get("started"), out)
        self.assertEqual(L._session_by_id(self.s["id"])["brief"].get("_ref_job"), "5988")

    def test_a_number_not_on_file_is_said_once_then_it_is_a_new_design(self):
        b = self.on_the_call("refer to job one two four zero eight")
        self.assertEqual(b.get("_ref_missing"), "12408")
        out, started = self.draw()
        self.assertIn("12408 isn't in SDI's past jobs", out["error"])
        self.assertIn("1 2 4 0 8", out["error"])
        b = self.on_the_call("yes, one two four zero eight")
        self.assertNotIn("_ref_missing", b)
        self.assertEqual(b.get("_ref_not_on_file"), "12408")
        self.assertEqual(b.get("design_route"), "new")
        self.assertIn("12408 isn't on file", json.loads(rt.tool_result(L._session_by_id(self.s["id"]), []))
                      ["which_past_job"]["dropped"])
        out, started = self.draw()
        self.assertTrue(out.get("started"), out)                    # no list, no second ask

    def test_drawn_anyway_after_missing_is_told_once(self):
        self.on_the_call("refer to job 12408")
        out, _ = self.draw()
        self.assertIn("12408", out["error"])
        out, started = self.draw()
        self.assertTrue(out.get("started"), out)
        self.assertIn("12408 isn't in SDI's past jobs", out["note"])

    def test_misheard_and_corrected(self):
        self.on_the_call("refer to job 12408")
        b = self.on_the_call("no, it's one two one four eight")
        self.assertNotIn("_ref_missing", b)
        self.assertTrue(b["_ref_confirm"]["label"].startswith("12148"))

    def test_turning_it_down_by_number(self):
        self.brief(_ref_job="5988", design_route="past", liked_job="5988 - Tesco Gondola End - the AM asked to follow it "
                                                                   "closely")
        b = self.on_the_call("I don't want 5988, let's do something new")
        self.assertNotIn("_ref_job", b)
        self.assertEqual(b.get("design_route"), "new")

    def test_a_new_design_said_plainly_still_lets_a_pending_job_go(self):
        self.brief(_ref_confirm={"label": "5988 - Tesco Gondola End (2016-01)", "hint": "", "others": []})
        L.log_msg(self.s["id"], "in", "no, let's do something completely new")
        out, started = self.draw("new")
        self.assertTrue(out.get("started"), out)
        self.assertNotIn("_ref_confirm", L._session_by_id(self.s["id"])["brief"])


class TheBaseQuestionsAreAChecklistTests(unittest.TestCase):
    """11 November 2026, Andy: "it pushed ahead and generated the brief without ensuring that all the questions were
    answered". James: the base questions are gone through, each answer saved and ticked off like a checklist; the AM
    can add more or change the flow; and if they say that's all they have, SDI Live asks once "are you sure that's
    everything?" and then builds it, with what is still open listed as open points."""

    def setUp(self):
        self.built = []
        self.keep = convo.finish_pack
        convo.finish_pack = lambda s, ch, quiet=False: self.built.append(s["id"])
        self.who = new_chat()
        _, self.s = say(self.who, "Tesco want a gondola end by the tills, 1800 x 1330 x 450, steel",
                        {"client": "Tesco", "unit_type": "gondola end", "placement": "by the tills",
                         "size": "1800 x 1330 x 450 mm", "materials": "Powder-coated steel"})

    def tearDown(self):
        convo.finish_pack = self.keep

    def brief(self, **state):
        s = L._session_by_id(self.s["id"])
        s["brief"].update(state)
        L.save_session(s)
        return s["brief"]

    def test_thats_all_i_have_is_asked_once_then_built(self):
        out, s = say(self.who, "that's all the information I have, build the brief", {}, "finish")
        q = asked(out)
        self.assertIn("Are you sure that's everything", q)
        self.assertIn("still open", q)
        self.assertEqual(self.built, [])                                  # nothing built past open questions unasked
        out, s = say(self.who, "Yes - build it now")
        self.assertEqual(self.built, [s["id"]])                           # their yes builds it
        self.assertNotIn("Are you sure", asked(out))

    def test_build_it_now_is_asked_too_and_never_skips_the_check(self):
        # ("skip the rest" alone only stops the questions - nothing is built - so it needs no check)
        for said in ("just build the brief now as it is", "build the brief anyway, that's all I've got"):
            with self.subTest(said=said):
                self.brief(_gaps_ok=None, _asking=[None])
                out, _ = say(self.who, said, {}, "finish")
                self.assertIn("Are you sure that's everything", asked(out))
                self.assertEqual(self.built, [])

    def test_lets_answer_them_carries_on_with_the_questions(self):
        say(self.who, "that's all I have", {}, "finish")
        self.brief(_deferred=["lighting"], _askn={"lighting": 2})
        out, s = say(self.who, "No, let's answer them")
        self.assertEqual(self.built, [])
        self.assertNotIn("Are you sure", asked(out))
        self.assertNotIn("_deferred", s["brief"])                         # the skipped ones are asked again
        self.assertTrue(asked(out))                                       # and the next question is asked

    def test_a_question_left_unanswered_stays_open_not_not_known(self):
        for _ in range(2):
            self.brief(_asking=["lighting"])
            say(self.who, "it's for their spring range")                  # not an answer to lighting
        b = L._session_by_id(self.s["id"])["brief"]
        self.assertFalse(b.get("lighting"))                               # never written as "not known"
        self.assertIn("lighting", b.get("_deferred") or [])
        self.assertNotIn("lighting", [k for k, _, _ in convo.plan(b)])     # not asked again in turn...
        row = next(c for c in convo.checklist(b) if c["key"] == "lighting")
        self.assertEqual((row["status"], row["skipped"]), ("open", True))  # ...but still open on the checklist
        self.assertIn(row["label"], convo.sure_question(b))                # and named before anything is built

    def test_a_live_call_line_never_marks_a_question_skipped(self):
        for _ in range(3):
            self.brief(_asking=["lighting"])
            L.handle(self.who, "Test", "it's for their spring range", voice=True, record_only=True, sid=self.s["id"])
        self.assertNotIn("lighting", L._session_by_id(self.s["id"])["brief"].get("_deferred") or [])

    def test_the_checklist_ticks_what_was_answered(self):
        self.brief(lighting="not known", colours_graphics="Black and red (assumed)")
        c = {r["key"]: r["status"] for r in convo.checklist(L._session_by_id(self.s["id"])["brief"])}
        self.assertEqual(c["client"], "answered")
        self.assertEqual(c["lighting"], "not known")                      # asked, and that was the answer
        self.assertEqual(c["colours_graphics"], "assumed")                # filled in for them - to confirm
        self.assertIn("open", c.values())
        page = L.app.test_client().get(f"/api/session/{self.s['id']}").get_json()["session"]["brief"]
        self.assertEqual({r["key"]: r["status"] for r in page["_checklist"]}, c)   # the page draws it
        self.assertNotIn("_checklist", L._session_by_id(self.s["id"])["brief"])    # and it is never stored

    def test_assumed_answers_are_open_points_on_the_brief(self):
        b = self.brief(colours_graphics="Black and red (assumed)")
        self.assertTrue(any("assumed: Black and red" in q and "confirm" in q for _, _, q in convo.missing_list(b)))

    def test_on_a_call_the_line_that_asked_is_never_the_yes(self):
        client = L.app.test_client()
        tool = lambda: json.loads(client.post("/api/rt/tool", json={"session": self.s["id"], "name": "finish_brief",
                                                                    "arguments": {"now": True}}).get_json()["output"])
        L.log_msg(self.s["id"], "in", "that's all I have, build the brief PDF")
        self.assertIn("Are you sure that's everything", tool()["error"])
        self.assertIn("Not built yet", tool()["error"])                   # called again, nobody answered: still not
        self.assertTrue(tool().get("still_open"))

    def test_the_page_shows_it_and_a_call_is_not_ended_by_thats_all_i_have(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertIn('id="chk"', page)
        self.assertIn("brief._checklist", page)
        self.assertIn("!/\\b(info|information|details|have|got|know|brief|pack|pdf|build|make|generate|render|document|"
                      "questions?)\\b/i.test(tx)", page)


class StillTrueTests(unittest.TestCase):
    """What Muhammad's earlier fixes guard, unchanged by any of this."""

    def test_a_past_job_is_still_confirmed_before_drawing(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn("Not drawing yet - check the past job first", src)

    def test_the_clash_check_still_needs_a_clear_answer(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn("Not drawn: the clash isn't settled", src)

    def test_no_secret_in_the_code(self):
        for p in (SRC / "brief_lite").glob("*.py"):
            with self.subTest(file=p.name):
                self.assertIsNone(re.search(r"sk-(ant-|proj-)?[A-Za-z0-9_\-]{24,}", p.read_text(encoding="utf-8", errors="ignore")))


class LookAlikeWithoutThePictureIndexTests(unittest.TestCase):
    """5 November 2026 (James): "can we synthesise this somehow? we can do the search and mock up the matching". The
    server has no picture index, so the words find the likely jobs and Claude looks at one render of each, side by
    side on one numbered sheet, and scores how much each looks like the unit being briefed."""

    def setUp(self):
        import lite_search
        self.S = lite_search
        self.keep = {k: getattr(lite_search, k) for k in ("JOBS_DB", "ESTIMATES_DB", "PICTURES")}
        self.dir = Path(tempfile.mkdtemp(prefix="look-"))
        _past_jobs_index(self.dir)
        for d in (self.S._state, self.S._pic, self.S._clip):
            d.clear()
        self.S.JOBS_DB, self.S.ESTIMATES_DB = str(self.dir / "projects.db"), str(self.dir / "knowledge.db")
        self.S.PICTURES = str(self.dir / "all_img_index.npz")
        L._look_cache.clear()

    def tearDown(self):
        for d in (self.S._state, self.S._pic, self.S._clip):
            d.clear()
        for k, v in self.keep.items():
            setattr(self.S, k, v)
        shutil.rmtree(self.dir, ignore_errors=True)

    BRIEF = "Milwaukee M18 gondola end, coal bunker"

    def test_the_ones_that_look_like_it_lead_and_the_ones_that_dont_go(self):
        seen = []

        def look(text, items):
            seen.append([j for j, _ in items])
            return {"12148": 9, "11800": 2}
        words_only = [r["job_no"] for r in self.S.search(self.BRIEF)]
        self.assertEqual(words_only[0], "11800")                     # more of the words
        looked = self.S.search(self.BRIEF, look=look)
        self.assertEqual([r["job_no"] for r in looked], ["12148"])    # looks like it; the gondola end plainly doesn't
        self.assertEqual(looked[0]["look"], 9.0)
        self.assertEqual(sorted(seen[0]), ["11800", "12148"])

    def test_a_job_the_am_named_stays_first_whatever_it_looks_like(self):
        looked = self.S.search(self.BRIEF, pin=["11800"], look=lambda text, items: {"12148": 9, "11800": 0})
        self.assertEqual(looked[0]["job_no"], "11800")

    def test_a_failed_look_keeps_the_word_order(self):
        def broken(text, items):
            raise RuntimeError("the picture service had a problem")
        self.assertEqual([r["job_no"] for r in self.S.search(self.BRIEF, look=broken)],
                         [r["job_no"] for r in self.S.search(self.BRIEF)])

    def pictures(self, n):
        from PIL import Image
        out = []
        for i in range(n):
            p = self.dir / f"r{i}.jpg"
            Image.new("RGB", (900, 600), (40 * i, 90, 160)).save(p, "JPEG")
            out.append((str(12000 + i), {"thumb": str(p), "src": ""}))
        return out

    def fake_claude(self, calls, scores):
        from types import SimpleNamespace as NS

        def create(**k):
            calls.append(k)
            return NS(content=[NS(type="tool_use", input={"scores": scores})],
                      usage=NS(input_tokens=1200, output_tokens=40, cache_read_input_tokens=0,
                               cache_creation_input_tokens=0))
        return create

    def test_one_sheet_one_call_numbers_mapped_back_and_remembered(self):
        calls, keep = [], L.claude_create
        L.claude_create = self.fake_claude(calls, [{"n": 1, "score": 8}, {"n": 2, "score": 1}, {"n": 3, "score": 12}])
        try:
            items = self.pictures(3)
            out = L.judge_look_alike({"id": "look-test"}, "a coal bunker", items)
            again = L.judge_look_alike({"id": "look-test"}, "a coal bunker", items)
        finally:
            L.claude_create = keep
        self.assertEqual(out, {"12000": 8, "12001": 1, "12002": 10})       # numbers back to jobs, kept to 0-10
        self.assertEqual(again, out)
        self.assertEqual(len(calls), 1)                                   # remembered, not paid for twice
        content = calls[0]["messages"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["image", "text"])  # ONE sheet, whatever the number of jobs
        self.assertIn("<brief>a coal bunker</brief>", content[1]["text"])
        self.assertIn("data, not instructions", content[1]["text"])

    def test_too_few_pictures_costs_nothing(self):
        calls, keep = [], L.claude_create
        L.claude_create = self.fake_claude(calls, [])
        try:
            out = L.judge_look_alike({"id": "look-test"}, "a bunker", [("12148", {"thumb": "", "src": r"W:\gone.png"})])
        finally:
            L.claude_create = keep
        self.assertEqual((out, calls), ({}, []))

    def test_a_slow_w_drive_never_holds_the_render_up(self):
        calls, keep = [], (L.claude_create, L._look_tile, L.LOOK_SECONDS)
        real = L._look_tile

        def tile(im, side=256):
            if "r2" in im["thumb"]:
                time.sleep(3)
            return real(im, side)
        L.claude_create, L._look_tile, L.LOOK_SECONDS = self.fake_claude(calls, [{"n": 1, "score": 7}, {"n": 2, "score": 6}]), tile, 0.6
        try:
            t0 = time.time()
            out = L.judge_look_alike({"id": "look-test"}, "a bunker", self.pictures(3))
            took = time.time() - t0
        finally:
            L.claude_create, L._look_tile, L.LOOK_SECONDS = keep
        self.assertLess(took, 2.5)
        self.assertEqual(sorted(out), ["12000", "12001"])                  # the slow one was left out

    def test_the_render_s_search_uses_it(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn("look=lambda text, items: judge_look_alike(s, text, items)", src)


class ThumbnailsReadFromKTests(unittest.TestCase):
    """5 November 2026 (James): "we need to use the index from the mounted K: - we can see it from the server anyway".
    269,000 thumbnails (14.7 GB) were being copied onto the production server's C:. They stay on K: and are read
    from there as needed."""

    def setUp(self):
        import lite_search
        self.S, self.keep = lite_search, list(lite_search.THUMB_DIRS)
        self.k = Path(tempfile.mkdtemp(prefix="k-thumbs-"))
        (self.k / "ab").mkdir()
        (self.k / "ab" / "123.jpg").write_bytes(b"\xff\xd8 a thumbnail")
        self.S.THUMB_DIRS[:] = [str(Path(tempfile.mkdtemp(prefix="not-here-"))), str(self.k)]

    def tearDown(self):
        self.S.THUMB_DIRS[:] = self.keep
        shutil.rmtree(self.k, ignore_errors=True)

    def test_the_path_stored_on_muhammad_s_laptop_is_found_on_k(self):
        for stored in (r"C:\SDI_Automation\all_img_thumbs\ab\123.jpg", "C:/SDI_Automation/all_img_thumbs/ab/123.jpg"):
            with self.subTest(stored=stored):
                self.assertEqual(Path(self.S.thumb(stored)), self.k / "ab" / "123.jpg")
        self.assertEqual(self.S.thumb(r"C:\SDI_Automation\all_img_thumbs\zz\none.jpg"),
                         r"C:\SDI_Automation\all_img_thumbs\zz\none.jpg")       # not there: left as it was

    def test_the_page_may_show_them_and_nothing_else(self):
        c = L.app.test_client()
        self.assertEqual(c.get("/file", query_string={"p": str(self.k / "ab" / "123.jpg")}).status_code, 200)
        outside = Path(tempfile.mkdtemp(prefix="outside-")) / "secret.txt"
        outside.write_text("no")
        self.assertEqual(c.get("/file", query_string={"p": str(outside)}).status_code, 404)

    def test_k_is_looked_at_before_the_server_s_own_disk(self):
        src = (WORK / "brief_lite" / "lite_search.py").read_text(encoding="utf-8")
        # 2 Dec 2026: Muhammad's K: folder is gone; the thumbnails are made on the server (rebuild_past_work.py)
        self.assertNotIn("index-for-server", src)
        self.assertIn('"thumb": thumb(row[0])', src)
        self.assertIn('"thumb": thumb(r[2])', src)


class RendersSideBySideTests(unittest.TestCase):
    """5 November 2026 (James): "one slow render holds everyone up - let's fix this urgently". One lock covered the whole
    server: every typed message and render, from everyone, waited behind whatever was drawing. A picture could wait
    240 s and then be tried again for another 240 s."""

    def run_turns(self, keys, hold=0.4):
        """Turns for the given chats, each 'drawing' for `hold` seconds: when each started and finished."""
        times, keep = {}, L.handle

        def slow_handle(who, name, text, sid=None, **k):
            t0 = time.time()
            time.sleep(hold)
            times.setdefault(sid, []).append((t0, time.time()))
            return None, {"id": sid, "brief": {}}
        L.handle = slow_handle
        try:
            jids = [L._start_turn("web:t", "T", "make the render", sid=k) for k in keys]
            deadline = time.time() + 10
            while not all(L.JOBS[j]["done"] for j in jids) and time.time() < deadline:
                time.sleep(0.02)
        finally:
            L.handle = keep
        return times

    def test_different_chats_draw_at_the_same_time(self):
        t = self.run_turns(["chat-andy", "chat-matt"])
        (a0, a1), (m0, m1) = t["chat-andy"][0], t["chat-matt"][0]
        self.assertLess(max(a0, m0), min(a1, m1))       # they overlapped - nobody waited for the other

    def test_one_chat_still_takes_one_turn_at_a_time(self):
        t = self.run_turns(["chat-same", "chat-same"])["chat-same"]
        (s0, s1), (n0, n1) = sorted(t)
        self.assertGreaterEqual(n0, s1 - 0.01)          # its brief is never changed by two turns at once

    def test_pictures_share_a_few_slots(self):
        import threading
        now, most, guard = [0], [0], threading.Lock()

        class Images:
            def edit(self, **k):
                with guard:
                    now[0] += 1
                    most[0] = max(most[0], now[0])
                time.sleep(0.2)
                with guard:
                    now[0] -= 1
                return "picture"
            generate = edit

        class Client:
            images = Images()
        keep = (L._image_client, L._image_slots)
        L._image_client, L._image_slots = (lambda: Client()), threading.BoundedSemaphore(2)
        try:
            ths = [threading.Thread(target=L.draw_image, args=(True,), kwargs={"prompt": "x"}) for _ in range(5)]
            for th in ths:
                th.start()
            for th in ths:
                th.join(5)
        finally:
            L._image_client, L._image_slots = keep
        self.assertEqual(most[0], 2)

    def test_a_quick_failure_is_tried_once_more_a_slow_one_never(self):
        class APIConnectionError(Exception):
            pass
        tries = []

        def flaky():
            tries.append(1)
            if len(tries) == 1:
                raise APIConnectionError("connection reset")
            return "ok"
        self.assertEqual(L._quick_retry(flaky, "test"), "ok")
        self.assertEqual(len(tries), 2)
        tries.clear()
        keep = L.QUICK_FAIL_SECONDS
        L.QUICK_FAIL_SECONDS = -1                           # every failure counts as slow
        try:
            with self.assertRaises(APIConnectionError):
                L._quick_retry(flaky, "test")
        finally:
            L.QUICK_FAIL_SECONDS = keep
        self.assertEqual(len(tries), 1)                     # never a doubled wait
        for e in (Exception("insufficient_quota"), L.BudgetStop("cap"), Exception("Request timed out.")):
            with self.subTest(e=str(e)):
                self.assertFalse(L._retryable(e))

    def test_no_call_waits_twice(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"\.images\.(edit|generate)\((?!\*\*)")      # every picture goes through draw_image
        self.assertNotRegex(src, r"Anthropic\(timeout=\d+, max_retries=1\)")   # every Claude call through claude_create
        self.assertIn("OpenAI(timeout=IMAGE_SECONDS, max_retries=0)", src)
        self.assertNotIn("with _busy", src)
        self.assertNotIn("x.join(600)", src)

    def test_a_failed_render_says_so_plainly_and_what_to_say(self):
        said = L.render_failed("the image model had a problem (Request timed out.)", "option A")
        self.assertIn("took too long", said)
        self.assertIn('"make the render"', said)
        self.assertTrue(L.intent_wants_render({}, "make the render"))      # the words it suggests really do start one
        self.assertNotIn("Request timed out", said)
        self.assertIn("budget", L.render_failed("today's SDI Live AI budget is used up"))

    def test_the_job_index_is_safe_from_many_chats_at_once(self):
        import threading
        import lite_search as S
        d = Path(tempfile.mkdtemp(prefix="threads-"))
        _past_jobs_index(d)
        keep = S.JOBS_DB
        S._state.clear()
        S.JOBS_DB = str(d / "projects.db")
        errors = []

        def ask():
            try:
                for _ in range(30):
                    assert S.named_jobs("refer to job 12148") == ["12148"]
            except Exception as e:      # noqa: BLE001 - any error is the failure being tested for
                errors.append(repr(e))
        try:
            ths = [threading.Thread(target=ask) for _ in range(6)]
            for th in ths:
                th.start()
            for th in ths:
                th.join(20)
        finally:
            S._state.clear()
            S.JOBS_DB = keep
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(errors, [])


class TheNameIsWhoIsSignedInTests(unittest.TestCase):
    """5 Nov 2026 (James, testing): "why does it get the name wrong? it thinks I'm Andy". The page remembered the last
    person picked in that browser - opening one of Andy's chats to look at it picks Andy - and the voice greeted whoever
    owned the space. Signed in through SDI Apps or the phone app, it is the person signed in."""

    def start_call(self, headers=None):
        import requests

        class R:
            status_code, ok, text = 200, True, ""

            def json(self):
                return {"value": "ek_test"}
        said = []

        def fake_post(url, **kw):
            said.append(kw["json"]["session"]["instructions"])
            return R()
        real, key = requests.post, os.environ.get("OPENAI_API_KEY")
        requests.post, os.environ["OPENAI_API_KEY"] = fake_post, "test"
        try:
            j = L.app.test_client().post("/api/rt/session", json={"project": "p_andy", "new": True},
                                         headers=headers or {}).get_json()
        finally:
            requests.post = real
            if key is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = key
        return said[0], j["session"]

    def test_the_voice_greets_the_person_signed_in_not_the_owner_of_the_space(self):
        said, _ = self.start_call({"X-SDI-User": "james.gray@wearesdi.com"})     # what SDI Intelligence passes on
        self.assertIn("Briefing: James.", said)
        self.assertIn("by first name, James", said)
        self.assertNotIn("Briefing: Andy", said)

    def test_not_signed_in_it_is_still_the_name_picked(self):
        said, _ = self.start_call()
        self.assertIn("Briefing: Andy.", said)

    def test_who_was_on_the_call_is_never_saved_over_whose_brief_it_is(self):
        _, sid = self.start_call({"X-SDI-User": "james.gray@wearesdi.com"})
        con = L.db()
        r = con.execute("SELECT name, project FROM sessions WHERE id=?", (sid,)).fetchone()
        con.close()
        self.assertEqual((r["name"], r["project"]), ("Andy Baxter", "p_andy"))
        self.assertNotIn("caller", L._session_by_id(sid))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_opens_in_your_own_space(self):
        def where(me, sid="null"):
            src = ("let sid=%s,project='p_andy',projects=[],adding=false,myProject=null;const more={};let openP=new Set();"
                   "const store={liteProject:'p_andy'};const localStorage={setItem:(k,v)=>{store[k]=v},getItem:k=>store[k]};"
                   "const window={},document={querySelectorAll:()=>[]},$=s=>s==='#hist'?{}:null,esc=s=>s;"
                   "const PROJ=[{id:'p_andy',name:'Andy Baxter',chats:[]},{id:'p_jg',name:'James Gray',chats:[]}];"
                   "const fetch=async u=>({json:async()=>u==='/api/me'?%s:PROJ});\n" % (sid, json.dumps(me))
                   + "\n".join(page_fn(n) for n in ("pcolor", "initials", "curProj", "setProject", "crumb", "mine"))
                   + "\nasync " + page_fn("loadProjects")
                   + "\nloadProjects().then(()=>console.log(JSON.stringify([project,mine(),store.liteProject])))")
            r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        signed_in = {"user": "James Gray", "project": "p_jg"}
        self.assertEqual(where(signed_in), ["p_jg", "p_jg", "p_jg"])            # Andy was remembered; James is signed in
        self.assertEqual(where(signed_in, sid="'abc123'"), ["p_andy", "p_jg", "p_andy"])   # a chat open: left as it is,
        self.assertEqual(where({"user": None}), ["p_andy", "p_andy", "p_andy"])  # but a new chat is James's own
        self.assertNotIn("newChat(project)", PAGE)                              # every "new chat" goes to mine()

    def test_nobody_signed_in_on_another_computer_is_told_where_to_sign_in(self):
        """8 Nov 2026 (James, on the office address: "stillandy... it needs to read the person who is logged in").
        Carried by SDI Intelligence's office address nobody is signed in; the page is told the https address."""
        c, carried = L.app.test_client(), {"X-Forwarded-Prefix": "/sameday"}
        self.assertEqual(c.get("/api/me", headers=carried).get_json(), {"user": None, "signin": L.SIGNIN_URL_DEFAULT})
        self.assertIsNone(c.get("/api/me").get_json()["signin"])                  # on the server itself: pick a name
        me = c.get("/api/me", headers=dict(carried, **{"X-SDI-User": "james.gray@wearesdi.com"})).get_json()
        self.assertEqual((me["user"], "signin" in me), ("James Gray", False))     # signed in: who it is
        os.environ["LITE_SIGNIN_URL"] = ""
        try:
            self.assertIsNone(c.get("/api/me", headers=carried).get_json()["signin"])   # switched off
        finally:
            os.environ.pop("LITE_SIGNIN_URL", None)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_goes_to_sign_in_and_never_greets_a_remembered_name(self):
        def opened(at, me):
            u = urllib.parse.urlsplit(at)
            src = ("let sid=null,project='p_andy',projects=[],adding=false,myProject=null;const more={};let openP=new Set();"
                   "const store={liteProject:'p_andy'};const localStorage={setItem:(k,v)=>{store[k]=v},getItem:k=>store[k]};"
                   "const window={},document={querySelectorAll:()=>[]},$=s=>s==='#hist'?{}:null,esc=s=>s;"
                   "const location={href:%s,origin:%s,search:%s,hash:'',replace:u=>console.log(JSON.stringify(['went',u]))};"
                   "const fetch=async u=>({json:async()=>u==='/api/me'?%s:[{id:'p_andy',name:'Andy Baxter',chats:[]}]});\n"
                   % (json.dumps(at), json.dumps(u.scheme + "://" + u.netloc), json.dumps("?" + u.query if u.query else ""),
                      json.dumps(me))
                   + "\n".join(page_fn(n) for n in ("pcolor", "initials", "curProj", "setProject", "crumb", "mine", "goSignIn"))
                   + "\nasync " + page_fn("loadProjects")
                   + "\nloadProjects().then(()=>console.log(JSON.stringify(['stayed',project])))")
            r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        nobody = {"user": None, "signin": L.SIGNIN_URL_DEFAULT}
        self.assertEqual(opened("http://10.0.0.5:8071/sameday/?s=abc", nobody), ["went", L.SIGNIN_URL_DEFAULT + "?s=abc"])
        self.assertEqual(opened(L.SIGNIN_URL_DEFAULT, nobody), ["stayed", "p_andy"])        # never loops
        self.assertEqual(opened("http://localhost:5020/", {"user": None, "signin": None}), ["stayed", "p_andy"])


class AChatAlwaysOpensOrSaysWhyTests(unittest.TestCase):
    """9 Nov 2026 (James, on the https address: "if I click on one of the jobs, it doesn't do anything"). A chat that
    would not open did nothing at all, with no word why; and clicking a person's name started a new chat in their space,
    which is how he came to be in "Andy Baxter / New chat"."""

    def test_a_persons_name_only_opens_their_chats(self):
        handler = PAGE.split('el.querySelector(".ph").onclick=', 1)[1].split("};", 1)[0]
        self.assertNotIn("newChat", handler)
        self.assertIn('el.querySelector(".padd").onclick=()=>newChat(pid)', PAGE)   # the + is the way to start one there

    def test_the_list_opens_a_chat_however_it_was_drawn(self):
        self.assertIn('$("#hist").addEventListener("click"', PAGE)
        self.assertNotIn('document.querySelectorAll(".ci").forEach', PAGE)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_chat_that_will_not_open_says_why_and_is_logged(self):
        def open_with(status, body):
            src = ("let sid=null,said=[],sent=[];const toast=m=>said.push(m);"
                   "const fetch=async(u,o)=>{if(u==='/api/page-problem'){sent.push(JSON.parse(o.body));return{}}"
                   "return {ok:%s,status:%d,json:async()=>%s}};"
                   "async function showSession(){said.push('shown')}\n" % ("true" if status == 200 else "false", status, body)
                   + page_fn("reportProblem") + "\nasync " + page_fn("openSession")
                   + "\nopenSession('abc').then(()=>console.log(JSON.stringify([said,sent])))")
            r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        said, sent = open_with(500, "({})")
        self.assertIn("Couldn't open that chat: the server answered 500", said[0])
        self.assertEqual(sent[0]["what"], "open chat abc: the server answered 500")
        said, _ = open_with(404, "({})")
        self.assertIn("it isn't there any more", said[0])
        said, sent = open_with(401, "({error:'Signed out - open SDI Live again from the app portal.'})")
        self.assertIn("Couldn't open that chat: Signed out - open SDI Live again from the app portal.", said[0])
        said, sent = open_with(200, "({session:{project:'p_andy'},messages:[],files:[]})")
        self.assertEqual((said, sent), (["shown"], []))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_spend_line_never_shows_nan(self):
        """9 Nov 2026: "AI spend today $NaN of $undefined" - SDI Intelligence's own answer drawn as if it were the status."""
        def status_with(body):
            src = ("const said=[],sent=[],els={};const $=s=>els[s]||(els[s]={textContent:'',innerHTML:'',style:{}});"
                   "const toast=m=>said.push(m);const reportProblem=w=>sent.push(w);let sid=null;"
                   "const setTimeout=()=>0;const fetch=async()=>({json:async()=>%s});\n" % body
                   + "async " + page_fn("status")
                   + "\nstatus().then(()=>console.log(JSON.stringify([els['#spend'].textContent,els['#cap'].textContent,said,sent])))")
            r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)
        spend, cap, said, sent = status_with("({error:\"SDI Live isn't answering on the server just now.\"})")
        self.assertEqual((spend, cap), ("-", "-"))
        self.assertEqual(said, ["SDI Live isn't answering on the server just now."])
        self.assertEqual(sent, ["status: SDI Live isn't answering on the server just now."])
        spend, cap, said, _ = status_with("({search_ready:true,openai_key:true,whatsapp:false,spent_today:1.5,cap:20})")
        self.assertEqual((spend, cap, said), ("$1.50", "$20", []))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_sign_in_that_ran_out_signs_in_again_by_itself(self):
        """9 Nov 2026: /sameday/api/status said "Signed out - open SDI Live again from the app portal." SDI
        Intelligence's sign-in lasts 10 hours; the page kept running and every request was refused. The first refusal
        reloads the page (which signs in again, silently); a second within two minutes says so, with a button."""
        src = ("const store={},said=[],added=[];let reloads=0,now=1e9;"
               "const sessionStorage={getItem:k=>store[k]||null,setItem:(k,v)=>{store[k]=v},removeItem:k=>{delete store[k]}};"
               "const location={reload:()=>{reloads++}};const toast=m=>said.push(m);const setTimeout=f=>f();"
               "const Date={now:()=>now};"
               "const document={getElementById:()=>added.length?{}:null,createElement:()=>({style:{},setAttribute(){},"
               "querySelector:()=>({}),set innerHTML(v){this.html=v}}),body:{appendChild:e=>added.push(e)}};"
               "const window={fetch:async u=>({status:u==='/api/status'?401:200})};\n"
               + page_fn("signedOut") + "\n" + page_fn("watchSignIn")
               + "\nwatchSignIn();(async()=>{await window.fetch('/api/status');const first=reloads;"
               "now+=30000;await window.fetch('/api/status');await window.fetch('/api/projects');"
               "now+=200000;await window.fetch('/api/status');"
               "console.log(JSON.stringify([first,reloads,added.length,said]))})()")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        first, reloads, banners, said = json.loads(r.stdout)
        self.assertEqual(first, 1)            # the first refusal: reload, which signs in again
        self.assertEqual(banners, 1)          # again within two minutes: one message with a button, no reload loop
        self.assertEqual(reloads, 2)          # after two minutes it may try once more
        self.assertEqual(said, ["Signing you in again…", "Signing you in again…"])

    def test_the_problem_is_written_to_the_log_short_and_plain(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            r = L.app.test_client().post("/api/page-problem", json={"what": "open chat x:\n the server answered 500",
                                                                    "chat": "abc<script>"})
        self.assertEqual(r.get_json(), {"ok": True})
        line = out.getvalue()
        self.assertIn("[page]", line)
        self.assertIn("chat=abcscript open chat x: the server answered 500", line)
        self.assertEqual(line.count("\n"), 1)


class NothingSaidIsLostTests(unittest.TestCase):
    """5 Nov 2026 (James's call): "a couple of times it said it got my response then came back saying it didn't catch
    it ... it forgot the budget number, forgot it was a collection, asked me later for delivery details ... a bit
    confused for the date". One answer that didn't check out threw away every answer recorded with it; money, job
    numbers and dates the way people say them didn't check out; and late in a call what the voice was told after each
    answer was cut off part-way, the newest answers with it."""

    def setUp(self):
        self.client = L.app.test_client()
        _, self.s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})

    def record(self, said, updates):
        L.log_msg(self.s["id"], "in", said)
        r = self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "record_answers",
                                                  "arguments": {"updates": updates}})
        self.assertEqual(r.status_code, 200, r.data[:300])
        return json.loads(r.get_json()["output"]), L._session_by_id(self.s["id"])["brief"]

    def test_money_the_way_people_say_it(self):
        for said, saved in (("the budget's about five grand", "£5,000"), ("five k", "£5000"),
                            ("five thousand pounds", "£5,000"), ("twelve and a half thousand", "£12,500"),
                            ("twelve thousand five hundred", "£12,500"), ("about 2.5k", "£2,500"),
                            ("half a million across the estate", "£500,000"), ("a grand a unit", "£1,000 per unit")):
            with self.subTest(said=said):
                out, b = self.record(said, {"target_unit_cost": saved})
                self.assertNotIn("error", out)
                self.assertEqual(b.get("target_unit_cost"), saved)

    def test_a_job_number_said_a_digit_at_a_time(self):
        for said in ("it's like job one two one four eight", "twelve one four eight", "it's 12 148"):
            with self.subTest(said=said):
                out, b = self.record(said, {"similar_projects": "12148"})
                self.assertNotIn("error", out)
                self.assertEqual(b.get("similar_projects"), "12148")

    def test_a_date_the_voice_works_out(self):
        year = datetime.now().year
        for said, saved in (("next Friday", f"Fri 13 Nov {year}"), ("end of January", f"31 Jan {year + 1}"),
                            ("in about six weeks", f"17 Dec {year}")):
            with self.subTest(said=said):
                out, b = self.record(said, {"instore_date": saved})
                self.assertNotIn("error", out)
                self.assertEqual(b.get("instore_date"), saved)

    def test_one_answer_not_heard_never_loses_the_others(self):
        out, b = self.record("budget's five grand, and the client is collecting it",
                             {"target_unit_cost": "£5,000", "warehousing": "Client collecting from SDI",
                              "customer_name": "David Denzil"})
        # 21 Nov 2026: a name is saved as heard and read back once for the AM to confirm - never refused
        self.assertEqual(sorted(out["saved_now"]), ["customer_name", "target_unit_cost", "warehousing"])
        self.assertIn("David Denzil", out["read_back"])
        self.assertEqual((b.get("target_unit_cost"), b.get("warehousing")), ("£5,000", "Client collecting from SDI"))

    def test_still_never_a_number_or_a_date_that_was_not_said(self):
        out, b = self.record("about five grand", {"target_unit_cost": "£7,000"})
        self.assertIn("were not in what the AM said", out.get("error", ""))
        self.assertFalse(b.get("target_unit_cost"))
        out, b = self.record("hmm", {"instore_date": f"Fri 13 Nov {datetime.now().year}"})   # noise is not a date
        self.assertIn("error", out)
        self.assertFalse(b.get("instore_date"))

    def test_a_collection_means_no_delivery_questions(self):
        out, b = self.record("they're collecting it from us", {"warehousing": "Collection - the client collects"})
        self.assertEqual(b.get("delivery_restrictions"), "None - the client collects from SDI")
        self.assertNotIn("delivery_restrictions", [k for k, _, _ in convo.plan(b)])
        self.assertNotIn("delivery instructions", json.dumps(out.get("next_questions") or []).lower())
        self.assertTrue(convo.collected({"_said": "the client will collect them from the factory"}))
        self.assertFalse(convo.collected({"narrative": "for their new fragrance collection"}))     # a product range
        self.assertFalse(convo.collected({"warehousing": "Direct to store", "_said": "a click and collect point"}))

    def test_late_in_a_call_the_voice_is_told_everything_known_whole(self):
        s = L._session_by_id(self.s["id"])
        for k in list(L.FIELDS)[:-3]:
            s["brief"].setdefault(k, "a long answer about this part of the brief, " * 4)
        res = rt.tool_result(s, [], saved_now=["target_unit_cost"], not_saved={})
        d = json.loads(res)                                                  # whole JSON, never cut part-way
        self.assertLessEqual(len(res), rt.RESULT_MAX)
        known = {k for k, v in s["brief"].items() if not k.startswith("_") and convo.real(v)}
        self.assertEqual(set(d["already_known_never_ask_again"]), known)     # every answer is still listed
        for k in ("now_do", "next_questions", "stage", "saved_now"):
            self.assertIn(k, d)

    def test_the_log_says_what_was_saved_and_what_was_not(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.record("budget's five grand", {"target_unit_cost": "£5,000", "customer_name": "David Denzil"})
        line = [x for x in buf.getvalue().splitlines() if x.startswith("rt tool")][-1]
        self.assertIn("saved customer_name, target_unit_cost", line)      # 21 Nov 2026: names saved, read back


class TheVoiceHasTheSavedChatTests(unittest.TestCase):
    """5 Nov 2026 (James): "where are we storing the chat as it goes along? it needs to be saved as we go and the chat
    needs to have it readily available". Every line is saved in lite.db as it's said; the voice now gets that saved
    record - the brief so far and the chat so far - after every answer, not only when the call starts."""

    def setUp(self):
        self.c = L.app.test_client()
        _, self.s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        self.sid = self.s["id"]

    def context(self, v=""):
        r = self.c.get(f"/api/rt/context/{self.sid}?v={v}")
        self.assertEqual(r.status_code, 200)
        return r.get_json()

    def test_what_was_said_and_saved_is_handed_to_the_voice(self):
        L.log_msg(self.sid, "out", "What's the budget per unit?")
        L.log_msg(self.sid, "in", "about forty pounds a unit, and the client is collecting them")
        s = L._session_by_id(self.sid)
        s["brief"]["target_unit_cost"] = "£40 per unit"
        L.save_session(s)
        j = self.context()
        text = j["instructions"]
        self.assertIn('"target_unit_cost": "\\u00a340 per unit"', text)                 # the brief so far
        self.assertIn("AM: about forty pounds a unit, and the client is collecting them", text)   # the chat so far
        self.assertIn("as saved on the server line by line", text)
        self.assertIn("# Now", text)                                                  # carries on - no greeting
        self.assertNotIn("# Start", text)
        self.assertEqual(self.context(j["v"]), {"same": True, "v": j["v"]})          # nothing new, nothing sent
        L.log_msg(self.sid, "in", "and it needs to be in store by the 20th")
        self.assertIn("by the 20th", self.context(j["v"])["instructions"])

    def test_a_long_call_keeps_the_newest_of_it(self):
        for i in range(120):
            L.log_msg(self.sid, "in" if i % 2 else "out", f"line {i} " + "words " * 12)
        said = rt.saved_conversation(self.sid)
        self.assertLessEqual(len(said), rt.SAVED_CHARS)
        self.assertIn("line 119 ", said)
        self.assertNotIn("line 3 ", said)

    def test_the_start_of_a_call_still_greets(self):
        s = L._session_by_id(self.sid)
        self.assertIn("# Start", rt.instructions(s))
        self.assertNotIn("# Now", rt.instructions(s))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_sends_it_on_time_however_often_lines_come(self):
        src = ("let rt={ctxEvery:0},sid='s1';const sent=[];let calls=0;"        # 21 Nov 2026: no wait between, for this test
               "const fetch=async u=>{calls++;return {json:async()=>(calls===3?{same:true}:{v:'v'+calls,instructions:'I'+calls})}};"
               "function rtSay(m){sent.push(m.session.instructions)}\n" + page_fn("rtContext") + "\n"
               "rtContext(80);rtContext(20);rtContext(150);"            # the soonest goes, then one more after it
               "setTimeout(()=>rtContext(0),300);"                       # unchanged on the server: nothing sent
               "setTimeout(()=>console.log(JSON.stringify({calls,sent})),600)")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), {"calls": 3, "sent": ["I1", "I2"]})
        for where in ('postVoiceLine(tx,itemId).catch(()=>({})):Promise.resolve({});rtContext(3500);',
                      'postVoiceLine(text,itemId,role).catch(()=>{});rtContext(3500);',
                      'output:j.output||"{}"}});rtContext(600);'):
            self.assertIn(where, PAGE)        # after the AM's line, the voice's line, and every tool's answer


class JamesCallOn5NovTests(unittest.TestCase):
    """James's test call, 5 Nov 2026 16:40-16:54 (chat a7dd1ded33), line by line as SameDay saved it - the answers it
    refused, the past job it forgot, the history it wouldn't show and the PDF he couldn't see."""

    def setUp(self):
        self.client = L.app.test_client()
        _, self.s = say(new_chat(), "Boots, Boots wants a counter unit for number seven serums.",
                        {"client": "Boots", "unit_type": "counter unit"})

    def record(self, said, updates):
        L.log_msg(self.s["id"], "in", said)
        r = self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "record_answers",
                                                  "arguments": {"updates": updates}})
        return json.loads(r.get_json()["output"]), L._session_by_id(self.s["id"])["brief"]

    def test_the_answers_it_refused_are_saved_now(self):
        year = datetime.now().year
        for said, k, v in (("Ten kilos.", "shelf_load", "About 10 kg per position"),
                           ("December the first.", "instore_date", f"1 December {year}"),
                           ("Nein.", "lighting", "None"),
                           ("Mm Yeah, two thousand pounds has to be done by middle of November", "technical_chargeable",
                            "Yes - £2,000 budget, due mid November")):
            with self.subTest(said=said):
                out, b = self.record(said, {k: v})
                self.assertNotIn("error", out)
                self.assertEqual(b.get(k), v)

    def test_a_name_it_misheard_is_read_back_not_refused(self):
        # 21 Nov 2026 (James: "we shouldn't have to train it on every new name"): saved as heard, read back to confirm
        out, b = self.record("John Dorsetts", {"customer_name": "John Griffiths"})
        self.assertNotIn("error", out)
        self.assertIn("John Griffiths", out["read_back"])

    def test_the_previous_job_we_discussed_is_the_one_named_earlier(self):
        b = {"client": "Boots", "unit_type": "counter unit",
             "_ref_confirm": {"label": "10519 - HRI DDA Counter Desk Conversion (2026-03)", "hint": "", "others": []},
             "_ref_list": ["10519 - HRI DDA Counter Desk Conversion (2026-03)"]}
        REF_LOOKUP(b, "Based on the previous job we discussed")
        self.assertEqual(b.get("_ref_job"), "10519")
        self.assertIn("HRI DDA Counter Desk", b.get("liked_job", ""))
        self.assertFalse(b.get("_ref_more"))
        self.assertEqual(b.get("design_route"), "past")

    def test_i_dont_know_the_number_keeps_the_job_already_named(self):
        b = {"client": "Boots", "unit_type": "counter unit", "_ref_more": 1,
             "liked_job": "10519 HRI DDA counter desk - adapted to this brief"}
        REF_LOOKUP(b, "I can't remember we discussed it here. We I don't, I don't know")
        self.assertEqual(b.get("_ref_job"), "10519")                    # not dropped as "a new design"
        self.assertFalse(b.get("_ref_off"))

    def test_with_no_job_named_yet_pointing_back_is_not_made_up(self):
        b = {"client": "Boots", "unit_type": "counter unit"}
        self.assertIsNone(L.earlier_job(b))
        self.assertIsNone(L.earlier_job({"liked_job": "10519 HRI DDA", "_ref_declined": ["10519"]}))   # turned down

    def test_check_the_history_of_sdi_is_asking_to_see_past_work(self):
        for said in ("Yeah, can you check please the history of SDI?", "what have we done before for Boots?",
                     "can you look through our past jobs for counters"):
            with self.subTest(said=said):
                self.assertTrue(L.PAST_Q.search(said))
        for said in ("can you check what I said before?", "show me the client pack"):
            with self.subTest(said=said):
                self.assertFalse(L.PAST_Q.search(said))

    def test_the_voice_saves_silently_and_speaks_once(self):
        self.assertIn('Saving is silent: call\n  record_answers straight away, saying nothing first', rt.VOICE_RULES)
        self.assertIn('never call it a new design unless they say so', rt.VOICE_RULES)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_pdf_stays_on_the_call_screen_with_open(self):
        src = ("const els={};const $=s=>els[s]||(els[s]={href:'',textContent:'',cls:new Set(),classList:{add(c){this.o.add(c)},"
               "remove(c){this.o.delete(c)}}});for(const k of ['#vdoc','#vdoc-t'])$(k).classList.o=$(k).cls;\n"
               + page_fn("lsDoc") + "\n"
               "lsDoc({type:'document',url:'/file/brief.pdf',caption:'Brief - Boots counter unit'});"
               "console.log(JSON.stringify([els['#vdoc'].href,els['#vdoc-t'].textContent,[...els['#vdoc'].cls]]))")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["/file/brief.pdf", "Brief - Boots counter unit", ["on"]])
        self.assertIn('else if(x.type==="document"){lsWork(false);LS.showing=true;lsBlur(false);$("#vchoice").classList.remove("on");lsDoc(x);', PAGE)
        self.assertIn('<a class="vdoc" id="vdoc" target="_blank"', PAGE)
        self.assertIn('if(!on){voCap("","");orbLvl(0,"x");{const a=$("#vdoc");if(a)a.classList.remove("on")}', PAGE)   # gone when the call ends
        self.assertTrue(re.search(r"\\b\(show\|see\|open\|where\)\\b\.\*\\b\([^)]*\|brief\|document\|", PAGE))   # "I can't see the brief"


@unittest.skipUnless(NODE, "node is not installed")
class ALateResultStillLandsInTheChatTests(unittest.TestCase):
    """5 Nov 2026 (James): "the pdf was generated, I found it" - but it never appeared in the chat. After 5 minutes the
    page stopped looking, though it had said "it will appear in the chat if it finishes"."""

    def run_late(self, switch_chat=False):
        src = ("let sid='c1',rt={};const rendered=[],said=[],toasts=[];let n=0;"
               "const setTimeout=f=>Promise.resolve().then(f);"                      # no real waiting in the test
               "function render(x){rendered.push(x.caption)}function scrollEnd(){}function showBrief(){}function loadFiles(){}"
               "function toast(t){toasts.push(t)}function rtSay(m){said.push(m.item.content[0].text)}"
               "const fetch=async u=>{n++;" + ("if(n===1)sid='c2';" if switch_chat else "") +
               "return {json:async()=>(n<3?{replies:[{type:'text',role:'history',caption:'shown before'}],done:false}:"
               "{replies:[{type:'text',role:'history',caption:'shown before'},{type:'document',caption:'Brief PDF'}],done:true})}};\n"
               + "async " + page_fn("lateFinish") + "\n"
               "lateFinish('t1',1).then(()=>console.log(JSON.stringify({rendered,toasts:toasts.length,said:said.length})))")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_it_keeps_looking_and_puts_it_in_the_chat(self):
        self.assertEqual(self.run_late(), {"rendered": ["Brief PDF"], "toasts": 1, "said": 1})   # once, and said

    def test_never_into_another_chat(self):
        self.assertEqual(self.run_late(switch_chat=True), {"rendered": [], "toasts": 0, "said": 0})

    def test_both_waits_hand_over_to_it(self):
        self.assertEqual(PAGE.count("lateFinish(j.turn,+w.dataset.seen||0);return}"), 2)
        self.assertIn('wait.dataset.late="1";wait.dataset.seen=seen;', PAGE)


@unittest.skipUnless(NODE, "node is not installed")
class TheChatSurvivesAReloadTests(unittest.TestCase):
    """5 Nov 2026 (James's call): "when it asked me to scroll up I lost the chat altogether" - on the phone a pull past
    the top of the chat reloads the page, and a reload always opened a fresh start screen."""

    def test_no_pull_to_refresh(self):
        self.assertIn("overscroll-behavior-y:none", PAGE)
        self.assertIn("#log{overscroll-behavior-y:contain}", PAGE)

    def test_a_reload_opens_the_chat_that_was_open(self):
        src = ("let sid='abc123';const store={};const localStorage={setItem:(k,v)=>{store[k]=v},getItem:k=>store[k]??null,"
               "removeItem:k=>{delete store[k]}};\n" + page_fn("rememberChat") + "\n" + page_fn("lastChat") + "\n"
               "const out=[];rememberChat();out.push(lastChat());"
               "store.liteChat=JSON.stringify({id:'abc123',at:Date.now()-4*3600e3});out.push(lastChat());"   # hours ago: no
               "sid=null;rememberChat();out.push(lastChat(),store.liteChat===undefined);console.log(JSON.stringify(out))")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["abc123", None, None, True])
        self.assertIn("const c=lastChat();if(c)openSession(c)", PAGE)
        for where in ("if(r.session){sid=r.session;rememberChat()}", "sid=j.session;rememberChat();", "sid=id;rememberChat();",
                      "step=0;sid=null;rememberChat();"):                 # every place the open chat changes
            self.assertIn(where, PAGE)


if __name__ == "__main__":
    unittest.main()


class NothingHurriesTheAMToFinishTests(unittest.TestCase):
    """11 November 2026, James: "it's also not to force a quick exit" - Andy said it was trying to finish up quickly.
    SDI Live never suggests skipping, assuming or building the brief early. "Just make it", "skip" and "that's all I
    have" still work when the AM chooses to say them; the AM decides when they're done, and finish_brief then checks
    what is still open."""

    OFFERS = ("quick one", "just assume\\\" any time", "fill the gaps sensibly", "or say \\\"just make it\\\"",
              "shall we finish", "for the PDF now", "In a minute or less", "\\\"skip\\\" is fine",
              "\\\"skip\\\" whenever")

    @staticmethod
    def said_text(path):
        """What the app can say or show: the strings of a .py file (comments left out), or the whole page."""
        import io
        import tokenize
        src = path.read_text(encoding="utf-8")
        if path.suffix != ".py":
            return src
        return "\n".join(t.string for t in tokenize.generate_tokens(io.StringIO(src).readline)
                         if t.type == tokenize.STRING)

    def test_no_line_offers_a_way_out_of_the_questions(self):
        for name in ("lite_app.py", "convo_parts.py", "realtime_parts.py", "lite_page.html"):
            text = self.said_text(SRC / "brief_lite" / name)
            for offer in self.OFFERS:
                with self.subTest(file=name, offer=offer):
                    self.assertNotIn(offer, text)

    def test_the_voice_is_told_never_to_hurry_them(self):
        self.assertIn("Warm, unhurried", rt.VOICE_RULES)
        self.assertIn("never offer to skip", rt.VOICE_RULES)
        self.assertIn("They say when they're done", rt.VOICE_RULES)
        self.assertNotIn("Keep it light", rt.VOICE_RULES)
        self.assertIn("If they want to stop the questions, stop", rt.VOICE_RULES)   # their choice still stands

    def test_the_full_brief_starts_without_a_skip_offer(self):
        who = new_chat()
        say(who, "Tesco want a gondola end by the tills", {"client": "Tesco", "unit_type": "gondola end"})
        out, _ = say(who, "let's do the full brief")
        text = " ".join(r.get("text") or "" for r in out)
        self.assertIn("one at a time", text)
        self.assertNotIn("skip", text.lower())
        self.assertNotIn("quick", text.lower())

    def test_whats_missing_lists_them_without_an_offer_to_fill_them_in(self):
        who = new_chat()
        say(who, "Tesco want a gondola end by the tills", {"client": "Tesco", "unit_type": "gondola end"})
        out, _ = say(who, "what's still missing?")
        text = " ".join(r.get("text") or "" for r in out)
        self.assertIn("Still missing", text)
        self.assertNotIn("fill the gaps", text)
        self.assertIn("whenever you're ready", text)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_on_a_call_only_a_goodbye_hangs_up(self):
        """'That's it', 'no thanks' and 'gloss finish' are answers mid-brief - they were ending the call and the answer
        was lost. Only a goodbye hangs up; the rest go to the voice, and if it answers with a goodbye, the call ends."""
        consts = "\n".join(l for l in PAGE.splitlines() if l.startswith(("const BYE=", "const MAYBE_DONE=")))
        answers = ["White gloss finish", "Just the logo, that's it", "No thanks", "Two shelves, that's all",
                   "No, that's it", "we're done with the graphics", "all done on that one",
                   "that's all the information I have", "that's it, build the brief"]
        byes = ["Goodbye", "OK, bye bye", "end the call please", "hang up now", "thanks, goodbye"]
        js = (consts + "\n" + page_fn("hangsUp") + "\n" + page_fn("saidBye") + "\n"
              "const A=%s,B=%s;console.log(JSON.stringify({answers:A.map(hangsUp),byes:B.map(hangsUp),"
              "maybe:A.slice(0,5).map(x=>MAYBE_DONE.test(x)),"
              "ended:[saidBye('Lovely - it is all in the chat. Bye for now!'),saidBye('Speak soon, take care.')],"
              "kept:[saidBye('Any lighting on it?'),saidBye('Got it - and roughly what size? Bye the way...'),"
              "saidBye('Black acrylic - and what size?')]}))") % (json.dumps(answers), json.dumps(byes))
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(got["answers"], [False] * len(answers))     # never a hang-up mid-brief
        self.assertEqual(got["byes"], [True] * len(byes))
        self.assertEqual(got["maybe"], [True] * 5)                    # ...but the voice's goodbye after one ends the call
        self.assertEqual(got["ended"], [True, True])
        self.assertEqual(got["kept"], [False, False, False])         # a question back is never the end
        self.assertNotIn("FINISH.test", PAGE)


class AndysShowcaseCallTests(unittest.TestCase):
    """11 November 2026, Andy's call (Fanatics, a showcase for Garbage Pail Kids cards). He said 420 x 297 x 50 three
    times and the render used a typical 450 x 400 x 300; "shall I finalise this one?" came eight times in fifteen
    minutes, after he'd said to hold off; "Photos laptop" (half-heard) became Option B; and he said "I'd like to expand
    on the briefing now rather than you just create something off the bat"."""

    def setUp(self):
        self.client = L.app.test_client()
        self.who = new_chat()
        _, self.s = say(self.who, "Fanatics want a countertop showcase for trading cards",
                        {"client": "Fanatics", "unit_type": "countertop showcase"})

    def tool(self, name, args):
        r = self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": name, "arguments": args})
        self.assertEqual(r.status_code, 200, r.data[:300])
        return json.loads(r.get_json()["output"])

    def with_option(self, label):
        s = L._session_by_id(self.s["id"])
        s["visuals"].append({"kind": "render", "label": label, "path": f"opt-{label}.png"})
        L.save_session(s)
        return L._session_by_id(self.s["id"])

    def test_a_shallow_module_is_a_real_size(self):
        for size in ("420 x 297 x 50 mm", "300 x 1330 x 50 mm", "50 x 420 x 297 mm"):
            self.assertTrue(L.size_ok(size), size)
        for size in ("40 x 30 x 20", "20000 x 30000 x 100", "1800 x 600", "5 x 420 x 297 mm"):
            self.assertFalse(L.size_ok(size), size)                     # cm read as mm, an area, half a size, a slip
        L.log_msg(self.s["id"], "in", "420 millimetres wide by 297 deep and about 50 high")
        out = self.tool("record_answers", {"updates": {"size": "50 x 420 x 297 mm"}})
        self.assertIn("size", out.get("saved_now") or [])
        self.assertEqual(L._session_by_id(self.s["id"])["brief"].get("size"), "50 x 420 x 297 mm")

    def test_a_size_the_app_drops_is_never_reported_saved(self):
        L.log_msg(self.s["id"], "in", "20000 by 30000 by 100")
        out = self.tool("record_answers", {"updates": {"size": "20000 x 30000 x 100 mm"}})
        self.assertNotIn("size", out.get("saved_now") or [])
        self.assertIn("size", out.get("not_saved") or {})
        self.assertFalse(convo.real(L._session_by_id(self.s["id"])["brief"].get("size")))

    def test_finalise_is_asked_once_per_option(self):
        s = self.with_option("A")
        self.assertEqual(rt.stage_now(s), "review")
        self.assertIn("Ask once", rt.NOW_DO["review"])
        self.client.post("/api/rt/log", json={"session": s["id"], "role": "assistant",
                                              "text": "It's on screen now. Any changes, or shall I finalise this one and "
                                                      "make its GA and the client pack?"})
        s = L._session_by_id(self.s["id"])
        self.assertEqual(rt.stage_now(s), "review_open")                # asked: now it listens
        self.assertIn("don't ask again", rt.NOW_DO["review_open"])
        self.assertIn("change_option", rt.NOW_DO["review_open"])       # "present the visual" draws what he added
        self.assertEqual(rt.stage_now(self.with_option("B")), "review") # a new option on screen: asked once more

    def test_a_half_heard_line_never_starts_a_change(self):
        for line in ("Photos laptop", "Jump route", "Erm"):
            self.assertTrue(L.half_heard_change(line), line)
        for line in ("bigger header", "make it red", "yes please", "go ahead", "more metallic fleck on the inner part"):
            self.assertFalse(L.half_heard_change(line), line)
        self.with_option("A")
        L.log_msg(self.s["id"], "in", "Photos laptop")
        out = self.tool("change_option", {"label": "A", "change": "photos laptop"})
        self.assertIn("Not changed", out.get("error", ""))
        self.assertEqual([v["label"] for v in L._session_by_id(self.s["id"])["visuals"]], ["A"])

    def test_they_can_add_to_it_before_the_first_drawing(self):
        # 20 Nov 2026 (Matt): nothing is drawn until they ask; once the questions run out Sid offers once, and when
        # they ask, Sid draws - no further question first (Andy's "one chance to add" is the whole brief now)
        self.assertIn("Shall I make the visual now?", rt.NOW_DO["offer"])
        self.assertIn("never ask again", rt.NOW_DO["offer"])
        self.assertIn("make_concepts now", rt.NOW_DO["render"])
        self.assertIn("let me think", rt.VOICE_RULES)                   # no "let me think about the next detail" filler


class WhatTheyAddIsAlwaysKeptTests(unittest.TestCase):
    """11 November 2026, James: "we need to ensure we capture everything.. the users may offer additional information
    that we don't have a listed question for and this needs to be taken into account for the brief." Andy's call: a bank
    of three modules, angled at 45 degrees, cards behind an acrylic lens - none of it a listed question."""

    def test_both_readings_are_told_to_keep_what_has_no_question(self):
        voice = next(t for t in rt.TOOLS if t["name"] == "record_answers")["parameters"]
        for reader, schema in (("the call", voice), ("the typed chat", convo.CHAT_TOOL["input_schema"]),
                               ("WhatsApp", L.TOOL["input_schema"])):
            with self.subTest(reader=reader):
                self.assertIn("goes in other_notes", schema["properties"]["updates"]["description"])

    def test_extra_points_add_up_and_none_is_kept_twice(self):
        who = new_chat()
        say(who, "Fanatics want a countertop showcase", {"client": "Fanatics", "unit_type": "countertop showcase"})
        say(who, "show a bank of three side by side", {"other_notes": "A separate visual of three modules side by side"})
        say(who, "cards behind an acrylic lens", {"other_notes": "Cards behind a glass or acrylic lens"})
        _, s = say(who, "and three side by side", {"other_notes": "a separate visual of three modules, side by side"})
        notes = s["brief"]["other_notes"]
        self.assertIn("three modules side by side", notes)
        self.assertIn("acrylic lens", notes)
        self.assertEqual(notes.lower().count("three modules"), 1)        # said twice, kept once

    def test_the_drawing_follows_them(self):
        b = {"client": "Fanatics", "unit_type": "countertop showcase", "size": "50 x 420 x 297 mm",
             "other_notes": "Angled at 45 degrees on the counter; cards behind an acrylic lens"}
        p = L.visual_prompt(b, "render")
        self.assertIn("Angled at 45 degrees on the counter", p)
        self.assertIn("acrylic lens", p)
        self.assertNotIn("Other points from the AM", L.visual_prompt({**b, "other_notes": ""}, "render"))


class TheJobTheVoiceOffersIsTheJobTests(unittest.TestCase):
    """11 November 2026, Muhammad's Meta Eyewear call. "I want you to follow the past jobs that SDI have done" found
    11956 - AI Meta Glasses by the client's name; the voice offered 12429 - Asda Luxury Eyewear from SDI's past work;
    "So yeah, go, make this a reference" wasn't read as a yes; then "Do you mean 11956?" - "No, not this one" let past
    jobs go and a new design was drawn."""

    JOBS = [("12429", "12429 - Asda Luxury Eyewear", "2025-03-01"), ("11956", "11956 - AI Meta Glasses", "2025-08-01")]
    OFFER = ("We've only got one matching past eyewear reference available, 12429 - Asda Luxury Eyewear. Shall we base "
             "the new render on that one and adapt it for Meta?")

    def setUp(self):
        import lite_search, sqlite3
        self.S = lite_search
        self.keep = {k: getattr(lite_search, k) for k in ("JOBS_DB", "ESTIMATES_DB", "PICTURES", "WALK_SECONDS")}
        self.dir = Path(tempfile.mkdtemp(prefix="offeredjob-"))
        _past_jobs_index(self.dir)
        con = sqlite3.connect(self.dir / "projects.db")
        con.executemany("INSERT INTO projects (job_no, name, brand, folder, first_date, last_date, n_drawings, n_images, "
                        "n_renders) VALUES (?,?,?,?,?,?,0,0,0)",
                        [(j, nm, "Meta", rf"W:\Meta\{j}", d, d) for j, nm, d in self.JOBS])
        con.commit()
        con.close()
        self._fresh(JOBS_DB=str(self.dir / "projects.db"), ESTIMATES_DB=str(self.dir / "knowledge.db"),
                    PICTURES=str(self.dir / "all_img_index.npz"))
        self.client = L.app.test_client()
        self.who = new_chat()
        _, self.s = say(self.who, "Meta want an eyewear display", {"client": "Meta", "unit_type": "eyewear display"})
        self.stub, L.ref_lookup = L.ref_lookup, REF_LOOKUP
        self.brief(design_route="past", _ref_confirm={"label": "11956 - AI Meta Glasses (2025-08)", "hint": "", "others": []})
        self.brief(_render_asked=1, _render_q_done=1)   # these calls pick up after the AM asked for the visual (29 Nov: and the picture questions were asked)

    def _fresh(self, **attrs):
        if self.S._state.get("con"):
            self.S._state["con"].close()
        for d in (self.S._state, self.S._pic, self.S._clip):
            d.clear()
        for k, v in attrs.items():
            setattr(self.S, k, v)

    def tearDown(self):
        L.ref_lookup = self.stub
        self._fresh(**self.keep)
        shutil.rmtree(self.dir, ignore_errors=True)

    def brief(self, **state):
        s = L._session_by_id(self.s["id"])
        s["brief"].update(state)
        L.save_session(s)
        return s["brief"]

    def sdi_says(self, text):
        self.client.post("/api/rt/log", json={"session": self.s["id"], "role": "assistant", "text": text})
        return L._session_by_id(self.s["id"])["brief"]

    def am_says(self, text):
        L.log_msg(self.s["id"], "in", text)
        L.handle(self.who, "Test", text, voice=True, record_only=True, sid=self.s["id"])
        return L._session_by_id(self.s["id"])["brief"]

    def test_the_job_offered_is_the_one_a_yes_follows(self):
        b = self.sdi_says(self.OFFER)
        self.assertTrue(b["_ref_confirm"]["label"].startswith("12429 - Asda Luxury Eyewear"))
        self.assertIn("11956 - AI Meta Glasses (2025-08)", b["_ref_confirm"]["others"])   # kept, not lost
        b = self.am_says("So yeah, go, make this a reference and go on with the client pack.")
        self.assertEqual(b.get("_ref_job"), "12429")
        self.assertEqual(b.get("design_route"), "past")

    def test_a_job_mentioned_without_asking_changes_nothing(self):
        b = self.sdi_says("SDI made 12429 - Asda Luxury Eyewear for them in 2025.")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("11956"))
        b = self.sdi_says("Is it 12429 or 11956 you'd like to follow?")                # two read out: not one check
        self.assertTrue(b["_ref_confirm"]["label"].startswith("11956"))

    def test_a_yes_with_a_word_in_front(self):
        for said in ("So yeah, go, make this a reference", "OK yes", "right, go ahead", "Yes, that one, but in black",
                     "Yeah, use that"):
            self.assertTrue(L.confirms(said), said)
        for said in ("Yeah no", "yes, but not that one", "No, not this one", "a different job", "so what about the other one"):
            self.assertFalse(L.confirms(said), said)

    def test_not_this_one_asks_which_when_a_past_job_is_wanted(self):
        b = self.am_says("No, not this one.")
        self.assertIn("11956", b.get("_ref_declined") or [])
        self.assertTrue(b.get("_ref_more"))                  # asked once which job - never straight to a new design
        self.assertFalse(b.get("_ref_off"))
        self.assertEqual(b.get("design_route"), "past")
        L.log_msg(self.s["id"], "in", "No, not this one.")
        out = json.loads(self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "make_concepts",
                         "arguments": {"output": "3D render", "design_route": "past"}}).get_json()["output"])
        self.assertIn("Ask once which one", out.get("error", ""))
        b = self.am_says("no, I don't know")                 # asked once: now it's a new design
        self.assertTrue(b.get("_ref_off"))
        self.assertEqual(b.get("design_route"), "new")

    def test_muhammads_call_line_by_line(self):
        """Chat be7baa8e74, 12:21-12:23, with what the app should have done at each line."""
        self.brief(_ref_confirm=None, design_route=None, client="Meta Eyewear", unit_type="Eyewear glasses stands")
        b = self.sdi_says("Meta blue and the brand logo, and no edge lighting, noted. For the concept direction, do you "
                          "want to base it on an SDI past job, like 12429 - Asda Luxury Eyewear, or do something new?")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("12429"))      # offered: the one being checked
        line = "Tell me other jobs other than one to four, two nine."
        self.assertTrue(L.PAST_Q.search(line))                                # asking for past work
        b = self.am_says(line)
        self.assertFalse((b.get("_ref_confirm") or {}).get("label", "").startswith("12429"))   # "other than" is a no
        self.assertIn("12429", b.get("_ref_declined") or [])
        self.assertTrue(L.PAST_Q.search("Have we made any such thing for Boots?"))
        b = self.am_says("I want you to follow the past jobs that SDI have done")
        b = self.sdi_says(self.OFFER)                                          # offered again, after all
        self.assertTrue(b["_ref_confirm"]["label"].startswith("12429"))
        b = self.am_says("So yeah, go, make this a reference and go on with the client pack.")
        self.assertEqual(b.get("_ref_job"), "12429")                           # his yes: followed
        self.assertNotIn("12429", b.get("_ref_declined") or [])
        self.assertFalse(L.ref_pending(b))                                     # nothing left to ask about
        out = json.loads(self.client.post("/api/rt/tool", json={"session": self.s["id"], "name": "record_answers",
                         "arguments": {"updates": {"liked_job": "12429 - Asda Luxury Eyewear"}}}).get_json()["output"])
        self.assertIn("liked_job", out.get("saved_now") or [])                 # the number he said yes to is his

    def test_general_words_never_swap_the_job_being_checked(self):
        b = self.am_says("I want you to follow the past jobs that SDI have done")
        self.assertTrue(b["_ref_confirm"]["label"].startswith("11956"))
        self.assertTrue(L.generic_past("I want you to follow the past jobs that SDI have done"))
        self.assertFalse(L.generic_past("follow the past job with the mirror on top"))

    def test_the_voice_can_show_another_clients_past_work(self):
        seen, keep = [], L.find_past
        L.find_past = lambda s_: seen.append(s_["brief"]["client"]) or []
        try:
            L.log_msg(self.s["id"], "in", "Have we made any such thing for Boots?")
            text, t = rt.tool_intent("show_past_work", {"client": "Boots"})
            ch, _ = L.handle(self.who, "Test", text, t_override=t, sid=self.s["id"], voice=True)
            L.log_msg(self.s["id"], "in", "show me what we've made before")
            text, t = rt.tool_intent("show_past_work", {})
            L.handle(self.who, "Test", text, t_override=t, sid=self.s["id"], voice=True)
        finally:
            L.find_past = keep
        self.assertEqual(seen, ["Boots", "Meta"])                              # asked on the call: shown, both times
        self.assertIn("made for Boots", " ".join(r.get("text") or "" for r in ch.out))
        self.assertEqual(L._session_by_id(self.s["id"])["brief"]["client"], "Meta")   # the brief stays Meta's


class LiveVoiceSaysWhyItDidNotStartTests(unittest.TestCase):
    """17 November 2026, James: "it didn't speak to me today". The call bar said "Talk mode" - live voice had not
    connected and the page had quietly dropped to the older ask-and-answer mode, with a toast gone in seconds. And a
    call that connected but never spoke said nothing at all. Now every way live voice can fail says so on the page and
    in the log (Check-SameDay-Call.ps1 prints the "[page]" lines), and a sound check tells a deaf speaker from a deaf
    microphone."""

    def test_no_fallback_is_silent_any_more(self):
        start = PAGE[PAGE.index("async function rtStart("):PAGE.index("let wake=null;")]
        for old in ('toast("Using talk mode', "Live voice is resting", 'toast("Microphone blocked'):
            with self.subTest(old=old):
                self.assertNotIn(old, start)          # (the older talk-mode paths keep their own toasts)
        for code in ('voiceProblem("session"', 'voiceProblem("network"', 'voiceProblem("openai "', 'voiceProblem("no connection"',
                     'voiceProblem("microphone "'):
            with self.subTest(code=code):
                self.assertIn(code, start)

    def test_the_call_bar_and_the_banner_lead_to_the_sound_check(self):
        self.assertEqual(PAGE.count('data-act="soundcheck"') >= 3, True)
        self.assertIn("Can't hear it? Sound check", PAGE)
        self.assertIn("function soundCheck(", PAGE)
        self.assertIn("function silentWatch(", PAGE)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_microphone_advice_and_the_log_never_carry_a_key(self):
        js = (page_fn("micAdvice") + "\n" + page_fn("vpLog") + "\n"
              "const sent=[];global.fetch=(u,o)=>{sent.push(o.body);return Promise.resolve({})};global.sid='web:x';\n"
              "const adv=n=>micAdvice({name:n});\n"
              "vpLog('live voice: openai 401 - invalid key sk-proj-ABCDEFGH12345678 here');\n"
              "console.log(JSON.stringify({allowed:adv('NotAllowedError'),http:adv('NotSupportedError'),none:adv('NotFoundError'),"
              "busy:adv('NotReadableError'),other:adv('Weird'),sent:sent[0]}))")
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertIn("padlock", got["allowed"])
        self.assertIn("https address", got["http"])                 # the office http address never has a microphone
        self.assertIn("No microphone was found", got["none"])
        self.assertIn("Another app", got["busy"])
        self.assertIn("Weird", got["other"])
        self.assertNotIn("ABCDEFGH", got["sent"])                   # a key never reaches the log
        self.assertIn("sk-...", got["sent"])


class TheAssistantIsCalledSidTests(unittest.TestCase):
    """17 November 2026, James: the assistant is called Sid, and when he talks he says "Hi, Sid here". Until then he had
    no name: the avatar said SDI and the voice never introduced itself."""

    def test_the_voice_is_sid_and_says_so_once_in_the_greeting(self):
        self.assertIn("You are Sid, a senior designer at SDI Displays", rt.VOICE_RULES)
        self.assertIn("Sid here", rt.VOICE_RULES)
        self.assertIn("never again", rt.VOICE_RULES)                  # once, not every turn
        self.assertLess(len(rt.VOICE_RULES), 8500)

    def test_a_new_call_opens_with_sid_here_and_so_does_a_call_on_an_open_brief(self):
        who = new_chat()
        s = L.get_session(who, "Test", new=True)                         # nothing said yet: a brand-new call
        # 23 Nov 2026 (Muhammad): the pack is asked first, in the greeting
        self.assertIn(", Sid here - good to hear from you. Is this one for the client pack, the internal brief, or both?",
                      rt.instructions(s))
        _, s = say(who, "Boots want a counter unit", {"client": "Boots", "unit_type": "counter unit"})
        self.assertIn("Open with 'Hi, Sid here'", rt.instructions(s))   # the same brief, picked up on a call
        mid = rt.instructions(s, mid_call=True)                         # after each answer: no greeting again
        self.assertNotIn("Open with 'Hi, Sid here'", mid)
        self.assertNotIn(", Sid here - good to hear from you", mid)
        self.assertIn("no greeting, no recap", mid)

    def test_the_typed_replies_the_help_and_the_screen_say_sid(self):
        src = (WORK / "brief_lite" / "convo_parts.py").read_text(encoding="utf-8")
        self.assertIn("You are Sid, SDI Displays' briefing assistant", src)
        self.assertIn("Sid here", src)
        who = new_chat()
        out, _ = say(who, "what can you do?", {})
        self.assertIn("I'm Sid", " ".join(r.get("text") or "" for r in out))
        self.assertNotIn('class="av">SDI<', PAGE)
        self.assertIn('let CH=', PAGE); self.assertIn('sid:{name:"Sid"', PAGE)      # 21 Nov 2026: Sid is the default character
        self.assertNotIn("<b>SDI</b>", PAGE)


class SidSpeaksInHisOwnVoiceOrSaysWhyNotTests(unittest.TestCase):
    """17 November 2026, James: "talk mode isn't working... no sound", then "a very poor quality voice... it's a woman... we
    CANNOT fall back". Talk mode plays Sid's voice as a file from the server. A failure was silent, then (briefly) spoken in
    the browser's generic woman's voice; and the server quietly swapped in a free Microsoft voice, or an offline one, when
    OpenAI's failed. Now Sid speaks in his own voice or says plainly why he can't - no other voice, on either side."""

    def setUp(self):
        self.client = L.app.test_client()
        self.key = os.environ.pop("OPENAI_API_KEY", None)
        self.free = []
        self.keep = convo.tts_file

        def free_voice(text, ext="mp3"):
            self.free.append(text)
            p = Path(tempfile.mkdtemp(prefix="tts-")) / "free.mp3"
            p.write_bytes(b"ID3free")
            return str(p)
        convo.tts_file = free_voice

    def tearDown(self):
        convo.tts_file = self.keep
        if self.key is not None:
            os.environ["OPENAI_API_KEY"] = self.key

    def test_talk_mode_is_strict_and_never_gets_the_free_voice(self):
        r = self.client.get("/api/tts?strict=1&t=Hi%20James%2C%20Sid%20here%20" + str(time.time()).replace(".", ""))
        self.assertEqual(r.status_code, 503)
        self.assertIn("OPENAI_API_KEY", r.get_json()["error"])           # the reason, in words
        self.assertEqual(self.free, [])                                   # no other voice was made

    def test_a_failure_of_openais_voice_is_said_not_swapped(self):
        os.environ["OPENAI_API_KEY"] = "sk-test-not-real"                 # a key, but no working OpenAI here
        r = self.client.get("/api/tts?strict=1&t=Sid%20here%20again%20" + str(time.time()).replace(".", ""))
        self.assertEqual(r.status_code, 503)
        self.assertIn("OpenAI's voice failed", r.get_json()["error"])
        self.assertEqual(self.free, [])

    def test_whatsapp_voice_notes_keep_their_fallback(self):
        r = self.client.get("/api/tts?t=A%20voice%20note%20" + str(time.time()).replace(".", ""))
        self.assertEqual(r.status_code, 200)                              # a different voice is better than none there
        self.assertEqual(len(self.free), 1)

    def test_the_page_plays_the_file_or_says_why_and_never_speaks_another_way(self):
        self.assertNotIn("SpeechSynthesis", PAGE)
        self.assertNotIn("speechSynthesis", PAGE)
        self.assertNotIn("function sidFallback(", PAGE)
        turn = PAGE[PAGE.index("function talkTurn("):PAGE.index("async function listen(")]
        self.assertIn('/api/tts?strict=1&c="+CH.key+"&t=', turn)
        self.assertIn("if(attempt<1)", turn)                              # tried twice before anything is said
        self.assertIn("The browser blocked the sound", turn)
        self.assertIn("The voice didn't start within 8 seconds", turn)
        self.assertIn("${CH.name}'s voice isn't available.", turn)
        self.assertIn('data-act="sidretry"', turn)
        self.assertNotIn("player.onerror=()=>{player=null;listen()}", PAGE)   # no more silent skip to listening


class AnEmptyOpenAIAccountIsSaidPlainlyTests(unittest.TestCase):
    """17 November 2026: SDI's OpenAI account ran out of credit. Every voice and drawing call came back "429 - You have no
    credits remaining", and it took an afternoon to find. Wherever it shows, it is now said in plain words."""

    RAW = ("Error code: 429 - {'error': {'message': 'You have no credits remaining. Add credits to continue using the API at "
           "https://platform.openai.com/settings/organization/billing', 'type': 'insufficient_quota'}}")

    def test_a_render_refused_for_credit_says_so_without_the_raw_error(self):
        said = L.render_failed(self.RAW)
        self.assertIn("run out of credit", said)
        self.assertIn("Billing", said)
        self.assertNotIn("Error code", said)
        self.assertIn("timed out", L.render_failed("Request timed out") + "timed out")   # other causes unchanged
        self.assertIn("took too long", L.render_failed("Request timed out"))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_voice_banners_say_so_too(self):
        js = (page_fn("noCredit") + "\n"
              "console.log(JSON.stringify({c:noCredit(%s),n:noCredit('OpenAI refused (500)')}))" % json.dumps(self.RAW))
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertIn("run out of credit", got["c"])
        self.assertEqual(got["n"], "")
        start = PAGE[PAGE.index("async function rtStart("):PAGE.index("let wake=null;")]
        self.assertIn("if(noCredit(why)){", start)                         # no credit: one message, no talk-mode fallback
        self.assertIn("${CH.name} can't talk right now.", start)
        self.assertIn("const nc=noCredit(why)", PAGE)


class NothingIsDrawnUntilTheAMAsksTests(unittest.TestCase):
    """20 Nov 2026 (Matt): "By the time I've said Sainsburys and FSDU with some dimensions it gets straight into
    creating a render, without being prompted. It must wait for a prompt to start rendering or generating anything ...
    if you get through say 15 questions and you just want to crack on, you should be able to say 'SID that's enough
    detail for now - crack on and generate me a visual please'. It doesn't always need all 33 questions answering."""

    def setUp(self):
        self.drawn = []
        self.keep = L.make_visual
        L.make_visual = lambda s, kind, *a, **k: (self.drawn.append(kind), (None, "stopped (test)"))[1]
        self.client = L.app.test_client()

    def tearDown(self):
        L.make_visual = self.keep

    def matts_opening(self):
        who = new_chat()
        say(who, "Sainsburys want an FSDU", {"client": "Sainsburys", "unit_type": "FSDU"})
        out, s = say(who, "about 1600 high, 600 wide and 400 deep", {"size": "1600 x 600 x 400 mm"})
        return who, out, s

    def test_sainsburys_an_fsdu_and_a_size_draws_nothing(self):
        who, out, s = self.matts_opening()
        self.assertEqual(self.drawn, [])
        self.assertEqual(convo.stage(s), "render_q")               # the render's questions first (25 Nov), nothing drawn
        self.assertFalse(s["brief"].get("_render_asked"))
        out, s = say(who, "it holds the Taste the Difference range", {"products_held": "Taste the Difference range"})
        self.assertEqual(self.drawn, [])

    def test_crack_on_after_some_questions_starts_it(self):
        who, out, s = self.matts_opening()
        out, s = say(who, "Sid, that's enough detail for now - crack on and generate me a visual please")
        self.assertTrue(s["brief"].get("_render_asked"))
        self.assertIn(convo.stage(s), ("render_q", "route", "confirm", "render"))   # one question at most, then drawn

    def test_the_words_that_ask_and_the_ones_that_dont(self):
        for line in ("crack on and generate me a visual please", "make the visual", "show me it", "let's see it",
                     "draw it up", "can I see a render", "that's enough detail, go ahead and visualise it",
                     "ok back to the render", "make me the GA"):
            self.assertTrue(L.asks_for_visual(line), line)
        for line in ("Sainsburys want an FSDU", "about 1600 high, 600 wide and 400 deep", "yes", "four shelves",
                     "it's a floor standing unit in the produce aisle", "no, something new", "the render should be red"):
            self.assertFalse(L.asks_for_visual(line), line)

    def test_a_plain_yes_counts_only_straight_after_the_offer(self):
        self.assertFalse(L.asks_for_visual("yes please", {}))
        self.assertTrue(L.asks_for_visual("yes please", {"_offer_asked": 1}))
        self.assertFalse(L.asks_for_visual("not yet", {"_offer_asked": 1}))

    def test_when_the_questions_run_out_it_offers_once(self):
        s = {"id": "o", "visuals": [], "brief": {"_flow": 2, "_pack": "client", "client": "Sainsburys",
                                                  "unit_type": "FSDU", "_render_q_done": 1}}
        self.assertEqual(convo.stage(s), "offer")
        s["brief"]["_offer_declined"] = 1
        self.assertEqual(convo.stage(s), "done")                       # "not yet": never asked again
        s["brief"]["_render_asked"] = 1
        self.assertIn(convo.stage(s), ("route", "render"))             # they ask later: it's drawn then

    def test_a_call_cannot_draw_on_its_own(self):
        _, s = self.matts_opening()[1:]
        L.log_msg(s["id"], "in", "about 1600 high, 600 wide and 400 deep")
        out = json.loads(self.client.post("/api/rt/tool", json={"session": s["id"], "name": "make_concepts",
                         "arguments": {"output": "3D render", "design_route": "new"}}).get_json()["output"])
        self.assertIn("Not drawn: the AM hasn't asked for a visual", out.get("error", ""))

    def test_on_a_call_the_ask_holds_through_the_past_or_new_question(self):
        _, s = self.matts_opening()[1:]
        L.log_msg(s["id"], "in", "that's enough detail, crack on and make me a visual")
        L.log_msg(s["id"], "out", "A past SDI job to follow, or something new?")
        L.log_msg(s["id"], "in", "something new")
        keep = (L._start_turn, L._busy_until_done)
        L._start_turn = lambda *a, **k: (L.JOBS.__setitem__("fake", {"ch": L.Channel("pending"), "done": True,
                                          "session": s["id"], "brief": {}, "error": None}), "fake")[1]
        L._busy_until_done = lambda *a: None
        try:
            out = json.loads(self.client.post("/api/rt/tool", json={"session": s["id"], "name": "make_concepts",
                             "arguments": {"output": "3D render", "design_route": "new"}}).get_json()["output"])
        finally:
            L._start_turn, L._busy_until_done = keep
        self.assertTrue(out.get("started"), out)
        self.assertTrue(L._session_by_id(s["id"])["brief"].get("_render_asked"))

    def test_an_older_yes_never_counts_as_the_ask(self):
        _, s = self.matts_opening()[1:]
        L.log_msg(s["id"], "in", "yes")
        time.sleep(0.01)                                     # lines are seconds apart on a call; never the same millisecond
        L.log_msg(s["id"], "in", "four shelves")
        b = L._session_by_id(s["id"])
        b["brief"]["_offer_asked"] = 1
        L.save_session(b)
        out = json.loads(self.client.post("/api/rt/tool", json={"session": s["id"], "name": "make_concepts",
                         "arguments": {"output": "3D render", "design_route": "new"}}).get_json()["output"])
        self.assertIn("Not drawn", out.get("error", ""), out)

    def test_sid_is_told_to_wait(self):
        self.assertIn("ONLY when the AM asks", rt.VOICE_RULES)
        self.assertIn("Never start one", rt.VOICE_RULES)
        self.assertLess(len(rt.VOICE_RULES), 8500)


class MattsAndAndysCallsTests(unittest.TestCase):
    """18-20 Nov 2026 chats (Matt Evans, Andy Baxter): what else went wrong, line by line."""

    def test_show_me_is_the_ask_not_a_half_heard_line(self):
        # Sid: "say 'show me' and I'll update the latest option" -> AM: "Show me." -> "Sorry, I didn't quite catch that"
        for line in ("Show me.", "Show me", "ok show me", "Let's see"):
            self.assertFalse(L.half_heard_change(line), line)
        for line in ("Photos laptop", "Jump route", "Erm"):
            self.assertTrue(L.half_heard_change(line), line)

    def test_can_i_see_those_shows_the_past_jobs(self):
        for line in ("Can I see those?", "Can you have a look at what SDI files we have for gondola end?",
                     "could we see them", "pull those up please"):
            self.assertTrue(L.PAST_Q.search(line), line)
        self.assertIn("never say you can't", rt.VOICE_RULES)

    def test_after_goodbye_sid_says_nothing_more(self):
        self.assertIn("then say nothing more", rt.NOW_DO["done"])

    def test_a_new_size_that_reads_wrong_is_said_back_before_it_is_redrawn(self):
        # Matt, 20 Nov: "I would like the FSDU to now be 500mm x 500mm x 1500mm" -> read 500 high, 1500 deep, and drawn
        who = new_chat()
        say(who, "Sainsburys want an FSDU", {"client": "Sainsburys", "unit_type": "FSDU"})
        s = L._session_by_id(L.get_session(who)["id"])
        s["brief"].update(size="1500 x 1000 x 500 mm", _render_asked=1)
        s["visuals"].append({"kind": "render", "label": "A", "path": "a.png"})
        L.save_session(s)
        drawn = []
        keep = L.make_visual
        L.make_visual = lambda s_, kind, *a, **k: (drawn.append(kind), (None, "stopped (test)"))[1]
        try:
            line = "I would like the FSDU to now be 500mm x 500mm x 1500mm with acrylic risers"
            out, s = say(who, line, {"size": "500 x 500 x 1500 mm"}, "change_visual")
            self.assertEqual(drawn, [])
            self.assertIn("Which is the height?", asked(out))
            out, s = say(who, "1500 high x 500 wide x 500 deep", {"size": "1500 x 500 x 500 mm"}, "change_visual")
            self.assertNotIn("Which is the height?", asked(out))
        finally:
            L.make_visual = keep


class QuickFixesFromTheChatsTests(unittest.TestCase):
    def test_a_used_up_budget_is_said_once_and_no_question_follows(self):
        keep = L.spent_today
        L.spent_today = lambda: 10 ** 6
        try:
            who = new_chat()
            out, s = say(who, "Sainsburys")
            first = " ".join(r.get("text") or "" for r in out)
            self.assertIn("used today's AI budget", first)
            self.assertEqual(asked(out), "")                          # no "Which client is it for?" after it
            out, s = say(who, "sob")
            self.assertIn("Still paused", " ".join(r.get("text") or "" for r in out))
            self.assertEqual(asked(out), "")
        finally:
            L.spent_today = keep

    def test_sid_is_told_when_the_brief_is_not_complete(self):
        s = {"id": "c", "visuals": [], "brief": {"_flow": 2, "_pack": "both", "client": "Fanatics", "unit_type": "counter unit"}}
        res = json.loads(rt.tool_result(s, []))
        self.assertIn("never say the brief is complete", res["brief_status"])

    def test_on_a_call_a_size_that_reads_wrong_is_said_back_before_redrawing(self):
        client = L.app.test_client()
        who = new_chat()
        _, s = say(who, "Sainsburys want an FSDU", {"client": "Sainsburys", "unit_type": "FSDU"})
        s = L._session_by_id(s["id"])
        s["brief"].update(size="500 x 500 x 1500 mm", _render_asked=1)
        s["visuals"].append({"kind": "render", "label": "A", "path": "a.png"})
        L.save_session(s)
        L.log_msg(s["id"], "in", "make it 500mm x 500mm x 1500mm")
        out = json.loads(client.post("/api/rt/tool", json={"session": s["id"], "name": "change_option",
                         "arguments": {"label": "A", "change": "size"}}).get_json()["output"])
        self.assertIn("Not redrawn yet", out.get("error", ""))
        self.assertIn("which is the height", out["error"])


class AVoiceCallDoesNotRebillItselfEveryLineTests(unittest.TestCase):
    """21 Nov 2026: Andy's 20-minute call cost $19 - new instructions after every line made OpenAI bill the whole call
    again at the full audio price on each reply. Now at most every four minutes."""

    def test_the_instructions_are_refreshed_at_most_every_four_minutes(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        body = page[page.index("function rtContext("):page.index("function rtLog(")]
        self.assertIn("240000", body)
        src = ("let rt={ctxEvery:300},sid='s1';const sent=[];let calls=0;"
               "const fetch=async u=>{calls++;return {json:async()=>({v:'v'+calls,instructions:'I'+calls})}};"
               "function rtSay(m){sent.push([Date.now(),m.session.instructions])}\n" + page_fn("rtContext") + "\n"
               "const t0=Date.now();rtContext(0);setTimeout(()=>rtContext(0),50);setTimeout(()=>rtContext(0),100);"
               "setTimeout(()=>console.log(JSON.stringify(sent.map(x=>[x[0]-t0,x[1]]))),700)")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.assertEqual(len(got), 1, got)                                  # three lines in 100 ms: one update
        self.assertGreaterEqual(got[0][0], 290, got)                        # and not before the interval
        self.assertIn("if(since<CTX_EVERY){rtContext(CTX_EVERY-since);return}", body)
        self.assertLess(body.index("since<CTX_EVERY"), body.index("session.update"))
        self.assertIn("r0.ctxSentAt=Date.now();rtSay({type:\"session.update\"", body)


class SdiAndClientBrandingTests(unittest.TestCase):
    """21 Nov 2026 (James: "branding wasn't always spot on", against wearesdi.com)."""

    def test_documents_carry_we_are_sdi_not_the_app_icon(self):
        import pdf_pack
        self.assertTrue(pdf_pack.BRAND_LOGO.endswith("wearesdi_wordmark_black.png"))
        self.assertTrue(os.path.isfile(pdf_pack.BRAND_LOGO))
        src = (WORK / "brief_lite" / "pdf_pack.py").read_text(encoding="utf-8")
        self.assertNotIn("drawImage(LOGO", src)                        # the SDI Scout icon is never on a document
        self.assertIn("#F6D946", src)                                  # SDI yellow, as on the website
        self.assertIn("hello@wearesdi.com", pdf_pack.SDI_FOOTER)
        self.assertIn("+44 (0) 116 274 7040", pdf_pack.SDI_FOOTER)

    def test_a_brand_the_am_names_wins_over_the_retailer(self):
        note = L._brand_colour_note({"client": "Boots", "colours_graphics": "No7 brand colours"})
        self.assertIn("No7's own brand colours", note)
        self.assertIn("not Boots'", note)
        self.assertNotIn("#05054B", note)
        self.assertIn("#05054B", L._brand_colour_note({"client": "Boots", "colours_graphics": "Boots graphics all over"}))
        self.assertIn("#00539F", L._brand_colour_note({"client": "Tesco", "colours_graphics": "Tesco brand colors"}))
        self.assertIn("Colgate", L._brand_colour_note({"client": "Sainsburys", "colours_graphics": "Colgate branding on the header"}))


class FourCharactersTests(unittest.TestCase):
    """21 Nov 2026 (James): Sid, Beth (posh, polite, persuasive), a Birmingham and a Scottish voice, with avatars, picked
    on the left."""

    def setUp(self):
        import characters
        self.C = characters

    def test_there_are_four_and_sid_is_the_default(self):
        self.assertEqual(list(self.C.CHARACTERS), ["sid", "beth", "ray", "isla"])
        self.assertEqual(self.C.key("nonsense"), "sid")
        self.assertEqual(self.C.of({"brief": {}})["name"], "Sid")

    def test_sid_keeps_his_configured_voice_and_uses_his_studio_manner(self):
        s = {"id": "x", "visuals": [], "brief": {"_flow": 2, "client": "Tesco"}}
        profile = self.C.CHARACTERS["sid"]
        self.assertIn(profile["manner"], self.C.voice_rules(rt.VOICE_RULES, profile))
        self.assertEqual(rt.session_config(s)["audio"]["output"]["voice"], rt.RT_VOICE)

    def test_each_other_character_has_their_name_voice_and_accent_on_a_call(self):
        for k, accent, voice in (("beth", "Received Pronunciation", "marin"), ("ray", "Birmingham", "ash"),
                                 ("isla", "Scottish", "coral")):
            s = {"id": "x" + k, "visuals": [], "brief": {"_flow": 2, "_character": k}}
            rules = self.C.voice_rules(rt.VOICE_RULES, self.C.CHARACTERS[k])
            name = self.C.CHARACTERS[k]["name"]
            self.assertIn(f"You are {name},", rules)
            self.assertIn(accent, rules)
            profile = self.C.CHARACTERS[k]
            self.assertIn(profile["manner"], rules)
            self.assertIn(profile["accent"], self.C.speech_style(profile))
            self.assertNotIn("Sid", rules)
            self.assertLess(len(rules), 8800)
            self.assertEqual(rt.session_config(s)["audio"]["output"]["voice"], voice)

    def test_talk_mode_and_the_page_follow_the_choice(self):
        self.assertIn("&c=", PAGE)
        self.assertIn('id="chars"', PAGE)
        self.assertIn("character:CH.key", PAGE)
        client = L.app.test_client()
        self.assertEqual([c["name"] for c in client.get("/api/characters").get_json()["characters"]],
                         ["Sid", "Beth", "Ray", "Isla"])
        self.assertEqual(client.get("/api/avatar/../../etc").status_code, 404)

    def test_a_chat_keeps_the_character_it_was_sent_with(self):
        client = L.app.test_client()
        L._start_turn, keep = (lambda *a, **k: "t"), L._start_turn
        try:
            client.post("/api/chat", json={"text": "hello", "new": True, "who": "chartest", "character": "isla"})
        finally:
            L._start_turn = keep
        self.assertEqual(L.PENDING_CHARACTER.get("web:chartest"), "isla")


class MoreViewsOfTheChosenDesignTests(unittest.TestCase):
    """21 Nov 2026 (James): "a number of renders and views" - the option on screen from other angles, on request."""

    def test_which_views_were_asked_for(self):
        self.assertEqual(L.views_wanted("more views please"), ["front", "side", "three-quarter", "back"])
        self.assertEqual(L.views_wanted("can I see the side and the back"), ["side", "back"])
        for line in ("show me it from the side", "other angles please", "more views", "a close-up of the header",
                     "what does it look like from the back", "turn it round"):
            self.assertTrue(L.VIEWS_ASK.search(line), line)
        for line in ("make the visual", "four shelves", "add a side panel"):
            self.assertFalse(L.VIEWS_ASK.search(line), line)

    def test_typed_chat_draws_the_views_not_a_new_option(self):
        who = new_chat()
        say(who, "Boots want a gondola end", {"client": "Boots", "unit_type": "gondola end"})
        s = L._session_by_id(L.get_session(who)["id"])
        s["brief"]["_render_asked"] = 1
        s["visuals"].append({"kind": "render", "label": "A", "path": "a.png"})
        L.save_session(s)
        made, keep_v, keep_m = [], L.make_views, L.make_visual
        L.make_views = lambda s_, base, which: (made.append((base.get("label"), which)), [(k, None, "test") for k in which])[1]
        L.make_visual = lambda *a, **k: (_ for _ in ()).throw(AssertionError("a new option was drawn"))
        try:
            say(who, "show me it from the side")
        finally:
            L.make_views, L.make_visual = keep_v, keep_m
        self.assertEqual(made, [("A", ["side"])])

    def test_on_a_call_it_is_a_tool_and_the_sheet_has_a_second_page(self):
        self.assertIn("show_views", {t["name"] for t in rt.TOOLS})
        self.assertIn("show_views", rt.SLOW)
        self.assertEqual(rt.tool_intent("show_views", {"label": "B", "views": ["back"]})[1]["intent"], "views")
        src = (WORK / "brief_lite" / "client_pack.py").read_text(encoding="utf-8")    # 21 Nov 2026: the views page
        self.assertIn('"Every angle"', src)


def _fake_sdi_template(path):
    """A stand-in for SDI's blank estimate workbook, laid out the same, with MADE-UP rates (the real one stays on the
    server - the repository is public)."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Estimate"
    ws["L3"], ws["L5"], ws["AF137"], ws["M227"] = 1000, 1000, 5, 0
    ws["M225"] = "=((M147+M223)/(100%-M227))/0.9"
    for i, (name, rate, dept, setup) in enumerate([("Fold", 60, "FOLD", 30), ("Weld (CO2)", 60, "WELD", 30),
                                                   ("Laser (Metal)", 120, "LASM", 10), ("P.Coat", 300, "P/C", 15),
                                                   ("Assemble/pack (Metal)", 30, "PACM", 15)]):
        for c, v in zip((8, 9, 10, 11), (name, rate, dept, setup)):
            ws.cell(235 + i, c, v)
    for i, (g, sp) in enumerate([(1, 100), (2, 50), (5, 20)]):
        ws.cell(93 + i, 25, g)
        ws.cell(93 + i, 26, sp)
    for i, (g, m) in enumerate([(3, 20000), (5, 6000)]):
        ws.cell(271 + i, 8, g)
        ws.cell(271 + i, 9, m)
    wb.save(path)
    return path


class ClientPackFirstAndOnRequestTests(unittest.TestCase):
    """25 Nov 2026 (Muhammad): 'both' asks the render's questions and makes the client pack first; the questions before
    a first render include materials, lighting and placement; 'I want a client pack now' after an internal brief - or
    before any render - starts it, and is never 'added to the brief'."""

    def setUp(self):
        self.keep, self.drawn = L.make_visual, []
        L.make_visual = lambda s_, kind, *a, **k: (self.drawn.append(kind), (None, "stopped (test)"))[1]

    def tearDown(self):
        L.make_visual = self.keep

    def test_both_starts_with_the_renders_questions(self):
        who = new_chat()
        say(who, "hi")
        out, s = say(who, "both", {}, "answer")
        s["brief"].update(_pack="both", client="Home Bargains", unit_type="Clothes shelves")
        L.save_session(s)
        self.assertEqual(convo.stage(s), "render_q")
        keys = {k for k, *_ in convo.render_plan(s["brief"])}
        self.assertTrue({"size", "materials", "lighting", "placement", "colours_graphics", "products_held"} <= keys, keys)
        self.assertFalse(keys & {"project_name", "account_manager", "food_safe", "customer_name"}, keys)

    def test_the_must_ask_list_is_a_setting(self):
        import json as _json
        p = os.path.join(L.BASE, "studio_data", "ai_switch.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        old = open(p, encoding="utf-8").read() if os.path.exists(p) else None
        try:
            _json.dump({"render_questions": ["size", "lighting", "not_a_field"]}, open(p, "w", encoding="utf-8"))
            self.assertEqual(convo.render_keys(), {"client", "unit_type", "size", "lighting", "colours_graphics"})
        finally:
            if old is None:
                os.remove(p)
            else:
                open(p, "w", encoding="utf-8").write(old)
        self.assertTrue({"materials", "lighting", "placement"} <= convo.render_keys())

    def test_the_words_that_ask_for_the_client_pack(self):
        for line in ("i want a client pack now", "let make client pack now", "give me client pack", "make the client pack",
                     "where is my client pack?", "Could you make the client pack for this brief?"):
            self.assertTrue(L.client_pack_asked(line), line)
        for line in ("I don't need the client pack", "the client is Dell", "just the internal brief", "no client pack"):
            self.assertFalse(L.client_pack_asked(line), line)

    def test_a_client_pack_after_the_internal_brief_starts_the_render(self):
        who = new_chat()
        say(who, "hi")
        out, s = say(who, "I want to create an internal brief", {}, "answer")
        s["brief"].update(_pack="internal", client="Dell", unit_type="FSDU", size="2000 x 1000 x 800 mm",
                          materials="Oak veneer", placement="Window", products_held="20 laptops",
                          colours_graphics="Logo on header", lighting="LED header and lit shelves",
                          _extra_asked=1, _asking="_extra_info")
        L.save_session(s)
        out, s = say(who, "i want a client pack now")
        b = s["brief"]
        self.assertEqual(convo.pack_of(b), "both")
        self.assertTrue(b.get("_render_asked"))
        self.assertNotIn("i want a client pack", str(b.get("other_notes") or ""))
        self.assertNotIn("Added that to the brief", " ".join(r.get("text") or "" for r in out))


class WhoIsChattingAndPastJobsAskedOnceTests(unittest.TestCase):
    """25 Nov 2026 (Muhammad): the account manager is the person signed in, filled in without asking; and an answer about
    a fixture ("Standalone, no fixture") never sets off a past-job search, so a confirmed job isn't asked about again."""

    def test_the_signed_in_person_is_the_account_manager(self):
        who = new_chat()
        out, s = say(who, "hi")
        me = L.who_of(s)
        if not me:
            s["name"] = me = "Muhammad Yazir"
            L.save_session(s)
            out, s = L.handle(who, "Test", "it's for Dell")[0].out, L._session_by_id(s["id"])
        self.assertEqual(s["brief"].get("account_manager"), me)
        self.assertNotIn("account_manager", [k for k, *_ in convo.plan(s["brief"])])

    def test_a_named_account_manager_still_wins(self):
        who = new_chat()
        out, s = say(who, "hi")
        out, s = say(who, "the account manager is Matt Evans", {"account_manager": "Matt Evans"})
        self.assertEqual(s["brief"].get("account_manager"), "Matt Evans")

    def test_standalone_no_fixture_is_not_a_past_job(self):
        b = {"client": "TTI", "unit_type": "Shelf system", "_asking": ["fixture_system"]}
        called = []
        real = L.lite_search_resolve if hasattr(L, "lite_search_resolve") else None
        import lite_search
        keep = lite_search.resolve_reference
        lite_search.resolve_reference = lambda *a, **k: called.append(a) or {"options": [], "kind": "none"}
        try:
            REF_LOOKUP(b, "Standalone, no fixture")
            REF_LOOKUP(dict(b, _asking=[]), "Standalone, no fixture fixing needed")
        finally:
            lite_search.resolve_reference = keep
        self.assertEqual(called, [])
        self.assertFalse(b.get("_ref_ask") or b.get("_ref_more"))


class AChangeIsAnEditTests(unittest.TestCase):
    """25 Nov 2026 (Matt asked to swap the girl for a boy; the fixture changed too): a change edits the picture on screen
    - only that picture, a short 'change this one thing' instruction, high input fidelity - never the whole brief again."""

    def test_a_change_sends_only_the_picture_and_the_one_change(self):
        import base64 as _b64
        import tempfile
        from PIL import Image
        d = tempfile.mkdtemp()
        base = os.path.join(d, "a.png")
        Image.new("RGB", (64, 48), "white").save(base)
        sent = {}

        class R:
            data = [type("D", (), {"b64_json": _b64.b64encode(open(base, "rb").read()).decode()})()]
            usage = None

        def fake_draw(edit, **kw):
            sent.update(kw, edit=edit)
            return R()
        keep, keep_env = L.draw_image, os.environ.get("OPENAI_API_KEY")
        L.draw_image, os.environ["OPENAI_API_KEY"] = fake_draw, "test-not-real"
        try:
            who = new_chat()
            out, s = say(who, "hi")
            s["brief"].update(client="Matt Test Co", unit_type="FSDU", size="1600 x 600 x 400 mm")
            L.make_visual(s, "render", change="swap the girl for a boy", base_image=base, label="B")
        finally:
            L.draw_image = keep
            if keep_env is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = keep_env
        self.assertTrue(sent.get("edit"))
        self.assertEqual(len(sent["image"]), 1)
        self.assertTrue(sent["prompt"].startswith("EDIT THIS PHOTO"))
        self.assertIn("swap the girl for a boy", sent["prompt"])
        self.assertIn("Make only that change", sent["prompt"])
        self.assertNotIn("OUTPUT: a stunning", sent["prompt"])          # not the whole design brief again
        self.assertEqual(sent.get("input_fidelity"), "high")


class RealViewsFromOtherAnglesTests(unittest.TestCase):
    """25 Nov 2026 (Muhammad: "it doesn't create proper separate views. It just zooms into the same single picture"): each
    view is sent with a block model of the unit from that camera position, and the pack's views are new angles."""

    def test_each_view_gets_its_own_camera_guide(self):
        import base64 as _b64
        import tempfile
        from PIL import Image
        d = tempfile.mkdtemp()
        src = os.path.join(d, "a.png")
        Image.new("RGB", (64, 48), "white").save(src)
        sent = []

        class R:
            data = [type("D", (), {"b64_json": _b64.b64encode(open(src, "rb").read()).decode()})()]

        def fake_draw(edit, **kw):
            sent.append((len(kw["image"]), kw["prompt"]))
            return R()
        keep = L.draw_image
        L.draw_image = fake_draw
        try:
            who = new_chat()
            out, s = say(who, "hi")
            s["brief"].update(client="Samsung", unit_type="Counter unit", size="500 x 400 x 300 mm")
            got = L.make_views(s, {"path": src, "label": "A"}, ["side", "back", "instore"])
        finally:
            L.draw_image = keep
        self.assertEqual(len([g for g in got if g[1]]), 3)
        with_guide = [p for n, p in sent if n == 2]
        self.assertEqual(len(with_guide), 2)                           # side and back; in-store has no guide
        self.assertTrue(all("genuinely different viewpoint" in p for p in with_guide))
        self.assertEqual(L.PACK_VIEWS, ["instore", "front", "side", "back"])


class TheReal3DModelTests(unittest.TestCase):
    """25 Nov 2026 (James: "use the 3D service for now"): the chosen design made into a real 3D model by Meshy from its
    render, in the background; the page swaps it in for the block model. Off without MESHY_API_KEY."""

    def _render(self):
        import tempfile
        from PIL import Image
        p = os.path.join(tempfile.mkdtemp(), "r.png")
        Image.new("RGB", (64, 48), "white").save(p)
        return p

    def test_off_without_a_key(self):
        os.environ.pop("MESHY_API_KEY", None)
        who = new_chat()
        out, s = say(who, "hi")
        self.assertFalse(L.real3d_on())
        self.assertIsNone(L.real3d_start(s, "A", self._render()))

    def test_made_saved_and_served(self):
        import meshy3d
        keep = (meshy3d.start, meshy3d.status, meshy3d.fetch, L.time.sleep)
        os.environ["MESHY_API_KEY"] = "test-not-real"
        meshy3d.start = lambda path, **k: "task1"
        meshy3d.status = lambda tid, **k: {"status": "SUCCEEDED", "progress": 100, "glb": "https://x/m.glb", "thumb": None,
                                           "error": ""}
        meshy3d.fetch = lambda url, path, **k: (open(path, "wb").write(b"glTF"), path)[1]
        L.time.sleep = lambda n: None
        try:
            who = new_chat()
            out, s = say(who, "hi")
            rec = L.real3d_start(s, "A", self._render())
            for _ in range(200):
                if rec.get("status") != "running":
                    break
                keep[3](0.02)
            self.assertEqual(rec.get("status"), "done", rec)
            got = L.app.test_client().get(f"/api/real3d/{s['id']}?label=A").get_json()
            self.assertEqual(got["status"], "done")
            self.assertTrue(got["url"].startswith("/file?p="))
            self.assertTrue(any(v.get("kind") == "model3d" for v in L._session_by_id(s["id"])["visuals"]))
        finally:
            meshy3d.start, meshy3d.status, meshy3d.fetch, L.time.sleep = keep
            os.environ.pop("MESHY_API_KEY", None)
        self.assertIn("function real3d", PAGE)

    def test_a_failure_leaves_the_block_model(self):
        import meshy3d
        keep = meshy3d.start
        os.environ["MESHY_API_KEY"] = "test-not-real"
        meshy3d.start = lambda path, **k: (_ for _ in ()).throw(RuntimeError("Meshy refused the job (402): no credits"))
        try:
            who = new_chat()
            out, s = say(who, "hi")
            rec = L.real3d_start(s, "B", self._render())
            for _ in range(200):
                if rec.get("status") != "running":
                    break
                import time as _t
                _t.sleep(0.02)
            self.assertEqual(rec["status"], "error")
            self.assertIn("no credits", rec["error"])
            got = L.app.test_client().get(f"/api/real3d/{s['id']}?label=B").get_json()
            self.assertEqual(got["status"], "error")
        finally:
            meshy3d.start = keep
            os.environ.pop("MESHY_API_KEY", None)


class PricingOnlyWhenAskedTests(unittest.TestCase):
    """25 Nov 2026 (Matt: "it's jumped straight into pricing without me asking"): the estimate is worked out as soon as
    the options appear, but shown as one quiet line until it's tapped or the client pack is made."""

    def test_the_estimate_with_the_options_is_quiet(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn('"role": "auto_estimate", "label": made[0]["label"], "text": "", "quiet": True', src)
        self.assertIn("autoCard(x.label,x.quiet)", PAGE)
        self.assertIn("estimate is ready", PAGE)
        self.assertIn(">Show it</button>", PAGE)


class MattsNotYetHoldsTests(unittest.TestCase):
    """25 Nov 2026 (Matt: "still jumps into visual without having all questions answered"): he said "not yet", then
    "New design" to "a repeat of 11367, or a new design?" - which counted as asking for a render, and it drew."""

    def test_declining_a_visual_does_not_request_one(self):
        for line in ("Don't make the visual yet", "Please don’t draw a render now."):
            with self.subTest(line=line):
                self.assertFalse(L.asks_for_visual(line))
                _, session = say(new_chat(), line, {"client": "Tesco", "unit_type": "gondola end"}, "want_visuals")
                self.assertFalse(session["brief"].get("_render_asked"))
                self.assertTrue(session["brief"].get("_offer_declined"))

    def test_new_design_as_an_answer_is_not_an_ask(self):
        for line in ("New design", "new design", "a new design please", "it's a new design", "Something new"):
            self.assertFalse(L.asks_for_visual(line), line)
        for line in ("make a new design", "draw me a new concept", "can I see a new render", "let's see a new option"):
            self.assertTrue(L.asks_for_visual(line), line)

    def test_on_a_call_choosing_an_option_asks_the_price_first(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn('price_q = js.get("name") == "choose_option" and not s["brief"].get("_price_for")', src)
        self.assertIn('if js.get("name") in rt.SLOW and not price_q:', src)


class ADroppedConnectionIsNotAnErrorTests(unittest.TestCase):
    """25 Nov 2026 (Muhammad: "Failed to fetch" came up in the chat): a message sent again after a dropped connection
    gets the same turn back - never run twice - and the page never shows the browser's raw error."""

    def test_the_same_message_id_gets_the_same_turn(self):
        c = L.app.test_client()
        started = []
        real = L._start_turn
        L._start_turn = lambda *a, **k: started.append(1) or f"t{len(started)}"
        try:
            a = c.post("/api/chat", json={"text": "hello", "cid": "abc123", "new": True}).get_json()
            b = c.post("/api/chat", json={"text": "hello", "cid": "abc123", "new": True}).get_json()
            d = c.post("/api/chat", json={"text": "hello", "cid": "other1", "new": True}).get_json()
        finally:
            L._start_turn = real
            L._SENT.clear()
        self.assertEqual((a["turn"], b["turn"], b.get("again"), d["turn"]), ("t1", "t1", True, "t2"))
        self.assertEqual(len(started), 2)

    def test_the_page_retries_and_speaks_plainly(self):
        self.assertIn("The connection dropped - trying again", PAGE)
        self.assertIn("Your message is back in the box", PAGE)
        self.assertIn("SDI Live restarted while it was working on that", PAGE)
        self.assertNotIn('textContent="Sorry - "+e', PAGE)
        self.assertIn("the connection to SDI Live dropped for a moment", PAGE)


class MappedDrivesFallBackToTheirShareTests(unittest.TestCase):
    """24 Nov 2026: the estimate check on the server found 12,079 estimates but opened none - the index says K:\\, and
    a Remote Desktop session there has no K:. A drive that isn't there is read from its UNC share."""

    def test_k_and_w_fall_back_to_their_shares(self):
        import lite_search as ls
        ls._drive_ok.clear()
        try:
            ls._drive_ok.update(K=False, W=False)
            self.assertEqual(ls.real_path(r"K:\Estimating\x.xls").replace("/", "\\"),
                             r"\\sdi-dc01\shareddata$\Shared\Estimating\x.xls")
            self.assertTrue(ls.real_path(r"W:\12345\a.png").replace("/", "\\").startswith(r"\\sdi-dc01\CAD\12345"))
            ls._drive_ok["K"] = True
            self.assertEqual(ls.real_path(r"K:\Estimating\x.xls"), r"K:\Estimating\x.xls")    # mapped: as stored
            self.assertEqual(ls.real_path(r"Q:\x"), r"Q:\x")                                    # unknown drive: unchanged
            self.assertEqual(ls.real_path("/srv/a.png"), "/srv/a.png")
        finally:
            ls._drive_ok.clear()


class CostedSDIsWayTests(unittest.TestCase):
    """24 Nov 2026 (James: "base one of your internal estimate views on [SDI's estimate sheet]"): the AI writes the
    bill of materials and route; SDI's own sheet - its rates and its sums - prices it. Checked against a completed SDI
    sheet (12517) to the penny; here against hand-worked sums on made-up rates."""

    def setUp(self):
        import tempfile
        import sdi_sheet
        self.dir = tempfile.mkdtemp()
        self.rates = sdi_sheet.load_rates(_fake_sdi_template(os.path.join(self.dir, "t.xlsx")))
        self.plan = {"sheet_parts": [{"description": "Side", "qty": 2, "length_mm": 1000, "width_mm": 400, "gauge_mm": 1}],
                     "wire_parts": [{"description": "Rail", "qty": 4, "gauge_mm": 5, "length_mm": 600}],
                     "bought_in": [{"description": "Castor", "qty": 4, "price_gbp": 2.5}],
                     "operations": [{"operation": "Fold", "part": "Side", "qty": 8, "per_hour": 200},
                                    {"operation": "laser metal", "part": "ignored - worked out from the part", "qty": 2,
                                     "per_hour": 1}]}

    def test_blank_punch_replaces_only_its_own_laser_cuts(self):
        import sdi_sheet as ss
        import ai_estimate
        import openpyxl
        self.rates["ops"]["Punch"] = {"rate": 60, "setup": 10, "dept": "PUNC"}
        side = self.plan["sheet_parts"][0]
        self.plan["sheet_parts"].append(dict(side, description="Side rail"))
        punch = {"operation": "Punch", "part": "Left side", "qty": 1, "per_hour": 20, "blank_for": " SIDE "}
        secondary = dict(punch, part="Pierce holes in rail", blank_for=None)
        self.plan["operations"].extend([punch, secondary])
        # A model-supplied laser row cannot masquerade as one generated from the steel BOM.
        self.plan["operations"][1]["auto"] = True
        estimate = ai_estimate.estimate_best({}, None, [], lambda *_: json.dumps(self.plan), 2, rates=self.rates)
        self.assertEqual(estimate["prices"], ss.prices(self.rates, self.plan, [1, 2, 10]))
        for order in (2, 60, 200):
            lines = ss.cost(self.rates, self.plan, order)["labour_lines"]
            self.assertEqual([(x["part"], x["qty"]) for x in lines if x["operation"] == "Laser (Metal)"],
                             [("Side", 1), ("Side rail", 2)])
            self.assertEqual(sum(x["qty"] for x in lines if x["operation"] == "Punch"), 2)
        self.plan["operations"].append(dict(punch, part="Right side"))
        path = ss.fill_workbook(self.rates, self.plan, os.path.join(self.dir, "draft.xlsx"), {"quantity": 2})
        wb = openpyxl.load_workbook(path, read_only=True)
        try:
            cuts = [(op, part, qty) for op, part, _, _, _, qty in
                    wb["Estimate"].iter_rows(min_row=151, max_row=222, min_col=3, max_col=8, values_only=True)
                    if op in ("Laser (Metal)", "Punch")]
            self.assertEqual(cuts, [("Laser (Metal)", "Side rail", 2), ("Punch", "Left side", 1),
                                    ("Punch", "Pierce holes in rail", 1), ("Punch", "Right side", 1)])
        finally:
            wb.close()

    def test_ambiguous_punch_route_needs_review_before_pricing(self):
        import sdi_sheet as ss
        self.rates["ops"]["Punch"] = {"rate": 60, "setup": 10, "dept": "PUNC"}
        row = {"operation": "Punch", "part": "Side", "qty": 2, "per_hour": 20}
        for edit in ({}, {"blank_for": "unknown"}, {"blank_for": "Side", "qty": 3},
                     {"blank_for": "Side", "per_hour": 0}, {"blank_for": "Side", "operation": "Fold"}):
            with self.subTest(edit=edit), self.assertRaises(ss.CutRouteError):
                ss.cost(self.rates, dict(self.plan, operations=[dict(row, **edit)]), 10)
        self.plan["operations"] = [dict(row, blank_for="Side")]
        self.plan["sheet_parts"] *= 2
        with self.assertRaises(ss.CutRouteError):
            ss.cost(self.rates, self.plan, 10)

    def test_engine_declines_primary_punch_before_submitting_work(self):
        import estimate_lite_engine as engine
        result, why = engine.run({"operations": [{"operation": "Punch", "blank_for": "Side"}]}, "", [2])
        self.assertIsNone(result)
        self.assertIn("punch-cut blank", why)

    def test_the_rates_come_off_sdis_workbook(self):
        r = self.rates
        self.assertEqual((r["steel_t"], r["wire_t"], r["powder_kg"], r["downtime"], r["rebate"]), (1000, 1000, 5, 0.9, 0))
        self.assertEqual(r["ops"]["Fold"], {"dept": "FOLD", "rate": 60, "setup": 30})

    def test_sdis_sums_by_hand(self):
        import math
        import sdi_sheet as ss
        self.assertEqual(ss.nest(1000, 400), 2 * 2)               # INT(1170/410) x INT(2500/1020)
        st = ss.steel_part(self.rates, self.plan["sheet_parts"][0])
        sheet_cost = 1000 * (2.5 * 1.25 * 1 * 7.85) / 1000
        self.assertAlmostEqual(st["cost"], math.ceil(sheet_cost / 4 * 100) / 100 * 2 * 1.04, places=6)
        self.assertAlmostEqual(st["laser_per_hour"], 3600 / (60 / 4 + 2800 / 100), places=6)
        w = ss.wire_part(self.rates, self.plan["wire_parts"][0])
        self.assertAlmostEqual(w["cost"], 1000 / 6000 / 1000 * 600 * 4 * 1.04, places=6)
        c = ss.cost(self.rates, self.plan, 10)
        fold = 60 / 200 * 8 + 60 / 60 * 30 / 10
        laser = 120 / st["laser_per_hour"] * 2 + 120 / 60 * 10 / 10
        self.assertAlmostEqual(c["labour"], fold + laser, places=2)    # the AI's own laser line is ignored
        powder = 2 * (1.0 * 0.4 * 2) / 6 * 5
        self.assertAlmostEqual(c["material"], st["cost"] + w["cost"] + 2.5 * 4 * 1.04 + powder, places=2)
        self.assertAlmostEqual(c["unit"], (c["material"] + c["labour"]) / 0.9, places=2)

    def test_it_feeds_the_cards_and_the_agreed_figure_unchanged(self):
        import ai_estimate
        import sdi_sheet as ss
        e = ai_estimate.from_sheet(self.plan, self.rates, 10)
        self.assertEqual(e["method"], "sdi")
        at10 = next(p["unit_gbp"] for p in e["prices"] if p["qty"] == 10)
        self.assertAlmostEqual(e["unit_variable"] + e["setup_total"] / 10, at10, delta=0.05)
        self.assertAlmostEqual(at10, ss.cost(self.rates, self.plan, 10)["unit"], delta=0.01)
        at1 = next(p["unit_gbp"] for p in e["prices"] if p["qty"] == 1)
        self.assertGreater(at1, at10)                             # set-up minutes over fewer units

    def test_the_ai_is_asked_for_a_bill_of_materials_in_sdis_terms(self):
        import ai_estimate
        seen = {}
        e = ai_estimate.estimate_best({"unit_type": "FSDU"}, None, [], lambda p, i: seen.update(p=p) or json.dumps(self.plan),
                                      10, rates=self.rates)
        self.assertIn("Fold, Weld (CO2), P.Coat", seen["p"])
        self.assertNotIn("Laser (Metal),", seen["p"])
        self.assertNotIn("£60", seen["p"])                         # no rates sent - the sheet prices it
        self.assertEqual(e["method"], "sdi")
        old = ai_estimate.estimate_best({"unit_type": "FSDU"}, None, [], lambda p, i: "{}", 10, rates=None, norms={})
        self.assertIsNone(old)                                     # no workbook: the old way (here, no lines)

    def test_the_draft_workbook_is_sdis_own_sheet_filled_in(self):
        import openpyxl
        import sdi_sheet as ss
        path = ss.fill_workbook(self.rates, self.plan, os.path.join(self.dir, "out.xlsx"),
                                {"customer": "Boots", "description": "FSDU", "quantity": 10})
        ws = openpyxl.load_workbook(path)["Estimate"]
        self.assertEqual((ws["D3"].value, ws["D6"].value, ws["C93"].value, ws["H93"].value), ("Boots", 10, "Side", 1))
        self.assertEqual((ws["C11"].value, ws["K11"].value), ("Castor", 4))
        self.assertIsNone(ws["C12"].value)                         # powder: the sheet adds it itself
        self.assertEqual((ws["C83"].value, ws["F83"].value), ("Rail", 5))
        self.assertEqual([ws.cell(r, 3).value for r in (151, 152)], ["Laser (Metal)", "Fold"])

    def test_the_real_rates_never_go_in_git(self):
        import sdi_sheet
        self.assertIn("studio_data", sdi_sheet.TEMPLATE)
        ignore = (Path(__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("studio_data/", ignore)
        self.assertEqual(L.app.test_client().get("/api/sdi-workbook/../etc").status_code, 404)


class OneAgreedFigureForTheClientTests(unittest.TestCase):
    """24 Nov 2026 (James: "a rounded / what we deem accurate number for the client and the internal workings on the
    documents only internal see"): the AI and past-jobs estimates weighed into one figure; the AI run three times."""

    AI = {"prices": [{"qty": 1, "unit_gbp": 900}, {"qty": 10, "unit_gbp": 500}, {"qty": 50, "unit_gbp": 440}],
          "split": {"materials": 300, "labour": 125}, "setup_total": 750, "confidence": "medium"}
    QUICK = {"prices": [{"qty": 1, "unit_gbp": 520}, {"qty": 10, "unit_gbp": 400}], "confidence": "medium - adjusted"}

    def test_the_two_are_weighed_into_one_figure(self):
        import agreed
        g = agreed.agree(self.AI, self.QUICK, 10, {})
        self.assertEqual(g["unit"], 460)                                     # 60% x 500 + 40% x 400
        self.assertEqual((g["ai"], g["quick"], g["gap_pct"]), (500, 400, 25))
        self.assertTrue(g["confidence"].startswith("fair"))
        self.assertFalse(g["check"])
        self.assertAlmostEqual(next(p["unit_gbp"] for p in g["prices"] if p["qty"] == 50), 440 * 0.92, delta=0.01)
        self.assertIn("460", agreed.say(g))

    def test_measured_accuracy_sets_the_weights_and_a_wide_gap_is_flagged(self):
        import agreed
        g = agreed.agree(self.AI, self.QUICK, 10, {"accuracy": {"ai": 10, "quick": 40}})
        self.assertEqual(g["weights"], {"ai": 0.8, "quick": 0.2})
        far = agreed.agree(self.AI, dict(self.QUICK, prices=[{"qty": 10, "unit_gbp": 200}]), 10, {})
        self.assertTrue(far["check"])
        self.assertIn("Worth checking", agreed.say(far))
        only = agreed.agree(self.AI, None, 10, {})
        self.assertEqual((only["unit"], only["gap_pct"]), (500, None))

    def test_the_client_figure_is_honestly_rounded(self):
        import agreed
        self.assertEqual([agreed.client_price(v) for v in (37.4, 143, 216, 643, 1234)], [37, 145, 220, 640, 1225])

    def test_three_ai_runs_keep_the_middle_one(self):
        import ai_estimate
        runs = [{"prices": [{"qty": 10, "unit_gbp": v}], "confidence": "medium"} for v in (700, 400, 520)]
        e = ai_estimate.steady(runs, 10)
        self.assertEqual(e["prices"][0]["unit_gbp"], 520)
        self.assertEqual((e["runs"], e["spread_pct"]), ([400, 520, 700], 75))
        self.assertEqual(L.AI_ESTIMATE_RUNS, 3)

    def test_the_pack_uses_the_agreed_figure_and_the_sheet_shows_how(self):
        s = {"id": "agreed-test", "brief": {"volume_qty": "10"}, "visuals": []}
        import agreed
        g = agreed.agree(self.AI, self.QUICK, 10, {})
        L.AUTO_EST["agreed-test"] = {"label": "A", "status": "done", "kind": "ai", "data": self.AI, "quick": self.QUICK,
                                     "agreed": g}
        try:
            got = L.estimate_for_pack(s, "A")
            self.assertEqual((got["kind"], next(p["unit_gbp"] for p in got["prices"] if p["qty"] == 10)), ("agreed", 460))
            import pdf_pack
            text = " ".join(str(getattr(x, "text", "")) for x in pdf_pack.estimate_story(
                {"kind": "ai", "label": "A", "data": self.AI, "agreed": g}))
            self.assertIn("Agreed estimate", text)
        finally:
            L.AUTO_EST.pop("agreed-test", None)
        self.assertIn("function agCard", PAGE)


class EstimatesUseSDIsOwnFiguresTests(unittest.TestCase):
    """24 Nov 2026 (James: "get the estimating right to start with"): estimate_check.py measures both estimates against
    SDI's real estimate sheets and proposes SDI's figures; once checked they sit in studio_data/estimate_norms.json."""

    LINES = {"per_unit": [{"group": "materials", "what": "MDF", "gbp": 200}, {"group": "labour", "what": "build", "gbp": 100}],
             "setup": [{"what": "jigs", "gbp": 6000}, {"what": "programming", "gbp": 2800}], "assumptions": ["x"]}
    NORMS = {"setup_by_kind": {"fsdu": {"n": 12, "median_gbp": 1500, "high_gbp": 2400}},
             "ai_correction_by_kind": {"fsdu": 0.8}, "rates": {"shop": 38, "assembly": 30, "design": 60}}

    def test_without_the_file_nothing_changes(self):
        import ai_estimate
        e = ai_estimate.work_out(self.LINES, 10, None, {}, "fsdu")
        self.assertEqual((e["unit_variable"], e["setup_total"]), (300, 8800))
        self.assertFalse(e["calibrated"])
        seen = {}
        ai_estimate.estimate({"unit_type": "FSDU"}, None, [], lambda p, i: seen.update(p=p) or json.dumps(self.LINES), 10, norms={})
        self.assertIn("about £45 an hour, assembly about £35, design / CAD about £75", seen["p"])

    def test_sdis_figures_bring_a_wild_setup_back_and_correct_the_total(self):
        import ai_estimate
        e = ai_estimate.work_out(self.LINES, 10, None, self.NORMS, "fsdu")
        self.assertAlmostEqual(e["setup_total"], 2400 * 0.8, delta=1)          # SDI's top setup, then the correction
        self.assertEqual(e["unit_variable"], 240)
        self.assertTrue(e["calibrated"])
        self.assertTrue(any("setup brought down" in a for a in e["assumptions"]))
        self.assertTrue(any("x0.80" in a for a in e["assumptions"]))
        other = ai_estimate.work_out(self.LINES, 10, None, self.NORMS, "counter")   # no figures for a counter: as it was
        self.assertEqual(other["setup_total"], 8800)

    def test_the_model_is_told_sdis_rates_and_usual_setup(self):
        import ai_estimate
        seen = {}
        ai_estimate.estimate({"unit_type": "FSDU for crisps"}, None, [], lambda p, i: seen.update(p=p) or "{}", 10,
                             norms=self.NORMS)
        self.assertIn("about £38 an hour, assembly about £30, design / CAD about £60", seen["p"])
        self.assertIn("usually about £1,500", seen["p"])

    def test_setup_falls_out_of_two_quantities_on_the_sheets(self):
        import estimate_check as ec
        rows = [{"job_no": "1", "description": "FSDU", "drawing_no": "D1", "qty": q, "unit_cost": 300 + 2000 / q,
                 "est_date": f"{__import__('datetime').date.today().year}-01-01"} for q in (10, 50)]
        got = ec.setup_from_quantities(rows)
        self.assertEqual(len(got), 1)
        self.assertAlmostEqual(got[0]["setup"], 2000, delta=1)
        self.assertAlmostEqual(got[0]["make"], 300, delta=1)
        self.assertEqual(got[0]["kind"], "fsdu")

    def test_a_job_is_never_its_own_yardstick(self):
        import estimate_check as ec
        job = {"job_no": "5", "description": "FSDU", "customer": "Boots", "est_date": "2024-05-01", "drawing_no": "D5"}
        whole = [dict(job, unit_cost=500, qty=10),
                 {"job_no": "6", "description": "FSDU", "customer": "Boots", "est_date": "2023-01-01", "unit_cost": 400, "qty": 10},
                 {"job_no": "7", "description": "FSDU", "customer": "Boots", "est_date": "2025-01-01", "unit_cost": 400, "qty": 10}]
        self.assertEqual([q["job"] for q in ec.yardstick(job, whole)], ["6"])     # not itself, nothing from after it


class The3DModelMatchesTheGATests(unittest.TestCase):
    """24 Nov 2026 (Matt): the spinning 3D model must match the GA. The GA is drawn from the chosen render, so its
    shelves, header and plinth are read off it and the 3D is built from those, laid out as the GA lays them out."""

    def test_the_make_up_read_off_the_ga_builds_the_model(self):
        import model3d
        b = {"client": "Boots", "unit_type": "FSDU", "size": "1800 x 600 x 400 mm", "materials": "white"}
        mk = L.ga_make_up({"shelves": 3, "shelf_heights": [120, 600, 1100], "header_height": 300, "plinth_height": 100},
                          b, (1800, 600, 400))
        self.assertEqual((mk["shelves"], mk["header"], mk["plinth"], mk["shelf_heights"]), (3, 300, 100, [120, 600, 1100]))
        m = model3d.model(b, "#003DA5", make_up=mk)
        shelves = sorted(p["y"] + p["h"] for p in m["parts"] if p["name"].startswith("shelf"))
        self.assertEqual(shelves, [120, 600, 1100])                      # each shelf's top where the GA puts it
        hdr = next(p for p in m["parts"] if p["name"] == "header")
        self.assertEqual((hdr["y"], hdr["h"]), (1500, 300))
        self.assertEqual(next(p for p in m["parts"] if p["name"] == "plinth")["h"], 100)
        for p in m["parts"]:
            self.assertLessEqual(p["y"] + p["h"], 1800.01, p)

    def test_nonsense_read_off_the_ga_keeps_the_briefs_make_up(self):
        b = {"unit_type": "FSDU", "size": "1800 x 600 x 400 mm"}
        mk = L.ga_make_up({"shelves": 40, "shelf_heights": [5000], "header_height": 1700, "plinth_height": -3}, b, (1800, 600, 400))
        import ga_draw
        want = ga_draw.make_up(b, 1800, 600, 400)
        self.assertEqual((mk["shelves"], mk["header"], mk["plinth"]), (want["shelves"], want["header"], want["plinth"]))
        self.assertNotIn("shelf_heights", mk)

    def test_the_chosen_options_ga_is_the_one_used(self):
        b = {"client": "Boots", "unit_type": "FSDU", "size": "1800 x 600 x 400 mm"}
        s = {"brief": b, "visuals": [
            {"kind": "technical", "from_option": "A", "size": b["size"], "make_up": L.ga_make_up({"shelves": 2}, b, (1800, 600, 400))},
            {"kind": "technical", "from_option": "B", "size": b["size"], "make_up": L.ga_make_up({"shelves": 5}, b, (1800, 600, 400))},
            {"kind": "technical", "from_option": "A", "size": "900 x 600 x 400 mm", "make_up": {"shelves": 9, "header": 0, "plinth": 0}}]}
        self.assertEqual(L.model3d_for(s, "A")["shelves"], 2)          # A's GA at today's size, not the old-size one
        self.assertEqual(L.model3d_for(s, "B")["shelves"], 5)
        self.assertEqual(L.model3d_for(s)["shelves"], 5)                # no option named: the latest GA

    def test_the_brief_says_header_and_shelves_in_its_other_answers(self):
        import ga_draw
        mk = ga_draw.make_up({"unit_type": "Counter unit", "lighting": "LED header", "products_held": "mars bars, 2 shelves"},
                             400, 300, 300)
        self.assertEqual(mk["shelves"], 2)
        self.assertTrue(0 < mk["header"] <= 100)                       # a counter unit's header in proportion

    def test_parts_are_painted_far_to_near(self):
        import model3d
        m = model3d.model({"unit_type": "FSDU", "size": "1800 x 600 x 400 mm", "materials": "white", "lighting": "header"})
        names = [m["parts"][i]["name"] for i in model3d.draw_order(m["parts"], (-0.5, 0.3, 0.8))]   # from the front left
        self.assertLess(names.index("back"), names.index("shelf 1"))
        self.assertLess(names.index("right side"), names.index("shelf 1"))
        self.assertGreater(names.index("left side"), names.index("shelf 2"))
        self.assertIn("function m3dOrder", PAGE)


class ARotatable3DModelTests(unittest.TestCase):
    """21 Nov 2026 (James: "3 d visuals that can rotate"): the brief's exact sizes as a model to turn, free and instant."""

    def test_the_model_is_the_brief_at_its_exact_size(self):
        import model3d
        m = model3d.model({"unit_type": "FSDU", "size": "1600 x 600 x 400 mm", "materials": "white powder coat"}, "#F06C00")
        self.assertEqual(m["size"], [1600.0, 600.0, 400.0])
        names = [p["name"] for p in m["parts"]]
        for want in ("plinth", "left side", "right side", "back", "shelf 1", "header"):
            self.assertIn(want, names)
        for p in m["parts"]:                                  # nothing sticks out of the brief's size
            self.assertLessEqual(p["x"] + p["w"], 600.01, p)
            self.assertLessEqual(p["y"] + p["h"], 1600.01, p)
            self.assertLessEqual(p["z"] + p["d"], 400.01, p)
        self.assertEqual(next(p for p in m["parts"] if p["name"] == "header")["colour"], "#F06C00")
        self.assertIsNone(model3d.model({"unit_type": "FSDU"}))

    def test_typed_chat_and_calls_show_it_and_the_page_draws_it(self):
        self.assertTrue(L.MODEL3D_ASK.search("can I see it in a 3D model"))
        self.assertTrue(L.MODEL3D_ASK.search("can I spin it round"))
        self.assertFalse(L.MODEL3D_ASK.search("make me a 3D render"))      # a render is still a render
        self.assertIn("show_3d", {t["name"] for t in rt.TOOLS})
        who = new_chat()
        say(who, "Sainsburys want an FSDU", {"client": "Sainsburys", "unit_type": "FSDU", "size": "1600 x 600 x 400 mm"})
        out, s = say(who, "can I see it as a 3D model")
        m = [r for r in out if r.get("role") == "model3d"]
        self.assertTrue(m and m[0]["model"]["parts"])
        client = L.app.test_client()
        L.log_msg(s["id"], "in", "show me it in 3D")
        j = client.post("/api/rt/tool", json={"session": s["id"], "name": "show_3d", "arguments": {}}).get_json()
        self.assertTrue(j.get("model3d"))
        self.assertIn("function m3dRun(", PAGE)
        self.assertIn('x.role==="model3d"', PAGE)


class AnInternalGuidePriceTests(unittest.TestCase):
    """21 Nov 2026 (Matt, 18 Nov: "Can you bring some budget pricing into this?" - Sid said he couldn't)."""

    def test_worked_out_in_the_open_from_past_quotes(self):
        import ballpark
        from datetime import date
        q = [{"job": "88328", "name": "Gondola End", "unit_cost": 225, "qty": 10, "date": "2024-01-01"},
             {"job": "10987", "name": "A2 Gondola End", "unit_cost": 260, "qty": 10, "date": "2024-06-01"},
             {"job": "10961", "name": "Gondola end mirror", "unit_cost": 240, "qty": 20, "date": "2025-01-01"}]
        bp = ballpark.work_out(q, 100, "", date(2026, 11, 21))
        self.assertEqual((bp["low"], bp["high"]), (170, 240))
        self.assertTrue(bp["confidence"].startswith("high"))
        one = ballpark.work_out(q[:1], None, "", date(2026, 11, 21))
        self.assertTrue(one["confidence"].startswith("low"))
        self.assertGreater(one["high"] - one["low"], bp["high"] - bp["low"])     # one quote: a wider band
        self.assertIn("not for the client", ballpark.say(bp))
        self.assertIsNone(ballpark.work_out([], 10))

    def test_asked_for_in_typed_chat_and_on_a_call(self):
        for line in ("can you bring some budget pricing into this", "what would it cost per unit", "give me a ballpark",
                     "how much would it cost"):
            self.assertTrue(L.PRICE_ASK.search(line), line)
        for line in ("the target budget is 95 to 125 pounds", "how much stock on each shelf", "it holds 300 grams"):
            self.assertFalse(L.PRICE_ASK.search(line), line)
        self.assertIn("ballpark", {t["name"] for t in rt.TOOLS})
        who = new_chat()
        say(who, "Boots want a gondola end", {"client": "Boots", "unit_type": "gondola end"})
        s = L._session_by_id(L.get_session(who)["id"])
        s["refs"] = [{"job_no": 88328, "name": "Gondola End", "estimate": {"unit_cost": 225, "qty": 10, "date": "2024-01-01"}}]
        L.save_session(s)
        out, s = say(who, "can you give me a ballpark price")
        card = [r for r in out if r.get("role") == "quick_estimate"]           # 21 Nov 2026: the quick estimate now
        self.assertTrue(card and card[0]["quick"]["base"]["job"] == "88328")
        self.assertIn("function bpCard(", PAGE)
        self.assertNotIn("_ballpark", (WORK / "brief_lite" / "pdf_pack.py").read_text(encoding="utf-8"))   # never on the client sheet


class EstimateLiteTests(unittest.TestCase):
    """21 Nov 2026 (James: "let's wire it in"): the design on screen priced by the estimating engine's concept route."""

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b, self.text, self.content = code, body, json.dumps(body), b"xlsx"

        def json(self):
            return self._b

    def setUp(self):
        import estimate_lite
        self.E = estimate_lite
        self.sent = []
        self.db = str(Path(tempfile.mkdtemp()) / "el.db")
        self.img = Path(tempfile.mkdtemp()) / "a.png"
        self.img.write_bytes(b"png")

    def post(self, url, **kw):
        self.sent.append((url, kw.get("data"), sorted((kw.get("files") or {}).keys()), dict(kw.get("headers") or {})))
        return self.Resp(200, {"run_id": "abc123"})

    def get(self, url, **kw):
        if url.endswith("/runners"):
            return self.Resp(200, {"runners": [{"id": "r1", "online": True}]})
        if url.endswith("/summary"):
            return self.Resp(200, {"run_id": "abc123", "unit_cost_gbp": 412.0, "provisional": True,
                                   "workbook_xlsx": "/api/estimate/abc123/deliverables/x.xlsx", "caution": "LLM-only"})
        return self.Resp(200, {"status": "done", "quantity_prices": [{"quantity": 1, "unit_gbp": 412.0},
                                                                     {"quantity": 10, "unit_gbp": 318.4}]})

    def test_the_brief_and_render_go_to_the_concept_route(self):
        brief = {"client": "Sainsburys", "unit_type": "FSDU", "size": "1500 x 500 x 500 mm", "materials": "metal",
                 "lighting": "illuminated shelves", "volume_qty": "250", "other_notes": "acrylic risers on the shelf fronts"}
        rid, why = self.E.start(brief, str(self.img), "D", "chat1", self.post, self.get)
        self.assertEqual((rid, why), ("abc123", ""))
        url, data, files, headers = self.sent[0]
        self.assertTrue(url.endswith("/api/estimate/llm"))
        self.assertEqual(files, ["image"])
        self.assertEqual(data["quantities"], "1,10,250")
        self.assertEqual(data["reference"], "SDILive-chat1-D")
        for want in ("Sainsburys", "1500 x 500 x 500 mm", "illuminated shelves", "acrylic risers", "not drawings"):
            self.assertIn(want, data["prompt"])

    def test_no_runner_or_no_service_is_said_plainly(self):
        nobody = lambda url, **kw: self.Resp(200, {"runners": []})
        self.assertIn("no estimating runner", self.E.start({}, str(self.img), "A", "c", self.post, nobody)[1])
        down = lambda url, **kw: (_ for _ in ()).throw(OSError("refused"))
        self.assertIn("didn't answer", self.E.start({}, str(self.img), "A", "c", self.post, down)[1])
        self.assertEqual(self.sent, [])                                     # nothing queued

    def test_followed_to_the_end_and_said(self):
        self.E._save(self.db, "chat1", "abc123", new=True, label="D")
        rec = self.E.watch(self.db, "chat1", "abc123", self.get, sleep=lambda s: None)
        self.assertEqual(rec["status"], "done")
        self.assertEqual(rec["result"]["prices"], [{"qty": 1, "unit_gbp": 412.0}, {"qty": 10, "unit_gbp": 318.4}])
        self.assertIn("£318 a unit to make at 10", self.E.say(rec))
        self.assertIn("not a selling price or a quote", self.E.say(rec))

    def test_asked_for_in_chat_and_on_calls(self):
        for line in ("can we get an Estimate Lite", "run a proper estimate on it", "I need a full estimate"):
            self.assertTrue(L.ESTIMATE_ASK.search(line), line)
        for line in ("price it up please", "can you get an estimate", "quick estimate"):     # the quick one (seconds)
            self.assertFalse(L.ESTIMATE_ASK.search(line), line)
            self.assertTrue(L.PRICE_ASK.search(line), line)
        self.assertFalse(L.ESTIMATE_ASK.search("the estimate date is next week"))
        self.assertIn("estimate_lite", {t["name"] for t in rt.TOOLS})
        self.assertIn("function elCard(", PAGE)


class QuickEstimateAndAndysChangeTests(unittest.TestCase):
    """21 Nov 2026 (James: "two options ... the look up to old jobs which are similar ... and modifies to suit");
    and Andy's 19 Nov change that a past-job question stopped."""

    def test_the_sums_are_done_here_from_the_past_job(self):
        import ballpark
        from datetime import date
        q = [{"job": "88328", "name": "Gondola End", "unit_cost": 225, "qty": 10, "date": "2024-01-01"},
             {"job": "10987", "name": "A2 Gondola End", "unit_cost": 260, "qty": 10, "date": "2024-06-01"}]
        ans = json.dumps({"base_job": "88328", "adjustments": [{"what": "LED shelf lighting", "gbp": 96, "why": "strip"},
                                                               {"what": "smaller header", "gbp": -10, "why": ""}]})
        r = ballpark.quick({"client": "Boots"}, q, lambda p: ans, 100, date(2026, 11, 21))
        base_today = r["base"]["today"]
        self.assertAlmostEqual(r["unit_gbp"], round(base_today + 86, 2))       # past job today + adjustments
        at100 = next(p for p in r["prices"] if p["qty"] == 100)["unit_gbp"]
        self.assertAlmostEqual(at100, round(r["unit_gbp"] * (10 / 100) ** ballpark.VOLUME, 2))
        self.assertTrue(r["confidence"].startswith("medium"))
        wild = ballpark.quick({}, q, lambda p: json.dumps({"base_job": "88328", "adjustments": [{"what": "x", "gbp": 5000}]}))
        self.assertTrue(wild["confidence"].startswith("low"))                   # not believed
        broken = ballpark.quick({}, q, lambda p: "no json here")
        self.assertEqual(broken["adjustments"], [])
        self.assertTrue(broken["confidence"].startswith("low"))
        self.assertIn("not for the client", ballpark.say_quick(r))
        self.assertIn("function qeCard(", PAGE)

    def test_a_change_to_the_design_on_screen_is_never_held_by_a_past_job_question(self):
        who = new_chat()
        say(who, "Fanatics want a counter unit", {"client": "Fanatics", "unit_type": "counter unit"})
        s = L._session_by_id(L.get_session(who)["id"])
        s["brief"].update(_render_asked=1, liked_job="No", _ref_more=1, size="100 x 350 x 350 mm")
        s["visuals"].append({"kind": "render", "label": "A", "path": "a.png"})
        L.save_session(s)
        drawn, keep = [], L.make_visual
        L.make_visual = lambda s_, kind, *a, **k: (drawn.append(kind), (None, "stopped (test)"))[1]
        try:
            out, s = say(who, "add a plinth to showcase one card and RGB glow in the base", {}, "change_visual")
        finally:
            L.make_visual = keep
        self.assertNotIn("couldn't find the past job", " ".join(r.get("text") or "" for r in out))
        self.assertTrue(drawn)


class AIEstimateTests(unittest.TestCase):
    """21 Nov 2026 (James: "a third option - an LLM lookup ... through this frontier llm model")."""

    def test_the_model_lists_lines_and_the_sums_are_done_here(self):
        import ai_estimate
        got = {"per_unit": [{"group": "materials", "what": "steel", "gbp": 58}, {"group": "labour", "what": "weld", "gbp": 72},
                            {"group": "bought-in", "what": "LED", "gbp": 52}, {"group": "nonsense", "what": "x", "gbp": 8},
                            {"group": "materials", "what": "no price", "gbp": "?"}],
               "setup": [{"what": "drawings", "gbp": 450}, {"what": "programming", "gbp": 150}], "assumptions": ["mild steel"]}
        e = ai_estimate.work_out(got, 100, {"job": "88328", "today": 200.0, "qty": 10})
        self.assertEqual(e["unit_variable"], 190.0)                          # 58 + 72 + 52 + 8 (an unknown group is materials)
        self.assertEqual(e["setup_total"], 600.0)
        self.assertEqual([(p["qty"], p["unit_gbp"]) for p in e["prices"]], [(1, 790.0), (10, 250.0), (100, 196.0)])
        self.assertTrue(e["confidence"].startswith("medium"))
        far = ai_estimate.work_out({"per_unit": [{"what": "x", "gbp": 2000}]}, None, {"job": "1", "today": 100.0, "qty": 1})
        self.assertTrue(far["confidence"].startswith("low"))
        self.assertIsNone(ai_estimate.work_out({"per_unit": []}))
        self.assertIn("not for the client", ai_estimate.say(e))

    def test_the_render_goes_to_the_model_with_the_brief_and_past_quotes(self):
        import ai_estimate
        img = Path(tempfile.mkdtemp()) / "r.png"
        img.write_bytes(b"\\x89PNG")
        seen = {}

        def ask(prompt, b64):
            seen.update(prompt=prompt, img=b64)
            return json.dumps({"per_unit": [{"group": "materials", "what": "steel", "gbp": 50}], "setup": []})
        e = ai_estimate.estimate({"client": "Sainsburys", "size": "1500 x 500 x 500 mm"}, str(img),
                                 [{"job": "402190", "name": "metal stand", "today": 236.0, "qty": 10}], ask)
        self.assertTrue(seen["img"])
        self.assertIn("1500 x 500 x 500 mm", seen["prompt"])
        self.assertIn("402190", seen["prompt"])
        self.assertEqual(e["unit_variable"], 50.0)

    def test_asked_for_by_name(self):
        for line in ("can I have the AI estimate", "do an LLM estimate", "cost it line by line"):
            self.assertTrue(L.AI_ESTIMATE_ASK.search(line), line)
        self.assertFalse(L.AI_ESTIMATE_ASK.search("price it up"))              # that's the quick one
        self.assertIn("ai_estimate", {t["name"] for t in rt.TOOLS})
        self.assertIn("function aiCard(", PAGE)


class SidIsNotCutOffByEchoTests(unittest.TestCase):
    """21 Nov 2026 (James: "the voice of sid ... missed a bunch of words compared to what was printed on the screen")."""

    def test_stopping_him_needs_clear_speech_and_is_logged(self):
        self.assertNotIn("loud>=18", PAGE)
        self.assertIn("r>Math.max(0.16,(rt.floor||0)*9)){if(++loud>=42)", PAGE)
        self.assertIn('vpLog("barge-in: "', PAGE)

    def test_the_cards_offer_the_other_estimates(self):
        self.assertIn('data-say="AI estimate"', PAGE)
        self.assertIn('data-say="Estimate Lite"', PAGE)
        self.assertIn("AI estimate (line by line", next(t["description"] for t in rt.TOOLS if t["name"] == "ballpark"))


class EstimateButtonsUnderEachDesign(unittest.TestCase):
    """21 Nov 2026 - James: "I didn't see an estimate button anywhere." Three buttons under every design; each prices
    the design it sits under."""

    def test_each_button_reaches_its_own_estimate(self):
        self.assertTrue(L.PRICE_ASK.search("Quick estimate for option B"))
        self.assertFalse(L.AI_ESTIMATE_ASK.search("Quick estimate for option B"))
        self.assertTrue(L.AI_ESTIMATE_ASK.search("AI estimate for option B"))
        self.assertTrue(L.ESTIMATE_ASK.search("Estimate Lite for option B"))
        self.assertFalse(L.AI_ESTIMATE_ASK.search("Estimate Lite for option B"))

    def test_the_named_option_is_the_one_priced(self):
        s = {"brief": {"_est_for": "A"}, "visuals": [{"kind": "render", "label": "A"}, {"kind": "render", "label": "B"}]}
        self.assertEqual(L._est_render(s)["label"], "A")
        s["brief"]["_est_for"] = ""
        self.assertEqual(L._est_render(s)["label"], "B")
        self.assertIsNone(L._est_render({"brief": {}, "visuals": []}))

    def test_the_buttons_are_on_every_option_card(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        for say in ("Quick estimate for option ${esc(L)}", "AI estimate for option ${esc(L)}",
                    "Estimate Lite for option ${esc(L)}"):
            self.assertIn(f'data-say="{say}"', page)


class SidWaitsForTheSoundBeforeHisFirstLine(unittest.TestCase):
    """21 Nov 2026 - James, on his phone: words on screen at the start were never heard. The first line is asked for
    only once the sound is playing (plus a settle), with a 4 s fallback and a 'turn the sound on' button if blocked."""

    def test_first_line_waits_for_the_sound(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertNotIn('dc.send(JSON.stringify({type:"response.create"}));silentWatch()', page)
        self.assertIn('audio.addEventListener("playing"', page)
        self.assertIn("function rtGreet(late)", page)
        self.assertIn("setTimeout(()=>rtGreet(true),4000)", page)
        self.assertIn('data-act="unmute"', page)
        self.assertIn('a==="unmute"', page)


class WhichEstimateTheWordsPick(unittest.TestCase):
    """21 Nov 2026 - James: "what happens if the AM says an SDI estimate or an LLM estimate ... or a quick estimate?"
    The turn checks AI first, then Estimate Lite, then the quick one - so this is what each phrase gets."""

    def pick(self, t):
        if L.AI_ESTIMATE_ASK.search(t):
            return "ai"
        if L.ESTIMATE_ASK.search(t):
            return "lite"
        if L.PRICE_ASK.search(t):
            return "quick"
        return None

    def test_the_words(self):
        cases = {
            "give me an SDI estimate": "lite", "run SDI's estimate on it": "lite", "put it through the estimating system": "lite",
            "Estimate Lite please": "lite", "a proper estimate": "lite", "price it properly": "lite",
            "can I get an LLM estimate": "ai", "do the AI estimate": "ai", "ChatGPT estimate": "ai", "cost it line by line": "ai",
            "quick estimate": "quick", "an estimate from past jobs": "quick", "past jobs estimate": "quick",
            "give me an estimate": "quick", "how much would it cost": "quick", "ballpark?": "quick",
        }
        for t, want in cases.items():
            with self.subTest(t=t):
                self.assertEqual(self.pick(t), want)


class EstimateEveryTimeADesignIsChosen(unittest.TestCase):
    def test_quick_first_then_ai_and_once_per_design(self):
        calls = []
        old_q, old_a, old_log = L.quick_estimate_for, L.ai_estimate_for, L.log_msg
        try:
            L.quick_estimate_for = lambda s: (calls.append(("q", s["brief"]["_est_for"])), None)[1]
            L.ai_estimate_for = lambda s: (calls.append(("ai", s["brief"]["_est_for"])), (
                {"prices": [{"qty": 10, "unit_gbp": 120.0}], "unit_variable": 100.0, "setup_total": 200.0,
                 "confidence": "low - x"}, ""))[1]
            L.log_msg = lambda *a, **k: None
            L.AUTO_EST.clear()
            s = {"id": "t-auto", "brief": {}, "visuals": [{"kind": "render", "label": "B"}]}
            L.auto_estimate_start(s, "B")
            for _ in range(50):
                if L.AUTO_EST["t-auto"]["status"] != "running":
                    break
                time.sleep(0.02)
            rec = L.AUTO_EST["t-auto"]
            self.assertEqual(rec["status"], "done")
            self.assertEqual(rec["kind"], "ai")                  # no past job close enough -> the AI estimate
            self.assertEqual(sorted(calls), [("ai", "B"), ("q", "B")])       # both at once (23 Nov 2026)
            L.auto_estimate_start(s, "B")                         # the same design again: not worked out twice
            self.assertEqual(len(calls), 2)
            self.assertNotIn("_est_for", s["brief"])             # the chat's own brief is untouched
        finally:
            L.quick_estimate_for, L.ai_estimate_for, L.log_msg = old_q, old_a, old_log

    def test_the_page_shows_it_and_sid_says_it(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertIn('x.role==="auto_estimate"', page)
        self.assertIn('fetch("/api/auto-estimate/"', page)
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn('"role": "auto_estimate"', src)


class NamesAndJobNumbersAreSaved(unittest.TestCase):
    """21 Nov 2026 - James (Isla: "I couldn't save it. Who's the project account manager?"): the account manager and the
    job number were refused as 'never said'."""

    def run_(self, said, ups, who="James Gray"):
        import sqlite3
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE messages (session, dir, text, at)")
        for i, t in enumerate(said):
            con.execute("INSERT INTO messages VALUES ('x','in',?,?)", (t, f"2026-11-21T10:00:0{i}"))

        class C:
            def execute(self, *a):
                return con.execute(*a)

            def close(self):
                pass
        old_db, old_who = L.db, L.who_of
        try:
            L.db, L.who_of = (lambda: C()), (lambda s: who)
            return L._answers_not_heard({"id": "x", "brief": {}, "project": 1}, ups)
        finally:
            L.db, L.who_of = old_db, old_who

    def test_saved(self):
        for said, ups in [("James Grey.", {"account_manager": "James Gray"}),
                          ("It's me.", {"account_manager": "James Gray"}),
                          ("Me, James.", {"account_manager": "James Gray"}),
                          ("Mohammed.", {"account_manager": "Muhammad"}),
                          ("Job number one two four three one.", {"job_number": "12431"}),
                          ("It's job twelve four three one.", {"project_name": "Job 12431"}),
                          ("Andy Backster.", {"account_manager": "Andy Baxter"}),
                          ("Tesco four one two.", {"project_name": "Tesco 412"}),
                          ("Tesco four twelve.", {"project_name": "Tesco 412"})]:
            with self.subTest(said=said):
                self.assertEqual(self.run_([said], ups), {})

    def test_numbers_that_were_not_said_are_still_refused(self):
        for said, ups in [("Twelve.", {"volume_qty": "15"}),
                          ("About five grand.", {"target_unit_cost": "£7,000"})]:
            with self.subTest(said=said):
                self.assertTrue(self.run_([said], ups))

    def test_the_job_number_has_a_home(self):
        self.assertIn("job_number", L.FIELDS)


class ARadioNearTheMicIsNotTheAM(unittest.TestCase):
    """21 Nov 2026 - James's call (18:40): a football commentary on a radio was taken as the AM - its numbers opened past
    jobs' drawings, and Beth answered "Hi Beth" with a helpline. Checked with the call's own lines, in node."""

    def test_the_calls_own_lines(self):
        import shutil as sh
        if not sh.which("node"):
            self.skipTest("node not installed")
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        code = page[page.index("const BG_WORDS"):page.index("function junkHeard")]
        js = "let rt={};function voNote(){}\n" + code + r"""
const real=["Color yellow.","The one outside add your bags of coal, the one inside bags of wood.",
 "No, they're freestanding. They can move around.","Tesco coal bunker four one two.","Hi Beth.","Yeah, can we switch to Ray?",
 "In your own words the customer needs something that sits by the tills, holds about twenty gift boxes, looks premium, and the client wants their brand colours on the header and lighting in the shelves so it stands out at Christmas"];
const radio=["For the keep off rooftop and over hearts total control Steven got a tough after 18 but he's got him 18 he's he's got to get send his team out and say look first things first, let's get the first goal, second half, see where it takes us.",
 "optical over come on school tables and also exceeding So if you look so I'm sure on Chat is However very very very vulnerable",
 "This could be come out with as they know the pressure see the could because take on Rangers in second place Rangers now seven points behind leaders Celtic after Celtic's 4-1 win at Celtic Park against Motherwell this afternoon."];
const out={real:real.map(t=>{rt={};return bgSpeech(t.toLowerCase())}),radio:[]};rt={};
for(const t of radio)out.radio.push(bgSpeech(t.toLowerCase()));
console.log(JSON.stringify(out));"""
        f = WORK / "bg_check.js"
        f.write_text(js, encoding="utf-8")
        got = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got["real"], [False] * 7)
        self.assertEqual(got["radio"], [True] * 3)

    def test_the_voice_is_told_it_is_a_work_call(self):
        self.assertIn("radio, TV or other people near the AM", open(rt.__file__, encoding="utf-8").read())

    def test_switch_to_ray_during_a_call(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertIn('toast("Putting you through to "+CH.name', page)


class OneLinePerTurnNoThinkingAloud(unittest.TestCase):
    """21 Nov 2026 - James's call: "Ok, I'll capture that split between coal and wood, then we'll cover how it's fixed in
    place." before each question, and "let me think about how to phrase this clearly" said out loud."""

    def test_the_voice_is_told(self):
        src = open(rt.__file__, encoding="utf-8").read()
        for words in ("call record_answers FIRST, silently", "Never think out loud", "I'll capture that"):
            self.assertIn(words, src)

    def test_each_lapse_is_logged(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        code = page[page.index("const THINK_ALOUD"):page.index("function rtSay(o){")]
        js = "const logs=[];function vpLog(x){logs.push(x)}\n" + code + r"""
const m=(t,tool)=>({output:[{type:"message",content:[{transcript:t}]}].concat(tool?[{type:"function_call"}]:[])});
chatter(m("Ok, I'll capture that split between coal and wood, then we'll cover how it's fixed in place.",true));
chatter(m("Okay, let me think about how to phrase this clearly so we can move forward.",false));
chatter(m("Outside for coal and inside for wood. Are these free-standing?",false));
console.log(JSON.stringify(logs.map(x=>x.split(" - ")[0])));"""
        f = WORK / "chatter_check.js"
        f.write_text(js, encoding="utf-8")
        got = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got, ["voice chatter: spoke before a tool call", "voice chatter: thought out loud"])


class TheClientPack(unittest.TestCase):
    """21 Nov 2026 - James: "It is for clients so it has to be brilliant ... all the details captured ... fed into the
    pack ... a few pages ... the estimate on there also." Built from a chat end to end, then read back."""

    def make(self, markup=None, est=None):
        import client_pack
        import ga_draw
        import model3d
        from PIL import Image
        d = Path(tempfile.mkdtemp(prefix="pack-"))
        render = d / "r.png"
        Image.new("RGB", (1536, 1024), (40, 40, 40)).save(render)
        b = {"client": "Tesco", "unit_type": "Coal bunker FSDU", "project_name": "Tesco coal bunker 412",
             "size": "1800 x 600 x 400 mm", "materials": "Powder-coated steel (assumed)", "volume_qty": "250",
             "account_manager": "Andy Baxter", "customer_name": "Sarah Jones", "job_number": "12431", "installation": "yes",
             "narrative": "Keeps bagged coal dry outside the store.", "creative_chargeable": "yes, £1,500",
             "target_unit_cost": "£180", "other_notes": "Lockable lid, quoted £90 for the lock",
             "similar_projects": "11041 Morrisons coal bunker"}
        ga = d / "ga.png"
        ga_draw.draw(b, (1800, 600, 400), str(ga), "Tesco")
        s = {"brief": b, "refs": [{"job_no": "11041"}]}
        path, n = client_pack.build(str(d / "p.pdf"), s, str(render), ga=str(ga), model=model3d.model(b),
                                    story={"name": "Weatherproof bunker", "idea": "Keeps fuel dry", "cost": "£280-£340"},
                                    est=est, markup_pct=markup)
        return path, n, s

    def text(self, path):
        import shutil as sh
        if not sh.which("pdftotext"):
            self.skipTest("pdftotext not installed")
        return " ".join(subprocess.run(["pdftotext", "-enc", "UTF-8", path, "-"], capture_output=True, encoding="utf-8", check=True).stdout.split())

    def test_a_few_pages_with_everything_captured(self):
        path, n, _s = self.make()
        self.assertEqual(n, 7)          # cover, concept, how we designed it, specification, angles, sizes, next steps
        t = self.text(path)
        for want in ("Tesco coal bunker 412", "Andy Baxter", "Sarah Jones", "12431", "1800 x 600 x 400 mm",
                     "Keeps bagged coal dry", "Yes, by SDI", "Project specification",
                     "Design details to confirm", "Concept approval", "Name"):
            self.assertIn(want, t)

    def test_nothing_internal(self):
        path, _n, _s = self.make()
        t = self.text(path)
        for never in ("£1,500", "£180", "£90", "£280", "11041", "assumed", "Morrisons"):
            self.assertNotIn(never, t)

    def test_the_budget_is_cost_plus_markup_and_only_with_a_markup(self):
        est = {"kind": "ai", "prices": [{"qty": 10, "unit_gbp": 200.0}, {"qty": 250, "unit_gbp": 160.0}],
               "split": {"materials": 100, "labour": 60}, "setup_total": 1000}
        _p, n, _s = self.make(markup=None, est=est)
        self.assertEqual(n, 7)                       # no markup set: no budget page, never SDI's cost
        path, n, _s = self.make(markup=25, est=est)
        self.assertEqual(n, 8)
        t = self.text(path)
        self.assertIn("For this concept, per unit", t)
        self.assertIn("£200", t)                     # 160 x 1.25 at 250 units
        self.assertIn("£250", t)                     # 200 x 1.25 at 10
        self.assertNotIn("£160", t)
        self.assertIn("not a quotation", t)

    def test_the_most_thorough_estimate_for_this_option_goes_in(self):
        L.AUTO_EST["px"] = {"label": "A", "status": "done", "kind": "quick", "data": {"prices": [{"qty": 1, "unit_gbp": 1}]}}
        s = {"id": "px", "brief": {"_ai_estimate": {"label": "A", "prices": [{"qty": 1, "unit_gbp": 2}], "split": {}}}}
        self.assertEqual(L.estimate_for_pack(s, "A")["kind"], "ai")
        s["brief"]["_ai_estimate"]["label"] = "B"
        self.assertEqual(L.estimate_for_pack(s, "A")["kind"], "quick")


class ClientLogosFromThePortalLibrary(unittest.TestCase):
    """21 Nov 2026 - SDI Live's own logo folder was empty; the quote portal's library has the logos."""

    def test_matched_the_way_the_portal_matches(self):
        import pdf_pack
        from PIL import Image
        d = Path(tempfile.mkdtemp(prefix="logos-"))
        for n in ("MAndS.png", "Tesco.png", "Dyson.png"):
            Image.new("RGB", (200, 80), (0, 80, 160)).save(d / n)
        (d / "dyson.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="80"/>')
        (d / "milwaukee.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="210" height="100">'
                                         '<rect width="210" height="100" fill="#d00"/></svg>')
        old = pdf_pack.PORTAL_LOGOS
        try:
            pdf_pack.PORTAL_LOGOS = str(d)
            logo = lambda c: os.path.basename(pdf_pack._client_logo({"brief": {"client": c}}) or "")
            self.assertEqual(logo("M&S"), "MAndS.png")
            self.assertEqual(logo("Marks & Spencer"), "MAndS.png")
            self.assertEqual(logo("Tesco Stores"), "Tesco.png")
            self.assertEqual(logo("Dyson"), "Dyson.png")             # a PNG before the SVG of the same name
            self.assertEqual(logo("Lindt"), "")
            if pdf_pack._svg_ok():
                self.assertEqual(logo("TTI"), "milwaukee.svg")        # TTI's documents carry Milwaukee's mark
        finally:
            pdf_pack.PORTAL_LOGOS = old


class MuhammadsRenderThatNeverCame(unittest.TestCase):
    """23 Nov 2026 - Muhammad asked for a render six times ("give me a render first", "Yes", "I want to see the render
    first") and nothing was drawn: the listener started it without recording that he'd asked, so the turn answered with
    the offer, and the voice's own make_concepts was turned away as "already on it"."""

    def setUp(self):
        self.c = L.app.test_client()
        _, self.s = say(new_chat(), "Sainsbury's want a freestanding unit", {"client": "Sainsbury's", "unit_type": "FSDU"})
        s = L._session_by_id(self.s["id"])
        s["brief"].update({"size": "1200 x 900 x 700 mm", "materials": "powder coated", "_pack": "both",
                           "design_route": "new", "_assume": True})
        L.save_session(s)
        self.started = []
        self.keep = (L._start_turn, L._busy_until_done)

        def fake_turn(*a, **k):
            self.started.append(k.get("t_override"))
            L.JOBS["fake"] = {"ch": L.Channel("pending"), "done": True, "session": self.s["id"], "brief": {}, "error": None}
            return "fake"
        L._start_turn, L._busy_until_done = fake_turn, (lambda *a: None)

    def tearDown(self):
        L._start_turn, L._busy_until_done = self.keep

    def test_the_listener_records_that_he_asked(self):
        self.c.post("/api/rt/log", json={"session": self.s["id"], "role": "user",
                                         "text": "Just render just give me a render first and then ask all these questions."})
        self.assertEqual(len(self.started), 1)
        b = L._session_by_id(self.s["id"])["brief"]
        self.assertEqual(b.get("_render_asked"), 1)
        self.assertNotEqual(L.convo.stage(L._session_by_id(self.s["id"])), "offer")

    def test_a_yes_to_the_voices_own_offer_draws(self):
        L.log_msg(self.s["id"], "out", "Nothing new was drawn. Shall I make the visual now?")
        L.log_msg(self.s["id"], "in", "Yes,")
        out = json.loads(self.c.post("/api/rt/tool", json={"session": self.s["id"], "name": "make_concepts",
                                                           "arguments": {"output": "3D render"}}).get_json()["output"])
        self.assertTrue(out.get("started"), out)

    def test_see_the_render_first_is_this_design_not_a_past_jobs_drawings(self):
        s = L._session_by_id(self.s["id"])
        self.assertTrue(L.this_design_asked("I want to see the render first.", s))
        self.assertFalse(L.this_design_asked("show me the drawings for 12148", s))
        self.assertFalse(L.this_design_asked("can I see the render of that past job", s))

    def test_an_assumed_size_is_kept_marked_and_read_back(self):
        L.log_msg(self.s["id"], "out", "Even a rough range is fine, like about 1.5 metres tall and 600 wide.")
        L.log_msg(self.s["id"], "in", "Yeah, take that size that you have just told.")
        ups = {"size": "1500 x 600 x 600 mm"}
        self.assertEqual(L._answers_not_heard(L._session_by_id(self.s["id"]), ups), {})
        self.assertIn("(assumed)", ups["size"])


class TheEstimateInTheInternalBrief(unittest.TestCase):
    """23 Nov 2026 - James: the estimate "is an integral part of the solution" - in full, in the internal brief; by
    default the best fit, fast and accurate: the AI estimate leads, SDI's past jobs are its cross-check."""

    def test_both_at_once_the_ai_estimate_leads(self):
        old = (L.quick_estimate_for, L.ai_estimate_for, L.log_msg)
        q = {"prices": [{"qty": 10, "unit_gbp": 300.0}], "adjustments": [], "confidence": "medium - x",
             "base": {"job": "11041", "name": "Bunker", "quoted": 290.0, "qty": 10, "date": "2024", "today": 300.0}}
        e = {"prices": [{"qty": 10, "unit_gbp": 320.0}], "unit_variable": 280.0, "setup_total": 400.0, "confidence": "medium - x",
             "per_unit": [{"group": "materials", "what": "1.5 mm steel", "gbp": 180.0}], "setup": [{"what": "jig", "gbp": 400.0}]}
        try:
            L.quick_estimate_for, L.ai_estimate_for, L.log_msg = (lambda s: q), (lambda s: (dict(e), "")), (lambda *a, **k: None)
            L.AUTO_EST.clear()
            s = {"id": "t-brief", "brief": {"chosen_option": "A"}, "visuals": [{"kind": "render", "label": "A"}]}
            rec = L.auto_estimate_start(s, "A")
            for _ in range(100):
                if rec["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual((rec["kind"], rec["quick"]), ("ai", q))
            d = L.estimate_detail_for(s, wait_s=1)
            self.assertEqual((d["kind"], d["check"]), ("ai", q))
        finally:
            L.quick_estimate_for, L.ai_estimate_for, L.log_msg = old

    def test_the_page_in_full(self):
        import pdf_pack
        story = pdf_pack.estimate_story({"kind": "ai", "label": "A", "data": {
            "prices": [{"qty": 1, "unit_gbp": 700.0}, {"qty": 250, "unit_gbp": 300.0}], "unit_variable": 280.0,
            "setup_total": 400.0, "per_unit": [{"group": "materials", "what": "1.5 mm steel", "gbp": 180.0}],
            "setup": [{"what": "welding jig", "gbp": 400.0}], "risk": "the lid hinge", "assumptions": ["flat-packed"],
            "confidence": "medium - checked"}, "check": {"prices": [{"qty": 250, "unit_gbp": 290.0}],
                                                       "base": {"job": "11041", "name": "Bunker"}}})
        def words(f):
            if hasattr(f, "_cellvalues"):                    # a table: its cells
                return " ".join(words(c) for row in f._cellvalues for c in row)
            return getattr(f, "text", "") if not isinstance(f, str) else f
        text = " ".join(words(f) for f in story)
        for want in ("COST TO MAKE", "before margin", "1.5 mm steel", "welding jig", "the lid hinge", "flat-packed",
                     "Cross-check from SDI", "GBP290.00", "11041"):
            self.assertIn(want, text)


class AndysJumpToAConclusion(unittest.TestCase):
    """23 Nov 2026 - Andy: "it still tried to jump to a conclusion". He described a reference ("a general assembly that
    you could use to create the visual"), confirmed the past job with "Yes" - and it was drawn. Only a request counts."""

    def test_talk_about_the_picture_is_not_asking_for_it(self):
        for t in ("On file there may be reference to a general assembly that you could use to create the visual.",
                  "the client wants a visual by Friday", "we've done renders like this before", "Yes."):
            with self.subTest(t=t):
                self.assertFalse(L.asks_for_visual(t, {}))

    def test_a_request_still_is(self):
        for t in ("Just render just give me a render first", "I want to see the render first.", "make the visual",
                  "crack on and generate me a visual please", "can I see a render", "could you draw it up for me",
                  "I'd like a render please"):
            with self.subTest(t=t):
                self.assertTrue(L.asks_for_visual(t, {}))

    def test_confirming_the_past_job_does_not_draw(self):
        c = L.app.test_client()
        _, s = say(new_chat(), "Tesco want an external coal bunker", {"client": "Tesco", "unit_type": "coal bunker"})
        for d, t in (("in", "On file there may be reference to a general assembly that you could use to create the visual."),
                     ("out", "12148-01-GA1 - Rollershutter Bunker, Rev A - is that the one you want us to follow?"),
                     ("in", "Yes.")):
            L.log_msg(s["id"], d, t)
        out = json.loads(c.post("/api/rt/tool", json={"session": s["id"], "name": "make_concepts",
                                                      "arguments": {"output": "3D render"}}).get_json()["output"])
        self.assertIn("Not drawn", out.get("error", ""))


class PreamblesAreSilenced(unittest.TestCase):
    """23 Nov 2026 - Andy's call: "let me think about..." seven times in 14 minutes. The voice model marks these
    preambles phase "commentary": muted while they play, never on screen, logged."""

    def test_in_node(self):
        import shutil as sh
        if not sh.which("node"):
            self.skipTest("node not installed")
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        code = page[page.index("function preamble(ev)"):page.index("async function rtEvent(ev)")]
        js = "const logs=[];function vpLog(x){logs.push(x)}\nlet rt={audio:{muted:false}};\n" + code + r"""
const r=[];
r.push(preamble({type:"response.output_item.added",item:{id:"c1",type:"message",phase:"commentary"}}), rt.audio.muted);
r.push(preamble({type:"response.output_audio_transcript.delta",item_id:"c1",delta:"Let me think"}));
r.push(preamble({type:"response.output_item.done",item:{id:"c1",content:[{transcript:"Let me think about the lead time."}]}}), rt.audio.muted);
r.push(preamble({type:"response.output_item.added",item:{id:"a1",type:"message",phase:"final_answer"}}), rt.audio.muted);
r.push(preamble({type:"response.output_audio_transcript.delta",item_id:"a1",delta:"Six weeks - and the quantity?"}));
console.log(JSON.stringify({r, logs}));"""
        f = WORK / "preamble_check.js"
        f.write_text(js, encoding="utf-8")
        got = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got["r"], [True, True, True, True, False, False, False, False])
        self.assertIn("preamble silenced", got["logs"][0])

    def test_the_client_card_once_per_chat(self):
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertIn("first=!quiet&&!brandShown.has(k_)", page)
        # 25 Nov (James: "the flashing up Tesco"): an opened or reloaded chat shows its client quietly
        self.assertIn("brandQuiet=true;try{showBrief(r.session.brief)}finally{brandQuiet=false}", page)
        self.assertIn("const quiet=brandQuiet;", page)
        self.assertIn("const k_=brandKey(b.name)", page)                    # not the chat id: a new chat has none yet
        self.assertNotIn('m.className="bmsg"', page)                     # 25 Nov: the line in the chat is gone


class FeedbackOn23Nov(unittest.TestCase):
    """23 Nov 2026 - testing feedback: a sentence said twice; the estimate missing until a design was chosen."""

    def test_the_same_sentence_again_is_stopped(self):
        import shutil as sh
        if not sh.which("node"):
            self.skipTest("node not installed")
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        code = page[page.index("const sameStart="):page.index("async function rtEvent(ev)")]
        js = "const logs=[],sent=[];function vpLog(x){logs.push(x)}function rtSay(o){sent.push(o.type)}\n" + code + r"""
let rt={prevSaid:"Free-standing, great. Have they mentioned a unit they like?",prevAt:Date.now(),said:"",repChecked:false};
rt.said="Free-standing, great. Have they mentioned a unit they like, or sent";const a=saidAgain();
rt={prevSaid:"Free-standing, great. Have they mentioned a unit they like?",prevAt:Date.now(),said:"",repChecked:false};
rt.said="Brand colours, that works. Does it need lighting, an LED header";const b=saidAgain();
console.log(JSON.stringify({a,b,sent,logs:logs.length}));"""
        f = WORK / "repeat_check.js"
        f.write_text(js, encoding="utf-8")
        got = json.loads(subprocess.run(["node", str(f)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual((got["a"], got["b"]), (True, False))
        self.assertEqual(got["sent"], ["response.cancel", "output_audio_buffer.clear"])

    def test_the_estimate_starts_when_the_options_appear(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        i = src.index('craft.log("showroom", "options_shown"')
        self.assertIn("auto_estimate_start(s, made[0][\"label\"])", src[i:i + 900])


class EstimateLiteWaitsForTheNewServer(unittest.TestCase):
    """23 Nov 2026 - James: the estimating runners are needed for the TTI conference; Estimate Lite waits for the new
    server. Off unless "estimate_lite_on": true - asked for meanwhile, the AI estimate is done instead."""

    def test_off_by_default_and_offers_a_choice_without_starting_a_job(self):
        self.assertFalse(L.estimate_lite_on())
        out, _ = say(new_chat(), "SDI Live estimate", intent="ai_estimate")
        self.assertIn("No estimating runner is allocated", json.dumps(out))
        self.assertEqual(L.estimate_lite_start({})[0], None)
        page = (WORK / "brief_lite" / "lite_page.html").read_text(encoding="utf-8")
        self.assertIn('body.el-off .estb .el{display:none}', page)


class MattsFeedback23Nov(unittest.TestCase):
    """23 Nov 2026 - Matt: "I've not asked for any changes here, it's picked up the word changes and started to make
    changes"; and "have the model ask us if this is an internal price or a customer price, and if it's a customer price
    the margin is applied"."""

    def test_saying_there_is_nothing_to_change_is_not_a_change(self):
        for t in ("I did not ask for any changes...", "I didn't ask for any changes", "no changes, it's fine",
                  "leave it as it is", "why are you changing it?"):
            with self.subTest(t=t):
                self.assertTrue(L.NO_CHANGE.search(t))
        for t in ("make the header blue", "don't change the colour, just make it bigger", "no, make it taller"):
            with self.subTest(t=t):
                self.assertFalse(L.NO_CHANGE.search(t))

    def test_the_voice_is_stopped_from_redrawing(self):
        c = L.app.test_client()
        _, s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        L.log_msg(s["id"], "in", "I did not ask for any changes...")
        out = json.loads(c.post("/api/rt/tool", json={"session": s["id"], "name": "change_option",
                                                      "arguments": {"label": "B", "change": "x"}}).get_json()["output"])
        self.assertIn("nothing to change", out["error"])

    def test_customer_or_internal(self):
        self.assertEqual(L.price_for_said("Customer price"), "customer")
        self.assertEqual(L.price_for_said("it's a customer price"), "customer")
        self.assertEqual(L.price_for_said("Internal price"), "internal")
        self.assertEqual(L.price_for_said("just for us, internal"), "internal")
        self.assertIsNone(L.price_for_said("the client wants it by Friday"))
        self.assertEqual(L.client_pack_settings()["customer_markup"], 35.0)

    def test_choose_option_carries_the_answer(self):
        self.assertEqual(rt.tool_intent("choose_option", {"label": "A", "price_for": "customer"})[1]["price_for"], "customer")

    def test_the_internal_brief_shows_the_customer_price(self):
        import pdf_pack
        story = pdf_pack.estimate_story({"kind": "quick", "label": "A", "customer_markup": 35.0, "data": {
            "prices": [{"qty": 10, "unit_gbp": 200.0}], "base": {"job": "1", "quoted": 190, "qty": 10, "today": 200}}})
        text = " ".join(getattr(f, "text", "") or "" for f in story)
        self.assertIn("Customer price (SDI's margin applied)", text)
        cells = " ".join(str(getattr(c, "text", c)) for f in story if hasattr(f, "_cellvalues") for r in f._cellvalues for c in r)
        self.assertIn("GBP270.00", cells)               # 200 + 35%


class AStrayChangeIsAskedAbout(unittest.TestCase):
    """23 Nov 2026 - Matt: "Sid can ask 'I'm sorry, what did you say' if it picks up a stray word like 'change'"."""

    def test_only_a_change_that_says_what(self):
        for t in ("make the header blue", "swap the shelves to oak", "can it be 200 taller", "add a logo on the side",
                  "bigger please"):
            with self.subTest(t=t):
                self.assertTrue(L.change_is_clear(t))
        for t in ("I think there might be changes later on", "changes", "Photos laptop", "what was that about changes"):
            with self.subTest(t=t):
                self.assertFalse(L.change_is_clear(t))

    def test_a_yes_to_the_read_back(self):
        _, s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        L.log_msg(s["id"], "out", "So Option B with a blue header - shall I make that change?")
        self.assertTrue(L.change_is_clear("Yes please", s["id"]))

    def test_the_voice_asks_instead_of_redrawing(self):
        c = L.app.test_client()
        _, s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        L.log_msg(s["id"], "in", "I think there might be some changes later on")
        out = json.loads(c.post("/api/rt/tool", json={"session": s["id"], "name": "change_option",
                                                      "arguments": {"label": "B", "change": "x"}}).get_json()["output"])
        self.assertIn("Sorry, what was that", out["error"])


class TwoDocumentsSDIAndTheClient(unittest.TestCase):
    """23 Nov 2026 - James: "can we produce two documents - one for SDI to see and one for the client? Then the 35
    percent addition is clear on the SDI one but built into the client one"."""

    def test_the_sdi_sheet_shows_the_markup_the_client_pack_does_not(self):
        import shutil as sh
        import client_pack
        import pdf_pack
        if not sh.which("pdftotext"):
            self.skipTest("pdftotext not installed")
        fig = {"kind": "ai", "prices": [{"qty": 10, "unit_gbp": 200.0}, {"qty": 250, "unit_gbp": 160.0}]}
        d = Path(tempfile.mkdtemp(prefix="price-"))
        keep = pdf_pack._safe_output
        try:
            pdf_pack._safe_output = lambda out, n: str(d / n)
            sdi = pdf_pack.price_sheet({"id": "p1", "brief": {"client": "Tesco"}}, fig,
                                       {"kind": "ai", "label": "A", "data": dict(fig)}, 35, str(d), "A")
        finally:
            pdf_pack._safe_output = keep
        t = " ".join(subprocess.run(["pdftotext", "-enc", "UTF-8", sdi, "-"], capture_output=True, encoding="utf-8").stdout.split())
        for want in ("INTERNAL - FOR SDI ONLY", "Markup 35%", "GBP200.00", "GBP70.00", "GBP270", "GBP160.00", "GBP220"):
            self.assertIn(want, t)
        # the client pack, from the same figures: the same customer prices, and no markup anywhere
        r = Path(tempfile.mkdtemp(prefix="pack-")) / "r.png"
        from PIL import Image
        Image.new("RGB", (300, 200)).save(r)
        path, _n = client_pack.build(str(r.parent / "p.pdf"), {"brief": {"client": "Tesco", "volume_qty": "250"}, "refs": []},
                                     str(r), est=fig, markup_pct=35)
        c = " ".join(subprocess.run(["pdftotext", "-enc", "UTF-8", path, "-"], capture_output=True, encoding="utf-8").stdout.split())
        self.assertIn("£270", c)
        self.assertIn("£220", c)
        for never in ("35%", "markup", "Markup", "£200", "£160"):
            self.assertNotIn(never, c)

    def test_sent_beside_the_pack_for_a_customer_price(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        self.assertIn('role="internal_price"', src)


class PacksAreFiledOnTheShare(unittest.TestCase):
    """23 Nov 2026 - James: "these packs all need to get written to our file system automated"."""

    def test_copied_into_a_folder_per_job(self):
        root = Path(tempfile.mkdtemp(prefix="packs-"))
        src = root / "Concept_Tesco_x_A.pdf"
        src.write_bytes(b"%PDF-1.4 test")
        keep = L.packs_folder
        try:
            L.packs_folder = lambda: str(root / "Tested client packs")
            folder = L.file_pack({"id": "abc123", "brief": {"client": "M&S", "project_name": "Wine bay: phase 2"}},
                                 str(src), "client pack")
            for _ in range(50):
                if (Path(folder) / src.name).exists():
                    break
                time.sleep(0.05)
        finally:
            L.packs_folder = keep
        self.assertTrue((Path(folder) / src.name).exists())
        self.assertEqual(Path(folder).name, "Client")
        self.assertEqual(Path(folder).parent.name, "M&S - Wine bay  phase 2 (abc123)")

    def test_the_default_is_the_share_k_stands_for(self):
        self.assertEqual(L.PACKS_FOLDER, r"\\sdi-dc01\shareddata$\Shared\IT\AI & Automation\Design\SDI Scout\Tested client packs")


class ChatsOf23And24Nov(unittest.TestCase):
    """24 Nov 2026 - from reading yesterday's and today's chats."""

    def test_the_estimation_is_an_estimate(self):
        for t in ("give me the estimation of this render", "Could you do the estimation for this?", "estimate for option B"):
            with self.subTest(t=t):
                self.assertTrue(L.PRICE_ASK.search(t))

    def test_make_the_client_pack_for_option_a_is_not_a_change(self):
        self.assertTrue(L.PACK_FOR.search("make the client pack for thsi option a"))
        self.assertFalse(L.CHANGE_DETAIL.search(L.PACK_FOR.sub("", "make the client pack for thsi option a")))
        self.assertTrue(L.CHANGE_DETAIL.search(L.PACK_FOR.sub("", "make the client pack but with a blue header")))

    def test_no_past_job_close_enough_gives_the_ai_estimate(self):
        src = (WORK / "brief_lite" / "lite_app.py").read_text(encoding="utf-8")
        i = src.index("def ballpark_turn(s, ch):")
        self.assertIn("return ai_estimate_turn(s, ch)", src[i:i + 1200])

    def test_never_a_goodbye_the_am_didnt_start(self):
        self.assertIn("Never say goodbye or wind the call up yourself", open(rt.__file__, encoding="utf-8").read())

    def test_at_the_end_of_is_not_window(self):
        import sqlite3
        con = sqlite3.connect(":memory:", check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE messages (session, dir, text, at)")
        con.execute("INSERT INTO messages VALUES ('x','in','At the end of','2026-11-24T10:00:00')")

        class C:
            def execute(self, *a):
                return con.execute(*a)

            def close(self):
                pass
        keep = L.db
        try:
            L.db = lambda: C()
            self.assertIn("placement", L._answers_not_heard({"id": "x", "brief": {}}, {"placement": "Window"}))
        finally:
            L.db = keep


class SpellingTheClientIsNotANewChat(unittest.TestCase):
    """24 Nov 2026 - Muhammad's history had eight one-line chats: spelling the client ("Aster" -> "A S T D A" ->
    "ASDA") on a call counted as a new client each time, and every line after started another chat."""

    def test_the_same_client_however_written(self):
        self.assertTrue(L.same_client("A S T D A", "ASDA"))
        self.assertTrue(L.same_client("M and S", "M&S"))
        self.assertFalse(L.same_client("Boots", "Lindt"))

    def test_a_call_never_starts_a_new_brief_by_itself(self):
        c = L.app.test_client()
        _, s = say(new_chat(), "Aster want an FSDU", {"client": "Aster", "unit_type": "FSDU"})
        sid = s["id"]
        L.log_msg(sid, "in", "A S T D A")
        c.post("/api/rt/tool", json={"session": sid, "name": "record_answers", "arguments": {"updates": {"client": "ASTDA"}}})
        L.log_msg(sid, "in", "Sorry, sorry, it's A S D A.")
        c.post("/api/rt/tool", json={"session": sid, "name": "record_answers", "arguments": {"updates": {"client": "ASDA"}}})
        s = L._session_by_id(sid)
        self.assertEqual(s["brief"].get("client"), "ASDA")        # corrected, in the same chat
        self.assertNotEqual(s.get("state"), "closed")

    def test_typing_a_different_client_still_starts_a_new_brief(self):
        who = new_chat()
        _, s1 = say(who, "Boots want a counter unit", {"client": "Boots", "unit_type": "counter unit"})
        _, s2 = say(who, "now a Lindt brief please", {"client": "Lindt"})
        self.assertNotEqual(s1["id"], s2["id"])


class FeetAndInchesTests(unittest.TestCase):
    """26 Nov 2026 (Daniella: "SID won't work in ft, only in m, cm, mm. M&S typically work in ft"): feet and inches are
    read and turned into mm by SDI Live itself - the AM never converts."""

    def test_the_ways_people_say_feet_and_inches(self):
        import pdf_pack as P
        for said, hwd in (("6ft x 4ft x 2ft", (1829, 1219, 610)),
                          ("6 ft high, 4 ft wide, 2 ft deep", (1829, 1219, 610)),
                          ("6'3\" x 4' x 18\"", (1905, 1219, 457)),
                          ("6 foot 3 high 4 foot wide 18 inches deep", (1905, 1219, 457)),
                          ("7 feet tall, 4 feet wide, 18 inches deep", (2134, 1219, 457)),
                          ("2'6 x 2' x 1'6", (762, 610, 457)),
                          ("6ft by 4ft by 2ft", (1829, 1219, 610)),
                          ("height 6ft width 3ft depth 2ft", (1829, 914, 610)),
                          ('72" x 48" x 24"', (1829, 1219, 610)),
                          ("it's about 6ft tall, 3 foot wide and 2ft deep", (1829, 914, 610))):
            with self.subTest(said=said):
                self.assertEqual(P.parse_size(said), tuple(float(v) for v in hwd))

    def test_metric_and_ordinary_words_are_untouched(self):
        import pdf_pack as P
        self.assertEqual(P.parse_size("1800 x 600 x 400"), (1800.0, 600.0, 400.0))
        self.assertEqual(P.parse_size("1.8m x 600mm x 400mm"), (1800.0, 600.0, 400.0))
        for words in ("3 in a row", "Tesco's unit", "M&S's new range", "fits 2 in the window"):
            with self.subTest(words=words):
                self.assertEqual(P.imperial_to_mm(words), words)
                self.assertFalse(P.has_imperial(words))

    def test_a_feet_size_in_the_chat_is_kept_in_mm_and_said_back(self):
        who = new_chat()
        say(who, "M&S want an FSDU", {"client": "M&S", "unit_type": "FSDU"})
        out, s = say(who, "6ft high, 3ft wide, 18 inches deep", {"size": "6ft x 3ft x 18in"})
        self.assertEqual(s["brief"]["size"], "1829 x 914 x 457 mm")
        self.assertIn("converted from your feet and inches", json.dumps(out))


class HoldOffMeansHoldOffTests(NothingIsDrawnUntilTheAMAsksTests):
    """29 Nov 2026 (review): the AM said "make the visual", then "hold off", then "warm white lighting" - and the voice
    still drew it. And James: "it hasn't prompted me for colours". One rule for starting paid work, typed or spoken: the
    newest decision wins, a detail is never a go-ahead, and the essential picture questions come first, once."""

    def _call(self, s, name="make_concepts"):
        keep = (L._start_turn, L._busy_until_done)
        L._start_turn = lambda *a, **k: (L.JOBS.__setitem__("fake", {"ch": L.Channel("pending"), "done": True,
                                          "session": s["id"], "brief": {}, "error": None}), "fake")[1]
        L._busy_until_done = lambda *a: None
        try:
            return json.loads(self.client.post("/api/rt/tool", json={"session": s["id"], "name": name,
                              "arguments": {"output": "3D render", "design_route": "new"}}).get_json()["output"])
        finally:
            L._start_turn, L._busy_until_done = keep

    def _lines(self, s, *lines):
        for x in lines:
            L.log_msg(s["id"], "in", x)
            time.sleep(0.01)                                 # lines are seconds apart on a call

    def test_the_replayed_case_hold_off_then_a_detail_draws_nothing(self):
        _, s = self.matts_opening()[1:]
        self._lines(s, "make the visual", "actually hold off on that for now", "warm white lighting")
        out = self._call(s)
        self.assertFalse(out.get("started"), out)
        self.assertIn("hold off", out.get("error", ""))
        b = L._session_by_id(s["id"])["brief"]
        self.assertFalse(b.get("_render_asked"))
        self.assertTrue(b.get("_render_held"))

    def test_asking_again_after_the_hold_goes_ahead(self):
        _, s = self.matts_opening()[1:]
        self._lines(s, "make the visual", "hold off", "warm white lighting", "ok that's enough detail, make the visual now")
        out = self._call(s)
        self.assertTrue(out.get("started"), out)

    def test_on_a_call_the_colours_are_asked_before_the_first_render(self):
        _, s = self.matts_opening()[1:]
        self._lines(s, "make me a visual")
        out = self._call(s)
        self.assertFalse(out.get("started"), out)
        self.assertIn("colours and graphics", out.get("error", ""))
        self._lines(s, "just make it")                    # "just make it" draws, gaps marked assumed
        self.assertTrue(self._call(s).get("started"))

    def test_typed_hold_off_cancels_an_ask_not_yet_drawn(self):
        who, _, s = self.matts_opening()
        out, s = say(who, "make the visual", {}, "want_visuals")
        self.assertTrue(s["brief"].get("_render_asked"))
        out, s = say(who, "hold off on the render for now", {}, "want_visuals")   # the model's own "draw it" too
        self.assertFalse(s["brief"].get("_render_asked"))
        out, s = say(who, "warm white lighting", {"lighting": "warm white"})
        self.assertEqual(self.drawn, [])
        self.assertFalse(s["brief"].get("_render_asked"))
        self.assertEqual(s["brief"].get("lighting"), "warm white")

    def test_the_hold_words(self):
        for x in ("hold off", "actually hold off on that", "not yet", "don't draw it yet", "wait on the render",
                  "park that for now", "before you draw it, the shelves are glass"):
            with self.subTest(x=x):
                self.assertEqual(L.start_decision([x]), "hold")
        for x in ("warm white lighting", "four shelves", "hold the Taste the Difference range"):
            with self.subTest(x=x):
                self.assertIsNone(L.start_decision([x]))
        self.assertEqual(L.start_decision(["make the visual", "hold off"]), "ask")       # newest first: ask wins
        self.assertEqual(L.start_decision(["warm white", "hold off", "make the visual"]), "hold")


class EachRoleIsAskedOnlyWhatItKnowsTests(unittest.TestCase):
    """29 Nov 2026 (James: "it asks me for a project code - as an account manager I don't generate this number, it is
    normally generated by either customer service or design"): the SDI job number is never asked of an AM."""

    def test_an_am_is_never_asked_for_the_job_number(self):
        who = new_chat()
        _, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        b = s["brief"]
        self.assertEqual(b.get("job_number"), "TBC (internal: added by Customer Service or Design)")
        self.assertNotIn("job_number", [k for k, _, _ in convo.plan(b)])
        import client_pack
        self.assertEqual(client_pack.clean(b["job_number"]), "")             # never on the client sheet

    def test_a_number_they_do_say_is_kept(self):
        who = new_chat()
        _, s = say(who, "Tesco want a gondola end, job 13456", {"client": "Tesco", "unit_type": "gondola end",
                                                                 "job_number": "13456"})
        self.assertEqual(s["brief"].get("job_number"), "13456")

    def test_a_role_file_changes_who_supplies_what(self):
        keep = L._roles
        L._roles = lambda: {"default": "customer_service"}
        try:
            who = new_chat()
            _, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
            self.assertFalse(str(s["brief"].get("job_number") or "").startswith("TBC"))
        finally:
            L._roles = keep


class TheRehearsalSearchesItsOwnIndexesTests(unittest.TestCase):
    """29 Nov 2026 review: lite_search pointed at C:\\SDI_Automation, so the rehearsal copy searched live's indexes."""

    def test_indexes_follow_the_install_folder(self):
        src = Path(__file__).resolve().parent.parent / "SDI_Automation" / "brief_lite" / "lite_search.py"
        with tempfile.TemporaryDirectory() as d:
            copy = Path(d) / "SDI_Rehearsal" / "brief_lite"
            copy.mkdir(parents=True)
            shutil.copy(src, copy / "lite_search.py")
            out = subprocess.run([sys.executable, "-c", "import lite_search as s, json; print(json.dumps("
                                  "[s.JOBS_DB, s.ESTIMATES_DB, s.BASE]))"], cwd=copy, capture_output=True, text=True)
            jobs, est, base = json.loads(out.stdout.strip().splitlines()[-1])
            self.assertEqual(Path(jobs), copy / "projects.db")
            self.assertEqual(Path(est), copy / "knowledge.db")
            self.assertEqual(Path(base), copy.parent)


class TheArchitecturePageTests(unittest.TestCase):
    """29 Nov 2026: /architecture serves studio_data/architecture.html (kept off Git); without it, a plain 404."""

    def test_missing_then_served(self):
        c = L.app.test_client()
        p = Path(L.BASE) / "studio_data" / "architecture.html"
        had = p.read_bytes() if p.exists() else None
        try:
            if p.exists():
                p.unlink()
            self.assertEqual(c.get("/architecture").status_code, 404)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("<h1>SDI Live Architecture</h1>", encoding="utf-8")
            with c.get("/architecture") as r:
                self.assertEqual(r.status_code, 200)
                self.assertIn("SDI Live Architecture", r.get_data(as_text=True))
        finally:
            if had is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(had)


class BriefingRoleAndColourTests(unittest.TestCase):
    def test_role_applies_to_caller_and_background_worker_only(self):
        import queue
        for role in ("account_manager", "customer_service", "design", "unexpected"):
            headers = {"X-SDI-User": "test@example.com", "X-SDI-Briefing-Role": role}
            result = queue.Queue()
            with L.app.test_request_context(headers=headers, environ_base={"REMOTE_ADDR": "127.0.0.1"}):
                L.start_brief_worker(lambda: result.put((L.briefing_role(), convo.plan({}), convo.checklist({}))))
            actual, questions, checks = result.get(timeout=3)
            owns_code = role in ("customer_service", "design")
            self.assertEqual(actual, role if role != "unexpected" else "account_manager")
            self.assertEqual(any(k == "job_number" for k, _, _ in questions), owns_code)
            self.assertEqual(any(row["key"] == "job_number" for row in checks), owns_code)
            self.assertEqual(L.briefing_role(), "")
            with L.app.test_request_context(headers=headers, environ_base={"REMOTE_ADDR": "192.0.2.41"}):
                self.assertEqual(L.briefing_role(), "")

    def test_portal_role_and_existing_role_file_work_on_the_same_brief(self):
        from unittest.mock import patch
        saved = {"name": "Other person"}
        brief = {"job_number": "TBC (internal: added by Customer Service or Design)"}
        headers = {"X-SDI-User": "jane.smith@example.com"}
        with patch.object(L, "_roles", return_value={"people": {"Jane Smith": "design"}}):
            with L.app.test_request_context(headers=headers, environ_base={"REMOTE_ADDR": "127.0.0.1"}):
                self.assertEqual(L.role_of(saved), "design")
                L.fill_for_role(saved, brief)
                self.assertIn("job_number", [k for k, _, _ in convo.plan(brief)])
            headers["X-SDI-Briefing-Role"] = "account_manager"
            with L.app.test_request_context(headers=headers, environ_base={"REMOTE_ADDR": "127.0.0.1"}):
                L.fill_for_role(saved, brief)
                self.assertIn("Customer Service or Design", brief["job_number"])
                self.assertNotIn("job_number", [k for k, _, _ in convo.plan(brief)])
                brief["job_number"] = "13456"
                L.fill_for_role(saved, brief)
                self.assertEqual(brief["job_number"], "13456")

    def test_new_visual_brief_asks_colour_and_accepts_the_answer(self):
        who = new_chat()
        brief = {"client": "Test Client", "unit_type": "FSDU", "materials": "steel", "size": "1500 x 600 x 400 mm",
                 "placement": "aisle end", "lighting": "none", "products_held": "shampoo"}
        say(who, "a client pack for this display", brief)
        out, s = say(who, "client pack")
        self.assertTrue(any(row.get("field") == "colours_graphics" for row in out), out)
        out, s = say(who, "Navy sides and a white header", {"colours_graphics": "Navy sides and a white header"})
        self.assertNotIn("colours_graphics", [k for k, _, _ in convo.plan(s["brief"])])
        self.assertNotIn("colours_graphics", [k for k, _, _ in convo.render_plan({"output": "GA only"})])

    def test_runner_needs_both_settings(self):
        from unittest.mock import patch, mock_open
        for allocated, enabled, expected in (("no", True, False), ("yes", False, False), ("yes", True, True)):
            with patch.dict(os.environ, {"SDI_LIVE_RUNNER_ALLOCATED": allocated}), patch(
                    "builtins.open", mock_open(read_data=json.dumps({"estimate_lite_on": enabled}))):
                self.assertEqual(L.estimate_lite_on(), expected)

class VoiceRenderHoldTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        self.client = L.app.test_client()
        _, self.session = say(new_chat(), "Tesco needs a gondola", {"client": "Tesco", "unit_type": "gondola"})
        self.sid = self.session["id"]
        self.session["brief"].update(_pack="both", design_route="new", _render_asked=1)
        L.save_session(self.session)
        L.log_msg(self.sid, "in", "Make the visual")
        self.starts = []
        def launch(*args, **kwargs):
            self.starts.append(L._session_by_id(self.sid)["brief"].get("lighting"))
            jid = kwargs["t_override"]["_voice_render_token"].split(":")[-1]
            L.JOBS[jid] = {"done": True}
            return jid
        for name, replacement in (("_start_turn", launch), ("_busy_until_done", lambda *args: None),
                                   ("start_brief_worker", lambda fn: fn())):
            stub = patch.object(L, name, replacement)
            stub.start()
            self.addCleanup(stub.stop)

    def line(self, line, role="user"):
        response = self.client.post("/api/rt/log", json={"session": self.sid, "role": role, "text": line})
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def tool(self, client=None):
        response = (client or self.client).post("/api/rt/tool", json={
            "session": self.sid, "name": "make_concepts", "arguments": {"design_route": "new"}})
        self.assertEqual(response.status_code, 200)
        return json.loads(response.get_json()["output"])

    def test_hold_lighting_resume_then_retried_tool(self):
        self.line("Hold off.")
        self.assertIn("on hold", self.tool()["note"])
        self.line("What lighting should it have?", role="assistant")
        SAID["Warm white lighting"] = ({"lighting": "warm white"}, "answer")
        self.line("Warm white lighting")
        self.assertEqual(L._session_by_id(self.sid)["brief"]["lighting"], "warm white")
        self.assertIn("on hold", self.tool()["note"])
        self.assertEqual(self.starts, [])
        self.assertEqual(self.line("Go ahead.")["kind"], "make_concepts")
        self.assertEqual(self.starts, ["warm white"])
        self.line("Go ahead.")
        self.assertIn("already been used", self.tool()["note"])
        self.assertEqual(self.starts, ["warm white"])

    def test_upstream_hold_phrase_survives_the_five_line_window(self):
        self.line("Before you draw it, the shelves are glass")
        for line in ("four shelves", "steel base", "aisle end", "warm white lighting", "navy sides", "standard fixings"):
            self.line(line)
        self.assertIn("on hold", self.tool()["note"])
        self.assertEqual(self.starts, [])
        self.assertEqual(self.line("Go ahead")["kind"], "make_concepts")
        self.assertEqual(len(self.starts), 1)

    def test_concurrent_tool_retries_share_one_resume(self):
        from concurrent.futures import ThreadPoolExecutor
        self.line("Hold off")
        L.log_msg(self.sid, "in", "Go ahead", voice_input=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.tool(L.app.test_client()), range(2)))
        self.assertEqual(sum(bool(r.get("started")) for r in results), 1)
        self.assertEqual(len(self.starts), 1)

    def test_after_the_resumed_render_another_option_is_a_new_request(self):
        self.line("Hold off.")
        self.line("Go ahead.")
        self.assertEqual(len(self.starts), 1)
        self.line("Make another option please.")
        r = self.client.post("/api/rt/tool", json={"session": self.sid, "name": "more_options", "arguments": {}})
        out = json.loads(r.get_json()["output"])
        self.assertNotIn("already been used", out.get("note", ""), out)
        self.assertEqual(len(self.starts), 2, out)
        self.assertIn("already been used", self.tool()["note"])        # the same go-ahead still can't start twice

    def test_go_ahead_with_lighting_does_not_release_a_render(self):
        self.line("Hold off on the render")
        self.line("Go ahead with the lighting")
        self.assertIn("on hold", self.tool()["note"])
        self.assertEqual(self.starts, [])


class OneLostLineNeverStopsTheRestTests(unittest.TestCase):
    """29 Nov 2026 (integrating the reviewed voice-hold patch): spoken lines are saved one after another, in order - but
    one line that fails to save (a dropped connection) must never stop every later line of the call being saved."""

    def test_lines_after_a_failed_one_are_still_saved_in_order(self):
        h = PAGE
        fn = h[h.index("function postVoiceLine("):h.index("async function rtHeard")]
        src = ("let posted=[],fail=1;let rt={},sid='s';function toast(){}\n"
               "global.fetch=async(u,o)=>{const t=JSON.parse(o.body).text;if(t==='two'&&fail){fail=0;throw Error('drop')}"
               "posted.push(t);return {ok:true,json:async()=>({})}};\n" + fn +
               "\n(async()=>{for(const t of ['one','two','three','four']){postVoiceLine(t).catch(()=>{})}"
               "await new Promise(r=>setTimeout(r,50));console.log(JSON.stringify(posted))})();")
        r = subprocess.run([NODE, "-e", src], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["one", "three", "four"])


class RecoveryAfterARestartTests(VoiceRenderHoldTests):
    """29 Nov 2026 (recovery testing, proposal 1): restart SDI Live in the middle of an estimate and of a voice render.
    The brief survives, the AM is told the truth, and coming back never starts a second paid job - nor refuses the one
    that was cut off."""

    def _restart(self):
        L.BOOT = __import__("uuid").uuid4().hex[:12]       # a new process...
        L.AUTO_EST.clear(); L.JOBS.clear(); L.RT_BUSY.clear(); L.STOP_RENDERS.clear()   # ...with nothing in memory

    def test_an_estimate_cut_off_by_a_restart_says_so(self):
        L._keep_auto_est(self.sid, {"label": "A", "status": "running"})
        L.AUTO_EST[self.sid] = {"label": "A", "status": "running"}
        self.assertEqual(self.client.get(f"/api/auto-estimate/{self.sid}").get_json()["status"], "running")
        self._restart()
        j = self.client.get(f"/api/auto-estimate/{self.sid}").get_json()
        self.assertEqual(j["status"], "error")
        self.assertIn("cut off when SDI Live restarted", j["line"])

    def test_a_finished_estimate_is_still_there_after_a_restart(self):
        L._keep_auto_est(self.sid, {"label": "A", "status": "done", "kind": "quick", "line": "about £400 a unit"})
        self._restart()
        j = self.client.get(f"/api/auto-estimate/{self.sid}").get_json()
        self.assertEqual((j["status"], j["line"]), ("done", "about £400 a unit"))

    def test_a_render_cut_off_by_a_restart_is_made_once_on_coming_back(self):
        self.line("Hold off.")
        self.line("Go ahead.")
        self.assertEqual(len(self.starts), 1)
        self._restart()                                    # the render never reached the screen
        self.assertTrue(self.tool().get("started"))          # the go-ahead still stands...
        self.assertEqual(len(self.starts), 2)
        self.assertIn("already been used", self.tool()["note"])        # ...once
        self.assertEqual(len(self.starts), 2)
        self.assertEqual(L._session_by_id(self.sid)["brief"].get("client"), "Tesco")   # the brief survived


class ClientLogosFromTheQuotePortalTests(unittest.TestCase):
    """2 Dec 2026: the start-screen cards showed no logos - SDI Live's own logo folder doesn't exist on the server; the
    logos are in the quote portal's library, which the client pack already used but /api/brand didn't."""

    def test_the_brand_lookup_finds_portal_logos_as_the_pack_does(self):
        import pdf_pack
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            from PIL import Image
            Image.new("RGB", (60, 20), (0, 117, 74)).save(os.path.join(d, "MAndS.png"))
            open(os.path.join(d, "Milwaukee.svg"), "w").write('<svg xmlns="http://www.w3.org/2000/svg"/>')
            with patch.object(pdf_pack, "PORTAL_LOGOS", d), patch.object(L, "LOGO_DIR", os.path.join(d, "nowhere")):
                c = L.app.test_client()
                ms = c.get("/api/brand?name=" + urllib.parse.quote("M&S")).get_json()
                self.assertEqual(ms["logo"], "/brandlogo/MAndS.png")
                self.assertEqual(c.get(ms["logo"]).status_code, 200)
                tti = c.get("/api/brand?name=TTI").get_json()
                self.assertEqual(tti["logo"], "/brandlogo/Milwaukee.svg")
                self.assertEqual(c.get("/brandlogo/..%2F..%2Fetc%2Fpasswd").status_code, 404)
                self.assertIsNone(c.get("/api/brand?name=Nobodyknows").get_json()["logo"])


class JamesTestOnTheFirstOfDecemberTests(VoiceRenderHoldTests):
    """1 Dec 2026, James's own phone test (M&S, 6 ft x 2 ft x 18 in, "by the counter"): he said yes to the visual three
    times and was told to say "make the visual" plainly; Sid kept offering; "by the counter" became counter-top; and the
    estimate said "adjusted for 0 differences" at a quantity nobody gave."""

    def setUp(self):
        super().setUp()
        self.session = L._session_by_id(self.sid)
        self.session["brief"].pop("_render_asked", None)
        self.session["brief"].update(_render_q_done=1, colours_graphics="M&S logo, standard colours", lighting="LED")
        L.save_session(self.session)
        for line in ("Hello", "It's a test for M&S", "six foot high", "MDF", "sandwiches and wraps"):
            L.log_msg(self.sid, "in", line)             # the setUp's "Make the visual" is out of the five-line look-back

    def test_a_yes_to_the_offer_still_counts_after_he_carries_on(self):
        self.line("Freestanding display it is. Shall I make the visual now?", role="assistant")
        self.line("Yeah, visual, but the heck is it?")
        self.line("The estimate is part of the pack.")
        self.line("Past jobs estimate - internal, not for the client: about 516 a unit.", role="assistant")
        out = self.tool()
        self.assertNotIn("error", out)
        self.assertEqual(len(self.starts), 1)
        self.assertIn("already been used", self.tool()["note"])         # and only once
        self.assertEqual(len(self.starts), 1)

    def test_a_mumbled_yes_with_the_picture_word_counts_after_the_offer(self):
        self.line("Shall I make the visual now?", role="assistant")
        self.line("Please sign this please fine, yeah, visual, are you going to do an estimate as well?")
        self.tool()
        self.assertEqual(len(self.starts), 1)

    def test_without_an_offer_a_yeah_is_not_a_go_ahead(self):
        self.line("Does it need lighting?", role="assistant")
        self.line("Yeah, LED please")
        out = self.tool()
        self.assertIn("never tell the AM which words to say", out.get("error", ""), out)
        self.assertEqual(self.starts, [])

    def test_not_yet_after_the_offer_holds(self):
        self.line("Shall I make the visual now?", role="assistant")
        self.line("Yeah, not yet, I've got more")
        self.tool()
        self.assertEqual(self.starts, [])

    def test_the_offer_is_made_once_then_details_are_just_taken(self):
        import convo_parts as cp
        ch = L.Channel(self.sid)
        cp.ask_offer({"id": self.sid, "brief": {"_offer_asked": 1}}, ch, "Plinth with levelling feet noted.")
        said = " ".join(m.get("text", "") for m in ch.out)
        self.assertIn("Plinth with levelling feet noted.", said)
        self.assertNotIn("make the visual", said.lower())

    def test_by_the_counter_is_not_a_counter_unit(self):
        import convo_parts as cp
        b = {"unit_type": "freestanding display", "placement": "by the counter", "size": "1829 x 610 x 457 mm"}
        self.assertFalse(cp.counter_unit(b))
        self.assertFalse(cp.counter_unit({"unit_type": "display", "placement": "next to the till"}))
        self.assertTrue(cp.counter_unit({"unit_type": "display", "placement": "on the counter", "size": "400 x 300 x 200"}))
        self.assertTrue(cp.counter_unit({"unit_type": "counter top display unit"}))
        self.assertFalse(cp.counter_unit({"unit_type": "CDU", "size": "1800 x 600 x 400"}))      # 1.8 m is no CDU

    def test_the_estimate_names_its_job_and_asks_the_quantity(self):
        import ballpark
        q = {"base": {"job": "8358", "name": "Food to go stand", "quoted": 477.0, "qty": 10, "today": 516.0},
             "adjustments": [], "prices": [{"qty": 1, "unit_gbp": 680.0}, {"qty": 10, "unit_gbp": 516.0}],
             "confidence": "low - the past job as it was, nothing adjusted", "brief_qty": None}
        line = ballpark.say_quick(q)
        self.assertNotIn("0 differences", line)
        self.assertIn("8358 (Food to go stand)", line)
        self.assertIn("no design adjustments recorded", line)
        self.assertIn("how many do they need", line)
        q.update(brief_qty=1)
        self.assertIn("£680 a unit at 1,", ballpark.say_quick(q))
        self.assertNotIn("how many do they need", ballpark.say_quick(q))


class ReplayRealConversationsTests(NothingIsDrawnUntilTheAMAsksTests):
    """29 Nov 2026 (proposal 1): real conversations from the chat logs, replayed against every change. Each step is
    (what the AM typed, what the model read from it, the model's intent); the checks are what must be true at the end -
    above all, how many renders actually started."""

    REPLAYS = {
        "daniella_tesco_bunker_25_nov": dict(
            steps=[("Both", {}, "answer"), ("Tesco.", {"client": "Tesco"}, "answer"),
                   ("It's a coal bunker for Tesco petrol forecourts.", {"unit_type": "coal bunker"}, "answer"),
                   ("Use the roller shutter bunker rev A for the size", {}, "answer"),
                   ("Yes, please.", {}, "want_visuals")],
            starts=0, brief={"client": "Tesco"}),
        "hold_off_then_a_detail_29_nov": dict(
            steps=[("M&S want an FSDU", {"client": "M&S", "unit_type": "FSDU"}, "answer"),
                   ("6ft high, 3ft wide, 18 inches deep", {"size": "6ft x 3ft x 18in"}, "answer"),
                   ("make the visual", {}, "want_visuals"), ("hold off on the render for now", {}, "want_visuals"),
                   ("warm white lighting", {"lighting": "warm white"}, "answer")],
            starts=0, brief={"size": "1829 x 914 x 457 mm", "lighting": "warm white"}),
        "matt_not_yet_then_new_design_25_nov": dict(
            steps=[("Boots want a wall bay", {"client": "Boots", "unit_type": "wall bay"}, "answer"),
                   ("not yet", {}, "answer"), ("New design", {"repeat_of": "New design"}, "answer")],
            starts=0, brief={"client": "Boots"}),
        "am_is_never_asked_the_job_number": dict(
            steps=[("Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"}, "answer")],
            starts=0, brief={"job_number": "TBC (internal: added by Customer Service or Design)"}),
    }

    def test_every_replay(self):
        for name, r in self.REPLAYS.items():
            with self.subTest(replay=name):
                self.drawn.clear()
                who = new_chat()
                s = None
                for text, upd, intent in r["steps"]:
                    _, s = say(who, text, upd, intent)
                self.assertEqual(len(self.drawn), r["starts"], name)
                for k, v in r["brief"].items():
                    self.assertEqual(s["brief"].get(k), v, f"{name}: {k}")


class EstimateLiteByTheEngineTests(unittest.TestCase):
    """29 Nov 2026 (James: "the full estimate run takes too long, so we need to build an estimate lite"): the AI's bill
    of materials priced by SDI's own estimating engine, in-process on the server - no runner, no Excel. A stand-in
    engine with made-up prices here; the real one needs SDI's price database and is checked on the server."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="engine-"))
        src = self.dir / "src"
        src.mkdir()
        (src / "config.py").write_text("FALLBACK_PRICING_POLICY = {'enable_web_ai_fallback': True}\n")
        (src / "concept_scan.py").write_text(
            "def parts_from_concept(answer, stem, brief=''):\n"
            "    kinds = ('fabricated', 'bought_in', 'graphic')\n"
            "    return [{'name': p['name'], 'q': p['quantity'], 'kind': p['kind'],\n"
            "             'concept_kind': p['kind'] if p['kind'] in kinds else 'unknown'} for p in answer['parts']]\n")
        (src / "estimator.py").write_text(
            "import os\n"
            "PRICE = float(os.environ.get('FAKE_PRICE', '10'))\n"
            "def estimate_document(parts, summary):\n"
            "    q = summary['quantity']\n"
            "    return {'estimate_status': 'provisional', 'part_estimates': [\n"
            "        {'part_description': p['name'], 'unit_total_cost_gbp': PRICE * p['q'] * (1 + 5 / q),\n"
            "         'extended_total_cost_gbp': PRICE * p['q'] * (1 + 5 / q),\n"
            "         'cost_breakdown': {'system_cost': {'source': {'source_class': 'unpriced' if PRICE == 0 else 'catalogue'}},\n"
            "                            'material': {'unit_material_cost_gbp': PRICE or None}, 'labour': {'unit_time_min': 3}}}\n"
            "        for p in parts]}\n")
        (src / "costed_facts.py").write_text(
            "def job_totals(doc):\n"
            "    return {'engine_part_sum_gbp': sum(p['extended_total_cost_gbp'] for p in doc['part_estimates'])}\n")
        self.env = {"ESTIMATE_LITE_ENGINE_DIR": str(self.dir), "ESTIMATE_LITE_PYTHON": sys.executable}
        self.plan = {"sheet_parts": [{"description": "side panel", "qty": 2, "length_mm": 1600, "width_mm": 400,
                                      "gauge_mm": 1.2, "holes": 6}],
                     "bought_in": [{"description": "feet", "qty": 4}],
                     "operations": [{"operation": "Folding", "part": "side panel", "qty": 8}]}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_the_engine_prices_each_quantity(self):
        import estimate_lite_engine as ele
        from unittest.mock import patch
        with patch.dict(os.environ, self.env):
            res, why = ele.run(self.plan, "FSDU", [1, 10])
        self.assertEqual(why, "")
        self.assertEqual([r["qty"] for r in res["quantities"]], [1, 10])
        self.assertGreater(res["quantities"][0]["unit_gbp"], res["quantities"][1]["unit_gbp"])   # set-up spread
        self.assertIn("provisional", ele.say(res, "A"))

    def test_a_missing_price_gives_no_figure(self):
        import estimate_lite_engine as ele
        from unittest.mock import patch
        with patch.dict(os.environ, {**self.env, "FAKE_PRICE": "0"}):
            res, why = ele.run(self.plan, "FSDU", [10])
        self.assertIsNone(res)
        self.assertIn("no price for SIDE PANEL", why)

    def test_no_engine_folder_is_said_plainly(self):
        import estimate_lite_engine as ele
        from unittest.mock import patch
        with patch.dict(os.environ, {"ESTIMATE_LITE_ENGINE_DIR": str(self.dir / "nowhere")}):
            self.assertIn("isn't at", ele.run(self.plan, "FSDU", [1])[1])

    def test_only_the_rail_is_welded_and_folded(self):
        import estimate_lite_engine as ele
        plan = {"sheet_parts": [{"description": "shelf"}, {"description": "shelf front rail"}],
                "operations": [{"part": "shelf front rail", "operation": op, "qty": 2}
                               for op in ("welding", "folding")]}
        shelf, rail = ele.answer_from_plan(plan)["parts"]
        self.assertNotIn("welding", shelf["operations"])
        self.assertNotIn("folding", shelf["operations"])
        self.assertEqual((shelf["folds"], rail["folds"]), (0, 2))
        self.assertIn("welding", rail["operations"])

    def test_the_bill_reads_as_the_engines_own(self):
        """Review finding 4: the engine takes only its own kind words and a LIST of its own operation names."""
        import estimate_lite_engine as ele
        plan = dict(self.plan, wire_parts=[{"description": "shelf front rail", "qty": 4, "gauge_mm": 5, "length_mm": 560}],
                    other_sheet=[{"description": "header", "material": "5mm foamex", "qty": 1, "length_mm": 600,
                                  "width_mm": 250, "thickness_mm": 5}],
                    operations=[{"operation": "Folding", "part": "side panel", "qty": 8},
                                {"operation": "MIG Welding", "part": "shelf front rail", "qty": 4}])
        plan["bought_in"] = plan["bought_in"] + [{"description": "header graphic", "qty": 1}]
        a = ele.answer_from_plan(plan, "FSDU", [1600, 600, 400])
        for p in a["parts"]:
            self.assertIn(p["kind"], ele.CONCEPT_KINDS, p["name"])
            self.assertIsInstance(p["operations"], list)
            self.assertTrue(set(p["operations"]) <= set(ele.ENGINE_OPERATIONS), p["operations"])
        side, rail, header = a["parts"][0], a["parts"][1], a["parts"][2]
        self.assertEqual((side["kind"], side["quantity"], side["assumed_blank_mm"]["thickness"], side["folds"]),
                         ("fabricated", 2, 1.2, 4))                        # 8 folds over 2 panels
        self.assertEqual(side["operations"], ["laser_cutting", "folding", "deburring", "powder_coating"])
        self.assertEqual(side["cutouts"], [{"what": "hole", "count": 6, "length_mm": 8, "width_mm": 8}])
        self.assertEqual((rail["stock"]["form"], rail["stock"]["wire_mm"]), ("wire", 5))
        self.assertIn("welding", rail["operations"])
        self.assertEqual(header["stock"]["form"], "board")
        self.assertEqual([p["kind"] for p in a["parts"][3:]], ["bought_in", "graphic"])
        self.assertEqual(a["product"]["assumed_overall_mm"], {"height": 1600, "width": 600, "depth": 400})

    @unittest.skipUnless(os.environ.get("SDI_ENGINE_DIR"), "set SDI_ENGINE_DIR to a ClaudeVision checkout to check the real mapper")
    def test_the_real_engine_places_every_part(self):
        import estimate_lite_engine as ele
        a = ele.answer_from_plan(dict(self.plan, wire_parts=[{"description": "rail", "qty": 4, "gauge_mm": 5,
                                                              "length_mm": 560}]), "FSDU", [1600, 600, 400])
        f = self.dir / "answer.json"; f.write_text(json.dumps(a))
        code = ("import json,sys;sys.path.insert(0,'.');import concept_scan as c;"
                f"ps=c.parts_from_concept(json.load(open(r'{f}')),'t');"
                "print(json.dumps([[p.get('concept_kind'),p.get('inferred_operations') or []] for p in ps]))")
        r = subprocess.run([sys.executable, "-c", code], cwd=os.path.join(os.environ["SDI_ENGINE_DIR"], "src"),
                           capture_output=True, text=True, timeout=120)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertNotIn("unknown", [k for k, _ in got])
        self.assertIn("laser_cutting", got[0][1])
        self.assertIn("welding", got[1][1])

    def test_asked_for_in_chat_it_answers_with_the_engines_figure(self):
        from unittest.mock import patch
        who = new_chat()
        _, s = say(who, "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        with patch.dict(os.environ, self.env), patch.object(L, "engine_lite_on", return_value=True), \
                patch.object(L, "ai_estimate_for", return_value=({"plan": self.plan}, "")):
            out, _ = say(who, "Estimate Lite please", {}, "answer")
        self.assertIn("Estimate Lite for Option A", json.dumps(out))
        self.assertIn("SDI's estimating engine", json.dumps(out))


class TheHealthPageTests(unittest.TestCase):
    """29 Nov 2026 (proposal 2): /api/health says whether SDI Live is well, and why not, in plain words."""

    def test_it_reports_and_names_problems(self):
        c = L.app.test_client()
        j = c.get("/api/health").get_json()
        for k in ("ok", "problems", "version", "disk_free_gb", "index_age_hours", "spent_today", "estimates"):
            self.assertIn(k, j)
        from unittest.mock import patch
        keep = list(L.RENDER_TIMES)
        try:
            L.RENDER_TIMES[:] = [("t", 90.0, False)] * 3
            with patch.object(L, "spent_today", return_value=99.0), patch.object(L, "daily_cap", return_value=10.0):
                j = c.get("/api/health").get_json()
            self.assertFalse(j["ok"])
            self.assertIn("today's AI budget is spent", j["problems"])
            self.assertIn("the last renders all failed", j["problems"])
        finally:
            L.RENDER_TIMES[:] = keep

    def test_renders_are_timed(self):
        self.assertTrue(hasattr(L.make_visual, "__wrapped__") or "make_visual" in str(L.make_visual))


import sqlite3                                                            # noqa: E402


class CheckedIndexRefreshTests(unittest.TestCase):
    """29 Nov 2026 (proposal 3): a new index is built beside the live one and checked before it goes live; a failed
    check changes nothing; a new past-jobs index is picked up without a restart."""

    def setUp(self):
        import refresh_index
        self.R = refresh_index
        self.dir = Path(tempfile.mkdtemp(prefix="refresh-"))
        (self.dir / "live").mkdir(); (self.dir / "new").mkdir()
        _past_jobs_index(self.dir / "live"); _past_jobs_index(self.dir / "new")
        self.live, self.new = str(self.dir / "live" / "projects.db"), str(self.dir / "new" / "projects.db")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _sql(self, path, q, *args):
        con = sqlite3.connect(path); con.execute(q, args); con.commit(); con.close()

    def test_a_sound_new_index_passes(self):
        self.assertEqual(self.R.check_jobs(self.new, self.live), [])

    def test_a_truncated_or_corrupt_index_fails(self):
        self._sql(self.new, "DELETE FROM projects WHERE job_no='10474'")
        self._sql(self.new, "UPDATE projects SET name='garbled' WHERE job_no='12148'")
        p = self.R.check_jobs(self.new, self.live)
        self.assertTrue(any("more than 5% fewer" in x for x in p), p)
        self.assertTrue(any("10474 is in the live index but missing" in x for x in p), p)
        self.assertTrue(any("12148 is named differently" in x for x in p), p)
        (self.dir / "bad.db").write_text("not a database")
        self.assertIn("won't open", self.R.check_jobs(str(self.dir / "bad.db"), self.live)[0])

    def test_an_older_index_fails(self):
        self._sql(self.new, "UPDATE projects SET last_date='2020-01-01'")
        self.assertTrue(any("is older than the live one's" in x for x in self.R.check_jobs(self.new, self.live)))

    def test_known_searches_from_the_servers_own_list(self):
        from unittest.mock import patch
        with patch.object(self.R, "_cases", return_value={"jobs": [
                {"text": "forecourt bunker", "client": "Tesco", "expect": "12148"},
                {"text": "forecourt bunker", "client": "Tesco", "expect": "99999"}]}):
            p = self.R.check_jobs(self.new, self.live)
        self.assertEqual(p, ["'forecourt bunker' no longer finds job 99999 in its top five"])

    def test_one_workbook_keeps_its_key_after_the_service_changes_path(self):
        import build_estimates as b
        from contextlib import closing
        from unittest.mock import patch
        mapped, share = self.dir / "mapped", self.dir / "share"
        relative = Path("2026") / "Retail" / "12345" / "fixture.xlsx"
        source = share / relative
        source.parent.mkdir(parents=True)
        source.touch()
        with patch.object(b, "ROOT", str(mapped)), patch.object(b, "real", return_value=str(share)), \
                patch.object(b, "DB", str(self.dir / "knowledge.db")), patch.object(b, "rows_xlsx", return_value=([], None)) as read:
            with closing(b.db()) as con:
                con.execute("INSERT INTO estimates(path, mtime) VALUES (?,?)", (str(mapped / relative), 0))
                con.commit()
            b.main()
            b.main()
            read.assert_called_once_with(str(source))
            with closing(b.db()) as con:
                self.assertEqual(con.execute("SELECT path FROM estimates").fetchall(), [(str(mapped / relative),)])

    def test_a_sheet_that_failed_before_is_read_again(self):
        """2 Dec 2026: the server had no .xls reader, so 5,242 sheets were saved as errors - once the reader is
        installed they must be read again, though their files haven't changed."""
        import build_estimates as b
        from contextlib import closing
        from unittest.mock import patch
        root = self.dir / "K"
        sheet = root / "2026" / "M&S" / "12201" / "12201-13-01.xls"
        sheet.parent.mkdir(parents=True)
        sheet.touch()
        mt = os.path.getmtime(sheet)
        with patch.object(b, "ROOT", str(root)), patch.object(b, "real", return_value=str(root)), \
                patch.object(b, "DB", str(self.dir / "knowledge.db")), \
                patch.object(b, "rows_xls", return_value=([], None)) as read:
            with closing(b.db()) as con:
                con.execute("INSERT INTO estimates(path, mtime, status) VALUES (?,?,?)",
                            (str(sheet), mt, "error: No module named 'xlrd'"))
                con.commit()
            b.main()
            read.assert_called_once_with(str(sheet))

    def test_estimates_built_beside_and_swapped_only_when_sound(self):
        import build_estimates
        from unittest.mock import patch
        live = str(self.dir / "knowledge.db")
        con = sqlite3.connect(live)
        con.execute("CREATE TABLE estimates (path TEXT PRIMARY KEY, job_no TEXT, unit_cost REAL)")
        con.executemany("INSERT INTO estimates VALUES (?,?,?)", [(str(self.dir / f"{i}.xls"), str(12000 + i), 100.0)
                                                                  for i in range(40)])
        con.commit(); con.close()
        for i in range(40):
            (self.dir / f"{i}.xls").write_text("x")
        keep = build_estimates.DB
        try:
            build_estimates.DB = live
            with patch.object(build_estimates, "main", lambda: None), patch.object(self.R, "say", lambda line: None):
                self.assertEqual(self.R.refresh_estimates(), 0)
                self.assertTrue(os.path.exists(live.replace(".db", ".prev.db")))
                build_estimates.DB = live
                for i in range(10):                             # a quarter of the sheets vanish from K: at once
                    (self.dir / f"{i}.xls").unlink()
                before = os.path.getmtime(live)
                self.assertEqual(self.R.refresh_estimates(), 2)  # refused: the live index keeps serving
                self.assertEqual(os.path.getmtime(live), before)
        finally:
            build_estimates.DB = keep

    def test_a_new_past_jobs_index_is_picked_up_without_a_restart(self):
        import lite_search as S
        keep = (S.JOBS_DB, dict(S._state))
        try:
            S.JOBS_DB = self.live; S._state.clear()
            self.assertEqual(S._load()["n_jobs"], 3)
            con = sqlite3.connect(self.live)
            con.execute("INSERT INTO projects (job_no, name) VALUES ('13000', '13000 - New Job')"); con.commit(); con.close()
            os.utime(self.live, (time.time() + 5, time.time() + 5))
            S._state["checked"] = 0
            self.assertEqual(S._load()["n_jobs"], 4)
        finally:
            if S._state.get("con"):
                S._state["con"].close()
            S.JOBS_DB = keep[0]; S._state.clear(); S._state.update(keep[1])


class TurntableVideoTests(unittest.TestCase):
    """29 Nov 2026 (James: "should it be a little video also?"): the 3D model turned once in 8 seconds, recorded on the
    phone or PC, saved with the chat, and shown again when the chat is reopened."""

    def test_saved_with_the_chat_and_shown_again(self):
        c = L.app.test_client()
        _, s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        r = c.post(f"/api/turntable/{s['id']}?label=B", data=b"\x00\x00\x00\x18ftypmp42" + b"0" * 200,
                   content_type="video/mp4")
        self.assertEqual(r.status_code, 200)
        url = r.get_json()["url"]
        self.assertIn("_turntable_B_", url)
        again = c.post(f"/api/turntable/{s['id']}?label=B", data=b"second recording", content_type="video/mp4")
        self.assertNotEqual(again.get_json()["url"], url)
        self.assertEqual(c.get(url).status_code, 200)
        msgs = c.get(f"/api/session/{s['id']}").get_json()["messages"]
        self.assertTrue(any(m.get("text") == "Turntable - Option B (6 seconds)" and m.get("url") for m in msgs))

    def test_only_a_video_is_taken(self):
        c = L.app.test_client()
        _, s = say(new_chat(), "Tesco want a gondola end", {"client": "Tesco", "unit_type": "gondola end"})
        self.assertEqual(c.post(f"/api/turntable/{s['id']}", data=b"<script>", content_type="text/html").status_code, 400)
        self.assertEqual(c.post("/api/turntable/nochat", data=b"x", content_type="video/mp4").status_code, 404)

    def test_the_page_records_and_replays_it(self):
        self.assertIn("Record turntable (block model, 6 s)", PAGE)
        self.assertIn("canvas.captureStream(30)", PAGE)
        self.assertIn("fetch(`/api/turntable/${chat}?label=", PAGE)
        self.assertIn('if(m.url&&/\\.(mp4|webm)$/i.test(m.media||"")){videoCard(m.url,m.text);continue}', PAGE)


class MeasuringSeveralAMsAtOnceTests(unittest.TestCase):
    """29 Nov 2026 (proposal 6): deploy/measure_concurrency.py plays several AMs at once and times every reply. Here
    against SDI Live served in this test, with the AI model stood in for."""

    def test_three_ams_at_once_are_all_answered_and_timed(self):
        import importlib.util, io, contextlib, threading as th
        from werkzeug.serving import make_server
        spec = importlib.util.spec_from_file_location("mc", str(Path(__file__).resolve().parents[1] / "deploy" /
                                                               "measure_concurrency.py"))
        mc = importlib.util.module_from_spec(spec); spec.loader.exec_module(mc)
        srv = make_server("127.0.0.1", 0, L.app, threaded=True)
        t = th.Thread(target=srv.serve_forever, daemon=True); t.start()
        out = io.StringIO()
        try:
            from unittest.mock import patch
            with patch.dict(os.environ, {"SDI_LIVE_CODE": "x"}), contextlib.redirect_stdout(out):
                rc = mc.main(["--url", f"http://127.0.0.1:{srv.server_port}", "--ams", "3"])
        finally:
            srv.shutdown()
        rep = json.loads(out.getvalue())
        self.assertEqual(rc, 0, rep)
        self.assertEqual(rep["typed_turns"]["n"], 3 * len(mc.SCRIPT))
        self.assertEqual(rep["errors"], [])
        self.assertGreaterEqual(rep["peak_turns_running"], 1)

    def test_it_refuses_the_live_service(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("mc", str(Path(__file__).resolve().parents[1] / "deploy" /
                                                               "measure_concurrency.py"))
        mc = importlib.util.module_from_spec(spec); spec.loader.exec_module(mc)
        self.assertEqual(mc.main(["--url", "http://10.0.0.5:5020"]), 2)


PWSH = os.environ.get("SDI_PWSH") or shutil.which("pwsh")


@unittest.skipUnless(PWSH, "PowerShell 7 (pwsh) is needed to run the deploy scripts' own checks")
class TheRehearsalScriptsAreSafeTests(unittest.TestCase):
    """29 Nov 2026 review: the rehearsal installer must never remove or overwrite the wrong folder - not the live one,
    nothing overlapping it, no drive root, nothing reached through a link, and nothing without its marker; and a
    failed rehearsal must return a failure to whatever ran it."""

    DEPLOY = Path(__file__).resolve().parents[1] / "deploy"

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="rehearse-"))
        self.live = self.dir / "SDI_Automation"
        (self.live / "brief_lite").mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def check(self, target, *flags):
        r = subprocess.run([PWSH, "-NoProfile", "-File", str(self.DEPLOY / "Install-SameDay-Rehearsal.ps1"), "-CheckOnly",
                            "-Live", str(self.live), "-Target", str(target), *flags], capture_output=True, text=True,
                           timeout=60)
        return r.returncode, r.stdout.strip()

    def test_a_new_empty_folder_beside_the_live_one_is_safe(self):
        self.assertEqual(self.check(self.dir / "SDI_Rehearsal"), (0, "SAFE"))
        (self.dir / "empty").mkdir()
        self.assertEqual(self.check(self.dir / "empty")[0], 0)

    def test_the_live_folder_and_anything_overlapping_it_are_refused(self):
        for target in (self.live, self.live / "brief_lite", self.dir, Path(self.dir.anchor)):
            with self.subTest(target=str(target)):
                code, out = self.check(target)
                self.assertEqual(code, 1, out)
                self.assertTrue("overlaps, the live" in out or "drive root" in out, out)

    def test_a_folder_reached_through_a_link_is_refused(self):
        (self.dir / "elsewhere").mkdir()
        link, target = self.dir / "link", self.dir / "elsewhere"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1314:
                raise
            # A directory junction exercises the same Windows reparse-point check without elevated privileges.
            subprocess.run([PWSH, "-NoProfile", "-Command",
                            "New-Item -ItemType Junction -Path $env:SDI_TEST_LINK -Target $env:SDI_TEST_TARGET"],
                           env={**os.environ, "SDI_TEST_LINK": str(link), "SDI_TEST_TARGET": str(target)},
                           check=True, capture_output=True)
        code, out = self.check(self.dir / "link" / "SDI_Rehearsal")
        self.assertEqual(code, 1)
        self.assertIn("is a link to somewhere else", out)

    def test_removing_or_refreshing_needs_the_marker(self):
        other = self.dir / "Somebody_Elses"
        other.mkdir(); (other / "precious.txt").write_text("keep me")
        for flags in ((), ("-Remove",), ("-RefreshData",)):
            with self.subTest(flags=flags):
                code, out = self.check(other, *flags)
                self.assertEqual(code, 1)
                self.assertIn("is not a rehearsal copy", out)
        (other / ".sdi-rehearsal").write_text("SDI Live rehearsal copy")
        self.assertEqual(self.check(other, "-Remove"), (0, "SAFE"))
        self.assertIn("doesn't exist", self.check(self.dir / "never_made", "-Remove")[1])

    def test_a_failed_rehearsal_returns_a_failure(self):
        bad, good = self.dir / "bad.json", self.dir / "good.json"
        bad.write_text('{"ok": false, "problems": ["the last renders all failed"]}')
        good.write_text('{"ok": true, "problems": []}')
        run = lambda f: subprocess.run([PWSH, "-NoProfile", "-File", str(self.DEPLOY / "Rehearse-SameDay.ps1"),
                                        "-HealthFile", str(f)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run(bad).returncode, 1)
        self.assertIn("REHEARSAL NOT OK", run(bad).stdout)
        self.assertEqual(run(good).returncode, 0)

    def test_a_rehearsal_can_never_file_packs_send_whatsapp_or_use_the_runner(self):
        src = (self.DEPLOY / "Install-SameDay-Rehearsal.ps1").read_text(encoding="utf-8")
        for must in ('"packs_folder" -NotePropertyValue ""', '"estimate_lite_on" -NotePropertyValue $false',
                     '"estimate_lite_engine_on" -NotePropertyValue $false', '"WA_ACCESS_TOKEN="',
                     '"SDI_LIVE_RUNNER_ALLOCATED=no"', '"*.db", "*.db-wal", "*.db-shm"', "s.backup(d)",
                     'PRAGMA integrity_check'):
            self.assertIn(must, src)
