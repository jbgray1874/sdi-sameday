"""measure_concurrency.py - how SDI Live copes with several account managers at once (29 Nov 2026, proposal 6).

Review: "Measure queue wait and completion times with several account managers working together before choosing a
scaling design." This plays N made-up AMs briefing at the same moment against the REHEARSAL copy and times every reply.

    python deploy\\measure_concurrency.py --ams 5                    5 AMs, 6 typed turns each, no renders
    python deploy\\measure_concurrency.py --ams 5 --render           ... and each asks for one render at the end

It asks for the team access code (or reads SDI_LIVE_CODE) and never prints it. It refuses the live SDI Live (port
5020) unless told --live. Each typed turn is one AI call (pennies); --render adds one render per AM (counted against the
same daily AI budget as live). The briefs are made up - no client names.

What it reports: for each turn, how long the AM waited for the reply (median, 90th percentile, worst), any errors,
how many turns were running at the peak, and the rehearsal's AI spend before and after.
"""
import argparse
import getpass
import json
import os
import statistics
import sys
import threading
import time
import urllib.request
import uuid
from http.cookiejar import CookieJar

SCRIPT = ["Acme Retail want a free-standing display unit", "about 1600 high, 600 wide and 400 deep",
          "it holds shampoo bottles, about 20 a shelf", "white body with a blue header and their logo",
          "no lighting", "it goes at an aisle end"]


def stats(seconds):
    if not seconds:
        return {}
    s = sorted(seconds)
    return {"n": len(s), "median_s": round(statistics.median(s), 1),
            "p90_s": round(s[min(len(s) - 1, int(0.9 * len(s)))], 1), "worst_s": round(s[-1], 1)}


class AM:
    def __init__(self, base, code, n):
        self.base, self.n, self.sid = base.rstrip("/"), n, None
        jar = CookieJar()
        self.open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open
        self.cookie = f"lite_access={code}" if code else ""
        self.times, self.errors = [], []

    def _req(self, path, body=None, timeout=60):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Cookie": self.cookie})
        with self.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")

    def say(self, text, peak):
        t0 = time.time()
        try:
            j = self._req("/api/chat", {"text": text, "session": self.sid, "who": f"loadtest-{self.n}",
                                        "new": self.sid is None, "cid": uuid.uuid4().hex})
            turn = j.get("turn")
            peak.enter()
            try:
                while True:
                    time.sleep(0.5)
                    t = self._req(f"/api/turn/{turn}")
                    if t.get("session"):
                        self.sid = t["session"]
                    if t.get("done"):
                        if t.get("error"):
                            self.errors.append(str(t["error"])[:120])
                        break
                    if time.time() - t0 > 300:
                        self.errors.append(f"no reply to '{text[:30]}' in 5 minutes")
                        break
            finally:
                peak.leave()
            self.times.append(time.time() - t0)
        except Exception as e:                               # noqa: BLE001
            self.errors.append(f"{type(e).__name__}: {str(e)[:120]}")


class Peak:
    def __init__(self):
        self.now = self.most = 0
        self.lock = threading.Lock()

    def enter(self):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)

    def leave(self):
        with self.lock:
            self.now -= 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="SDI Live: several AMs at once, timed")
    ap.add_argument("--url", default="http://10.0.0.5:5021")
    ap.add_argument("--ams", type=int, default=5)
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--live", action="store_true", help="allow the live SDI Live (port 5020) - not recommended")
    a = ap.parse_args(argv)
    if ":5020" in a.url and not a.live:
        print("This is the live SDI Live. Point --url at the rehearsal copy (port 5021), or add --live.")
        return 2
    code = os.environ.get("SDI_LIVE_CODE") or getpass.getpass("Team access code (not shown): ")
    probe = AM(a.url, code, 0)
    try:
        before = probe._req("/api/health")
    except Exception as e:                                   # noqa: BLE001
        print(f"Can't reach {a.url}/api/health: {e}")
        return 1
    script = SCRIPT + (["just make it"] if a.render else [])
    ams, peak = [AM(a.url, code, i + 1) for i in range(a.ams)], Peak()

    def run(am):
        for line in script:
            am.say(line, peak)

    t0 = time.time()
    threads = [threading.Thread(target=run, args=(am,)) for am in ams]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    after = probe._req("/api/health")
    typed = [s for am in ams for s in am.times[:len(SCRIPT)]]
    renders = [am.times[-1] for am in ams if a.render and len(am.times) > len(SCRIPT)]
    report = {"ams": a.ams, "wall_s": round(time.time() - t0), "typed_turns": stats(typed),
              "render_turns": stats(renders), "peak_turns_running": peak.most,
              "errors": [e for am in ams for e in am.errors],
              "spent_usd": round((after.get("spent_today") or 0) - (before.get("spent_today") or 0), 2),
              "version": after.get("version")}
    print(json.dumps(report, indent=2))
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())
