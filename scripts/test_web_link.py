#!/usr/bin/env python3
"""The tender <-> packing link from a browser (gateway/web_link.py) and the page a visitor without a token lands on.

  guard      POST /api/tender/link, POST /api/tender/link/demo, GET /demo and the deliverable route answer 401 without
             CIVIL_TOKEN (a browser gets an HTML page, not the app) and create no job folder
  upload     a tender (.md / .docx / .pdf) and a panel list (.xlsx / .csv) in a job folder of their own under the data
             volume: the same tender.packing_link statements as the CLI (S1-S7, 1 covered / 2 partial / 4 for a person,
             6 x 40HQ from Clause 4.8), sha256 of the bytes sent, submit_blocked, the four deliverables
  stale      a second upload in the same session (rev B) names the statements that went stale (S2, S3, S4, S6, S7) and the
             previous job; another session compares with nothing
  refusals   type allow-list, bytes that do not match the extension, empty, too large (file, request, unzipped),
             no Content-Length, not multipart, bad session / container type, missing file, too many files, busy
  paths      a client file name never becomes a path; the job folder is bound per context (office_job.job_root_scope),
             CIVIL_JOB_ROOT is untouched and the sandbox is not widened (a scoped folder outside its roots stays closed)
  demo       one call copies the SYNTHETIC examples/facade-demo files, runs rev A then rev B, leaves the examples as they were
  prune      10 jobs per session, 5 demo sessions, and nothing this module did not name is removed; active,
             queued and draining sessions are kept until their last request (and its tool workers) leave
  hardening  a timed-out run holds its slot until its worker exits (never more than 2 workers), the worker stops at
             the next merge step, row / cell / 20 MB caps on panel lists, English failure text (raw reason in the
             job's log), a session of its own without session_id, no device names, no '.' session folder
  review     an independent reviewer's probes: every app route closed without the token, foreign Origin, ?token=
             on a POST, hostile file names, a lying Content-Length, inputs not downloadable
  people     (first users, 24 Dec 2026) every refusal has a sentence in English and Chinese with the next step; the
             file's own name on the page and in the draft; GB18030 lists; row and piece limits before the run; a scan is
             called a scan; compared with the last run that had a plan; a reload finds the run; no demo company in a
             stranger's draft; panels per stillage reach the link
  landing    / and /workbench without the token: what this is and how to get access, in English, not "gateway down";
             index.html / workbench.html handle 401 and show the :8765 link only on this machine
No model and no network.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
for _key in [k for k in os.environ if k.endswith("_API_KEY")] + ["CIVIL_SANDBOX", "CIVIL_APPROVAL", "CIVIL_JOB_ROOT"]:
    os.environ.pop(_key, None)

sys.path.insert(0, str(ROOT / "scripts"))
from fastapi.testclient import TestClient  # noqa: E402

from gateway import app as gateway  # noqa: E402
from gateway import web_link  # noqa: E402
from packing_assistant import storage  # noqa: E402
# what the page shows of a run has its own test file; it runs with this one (check_project.py names only this file)
from test_link_view import (Changes, FirstLine, OwnBidBook, Packaging, Reading, Statements, Strings, WordFiles)  # noqa: E402,F401

EX = ROOT / "examples" / "facade-demo"
TOKEN = "t6-web-link-token"
BEARER = {"Authorization": "Bearer " + TOKEN}
REMOTE = {"base_url": "http://remote.invalid", "client": ("192.0.2.1", 12345)}
ITT = (EX / "facade_itt_doc.md").read_bytes()
REV_A = (EX / "facade_panels.xlsx").read_bytes()
REV_B = (EX / "facade_panels_rev_b.xlsx").read_bytes()
#: containers the example needs for list A and list B; smoke_trial_pack.py pins the same two
COUNT_A, COUNT_B = 2, 3
DELIVERABLES = {"tender-packing-link.md", "bidbook.en.md", "tender-packing-link.json", "pack-plan.json",
                "logistics-reply.docx", "logistics-reply.zh.docx"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def docx_bytes(text: str) -> bytes:
    """A minimal Word file: one paragraph per line (what word/document.xml needs, nothing more)."""
    from xml.sax.saxutils import escape

    paras = "".join(f"<w:p><w:r><w:t xml:space=\"preserve\">{escape(line)}</w:t></w:r></w:p>" for line in text.splitlines())
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           f"<w:body>{paras}</w:body></w:document>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Override '
                   'PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                   'wordprocessingml.document.main+xml"/></Types>')
        z.writestr("word/document.xml", doc)
    return buf.getvalue()


def pdf_bytes(text: str) -> bytes:
    """A text-layer PDF written by hand (Helvetica, 55 lines a page). Non-Latin-1 punctuation is transliterated."""
    table = {"\u2264": "<=", "\u00d7": "x", "\u2014": "-", "\u2013": "-", "\u2019": "'", "\u2018": "'", "\u201c": '"',
             "\u201d": '"', "\u00e7": "c", "\u2192": "->"}
    lines = ["".join(table.get(ch, ch if ord(ch) < 128 else "?") for ch in line) for line in text.splitlines()]
    pages = [lines[i:i + 55] for i in range(0, len(lines), 55)] or [[]]
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for page in pages:
        ops = ["BT", "/F1 7 Tf", "9 TL", "30 810 Td"]
        for line in page:
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream")
        content_no = len(objects)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {content_no} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        body = obj if isinstance(obj, bytes) else obj.encode("latin-1")
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def csv_bytes(xlsx: bytes) -> bytes:
    import csv
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(xlsx), data_only=True)
    buf = io.StringIO()
    writer = csv.writer(buf)
    for row in wb["materials"].iter_rows(values_only=True):
        writer.writerow(["" if v is None else v for v in row])
    return buf.getvalue().encode("utf-8")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.dict(os.environ))
        for key in ("CIVIL_ALLOW_OPEN_LAN", "CIVIL_JOB_ROOT", "UVICORN_HOST", "CIVIL_LINK_MAX_TENDER_MB",
                    "CIVIL_LINK_MAX_PANEL_MB", "CIVIL_LINK_MAX_PANEL_ROWS"):
            os.environ.pop(key, None)
        self.tmp = Path(tempfile.mkdtemp(prefix="test-web-link-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.environ["PACKING_OUTPUT_DIR"] = str(self.tmp / "output")
        os.environ["CIVIL_TOKEN"] = TOKEN
        # startup maintenance must not back up a real database while the gateway starts in a test
        self.stack.enter_context(patch.object(storage, "storage_mode", return_value="json"))
        self.client = TestClient(gateway.app)
        self.root = self.tmp / "output" / "web-link"

    def upload(self, tender=("facade_itt_doc.md", ITT), panel=("facade_panels.xlsx", REV_A), headers=BEARER, **data):
        files = {}
        if tender is not None:
            files["tender"] = tender
        if panel is not None:
            files["panel_list"] = panel
        return self.client.post("/api/tender/link", headers=headers, files=files, data=data)

    def jobs(self) -> list:
        return sorted(p for p in self.root.glob("*/*") if p.is_dir()) if self.root.is_dir() else []


class GuardTests(Case):
    def test_every_new_route_needs_the_token(self) -> None:
        self.assertEqual(401, self.upload(headers={}).status_code)
        self.assertEqual(401, self.upload(headers={"Authorization": "Bearer wrong"}).status_code)
        self.assertEqual(401, self.client.post("/api/tender/link/demo").status_code)
        self.assertEqual(401, self.client.get("/api/tender/link/file/web/20260926T000000000000Z-abcdef/bidbook.en.md").status_code)
        page = self.client.get("/demo", headers={"Accept": "text/html"})
        self.assertEqual(401, page.status_code)
        self.assertIn("text/html", page.headers["content-type"])
        self.assertIn("Access token required", page.text)
        self.assertNotIn("Run the linked demo", page.text)
        self.assertEqual(401, self.client.get("/demo").status_code)
        self.assertEqual([], self.jobs(), "a refused request created a job folder")
        del os.environ["CIVIL_TOKEN"]
        remote = TestClient(gateway.app, **REMOTE)
        self.assertEqual(403, remote.post("/api/tender/link/demo").status_code)
        self.assertEqual(403, remote.get("/demo").status_code)
        self.assertEqual([], self.jobs())

    def test_demo_page_is_english_and_builds_no_html_from_data(self) -> None:
        page = self.client.get("/demo", headers=BEARER)
        self.assertEqual(200, page.status_code)
        self.assertIn('<html lang="en">', page.text)
        self.assertIn("Run the linked demo", page.text)
        self.assertIn("SYNTHETIC", page.text)
        self.assertNotIn("innerHTML", page.text, "server data (clause text, file names) must go in as text")
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", page.text), "the demo page is English")


class UploadTests(Case):
    def test_upload_links_the_two_files(self) -> None:
        r = self.upload(session_id="judge-1")
        self.assertEqual(200, r.status_code, r.text[:400])
        d = r.json()
        self.assertTrue(d["ok"])
        self.assertEqual([f"S{i}" for i in range(1, 8)], [s["id"] for s in d["statements"]])
        self.assertEqual({"covered": 1, "partial": 2, "gap": 0, "human_required": 4}, d["counts"])
        self.assertEqual("40HQ", d["container"]["type"])
        self.assertEqual("4.8", d["container"]["clause"])
        self.assertEqual({"container_type": "40HQ", "containers_used": COUNT_A}, {k: d["plan"][k] for k in ("container_type", "containers_used")})
        self.assertEqual(5, len(d["clauses"]))
        self.assertEqual(sha(ITT), d["inputs"]["tender"]["sha256"])
        self.assertEqual(sha(REV_A), d["inputs"]["panel_list"]["sha256"])
        self.assertEqual(d["inputs"]["tender"]["sha256"], d["inputs"]["tender"]["uploaded_as"])
        self.assertRegex(d["inputs"]["plan"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(d["submit_blocked"])
        self.assertFalse(d["confirmed_by_person"])
        self.assertIsNone(d["changes_since_previous"])
        self.assertEqual([], d["stale_statements"])
        self.assertEqual(DELIVERABLES, {f["name"] for f in d["files"]})
        for s in d["statements"]:
            if s["status"] == "covered":
                self.assertNotEqual("—", s["figure"], f"{s['id']} covered without a plan figure")
        job = self.root / "judge-1" / d["job_id"]
        self.assertTrue((job / "facade_itt_doc.md").is_file())
        self.assertEqual(DELIVERABLES, {p.name for p in (job / "out").iterdir()})
        for f in d["files"]:
            got = self.client.get(f["url"], headers=BEARER)
            self.assertEqual(200, got.status_code, f["url"])
            stored = (job / "out" / f["name"]).read_bytes()
            self.assertEqual(stored if f["name"].endswith(".docx") else stored.replace(b"\r\n", b"\n"), got.content)
        record = json.loads((job / "out" / "tender-packing-link.json").read_text(encoding="utf-8"))
        self.assertIs(True, record["submit_blocked"])
        self.assertIs(False, record["confirmed_by_person"])
        written = [p for p in self.tmp.rglob("*") if p.is_file()]
        self.assertTrue(all(str(p).startswith(str(job)) for p in written), [str(p) for p in written])
        self.assertNotIn("CIVIL_JOB_ROOT", os.environ)
        # the deliverable route serves only the four names, only for well-formed ids
        for bad in (f"/api/tender/link/file/judge-1/{d['job_id']}/facade_itt_doc.md",
                    f"/api/tender/link/file/judge-1/{d['job_id']}/..%2F..%2Fx.json",
                    "/api/tender/link/file/judge-1/not-a-job/bidbook.en.md"):
            self.assertEqual(404, self.client.get(bad, headers=BEARER).status_code, bad)

    def test_second_upload_names_the_stale_statements(self) -> None:
        first = self.upload(session_id="judge-2").json()
        second = self.upload(panel=("facade_panels_rev_b.xlsx", REV_B), session_id="judge-2").json()
        self.assertTrue(second["ok"], second)
        self.assertEqual(first["job_id"], second["previous_job_id"])
        self.assertEqual(["S2", "S3", "S4", "S6", "S7"], second["stale_statements"])
        self.assertEqual(COUNT_B, second["plan"]["containers_used"])
        self.assertIn("panel list", second["changes_since_previous"]["summary"])
        self.assertEqual(first["inputs"]["tender"]["sha256"], second["inputs"]["tender"]["sha256"])
        self.assertNotEqual(first["inputs"]["panel_list"]["sha256"], second["inputs"]["panel_list"]["sha256"])
        other = self.upload(panel=("facade_panels_rev_b.xlsx", REV_B), session_id="someone-else").json()
        self.assertIsNone(other["previous_job_id"])
        self.assertEqual([], other["stale_statements"])

    def test_word_pdf_and_csv_inputs(self) -> None:
        text = ITT.decode("utf-8")
        docx = self.upload(tender=("itt.docx", docx_bytes(text)), session_id="docx").json()
        self.assertTrue(docx["ok"], docx)
        self.assertEqual(5, len(docx["clauses"]))
        self.assertEqual({"covered": 1, "partial": 2, "gap": 0, "human_required": 4}, docx["counts"])
        pdf = self.upload(tender=("itt.pdf", pdf_bytes(text)), session_id="pdf").json()
        self.assertTrue(pdf["ok"], pdf)
        self.assertEqual(5, len(pdf["clauses"]))
        self.assertEqual(COUNT_A, pdf["plan"]["containers_used"])
        csv = self.upload(panel=("panels.csv", csv_bytes(REV_A)), session_id="csv").json()
        self.assertTrue(csv["ok"], csv)
        self.assertEqual({"container_type": "40HQ", "containers_used": COUNT_A}, {k: csv["plan"][k] for k in ("container_type", "containers_used")})

    def test_a_client_file_name_never_becomes_a_path(self) -> None:
        for name in ("../../escape.md", "..\\..\\escape.md", "/etc/passwd.md", "C:\\Windows\\x.md", ".env.md"):
            d = self.upload(tender=(name, ITT), session_id="names").json()
            self.assertTrue(d["ok"], (name, d))
            saved = d["inputs"]["tender"]["name"]
            self.assertRegex(saved, r"^[A-Za-z0-9][A-Za-z0-9._-]*\.md$", name)
            self.assertTrue((self.root / "names" / d["job_id"] / saved).is_file(), name)
        stray = [p for p in self.tmp.rglob("*escape*") if not str(p).startswith(str(self.root))]
        self.assertEqual([], stray)
        same = self.upload(tender=("list.md", ITT), panel=("list.csv", csv_bytes(REV_A)), session_id="same").json()
        self.assertTrue(same["ok"], same)


class RefusalTests(Case):
    def refused(self, response, status: int, code: str) -> None:
        self.assertEqual(status, response.status_code, response.text[:300])
        self.assertEqual(code, response.json()["error_code"], response.text[:300])

    def test_refusals(self) -> None:
        self.refused(self.upload(tender=("itt.exe", b"MZ...")), 415, "type_not_allowed")
        self.refused(self.upload(tender=("itt.xlsx", REV_A)), 415, "type_not_allowed")
        self.refused(self.upload(panel=("panels.pdf", b"%PDF-1.4")), 415, "type_not_allowed")
        self.refused(self.upload(tender=("itt.docx", ITT)), 415, "type_mismatch")
        self.refused(self.upload(tender=("itt.pdf", ITT)), 415, "type_mismatch")
        self.refused(self.upload(tender=("itt.md", b"abc\x00def")), 415, "type_mismatch")
        self.refused(self.upload(tender=("itt.md", "caf\u00e9".encode("latin-1"))), 415, "type_mismatch")
        self.refused(self.upload(panel=("panels.xlsx", docx_bytes("not a workbook"))), 415, "type_mismatch")
        self.refused(self.upload(tender=("itt.md", b"")), 400, "empty_file")
        self.refused(self.upload(tender=None), 422, "missing_file")
        self.refused(self.upload(session_id="../x"), 400, "bad_session")
        self.refused(self.upload(session_id="demo-12345678"), 400, "bad_session")
        self.refused(self.upload(container_type="40HQ; rm -rf /"), 400, "bad_container_type")
        self.refused(self.client.post("/api/tender/link", headers=BEARER, json={"tender": "x"}), 415, "multipart_required")
        three = self.client.post("/api/tender/link", headers=BEARER, files=[
            ("tender", ("a.md", ITT)), ("panel_list", ("b.xlsx", REV_A)), ("extra", ("c.md", ITT))])
        self.refused(three, 400, "bad_form")
        chunked = self.client.post("/api/tender/link", headers={**BEARER, "Content-Type": "multipart/form-data; boundary=x"},
                                   content=iter([b"--x--\r\n"]))
        self.refused(chunked, 411, "length_required")
        self.assertEqual([], self.jobs(), "a refused upload created a job folder")

    def test_size_limits(self) -> None:
        os.environ["CIVIL_LINK_MAX_TENDER_MB"] = "0.002"     # 2 KB; the ITT is 4 KB
        self.refused(self.upload(), 413, "too_large")
        os.environ["CIVIL_LINK_MAX_TENDER_MB"] = "10"
        os.environ["CIVIL_LINK_MAX_PANEL_MB"] = "0.001"
        self.refused(self.upload(), 413, "too_large")        # the whole request is over the sum as well
        del os.environ["CIVIL_LINK_MAX_PANEL_MB"]
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
            with z.open("xl/worksheets/sheet1.xml", "w") as member:
                chunk = b"\0" * (1024 * 1024)
                for _ in range(101):
                    member.write(chunk)
        self.assertLess(len(bomb.getvalue()), 1024 * 1024)
        self.refused(self.upload(panel=("bomb.xlsx", bomb.getvalue())), 413, "too_large")
        self.assertEqual([], self.jobs())

    def test_busy_server_says_so(self) -> None:
        taken = []
        while web_link._RUNS.acquire(blocking=False):
            taken.append(1)
        try:
            self.refused(self.upload(), 429, "busy")
        finally:
            for _ in taken:
                web_link._RUNS.release()


class ScopeTests(Case):
    def test_job_root_scope_is_per_context_and_does_not_widen_the_sandbox(self) -> None:
        from packing_assistant import office_job, sandbox

        inside = self.tmp / "output" / "web-link" / "s" / "job"
        inside.mkdir(parents=True)
        (inside / "a.md").write_text("x", encoding="utf-8")
        (inside / ".env").write_text("SECRET=1", encoding="utf-8")
        default = office_job.job_root()
        seen = {}
        with office_job.job_root_scope(inside):
            self.assertEqual(inside, office_job.job_root())
            self.assertTrue(office_job.job_root_granted())
            self.assertEqual((inside / "a.md").resolve(), office_job._resolve_job_file(inside / "a.md"))
            with self.assertRaises(PermissionError):
                office_job._resolve_job_file(inside / ".env")                        # secret names stay closed
            with self.assertRaises(PermissionError):
                office_job._resolve_job_file(self.tmp / "output" / "elsewhere.md")   # outside the scoped folder
            worker = threading.Thread(target=lambda: seen.setdefault("plain", office_job.job_root()))
            worker.start()
            worker.join()
            roots = [Path(r).resolve() for r in sandbox.default_profile().allowed_write_roots]
            self.assertNotIn(inside.resolve(), roots, "the scope must not become a sandbox root")
        self.assertEqual(default, office_job.job_root())
        self.assertEqual(default, seen["plain"], "a thread started without copy_context() must not inherit the scope")
        self.assertNotIn("CIVIL_JOB_ROOT", os.environ)
        outside = Path(tempfile.mkdtemp(prefix="test-web-link-outside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / "t.md").write_text("x", encoding="utf-8")
        with office_job.job_root_scope(outside):
            with self.assertRaises(PermissionError) as caught:
                office_job._resolve_job_file(outside / "t.md")
        self.assertIn("outside allowed root", str(caught.exception))


class DemoTests(Case):
    def test_demo_runs_rev_a_then_rev_b_on_copies(self) -> None:
        before = {p.name: sha(p.read_bytes()) for p in EX.iterdir() if p.is_file()}
        r = self.client.post("/api/tender/link/demo", headers=BEARER)
        self.assertEqual(200, r.status_code, r.text[:400])
        d = r.json()
        self.assertTrue(d["synthetic"])
        self.assertTrue(d["session_id"].startswith("demo-"))
        self.assertIsNone(d["rev_a"]["previous_job_id"])
        self.assertEqual(d["rev_a"]["job_id"], d["rev_b"]["previous_job_id"])
        self.assertEqual(COUNT_A, d["rev_a"]["plan"]["containers_used"])
        self.assertEqual(COUNT_B, d["rev_b"]["plan"]["containers_used"])
        self.assertEqual(["S2", "S3", "S4", "S6", "S7"], d["stale_statements"])
        self.assertEqual(sha(REV_B), d["rev_b"]["inputs"]["panel_list"]["sha256"])
        self.assertEqual(before, {p.name: sha(p.read_bytes()) for p in EX.iterdir() if p.is_file()})
        self.assertEqual(2, len(list((self.root / d["session_id"]).iterdir())))


class PruneTests(Case):
    def test_prune_preserves_active_jobs_at_every_retention_limit(self) -> None:
        ready, finish = threading.Barrier(2, timeout=10), threading.Barrier(2, timeout=10)
        errors, made = [], []
        session = self.root / "demo-active"
        for day in range(1, 13):
            (session / f"202608{day:02d}T000000000000Z-abcdef").mkdir(parents=True)

        def work():
            made.append(web_link._new_job(session))
            os.utime(session, (1, 1))
            ready.wait()
            finish.wait()
            self.assertTrue(made[0].is_dir())

        def run():
            try:
                web_link._locked_run(session.name, work)
            except BaseException as exc:
                errors.append(exc)

        with patch.object(web_link, "KEEP_JOBS_PER_SESSION", 1), patch.object(web_link, "KEEP_JOBS_TOTAL", 1):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                ready.wait()
                for i in range(5):
                    newer = self.root / f"demo-new-{i}"
                    (newer / f"2099010{i + 1}T000000000000Z-abcdef").mkdir(parents=True)
                    os.utime(newer, (10 + i, 10 + i))
                web_link._locked_run("other", lambda: None)  # another request's finally prunes
                self.assertEqual(13, len(web_link._jobs(session)))
                self.assertTrue(made[0].exists())
                self.assertTrue(web_link._session_lock(session.name).locked())
            finally:
                finish.wait()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual([], errors)
        self.assertNotIn(session.name, web_link._SESSION_USERS)
        self.assertFalse(session.exists(), "an idle old demo becomes eligible again")

    def test_a_queued_request_keeps_its_previous_jobs_until_it_enters(self) -> None:
        queued = threading.Barrier(2, timeout=10)
        underlying = threading.Lock()
        underlying.acquire()
        session = self.root / "queued"
        for day in range(1, 13):
            (session / f"202608{day:02d}T000000000000Z-abcdef").mkdir(parents=True)
        errors, seen = [], []

        class QueuedLock:
            def acquire(self, **kwargs):
                queued.wait()  # registration has happened; the request has not acquired the session
                return underlying.acquire(**kwargs)

            def release(self):
                underlying.release()

        def run():
            try:
                web_link._locked_run(session.name, lambda: seen.append(len(web_link._jobs(session))))
            except BaseException as exc:
                errors.append(exc)

        with patch.object(web_link, "_session_lock", return_value=QueuedLock()):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                queued.wait()
                web_link._prune(self.root)
                self.assertEqual(12, len(web_link._jobs(session)))
                self.assertEqual(1, web_link._SESSION_USERS.get(session.name))
            finally:
                underlying.release()
                thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual([], errors)
        self.assertEqual([12], seen)
        self.assertEqual(10, len(web_link._jobs(session)))
        self.assertNotIn(session.name, web_link._SESSION_USERS)

    def test_timed_out_tool_keeps_its_real_worker_resources_until_exit(self) -> None:
        from packing_assistant.runtime.tool_engine import ToolEngine

        entered, finish = threading.Barrier(2, timeout=10), threading.Barrier(2, timeout=10)
        released = threading.Event()
        engine = ToolEngine()
        errors = []
        session = "demo-timeout"

        def handler(args):
            entered.wait()
            finish.wait()
            return {"ok": True}

        engine.register("tender.packing_link", handler, expert_id="bid-parse", timeout_s=0.01)
        when_idle = engine.when_idle

        def tracked_idle(run_id, callback):
            def done():
                try:
                    callback()
                finally:
                    released.set()
            when_idle(run_id, done)

        def run():
            try:
                web_link._locked_run(session, lambda: web_link._upload_job(
                    session, (".md", "t.md", ITT), (".xlsx", "p.xlsx", REV_A), "", ""))
            except BaseException as exc:
                errors.append(exc)

        slots = threading.BoundedSemaphore(2)
        with patch.object(web_link, "_RUNS", slots), patch.object(engine, "when_idle", tracked_idle), \
                patch("packing_assistant.runtime.tool_engine.default_engine", return_value=engine):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                entered.wait()
                thread.join(timeout=5)  # response returns while the actual handler is still blocked
                self.assertFalse(thread.is_alive())
                self.assertEqual(1, len(errors))
                self.assertIsInstance(errors[0], web_link.Refusal)
                self.assertEqual("timeout", errors[0].code)
                self.assertEqual(1, sum(len(v) for v in engine._workers.values()))
                self.assertTrue(web_link._session_lock(session).locked())
                self.assertFalse(released.is_set())
                with self.assertRaises(web_link.Refusal) as busy:
                    web_link._locked_run(session, lambda: self.fail("overlapping request entered"))
                self.assertEqual(429, busy.exception.status)
                self.assertTrue(slots.acquire(blocking=False))
                try:
                    self.assertFalse(slots.acquire(blocking=False), "the timed-out worker released its slot early")
                finally:
                    slots.release()
                active = self.root / session
                os.utime(active, (1, 1))
                for i in range(5):
                    newer = self.root / f"demo-after-{i}"
                    newer.mkdir()
                    os.utime(newer, (10 + i, 10 + i))
                web_link._locked_run("other", lambda: None)
                self.assertTrue(active.is_dir(), "prune deleted a timed-out worker's job")
            finally:
                finish.wait()
                thread.join(timeout=10)
                self.assertTrue(released.wait(timeout=10))
        self.assertFalse(web_link._session_lock(session).locked())
        self.assertNotIn(session, web_link._SESSION_USERS)
        self.assertNotIn(session, web_link._DRAINING_SESSIONS)
        self.assertEqual({}, engine._workers)
        self.assertTrue(slots.acquire(blocking=False))
        self.assertTrue(slots.acquire(blocking=False))
        self.assertFalse(slots.acquire(blocking=False))
        slots.release()
        slots.release()

    def test_prune_keeps_the_latest_and_touches_only_its_own_folders(self) -> None:
        session = self.root / "s1"
        names = [f"202609{d:02d}T000000000000Z-abcdef" for d in range(1, 13)]
        for n in names:
            (session / n / "out").mkdir(parents=True)
        (session / "notes").mkdir()
        (self.root / "README.txt").parent.mkdir(parents=True, exist_ok=True)
        (self.root / "README.txt").write_text("keep", encoding="utf-8")
        for i in range(7):
            demo = self.root / f"demo-0000000{i}"
            demo.mkdir()
            os.utime(demo, (1_000_000 + i, 1_000_000 + i))
        web_link._prune(self.root)
        self.assertEqual(names[2:], sorted(p.name for p in session.iterdir() if p.name != "notes"))
        self.assertTrue((session / "notes").is_dir())
        self.assertTrue((self.root / "README.txt").is_file())
        self.assertEqual([f"demo-0000000{i}" for i in range(2, 7)], sorted(p.name for p in self.root.glob("demo-*")))


class HardeningTests(Case):
    """Round-3 review items (2026-09-27). Each failed on main 923ed38 (scratchpad probe.py, 0/9) and passes here."""

    def blocked_engine(self, gate: threading.Event, seen: dict, timeout: float = 0.05):
        """A ToolEngine whose link tool blocks until ``gate`` is set: a run the engine times out but whose worker
        is still alive, as a 60 s timeout on a big panel list is in production."""
        from packing_assistant.runtime import tool_engine

        guard = threading.Lock()

        def handler(args):
            with guard:
                seen["live"] = seen.get("live", 0) + 1
                seen["peak"] = max(seen.get("peak", 0), seen["live"])
            try:
                gate.wait(20)
            finally:
                with guard:
                    seen["live"] -= 1
            return {"ok": False, "error_code": "late"}

        def make():
            engine = tool_engine.ToolEngine()
            engine.register("tender.packing_link", handler, expert_id="bid-parse", timeout_s=timeout)
            return engine

        return patch.object(tool_engine, "default_engine", make)

    def wait_for_slots(self, slots: threading.BoundedSemaphore, n: int) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            got = [slots.acquire(blocking=False) for _ in range(n)]
            for ok in got:
                if ok:
                    slots.release()
            if all(got):
                return
            time.sleep(0.05)
        self.fail(f"the {n} slots did not come back after the workers exited")

    def test_timed_out_runs_never_run_more_workers_than_the_limit(self) -> None:
        """Main released the slot when the request timed out, while the tool's worker kept parsing: 3 rounds of 2
        uploads left 6 workers alive and still admitted a seventh call. Now a slot is held until its worker exits."""
        gate, seen, codes = threading.Event(), {}, []
        slots = threading.BoundedSemaphore(2)

        def upload(sid):
            try:
                web_link._locked_run(sid, lambda: web_link._upload_job(
                    sid, (".md", "t.md", ITT), (".xlsx", "p.xlsx", REV_A), "", ""))
                codes.append("ran")
            except web_link.Refusal as r:
                codes.append(r.code)

        with patch.object(web_link, "_RUNS", slots), self.blocked_engine(gate, seen):
            try:
                for rnd in range(3):
                    threads = [threading.Thread(target=upload, args=(f"round{rnd}-{k}",)) for k in range(2)]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join(10)
                        self.assertFalse(t.is_alive(), "a request waited for its worker instead of answering")
                self.assertLessEqual(seen["peak"], 2, "more tool workers alive than CIVIL_LINK_CONCURRENCY")
                self.assertEqual(2, seen["live"])
                self.assertEqual(["busy"] * 4 + ["timeout"] * 2, sorted(codes))
                with self.assertRaises(web_link.Refusal) as busy:
                    web_link._locked_run("quick", lambda: self.fail("a call was admitted while both slots drain"))
                self.assertEqual(429, busy.exception.status)
            finally:
                gate.set()
            self.wait_for_slots(slots, 2)
        self.assertEqual(0, seen["live"])
        self.assertEqual({}, web_link._SESSION_USERS)
        self.assertEqual(set(), web_link._DRAINING_SESSIONS)

    def test_a_timed_out_link_stops_at_the_next_merge_step(self) -> None:
        """The search for pieces that share a crate asks a question per pair of pieces. Main let a timed-out worker finish
        (it ran 69 s past a 10 s timeout); with the slot now held until the worker exits, it must stop: the merge
        search checks the engine's timeout event (tools/packing.py _can_merge). Here every question takes 50 ms and no
        two panels are alike, so the search would go on for minutes on any computer."""
        import openpyxl
        from packing_assistant.runtime import tool_engine
        from packing_assistant.tools import packing

        self.assertTrue(self.upload(session_id="warm").json()["ok"])     # imports loaded, as on a running server
        # goods that are no flat panels go into the program's plain crates: that is where the search is
        wb = openpyxl.load_workbook(io.BytesIO(REV_A))
        ws = wb["materials"]
        row = [c.value for c in ws[2]]
        row[2], row[4] = 1, row[3]
        for i in range(300):
            ws.append([f"X{i:04d}", "Mullion bundle", *row[2:5], row[5] - i, 400, 300, *row[8:]])
        real, asked = packing._can_merge_uncached, []

        def slow(*args, **kwargs):
            asked.append(1)
            time.sleep(0.05)
            return real(*args, **kwargs)

        big = io.BytesIO()
        wb.save(big)
        engine = tool_engine.default_engine()
        engine.tools["tender.packing_link"].timeout_s = 2.0
        released = threading.Event()
        idle = engine.when_idle
        slots = threading.BoundedSemaphore(2)

        def tracked(run_id, callback):
            def done():
                try:
                    callback()
                finally:
                    released.set()
            idle(run_id, done)

        with patch.object(web_link, "_RUNS", slots), patch.object(engine, "when_idle", tracked), \
                patch.object(packing, "_can_merge_uncached", slow), patch.object(tool_engine, "default_engine", return_value=engine):
            t0 = time.monotonic()
            with self.assertRaises(web_link.Refusal) as caught:
                web_link._locked_run("big", lambda: web_link._upload_job(
                    "big", (".md", "t.md", ITT), (".xlsx", "p.xlsx", big.getvalue()), "", ""))
            answered = time.monotonic() - t0
            self.assertEqual("timeout", caught.exception.code)
            self.assertTrue(released.wait(15), "the timed-out worker kept packing")
            stopped = time.monotonic() - t0
            self.assertTrue(asked, "the run was stopped before the search this test is about")
        self.assertLess(stopped - answered, 10, (answered, stopped))
        self.assertEqual({}, engine._workers)

    def test_panel_list_row_and_cell_caps(self) -> None:
        self.assertEqual(20 * 1024 * 1024, web_link.MAX_UNZIPPED)
        self.assertEqual(5000, web_link.max_panel_rows())
        # the demo workbook has 8 rows (5 on 'materials', 3 on 'README'); the CSV has 5 lines
        os.environ["CIVIL_LINK_MAX_PANEL_ROWS"] = "7"
        r = self.upload(session_id="rows")
        self.assertEqual((413, "too_many_rows"), (r.status_code, r.json()["error_code"]), r.text[:300])
        self.assertIn("more than 7 rows", r.json()["detail"])
        os.environ["CIVIL_LINK_MAX_PANEL_ROWS"] = "4"
        r = self.upload(panel=("p.csv", csv_bytes(REV_A)), session_id="rows")
        self.assertEqual((413, "too_many_rows"), (r.status_code, r.json()["error_code"]))
        self.assertEqual([], self.jobs(), "a refused list created a job folder")
        os.environ["CIVIL_LINK_MAX_PANEL_ROWS"] = "8"
        self.assertTrue(self.upload(session_id="rows").json()["ok"], "a list at the limit is linked")
        os.environ["CIVIL_LINK_MAX_PANEL_ROWS"] = "5"
        self.assertTrue(self.upload(panel=("p.csv", csv_bytes(REV_A)), session_id="rows").json()["ok"])
        del os.environ["CIVIL_LINK_MAX_PANEL_ROWS"]
        before = len(self.jobs())

        def workbook(sheet_xml: bytes) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("xl/workbook.xml", "<workbook/>")
                z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
            return buf.getvalue()

        cell = b'<c t="n"><v>1</v></c>'
        rows = workbook(b"<worksheet><sheetData>" + b"".join(b'<row r="%d">' % i + cell + b"</row>" for i in range(1, 5002))
                        + b"</sheetData></worksheet>")
        prefixed = workbook(b"<x:worksheet><x:sheetData>" + b"<x:row>" * 5001 + b"</x:sheetData></x:worksheet>")
        wide = workbook(b"<worksheet><sheetData><row>" + cell * 100_001 + b"</row></sheetData></worksheet>")
        inflating = io.BytesIO()
        with zipfile.ZipFile(inflating, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
            with z.open("xl/worksheets/sheet1.xml", "w") as member:
                for _ in range(21):
                    member.write(b" " * (1024 * 1024))
        csv = b"id,name,quantity\n" + b"".join(b"X%05d,panel,1\n" % i for i in range(5000))
        for name, data, code in (("rows.xlsx", rows, "too_many_rows"), ("prefixed.xlsx", prefixed, "too_many_rows"),
                                 ("wide.xlsx", wide, "too_many_rows"), ("inflating.xlsx", inflating.getvalue(), "too_large"),
                                 ("rows.csv", csv, "too_many_rows")):
            t0 = time.perf_counter()
            r = self.upload(panel=(name, data), session_id="caps")
            self.assertEqual((413, code), (r.status_code, r.json().get("error_code")), (name, r.text[:300]))
            self.assertLess(time.perf_counter() - t0, 10, f"{name}: refused only after parsing")
        self.assertEqual(before, len(self.jobs()), "a refused list created a job folder")

    def test_tool_failures_are_told_in_english_and_logged_raw(self) -> None:
        cjk = re.compile(r"[\u3000-\u9fff\uff00-\uffef]")
        broken = self.upload(tender=("broken.pdf", b"%PDF-1.4\n not a pdf"), session_id="errors")
        self.assertEqual(422, broken.status_code, broken.text[:300])
        body = broken.json()
        self.assertEqual("invalid_args", body["error_code"])
        self.assertTrue(body["detail"].startswith("the link did not run: the tender broken.pdf could not be read. A file "),
                        body["detail"])
        self.assertIsNone(cjk.search(broken.text), broken.text)
        self.assertNotIn(str(self.tmp), broken.text.replace("\\\\", "\\"))
        [job] = self.jobs()
        log = (job / "run-error.log").read_text(encoding="utf-8")
        self.assertIn("invalid_args", log)
        self.assertRegex(log, cjk, "the raw reason is kept in the job's log")
        self.assertEqual(404, self.client.get(f"/api/tender/link/file/errors/{job.name}/run-error.log",
                                              headers=BEARER).status_code)
        gate, seen = threading.Event(), {}
        slots = threading.BoundedSemaphore(2)
        with patch.object(web_link, "_RUNS", slots), self.blocked_engine(gate, seen):
            try:
                late = self.upload(session_id="errors")
            finally:
                gate.set()
            self.wait_for_slots(slots, 2)
        self.assertEqual((422, "timeout"), (late.status_code, late.json()["error_code"]), late.text[:300])
        self.assertIn("took longer than 0.05 s", late.json()["detail"])
        self.assertIsNone(cjk.search(late.text), late.text)
        odd = web_link._failure_text("weird<code>", {"reason": "\u5931\u8d25 C:\\x"}, None)
        self.assertIsNone(cjk.search(odd), odd)
        self.assertNotIn("<", odd)
        self.assertNotIn("C:", odd)

    def test_uploads_without_a_session_id_do_not_share_one(self) -> None:
        first = self.upload().json()
        second = self.upload(panel=("facade_panels_rev_b.xlsx", REV_B)).json()
        self.assertTrue(first["ok"] and second["ok"], (first, second))
        for d in (first, second):
            self.assertRegex(d["session_id"], r"^web-[0-9a-f]{16}$")
            self.assertIsNone(d["previous_job_id"], "another caller's job was used as 'previous'")
            self.assertEqual([], d["stale_statements"])
        self.assertNotEqual(first["session_id"], second["session_id"])
        self.assertNotIn(first["session_id"], web_link._SESSION_LOCKS, "the lock map grows with every upload")
        self.assertNotIn(second["session_id"], web_link._SESSION_LOCKS)
        again = self.upload(panel=("facade_panels_rev_b.xlsx", REV_B), session_id=first["session_id"]).json()
        self.assertEqual(first["job_id"], again["previous_job_id"], "a returned session_id continues that session")

    def test_no_link_route_computes_without_the_token(self) -> None:
        """The token gate still comes first: without it no route reaches _locked_run, the tool engine or the row
        count, whatever the body (the new session default and the row cap run only after the guard)."""
        from packing_assistant.runtime import tool_engine

        calls = []
        remote = TestClient(gateway.app, **REMOTE)
        big = b"id\n" + b"x\n" * 6000
        with patch.object(web_link, "_locked_run", side_effect=lambda *a, **k: calls.append("run")), \
                patch.object(web_link, "_check_rows", side_effect=lambda *a, **k: calls.append("rows")), \
                patch.object(tool_engine, "default_engine", side_effect=lambda: calls.append("engine")):
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Cookie": "cb_token=wrong"}):
                for method, path, kwargs in (
                        ("POST", "/api/tender/link", {"files": {"tender": ("t.md", ITT), "panel_list": ("p.csv", big)}}),
                        ("POST", "/api/tender/link", {"files": {"tender": ("t.md", ITT), "panel_list": ("p.xlsx", REV_A)},
                                                      "data": {"session_id": "."}}),
                        ("POST", "/api/tender/link/demo", {}),
                        ("GET", "/api/tender/link/file/web-0123456789abcdef/20260927T000000000000Z-abcdef/bidbook.en.md", {}),
                        ("GET", "/demo", {})):
                    status = remote.request(method, path, headers=headers, **kwargs).status_code
                    self.assertEqual(401, status, (method, path, headers))
        self.assertEqual([], calls, "a request without the token reached the link")
        self.assertEqual([], self.jobs())

    def test_windows_device_names_are_not_used_as_file_names(self) -> None:
        for name, saved in (("CON.md", "CON_.md"), ("nul.md", "nul_.md"), ("lpt1.md", "lpt1_.md"), ("aux.x.md", "aux.x_.md"),
                            ("CONSOLE.md", "CONSOLE.md"), ("com10.md", "com10.md")):
            self.assertEqual(saved, web_link._safe_name(name, ".md", "tender"), name)

    def test_a_session_id_never_names_the_output_root_or_a_parent(self) -> None:
        """agent_loop._safe_sid('.') was '.', so read_link_record rglobbed every session's folder and answered a
        question in one session from another session's link record."""
        from packing_assistant.runtime import agent_loop, tool_engine
        from packing_assistant.runtime.session_packing import _path
        from packing_assistant.tender_packing_link import LINK_FILE

        for sid in (".", "..", "...", "a/../..", "..\\..", "C:", "x:y", " ", "CON", "nul", "a.", "-x", "\u6807", "x" * 200):
            got = agent_loop._safe_sid(sid)
            self.assertRegex(got, r"^sid-[0-9a-f]{16}$", sid)
            self.assertEqual(got, agent_loop._safe_sid(sid), "the same id always maps to the same folder")
            self.assertEqual(got, _path(sid).parent.name)
        for sid in ("judge-1", "t-1234abcd", "sess-ab12", "eval-case.1", "default"):
            self.assertEqual(sid, agent_loop._safe_sid(sid))
        self.assertEqual("default", agent_loop._safe_sid(""))
        self.assertNotEqual(agent_loop._safe_sid("."), agent_loop._safe_sid(".."))
        d = self.upload(session_id="rec").json()
        record = self.root / "rec" / d["job_id"] / "out" / LINK_FILE
        out = self.tmp / "agent-out"
        (out / "other" / "job").mkdir(parents=True)
        shutil.copy(record, out / "other" / "job" / LINK_FILE)
        with patch.object(agent_loop, "_OUT", out):
            self.assertTrue(tool_engine._read_link_record({"session_id": "other"})["ok"])
            for sid in (".", "..", "./", "other/.."):
                got = tool_engine._read_link_record({"session_id": sid})
                self.assertEqual("no_link_record", got.get("error_code"), (sid, str(got)[:200]))


def sheet_xlsx(rows_xml: str, *, part: str = "xl/worksheets/sheet1.xml", head: str = "", tail: str = "") -> bytes:
    """A workbook openpyxl opens, with its one sheet at ``part`` (the relationships may name any path)."""
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" '
                   'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   f'<Override PartName="/{part}" '
                   'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" '
                   f'Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                   '<sheet name="materials" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{pkg}"><Relationship Id="rId1" '
                   f'Type="{rel}/worksheet" Target="/{part}"/></Relationships>')
        z.writestr(part, f'<worksheet xmlns="{main}">{head}<sheetData>{rows_xml}</sheetData>{tail}</worksheet>')
    return buf.getvalue()


def sheet_row(r: int, values, first_col: str = "A") -> str:
    cells = "".join(f'<c r="{chr(ord(first_col) + i)}{r}" t="inlineStr"><is><t>{v}</t></is></c>' if isinstance(v, str)
                    else f'<c r="{chr(ord(first_col) + i)}{r}"><v>{v}</v></c>' for i, v in enumerate(values))
    return f'<row r="{r}">{cells}</row>'


PANEL_HEAD = sheet_row(1, ["Mark", "Description", "Qty", "Weight (kg)", "Length (mm)", "Width (mm)", "Height (mm)"])


def panel_rows(n: int, start: int = 2) -> str:
    return "".join(sheet_row(start + k, [f"P{k:05d}", "Unitised panel", 1, 450, 4200, 1500, 250]) for k in range(n))


class ReviewRound3Tests(Case):
    """The independent review of #77 (2026-09-28): each upload below passed the row and cell caps and then cost the
    reader seconds to hours, and with the slot now held until the worker stops, two of them kept the link busy."""

    def test_caps_count_every_part_the_row_numbers_the_columns_and_merges(self) -> None:
        far_cell = '<c r="XFD1" t="inlineStr"><is><t>x</t></is></c>'
        wide_head = PANEL_HEAD.replace("</row>", far_cell + "</row>")
        inputs = {
            # a sheet anywhere the relationships point: 60,000 rows took the reader 17 s, then the pack step
            "rows outside xl/worksheets": sheet_xlsx(PANEL_HEAD + panel_rows(5001), part="xl/sheets/data.xml"),
            # 2 KB: openpyxl pads the gap to row 1,048,576 (10 s, 410 MB)
            "last row numbered 1,048,576": sheet_xlsx(PANEL_HEAD + panel_rows(10) + sheet_row(1048576, ["END"])),
            # one header cell in column XFD: 4,000 rows took 11 s
            "a header cell in column XFD": sheet_xlsx(wide_head + panel_rows(4000)),
            # both: the reader was still running at 90 s and the slot was never released
            "column XFD and row 1,048,576": sheet_xlsx(wide_head + panel_rows(10) + sheet_row(1048576, ["END"])),
            "stated dimension A1:XFD1048576": sheet_xlsx(PANEL_HEAD + panel_rows(10), head='<dimension ref="A1:XFD1048576"/>'),
            # openpyxl makes one object per merged cell when a two-row header makes it read merges: 1 M took 27 s
            "one merge over A40:Z40000": sheet_xlsx(PANEL_HEAD + panel_rows(10), tail='<mergeCells count="1">'
                                                    '<mergeCell ref="A40:Z40000"/></mergeCells>'),
            "5,001 rows numbered without r": sheet_xlsx("<row><c><v>1</v></c></row>" * 5001),
        }
        csv_cr = b"Mark,Qty,Weight (kg)\r" + b"P1,1,450\r" * 5001        # the csv reader ends a line at a bare CR too
        before = len(self.jobs())
        for name, data in [*inputs.items(), ("CR-only csv", csv_cr)]:
            t0 = time.perf_counter()
            ext = ".csv" if name.endswith("csv") else ".xlsx"
            r = self.upload(panel=("p" + ext, data), session_id="caps3")
            self.assertEqual((413, "too_many_rows"), (r.status_code, r.json().get("error_code")), (name, r.text[:300]))
            self.assertLess(time.perf_counter() - t0, 5, f"{name}: refused only after parsing")
        self.assertEqual(before, len(self.jobs()), "a refused list created a job folder")
        # at the limits: 5,000 rows, a grid of 5,000 x 200, a small header merge
        head_200 = PANEL_HEAD.replace("</row>", '<c r="GR1" t="inlineStr"><is><t>x</t></is></c></row>')
        for name, data in (("5,000 rows", sheet_xlsx(PANEL_HEAD + panel_rows(4999))),
                           ("5,000 x 200", sheet_xlsx(head_200 + panel_rows(4999))),
                           ("header merge", sheet_xlsx(PANEL_HEAD + panel_rows(10), tail='<mergeCells count="1">'
                                                       '<mergeCell ref="E1:G1"/></mergeCells>'))):
            web_link._check_rows(data, "xlsx", name)
        # every table in the repository still passes
        tables = [p for top in ("docs", "examples", "test") for pattern in ("*.xlsx", "*.csv")
                  for p in (ROOT / top).glob(f"**/{pattern}")]
        self.assertGreater(len(tables), 20)
        for path in tables:
            kind = "xlsx" if path.suffix == ".xlsx" else "text"
            if kind == "xlsx" and not zipfile.is_zipfile(path):
                continue
            web_link._check_rows(path.read_bytes(), kind, path.name)

    def test_a_timed_out_link_stops_while_reading_a_padded_sheet(self) -> None:
        """Behind the caps as well: the reader checks the engine's timeout event while openpyxl pads rows, so a sheet
        that gets past the upload check (a workbench file, a future reader) cannot hold a slot for hours.

        The clock of the engine is replaced by an event: the time is up when the reader is at row 5,000 of 1,048,576, in the
        rows that openpyxl makes up. With a real time of 2 s the test failed on a machine that reads the whole sheet in less."""
        from packing_assistant.runtime import cancel, tool_engine
        from packing_assistant.tools import table_mapper

        self.assertTrue(self.upload(session_id="warm3").json()["ok"])
        far = sheet_xlsx(PANEL_HEAD.replace("</row>", '<c r="XFD1" t="inlineStr"><is><t>x</t></is></c></row>')
                         + panel_rows(10) + sheet_row(1048576, ["END"]))
        engine = tool_engine.default_engine()
        limit = engine.tools["tender.packing_link"].timeout_s = 86399.0      # only this wait is replaced
        released, in_padded_rows = threading.Event(), threading.Event()
        idle, join, checked, passed = engine.when_idle, threading.Thread.join, table_mapper._checked, []

        def join_until_padded(thread, timeout=None):
            return in_padded_rows.wait(60) if timeout == limit else join(thread, timeout)

        def watched(data):
            def rows():
                for n, row in enumerate(data):
                    if n == 5000:
                        in_padded_rows.set()
                        self.assertTrue(cancel._EVENTS.get()[-1].wait(60), "the engine did not tell the worker that its time is up")
                    passed[:] = [n] if n > 4999 else passed
                    yield row
            return checked(rows())

        def tracked(run_id, callback):
            def done():
                try:
                    callback()
                finally:
                    released.set()
            idle(run_id, done)

        with patch.object(web_link, "_RUNS", threading.BoundedSemaphore(2)), patch.object(engine, "when_idle", tracked), \
                patch.object(tool_engine, "default_engine", return_value=engine), patch.object(table_mapper, "_checked", watched), \
                patch.object(threading.Thread, "join", join_until_padded):
            with self.assertRaises(web_link.Refusal) as caught:
                web_link._locked_run("far", lambda: web_link._upload_job(
                    "far", (".md", "t.md", ITT), (".xlsx", "p.xlsx", far), "", ""))
            self.assertEqual("timeout", caught.exception.code)
            self.assertTrue(in_padded_rows.is_set(), "the list was not read, or its padded rows went by unseen")
            self.assertTrue(released.wait(60), "the timed-out worker never gave its slot back")
        # the reader looks at the event every 1,024 rows: it stopped there, a million rows before the end of the sheet
        self.assertLessEqual(passed[0], 5000 + 1024)

    def test_sessions_of_their_own_leave_no_empty_folders(self) -> None:
        """Every upload without a session_id has a folder of its own; pruning removed its jobs and left the folder,
        so the web-link root grew by one folder per upload (8 uploads, 3 jobs kept: 13 folders, 10 empty)."""
        with patch.object(web_link, "KEEP_JOBS_TOTAL", 2):
            for _ in range(4):
                self.assertTrue(self.upload().json()["ok"])
        folders = [p for p in self.root.iterdir() if p.is_dir()]
        self.assertEqual([], [p.name for p in folders if not any(p.iterdir())], "empty session folders left behind")
        self.assertEqual(2, len(folders))
        self.assertEqual(2, len(self.jobs()))

    def test_every_session_file_uses_one_folder_rule(self) -> None:
        """memory.py and session_handoff.py kept the old rule: session '.' wrote its summary and hand-off into
        demo/out itself, and an id such as 'x y' split one session's files across two folders."""
        from packing_assistant.runtime import agent_loop, memory, session_handoff
        from packing_assistant.runtime.session_packing import _path

        for sid in (".", "..", "x y", "CON", "C:", "default", "web-0123", ""):
            folder = agent_loop._safe_sid(sid)
            self.assertEqual({folder}, {memory.summary_path(sid).parent.name, session_handoff.handoff_path(sid).parent.name,
                                        _path(sid).parent.name}, sid)
            self.assertNotEqual("out", memory.summary_path(sid).parent.name, sid)


SENTENCES = json.loads((ROOT / "gateway" / "pages" / "strings.json").read_text(encoding="utf-8"))


class PeopleTests(Case):
    """What the first three users met (24 December 2026)."""

    def said(self, response, text: str) -> str:
        """The refusal names sentence ``text``, all its blanks are filled in both languages; returns the English one."""
        body = response.json()
        self.assertNotEqual(200, response.status_code, response.text[:300])
        self.assertEqual(text, body["message"]["text"], body)
        out = []
        for lang in ("en", "zh"):
            words = dict(body["message"]["words"])
            words["which"] = SENTENCES[lang]["which"].get(words.get("which"), "")
            out.append(SENTENCES[lang]["errors"][text].format_map(words))
        self.assertNotIn("None", "".join(out))
        return out[0]

    def test_every_refusal_says_what_to_do(self) -> None:
        ole = web_link._OLE + b"\0" * 600
        listed = b"Mark,Qty\nP1,1\n"
        cases = [
            (dict(tender=("list.xlsx", REV_A), panel=("itt.docx", docx_bytes("x"))), "swapped"),
            (dict(tender=("list.csv", listed), panel=("itt.pdf", b"%PDF-1.4")), "swapped"),
            (dict(tender=("itt.xlsx", REV_A)), "tender_type"),                   # two lists: not swapped
            (dict(tender=("itt.doc", ole)), "old_doc"), (dict(panel=("list.xls", ole)), "old_xls"),
            (dict(tender=("itt.docx", ole)), "old_or_locked"), (dict(panel=("list.xlsx", ole)), "old_or_locked"),
            (dict(tender=("itt.docx", b"hello")), "not_office"), (dict(tender=("itt.pdf", ITT)), "not_pdf"),
            (dict(panel=("list.csv", REV_A)), "not_text"), (dict(panel=("list.xlsx", b"PK\x03\x04junk")), "damaged"),
            (dict(tender=("itt.md", b"")), "empty_file"), (dict(tender=None), "missing_file"),
            (dict(tender=("itt.md", "\u62db\u6807\u6587\u4ef6".encode("gb18030"))), "encoding_tender"),
            (dict(panel=("list.csv", "\u041f\u0430\u043d\u0435\u043b\u044c,\u041c\u0430\u0441\u0441\u0430\n".encode("cp1251"))), "encoding_panel"),      # Cyrillic
            (dict(container_type="40FT"), "bad_container_type"), (dict(session_id="../x"), "bad_upload")]
        for given, text in cases:
            with self.subTest(text=text, given=str(given)[:60]):
                said = self.said(self.upload(**given), text)
                self.assertNotRegex(said, r"HTTP|415|NUL|UTF-8 text")
        self.assertIn("Save As", self.said(self.upload(tender=("\u62db\u6807.doc", ole)), "old_doc"))
        self.assertIn("\u62db\u6807.doc", self.said(self.upload(tender=("\u62db\u6807.doc", ole)), "old_doc"))
        self.assertEqual([], self.jobs())
        for key in web_link._TEXT_FOR_CODE.values():
            self.assertIn(key, SENTENCES["en"]["errors"])

    def test_a_scan_and_a_locked_pdf_are_called_that(self) -> None:
        import pypdf

        writer = pypdf.PdfWriter()
        for _ in range(2):
            writer.add_blank_page(595, 842)
        scan, locked = io.BytesIO(), io.BytesIO()
        writer.write(scan)
        secret = pypdf.PdfWriter(clone_from=pypdf.PdfReader(io.BytesIO(pdf_bytes(ITT.decode("utf-8")))))
        secret.encrypt("pw", algorithm="RC4-128")
        secret.write(locked)
        said = self.said(self.upload(tender=("T scan.pdf", scan.getvalue())), "pdf_scan")
        self.assertIn("T scan.pdf has no text in it. It is probably a scan", said)
        self.assertIn("run text recognition (OCR) first", said)
        self.said(self.upload(tender=("locked.pdf", locked.getvalue())), "pdf_password")
        # a stamp on every page is a little text, and still no document: "no clause found" would be a wrong answer
        self.said(self.upload(tender=("stamp.pdf", pdf_bytes("RECEIVED 12 DEC"))), "pdf_scan")
        self.assertTrue(self.upload(tender=("text.pdf", pdf_bytes(ITT.decode("utf-8")))).json()["ok"])

    def test_the_owner_s_file_names_on_the_page_and_in_the_draft(self) -> None:
        import openpyxl

        tender, list_a, list_b = "\u62db\u6807\u6587\u4ef6 (\u7b2c2\u7248)\u3010\u4fee\u8ba2\u3011 final.md", "\u6e05\u5355\u7532 A.xlsx", "\u6e05\u5355\u4e59 A.xlsx"
        first = self.upload(tender=(tender, ITT), panel=(list_a, REV_A), session_id="names").json()
        second = self.upload(tender=(tender, ITT), panel=(list_b, REV_B), session_id="names").json()
        self.assertEqual((tender, list_b), tuple(second["inputs"][k]["original_name"] for k in ("tender", "panel_list")))
        disk = [d["inputs"]["panel_list"]["name"] for d in (first, second)]
        self.assertNotEqual(*disk, "two lists got one name on disk")
        for name in disk:
            self.assertRegex(name, r"^[A-Za-z0-9][A-Za-z0-9._-]*\.xlsx$")
        shown = json.dumps([second[k] for k in ("view", "reply", "statements", "changes_since_previous")], ensure_ascii=False)
        self.assertIn(list_b, shown)
        self.assertIn(list_a, shown)                # the list it is compared with
        for name in disk:
            self.assertNotIn(name, shown)
        texts = {f["name"]: self.client.get(f["url"], headers=BEARER).content for f in second["files"]}
        for name in ("tender-packing-link.md", "bidbook.en.md"):
            self.assertIn(list_b, texts[name].decode("utf-8"), name)
            self.assertNotIn(disk[1], texts[name].decode("utf-8"), name)
        with zipfile.ZipFile(io.BytesIO(texts["logistics-reply.docx"])) as z:
            self.assertIn(list_b, z.read("word/document.xml").decode("utf-8"))
        record = json.loads(texts["tender-packing-link.json"])
        self.assertEqual({"name": disk[1], "original_name": list_b}, {k: record["inputs"]["panel_list"][k] for k in ("name", "original_name")})
        self.assertTrue(openpyxl.load_workbook(self.root / "names" / second["job_id"] / disk[1]))

    def test_names_that_try_to_be_something_else(self) -> None:
        for raw, shown in (("a|b.md", "a b.md"), ("x\u202egnp.md", "x gnp.md"), ("..\\..\\t\n.md", "t .md"), ("<b>.md", "b .md")):
            self.assertEqual(shown, web_link._shown_name(raw, "f"))
        self.assertLessEqual(len(web_link._shown_name("y" * 500 + ".md", "f")), 120)
        names = web_link._Names([("A-1a2b3c.xlsx", "\u6e05\u5355A.xlsx"), ("same.md", "same.md")])
        self.assertEqual("of \u6e05\u5355A.xlsx. See XA-1a2b3c.xlsx, same.md", names.text("of A-1a2b3c.xlsx. See XA-1a2b3c.xlsx, same.md"))

    def test_a_list_from_a_chinese_excel_passes_the_check(self) -> None:
        rows = "\u677f\u5757\u7f16\u53f7,\u5bbd(mm),\u9ad8(mm),\u539a(mm),\u5355\u91cd(kg),\u6570\u91cf\nDY-05-01,1500,3200,180,264,3\n"
        web_link._check_bytes(rows.encode("gb18030"), "text", "panel list")
        web_link._check_bytes(rows.encode("utf-8-sig"), "text", "panel list")
        for western in ("Pi\u00e8ce,Fa\u00e7ade\n", "Panel ID,Area (m\u00b2)\nCW-01,6.30\n", "Mark,Size\nA,1200 \u00d7 2400\n", "Mark,Level\nA,Level 5 \u2013 North\n"):
            web_link._check_bytes(western.encode("cp1252"), "text", "panel list")                 # what an English Excel saves as CSV
        for other in ("\u041f\u0430\u043d\u0435\u043b\u044c,\u041c\u0430\u0441\u0441\u0430\n".encode("cp1251"), "\u677f\u5757".encode("gb18030")[:-1]):
            with self.assertRaises(web_link.Refusal):
                web_link._check_bytes(other, "text", "panel list")

    def test_a_list_too_long_for_one_run_is_refused_before_it(self) -> None:
        os.environ["CIVIL_LINK_MAX_PLAN_ROWS"] = "20"
        long_csv = b"Mark,Qty\n" + b"P,1\n" * 80 + b",,\n" * 9
        for panel, rows in ((("long.csv", long_csv), 81), (("long.xlsx", sheet_xlsx(PANEL_HEAD + panel_rows(80))), 81)):
            r = self.upload(panel=panel)
            self.assertEqual((413, "too_many_rows"), (r.status_code, r.json()["error_code"]))
            said = self.said(r, "too_many_rows")
            self.assertIn(f"has {rows} filled rows; the program plans up to 20", said)
            self.assertIn("Split it by floor or zone", said)
        self.assertEqual([], self.jobs())
        self.assertTrue(self.upload(session_id="ok").json()["ok"], "empty rows and a short list count as before")
        # as many panels as the page allows, under a header and with a total: not "601 rows"
        web_link._check_plan_size(b"Mark,Qty\n" + b"P,1\n" * 20 + b"TOTAL,20\n", "text")
        self.assertIn('"pieces": "1,000"', self.client.get("/demo/page.js", headers=BEARER).text)
        del os.environ["CIVIL_LINK_MAX_PLAN_ROWS"]
        with patch.object(web_link, "max_plan_pieces", return_value=23), \
                patch("packing_assistant.tools.table_mapper.parse_table_file", return_value={"reading": {"pieces": 24}}):
            said = self.said(self.upload(session_id="pieces"), "too_many_pieces")
        self.assertIn("24 pieces", said)
        self.assertFalse((self.root / "pieces").exists() and self.jobs()[1:], "a refused list left a job")

    def test_compared_with_the_last_run_that_had_a_plan(self) -> None:
        good = self.upload(panel=("P_ok.xlsx", REV_A), session_id="slip").json()
        slip = self.upload(panel=("P_noweight.csv", b"Mark,Qty,Length,Width,Height\nP1,2,3000,1500,200\n"), session_id="slip").json()
        self.assertIsNone(slip["plan"])
        self.assertIn("could not be checked", " ".join(slip["view"]["en"]["changes"]["lines"]))
        after = self.upload(panel=("P_dup.xlsx", REV_B), session_id="slip").json()
        self.assertEqual(good["job_id"], after["previous_job_id"])
        self.assertEqual("P_ok.xlsx", after["compared_with"]["panel_list"])
        changes = after["view"]["en"]["changes"]
        self.assertIn("Compared with P_ok.xlsx, ", changes["title"])
        self.assertIn(f"containers {COUNT_A} \u2192 {COUNT_B}", " ".join(changes["lines"]))
        self.assertEqual(["S2", "S3", "S4", "S6", "S7"], after["stale_statements"])
        only_slips = self.upload(panel=("P_noweight.csv", b"Mark,Qty,Length,Width,Height\nP1,2,3000,1500,200\n"), session_id="slips")
        self.assertIsNone(self.upload(session_id="slips").json()["compared_with"], only_slips.text[:200])

    def test_which_earlier_run_the_new_one_is_compared_with(self) -> None:
        def run(tender, panel, name):
            return self.upload(tender=tender, panel=panel, session_id="days").json()["job_id"] if name is None else self.upload(
                tender=tender, panel=panel, session_id="days").json()["compared_with"]

        other = ("other_job.md", ITT.replace(b"20,000 kg", b"18,000 kg"))
        first = run(("tower.md", ITT), ("tower A.xlsx", REV_A), None)
        run(other, ("hall.xlsx", REV_B), None)
        # the changed list of the tower, after another job: compared with the tower, not with the hall
        self.assertEqual(first, run(("tower.md", ITT), ("tower B.xlsx", REV_B), "")["job_id"])
        # the same two files once more: what changed is still what changed since list A
        again = self.upload(tender=("tower.md", ITT), panel=("tower B.xlsx", REV_B), session_id="days").json()
        self.assertEqual((first, ["S2", "S3", "S4", "S6", "S7"]), (again["compared_with"]["job_id"], again["stale_statements"]))
        # neither file is shared: another project, also ten minutes later. The first client's figures stood in the second client's Word file
        fresh = (b"# 4 Packing\n\n4.1 Panels shall be shipped in 40HQ containers.\n", b"Mark,Qty,Length,Width,Thickness,Weight (kg)\nQ1,3,3000,1500,200,400\n")
        self.assertIsNone(run(("quay.md", fresh[0]), ("quay list.csv", fresh[1]), ""))
        # both files revised and saved under the names of the revision
        revised = (fresh[0] + b"\n4.2 Floor by floor.\n", fresh[1] + b"Q2,3,3000,1500,200,400\n")
        self.assertIsNotNone(run(("quay_Addendum 1.md", revised[0]), ("quay list (rev B).csv", revised[1]), ""))
        self.assertIsNone(run(("harbour.md", revised[0] + b"\n4.3 Dry.\n"), ("quay list rev C.csv", revised[1] + b"Q3,3,3000,1500,200,400\n"), ""))

    def test_nothing_compared_is_said_and_why(self) -> None:
        csv = "Mark,Qty,Length,Width,Thickness,Weight (kg)\nP1,{n},3600,1450,180,385\n"

        def run(tender, panel, session):
            return self.upload(tender=tender, panel=panel, session_id=session).json()

        lines = lambda out, lang="en": " ".join(out["view"][lang]["changes"]["lines"])      # noqa: E731
        spec = b"# 5 Packing\n\n5.1 The panels shall be shipped in 40HQ containers.\n\n5.2 Each loaded container shall not exceed 24 tonnes gross.\n\n5.3 Panels shall be dry.\n"
        self.assertIn("There is no earlier run", lines(run(("Particular Spec.md", spec), ("Panels Rev A.csv", csv.format(n=48).encode()), "adds")))
        second = run(("Particular Spec Addendum No. 1.md", spec.replace(b"24 tonnes", b"12 tonnes")), ("Panels Rev B.csv", csv.format(n=50).encode()), "adds")
        self.assertEqual("Panels Rev A.csv", second["compared_with"]["panel_list"])
        # two clients whose files have the same names: the clauses say that it is another job
        other = b"# 3 Transport\n\n3.1 Ship in 20GP containers.\n\n3.2 Deliveries between 22:00 and 06:00 only.\n"
        run(("tender.md", spec), ("list.csv", csv.format(n=48).encode()), "names")
        third = run(("tender.md", other), ("list.csv", csv.format(n=20).encode()), "names")
        self.assertIsNone(third["compared_with"])
        self.assertIn("Both files are new, so this result is not compared with your earlier run (list.csv)", lines(third))
        self.assertIn("两份文件都是新的", lines(third, "zh"))
        self.assertEqual([], third["stale_statements"])
        # one tender, the lists of two floors: the revised floor 12 is compared with floor 12
        run(("t.md", spec), ("L12.csv", csv.format(n=48).encode()), "floors")
        floor = run(("t.md", spec), ("L13.csv", csv.format(n=72).encode()), "floors")
        self.assertIn("If this list replaces L12.csv, the Word file of that run is out of date.", lines(floor))
        self.assertEqual("L12.csv", run(("t.md", spec), ("L12 Rev B.csv", csv.format(n=60).encode()), "floors")["compared_with"]["panel_list"])
        same = run(("t.md", spec), ("L14.csv", csv.format(n=72).encode() + b"\n"), "floors")
        self.assertNotIn("No sentence of the reply is affected", lines(same))

    def test_the_name_of_a_file_without_its_version(self) -> None:
        for one, other, same in (("T1_Cecil_Street_Particular_Spec_Sec7.docx", "T1_Cecil_Street_Particular_Spec_Sec7_Addendum1.docx", True),
                                 ("CS-CW-PS-001_RevA.xlsx", "CS-CW-PS-001 Rev B.xlsx", True), ("ITT v2 final.pdf", "ITT.pdf", True),
                                 ("招标文件-修订版.docx", "招标文件.docx", True), ("清单 第2版.xlsx", "清单.xlsx", True),
                                 ("Particular Spec Addendum No. 1.docx", "Particular Spec.docx", True), ("招标文件（补遗一）.docx", "招标文件.docx", True),
                                 ("清单 修改.csv", "清单.csv", True), ("ITT (1).pdf", "ITT.pdf", True),
                                 ("Lot 5 ITT.docx", "Lot 6 ITT.docx", False), ("Contract 9101 ITT.pdf", "Contract 9202 ITT.pdf", False), ("1号楼清单.xlsx", "2号楼清单.xlsx", False),
                                 ("T1_Cecil_Street_Spec.docx", "T2_Changi_Spec.docx", False), ("塔楼清单.xlsx", "裙楼清单.xlsx", False)):
            self.assertEqual(same, web_link._work_name(one) == web_link._work_name(other), (one, web_link._work_name(one), web_link._work_name(other)))

    def test_two_jobs_with_files_of_the_same_name(self) -> None:
        def run(tender, panel, session, **more):
            return self.upload(tender=tender, panel=panel, session_id=session, **more).json()

        a, b = ITT, ITT.replace(b"20,000 kg", b"18,000 kg")
        # both tenders are called tender.md: the same bytes say more than the same name
        first = run(("tender.md", a), ("a.xlsx", REV_A), "names")
        run(("tender.md", b), ("b.xlsx", REV_B), "names")
        self.assertEqual(first["job_id"], run(("tender.md", a), ("a2.xlsx", REV_B), "names")["compared_with"]["job_id"])
        # the same two files, another container type: the type is what changed, not the other job
        run(("hall.md", b), ("b.xlsx", REV_B), "types")
        tower = run(("tower.md", a), ("a.xlsx", REV_A), "types")
        other = run(("tower.md", a), ("a.xlsx", REV_A), "types", container_type="45HQ")
        self.assertEqual(tower["job_id"], other["compared_with"]["job_id"])
        said = " ".join(other["view"]["en"]["changes"]["lines"])
        self.assertIn("container type 40HQ → 45HQ", said)
        self.assertNotIn("the tender", said.split(";")[0])
        # and run once more, with nothing changed at all: still not the hall
        self.assertEqual(other["job_id"], run(("tower.md", a), ("a.xlsx", REV_A), "types", container_type="45HQ")["compared_with"]["job_id"])
        # a list that only has the name of an old one is another job
        fresh = b"# 4 Packing\n\n4.1 Panels shall be shipped in 40HQ containers.\n"
        run(("hall.md", b), ("panels.xlsx", REV_B), "weeks")
        self.assertIsNone(run(("tower.md", fresh), ("panels.xlsx", REV_A), "weeks")["compared_with"])
        # ... and so is a tender that only has the name of an old one: its clauses are others
        self.assertIsNone(run(("hall.md", fresh + b"\n"), ("levels.csv", b"Mark,Qty,Length,Width,Thickness,Weight (kg)\nQ1,3,3000,1500,200,400\n"), "weeks")["compared_with"])

    def test_a_tender_about_something_else_is_questioned(self) -> None:
        paint = b"# Painting of staircases\n\n1.1 Working hours are 08:00 to 18:00.\n\n1.2 Payment is due within 30 days.\n"
        said = self.upload(tender=("paint.md", paint), session_id="paint", container_type="40HQ").json()["view"]
        self.assertEqual("warn", said["en"]["headline"]["tone"])
        self.assertIn("Is it the right file, or the right chapter?", said["en"]["headline"]["next"])
        self.assertIn("是不是传错了文件", said["zh"]["headline"]["next"])

    def test_only_the_demo_has_the_demo_company(self) -> None:
        own = self.upload(session_id="own").json()
        demo = self.client.post("/api/tender/link/demo", headers=BEARER).json()["rev_a"]
        for run, found in ((own, False), (demo, True)):
            for f in run["files"]:
                data = self.client.get(f["url"], headers=BEARER).content
                if f["name"].endswith(".docx"):
                    data = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml")
                if f["name"] == "bidbook.en.md" or f["name"].endswith(".docx"):
                    self.assertEqual(found, "Harbourline" in data.decode("utf-8"), f["name"])
                    self.assertEqual(not found, bool(re.search(r"\[TO FILL: your company\]|\[\u5f85\u586b\uff1a", data.decode("utf-8"))), f["name"])

    def test_the_word_file_downloads_as_a_word_file(self) -> None:
        run = self.upload(session_id="word").json()
        for f in run["files"]:
            if f["name"].endswith(".docx"):
                got = self.client.get(f["url"], headers=BEARER)
                self.assertIn("wordprocessingml.document", got.headers["content-type"])
                self.assertIn("attachment", got.headers["content-disposition"])
                self.assertTrue(zipfile.is_zipfile(io.BytesIO(got.content)))

    def test_panels_per_stillage_reaches_the_link(self) -> None:
        from packing_assistant import tender_packing_link

        real, seen = tender_packing_link.run_link, []

        def run_link(*args, panels_per_stillage=None, **kwargs):
            seen.append(panels_per_stillage)
            return real(*args, **kwargs)

        with patch.object(tender_packing_link, "run_link", run_link):
            self.assertTrue(self.upload(session_id="st", panels_per_stillage="6").json()["ok"])
            self.assertTrue(self.upload(session_id="st", panels_per_stillage="").json()["ok"])
        self.assertEqual([6, None], seen)
        for bad in ("0", "31", "2.5", "six", "-1", "?"):
            self.said(self.upload(panels_per_stillage=bad), "bad_panels_per_stillage")

    def test_a_reload_finds_the_run_and_a_waiting_job_says_so(self) -> None:
        def status(ref=""):
            return self.client.get("/api/tender/link/status/reload", params={"ref": ref}, headers=BEARER).json()

        self.assertEqual({"running": [], "waiting": [], "finished": None}, {k: status()[k] for k in ("running", "waiting", "finished")})
        gate, real, order = threading.Event(), web_link._upload_job, []

        def slow(*args, **kwargs):
            order.append(args[2][1])
            if len(order) == 1:
                gate.wait(20)
            return real(*args, **kwargs)

        def send(name, ref):
            self.upload(tender=("T ok.md", ITT), panel=(name, REV_A), session_id="reload", run_ref=ref)

        def until(check):
            end = time.monotonic() + 10
            while time.monotonic() < end:
                if check():
                    return
                time.sleep(0.02)
            self.fail(str(status()))

        with patch.object(web_link, "_upload_job", slow), patch.object(web_link, "_RUNS", threading.BoundedSemaphore(2)):
            threads = [threading.Thread(target=send, args=(n, r)) for n, r in (("Q 400.xlsx", "one"), ("small.xlsx", "two"))]
            try:
                threads[0].start()
                until(lambda: status()["running"])
                threads[1].start()
                until(lambda: status()["waiting"])
                now = status("one")
                self.assertEqual([("one", "T ok.md", "Q 400.xlsx")], [(r["ref"], r["tender"], r["panel_list"]) for r in now["running"]])
                self.assertEqual(["two"], [r["ref"] for r in now["waiting"]])
                self.assertIsNone(now["finished"])
            finally:
                gate.set()
                for t in threads:
                    t.join(60)
        done = status("one")
        self.assertEqual(([], [], 200), (done["running"], done["waiting"], done["finished"]["status"]))
        self.assertEqual("Q 400.xlsx", done["finished"]["body"]["inputs"]["panel_list"]["original_name"])
        self.assertIsNone(status("other")["finished"])
        self.assertEqual({}, web_link._ACTIVE)
        self.upload(tender=("bad.pdf", b"%PDF-1.4 x"), session_id="reload", run_ref="three")
        self.assertEqual("unreadable", status("three")["finished"]["body"]["message"]["text"])

    def test_one_script_for_both_languages(self) -> None:
        page = self.client.get("/demo", headers=BEARER).text
        self.assertIn('<script src="/demo/page.js"></script>', page)
        self.assertIn('href="/demo?lang=zh"', page)
        self.assertEqual(page, self.client.get("/demo?lang=zh", headers=BEARER).text)
        self.assertIn('<select id="container_type"', page)
        self.assertEqual(["", *web_link.CONTAINER_TYPES], re.findall(r'<option value="(\w*)"', page))
        script = self.client.get("/demo/page.js", headers=BEARER)
        self.assertIn("javascript", script.headers["content-type"])
        strings = json.loads(script.text.split("\n", 1)[0].removeprefix("window.CB_STRINGS = ").rstrip(";"))
        self.assertEqual(SENTENCES, strings)
        self.assertEqual(401, self.client.get("/demo/page.js").status_code)


class LandingTests(Case):
    def test_visitor_without_token_is_told_what_this_is(self) -> None:
        for path in ("/", "/workbench"):
            page = self.client.get(path)
            self.assertEqual(200, page.status_code)
            self.assertIn("This server is private", page.text)
            self.assertIn("?token=", page.text)
            self.assertNotIn("uvicorn", page.text)
            self.assertNotIn("网关未启动", page.text)
            self.assertIsNone(re.search(r"https?://127\.0\.0\.1:8765", page.text))
        self.assertIn("投标应答", self.client.get("/", headers=BEARER).text)
        self.assertIn("gatewayDown", self.client.get("/workbench", headers=BEARER).text)
        del os.environ["CIVIL_TOKEN"]
        self.assertIn("投标应答", self.client.get("/").text)                       # this machine, no token set
        self.assertIn("This server is private", TestClient(gateway.app, **REMOTE).get("/").text)

    def test_pages_handle_401_and_hide_the_local_workbench_link(self) -> None:
        index = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        workbench = (ROOT / "frontend" / "workbench.html").read_text(encoding="utf-8")
        self.assertIn("this.needToken = res.status === 401", index)
        self.assertIn('v-if="gatewayDown && !needToken"', index)
        self.assertIn('data-cb-need-token="true"', index)
        self.assertIn('data-cb-need-token="true"', workbench)
        self.assertIn("gated.status === 401", workbench)
        self.assertIn('href="/demo"', index)
        for name, page in (("index.html", index), ("workbench.html", workbench)):
            for line in page.splitlines():
                if re.search(r"href=\"http://127\.0\.0\.1:8765", line):
                    self.assertIn("isLocalHost", line, f"{name}: {line.strip()}")


class ReviewProbeTests(Case):
    """An independent reviewer's adversarial probes (2026-09-27), through the public routes only."""

    def test_whole_app_is_closed_without_the_token(self) -> None:
        """Every route the app registers, not only the new ones, from a remote client without the token: each HTTP
        route answers 401 and each WebSocket is refused, except /, /workbench (the landing page, not the app),
        /api/health and the /static mount. A route added later without the guard fails here."""
        from starlette.routing import Mount, WebSocketRoute

        remote = TestClient(gateway.app, **REMOTE)
        public = {"/", "/workbench", "/api/health"}
        opened, http, sockets = [], 0, 0
        for route in gateway.app.routes:
            path = re.sub(r"\{[^}]+\}", "x", getattr(route, "path", "")) or "/"
            if isinstance(route, WebSocketRoute):
                sockets += 1
                try:
                    with remote.websocket_connect(path) as ws:
                        ws.receive_text()
                        opened.append(("WS", path))
                except Exception:  # noqa: BLE001 - the guard closes the handshake; any refusal is fine
                    pass
                continue
            if isinstance(route, Mount):
                self.assertEqual("/static", route.path, "a mount other than /static is not covered here")
                continue
            for method in sorted((getattr(route, "methods", None) or {"GET"}) - {"HEAD"}):
                http += 1
                status = remote.request(method, path).status_code
                if path not in public and status != 401:
                    opened.append((method, path, status))
        self.assertEqual([], opened, "routes reachable without the token")
        self.assertGreater(http, 50)
        self.assertGreaterEqual(sockets, 1)
        for path in ("/", "/workbench"):
            self.assertIn("This server is private", remote.get(path).text)
        self.assertEqual([], self.jobs(), "a refused request created a job folder")

    def test_no_token_foreign_origin_and_query_token_write_nothing(self) -> None:
        remote = TestClient(gateway.app, **REMOTE)
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Cookie": "cb_token=wrong"},
                        {"Origin": "https://evil.example"}):
            r = remote.post("/api/tender/link", headers=headers,
                            files={"tender": ("t.md", ITT), "panel_list": ("p.xlsx", REV_A)})
            self.assertEqual(401, r.status_code, headers)
        on_post = self.client.post("/api/tender/link?token=" + TOKEN,
                                   files={"tender": ("t.md", ITT), "panel_list": ("p.xlsx", REV_A)})
        self.assertEqual(401, on_post.status_code, "?token= is a GET-only link, never a POST credential")
        pre = self.client.options("/api/tender/link", headers={"Origin": "https://evil.example",
                                                               "Access-Control-Request-Method": "POST"})
        self.assertNotIn(pre.headers.get("access-control-allow-origin"), ("*", "https://evil.example"))
        self.assertEqual([], self.jobs())
        self.assertFalse(self.root.exists() and any(self.root.rglob("*")), "a refused request wrote under web-link")

    def test_hostile_file_names_stay_in_the_job_folder(self) -> None:
        # ".md" is a dot-file with no extension: refused by the allow-list, which is fine
        self.assertEqual(415, self.upload(tender=(".md", ITT), session_id="hostile").status_code)
        names = ("CON.md", "nul.md", "..md", "a/../../../b.md", "....//....//x.md", "%2e%2e%2fx.md",
                 "x" * 400 + ".md", "\u6807\u4e66.md", "e\u0301.md", "t.md\n.md")
        for name in names:
            d = self.upload(tender=(name, ITT), session_id="hostile").json()
            self.assertTrue(d["ok"], (name, d))
            saved = d["inputs"]["tender"]["name"]
            self.assertRegex(saved, r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.md$", name)
            self.assertTrue((self.root / "hostile" / d["job_id"] / saved).is_file(), name)
        outside = [p for p in self.tmp.rglob("*") if p.is_file() and self.root not in p.parents]
        self.assertEqual([], outside, "a client file name put a file outside the web-link root")

    def test_declared_length_and_inputs_are_not_downloadable(self) -> None:
        huge = self.client.post("/api/tender/link", content=b"", headers={
            **BEARER, "Content-Type": "multipart/form-data; boundary=x", "Content-Length": "999999999999"})
        self.assertEqual(413, huge.status_code)
        d = self.upload(session_id="inp", project_name="<img src=x onerror=alert(1)>").json()
        self.assertTrue(d["ok"], d)
        tender = d["inputs"]["tender"]["name"]
        self.assertEqual(404, self.client.get(f"/api/tender/link/file/inp/{d['job_id']}/{tender}", headers=BEARER).status_code)
        for bad in (f"/api/tender/link/file/inp/{d['job_id']}/..%2f{tender}",
                    f"/api/tender/link/file/..%2finp/{d['job_id']}/bidbook.en.md"):
            self.assertEqual(404, self.client.get(bad, headers=BEARER).status_code, bad)
        for f in d["files"]:
            got = self.client.get(f["url"], headers=BEARER)
            self.assertEqual(200, got.status_code, f)
            self.assertNotIn("text/html", got.headers["content-type"])
            self.assertEqual("nosniff", got.headers.get("x-content-type-options"))
        self.assertTrue(d["submit_blocked"])
        self.assertFalse(d["confirmed_by_person"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
