"""show_last_chat.py - what happened in one SDI Live chat, for finding a fault (1 Dec 2026). Reads only; changes nothing.

James's test: "I asked to make the visual three times. It's pushing me to do the render, and there's an issue with the
estimate." This prints, for the newest chat (or the one named), in time order:
  * every line said or typed, and every reply, with the time (long ones shortened)
  * every tool the live voice called and what it was told (from the service log)
  * the voice's render permission (held / ready / used) and today's AI spend against the daily budget

Run on the server:
    C:\\SDI_Automation\\.venv-gpu\\Scripts\\python.exe show_last_chat.py              the newest chat
    C:\\SDI_Automation\\.venv-gpu\\Scripts\\python.exe show_last_chat.py <chat id>    that chat
    ... --base C:\\SDI_Rehearsal                                                      the rehearsal copy's chats
"""
import argparse
import json
import os
import re
import sqlite3
import sys
from datetime import date


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("session", nargs="?")
    ap.add_argument("--base", default=r"C:\SDI_Automation")
    ap.add_argument("--width", type=int, default=400)
    a = ap.parse_args(argv)
    db = os.path.join(a.base, "brief_lite", "lite.db")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    s = (con.execute("SELECT * FROM sessions WHERE id=?", (a.session,)).fetchone() if a.session else
         con.execute("SELECT * FROM sessions ORDER BY COALESCE(updated, started) DESC LIMIT 1").fetchone())
    if not s:
        print("No such chat.")
        return 1
    sid = s["id"]
    print(f"CHAT {sid}  '{s['name'] or ''}'  started {s['started']}  updated {s['updated']}")
    try:
        brief = json.loads(s["brief"] or "{}") if "brief" in s.keys() else {}
    except ValueError:
        brief = {}
    flags = {k: v for k, v in brief.items() if k.startswith("_render") or k in ("job_number", "client", "size_mm")}
    if flags:
        print("brief flags:", json.dumps(flags, default=str)[:600])
    row = con.execute("SELECT state FROM voice_render_control WHERE session=?", (sid,)).fetchone()
    print("voice render permission:", row["state"] if row else "(none)")
    today = date.today().isoformat()
    spent = con.execute("SELECT COALESCE(SUM(cost),0) FROM ai_calls WHERE at LIKE ?", (today + "%",)).fetchone()[0]
    try:
        cap = json.load(open(os.path.join(a.base, "studio_data", "ai_switch.json"), encoding="utf-8")).get(
            "brief_lite_daily_cap_usd", "not set (built-in 3.0)")
    except (OSError, ValueError):
        cap = "not set (built-in 3.0)"
    print(f"AI spend today: ${spent:.2f}   daily budget: {cap}")
    kinds = con.execute("SELECT kind, COUNT(*) n, ROUND(SUM(cost),2) c FROM ai_calls WHERE session=? GROUP BY kind",
                        (sid,)).fetchall()
    print("this chat's AI calls:", ", ".join(f"{k['kind']} x{k['n']} (${k['c']})" for k in kinds) or "none")
    print("-" * 100)
    events = [(m["at"], {"in": "AM ", "out": "SID"}.get(m["dir"], m["dir"]),
               re.sub(r"\s+", " ", m["text"] or "") + (f"  [file: {os.path.basename(m['media'])}]" if m["media"] else ""))
              for m in con.execute("SELECT at, dir, text, media FROM messages WHERE session=? ORDER BY at", (sid,))]
    log = os.path.join(a.base, "logs", "SDISameDay.log")
    if os.path.exists(log):
        with open(log, encoding="utf-8", errors="replace") as fh:
            lines = [ln.rstrip() for ln in fh if sid in ln or (sid[:8] in ln and "rt tool" in ln)]
        for ln in lines[-200:]:
            events.append(("~log", "LOG", ln))
    for at, who, text in events:
        if at != "~log":
            print(f"{at[11:19]} {who}: {text[:a.width]}")
    logged = [t for at, w, t in events if at == "~log"]
    if logged:
        print("-" * 100)
        print("SERVICE LOG for this chat (tools the voice called, refusals, errors):")
        for t in logged:
            print("  " + t[:a.width])
    return 0


if __name__ == "__main__":
    sys.exit(main())
