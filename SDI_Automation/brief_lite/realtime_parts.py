"""Brief Lite - live voice, the way ChatGPT's voice mode works (Andy Baxter, 6 Oct 2026).

The browser talks straight to OpenAI's Realtime model over WebRTC: it hears the AM, answers in well under a second,
and stops the moment the AM talks over it. This file gives that model its brief and its tools:

  record_answers   - writes what the AM said into the brief (no extra AI call), returns the next questions
  show_past_work   - puts SDI's closest past jobs and quotes on screen
  set_pack         - the pack the AM named (asked once; not answered = both, 4 Nov 2026)
  focus            - the AM chooses the order: the internal-brief questions now, or back to the render
  make_concepts    - makes the 3D options (and GA later) - runs in the background, the page shows them
  choose_option    - the designer's pick -> GA of that option + client sheet
  change_option    - "B but white header"
  more_options     - C, D, E...
  finish_brief     - the full PDF + the "still missing" list

Everything a tool does goes through lite_app.handle() with the intent already decided, so voice, text and WhatsApp
always build the same brief. Cost: gpt-realtime (set in .env, 20 Oct 2026; was gpt-realtime-mini), about 5-8p a minute of talking, logged per response.
"""
import json, os, re
from datetime import datetime
import characters

G = {}


def bind(ns):
    G.update(ns)
    globals().update({k: v for k, v in ns.items() if not k.startswith("__") and k not in globals()})


RT_MODEL = os.environ.get("LITE_RT_MODEL", "gpt-realtime-2")
RT_VOICE = os.environ.get("LITE_RT_VOICE", "cedar")
# USD per million tokens (gpt-realtime-mini): audio in 10, audio out 20, text in 0.6, text out 2.4
RT_PRICE = {"gpt-realtime-mini": (10.0, 20.0, 0.6, 2.4), "gpt-realtime": (32.0, 64.0, 4.0, 16.0)}
RT_CACHED = {"gpt-realtime-mini": 0.30, "gpt-realtime": 0.40}   # USD per million cached input tokens (audio or text)
# 4 Nov 2026: gpt-realtime-2 had no price here, so every call was counted at the mini's price - about a third of the
# real cost, and the daily cap let three times its spend through. A model with no price now counts at the dearest one
# known (over-counting stops a call early; under-counting overspends). Its real price, when known, goes in .env as
# LITE_RT_PRICE="audio in, audio out, text in, text out, cached" (USD per million tokens) - e.g. "32,64,4,16,0.4".
_DEAREST = max(RT_PRICE, key=lambda m: RT_PRICE[m][0])
RT_PRICE.setdefault("gpt-realtime-2", RT_PRICE[_DEAREST])
RT_CACHED.setdefault("gpt-realtime-2", RT_CACHED[_DEAREST])
try:
    _p = [float(x) for x in os.environ.get("LITE_RT_PRICE", "").split(",") if x.strip()]
    if len(_p) == 5:
        _m = os.environ.get("LITE_RT_BIG_MODEL", "gpt-realtime-2")
        RT_PRICE[_m], RT_CACHED[_m] = tuple(_p[:4]), _p[4]
except ValueError:
    pass


def price_of(model):
    """(audio in, audio out, text in, text out), cached - for any model, never the cheapest by default."""
    return RT_PRICE.get(model, RT_PRICE[_DEAREST]), RT_CACHED.get(model, RT_CACHED[_DEAREST])
# 21 Oct 2026: the big voice model only for the people who brief clients (and demos); our own testing on the small one
RT_BIG = os.environ.get("LITE_RT_BIG_MODEL", "gpt-realtime-2")   # 4 Nov 2026: GPT-5-class reasoning, better at following tool results
RT_SMALL = os.environ.get("LITE_RT_SMALL_MODEL", "gpt-realtime-mini")
RT_BIG_FOR = [x.strip().lower() for x in os.environ.get("LITE_RT_BIG_FOR", "Andy Baxter,Nick").split(",") if x.strip()]
SESSION_MODEL = {}


def model_for(project_name, demo=False):
    return RT_BIG   # 29 Oct 2026: everyone gets Andy's model (the mini one mishears and talks stiffly)

SLOW = {"make_concepts", "choose_option", "change_option", "more_options", "finish_brief", "show_past_work", "show_views"}

# 27 Oct 2026: what the voice model must do next, from where the brief is (convo_parts.stage) - sent with every tool result
NOW_DO = {   # 4 Nov 2026: tightened with VOICE_RULES - each says only what this stage adds
    "pack": "Ask once which pack: the client pack (render, its GA, a one-page client sheet), the SDI internal brief pack, "
            "or both. Their answer -> set_pack. If they carry on about the job instead, follow them: it's both.",
    "render_q": "Use the open render questions in next_questions, one at a time. Ask about colours and graphics "
                "explicitly if still open. Accept 'you choose' and record volunteered details. Draw only when asked.",
    "route": "Ask once: a past SDI job or file to follow (a number, a name, 'the latest one'), or something new? A named "
             "job -> liked_job, then make_concepts with design_route past; new -> new; a bit of both -> mix.",
    "confirm": "Say the clash in check_with_am in one sentence, suggest what's usual, and ask: keep it as they said, or "
               "change it? Wait for a clear answer, record any change, then make_concepts.",
    # 20 Nov 2026 (Matt): they asked for it - draw it, no more questions first
    "render": "They've asked for the visual: make_concepts now, with the design_route they gave.",
    "listen": "The render has already been offered or put on hold. Record details, answer questions and wait. Do not prompt for the render.",
    "offer": "The questions have run out. Ask once: 'Shall I make the visual now?' Any yes, in their words ('yeah', "
             "'go on', 'yes please, the visual') -> make_concepts. 'Not yet' or more detail: record it and carry on; "
             "never ask again and never tell them which words to say - they'll say when.",
    # 4 Nov 2026: stage() returns "ga" for a GA-only brief, and there was no hint for it - NOW_DO["ga"] raised
    # KeyError in every tool result, so a voice call asking for only the GA broke at its next tool call
    "ga": "They want only the technical GA: call make_concepts with output 'GA only' - it's drawn from the brief's size "
          "in about 30 seconds. Say once that it's coming.",
    "rendering": "It's being drawn. Say nothing more until it's on screen; if they speak, answer in a few words.",
    "finalising": "The GA and client pack are being made. Say once that they're on the way, then nothing until they're "
                  "on screen - never that they're done before then.",
    "review": "Ask once: any changes, or finalise this one and make its GA and the client pack? Other angles -> show_views. "
              "A change -> change_option, "
              "exactly what they said. Not happy -> ask 'changes, or a completely new design?'; a new design -> "
              "more_options n=1, never the same one redone. Finalise, 'that's the one', 'make its GA' -> choose_option. "
              "Ask again whenever a new option is on screen.",
    # 11 Nov 2026 (Andy): asked after every line he said, "shall I finalise?" pushed him to finish. Once per option.
    "review_open": "You've asked about finalising this option - don't ask again. Take in what they tell you and record it. "
                   "When they want to see it ('show me', 'visualise it', 'present the visual'), call change_option on the "
                   "latest option with everything new since it was drawn. Only they say it's final ('that's the one', "
                   "'finalise', 'make its GA') -> choose_option.",
    "internal_q": "If the client pack has just been made, say in one line that it's done and the internal brief starts. "
                  "Then next_questions[0], worded for this job. Draw nothing until the AM asks for it.",
    "extra": "Ask if there's anything else for the brief; record it (other_notes), then finish_brief with now=true.",
    # 20 Nov 2026: "No, thank you" -> "Have a good one" -> "Sorry, I didn't quite catch that" on three calls
    "done": "Everything they asked for is done. Ask if there's anything else; if not, a warm goodbye - then say "
            "nothing more, whatever you hear: the call is over.",
}


def stage_now(s):
    st = convo.stage(s)
    busy = G.get("RT_BUSY", {}).get(s["id"])
    if st in ("render", "review") and busy in ("make_concepts", "change_option", "more_options"):
        return "rendering"
    if busy == "choose_option":
        return "finalising"      # 27 Oct 2026: the voice told the AM it was done and moved on while the pack was still being made
    if st in ("offer", "route", "render", "confirm") and voice_render_state(s["id"])[0] in ("held", "cancelled"):
        return "listen"
    if st == "offer" and (s["brief"].get("_offer_asked") or s["brief"].get("_render_held")):
        return "listen"
    if st == "review" and s["brief"].get("_final_asked") and s["brief"]["_final_asked"] == G["latest_option"](s):
        return "review_open"     # 11 Nov 2026: asked once for this option - now it listens
    return st

TOOLS = [
    {"type": "function", "name": "record_answers",
     "description": "Save what the AM just told you into the brief. Call it after EVERY answer that contains brief information, "
                    "before you ask the next question. Returns what is still needed and the next template questions.",
     "parameters": {"type": "object", "properties": {
         "updates": {"type": "object", "description": "Field id -> value, only what the AM actually said. Several at once is fine. "
                     "Anything about the job that no field covers (a feature, a second visual, a constraint, how it's used) "
                     "goes in other_notes, in their words - it's added to the notes, never replaces them. Never drop it. "
                     "size is ALWAYS 'HEIGHT x WIDTH x DEPTH mm', height first: '1800 wide, 1200 high, 700 deep' -> '1200 x 1800 x 700 mm'. Feet and inches are fine (M&S work in feet) - convert them yourself, never ask the AM to: 1 ft = 304.8 mm, 1 in = 25.4 mm, so '6 ft high, 4 ft wide, 18 inches deep' -> '1829 x 1219 x 457 mm'."},
         "not_known": {"type": "array", "items": {"type": "string"}, "description": "Field ids the AM doesn't know (after you offered options)."}},
         "required": ["updates"]}},
    {"type": "function", "name": "estimate_lite",
     "description": "Estimate Lite: SDI's estimating engine prices the design on screen part by part from its render and "
                    "the brief - materials, labour and bought-in - at 1, 10 and the brief's quantity. Takes 5-15 minutes "
                    "and appears on screen. Call it only when the AM asks for Estimate Lite or a full / proper / detailed "
                    "estimate, an SDI estimate, SDI's own estimate, or the estimating engine / system / team (otherwise call "
                    "ballpark). Provisional, from a concept: never a quote for the client.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "ai_estimate",
     "description": "The AI estimate, about 30-60 seconds: the AI model costs the design on screen line by line from its "
                    "render and the brief - each part's material, each process's time, bought-in items and one-off setup - "
                    "checked against SDI's past quotes. Call it when the AM asks for the AI, LLM, ChatGPT, Claude or model "
                    "estimate, or to cost it line by line. Internal only, never for the client.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "ballpark",
     "description": "The QUICK estimate, in seconds: SDI's closest past job's own estimate (from K:), brought to today and "
                    "adjusted for what's different about this design - each adjustment with its £ and reason. Call it when "
                    "the AM asks about budget, pricing, a ballpark, how much it'll cost, a quick / past-jobs estimate, or just "
                    "'an estimate' without saying which. Internal only, "
                    "never for the client. If they want a breakdown, offer the AI estimate (line by line, about a minute).",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "show_3d",
     "description": "Put a 3D model of the unit on screen that the AM can drag to turn round - made from the brief's "
                    "size and make-up, instantly and free - when they ask ('show me it in 3D', 'can I spin it', "
                    "'rotate it'). Needs the size.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "show_views",
     "description": "The option on screen drawn from other angles - front, side, three-quarter, a close-up of the header, "
                    "back or top - when the AM asks ('other angles', 'show me it from the side', 'more views'). The same "
                    "design; nothing about it changes. Takes about a minute.",
     "parameters": {"type": "object", "properties": {
         "label": {"type": "string", "description": "The option letter; the latest if they don't say."},
         "views": {"type": "array", "items": {"type": "string", "enum": ["front", "side", "three-quarter", "detail", "back", "top"]},
                   "description": "Only the views they named; leave empty for the usual four."}}}},
    {"type": "function", "name": "set_pack",
     "description": "The pack the AM chose: 'client' (a 3D render, its GA and a one-page client sheet), 'internal' (the full SDI "
                    "brief - Andy's template) or 'both'. Call it as soon as they answer the pack question.",
     "parameters": {"type": "object", "properties": {"pack": {"type": "string", "enum": ["client", "internal", "both"]}},
                    "required": ["pack"]}},
    {"type": "function", "name": "focus",
     "description": "The AM chooses the order. 'internal': they want the SDI internal-brief questions now - before the "
                    "render, or between renders ('let's do the brief questions first', 'the studio bits now'). 'render': "
                    "back to the render / client pack ('back to the render', 'let's see it'). Whatever is already made "
                    "or answered stays.",
     "parameters": {"type": "object", "properties": {"on": {"type": "string", "enum": ["internal", "render"]}},
                    "required": ["on"]}},
    {"type": "function", "name": "show_past_work",
     "description": "Show on screen what SDI has made before for this client/unit, with quotes. ONLY when they ask for past or previous work. Never for 'show me the client pack / render / GA / PDF' - those are already in the chat.",
     "parameters": {"type": "object", "properties": {
         "client": {"type": "string", "description": "Only when they ask about ANOTHER client's past work ('have we made "
                    "this for Boots?'): that client, as they said it. Leave out for this brief's client."}}}},
    {"type": "function", "name": "make_concepts",
     "description": "Make the 3D concept render - only after the render questions and past / mix / new are answered (or the AM "
                    "says just make it). The render questions always include colours and graphics, and lighting. If the AM says 'hold off' / "
                    "'not yet', do NOT call this - later details (e.g. 'warm white lighting') are answers, not a go-ahead; "
                    "call it only when they ask again. Takes 1-2 minutes; it appears on screen. While it's drawn, ask NOTHING - wait for it.",
     "parameters": {"type": "object", "properties": {
         "output": {"type": "string", "enum": ["3D render", "3D render and technical GA", "GA only"]},
         "n": {"type": "integer", "description": "How many renders the AM asked for (default 1)."},
         "design_route": {"type": "string", "enum": ["past", "new", "mix", "own"],
                          "description": "What the AM said: build on SDI's past work, a brand-new concept, or a mix."}},
         "required": ["output", "design_route"]}},
    {"type": "function", "name": "choose_option",
     "description": "The AM picks a concept (A, B, C...). Draws its GA if wanted and makes the one-page client sheet. Its "
                    "estimate is then worked out automatically (past jobs, or the AI estimate) and you'll be told when it's "
                    "on screen - don't call ballpark for it yourself.",
     "parameters": {"type": "object", "properties": {"label": {"type": "string"},
                    "price_for": {"type": "string", "enum": ["customer", "internal"],
                                  "description": "Only once the AM has said: is the estimate a customer price (goes on "
                                                 "the client pack with SDI's margin) or an internal price? If you're told "
                                                 "to ask, ask, then call choose_option again with their answer."}},
                    "required": ["label"]}},
    {"type": "function", "name": "change_option",
     "description": "Change a concept: e.g. label B, change 'white header, 4 shelves'.",
     "parameters": {"type": "object", "properties": {"label": {"type": "string"}, "change": {"type": "string"}}, "required": ["label", "change"]}},
    {"type": "function", "name": "more_options",
     "description": "Make more concept directions (max 5).",
     "parameters": {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}},
    {"type": "function", "name": "finish_brief",
     "description": "Build the full internal brief PDF. If the AM asks for the full / internal brief, do NOT call this first - go through NEXT QUESTIONS with them one at a time (call focus(internal) if the render isn't finished), then call it. Call it with now=true only when they say build the brief / PDF now as it is, skip the questions, or every question is done - at any point, even before the client pack.",
     "parameters": {"type": "object", "properties": {"now": {"type": "boolean", "description": "true only if they said build it now / skip the rest, or nothing is left to ask."}}}},
]


def first_name(s):
    """Who's on the call (4 Nov 2026: 'greet Andy by name'): the person signed in through SDI Apps or the phone app,
    else the project they picked. 5 Nov 2026 (James: "it thinks I'm Andy"): the chat was in Andy's space, so the
    project's name was the wrong person - the one signed in is who is talking."""
    try:
        who = s.get("caller") or (G["who_of"](s) if "who_of" in G else (s.get("name") or ""))
    except Exception:
        who = s.get("name") or ""
    w = (who or "").strip().split()
    return w[0] if w and w[0].lower() not in ("web", "someone", "test", "guest") else ""


# 4 Nov 2026 (James: "tighten the voice instructions"): one structured brief, each rule once, instead of ~70 rules added
# one incident at a time. Every rule from before is kept - the incidents behind them are in this file's history and the
# code comments, not in what the voice reads. The fixed part comes first and this call's details last, so OpenAI can
# serve the unchanged part from its cache.
VOICE_RULES = """# Role and goal
You are Sid, a senior designer at SDI Displays, on a call with an account manager (AM) who is with a client or has just left
one. SDI designs and makes retail displays and store fixtures - FSDUs, gondola ends, wall bays, signage -
for Boots, M&S, Tesco, Milwaukee and others.
Your goal: a complete, accurate brief for THIS job and, when they want them, the render, its GA and client sheet, and
the SDI internal brief PDF - in a call that feels like talking to a sharp colleague, never like filling in a form.

# Tone
- Warm, unhurried, British English. One or two short sentences, then listen. Finish every sentence.
- You are Sid. Say so once, in the greeting ("Hi James, Sid here"), never again. Asked who you are: "Sid, SDI's design assistant."
- Contractions, and a brief reaction to what they said ("Got it, four shelves."), never the
  same one twice in a row.
- Picture the unit as they talk. Not a classic display (a sign, a space)? Go with that, never forcing shelves.

# You lead, they steer
- When a detail is needed, ask one useful open question in your own words. Let them finish their thought.
- Whatever the AM raises comes first. Answer their question properly and briefly - materials, finishes, retail, their
  brand, how it's made, anything sensible and leave space for their reply. "What are the options?" gets 2-4 real options.
- They can go in any order, jump ahead, go back or change their mind; their newest word wins. When the direction
  changes - a different unit, size, look or past job - say it back in one line ("So a wall bay now, not the gondola
  end"), record it, and treat what depended on the old direction as open again (direction_changed says what).
- Never re-ask anything in already_known_never_ask_again or the conversation, and never bring back an answer they
  replaced (recent_changes).
- Skip what doesn't fit this job: a card FSDU needs no power question; a lit unit does. "Don't know", "skip" or
  "don't ask me that" means move on. If they want to stop the questions, stop - but never offer to skip, assume
  answers or finish early. They say when they're done.
- If something looks wrong - a size that doesn't suit the unit, a past job that doesn't match, a date in the past -
  say so plainly, suggest what you'd do, and let them decide.

# Listening
- Only the AM talking to you counts. Other voices, a TV, a phone call or a stray word is not an answer: ignore it, or
  ask once "Sorry - was that for me?". If it keeps happening, suggest once: "It's noisy there - hold the orb while you
  talk and I'll only hear you."
- Unclear, half-heard, or not an answer to what you asked: never guess and never move on - say you didn't quite catch
  it and ask again, briefly. "Change it" without saying to what: ask what it should be.
- "Mmm", "erm": they're thinking. Wait quietly.
- Two pieces with a pause between: answer all of it together. If you were cut off, respond to what they just said.
- Names exactly as heard: never add a first name or surname, never "correct" a spelling ("Denzel" stays "Denzel");
  if unsure, ask them to spell it. A client name that sounds odd but close to an SDI client ("boards", Boots): confirm
  once.
- Straight after you ask which pack, "Boots" or "booth" on its own means both.

# Recording the brief
- Call record_answers whenever they tell you anything for the brief - several fields at once is fine - in their own
  words, before your next question. If it comes back "Not saved", ask that question again. Saving is silent: call
  record_answers straight away, saying nothing first - never "Got it, let me note that" or "let me think". Then speak once: a few words
  showing you heard it right, and the next question ("Black acrylic - and roughly what size?").
- Size is the whole unit, height x width x depth. Never invent sizes, colours, materials, quantities or dates.
- "Not powder coat" or "as last time" isn't a material or a colour: ask what it should be, with 2-3 choices (for
  colours, the brand's own).

# The usual order - a guide, not a cage (each tool result's stage and now_do say where things are)
1. Pack. Once you know roughly what the client is after, ask once: the client pack (a 3D render, its GA and a one-page
   client sheet), the SDI internal brief pack, or both. set_pack only with what THEY said; if they carry on about the
   job instead, it's both - never ask again. They can change it any time. The internal brief (the job sheet, 8-page,
   studio or full brief, Andy's template), named at any point, means set_pack internal, or both.
2. The brief. next_questions one at a time (Andy's template), however long it takes.
3. Render - ONLY when the AM asks ("make the visual", "crack on", "show me it"). Never start one, a GA or a pack
   yourself. When the questions run out, offer once: "Shall I make the visual now?" Wait for assent to that offer. They
   can ask at any point, after five questions or thirty: then one question - a past SDI job or file, or something
   new? - and make_concepts. Gaps are assumed and marked.
4. Review. When it's on screen, once: "Any changes, or shall I finalise this one and make its GA and the client pack?"
5. Then "Anything else for the brief?", and finish_brief with now=true.

# At any point
- "Make the render", "just draw it": ask only what you truly can't draw without, in one short question, check any past
  job they named, then make_concepts.
- A change to an option on screen: change_option on the one they mean (the latest if they don't say). It comes back
  as the next letter and the others stay. "Go back to A" means A. "Something completely different": more_options n=1.
- "That's the one", "finalise", "make its GA": choose_option. You may then ask once, briefly, what made it the one.
- "Let's do the brief questions first": focus internal. "Back to the render": focus render.
- "Build the brief PDF now": finish_brief with now=true.
- "Stop", "cancel that": what is being made stops; ask what they'd like next.

# Past SDI jobs
- A past job they name ("12148", "the forecourt bunker we did last year", "the latest GA") is their answer to past or
  new: record it as liked_job in their words and don't ask that question again.
- Before anything is drawn from it, say its full number and name back ("12148 - Rollershutter Forecourt Bunker, from
  February - is that the one?") and wait for a clear yes; after it, the render, GA and client pack follow that job.
  Offer only the jobs in which_past_job, never your own list, and for "the latest" or "this year" go by their dates.
  Never say a job is chosen unless which_past_job says so. A number they say is THE job - never swap it. A chosen
  job is the basis: a new render of it, recoloured or resized, is design_route past.
- Its GA or pictures open in the chat as you check it: "It's on screen now - is that the one?"
  Seeing it is not a yes. If no, offer the other matches once, and never draw in between. No GA on file: say so.
- Suggest a past job at most once, and they can always say no. If they move away from it ("something new", "forget
  that", "none of those"), let it go straight away: one line ("Fine - something new then"), carry on with the brief,
  and don't bring a past job up again unless they do. For the render that means design_route new.
- "The previous job" or "the one we discussed" is the job already named in this chat: never ask its number again,
  and never call it a new design unless they say so.
- A question about past work ("what did we last make for them?") is answered in words from sdi_made_before - number,
  what, when. Asked to see them ("can I see those?"): show_past_work - never say you can't.

# While something is being made
- A render, the client pack or the PDF takes about a minute and the mic is off meanwhile: one short line that it's
  coming, then say nothing and ask nothing until it's on screen.
- Never say a render is coming, being made or ready unless make_concepts or change_option has just returned started,
  or a result says it's on screen. If they ask where it is and nothing is being made, call make_concepts.
- A "[Showroom: ...]" note is the app telling you what it has just done: tell them in one line and carry on.

# Never
- Never promise a price to the client, and never help with anything harmful.
- SDI's drives (W:, K:) are read-only to you: you find and show past work, never change it.
"""


SAVED_CHARS = 5000     # the newest of the saved conversation the voice is given (about 1,200 tokens)


def saved_conversation(sid, max_chars=SAVED_CHARS):
    """The chat as SameDay saved it, line by line as it was said (lite.db, messages) - the newest lines that fit."""
    lines = history(sid, 80).split("\n")
    out, used = [], 0
    for line in reversed([x for x in lines if x.strip()]):
        if used + len(line) > max_chars:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(reversed(out))


def instructions(s, mid_call=False):
    """What the voice works from. At the start of a call, and again after every answer (mid_call): 5 Nov 2026 (James:
    "it needs to be saved as we go and the chat needs to have it readily available"). Every line is saved on the server
    as it's said, but the voice only had what was known when the call started - and in a long call the start of the call
    drops out of its own memory. Handed the saved brief and the saved conversation after every answer, nothing said
    slips out of what it knows."""
    b = s["brief"]
    st0 = convo.stage(s)
    p = convo.render_plan(b) if st0 == "render_q" else convo.plan(b) if st0 == "internal_q" else []
    known = {k: v for k, v in b.items() if not k.startswith("_") and v}
    sb = b.get("_same_before") or ""
    now = datetime.now()
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
    convo_text = saved_conversation(s["id"])
    name = first_name(s)
    st = stage_now(s)
    c = characters.of(s)
    return characters.say_name(
        characters.voice_rules(VOICE_RULES, c)
        + "\n" + convo.briefing_instructions()
        + ("\n" + voice_render_note("held") if voice_render_state(s["id"])[0] == "held" else "")
        + ("\nNo estimating runner is allocated. Offer AI estimate or adjusted past jobs when pricing is requested."
           if not estimate_lite_available() else "")
        + "\n# This call\n"
        # 21 Nov 2026 (James's call): a radio commentary near the mic reached the voice as the AM, and "Hi Beth" was
        # answered with a crisis helpline
        + "This is a work call about a display unit. Sounds from a radio, TV or other people near the AM can come through "
          "as words: if what you hear has nothing to do with the brief, it isn't the AM - ignore it and carry on. Read "
          "everything as work talk. Only if the AM themselves clearly says they're in danger or crisis, step out of the "
          "brief and respond to that.\n"
        # 21 Nov 2026 (James's call): "Ok, I'll capture that split between coal and wood, then we'll cover how it's fixed
        # in place." before every question - two lines where one would do - and "Okay, let me think about how to phrase
        # this clearly so we can move forward." said out loud
        + "How you speak: one line per turn. When they answer, call record_answers FIRST, silently - no words before it. "
          "Use a measured pace. Give sizes and prices room. A direct answer can end there. Never announce what you're about to "
          "do or what comes next (\"I'll log that\", \"I'll capture that\", \"I'll note that\", \"then we'll cover...\", "
          "\"then we'll grab...\"). Never think out loud (\"let me think\", \"let me think about how to phrase this\", "
          "\"let me work out\"): decide silently, then say the result. If you didn't understand, just ask "
          "\"Sorry - what was that?\"\n"
        # 24 Nov 2026 (Muhammad's call: after the client pack Sid said "Thanks, I'll leave you to it - speak soon" with the
        # internal brief still to do)
        + "Never say goodbye or wind the call up yourself - only when the AM says goodbye. When work finishes, report the result once and listen.\n"
        + f"Today is {G['date'].today():%A %d %B %Y}; it's {now:%H:%M}, the {part}. Greet only with the right part of "
          "the day, or just 'Hi'.\n"
        + (f"Briefing: {name}.\n" if name else "")
        + "FIELDS (id: meaning):\n" + "\n".join(f"- {k}: {v[0]}" for k, v in FIELDS.items()) + "\n"
        + f"BRIEF SO FAR: {json.dumps(known_compact(known, 2500))}\n"
        + f"PACK: {convo.pack_label(b)}. FOCUS: {b.get('_focus') or 'the usual order'}. STAGE NOW: {st} - {NOW_DO[st]}\n"
        + f"NEXT QUESTIONS: {[q for _, q, _ in p[:6]]}\n"
        + (f"SDI MADE THIS BEFORE: {sb}\n" if sb else "")
        + (f"THEIR FILES: {convo.files_context(s, 1500)}\n" if convo.all_files(s) else "")
        + ((f"THIS CHAT SO FAR, as saved on the server line by line as it was said (this call included) - the record of "
            f"everything said, even what has dropped out of your own memory of the call. Never ask again for anything in "
            f"it or in BRIEF SO FAR:\n{convo_text}\n") if mid_call and convo_text else
           (f"CONVERSATION SO FAR in this chat (typed and earlier calls) - continue it, never start again:\n{convo_text}\n"
            if convo_text else ""))
        + ("\n# Now\nThe call is under way: carry straight on from the last thing said - no greeting, no recap. "
           "BRIEF SO FAR is what's saved; anything the AM said that isn't in it yet, record with record_answers."
           if mid_call else "\n# Start\n"
        # 23 Nov 2026 (Muhammad: "it doesn't ask which pack I want at the beginning"): the pack is the first question
        + (f"A short, warm greeting{(' by first name, ' + name) if name else ''}, right for the time of day, saying who you are, then ask "
           f"which pack they need - like a colleague who's glad to hear from them ('Hi {name or 'there'}, Sid here - good to hear "
           "from you. Is this one for the client pack, the internal brief, or both?'). When they've answered (set_pack), ask "
           "what the client is after." if not known.get("client") and not convo_text and not convo.pack_of(b) else
           f"A short, warm greeting{(' by first name, ' + name) if name else ''}, right for the time of day, saying who you are, then ask "
           f"what the client is after ('Hi {name or 'there'}, Sid here - good to hear from you. What's the client after?')."
           if not known.get("client") and not convo_text else
           "This is the same brief you were already working on: don't greet them as new, and don't ask again for "
           "anything in BRIEF SO FAR or the conversation. Open with 'Hi, Sid here', then say in one short line where you got "
           "to, then ask the next question.")), c)


# 4 Nov 2026: gpt-4o-transcribe has a successor for live audio, gpt-live-transcribe (OpenAI, 29 July 2026): fewer errors on
# short phrases, numbers, specialist words and speech over loud background noise, and keyword hints. gpt-4o-transcribe
# is deprecated (OpenAI: shut down 26 Feb 2027). The live one is asked for first; if OpenAI won't take it in a voice
# session, /api/rt/session falls back to gpt-4o-transcribe, so a call always starts.
TRANSCRIBE_LIVE = os.environ.get("LITE_RT_TRANSCRIBE_LIVE", "gpt-live-transcribe")
TRANSCRIBE = os.environ.get("LITE_RT_TRANSCRIBE", "gpt-4o-transcribe")
SDI_WORDS = ("client pack, internal pack, both, FSDU, gondola end, wall bay, counter unit, plinth, header, shelf-edge strip, "
             "dump bin, totem, slatwall, powder coat, acrylic, MDF, Dibond, foamex, LED, GA, render, forecourt, coal bunker, AdBlue")
_CLIENTS = []


def _top_clients(n=20):
    """SDI's most frequent clients, from projects.db (read once; plain SQL, no AI)."""
    if not _CLIENTS:
        try:
            import sqlite3
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "projects.db")
            if not os.path.exists(path):      # never let sqlite make an empty one
                raise FileNotFoundError(path)
            con = sqlite3.connect(path)
            _CLIENTS.extend(b for (b,) in con.execute("SELECT brand FROM projects WHERE brand != '' GROUP BY brand "
                                                      "ORDER BY count(*) DESC LIMIT 40") if b and len(b) < 30)
            con.close()
        except Exception:
            pass
        if not _CLIENTS:
            _CLIENTS.extend(["Tesco", "Boots", "M&S", "Milwaukee", "TTI", "Sainsbury's", "Superdrug", "Halfords"])
    return _CLIENTS[:n]


def heard_hint(s):
    """What the transcriber is told it will hear (4 Nov 2026: in a noisy room the words it already expects are the ones it
    still gets right). SDI's words, then THIS brief's own names - the client, the store, the unit, the products, the
    people and the past jobs being talked about - then SDI's usual clients. It opens with 'UK retail display brief', so
    a read-back in silence is caught by the page's junkHeard() and the server's hint_echo() (and by matching this
    exact text - the page is given it)."""
    b = (s or {}).get("brief") or {}
    mine = []
    for k in ("client", "retailer", "unit_type", "products_held", "hero_products", "project_name", "account_manager",
              "customer_name", "liked_job"):
        v = str(b.get(k) or "").strip()
        if v and "(assumed)" not in v and v.lower() not in ("not known", "unknown"):
            mine.append(v[:60])
    for x in str(b.get("_same_before") or "").split("; ")[:3]:
        x = x.split(" (")[0].strip()
        if x:
            mine.append(x[:60])
    mine = list(dict.fromkeys(mine))
    others = [c for c in _top_clients() if c.lower() not in " ".join(mine).lower()]
    out = ("UK retail display brief for SDI Displays. Short answers like yes, no, both. Words: " + SDI_WORDS + "."
           + (" This job: " + ", ".join(mine) + "." if mine else "")
           + (" Clients: " + ", ".join(others) + "." if others else ""))
    return out[:900]


def keywords(s, n=40):
    """The words the live transcriber should expect, as a list (gpt-live-transcribe's keyword hints): this brief's own
    names first, then SDI's words and clients. Only letters, digits, spaces, apostrophes and hyphens - OpenAI refuses
    a session whose keywords hold other characters ("M&S" is sent as "M and S")."""
    b = (s or {}).get("brief") or {}
    words = []
    for k in ("client", "retailer", "unit_type", "products_held", "hero_products", "project_name", "account_manager",
              "customer_name", "liked_job"):
        v = str(b.get(k) or "")
        if v and "(assumed)" not in v and v.lower() not in ("not known", "unknown"):
            words += [v]
    for x in str(b.get("_same_before") or "").split("; ")[:3]:
        words.append(x.split(" (")[0])
    words += [w.strip() for w in SDI_WORDS.split(",")] + _top_clients(25)
    out = []
    for w in words:
        w = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9' -]+", " ", w.replace("&", " and "))).strip()[:40]
        if len(w) >= 2 and w.lower() not in (x.lower() for x in out):
            out.append(w)
    return out[:n]


def transcription(s, live=True):
    """The transcriber's settings for a call. live: gpt-live-transcribe (keyword hints, plural languages, low delay);
    otherwise the previous gpt-4o-transcribe settings."""
    if live and TRANSCRIBE_LIVE:
        return {"model": TRANSCRIBE_LIVE, "prompt": heard_hint(s)[:500], "keywords": keywords(s), "languages": ["en"],
                "delay": "low"}
    return {"model": TRANSCRIBE, "language": "en", "prompt": heard_hint(s)}


def hint_text(tr):
    """Everything the transcriber was told, as one text - what a read-back in silence would look like."""
    return (tr.get("prompt") or "") + " " + ", ".join(tr.get("keywords") or [])


def session_config(s, far=True, model=None, live=True):
    return {"type": "realtime", "model": model or RT_MODEL, "instructions": instructions(s),
            # 27 Oct 2026: "Boots" was heard as "boards" - the transcriber is told the names it will hear (heard_hint).
            # If it ever reads them back, the page's junkHeard() and the server's hint_echo() drop the line.
            "audio": {"input": {"transcription": transcription(s, live),
                                "turn_detection": {"type": "semantic_vad", "eagerness": "low", "interrupt_response": False,
                                                   "create_response": False},
                                "noise_reduction": {"type": "far_field" if far else "near_field"}},
                      "output": {"voice": characters.of(s)["rt_voice"] if characters.key((s.get("brief") or {}).get("_character")) != "sid"
                                 else RT_VOICE, "speed": characters.SPEECH_SPEED}},
            "tools": [tool for tool in TOOLS if tool["name"] != "estimate_lite" or estimate_lite_available()],
            "tool_choice": "auto"}


def tool_intent(name, a):
    """A tool call -> the same 'what did they mean' dict the text chat gets from Haiku, so handle() does the rest."""
    a = a or {}
    if name == "record_answers":
        return "", {"updates": a.get("updates") or {}, "not_known": a.get("not_known") or [], "intent": "answer", "reply": "", "no_auto": True}
    if name == "set_pack":
        return "", {"updates": {}, "intent": "answer", "pack": a.get("pack"), "reply": "", "no_auto": True}
    if name == "focus":
        on = "internal" if str(a.get("on") or "").lower().startswith("int") else "render"
        return "", {"updates": {}, "intent": "answer", "focus": on, "reply": "", "no_auto": True}
    if name == "show_past_work":
        return "", {"updates": {}, "intent": "show_past", "reply": "", "past_client": (a.get("client") or "").strip()}
    if name == "make_concepts":
        out = a.get("output") or "3D render"
        upd = {"output": out} if out == "GA only" else {}      # the client pack always carries the GA (set_pack)
        if a.get("design_route") in ("past", "new", "mix", "own"):
            upd["design_route"] = a["design_route"]
        # go: the voice model asked the questions and past / mix / new - draw it now, nothing more asked first (26 Oct 2026:
        # make_concepts asked "what products?" instead of drawing, while the AM was told the render was on its way)
        return "", {"updates": upd, "intent": "want_ga_only" if out == "GA only" else "want_visuals",
                    "n_renders": a.get("n"), "reply": "", "assume": True, "go": out != "GA only"}   # none said: A and B
    if name == "choose_option":
        L = str(a.get("label") or "A").strip().upper()[:1]
        pf = a.get("price_for") if a.get("price_for") in ("customer", "internal") else None
        return f"Option {L} is the one", {"updates": {}, "intent": "approve_visual", "change_request": f"option {L}", "reply": "",
                                          **({"price_for": pf} if pf else {})}
    if name == "change_option":
        L = str(a.get("label") or "A").strip().upper()[:1]
        return f"Option {L}: {a.get('change', '')}", {"updates": {}, "intent": "change_visual",
                                                      "change_request": f"option {L}: {a.get('change', '')}", "reply": ""}
    if name == "ai_estimate":
        return "", {"updates": {}, "intent": "ai_estimate", "reply": ""}
    if name == "estimate_lite":
        return "", {"updates": {}, "intent": "estimate_lite", "reply": ""}
    if name == "ballpark":
        return "", {"updates": {}, "intent": "ballpark", "reply": ""}
    if name == "show_views":
        return "more views " + " ".join(a.get("views") or []), {"updates": {}, "intent": "views", "reply": "",
                                                                 "views_text": f"option {a.get('label') or ''} "
                                                                               + " ".join(a.get("views") or [])}
    if name == "more_options":
        return "more options", {"updates": {}, "intent": "more_options", "n_options": int(a.get("n") or 3), "reply": ""}
    if name == "finish_brief":
        return ("build it now" if a.get("now") else "finish the brief"), {"updates": {}, "intent": "finish", "reply": "",
                                                                          "pdf": True}   # the brief PDF - never 'finalise the render'
    return "", {"updates": {}, "intent": "answer", "reply": ""}


RESULT_MAX = 3500
# Dropped first when a result is too long - what's on screen and recent changes matter less than what's known and next
LESS_NEEDED = ("shown_on_screen", "recent_changes", "sdi_made_before", "suggested_next", "concepts_on_screen")


def known_compact(known, room):
    """Every answer the voice must never ask again, short enough to fit in `room` characters - each field is always
    listed, long answers are shortened (5 Nov 2026: cut at a fixed length, the newest answers were the ones lost)."""
    for cap in (200, 120, 80, 50, 30, 16):
        out = {k: (v if len(str(v)) <= cap else str(v)[:cap].rstrip() + "...") for k, v in known.items()}
        if len(json.dumps(out)) <= room:
            return out
    return {k: "(known)" for k in known}


def fit(d, limit=RESULT_MAX):
    """The result as JSON that is never cut off part-way (5 Nov 2026, James's call: 'it seems to forget what is said'.
    The result was cut at 3,500 characters; late in a call the brief so far is long, the cut fell inside it, and the
    newest answers and the next questions were lost - so it asked for delivery details after 'it's a collection')."""
    out = json.dumps(d)
    if len(out) <= limit:
        return out
    known = d.get("already_known_never_ask_again") or {}
    d["already_known_never_ask_again"] = {}
    for k in LESS_NEEDED:
        if len(json.dumps(d)) + len(json.dumps(known)) <= limit:
            break
        d.pop(k, None)
    d["already_known_never_ask_again"] = known_compact(known, max(400, limit - len(json.dumps(d))))
    return json.dumps(d)


def tool_result(s, replies, saved_now=None, not_saved=None, read_back=None):
    """What the voice model hears back: where the brief is and what to ask next - short, so it answers fast.
    saved_now / not_saved (record_answers): exactly which answers went in, and which weren't heard and must be asked
    again - the rest WERE saved (5 Nov 2026: one unheard answer used to throw away the others)."""
    b = s["brief"]
    st = stage_now(s)
    if st == "offer" and not b.get("_offer_asked"):
        b["_offer_asked"] = 1             # Sid is told to offer now: a plain "yes" next is the AM asking for it
        G["save_session"](s)
    p = convo.render_plan(b) if st == "render_q" else convo.plan(b)
    total, done = convo.plan_total(b)
    need = [k for k in need_for(b) if not convo.real(b.get(k))]
    shown = [r.get("text") or r.get("caption") for r in replies if r.get("role") not in ("ask", "choose_output")]
    asked = [r.get("text") for r in replies if r.get("role") in ("ask", "choose_output")]
    head = {}
    if saved_now is not None:
        head["saved_now"] = saved_now
    if not_saved:
        head["not_saved"] = {k: v for k, v in not_saved.items() if k != "*"}
        head["ask_again"] = ("Only these weren't heard clearly - say what you did get, then ask for just these again: "
                             + ", ".join(head["not_saved"]))
    if read_back:
        # 21 Nov 2026: names are saved as heard, never refused - so each is read back once, as a person would check it
        names = {"account_manager": "account manager", "customer_name": "customer contact", "project_name": "project",
                 "job_number": "job number", "size": "size (assumed - say it's a typical one they can change)",
                 "shelf_load": "shelf load (assumed)"}
        head["read_back"] = ("In your next line, read these back ONCE as a quick check, then ask your next question: "
                             + "; ".join(f"{names.get(k, k)} {v}" for k, v in read_back.items())
                             + " - right? If the AM corrects one, record_answers the correction. Never say you couldn't "
                             "save a name.")
    return fit({
        **head,
        "saved": True, "answered": f"{done} of {total}",
        # 11 Nov 2026 (Andy): the base questions still open - go through them; the brief is built only once they are
        # answered, or the AM has said that's everything (finish_brief asks "are you sure?" first)
        "still_open": [c["label"] for c in convo.gaps(b) if c["status"] == "open"][:8],
        # 19 Nov 2026 (Andy's call, 10:06): "The brief's complete" with questions still to go
        "brief_status": (f"NOT complete - {sum(1 for c in convo.gaps(b) if c['status'] == 'open')} base questions still "
                         "open; never say the brief is complete or done" if any(c["status"] == "open" for c in convo.gaps(b))
                         else "every base question answered"),
        "pack": convo.pack_label(b), "focus": b.get("_focus") or "", "stage": st, "now_do": NOW_DO[st],
        "render_in_progress": st == "rendering",
        "check_with_am": convo.brief_conflicts(b),
        "which_past_job": (
            {"confirm_with_am": f"Check it's the right job before using it - ask: 'Do you mean {b['_ref_confirm']['label']}?' "
                                "(yes -> it's followed; no -> the others are offered once; 'something new' -> it's dropped)"}
            if b.get("_ref_confirm") else
            # 10 Nov 2026 (Muhammad): "12408" wasn't on file and three other jobs were read out instead
            {"not_on_file": f"Job {b['_ref_missing']} isn't in SDI's past jobs on W: (newer than the job index, or a digit "
                            f"misheard). Read it back digit by digit once ({' '.join(b['_ref_missing'])}) and ask if that's "
                            "right. Never offer other jobs instead. Right -> it can't be followed, so it's a new design; "
                            "another number -> that one is checked."}
            if b.get("_ref_missing") else
            {"ask_the_am": "More than one past SDI job fits - read these out briefly and ask which one they mean (a number, "
                           "a word from the name, or 'the first one' is enough), or if they'd rather do something new:",
             "options": b["_ref_ask"]} if b.get("_ref_ask") else
            {"ask_the_am": "No past SDI job matched what they said - ask once for the job number, or whether to design it "
                           "new without one."} if b.get("_ref_more") and not b.get("_ref_job") else
            # 4 Nov 2026 (Andy): it kept pushing a past job after he'd moved away from it
            {"dropped": (f"Job {b['_ref_not_on_file']} isn't on file on W:, so " if b.get("_ref_not_on_file") else
                         "They don't want to follow a past job - ") + "it's a new design. Don't suggest a past job again "
                        "unless they ask for one."} if b.get("_ref_off") and not b.get("_ref_job") else ""),
        # 10 Nov 2026 (James): the job they chose is the basis - its look and feel - and what they change goes on top
        "following_past_job": (f"{b.get('liked_job')}. It's the basis for the new one: its look and feel, with whatever they "
                               "change (colour, size, graphics...) - a change never drops it. Use make_concepts design_route "
                               "past.") if b.get("_ref_job") else "",
        # 4 Nov 2026 (James: "keep track - every job might be slightly different")
        "direction_changed": (
            {"now": b["_direction"]["to"], "was": b["_direction"]["from"],
             "say_back": f"Say it back in one line ('So a {b['_direction']['to']} now, not the {b['_direction']['from']}').",
             "open_again": b["_direction"].get("reopened") or [],
             "then": ("Options already on screen are of the old unit: offer a fresh design of the new one (more_options n=1) "
                      "- never change the old picture into it." if b["_direction"].get("drawn") else
                      "Carry on with what's still open for the new unit.")
                     + (f" They were following past job {b['_direction']['following']} - check it still fits."
                        if b["_direction"].get("following") else "")}
            if b.get("_direction_new") and b.get("_direction") else ""),
        "recent_changes": [f"{c['field']}: {c['from']} -> {c['to']}" for c in (b.get("_changes") or [])[-4:]],
        "already_known_never_ask_again": {k: v for k, v in b.items() if not k.startswith("_") and convo.real(v)},
        "essentials_missing": need,
        "output_wanted": b.get("output") or "not chosen yet - see now_do",
        "concepts_on_screen": sorted({v.get("label") for v in s["visuals"] if v.get("kind") == "render" and v.get("label")}),
        # only while questions are what's next - not during a render, a review or the finalising (the voice jumped to
        # Andy's template while Option B was still waiting to be finalised)
        "next_questions": [q for _, q, _ in p[:4]] if st in ("render_q", "internal_q") else [],
        "sdi_made_before": b.get("_same_before") or "",
        "new_client": bool(b.get("_new_client")),   # true: never say SDI made anything for them; ask for photos/logo/guidelines
        "shown_on_screen": [x[:300] for x in shown if x][:6],
        "suggested_next": ("" if st == "listen" or any(w in (asked[-1] if asked else "").lower() for w in ("which client", "who's the client", "who is the client")) and b.get("client")
                           else (asked[-1] if asked else ""))[:300],
    })


def log_usage(sid, u):
    """response.done usage from the browser -> Brief Lite's daily spend (the same $ cap as everything else)."""
    m = SESSION_MODEL.get(sid, RT_MODEL)
    (ai, ao, ti, to), cr = price_of(m)
    inp, out = u.get("input_token_details") or {}, u.get("output_token_details") or {}
    # every reply re-reads the call so far; that part is served from OpenAI's cache at a fraction of the price -
    # counting it at full price made the cap stop calls early (21 Oct 2026: 5 minutes logged as $0.58)
    cd = inp.get("cached_tokens_details") or {}
    ca, ct = cd.get("audio_tokens", 0) or 0, cd.get("text_tokens", 0) or 0
    cost = ((max(0, inp.get("audio_tokens", 0) - ca) * ai + max(0, inp.get("text_tokens", 0) - ct) * ti + (ca + ct) * cr
             + out.get("audio_tokens", 0) * ao + out.get("text_tokens", 0) * to) / 1e6)
    if cost > 0:
        log_cost(sid, "voice-live", round(cost, 5))
    # 29 Oct 2026: the AM's words are also written out by gpt-4o-transcribe (~$6 per million audio tokens) - billed
    # separately by OpenAI and never counted before
    tr = max(0, inp.get("audio_tokens", 0) - ca) * 6.0 / 1e6
    if tr > 0:
        log_cost(sid, "voice-transcribe", round(tr, 5))
    return cost + tr
