r"""rebuild_past_work.py - SDI Live's past-work index, built on the server from W: (2 Dec 2026).

Muhammad built it on his laptop and left it on K: for the server to copy; that folder is gone and he has left, so the
server's copy stopped at 12 Nov 2026 and the past-work pictures had nowhere to come from. This rebuilds all of it here:

    the past-jobs list        brief_lite\projects.db      which past jobs match a brief (build_projects.py)
    the picture index         all_img_index.npz           "looks like" matching (CLIP clip-ViT-B-32, as before)
    the thumbnails            all_img_thumbs\             the past-work pictures shown on the cards

READ ONLY on W: - files are opened for reading and nothing is ever written there. Everything is kept on the server's C:
under C:\SDI_Automation (the work in progress in past_work\build.db). It picks up where it stopped: each run does only
what is new or changed since the last, so the first build may take a few nights and later ones minutes.

    python rebuild_past_work.py --all --hours 9     the nightly task: list W:, pictures, drawings, then publish
    python rebuild_past_work.py --measure           before the first run: how many pictures are on W:, the space the
                                                    build will take, and the space free on C: (reads only)
    python rebuild_past_work.py --data-dir D:\SDI_PastWork
                                                    once, before the first build: keep the thumbnails and the work in
                                                    progress on another disk (the index itself stays beside SDI Live)
    python rebuild_past_work.py --status            how far it has got (reads only)
    python rebuild_past_work.py --publish           build the new past-jobs list and swap it in if it passes the checks
    python rebuild_past_work.py --publish --accept  swap it in although the checks found differences (the first build
                                                    after Muhammad's: his list was made a little differently)

It runs at low priority, stops at --hours, and never swaps in a list that fails refresh_index.py's checks (unless
--accept); the previous list and picture index are kept as projects.prev.db and all_img_index.prev.npz.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
SETTING = os.path.join(BASE, "studio_data", "past_work.json")   # {"data_dir": "D:\\SDI_PastWork"} - kept on the server
WORK = os.path.join(BASE, "past_work")
CACHE = os.path.join(WORK, "build.db")
STAGE = os.path.join(BASE, "past_work", "publish")  # on C: beside the live files, so the swap is a rename (~1 GB)
THUMBS = os.path.join(BASE, "all_img_thumbs")
LIVE_DB = os.path.join(HERE, "projects.db")
LIVE_NPZ = os.path.join(BASE, "all_img_index.npz")
ROOTS = [r"W:\Design\Customers April 08 Onwards"]      # <client>\<job no - name>\...; ai_switch.json "past_work_roots"
PICTURE = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}
MIN_BYTES, MAX_BYTES = 15_000, 150_000_000             # below: icons and swatches; above: not worth reading
THUMB_BOX = (432, 600)                                 # as Muhammad's
SKIP_DIRS = re.compile(r"^(\$recycle\.bin|system volume information|\..*|~.*)$", re.I)
JOB = re.compile(r"(?<!\d)(\d{4,6})(?!\d)")
JOB_FOLDER = re.compile(r"^\D{0,4}\d{4,5}\s*[-_ ]+\s*[A-Za-z]")   # "12055 - BWS Signage"; not 120826 (a date)
SPARE_GB = 15

sys.path.insert(0, HERE)


def say(line):
    import refresh_index
    refresh_index.say("past work: " + line)


def cache():
    os.makedirs(WORK, exist_ok=True)
    con = sqlite3.connect(CACHE, timeout=30)
    con.executescript("""
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS walked (client TEXT, gen INT, PRIMARY KEY (client, gen));
        CREATE TABLE IF NOT EXISTS folders (path TEXT PRIMARY KEY, name TEXT, brand TEXT, project TEXT, date TEXT,
                                            seen INT);
        CREATE TABLE IF NOT EXISTS images (path TEXT PRIMARY KEY, mtime REAL, size INT, brand TEXT, project TEXT,
                                           folder TEXT, name TEXT, thumb TEXT, emb BLOB, status TEXT, seen INT);
        CREATE TABLE IF NOT EXISTS drawings (path TEXT PRIMARY KEY, mtime REAL, brand TEXT, project TEXT, folder TEXT,
                                             file TEXT, date TEXT, fields TEXT, status TEXT, seen INT);
        CREATE INDEX IF NOT EXISTS images_todo ON images(status);
        CREATE INDEX IF NOT EXISTS images_seen_status ON images(seen, status);
        CREATE INDEX IF NOT EXISTS drawings_todo ON drawings(status);""")
    return con


def _get(con, k, default=0):
    r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return type(default)(r[0]) if r else default


def _set(con, k, v):
    con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, str(v)))


def data_dir():
    r"""Where the thumbnails and the work in progress go (2 Dec 2026: C: had 22.7 GB free - the build needs ~17 GB, so
    they can go on another of the server's disks). None = C:\SDI_Automation as before."""
    try:
        return (json.load(open(SETTING, encoding="utf-8")) or {}).get("data_dir") or None
    except (OSError, ValueError):
        return None


def use_data_dir(d):
    global WORK, CACHE, THUMBS
    if d:
        WORK, CACHE, THUMBS = os.path.join(d, "past_work"), os.path.join(d, "past_work", "build.db"), \
            os.path.join(d, "all_img_thumbs")


def set_data_dir(d):
    """Keep the thumbnails and the build's work on another disk - once, before the first build."""
    drive = os.path.splitdrive(os.path.abspath(d))[0] + os.sep
    if not os.path.isdir(drive):
        print(f"STOP: there is no {drive} on this computer")
        return 2
    os.makedirs(d, exist_ok=True)
    os.makedirs(os.path.dirname(SETTING), exist_ok=True)
    with open(SETTING, "w", encoding="utf-8") as fh:
        json.dump({"data_dir": os.path.abspath(d)}, fh)
    print(f"The thumbnails and the build's work will be kept in {os.path.abspath(d)} "
          f"({shutil.disk_usage(drive).free / 1e9:,.1f} GB free on {drive}). SDI Live looks there for the thumbnails.")
    return 0


def roots():
    try:
        j = json.load(open(os.path.join(BASE, "studio_data", "ai_switch.json"), encoding="utf-8"))
        return [str(r) for r in (j.get("past_work_roots") or [])] or ROOTS
    except (OSError, ValueError):
        return ROOTS


_letter_refused = set()


def real(p):
    r"""W:\... as this process can open it. 3 Dec 2026: as SYSTEM (the nightly task) the W: letter is there but refused
    ("Access is denied"), so a drive whose letter is refused is read through its share (\\sdi-dc01\CAD) instead."""
    import lite_search
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", str(p or ""))
    if m and m.group(1).upper() in _letter_refused:
        share = lite_search._drive_map().get(m.group(1).upper())
        if share:
            return os.path.join(share, m.group(2))
    return lite_search.real_path(p)


def _list_root(root):
    """The client folders under one root - by its letter, or by its share when the letter is refused."""
    try:
        return os.scandir(real(root))
    except PermissionError:
        m = re.match(r"^([A-Za-z]):", str(root))
        d = m.group(1).upper() if m else ""
        if not d or d in _letter_refused:
            raise
        _letter_refused.add(d)
        say(f"the {d}: letter is refused for this account - reading its share instead ({real(root)})")
        return os.scandir(real(root))


def low_priority():
    """A production server: this waits behind SDI Live, the portal and the estimators."""
    try:
        import psutil
        p = psutil.Process()
        p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 10)
    except Exception:                                         # noqa: BLE001
        pass


# ---------------------------------------------------------------------------------------------------------- 1. list W:
def walk(con, deadline, root_list=None):
    """Every job folder, picture and drawing on W: into the cache - only names, sizes and dates; nothing is opened.
    A new listing starts each time the last one finished; a listing cut short by --hours carries on next run."""
    gen, done = _get(con, "gen"), _get(con, "gen_done")
    if gen == done:
        gen += 1
        _set(con, "gen", gen)
        con.commit()
    clients = []
    for root in root_list or roots():
        try:
            clients += [(root, e.name) for e in _list_root(root) if e.is_dir() and not SKIP_DIRS.match(e.name)]
        except OSError as e:
            say(f"can't list {root}: {e}")
            return False
    walked = {c for (c,) in con.execute("SELECT client FROM walked WHERE gen=?", (gen,))}
    for root, client in sorted(clients):
        key = os.path.join(root, client)
        if key in walked:
            continue
        if time.time() > deadline:
            say(f"listing W: stopped for tonight at {client}")
            return False
        _walk_client(con, root, client, gen)
        con.execute("INSERT OR REPLACE INTO walked VALUES (?,?)", (key, gen))
        con.commit()
    _set(con, "gen_done", gen)
    _set(con, "walked_at", datetime.now().isoformat(timespec="seconds"))
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM images WHERE seen=?", (gen,)).fetchone()[0]
    say(f"W: listed: {len(clients)} client folders, {n:,} pictures")
    return True


def _walk_client(con, root, client, gen):
    top = os.path.join(real(root), client)
    for dirpath, dirnames, files in os.walk(top):
        dirnames[:] = [d for d in dirnames if not SKIP_DIRS.match(d)]
        rel = os.path.relpath(dirpath, top)
        parts = [] if rel == "." else rel.split(os.sep)
        project = parts[0] if parts else ""
        canon_dir = os.path.join(root, client, rel) if parts else os.path.join(root, client)
        # the job folder and the folders straight inside it - and (3 Dec 2026) a job folder deeper down, under a brand or
        # year folder: "Boots\No7\12055 - BWS Signage" was missed when only two levels were looked at
        if parts and (len(parts) <= 2 or (len(parts) <= 5 and JOB_FOLDER.match(parts[-1]))):
            try:
                day = datetime.fromtimestamp(os.path.getmtime(dirpath)).date().isoformat()
            except OSError:
                day = None
            con.execute("INSERT OR REPLACE INTO folders VALUES (?,?,?,?,?,?)",
                        (canon_dir, parts[-1], client, project, day, gen))
        if not project:
            continue
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in PICTURE and ext != ".pdf":
                continue
            try:
                st = os.stat(os.path.join(dirpath, fn))
            except OSError:
                continue
            path = os.path.join(canon_dir, fn)
            if ext == ".pdf":
                if not JOB.search(fn) or st.st_size > 60_000_000:    # drawings are named by job: 12148-01-GA1.pdf
                    continue
                _upsert(con, "drawings", path, st.st_mtime, gen,
                        (path, st.st_mtime, client, project, canon_dir, fn, None, None, None, gen))
            elif MIN_BYTES <= st.st_size <= MAX_BYTES:
                _upsert(con, "images", path, st.st_mtime, gen,
                        (path, st.st_mtime, st.st_size, client, project, canon_dir, fn, None, None, None, gen))


def _upsert(con, table, path, mtime, gen, row):
    r = con.execute(f"SELECT mtime FROM {table} WHERE path=?", (path,)).fetchone()
    if r and r[0] == mtime:
        con.execute(f"UPDATE {table} SET seen=? WHERE path=?", (gen, path))
    else:                                                     # new, or changed since it was read: read it again
        con.execute(f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' * len(row))})", row)


# ------------------------------------------------------------------------------------- 2. thumbnails and the CLIP index
def thumb_path(path):
    h = hashlib.sha1(path.lower().encode("utf-8")).hexdigest()
    return os.path.join(THUMBS, h[:2], h[2:18] + ".jpg")


def _thumbnail(path):
    """-> (PIL image for CLIP, thumbnail path) or (None, reason). Reads the picture on W:, writes only on C:."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 400_000_000
    out = thumb_path(path)
    try:
        with Image.open(real(path)) as im:
            im.draft("RGB", (THUMB_BOX[0] * 2, THUMB_BOX[1] * 2))   # JPEGs decode at a fraction of full size
            im = im.convert("RGB")
            im.thumbnail(THUMB_BOX)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            im.save(out, "JPEG", quality=82)
            return im, out
    except Exception as e:                                    # noqa: BLE001
        return None, f"error: {type(e).__name__}: {str(e)[:60]}"


def encoder():
    import lite_search
    m = lite_search.clip_model()
    if m is None:
        raise RuntimeError(lite_search._clip.get("why") or "CLIP didn't load")
    return lambda ims: m.encode(ims, batch_size=32, convert_to_numpy=True, normalize_embeddings=True,
                                show_progress_bar=False)


def pictures(con, deadline, encode=None, batch=64, threads=4):
    """Thumbnails and CLIP for every listed picture not yet done - renders first, newest first."""
    import numpy as np
    os.makedirs(THUMBS, exist_ok=True)
    free = shutil.disk_usage(THUMBS).free / 1e9
    if free < SPARE_GB:
        say(f"pictures not done: only {free:.0f} GB free where the thumbnails go ({THUMBS}; keeping {SPARE_GB} GB spare)")
        return False
    encode = encode or encoder()
    gen = _get(con, "gen_done")
    t0, done = time.time(), 0
    with ThreadPoolExecutor(threads) as pool:
        while time.time() < deadline:
            todo = [r[0] for r in con.execute(
                "SELECT path FROM images WHERE status IS NULL AND seen>=? ORDER BY "
                "(lower(path) LIKE '%render%' OR lower(path) LIKE '%visual%') DESC, mtime DESC LIMIT ?", (gen, batch))]
            if not todo:
                break
            got = list(pool.map(_thumbnail, todo))
            ok = [(p, im, t) for p, (im, t) in zip(todo, got) if im is not None]
            embs = encode([im for _, im, _ in ok]) if ok else []
            for (p, _, t), e in zip(ok, embs):
                con.execute("UPDATE images SET thumb=?, emb=?, status='ok' WHERE path=?",
                            (t, np.asarray(e, dtype=np.float16).tobytes(), p))
            for p, (im, why) in zip(todo, got):
                if im is None:
                    con.execute("UPDATE images SET status=? WHERE path=?", (why, p))
            con.commit()
            done += len(todo)
            if done % (batch * 20) == 0:
                left = con.execute("SELECT COUNT(*) FROM images WHERE status IS NULL AND seen>=?", (gen,)).fetchone()[0]
                say(f"pictures: {done:,} done this run ({done / max(1, time.time() - t0):.1f} a second), {left:,} to go")
    left = con.execute("SELECT COUNT(*) FROM images WHERE status IS NULL AND seen>=?", (gen,)).fetchone()[0]
    say(f"pictures: {done:,} done this run, {left:,} still to do")
    return left == 0


# ------------------------------------------------------------------------------------------- 3. drawings' title blocks
DATE = re.compile(r"(?<!\d)(\d{1,2}/\d{1,2}/\d{4})(?!\d)")
WEIGHT = re.compile(r"WEIGHT\s*[:\-]?\s*([\d.]+\s*k?g)\b", re.I)
DRAWN = re.compile(r"DRAWN(?:\s*BY)?\s*[:\-]?\s*\n?\s*(?!BY\b)([A-Z][A-Za-z.]*(?:[ .][A-Z][A-Za-z.]*)?)")
TITLE = re.compile(r"TITLE\s*[:\-]?\s*\n?\s*([^\n]{3,60})", re.I)


def title_block(text):
    """The SolidWorks title-block fields build_projects.py uses, from the first page's text."""
    f = {}
    for key, rx in (("date", DATE), ("weight", WEIGHT), ("drawn_by", DRAWN), ("title", TITLE)):
        m = rx.search(text or "")
        if m:
            f[key] = m.group(1).strip()
    return f


def drawings(con, deadline):
    try:
        import pymupdf as fitz
    except ImportError:
        try:
            import fitz
        except ImportError:
            fitz = None
    if fitz is None:
        say("drawings skipped: PyMuPDF isn't installed")
        return False
    gen, done = _get(con, "gen_done"), 0
    while time.time() < deadline:
        todo = con.execute("SELECT path FROM drawings WHERE status IS NULL AND seen>=? ORDER BY mtime DESC LIMIT 200",
                           (gen,)).fetchall()
        if not todo:
            break
        for (p,) in todo:
            try:
                with fitz.open(real(p)) as doc:
                    text = doc[0].get_text() if doc.page_count else ""
                con.execute("UPDATE drawings SET fields=?, status='ok' WHERE path=?", (json.dumps(title_block(text)), p))
            except Exception as e:                            # noqa: BLE001
                con.execute("UPDATE drawings SET status=? WHERE path=?", (f"error: {str(e)[:60]}", p))
            done += 1
        con.commit()
    left = con.execute("SELECT COUNT(*) FROM drawings WHERE status IS NULL AND seen>=?", (gen,)).fetchone()[0]
    say(f"drawings: {done:,} read this run, {left:,} still to do")
    return left == 0


# ---------------------------------------------------------------------------------------- 4. publish, checked, swapped
def publish(con, accept=False):
    """The files build_projects.py reads, from the last complete listing of W:; then projects.db beside the live one,
    refresh_index.py's checks, and both files swapped in together."""
    import numpy as np
    import build_projects
    import refresh_index
    gen = _get(con, "gen_done")
    if not gen:
        say("nothing to publish yet - W: hasn't been listed in full")
        return 2
    os.makedirs(STAGE, exist_ok=True)
    meta, embs = [], []
    for path, brand, project, folder, name, thumb, emb in con.execute(
            "SELECT path, brand, project, folder, name, thumb, emb FROM images WHERE status='ok' AND seen=? "
            "ORDER BY path", (gen,)):
        meta.append({"id": len(meta), "name": os.path.splitext(name)[0], "brand": brand, "project": project,
                     "img": thumb, "src": path, "folder": folder})
        embs.append(np.frombuffer(emb, dtype=np.float16))
    if not meta:
        say("nothing to publish yet - no pictures done")
        return 2
    with open(os.path.join(STAGE, "all_img_meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    new_npz = os.path.join(STAGE, "all_img_index.npz")
    np.savez(new_npz, emb=np.vstack(embs).astype(np.float32))
    items = [{"name": n, "brand": b, "project": p, "folder": f, "date": d, "kind": "folder"}
             for n, b, p, f, d in con.execute("SELECT name, brand, project, path, date FROM folders WHERE seen=?", (gen,))]
    with open(os.path.join(STAGE, "master_index.json"), "w", encoding="utf-8") as fh:
        json.dump({"built": datetime.now().isoformat(timespec="seconds"), "items": items}, fh)
    with open(os.path.join(STAGE, "pdf_fields_index.jsonl"), "w", encoding="utf-8") as fh:
        for path, brand, project, folder, fn, fields in con.execute(
                "SELECT path, brand, project, folder, file, fields FROM drawings WHERE status='ok' AND seen=?", (gen,)):
            fh.write(json.dumps({"path": path, "brand": brand, "job": project, "file": fn, "folder": folder,
                                 "fields": json.loads(fields or "{}"), "status": "ok"}) + "\n")
    new_db = os.path.join(STAGE, "projects.db")
    if os.path.exists(new_db):
        os.remove(new_db)
    build_projects.main(base=STAGE, db=new_db, calendar=os.path.join(BASE, "newsys", "studio.db"))
    problems = refresh_index.check_jobs(new_db, LIVE_DB)
    if problems and not accept:
        say("NEW PAST-WORK INDEX NOT SWITCHED - the live one keeps serving: " + "; ".join(problems[:8]) +
            ("" if len(problems) <= 8 else f" (+{len(problems) - 8} more)"))
        return 1
    if problems:
        say("switched although the checks found: " + "; ".join(problems[:8]) + " (--accept)")
    # the pictures first, then the job list: SDI Live reloads both when the job list changes (picture n = row n)
    for new, live in ((new_npz, LIVE_NPZ), (new_db, LIVE_DB)):
        prev = live.replace(".npz", ".prev.npz") if live.endswith(".npz") else live.replace(".db", ".prev.db")
        if not refresh_index._swap(new, live, prev):
            say(f"NOT SWITCHED - {os.path.basename(live)} stayed open for a minute; it will be tried again next run")
            return 3
    shutil.copy2(os.path.join(STAGE, "all_img_meta.json"), os.path.join(BASE, "all_img_meta.json"))
    jobs = refresh_index._rows(LIVE_DB, "projects")
    _set(con, "published_at", datetime.now().isoformat(timespec="seconds"))
    con.commit()
    say(f"published: {jobs:,} past jobs, {len(meta):,} pictures with thumbnails")
    return 0


PER_PICTURE_KB = 62      # thumbnail ~55 KB (Muhammad's: 14.7 GB for 269k) + vectors in the cache, the index and its copy


def measure(root_list=None, out=print):
    """Read only: counts what the build would read on W: and says whether the server has room. Writes nothing."""
    t0, n, size, pdfs, clients = time.time(), 0, 0, 0, 0
    for root in root_list or roots():
        top = real(root)
        try:
            entries = [e for e in _list_root(root) if e.is_dir() and not SKIP_DIRS.match(e.name)]
        except OSError as e:
            out(f"STOP: can't read {root} ({top}): {e}")
            return 2
        for e in entries:
            clients += 1
            for dirpath, dirnames, files in os.walk(e.path):
                dirnames[:] = [d for d in dirnames if not SKIP_DIRS.match(d)]
                if dirpath == e.path:
                    continue
                for fn in files:
                    ext = os.path.splitext(fn)[1].lower()
                    if ext == ".pdf" and JOB.search(fn):
                        pdfs += 1
                    elif ext in PICTURE:
                        try:
                            b = os.path.getsize(os.path.join(dirpath, fn))
                        except OSError:
                            continue
                        if MIN_BYTES <= b <= MAX_BYTES:
                            n, size = n + 1, size + b
            out(f"  {clients} client folders, {n:,} pictures so far ({time.time() - t0:.0f}s)")
    on_c = n * 3.2 / 1e6                                   # the picture index, the job list and their new copies
    need = n * PER_PICTURE_KB / 1e6 - (0 if os.path.splitdrive(THUMBS)[0] == os.path.splitdrive(BASE)[0] else on_c)
    where = os.path.splitdrive(os.path.abspath(THUMBS))[0] or "C:"
    probe = os.path.abspath(THUMBS)
    while not os.path.exists(probe) and os.path.dirname(probe) != probe:
        probe = os.path.dirname(probe)
    free = shutil.disk_usage(probe).free / 1e9
    out(f"\nW: holds {n:,} pictures ({size / 1e9:,.0f} GB to read once) and {pdfs:,} drawings, in {clients} client folders.")
    out(f"The thumbnails and the build's work: about {need:,.1f} GB in {os.path.dirname(THUMBS)}.")
    out(f"Free on {where} now: {free:,.1f} GB. After the build: about {free - need:,.1f} GB.")
    if where.upper() != (os.path.splitdrive(BASE)[0] or "C:").upper():
        c_free = shutil.disk_usage(BASE).free / 1e9
        out(f"On C: (the picture index and the job list, beside SDI Live): about {on_c:,.1f} GB; {c_free:,.1f} GB free.")
    if free - need < SPARE_GB:
        out(f"NOT ENOUGH ROOM on {where} - the build needs {need + SPARE_GB:,.0f} GB free to leave {SPARE_GB} GB spare.")
        return 1
    out("ENOUGH ROOM - the build can run.")
    return 0


def _tally(con, table, done):
    """{'ok': n, 'todo': n, 'error': n} in one pass - over the (seen, status) index where there is one, so the stored
    picture vectors are never read (3 Dec 2026: six full passes over 240,000 rows kept --status waiting)."""
    out = {"ok": 0, "todo": 0, "error": 0}
    for st, n in con.execute(f"SELECT CASE WHEN status IS NULL THEN 'todo' WHEN status='ok' THEN 'ok' ELSE 'error' END, "
                             f"COUNT(*) FROM {table} WHERE seen>=? GROUP BY 1", (done,)):
        out[st] = n
    return out


def compare(new_db=None, live_db=None, out=print):
    """Read only: which past jobs the live list has and the new one doesn't, grouped by where they are on W:, so the
    missing folders can be added to the build (3 Dec 2026: the first build found 9,392 jobs, the live list 12,091)."""
    import collections
    new_db, live_db = new_db or os.path.join(STAGE, "projects.db"), live_db or LIVE_DB
    for p in (new_db, live_db):
        if not os.path.exists(p):
            out(f"No {p} yet.")
            return 2
    ro = lambda p: sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=20)           # noqa: E731
    with closing(ro(live_db)) as lc, closing(ro(new_db)) as nc:
        new = {j for (j,) in nc.execute("SELECT job_no FROM projects")}
        live = lc.execute("SELECT job_no, name, folder, first_date, last_date, n_images, n_drawings FROM projects").fetchall()
    gone = [r for r in live if r[0] not in new]
    out(f"Live list: {len(live):,} jobs.  New list: {len(new):,} jobs.  In the live list but not the new: {len(gone):,}.")
    out(f"New jobs the live list doesn't have: {len(new - {r[0] for r in live}):,}")
    where = collections.defaultdict(list)
    for r in gone:
        f = str(r[2] or "")
        parts = [x for x in re.split(r"[\\/]+", f) if x]
        where["\\".join(parts[:4]) if parts else "(no folder recorded)"].append(r)
    out("\nWhere the missing jobs are (folder: jobs, with examples):")
    for k, rows in sorted(where.items(), key=lambda kv: -len(kv[1]))[:25]:
        eg = "; ".join(f"{r[0]} {str(r[1] or '')[:30]}" for r in rows[:3])
        out(f"  {len(rows):>6,}  {k}   e.g. {eg}")
    by_year = collections.Counter(str(r[4] or r[3] or "")[:4] or "????" for r in gone)
    out("\nBy the year of their last date: " + ", ".join(f"{y}: {n}" for y, n in sorted(by_year.items())))
    thin = sum(1 for r in gone if not (r[5] or r[6]))
    out(f"Of the missing, {thin:,} had no pictures and no drawings in the live list either (a folder name only).")
    # a real SDI job is named "<4-5 digit number> - <words>"; dates (120826), kit codes (556900) and file names
    # ("Icons_106592") were counted as jobs by the old build
    real = [r for r in gone if JOB_FOLDER.match(str(r[1] or "").strip())]
    out(f"\nOf the missing, {len(real):,} look like real SDI jobs (a 4-5 digit number, then a name); the other "
        f"{len(gone) - len(real):,} are dates, codes or file names.")
    for r in real[:15]:
        out(f"  {r[0]:>6}  {str(r[1] or '')[:40]:40}  {str(r[2] or '(no folder)')[-70:]}")
    return 0


def status(con):
    gen, done = _get(con, "gen"), _get(con, "gen_done")
    print(f"W: listing: {'complete' if gen == done else 'in progress'} (last complete {_get(con, 'walked_at', '-')})")
    i, d = _tally(con, "images", done), _tally(con, "drawings", done)
    print(f"pictures:   {sum(i.values()):,} listed, {i['ok']:,} done, {i['todo']:,} to do, {i['error']:,} unreadable")
    print(f"drawings:   {sum(d.values()):,} listed, {d['todo']:,} to do")
    print(f"published:  {_get(con, 'published_at', 'never')}")
    return 0


def status_read_only():
    """--status while the build runs: read only, never waits on the build's writing for more than 20 seconds."""
    if not os.path.exists(CACHE):
        print("Nothing built yet.")
        return 0
    con = sqlite3.connect(f"file:{CACHE}?mode=ro", uri=True, timeout=20)
    try:
        return status(con)
    finally:
        con.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="SDI Live's past-work index, built on the server from W:")
    ap.add_argument("--all", action="store_true", help="list W:, pictures, drawings, then publish")
    ap.add_argument("--walk", action="store_true")
    ap.add_argument("--pictures", action="store_true")
    ap.add_argument("--drawings", action="store_true")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--accept", action="store_true", help="publish even though the checks found differences")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--measure", action="store_true", help="read only: pictures on W:, space needed, space free")
    ap.add_argument("--compare", action="store_true", help="read only: jobs in the live list missing from the new one")
    ap.add_argument("--data-dir", help="keep the thumbnails and the build's work here, e.g. D:\\SDI_PastWork (once)")
    ap.add_argument("--hours", type=float, default=9.0)
    a = ap.parse_args(argv)
    if a.data_dir:
        return set_data_dir(a.data_dir)
    use_data_dir(data_dir())
    if a.measure:
        return measure()
    if a.compare:
        return compare()
    if a.status or not (a.all or a.walk or a.pictures or a.drawings or a.publish):
        return status_read_only()
    with closing(cache()) as con:
        low_priority()
        deadline = time.time() + a.hours * 3600
        listed = (a.all or a.walk) and walk(con, deadline)
        if a.all or a.pictures:
            pics = pictures(con, deadline)
        if a.all or a.drawings:
            drawings(con, deadline)
        if a.publish or (a.all and listed and pics):
            return publish(con, a.accept)
        if a.all and not (listed and pics):
            say("not published tonight - the build carries on next run")
        return 0


if __name__ == "__main__":
    sys.exit(main())
