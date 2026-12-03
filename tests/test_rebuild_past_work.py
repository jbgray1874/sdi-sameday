"""The past-work index built on the server from W: (2 Dec 2026) - no dependency on Muhammad's laptop or K:.

James: "Forget Muhammad. We're doing it from scratch and removing all dependency." A fake W: tree is listed, its
pictures thumbnailed and given (fake) CLIP vectors, its drawings read, and the past-jobs list built, checked and
swapped in - all in a temporary folder.
"""
import importlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
WORK = Path(tempfile.mkdtemp(prefix="pastwork-test-"))
shutil.copytree(REPO / "SDI_Automation" / "brief_lite", WORK / "brief_lite",
                ignore=shutil.ignore_patterns("*.db", "out", "client_files", "__pycache__", ".env"))
sys.path.insert(0, str(WORK / "brief_lite"))


def picture(path, colour=(200, 40, 40), size=(900, 700)):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.effect_noise(size, 60).convert("RGB").save(path, "JPEG", quality=95)   # noisy: over the 15 KB floor


def drawing(path, text):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    doc.new_page().insert_text((40, 60), text)
    doc.save(str(path))
    doc.close()


def fake_encode(ims):
    out = np.array([[float(im.size[0]), float(im.size[1])] + [1.0] * 510 for im in ims], dtype=np.float32)
    return out / np.linalg.norm(out, axis=1, keepdims=True)


class RebuildFromWTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="sdi-base-"))
        (self.base / "brief_lite").mkdir()
        self.w = Path(tempfile.mkdtemp(prefix="fake-w-"))
        job = self.w / "Boots" / "12148 - Boots No7 FSDU"
        picture(job / "12148-Creative" / "12148-Renders" / "12148 FSDU render v1.jpg")
        picture(job / "12148-Creative" / "12148-Renders" / "12148 FSDU render v2.jpg", size=(800, 600))
        (job / "12148-Creative" / "tiny-logo.png").write_bytes(b"x" * 100)           # an icon: under the floor
        drawing(job / "12148-01-GA1.pdf", "TITLE: No7 FSDU general arrangement\nDATE 03/10/2026\nDRAWN BY J SMITH\n"
                                          "WEIGHT: 18.5 kg")
        picture(self.w / "TTI" / "11800 - Milwaukee wall bay" / "Renders" / "11800 bay visual.jpg")
        (self.w / "TTI" / "loose file at the top.jpg").write_bytes(b"x" * 20000)
        import rebuild_past_work as R
        importlib.reload(R)
        self.R = R
        R.BASE, R.WORK = str(self.base), str(self.base / "past_work")
        R.CACHE, R.STAGE = str(self.base / "past_work" / "build.db"), str(self.base / "past_work" / "publish")
        R.THUMBS = str(self.base / "all_img_thumbs")
        R.LIVE_DB, R.LIVE_NPZ = str(self.base / "brief_lite" / "projects.db"), str(self.base / "all_img_index.npz")
        import refresh_index
        refresh_index.LOG = str(self.base / "logs" / "index_refresh.log")
        refresh_index.CASES = str(self.base / "studio_data" / "index_checks.json")
        self.roots = [str(self.w)]

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)
        shutil.rmtree(self.w, ignore_errors=True)

    def build(self, accept=False):
        R, far = self.R, time.time() + 600
        con = R.cache()
        try:
            self.assertTrue(R.walk(con, far, self.roots))
            self.assertTrue(R.pictures(con, far, encode=fake_encode))
            R.drawings(con, far)
            return R.publish(con, accept=accept), con
        except Exception:
            con.close()
            raise

    def test_a_full_build_from_w_makes_the_job_list_the_pictures_and_their_thumbnails(self):
        rc, con = self.build()
        con.close()
        self.assertEqual(rc, 0)
        db = sqlite3.connect(self.R.LIVE_DB)
        jobs = dict(db.execute("SELECT job_no, brand FROM projects").fetchall())
        self.assertEqual(jobs.get("12148"), "Boots")
        self.assertIn("11800", jobs)
        n, row = db.execute("SELECT n_drawings, weight_kg FROM projects WHERE job_no='12148'").fetchone()
        self.assertEqual((n, row), (1, 18.5))
        imgs = db.execute("SELECT img_id, job_no, kind, thumb FROM project_images ORDER BY img_id").fetchall()
        db.close()
        emb = np.load(self.R.LIVE_NPZ)["emb"]
        self.assertEqual(emb.shape, (3, 512))                     # the icon and the loose top-level file are left out
        self.assertEqual(len(imgs), 3)                            # picture n is row n
        self.assertEqual(sorted(k for _, _, k, _ in imgs), ["render", "render", "render"])
        for _, _, _, t in imgs:
            self.assertTrue(os.path.exists(t), t)
            self.assertTrue(t.startswith(self.R.THUMBS))
        from PIL import Image
        with Image.open(imgs[0][3]) as im:
            self.assertLessEqual(im.size[0], 432)
            self.assertLessEqual(im.size[1], 600)

    def test_the_next_run_reads_only_what_is_new_or_changed(self):
        rc, con = self.build()
        self.assertEqual(rc, 0)
        before = dict(con.execute("SELECT path, emb FROM images").fetchall())
        new = self.w / "Boots" / "12148 - Boots No7 FSDU" / "12148-Creative" / "12148-Renders" / "12148 render v3.jpg"
        picture(new, size=(1000, 500))
        far = time.time() + 600
        self.assertTrue(self.R.walk(con, far, self.roots))
        todo = [p for (p,) in con.execute("SELECT path FROM images WHERE status IS NULL")]
        self.assertEqual(len(todo), 1)
        self.assertTrue(todo[0].endswith("12148 render v3.jpg"))
        self.assertTrue(self.R.pictures(con, far, encode=fake_encode))
        after = dict(con.execute("SELECT path, emb FROM images").fetchall())
        for p, e in before.items():
            self.assertEqual(after[p], e)
        self.assertEqual(self.R.publish(con), 0)
        con.close()
        self.assertEqual(np.load(self.R.LIVE_NPZ)["emb"].shape[0], 4)

    def test_a_picture_deleted_from_w_leaves_the_index(self):
        rc, con = self.build()
        (self.w / "TTI" / "11800 - Milwaukee wall bay" / "Renders" / "11800 bay visual.jpg").unlink()
        far = time.time() + 600
        self.R.walk(con, far, self.roots)
        self.R.pictures(con, far, encode=fake_encode)
        self.assertEqual(self.R.publish(con, accept=True), 0)
        con.close()
        self.assertEqual(np.load(self.R.LIVE_NPZ)["emb"].shape[0], 2)

    def test_a_build_that_fails_the_checks_leaves_the_live_index_serving(self):
        live = sqlite3.connect(self.R.LIVE_DB)
        live.execute("CREATE TABLE projects (job_no TEXT PRIMARY KEY, name TEXT, last_date TEXT)")
        live.executemany("INSERT INTO projects VALUES (?,?,?)",
                         [(str(10000 + i), f"job {i}", "2026-11-01") for i in range(50)])
        live.commit(); live.close()
        before = Path(self.R.LIVE_DB).read_bytes()
        rc, con = self.build()
        con.close()
        self.assertEqual(rc, 1)
        self.assertEqual(Path(self.R.LIVE_DB).read_bytes(), before)
        self.assertFalse(os.path.exists(self.R.LIVE_NPZ))
        log = Path(self.base / "logs" / "index_refresh.log").read_text(encoding="utf-8")
        self.assertIn("NOT SWITCHED", log)

    def test_accept_switches_it_and_keeps_the_previous_one(self):
        live = sqlite3.connect(self.R.LIVE_DB)
        live.execute("CREATE TABLE projects (job_no TEXT PRIMARY KEY, name TEXT, last_date TEXT)")
        live.execute("INSERT INTO projects VALUES ('9999', 'old', '2026-11-12')")
        live.commit(); live.close()
        rc, con = self.build(accept=True)
        con.close()
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(self.R.LIVE_DB.replace(".db", ".prev.db")))

    def test_stopping_at_the_hour_carries_on_next_run(self):
        con = self.R.cache()
        try:
            self.assertFalse(self.R.walk(con, time.time() - 1, self.roots))     # out of time before the first client
            self.assertEqual(self.R._get(con, "gen_done"), 0)
            self.assertTrue(self.R.walk(con, time.time() + 600, self.roots))
            self.assertEqual(self.R._get(con, "gen_done"), 1)
        finally:
            con.close()

    def test_nothing_is_written_to_w(self):
        before = sorted((str(p), p.stat().st_mtime) for p in self.w.rglob("*"))
        rc, con = self.build(accept=True)
        con.close()
        self.assertEqual(sorted((str(p), p.stat().st_mtime) for p in self.w.rglob("*")), before)

    def test_measure_counts_what_would_be_read_and_writes_nothing(self):
        said = []
        rc = self.R.measure(self.roots, out=said.append)
        text = "\n".join(said)
        self.assertIn("3 pictures", text)
        self.assertIn("1 drawings", text)
        self.assertIn(rc, (0, 1))
        self.assertFalse(os.path.exists(self.R.CACHE))
        self.assertFalse(os.path.exists(self.R.THUMBS))

    def test_the_thumbnails_can_go_on_another_disk_and_sdi_live_finds_them_there(self):
        other = Path(tempfile.mkdtemp(prefix="d-drive-"))
        import refresh_index
        self.R.SETTING = str(self.base / "studio_data" / "past_work.json")
        self.assertEqual(self.R.set_data_dir(str(other / "SDI_PastWork")), 0)
        self.assertEqual(self.R.data_dir(), str(other / "SDI_PastWork"))
        self.R.use_data_dir(self.R.data_dir())
        rc, con = self.build()
        con.close()
        self.assertEqual(rc, 0)
        self.assertTrue(list((other / "SDI_PastWork" / "all_img_thumbs").rglob("*.jpg")))
        self.assertTrue((other / "SDI_PastWork" / "past_work" / "build.db").exists())
        self.assertTrue(os.path.exists(self.R.LIVE_NPZ))                     # the index itself stays beside SDI Live
        import lite_search
        keep = (lite_search.BASE, list(lite_search.THUMB_DIRS))
        try:
            lite_search.BASE = str(self.base)
            d = lite_search._past_work_thumbs()
            self.assertEqual(d, str(other / "SDI_PastWork" / "all_img_thumbs"))
            lite_search.THUMB_DIRS[:] = [d]
            db = sqlite3.connect(self.R.LIVE_DB)
            t = db.execute("SELECT thumb FROM project_images LIMIT 1").fetchone()[0]
            db.close()
            self.assertTrue(os.path.exists(lite_search.thumb(t)))
        finally:
            lite_search.BASE = keep[0]
            lite_search.THUMB_DIRS[:] = keep[1]
            shutil.rmtree(other, ignore_errors=True)

    def test_a_refused_w_letter_is_read_through_its_share(self):
        """3 Dec 2026: the nightly task (SYSTEM) got 'Access is denied' on W:\\Design\\... - it reads \\\\sdi-dc01\\CAD."""
        import lite_search
        R, real_scandir, keep = self.R, os.scandir, (lite_search._drive_map, lite_search.real_path)

        def scandir(p="."):
            if str(p).startswith("W:"):
                raise PermissionError(5, "Access is denied", str(p))
            return real_scandir(p)
        try:
            lite_search._drive_map = lambda: {"W": str(self.w.parent)}
            lite_search.real_path = lambda p: str(p)
            R.os.scandir = scandir
            R._letter_refused.clear()
            con = R.cache()
            self.assertTrue(R.walk(con, time.time() + 600, ["W:\\" + self.w.name]))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM images").fetchone()[0], 3)
            self.assertIn("W", R._letter_refused)
            self.assertEqual(R.real("W:\\x\\y.jpg"), os.path.join(str(self.w.parent), "x\\y.jpg"))
            con.close()
        finally:
            R.os.scandir = real_scandir
            lite_search._drive_map, lite_search.real_path = keep
            R._letter_refused.clear()

    def test_status_reads_only_and_counts_in_one_pass(self):
        import contextlib, io
        rc, con = self.build()
        con.close()
        before = Path(self.R.CACHE).stat().st_mtime
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.R.status_read_only(), 0)
        text = out.getvalue()
        self.assertIn("3 listed, 3 done, 0 to do, 0 unreadable", text)
        self.assertIn("W: listing: complete", text)
        self.assertNotIn("published:  never", text)
        self.assertEqual(Path(self.R.CACHE).stat().st_mtime, before)

    def test_compare_shows_where_the_missing_jobs_are(self):
        live = sqlite3.connect(self.R.LIVE_DB)
        live.execute("CREATE TABLE projects (job_no TEXT PRIMARY KEY, name TEXT, folder TEXT, first_date TEXT, "
                     "last_date TEXT, n_images INT, n_drawings INT)")
        live.executemany("INSERT INTO projects VALUES (?,?,?,?,?,?,?)", [
            ("12148", "Boots No7 FSDU", r"W:\Design\Customers April 08 Onwards\Boots\12148 - Boots", "2026-01-01", "2026-02-01", 3, 1),
            ("4321", "4321 - Old Tesco bay", r"W:\Design\Customers\Tesco\4321 - Old Tesco bay", "2005-01-01", "2006-03-01", 9, 0),
            ("4322", "4322 - Old Asda end", r"W:\Design\Customers\Asda\4322 - Old Asda end", "2006-01-01", "2007-03-01", 0, 0)])
        live.commit(); live.close()
        rc, con = self.build()
        con.close()
        self.assertEqual(rc, 1)                                  # held back: the live list has jobs the new one lacks
        said = []
        self.assertEqual(self.R.compare(out=said.append), 0)
        text = "\n".join(said)
        self.assertIn("In the live list but not the new: 2", text)
        self.assertIn("W:\\Design\\Customers\\", text)
        self.assertIn("4321 4321 - Old Tesco bay", text)
        self.assertIn("1 had no pictures and no drawings", text)
        self.assertIn("2 look like real SDI jobs", text)

    def test_a_job_folder_under_a_brand_folder_is_a_job(self):
        picture(self.w / "Boots" / "No7" / "12055 - BWS Signage" / "Renders" / "sign render.jpg")
        (self.w / "Boots" / "Brand Assets" / "2026" / "120826 Boots Brand Assets").mkdir(parents=True)
        rc, con = self.build()
        con.close()
        db = sqlite3.connect(self.R.LIVE_DB)
        jobs = dict(db.execute("SELECT job_no, name FROM projects").fetchall())
        db.close()
        self.assertEqual(jobs.get("12055"), "12055 - BWS Signage")
        self.assertNotIn("120826", jobs)                         # a date deep down, not a job folder

    def test_title_blocks(self):
        f = self.R.title_block("TITLE: Gondola end header\nDATE 03/10/2026\nDRAWN BY A JONES\nWEIGHT: 2.4 kg")
        self.assertEqual(f, {"title": "Gondola end header", "date": "03/10/2026", "drawn_by": "A JONES",
                             "weight": "2.4 kg"})


class NoDependencyOnMuhammadsFolderTests(unittest.TestCase):
    def test_thumbnails_are_looked_for_on_the_server_not_the_old_k_folder(self):
        src = (WORK / "brief_lite" / "lite_search.py").read_text(encoding="utf-8")
        self.assertNotIn("index-for-server", src)
        import lite_search
        self.assertTrue(any(d.endswith("all_img_thumbs") for d in lite_search.THUMB_DIRS))


if __name__ == "__main__":
    unittest.main()
