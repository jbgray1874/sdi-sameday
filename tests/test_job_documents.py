import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from flask import Flask
from html.parser import HTMLParser

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SDI_Automation" / "brief_lite"))
import job_documents


class Links(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.paths = []
        self.feed(page.get_data(as_text=True))

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.paths.append(dict(attrs)["href"])


@pytest.fixture
def archive(tmp_path):
    index = tmp_path / "sessions.db"
    def db():
        con = sqlite3.connect(index)
        con.row_factory = sqlite3.Row
        return con
    con = db()
    con.execute("CREATE TABLE sessions(id,brief,updated,state)")
    con.execute("CREATE TABLE messages(session,dir,media)")
    con.execute("INSERT INTO sessions VALUES (?,?,?,?)", ("abc123", json.dumps({"client":"M&S","unit_type":"Shelf","job_number":"12201"}), "2026-12-02", "open"))
    con.commit()
    con.close()
    share, out = tmp_path / "filed", tmp_path / "out"
    share.mkdir()
    out.mkdir()
    app = Flask(__name__)
    job_documents.register(app, db, lambda: str(share), lambda: str(out), lambda: "/sameday")
    return app.test_client(), share, out, db


def test_filed_jobs_issues_and_files(archive):
    client, share, _, _ = archive
    job = share / "M&S - Shelf (abc123)"
    issue = job / ("issue-" + "0"*20)
    for audience in ("Client","Internal"):
        (issue / audience).mkdir(parents=True)
    (issue/"Client"/"Shelf.pdf").write_bytes(b"client PDF")
    (issue/"Client"/"Shelf_3D.html").write_text("<button>Move</button>")
    (issue/"Internal"/"Costs.xlsx").write_bytes(b"internal workbook")
    (job/"Old.pdf").write_bytes(b"legacy")
    (job/"tmp123").write_bytes(b"partial")
    assert "/sameday/documents/abc123/" in Links(client.get("/documents/?q=12201")).paths
    assert "abc123" not in client.get("/documents/?q=absent").get_data(as_text=True)
    page = client.get("/documents/abc123/")
    text = page.get_data(as_text=True)
    assert "Client files" in text and "Internal · SDI only" in text and "Earlier files" in text
    assert "tmp123" not in text
    urls = {urlsplit(u).path.split("/")[-1]:u.removeprefix("/sameday") for u in Links(page).paths}
    assert client.get(urls["Shelf.pdf"]).data == b"client PDF"
    assert 'sandbox="allow-scripts"' in client.get(urls["Shelf_3D.html"]).get_data(as_text=True)
    assert client.get(urls["Costs.xlsx"]).headers["Content-Disposition"].startswith("attachment")
    assert client.get(urls["Shelf.pdf"].replace("Shelf.pdf","Costs.xlsx")).status_code == 404


def test_local_issue_when_filing_is_unavailable(archive):
    client, share, out, db = archive
    share.rmdir()
    issue = out / ("issue-" + "a"*20 + "-temp")
    (issue/"Client").mkdir(parents=True)
    pdf = issue/"Client"/"Concept_abc123_A.pdf"
    pdf.write_bytes(b"local")
    (issue/"Internal").mkdir()
    (issue/"Internal"/"costs.json").write_text("{}")
    con = db()
    con.execute("INSERT INTO messages VALUES (?,?,?)", ("abc123","out",str(pdf)))
    con.commit()
    con.close()
    page = client.get("/documents/abc123/")
    assert "shared folder is unavailable" in page.get_data(as_text=True)
    assert any("costs.json" in u for u in Links(page).paths)
    assert client.get("/documents/other/").status_code == 404
    (share/"M&S - Shelf (abc123)"/("issue-"+"a"*20)/"Client").mkdir(parents=True)
    filed = next(share.rglob("Client")) / pdf.name
    filed.write_bytes(b"filed")
    matches = [u for u in Links(client.get("/documents/abc123/")).paths if u.endswith(pdf.name)]
    assert len(matches) == 1
    assert client.get(matches[0].removeprefix("/sameday")).data == b"filed"
