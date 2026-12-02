"""characters.py - who the AM talks to in SDI Live: Sid, Beth, Ray or Isla (21 Nov 2026).

James: "Can we also have a few different voices and characters. So English posh lady polite persuasive voice Beth.
Sid. English sounding sharp. Do we have or can we find a Birmingham and a Scottish accent. Let's find an avatar also to
put next to their name and be able to switch between the four."

Every character runs the same brief, with the same rules and tools: only the name, the voice, the accent and the
manner change. One character for the whole chat - the live call (OpenAI Realtime voice + accent in its instructions),
Talk mode (OpenAI text-to-speech voice + accent instructions) and the typed chat (name and manner).

Live and read-aloud voices share accent direction. Audition both modes with local listeners before rollout.
"""
import re

CHARACTERS = {
    "sid": {
        "name": "Sid", "he": "he", "tagline": "Warm, practical UK designer",
        "rt_voice": "cedar", "tts_voice": "fable",
        "manner": "A warm, composed studio lead. Pick up one concrete detail and give the caller room to continue.",
        "accent": "a natural English voice",
        "tts_style": ("A warm, natural British designer chatting to a colleague. An easy, measured pace, "
                      "light and friendly, contractions, no announcer voice, no robotic pauses."),
        "colour": "#F6D946",
    },
    "beth": {
        "name": "Beth", "he": "she", "tagline": "Polished, polite and persuasive",
        "rt_voice": "marin", "tts_voice": "shimmer",
        "manner": "A composed account director. When a choice is due, explain what each option means for the client in a short sentence. Give the caller room to decide.",
        "accent": "a refined, well-spoken English accent (Received Pronunciation)",
        "tts_style": ("A refined, well-spoken English woman with a Received Pronunciation accent - polished, polite and "
                      "gently persuasive, warm and gracious, unhurried, like a senior account director."),
        "colour": "#E1E1D5",
    },
    "ray": {
        "name": "Ray", "he": "he", "tagline": "Friendly, down-to-earth Brummie",
        "rt_voice": "ash", "tts_voice": "ash",
        "manner": "A practical workshop designer. Use familiar words for parts and finishes. When it matters, ask how the unit will be made, stocked or serviced.",
        "accent": "a natural contemporary Birmingham (Brummie) accent, as a man from Birmingham speaking to a colleague",
        "tts_style": "Conversational and matter-of-fact. Give dimensions and job references space to be heard.",
        "colour": "#282928",
    },
    "isla": {
        "name": "Isla", "he": "she", "tagline": "Calm, clear and Scottish",
        "rt_voice": "coral", "tts_voice": "coral",
        "manner": "A thoughtful designer. Notice the visual detail the caller cares about and ask one precise follow-up. Allow a little silence when they are thinking.",
        "accent": "a natural contemporary Edinburgh Scottish accent, as a woman from Edinburgh speaking to a colleague",
        "tts_style": "Calm and conversational. Keep your everyday Scottish cadence when reading measurements.",
        "colour": "#71716B",
    },
}
DEFAULT = "sid"
SPEECH_SPEED = 0.96


def key(value):
    """A character's key from anything the page or the brief carries; Sid when it isn't one of the four."""
    k = re.sub(r"[^a-z]", "", str(value or "").lower())
    return k if k in CHARACTERS else DEFAULT


def of(s):
    """The character for this chat."""
    return CHARACTERS[key(((s or {}).get("brief") or {}).get("_character"))]


def voice_rules(rules, c):
    """Sid's rules, spoken by another character: their name, and their manner and accent for the whole call."""
    if c["name"] == "Sid":
        return rules + f"\n- {c['manner']} Speak in {c['accent']}.\n"
    out = rules.replace("You are Sid,", f"You are {c['name']},").replace("- You are Sid.", f"- You are {c['name']}.")
    out = out.replace('("Hi James, Sid here")', f'("Hi James, {c["name"]} here")')
    out = out.replace('"Sid, SDI\'s design assistant."', f'"{c["name"]}, SDI\'s design assistant."')
    line = f"- {c['manner']}" + (f" Speak in {c['accent']} - every word, the whole call." if c["accent"] else "")
    return out.replace("- Warm, unhurried, British English.", line, 1)


def speech_style(c):
    return f"{c['tts_style']} Speak in {c['accent']}. Pause naturally between ideas and quantities. Read the supplied words as written."


def say_name(text, c):
    """'Sid' in a line written for Sid, for whoever the AM is talking to."""
    return text if c["name"] == "Sid" else re.sub(r"\bSid\b", c["name"], text)


def public():
    """What the page shows for each: name, one line, pronoun and colour (never the voice settings)."""
    return [{"key": k, "name": c["name"], "tagline": c["tagline"], "he": c["he"], "colour": c["colour"]}
            for k, c in CHARACTERS.items()]
