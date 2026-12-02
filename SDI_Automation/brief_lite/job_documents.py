"""Read-only navigation of SDI Live's filed packs and locally generated job files."""
import hashlib
import json
import re
import stat
from contextlib import closing
from datetime import datetime
from pathlib import Path

from flask import abort, render_template_string, request, send_file

JOB_FOLDER = re.compile(r"(.+) \(([A-Za-z0-9_-]+)\)$")
ISSUE = re.compile(r"issue-([a-f0-9]{20})(?:-.+)?$")
TYPES = set(".pdf .html .xlsx .xls .xlsm .docx .doc .pptx .ppt .csv .json .txt .zip .glb .gltf .step .stp .dxf .dwg .jpg .jpeg .png .webp .mp4 .webm".split())
INLINE = {".pdf", ".html", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm"}
PAGE = Path(__file__).with_name("job_documents.html")


def plain(path):
    # Junctions, symlinks and other redirects do not belong in a job listing.
    st = path.lstat()
    return not stat.S_ISLNK(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 1024


def jobs(con, folder, sid=None):
    params = (sid,) if sid is not None else ()
    result = {}
    for row in con.execute("SELECT id, brief, updated, state FROM sessions" + (" WHERE id=?" if params else ""), params):
        try:
            b = json.loads(row["brief"] or "{}") or {}
        except ValueError:
            b = {}
        title = " - ".join(str(x) for x in (b.get("client"), b.get("project_name") or b.get("unit_type")) if x)
        result[row["id"]] = dict(id=row["id"], title=title or b.get("_title") or "Untitled brief",
                                 number=b.get("job_number") or "", folders=[], updated=row["updated"] or "",
                                 deleted=row["state"] == "deleted", brief=b if params else {})
    warning = ""
    if folder:
        try:
            for path in Path(folder).iterdir():
                match = JOB_FOLDER.fullmatch(path.name)
                if not match or (sid is not None and match[2] != sid) or not plain(path) or not path.is_dir():
                    continue
                job = result.setdefault(match[2], dict(id=match[2], title=match[1], number="", folders=[],
                                                       updated="", deleted=False, brief={}))
                job["folders"].append(path)
        except OSError:
            warning = "The shared folder is unavailable. Server copies are shown where available."
    else:
        warning = "Shared filing is switched off for this installation. Files are saved on the server."
    return {key: job for key, job in result.items() if not job["deleted"]}, warning


def files_for(con, job, out):
    files = {}
    warnings = set()
    out = Path(out).resolve()

    def add(path, base, audience, issue, shared):
        try:
            if not path.suffix or path.name.startswith((".", "~$")) or path.name.casefold() in {"desktop.ini", "thumbs.db"}:
                return
            if not shared and path.suffix.lower() not in TYPES:
                return
            if not path.resolve().is_relative_to(base) or not plain(path) or not path.is_file():
                return
            info = path.stat()
        except OSError:
            warnings.add("Some files could not be read. Refresh to try again.")
            return
        key = (issue, audience, path.name.casefold())
        # Keep copies in distinct shared folders when a job was renamed.
        if key in files and files[key]["shared"] and not shared:
            return
        if shared and key in files:
            key += (str(path.parent),)
        group = hashlib.sha256(str(path.parent).encode()).hexdigest()[:24]
        files[key] = dict(path=path, name=path.name, group=group, issue=issue, audience=audience,
                          modified=info.st_mtime, date=datetime.fromtimestamp(info.st_mtime).strftime("%d %b %Y"),
                          shared=shared)

    def scan(folder, base, audience, issue, shared):
        for path in folder.iterdir():
            add(path, base, audience, issue, shared)

    for folder in job["folders"]:
        try:
            base = folder.resolve()
            for path in folder.iterdir():
                if not plain(path):
                    continue
                if path.is_file():
                    add(path, base, "Earlier files", "", True)
                elif path.name in ("Client", "Internal"):
                    scan(path, base, path.name, "", True)
                elif ISSUE.fullmatch(path.name):
                    for audience in ("Client", "Internal"):
                        group = path / audience
                        if group.is_dir() and plain(group):
                            scan(group, base, audience, path.name, True)
        except OSError:
            warnings.add("Some filed documents could not be read. Refresh to try again.")

    sid = job["id"]
    issued = set((job["brief"].get("_issued_files") or {}).values())
    issued.update(r[0] for r in con.execute("SELECT media FROM messages WHERE session=? AND dir='out' AND media IS NOT NULL", (sid,)))
    issue_folders = set()
    for value in issued:
        path = Path(value)
        if path.parent.name in ("Client", "Internal") and ISSUE.fullmatch(path.parent.parent.name):
            issue_folders.add(path.parent.parent)
    for folder in issue_folders:
        if folder.parent.resolve() != out or not folder.is_dir() or not plain(folder):
            continue
        for audience in ("Client", "Internal"):
            group = folder / audience
            if group.is_dir() and plain(group):
                scan(group, out, audience, "issue-" + ISSUE.fullmatch(folder.name)[1], False)
    # Older sessions and outputs produced before a pack is issued use the chat ID in their filename.
    token = re.compile(r"(?<![a-zA-Z0-9])" + re.escape(sid) + r"(?![a-zA-Z0-9])")
    shared_names = {f["name"].casefold() for f in files.values() if f["shared"]}
    if out.is_dir():
        for path in out.iterdir():
            if token.search(path.stem):
                audience = "Working files"
                if path.name.startswith(("Brief_", "SDI_Pricing_", "SDI_Costing_")) or "_SDI_estimate_" in path.name:
                    audience = "Internal"
                elif path.name.startswith("Concept_") and path.suffix.lower() == ".pdf":
                    audience = "Client"
                if path.name.casefold() in shared_names:
                    continue
                add(path, out, audience, "", False)
    return sorted(files.values(), key=lambda f: -f["modified"]), sorted(warnings)


def register(app, db, packs_folder, output_folder, prefix):
    @app.get("/documents/")
    @app.get("/documents/<sid>/")
    @app.get("/documents/<sid>/<group>/<name>")
    def job_documents(sid=None, group=None, name=None):
        root = packs_folder()
        with closing(db()) as con:
            by_id, warning = jobs(con, root, sid)
            job = by_id.get(sid)
            if sid is not None and not job:
                abort(404)
            entries, notices = files_for(con, job, output_folder()) if job else ([], [])
        if group is not None:
            doc = next((f for f in entries if f["group"] == group and f["name"] == name), None)
            if not doc:
                abort(404)
            path = doc["path"]
            if path.suffix.lower() == ".html":
                # Keep interactive client viewers isolated even through proxies that strip CSP headers.
                policy = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'">"""
                template = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
                <title>{{ name }}</title><style>body{margin:0}iframe{width:100%;height:100dvh;border:0;display:block}</style>
                <iframe title="{{ name }}" sandbox="allow-scripts" srcdoc="{{ content }}"></iframe></html>"""
                return render_template_string(template, name=name, content=policy + path.read_text(encoding="utf-8-sig"))
            response = send_file(path, as_attachment=path.suffix.lower() not in INLINE, download_name=doc["name"])
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.cache_control.no_store = True
            return response
        query = request.args.get("q", "").strip()
        found = sorted((j for j in by_id.values() if query.casefold() in
                        f"{j['title']} {j['number']} {j['id']}".casefold()), key=lambda j: j["updated"], reverse=True)
        page = min(max(1, request.args.get("page", 1, type=int)), max(1, (len(found) + 49) // 50))
        start = (page - 1) * 50
        groups = {}
        for item in entries:
            groups.setdefault(item["issue"], {}).setdefault(item["audience"], []).append(item)
        return render_template_string(PAGE.read_text(encoding="utf-8"), base=prefix(), root=root,
                                      out=output_folder(), jobs=found[start:start+50], total=len(found), page=page, job=job, groups=groups, q=query,
                                      notices=([warning] if warning else []) + notices)
