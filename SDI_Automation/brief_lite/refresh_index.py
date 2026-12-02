"""refresh_index.py - SDI Live's past-jobs and past-estimates indexes, refreshed and CHECKED before they go live
(29 Nov 2026, proposal 3).

Review: "Build the replacement index separately. Before switching, check known job numbers, client aliases, similar
fixtures, superseded drawings and a job added that day. If a check fails, keep serving the previous index and show its
last successful refresh."

    python refresh_index.py --estimates          rebuild the estimates index (K: estimate sheets) beside the live one,
                                                 check it, then swap it in; the old one is kept as knowledge.prev.db
    python refresh_index.py --check-jobs FILE    check a new past-jobs index (projects.db) before it replaces the live
                                                 one - exit 0 = safe to switch. sameday_index.py (the daily copy from
                                                 K:) runs this before its swap.

The checks, each against the index SDI Live is using now:
  * it opens, and holds at least 95% of the rows the live one has (a half-built or truncated index fails)
  * the 30 newest jobs of the live index are all still there, with the same names
  * its newest job is no older than the live index's newest
  * studio_data/index_checks.json, when present (kept on the server - it names clients and jobs, so never in Git):
        {"jobs": [{"text": "Boots FSDU like 12148", "client": "Boots", "expect": "12148"}],
         "estimates": [{"job": "12148", "min_unit_gbp": 50}]}
    every listed search must still put the expected job in its top five; every listed job must still have an estimate.
A failed check changes nothing: the live index keeps serving, and the reason is written to logs/index_refresh.log and
returned as the exit code.
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
LOG = os.path.join(BASE, "logs", "index_refresh.log")
CASES = os.path.join(BASE, "studio_data", "index_checks.json")


def say(line):
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _cases():
    try:
        return json.load(open(CASES, encoding="utf-8")) or {}
    except (OSError, ValueError):
        return {}


def _rows(path, table):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        con.close()


def check_jobs(candidate, live):
    """-> list of problems (empty = safe to switch)."""
    problems = []
    try:
        n_new = _rows(candidate, "projects")
    except Exception as e:                                   # noqa: BLE001
        return [f"the new past-jobs index won't open ({type(e).__name__}: {str(e)[:120]})"]
    if os.path.exists(live):
        n_live = _rows(live, "projects")
        if n_new < 0.95 * n_live:
            problems.append(f"the new index has {n_new} jobs, the live one {n_live} - more than 5% fewer")
        lc = sqlite3.connect(f"file:{live}?mode=ro", uri=True)
        nc = sqlite3.connect(f"file:{candidate}?mode=ro", uri=True)
        try:
            newest = lc.execute("SELECT job_no, name FROM projects ORDER BY COALESCE(last_date,'') DESC LIMIT 30").fetchall()
            for job, name in newest:
                r = nc.execute("SELECT name FROM projects WHERE job_no=?", (job,)).fetchone()
                if not r:
                    problems.append(f"job {job} is in the live index but missing from the new one")
                elif (r[0] or "").strip().lower() != (name or "").strip().lower():
                    problems.append(f"job {job} is named differently in the new index")
            ln = lc.execute("SELECT MAX(COALESCE(last_date,'')) FROM projects").fetchone()[0] or ""
            nn = nc.execute("SELECT MAX(COALESCE(last_date,'')) FROM projects").fetchone()[0] or ""
            if nn < ln:
                problems.append(f"the new index's newest job ({nn[:10]}) is older than the live one's ({ln[:10]})")
        finally:
            lc.close(); nc.close()
    cases = _cases().get("jobs") or []
    if cases:
        import lite_search
        keep = (lite_search.JOBS_DB, dict(lite_search._state))
        try:
            lite_search.JOBS_DB = candidate
            lite_search._state.clear()
            for c in cases:
                try:
                    hits = lite_search.search(c.get("text") or "", client=c.get("client") or "", n=5) or []
                except Exception as e:                       # noqa: BLE001
                    problems.append(f"searching '{c.get('text')}' failed ({type(e).__name__})")
                    continue
                found = [str((h or {}).get("job_no") or (h or {}).get("job") or "") for h in hits]
                if str(c.get("expect")) not in found:
                    problems.append(f"'{c.get('text')}' no longer finds job {c.get('expect')} in its top five")
        finally:
            if lite_search._state.get("con"):
                try:
                    lite_search._state["con"].close()
                except Exception:                            # noqa: BLE001
                    pass
            lite_search.JOBS_DB = keep[0]
            lite_search._state.clear(); lite_search._state.update(keep[1])
    return problems


def _ok(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(estimates)")}
        where = "status='ok' AND unit_cost > 0" if "status" in cols else "unit_cost > 0"
        return con.execute(f"SELECT COUNT(*) FROM estimates WHERE {where}").fetchone()[0]
    finally:
        con.close()


def check_estimates(candidate, live):
    problems = []
    try:
        n_new = _rows(candidate, "estimates")
    except Exception as e:                                   # noqa: BLE001
        return [f"the new estimates index won't open ({type(e).__name__})"]
    if os.path.exists(live):
        n_live = _rows(live, "estimates")
        if n_new < 0.95 * n_live:
            problems.append(f"the new estimates index has {n_new} sheets, the live one {n_live} - more than 5% fewer")
        # 2 Dec 2026: rows alone don't show a rebuild that read nothing - count the PRICED estimates too
        ok_new, ok_live = _ok(candidate), _ok(live)
        if ok_new < 0.98 * ok_live:
            problems.append(f"the new estimates index has {ok_new} priced estimates, the live one {ok_live} - "
                            "sheets failed to read (see 'errors' above)")
    con = sqlite3.connect(f"file:{candidate}?mode=ro", uri=True)
    try:
        for c in _cases().get("estimates") or []:
            r = con.execute("SELECT MAX(unit_cost) FROM estimates WHERE job_no=?", (str(c.get("job")),)).fetchone()
            if not r or r[0] is None:
                problems.append(f"job {c.get('job')} has no estimate in the new index")
            elif r[0] < float(c.get("min_unit_gbp") or 0):
                problems.append(f"job {c.get('job')}'s estimate looks wrong ({r[0]:.2f})")
    finally:
        con.close()
    return problems


def _swap(new, live, prev):
    """The new file in place of the live one - retried, because SDI Live opens the estimates index for a moment on each
    search and Windows won't replace a file that's open."""
    if os.path.exists(live):
        shutil.copy2(live, prev)
    for i in range(30):
        try:
            os.replace(new, live)
            return True
        except PermissionError:
            time.sleep(2)
    return False


def refresh_estimates():
    import build_estimates
    live = build_estimates.DB
    new, prev = live.replace(".db", ".new.db"), live.replace(".db", ".prev.db")
    if os.path.exists(live):
        shutil.copy2(live, new)                              # incremental: only changed sheets are read again
    build_estimates.DB = new
    t0 = time.time()
    build_estimates.main()
    gone = 0
    con = sqlite3.connect(new)
    try:                                                     # sheets deleted from K: leave the index too
        for (p,) in con.execute("SELECT path FROM estimates").fetchall():
            if not os.path.exists(build_estimates.real(p)):
                con.execute("DELETE FROM estimates WHERE path=?", (p,)); gone += 1
        con.commit()
    finally:
        con.close()
    problems = check_estimates(new, live)
    if problems:
        say("ESTIMATES INDEX NOT SWITCHED - the live one keeps serving: " + "; ".join(problems))
        return 2
    if not _swap(new, live, prev):
        say("ESTIMATES INDEX NOT SWITCHED - the live file stayed open for a minute; it will be tried again tomorrow")
        return 3
    say(f"estimates index refreshed in {time.time() - t0:.0f}s: {_rows(live, 'estimates')} sheets, {gone} removed "
        f"(deleted from K:); previous kept as {os.path.basename(prev)}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--estimates", action="store_true")
    ap.add_argument("--check-jobs")
    a = ap.parse_args(argv)
    sys.path.insert(0, HERE)
    if a.check_jobs:
        import lite_search
        problems = check_jobs(a.check_jobs, lite_search.JOBS_DB)
        say(("NEW PAST-JOBS INDEX FAILED ITS CHECKS: " + "; ".join(problems)) if problems else
            f"new past-jobs index passed its checks ({_rows(a.check_jobs, 'projects')} jobs)")
        return 1 if problems else 0
    if a.estimates:
        return refresh_estimates()
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
