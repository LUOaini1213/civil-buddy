"""Tender <-> packing link from a browser: upload the two files, get the statements back.

Until this module the link (packing_assistant/tender_packing_link.py, tool ``tender.packing_link``) ran only from
the CLI, the TUI or an agent turn, and only on files that already sat in the server's CIVIL_JOB_ROOT. A browser had
no way to put a tender and a panel list in front of it.

    POST /api/tender/link           multipart: tender (.md/.docx/.pdf) + panel_list (.xlsx/.csv) [+ session_id,
                                    container_type, panels_per_stillage, project_name, run_ref] -> statements,
                                    sha256s, what went stale, and "view": the result in words, English and Chinese
                                    (no session_id: a new session of its own, returned as session_id)
    GET  /api/tender/link/status/.. what a session's page asks after a reload: still running, waiting, or finished
    POST /api/tender/link/demo      no input: the SYNTHETIC examples/facade-demo files, rev A then rev B
    GET  /api/tender/link/file/...  one of the deliverables of a job (the Word reply in two languages, .md, .json)
    GET  /demo                      the page for both, in English; /demo?lang=zh in Chinese (pages/demo.js does it)

Every route here sits behind the access guard (CIVIL_TOKEN); none is added to the public list. Each request gets
its own job folder under the data volume (``$PACKING_OUTPUT_DIR/web-link/<session>/<job>/``, already a sandbox
root), and the tool reads it through the same guard as every job-file read: office_job._resolve_job_file (inside the
job folder) and sandbox.assert_open (inside the sandbox roots, no secret names). The job folder is bound with
office_job.job_root_scope, a context variable: CIVIL_JOB_ROOT is never touched and no sandbox root is added.
The tool runs through a ToolEngine (contract, policy, timeout, audit) built for the request, so a bad upload cannot
trip the circuit breaker of the engine the agent turns share. Deliverables are written by the engine's
write_deliverable (sandbox write guard). Nothing here calls a model, and nothing here can approve anything: the
record stays submit_blocked, confirmed_by_person false.

A refusal carries "detail" for a program and "message" for a person: the name of a sentence in pages/strings.json (what
happened and the next step, in English and Chinese) and the words to put into it. A file keeps its own name on the page and in the draft; only the copy on disk (and
the hashed .json record) carries a plain one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import unicodedata
import zipfile
from collections import OrderedDict
from contextvars import ContextVar
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

ROOT = Path(__file__).resolve().parents[1]
PAGES = Path(__file__).resolve().parent / "pages"
DEMO_DIR = ROOT / "examples" / "facade-demo"
DEMO_TENDER, DEMO_REV_A, DEMO_REV_B = "facade_itt_doc.md", "facade_panels.xlsx", "facade_panels_rev_b.xlsx"

#: extension -> what the bytes must look like. Nothing else is accepted.
TENDER_TYPES = {".md": "text", ".docx": "docx", ".pdf": "pdf"}
PANEL_TYPES = {".xlsx": "xlsx", ".csv": "text"}
MB = 1024 * 1024
#: an Office file is a zip; its members are what openpyxl / the docx reader inflate. The largest panel list in the
#: repository unpacks to 0.4 MB; 20 MB leaves room for a Word tender with pictures and keeps two parses on a 2 GB box.
MAX_UNZIPPED = 20 * MB
#: rows of a panel list (all sheets, or lines of a CSV), counted in the bytes before openpyxl sees them. The largest
#: list in the repository has 573 rows; openpyxl alone takes ~5 s on 5,000 rows and ~13 s on 10,000 on a laptop.
MAX_PANEL_ROWS = 5000
#: cells of a panel list: 5,000 rows of 20 columns. A few rows of 16,000 columns cost openpyxl as much as many rows.
MAX_PANEL_CELLS = 100_000
#: filled rows of one sheet that one run plans. The cap above protects the reader; this one the person: 400 different
#: rows are planned in about half a minute, many more run into the 60 s limit of the tool. Refused before the run.
#: The engine's own tested limits (tools/packing.py MAX_ROWS, MAX_PIECES) go first where it states them.
MAX_PLAN_ROWS = 400
#: what the page offers as container type (the planner knows no other)
CONTAINER_TYPES = ("20GP", "40GP", "40HQ", "45HQ")
#: panels on one stillage a person may enter
STILLAGE_PANELS = (1, 30)
#: (on one's own computer all runs are one session: the trial's starter raises the first number to the second)
KEEP_JOBS_PER_SESSION = max(1, int(os.getenv("CIVIL_LINK_KEEP_JOBS") or 10))
KEEP_JOBS_TOTAL = 200
KEEP_DEMO_SESSIONS = 5
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
JOB_RE = re.compile(r"^\d{8}T\d{12}Z-[0-9a-f]{6}$")


def _limit_mb(name: str, default: float) -> int:
    try:
        return int(float(os.getenv(name) or default) * MB)
    except ValueError:
        return int(default * MB)


def max_tender_bytes() -> int:
    return _limit_mb("CIVIL_LINK_MAX_TENDER_MB", 10)


def max_panel_bytes() -> int:
    return _limit_mb("CIVIL_LINK_MAX_PANEL_MB", 5)


def max_tender_text_bytes() -> int:
    """Tender TEXT one upload may carry (a .md file's bytes; a .docx / .pdf's text once read): more is refused, 413.
    A run is budgeted for a tender's logistics part, not for megabytes of text inside the tool's 60 s."""
    try:
        return int(float(os.getenv("CIVIL_LINK_MAX_TENDER_TEXT_KB") or 400) * 1024)
    except ValueError:
        return 400 * 1024


def _text_too_large(size: int) -> "Refusal":
    return Refusal(413, "too_large", f"the tender has {size // 1024} kB of text; the link reads at most "
                                     f"{max_tender_text_bytes() // 1024} kB per upload. Upload the part of the tender with "
                                     "the delivery, packing and transport clauses on its own",
                   "text_too_large", kb=size // 1024, limit=max_tender_text_bytes() // 1024)


def max_panel_rows() -> int:
    try:
        return max(1, int(os.getenv("CIVIL_LINK_MAX_PANEL_ROWS") or MAX_PANEL_ROWS))
    except ValueError:
        return MAX_PANEL_ROWS


def max_plan_rows() -> int:
    from packing_assistant.tools import packing

    default = int(getattr(packing, "MAX_ROWS", MAX_PLAN_ROWS))
    try:
        return max(1, int(os.getenv("CIVIL_LINK_MAX_PLAN_ROWS") or default))
    except ValueError:
        return default


def max_plan_pieces() -> Optional[int]:
    """Pieces one run plans, as the engine states it; None while it states no limit."""
    from packing_assistant.tools import packing

    limit = getattr(packing, "MAX_PIECES", None)
    return int(limit) if limit else None


def max_request_bytes() -> int:
    return max_tender_bytes() + max_panel_bytes() + 64 * 1024     # the rest of the form and the multipart framing


#: runs at once on this server; a third caller gets 429 instead of queueing behind a 60 s tool timeout
_RUNS = threading.BoundedSemaphore(int(os.getenv("CIVIL_LINK_CONCURRENCY") or 2))
#: seconds a busy (429) caller is told to wait before retrying
RETRY_AFTER_S = "5"
_SESSION_LOCKS: Dict[str, threading.Lock] = {}
# Includes requests waiting for the same session lock: its prior record must
# survive until that request can compare against it. Registration, job creation
# and retention decisions share this lock, so pruning cannot race a new owner.
_SESSION_USERS: Dict[str, int] = {}
_DRAINING_SESSIONS: set[str] = set()
_LOCKS_GUARD = threading.RLock()
# Tools can return a timeout while their worker is still alive. A request keeps
# every engine/run pair until when_idle confirms that its workers have exited.
_RUN_WORKERS: ContextVar[Optional[List[Tuple[Any, str]]]] = ContextVar("web_link_workers", default=None)

router = APIRouter()


def _strings() -> Dict[str, Any]:
    """Every word of the page and of a refusal, in both languages."""
    return json.loads((PAGES / "strings.json").read_text(encoding="utf-8"))


#: what a person reads for a refusal that names no text of its own, by error code
_TEXT_FOR_CODE = {"missing_file": "missing_file", "busy": "busy", "timeout": "timeout", "circuit_open": "paused",
                  "cancelled": "cancelled", "bad_container_type": "bad_container_type", "too_many_rows": "sheet_too_big",
                  "invalid_args": "unreadable_any", "write_failed": "write_failed",
                  **dict.fromkeys(("bad_idempotency_key", "length_required", "multipart_required", "bad_form", "bad_session",
                                   "idempotency_key_reused"), "bad_upload")}


class Refusal(Exception):
    """``detail`` is for a program (stable English); ``text`` names the sentence of strings.json a person reads."""

    def __init__(self, status: int, code: str, detail: str, text: str = "", **words: Any) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail
        self.text, self.words = text or _TEXT_FOR_CODE.get(code, "failed"), words

    def body(self) -> Dict[str, Any]:
        # the page holds the sentences in both languages (strings.json, "errors") and fills these words in
        return {"ok": False, "error_code": self.code, "detail": self.detail,
                "message": {"text": self.text, "words": {"seconds": 60, **self.words}}}

    def response(self) -> JSONResponse:
        headers = {"Retry-After": RETRY_AFTER_S} if self.status == 429 else None  # busy: when to come back
        return JSONResponse(self.body(), status_code=self.status, headers=headers)


def output_root() -> Path:
    """The data volume: $PACKING_OUTPUT_DIR (/app/output in the image), else <repo>/output. Both are sandbox roots."""
    raw = (os.getenv("PACKING_OUTPUT_DIR") or "").strip()
    base = Path(raw).expanduser() if raw else ROOT / "output"
    return (base if base.is_absolute() else ROOT / base).resolve()


def link_root() -> Path:
    return output_root() / "web-link"


def _session_lock(session: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _SESSION_LOCKS.setdefault(session, threading.Lock())


#: names Windows opens as a device whatever the extension (CON.md is the console, not a file)
_DEVICE_STEM = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?$", re.I)


def _safe_name(filename: str, ext: str, fallback: str) -> str:
    """The client's file name, reduced to [A-Za-z0-9._-], with the extension we checked. Never a path, never a
    Windows device name."""
    stem = Path(str(filename or "").replace("\\", "/")).name
    stem = stem[: -len(ext)] if stem.lower().endswith(ext) else Path(stem).stem
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:80]
    if _DEVICE_STEM.match(stem):
        stem += "_"
    return (stem or fallback) + ext


#: characters that would break a table row, a quotation or a line of the draft
_NAME_BREAKS = str.maketrans({c: " " for c in '|`"<>{}\\/'})


def _shown_name(filename: str, fallback: str) -> str:
    """The client's file name as its owner knows it, for the page and the draft. Never used as a path. Control and
    invisible characters (a right-to-left mark, a line break) go; a very long name is cut in the middle."""
    name = Path(str(filename or "").replace("\\", "/")).name.translate(_NAME_BREAKS)
    name = unicodedata.normalize("NFC", "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in name))
    name = re.sub(r" +", " ", name).strip()
    if len(name) > 120:
        name = name[:80].rstrip() + "..." + name[-30:].lstrip()
    return name or fallback


def _disk_name(filename: str, ext: str, fallback: str) -> str:
    """The name of the copy on disk. A client name that had to be changed gets a short mark of the original, so
    "清单A.xlsx" and "清单乙A.xlsx" stay two files, and the plain name can be told from any word of the tender."""
    safe, shown = _safe_name(filename, ext, fallback), _shown_name(filename, fallback + ext)
    if safe == shown and len(safe) <= 45:       # a deep project folder has little room left for a path
        return safe
    return f"{safe[: -len(ext)][:40].rstrip('._-') or fallback}-{hashlib.sha256(shown.encode('utf-8')).hexdigest()[:6]}{ext}"


class _Names:
    """Puts the owner's file names back into text the tool wrote with the names on disk."""

    def __init__(self, pairs: Sequence[Tuple[str, str]]) -> None:
        self._shown = {disk: shown for disk, shown in pairs if disk and shown and disk != shown}
        words = "|".join(re.escape(d) for d in sorted(self._shown, key=len, reverse=True))
        self._find = re.compile(rf"(?<![A-Za-z0-9._-])(?:{words})(?![A-Za-z0-9_-]|\.[A-Za-z0-9])") if words else None

    def text(self, value: str) -> str:
        return self._find.sub(lambda m: self._shown[m.group(0)], value) if self._find else value

    def all(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.all(v) for v in value]
        if isinstance(value, dict):
            return {k: self.all(v) for k, v in value.items()}
        return value


#: how the message names the program and the format a person saves in, by kind
_OFFICE = {"docx": {"app": "Word", "kind": ".docx"}, "xlsx": {"app": "Excel", "kind": ".xlsx"}}
#: the first bytes of an old .doc / .xls, and of an Office file with a password
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _chinese_windows_text(data: bytes) -> bool:
    """A list saved by a Chinese Excel as plain "CSV" is GBK / GB18030. Nearly any bytes decode as GB18030, a French
    or German Latin-1 file too, into rare characters: most of the letters must be everyday Chinese (GB 2312)."""
    try:
        letters = [c for c in data.decode("gb18030") if ord(c) > 127]
    except UnicodeDecodeError:
        return False
    common = 0
    for c in letters:
        try:
            c.encode("gb2312")
            common += 1
        except UnicodeEncodeError:
            pass
    return bool(letters) and common >= 0.7 * len(letters)


def _check_bytes(data: bytes, kind: str, label: str, shown: str = "") -> None:
    """The bytes must be what the extension says. A renamed file is refused before any parser sees it."""
    which = "panel_list" if label == "panel list" else "tender"
    words: Dict[str, Any] = {"file": shown or label, "which": which, **_OFFICE.get(kind, {})}
    if not data:
        raise Refusal(400, "empty_file", f"the {label} is empty", "empty_file", **words)
    if kind == "pdf":
        if not data.startswith(b"%PDF-"):
            raise Refusal(415, "type_mismatch", f"the {label} is named .pdf but is not a PDF", "not_pdf", **words)
        return
    if kind == "text":
        if b"\x00" in data:
            raise Refusal(415, "type_mismatch", f"the {label} is not a text file (it contains NUL bytes)", "not_text", **words)
        if data.startswith((b"PK\x03\x04", _OLE)):
            raise Refusal(415, "type_mismatch", f"the {label} is not a text file", "not_text", **words)
        try:
            data.decode("utf-8-sig")
        except UnicodeDecodeError:
            # the reader (tools/table_mapper.py) decodes a GB18030 list, and one in Windows-1252 ("Area (m²)" from an English
            # Excel), and says so in its reading
            from packing_assistant.tools.table_mapper import western_windows_text

            if which == "panel_list" and (_chinese_windows_text(data) or western_windows_text(data)):
                return
            raise Refusal(415, "type_mismatch", f"the {label} is not UTF-8 text; save it as UTF-8 and try again",
                          "encoding_panel" if which == "panel_list" else "encoding_tender", **words) from None
        return
    member = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml"}[kind]
    if not data.startswith(b"PK\x03\x04"):
        raise Refusal(415, "type_mismatch", f"the {label} is named .{kind} but is not an Office file",
                      "old_or_locked" if data.startswith(_OLE) else "not_office", **words)
    try:
        with zipfile.ZipFile(BytesIO(data)) as z:
            infos = z.infolist()
            names = {i.filename for i in infos}
            unzipped = sum(i.file_size for i in infos)
    except zipfile.BadZipFile:
        raise Refusal(415, "type_mismatch", f"the {label} is a damaged Office file", "damaged", **words) from None
    if member not in names:
        raise Refusal(415, "type_mismatch", f"the {label} is named .{kind} but has no {member}", "not_office", **words)
    if unzipped > MAX_UNZIPPED:
        raise Refusal(413, "too_large", f"the {label} unpacks to more than {MAX_UNZIPPED // MB} MB",
                      "unpacks_too_large", **words, mb=MAX_UNZIPPED // MB)


#: the sheet elements that decide what openpyxl builds: a row (its number), a cell (its column), the sheet's stated
#: size, and a merged range (openpyxl makes one object per merged cell). Any namespace prefix.
_XML_EVENT = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?(row|c|dimension|mergeCell)(?=[\s>/])([^>]*)>")
_XML_R = re.compile(rb"""(?:^|\s)r\s*=\s*["']\s*([A-Za-z]{0,3})\s*(\d+)""")
_XML_REF = re.compile(rb"""(?:^|\s)ref\s*=\s*["']([^"']*)["']""")
_XML_CORNER = re.compile(rb"\$?([A-Za-z]{0,3})\$?(\d*)")
#: rows x columns of the grid openpyxl reads, gaps included: it pads every row to the widest column and every gap
#: between two row numbers with empty rows. 5,000 rows of 200 columns; a far cell costs as much as a full sheet.
MAX_PANEL_GRID = 1_000_000


def _column(letters: bytes) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ch - 64
    return n


def _check_rows(data: bytes, kind: str, label: str) -> None:
    """A panel list with more rows (or cells) than one linked run can use is refused before any parser opens it.
    A CSV's lines are counted in the bytes (CR, LF and CRLF all end a line for the csv reader). In a workbook every
    part is scanned (a stream, at most MAX_UNZIPPED), not only xl/worksheets/: the workbook's relationships may put a
    sheet anywhere. Counted: row and cell elements, the highest row number and column (a 2 KB sheet with one cell in
    XFD1048576 makes openpyxl walk a million padded rows), the stated dimension and the merged area."""
    rows_cap = max_panel_rows()
    too_many = Refusal(413, "too_many_rows", f"the {label} has more than {rows_cap:,} rows; split it and link each part")
    if kind == "text":
        lines = len(re.findall(rb"\r\n|\r|\n", data))
        if lines + (0 if data.endswith((b"\n", b"\r")) else 1) > rows_cap:
            raise too_many
        return
    cells_cap = max(MAX_PANEL_CELLS, rows_cap * 20)
    grid_cap = max(MAX_PANEL_GRID, cells_cap)

    def too(what: str) -> Refusal:
        return Refusal(413, "too_many_rows", f"the {label} {what}; delete what lies outside the table, or split it "
                                             "and link each part")

    rows = cells = merged = 0
    with zipfile.ZipFile(BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            row_no = top_row = top_col = in_row = 0
            tail = b""
            with z.open(info) as member:
                while True:
                    chunk = member.read(1 << 20)
                    window = tail + chunk
                    # a tag split across two reads: everything from the last '<' waits for the next read
                    cut = window.rfind(b"<") if chunk else len(window)
                    cut = len(window) if cut <= 0 else cut
                    for m in _XML_EVENT.finditer(window, 0, cut):
                        tag, attrs = m.group(1), m.group(2)
                        if tag == b"row":
                            rows += 1
                            numbers = [int(n) for _, n in _XML_R.findall(attrs)]
                            row_no = max(numbers) if numbers else row_no + 1
                            top_row, in_row = max(top_row, row_no), 0
                        elif tag == b"c":
                            cells += 1
                            in_row += 1
                            refs = _XML_R.findall(attrs)
                            top_col = max([top_col, in_row] + [_column(c) for c, _ in refs if c])
                            top_row = max([top_row] + [int(n) for _, n in refs])
                        else:
                            ref = _XML_REF.search(attrs)
                            corners = [_XML_CORNER.fullmatch(p.strip()) for p in (ref.group(1) if ref else b"").split(b":")]
                            spots = [(_column(c.group(1)), int(c.group(2) or 0)) for c in corners if c]
                            if tag == b"dimension":
                                top_col = max([top_col] + [c for c, _ in spots])
                                top_row = max([top_row] + [r for _, r in spots])
                            elif len(spots) == 2:
                                (c1, r1), (c2, r2) = spots
                                merged += (abs(c2 - c1) + 1) * (abs(r2 - r1) + 1)
                    tail = window[cut:]
                    if rows > rows_cap or top_row > rows_cap:
                        raise too_many
                    if cells > cells_cap:
                        raise too(f"has more than {cells_cap:,} cells")
                    if top_row * top_col > grid_cap:
                        raise too(f"reaches row {top_row:,} and column {top_col:,}, more than {grid_cap:,} cells "
                                  "to read")
                    if merged > cells_cap:
                        raise too(f"merges more than {cells_cap:,} cells")
                    if not chunk:
                        break


_ROW_START = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?row(?=[\s>])")
_CELL_VALUE = re.compile(rb"<(?:[A-Za-z_][\w.-]*:)?(?:v|t)(?:\s[^>]*)?>[^<]")


def _filled_rows(data: bytes, kind: str) -> int:
    """Rows with something in them, in the fullest sheet: what one run would have to plan (header and total rows
    included). Runs after _check_rows, so the parts are known to be small."""
    if kind == "text":
        return sum(1 for line in re.split(rb"\r\n|\r|\n", data) if line.strip(b" \t,;\""))
    most = 0
    with zipfile.ZipFile(BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir() or not info.filename.lower().endswith(".xml"):
                continue
            rows = _ROW_START.split(z.read(info))[1:]
            most = max(most, sum(1 for row in rows if _CELL_VALUE.search(row)))
    return most


#: Filled rows of a sheet that are no panels: title lines, the header, sums. 600 panels under a header are 600 panels.
HEAD_AND_TOTALS = 40


def _check_plan_size(data: bytes, kind: str) -> None:
    """More rows than one run can plan are refused at once, not after a minute of waiting."""
    rows, limit = _filled_rows(data, kind), max_plan_rows()
    if rows > limit + HEAD_AND_TOTALS:
        raise Refusal(413, "too_many_rows", f"the panel list has {rows:,} filled rows, more than the {limit:,} rows one run "
                                            "plans; split it by floor or zone and link each part",
                      "too_many_rows", rows=f"{rows:,}", limit=f"{limit:,}")


def _suffix(name: str) -> str:
    return Path(name.replace("\\", "/")).suffix.lower()


async def _read_upload(form: Any, field: str, types: Dict[str, str], limit: int, label: str) -> Tuple[str, str, bytes]:
    upload = form.get(field)
    if not isinstance(upload, UploadFile) or not (upload.filename or upload.size):
        raise Refusal(422, "missing_file", f"send the {label} as the multipart file field '{field}'", which=field)
    name = str(upload.filename or "")
    ext, shown = _suffix(name), _shown_name(name, label)
    if ext not in types:
        other = form.get("panel_list" if field == "tender" else "tender")
        other_ext = _suffix(str(getattr(other, "filename", "") or ""))
        mine, theirs = ((".xlsx", ".xls", ".csv"), (".docx", ".doc", ".pdf", ".md"))[:: 1 if field == "tender" else -1]
        text = ("swapped" if ext in mine and other_ext in theirs else
                "old_doc" if ext == ".doc" else "old_xls" if ext == ".xls" else
                "tender_type" if field == "tender" else "panel_type")
        raise Refusal(415, "type_not_allowed", f"the {label} must be one of {', '.join(sorted(types))}, not '{ext or name}'",
                      text, file=shown)
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise Refusal(413, "too_large", f"the {label} is larger than {limit // MB} MB", "file_too_large", which=field, file=shown,
                      mb=f"{limit / MB:g}")
    _check_bytes(data, types[ext], label, shown)
    if types is PANEL_TYPES:
        _check_rows(data, types[ext], label)
        _check_plan_size(data, types[ext])
    return ext, name, data


def _new_job(session_dir: Path) -> Path:
    with _LOCKS_GUARD:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")     # to the microsecond: ids sort in run order
        job = session_dir / f"{stamp}-{secrets.token_hex(3)}"
        job.mkdir(parents=True, exist_ok=False)
        return job


def _jobs(session_dir: Path) -> List[Path]:
    """Job folders of one session, oldest first (the id starts with a UTC timestamp to the microsecond)."""
    if not session_dir.is_dir():
        return []
    return sorted(p for p in session_dir.iterdir() if p.is_dir() and JOB_RE.match(p.name))


def _load_record(path: Path) -> Dict[str, Any]:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


#: what a file name says about the version and not about the work: "Spec_Sec7_Addendum1.docx" is "Spec_Sec7.docx" revised. Only the number of
#: the version goes with it: "Lot 5" and "Lot 6", "1号楼" and "2号楼" are two jobs
_VERSION_WORDS = re.compile(r"(?i)(?<![a-z])(?:rev(?:ision|ised)?|ver(?:sion)?|v|add(?:endum|enda)?|amend(?:ment|ed)?|issue)\s*(?:no\s*)?(?:\d+(?:\s\d+)*|[a-z])?(?![a-z0-9])|"
                            r"(?<![a-z])(?:final|draft|copy|new|old|updated?)(?![a-z])|"
                            r"副本|修订版?|修改版?|更新版?|最终版?|终稿|初稿|新版|旧版|第?[一二三四五六七八九十\d]+(?:版|稿)|(?:补遗|答疑|澄清)\s*(?:第?[一二三四五六七八九十\d]+号?)?")


def _work_name(name: Any) -> str:
    """The name of a file without its version: "Particular Spec Sec 7 (Addendum No. 1).docx" and "Particular Spec Sec 7.docx" are one, and so is
    the second download "Particular Spec Sec 7 (1).docx"."""
    stem = re.sub(r"\s*\(\d{1,2}\)\s*$", "", Path(str(name or "")).stem)
    stem = re.sub(r"[_\-.()（）\[\]\s]+", " ", stem)
    return re.sub(r"[\W_]+", "", _VERSION_WORDS.sub(" ", stem)).lower()


def _alike(one: Any, other: Any) -> bool:
    return bool(one) and (str(one) == str(other) or bool(_work_name(one)) and _work_name(one) == _work_name(other))


def _previous_record(session_dir: Path, current: Path, files: Optional[Dict[str, Tuple[Path, str]]] = None,
                     container_type: str = "", panels_per_stillage: Optional[int] = None) -> Optional[Path]:
    """The record of the latest earlier job in the same session that had a plan in which everything fits: what the new
    statements are compared with. A slip in between (a list without weights, a plan that stopped half way) gives no
    count, so comparing with it says "nothing -> 8" and marks every sentence.

    ``files``: the tender and the panel list of the new run, each with the name its owner gave it; ``container_type`` and
    ``panels_per_stillage``: what a person chose for it. On one's own computer a session goes on for weeks and holds
    several jobs. A run that shares neither the tender nor the list, by its bytes or by its name, is another job, also when it is ten
    minutes old: compared with it, the second client's Word file held the first client's file name and figures. (Two jobs can both
    have a "tender.docx": the link itself looks at the clauses, tender_packing_link._another_project.) Of the runs with the same
    tender the one with the same list comes first: the revised list of floor 12 is compared with floor 12, not with floor 13."""
    from packing_assistant.tender_packing_link import LINK_FILE

    def chosen_otherwise(record: Dict[str, Any]) -> bool:
        """Another container type or number of panels than that run had: then the choice is what changed."""
        box = record.get("container") or {}
        return (bool(container_type) and container_type != box.get("type")
                or bool(panels_per_stillage) != bool((record.get("stillage_request") or {}).get("panels_per_stillage"))
                or bool(panels_per_stillage) and panels_per_stillage != (record.get("stillage_request") or {}).get("panels_per_stillage")
                or not container_type and box.get("source") == "request")

    earlier = []
    for job in reversed(_jobs(session_dir)):
        path = job / "out" / LINK_FILE
        if job != current and path.is_file():
            record = _load_record(path)
            if (record.get("plan") or {}).get("can_fit") is True:
                earlier.append((path, record))
    if not files:
        return earlier[0][0] if earlier else None
    digests = {role: hashlib.sha256(path.read_bytes()).hexdigest() for role, (path, _name) in files.items()}

    def shares(record: Dict[str, Any], role: str, by_name: bool = False) -> bool:
        old = (record.get("inputs") or {}).get(role) or {}
        if not by_name:
            return old.get("sha256") == digests[role]
        return _alike(files[role][1], old.get("original_name") or old.get("name"))

    # the same two files with the same choices once more (to read the result again, or in the other language): what
    # changed is what changed since the run before them - if there is one of the same work
    same = [p for p, r in earlier if shares(r, "tender") and shares(r, "panel_list")]
    others = [(p, r) for p, r in earlier if p not in same]
    if same and earlier[0][0] == same[0] and not chosen_otherwise(earlier[0][1]):
        work = next((p for p, r in others if shares(r, "tender") or shares(r, "tender", True)), None)
        return work or same[0]
    # the bytes of either file say most, then the names
    for fits in (lambda r: shares(r, "tender") and shares(r, "panel_list"), lambda r: shares(r, "tender") and shares(r, "panel_list", True),
                 lambda r: shares(r, "tender"), lambda r: shares(r, "panel_list"),
                 lambda r: shares(r, "tender", True) and shares(r, "panel_list", True), lambda r: shares(r, "tender", True)):
        found = next((p for p, r in earlier if fits(r)), None)
        if found:
            return found
    return None


def _latest_with_plan(session_dir: Path, current: Path) -> Dict[str, Any]:
    """The record of the newest earlier job that has a plan: what a result that is compared with nothing is not compared with."""
    for job in reversed(_jobs(session_dir)):
        record = _load_record(job / "out" / "tender-packing-link.json") if job != current else {}
        if (record.get("plan") or {}).get("can_fit") is True:
            return record
    return {}


def _prune(root: Path) -> None:
    """Bounded disk: 10 jobs per session, 200 jobs in all, the 5 latest demo sessions. Only folders this module
    named (session and job patterns) inside the web-link root are ever removed. Active and queued sessions are
    retained in full; the limits are reapplied when the last request leaves."""
    with _LOCKS_GUARD:
        _prune_idle(root)


def _prune_idle(root: Path) -> None:
    """Caller holds _LOCKS_GUARD through the checks and deletion, excluding registration and job creation."""
    if not root.is_dir():
        return
    protected = set(_SESSION_USERS)
    sessions = [p for p in root.iterdir() if p.is_dir() and SESSION_RE.match(p.name)]
    demos = sorted((p for p in sessions if p.name.startswith("demo-")), key=lambda p: p.stat().st_mtime)
    for old in demos[:-KEEP_DEMO_SESSIONS]:
        if old.name not in protected:
            shutil.rmtree(old, ignore_errors=True)
    everything: List[Path] = []
    for session in sessions:
        jobs = _jobs(session)
        if session.name in protected:
            everything += jobs
            continue
        for old in jobs[:-KEEP_JOBS_PER_SESSION]:
            shutil.rmtree(old, ignore_errors=True)
        everything += jobs[-KEEP_JOBS_PER_SESSION:]
    everything.sort(key=lambda p: p.name)
    for old in everything[:-KEEP_JOBS_TOTAL]:
        if old.parent.name not in protected:
            shutil.rmtree(old, ignore_errors=True)
    for session in sessions:
        # every upload without a session_id has a folder of its own: once its last job is pruned, the empty folder
        # goes too, or the web-link root grows by one folder per upload (demo sessions are kept by count above)
        if session.name not in protected and not session.name.startswith("demo-") and session.is_dir():
            try:
                session.rmdir()             # only an empty folder; one that still holds a job stays
            except OSError:
                pass


def _write_input(job: Path, name: str, data: bytes) -> Path:
    from packing_assistant.sandbox import guarded_write_bytes

    return guarded_write_bytes(job / name, data)


def _statement(s: Dict[str, Any]) -> Dict[str, Any]:
    from packing_assistant.tender_packing_link import KIND_TITLE, _figure_text

    return {"id": s["id"], "clause": s.get("clause"), "kind": s["kind"], "title": KIND_TITLE.get(s["kind"], s["kind"]),
            "status": s["status"], "owner": s["owner"], "figure": _figure_text(s.get("figures") or {}),
            "figures": s.get("figures") or {}, "text": s["text"], "sha256": s["sha256"]}


#: what a browser is told when the tool fails, by error code. The engine's own reason is in Chinese and can carry a
#: server path, so it goes to the job's log (run-error.log, never served) and the server log, not into the reply.
_FAILURE_TEXT = {
    "timeout": "it took longer than {timeout:g} s and was stopped. A panel list of a few hundred rows can take that "
               "long; link a shorter list, or try again when the server is less busy",
    "invalid_args": "{what}. A file may be damaged, protected by a password, not what its extension says, or laid out "
                    "in a way the link does not read; open it on your computer, save it again and upload it again",
    "permission_denied": "the server refused to open one of the uploaded files",
    "circuit_open": "the link failed several times in a row and is paused; try again in a minute",
    "cancelled": "the run was cancelled",
}
#: the one part of a tool reason that is safe and useful to pass on: which uploaded file could not be read
_UNREADABLE = re.compile(r"^(the (?:tender|panel list) [A-Za-z0-9._-]{1,90} could not be read)")
_LOG = logging.getLogger("civil.web_link")


def _failure_text(code: str, result: Dict[str, Any], engine: Any) -> str:
    """Fixed English text for a failed tool call: nothing of the raw reason but the name of an unreadable file."""
    spec = getattr(engine, "tools", {}).get("tender.packing_link")
    text = _FAILURE_TEXT.get(code, "the link reported an error ({code}); the reason is in the job's log")
    which = _UNREADABLE.match(str(result.get("detail") or result.get("reason") or ""))
    return text.format(timeout=float(getattr(spec, "timeout_s", 60) or 60), code=re.sub(r"[^a-z_]", "", code)[:40],
                       what=which.group(1) if which else "the two files could not be used")


def _pdf_problem(path: Path) -> str:
    """Why nothing came out of a PDF: "pdf_password", "pdf_scan" (pages without text) or "" (another reason)."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            return "pdf_password"
        pages = len(reader.pages)
        # a scan may carry a stamp or a page number as text: less than one short line a page is no document
        chars = sum(len((page.extract_text() or "").strip()) for page in reader.pages)
        return "pdf_scan" if pages and chars < 40 * pages else ""
    except Exception:  # noqa: BLE001 - not a readable PDF at all: the general message says so
        return ""


def _failure(code: str, result: Dict[str, Any], engine: Any, tender: Path, names: "_Names") -> Refusal:
    """The refusal for a failed run: the fixed English text for programs, and for the person the reason we can tell."""
    detail = "the link did not run: " + _failure_text(code, result, engine)
    spec = getattr(engine, "tools", {}).get("tender.packing_link")
    text, words = "", {"seconds": f"{float(getattr(spec, 'timeout_s', 60) or 60):g}"}
    which = _UNREADABLE.match(str(result.get("detail") or result.get("reason") or ""))
    if code == "invalid_args" and which:
        _, _, disk = which.group(1).removesuffix(" could not be read").rpartition(" ")
        field = "tender" if which.group(1).startswith("the tender") else "panel_list"
        text = (_pdf_problem(tender) if field == "tender" and tender.suffix == ".pdf" else "") or "unreadable"
        words.update(which=field, file=names.text(disk), kind={"panel_list": ".xlsx"}.get(field, tender.suffix))
    return Refusal(422, code, detail, text, **words)


def _log_failure(job: Path, what: str, result: Dict[str, Any]) -> None:
    """The raw reason, for whoever runs the server: the server log and run-error.log in the job folder."""
    raw = str(result.get("detail") or result.get("reason") or "")[:2000]
    _LOG.warning("web link %s failed in job %s: %s %s", what, job.name, result.get("error_code"), raw)
    try:
        from packing_assistant.sandbox import guarded_write_bytes

        line = f"{datetime.now(timezone.utc).isoformat()} {what}: {result.get('error_code')} {raw}\n"
        log = job / "run-error.log"
        before = log.read_bytes() if log.is_file() else b""
        guarded_write_bytes(log, before + line.encode("utf-8"))
    except Exception:  # noqa: BLE001 - the log is a convenience; the refusal still goes out
        _LOG.exception("web link: run-error.log not written in job %s", job.name)


def _with_names(text: str, record: Dict[str, Any], shown: Dict[str, str]) -> str:
    """The .json record keeps the names on disk (its statement hashes cover them) and gains the owner's names."""
    try:
        data = json.loads(text)
        for key, name in shown.items():
            data["inputs"][key]["original_name"] = record["inputs"][key]["original_name"] = name
    except (ValueError, KeyError, TypeError):
        return text
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _run_job(session: str, job: Path, tender: Path, panel: Path, uploaded: Dict[str, str], container_type: str = "",
             project_name: str = "", *, shown: Optional[Dict[str, str]] = None, panels_per_stillage: Optional[int] = None,
             demo: bool = False) -> Dict[str, Any]:
    """One linked run in ``job``: the tool through a ToolEngine, the deliverables through write_deliverable.
    ``shown``: the files' own names; ``demo``: the draft may carry the demo company."""
    from packing_assistant.bidbook import link_view
    from packing_assistant.bidbook.sg_facade import DEMO_BIDDER, OWN_BIDDER, bidder_scope
    from packing_assistant.office_job import job_root_scope
    from packing_assistant.runtime.tool_engine import default_engine
    from packing_assistant.sandbox import guarded_write_bytes
    from packing_assistant.tender_packing_link import LINK_FILE, tender_text_limit

    t0 = time.perf_counter()
    shown = shown or {"tender": tender.name, "panel_list": panel.name}
    previous = _previous_record(job.parent, job, {"tender": (tender, shown["tender"]), "panel_list": (panel, shown["panel_list"])},
                                container_type, panels_per_stillage)
    before = _load_record(previous) if previous else {}
    before_inputs = {k: dict((before.get("inputs") or {}).get(k) or {}) for k in ("tender", "panel_list")}
    before_names = {k: str(v.get("original_name") or v.get("name") or "") for k, v in before_inputs.items()}
    names = _Names([(tender.name, shown["tender"]), (panel.name, shown["panel_list"])]
                   + [(str(before_inputs[k].get("name") or ""), before_names[k]) for k in before_names])
    engine = default_engine()
    run_id = f"web-link-{session}-{job.name}"
    workers = _RUN_WORKERS.get()
    if workers is not None:
        workers.append((engine, run_id))
    args: Dict[str, Any] = {"tender_path": str(tender), "packing_list": str(panel),
                            "previous_path": str(previous) if previous else ""}
    if container_type:
        args["container_type"] = container_type
    if project_name:
        args["project_name"] = project_name
    if panels_per_stillage is not None:
        args["panels_per_stillage"] = panels_per_stillage
    with job_root_scope(job), tender_text_limit(max_tender_text_bytes()) as text_seen, \
            bidder_scope(DEMO_BIDDER if demo else OWN_BIDDER):
        result = engine.execute("tender.packing_link", args, expert_id="bid-parse", intent="run",
                                run_id=run_id)
    if text_seen.get("too_large"):
        raise _text_too_large(text_seen["too_large"])
    if not result.get("ok"):
        code = str(result.get("error_code") or "link_failed")
        _log_failure(job, "tender.packing_link", result)
        raise _failure(code, result, engine, tender, names)
    data = result["data"]
    record = data["record"]
    if tender.suffix == ".pdf" and not record["clauses"] and _pdf_problem(tender) == "pdf_scan":
        # a scan with a stamp has a little text: "no clause found" would read as an answer about the tender
        raise Refusal(422, "invalid_args", "the link did not run: the tender PDF has almost no text (a scan)", "pdf_scan",
                      file=shown["tender"])
    out = job / "out"
    files = []

    def add(name: str) -> None:
        files.append({"name": name, "url": f"/api/tender/link/file/{session}/{job.name}/{name}"})

    def not_written(name: str, code: str = "write_failed") -> Refusal:
        return Refusal(500, code, f"{name} could not be written on the server; the reason is in the job's log", "write_failed")

    for item in data.get("deliverables") or []:
        text = _with_names(item["text"], record, shown) if item["name"] == LINK_FILE else item["text"]
        if item["name"].endswith(".md"):
            text = names.text(text)
        wrote = engine.execute("write_deliverable", {"path": str(out / item["name"]), "text": text},
                               intent="run", run_id=run_id)
        if not wrote.get("ok"):
            _log_failure(job, "write_deliverable " + item["name"], wrote)
            raise not_written(item["name"], str(wrote.get("error_code") or "write_failed"))
        add(item["name"])
    if record.get("earlier_run_not_used"):
        previous, record["earlier_run_not_used"] = None, before_names           # the same names, and another tender: nothing is compared
    elif not previous:
        latest = (_latest_with_plan(job.parent, job).get("inputs") or {})
        if latest:
            record["earlier_run_not_used"] = {k: str((latest.get(k) or {}).get("original_name") or (latest.get(k) or {}).get("name") or "") for k in ("tender", "panel_list")}
    changes = record.get("changes_since_previous")
    compared = ({"job_id": previous.parent.parent.name, "tender": before_names["tender"], "panel_list": before_names["panel_list"],
                 "time": before.get("generated_at"),
                 # one tender, the list of another floor: that floor's Word file is as good as before
                 "other_list": not (before_inputs["panel_list"].get("sha256") == record["inputs"]["panel_list"].get("sha256")
                                    or _alike(shown["panel_list"], before_names["panel_list"]))} if previous else None)
    view = {}
    for lang in link_view.LANGS:
        view[lang] = names.all(link_view.build_view(record, data.get("plan"), compared=compared, lang=lang))
        name = link_view.WORD_FILES[lang]
        body = link_view.logistics_docx(record, view[lang], tender=shown["tender"], panel_list=shown["panel_list"], lang=lang,
                                        company=DEMO_BIDDER["legal_name"] + " (demo)" if demo else "")
        try:
            guarded_write_bytes(out / name, body)
        except OSError as e:
            _log_failure(job, "write " + name, {"error_code": "write_failed", "detail": str(e)})
            raise not_written(name) from None
        add(name)
    plan = record.get("plan") or None
    inputs = record["inputs"]
    counts = {k: sum(1 for s in record["statements"] if s["status"] == k) for k in ("covered", "partial", "gap", "human_required")}
    return {
        "ok": True,
        "session_id": session,
        "job_id": job.name,
        "previous_job_id": previous.parent.parent.name if previous else None,
        "compared_with": compared,
        "view": view,
        "reply": names.text(str(data.get("reply") or "")),
        "container": names.all({k: record["container"].get(k) for k in ("type", "source", "clause", "reason")}),
        "clauses": names.all([{k: c.get(k) for k in ("clause", "kinds", "text")} for c in record["clauses"]]),
        "statements": names.all([_statement(s) for s in record["statements"]]),
        "counts": counts,
        "plan": ({k: plan.get(k) for k in ("container_type", "containers_used", "can_fit", "n_boxes")} if plan else None),
        "plan_refusal": names.all(record.get("plan_refusal")),
        # "name" is the copy on disk; "original_name" is the file as its owner calls it
        "inputs": {"tender": {**inputs["tender"], "original_name": shown["tender"], "uploaded_as": uploaded.get("tender")},
                   "panel_list": {**inputs["panel_list"], "original_name": shown["panel_list"], "uploaded_as": uploaded.get("panel_list")},
                   "plan": inputs["plan"]},
        "changes_since_previous": names.all(changes),
        "stale_statements": list((changes or {}).get("needs_reconfirmation") or []),
        "withdrawn": names.all([w.get("label") or w.get("id") for w in (changes or {}).get("withdrawn") or []]),
        "files": files,
        "confirmed_by_person": record.get("confirmed_by_person") is True,
        "submit_blocked": record.get("submit_blocked") is not False,
        "duration_ms": int((time.perf_counter() - t0) * 1000),
    }


#: what the page of a session asks about after a reload or while it waits: its runs that wait for the session's turn,
#: the one that is being computed, and the outcomes of the last ones. Kept in memory: a new start has no old runs.
_ACTIVE: Dict[str, List[Dict[str, Any]]] = {}
_FINISHED: "OrderedDict[Tuple[str, str], Dict[str, Any]]" = OrderedDict()
KEEP_FINISHED = 20
_STATUS_GUARD = threading.Lock()
REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _tracked(session: str, about: Dict[str, Any], run: Callable[[Callable[[], None]], Dict[str, Any]]) -> Dict[str, Any]:
    """Runs ``run(started)`` and lets status() see it: waiting until ``started()``, then running, then its outcome."""
    entry = {**about, "since": time.monotonic(), "running": False}

    def started() -> None:
        entry["running"] = True

    def keep(status: int, body: Dict[str, Any]) -> None:
        if about.get("ref"):
            with _STATUS_GUARD:
                _FINISHED[(session, about["ref"])] = {"status": status, "body": body}
                while len(_FINISHED) > KEEP_FINISHED:
                    _FINISHED.popitem(last=False)

    with _STATUS_GUARD:
        _ACTIVE.setdefault(session, []).append(entry)
    try:
        result = run(started)
        keep(200, result)
        return result
    except Refusal as r:
        keep(r.status, r.body())
        raise
    finally:
        with _STATUS_GUARD:
            _ACTIVE[session].remove(entry)
            if not _ACTIVE[session]:
                del _ACTIVE[session]


def _locked_run(session: str, work) -> Any:
    """At most CIVIL_LINK_CONCURRENCY runs at once (429 beyond), one at a time per session (so 'previous' is
    well defined). A timeout retains these resources until its actual tool workers have stopped."""
    if not _RUNS.acquire(blocking=False):
        raise Refusal(429, "busy", "another linked run is in progress on this server; try again in a few seconds")
    try:
        with _LOCKS_GUARD:
            if session in _DRAINING_SESSIONS:
                raise Refusal(429, "busy", f"session {session} is waiting for its previous tool worker to stop")
            lock = _session_lock(session)
            _SESSION_USERS[session] = _SESSION_USERS.get(session, 0) + 1
    except BaseException:
        _RUNS.release()
        raise
    acquired = False
    workers: List[Tuple[Any, str]] = []
    token = _RUN_WORKERS.set(workers)
    try:
        if not lock.acquire(timeout=90):
            raise Refusal(429, "busy", f"session {session} is still running its previous upload")
        acquired = True
        return work()
    finally:
        _RUN_WORKERS.reset(token)
        with _LOCKS_GUARD:
            if acquired:
                _DRAINING_SESSIONS.add(session)

        def release() -> None:
            try:
                with _LOCKS_GUARD:
                    if acquired:
                        _DRAINING_SESSIONS.discard(session)
                        lock.release()
                    _SESSION_USERS[session] -= 1
                    if not _SESSION_USERS[session]:
                        del _SESSION_USERS[session]
                        # every upload without a session_id has a session of its own now: the lock map must not
                        # grow with them. Registration happens under this guard, so nobody else holds this lock.
                        _SESSION_LOCKS.pop(session, None)
                    _prune(link_root())
            finally:
                _RUNS.release()

        def after_worker(index: int) -> None:
            if index == len(workers):
                release()
            else:
                engine, run_id = workers[index]
                engine.when_idle(run_id, lambda: after_worker(index + 1))

        after_worker(0)


def _check_pieces(job: Path, panel: Path) -> None:
    """Four rows of 500 panels each are few rows and too many pieces: known once the list is read, and still before a
    minute of planning. Only for a list that passed _check_rows (reading it is quick)."""
    limit = max_plan_pieces()
    if limit is None:
        return
    from packing_assistant.tools.table_mapper import parse_table_file

    try:
        pieces = (parse_table_file(str(panel)).get("reading") or {}).get("pieces") or 0
    except Exception:  # noqa: BLE001 - a list that cannot be read is told by the run itself, with its reason
        return
    if pieces > limit:
        shutil.rmtree(job, ignore_errors=True)
        raise Refusal(413, "too_many_rows", f"the panel list has {pieces:,} pieces, more than the {limit:,} one run plans; "
                                            "split it by floor or zone and link each part",
                      "too_many_pieces", pieces=f"{pieces:,}", limit=f"{limit:,}")


def _upload_job(session: str, tender: Tuple[str, str, bytes], panel: Tuple[str, str, bytes],
                container_type: str, project_name: str, panels_per_stillage: Optional[int] = None,
                count_first: bool = False) -> Dict[str, Any]:
    t_ext, t_name, t_data = tender
    p_ext, p_name, p_data = panel
    tender_name = _disk_name(t_name, t_ext, "tender")
    panel_name = _disk_name(p_name, p_ext, "panel-list")
    if panel_name.lower() == tender_name.lower():
        panel_name = "panels-" + panel_name
    job = _new_job(link_root() / session)
    tender_path, panel_path = _write_input(job, tender_name, t_data), _write_input(job, panel_name, p_data)
    uploaded = {"tender": hashlib.sha256(t_data).hexdigest(), "panel_list": hashlib.sha256(p_data).hexdigest()}
    if count_first:
        _check_pieces(job, panel_path)
    shown = {"tender": _shown_name(t_name, tender_name), "panel_list": _shown_name(p_name, panel_name)}
    return _run_job(session, job, tender_path, panel_path, uploaded, container_type, project_name, shown=shown,
                    panels_per_stillage=panels_per_stillage)


def _once(session: str, key: Optional[str], fp: str, work):
    """With an Idempotency-Key: the stored result of this key (replayed), 422 if the key was used for another
    upload, else the run, stored. Checked under the key's lock, so two identical sends run once."""
    from gateway import idempotency

    if not key:
        return work()
    scope = f"/api/tender/link|{session}"
    with idempotency.key_lock(scope, key):
        try:
            stored = idempotency.lookup(scope, key, fp)
        except idempotency.KeyReused as e:
            raise Refusal(422, "idempotency_key_reused", str(e)) from None
        if stored is not None:
            return idempotency.replayed(stored)
        result = work()
        idempotency.remember(scope, key, fp, result)
        return result


@router.post("/api/tender/link")
async def api_tender_link(request: Request):
    """Upload a tender and a panel list; run tender.packing_link on them in a job folder of their own.
    An Idempotency-Key header makes a resend of the same upload return the first result (gateway/idempotency.py)."""
    from gateway import idempotency

    try:
        try:
            key = idempotency.request_key(request.headers)
        except idempotency.BadKey as e:
            raise Refusal(400, "bad_idempotency_key", str(e)) from None
        length = request.headers.get("content-length")
        if length is None:
            raise Refusal(411, "length_required", "send the upload with a Content-Length header")
        if not length.isdigit() or int(length) > max_request_bytes():
            raise Refusal(413, "too_large", f"the upload is larger than {max_request_bytes() // MB} MB in all", "request_too_large",
                          tender_mb=f"{max_tender_bytes() / MB:g}", panel_mb=f"{max_panel_bytes() / MB:g}")
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            raise Refusal(415, "multipart_required", "send multipart/form-data with the fields tender and panel_list")
        try:
            form = await request.form(max_files=2, max_fields=8)
        except Exception as e:  # noqa: BLE001 - Starlette's multipart errors: too many parts, bad framing
            raise Refusal(400, "bad_form", f"the form could not be read: {str(e)[:120]}") from None
        try:
            # no session_id: a session of its own, returned in the reply (a shared default would compare one
            # caller's upload with another caller's previous job)
            session = str(form.get("session_id") or "").strip() or "web-" + secrets.token_hex(8)
            # an Idempotency-Key is scoped to the session the caller named ("" when it named none, so a resend
            # without session_id finds the first run and its generated session)
            key_session = str(form.get("session_id") or "").strip()
            if not SESSION_RE.match(session) or session.startswith("demo-"):
                raise Refusal(400, "bad_session", "session_id: 1-64 of A-Z a-z 0-9 _ - (not starting with demo-)")
            container_type = str(form.get("container_type") or "").strip().upper()
            if container_type and container_type not in CONTAINER_TYPES:
                raise Refusal(400, "bad_container_type", "container_type: 20GP, 40GP, 40HQ or 45HQ, or leave it empty")
            typed = str(form.get("panels_per_stillage") or "").strip()
            if typed and not (re.fullmatch(r"[0-9]{1,2}", typed) and STILLAGE_PANELS[0] <= int(typed) <= STILLAGE_PANELS[1]):
                raise Refusal(400, "bad_panels_per_stillage", "panels_per_stillage: a whole number from 1 to 30, or leave it empty",
                              "bad_panels_per_stillage")
            panels = int(typed) if typed else None
            ref = str(form.get("run_ref") or "").strip()
            ref = ref if REF_RE.match(ref) else ""
            project_name = str(form.get("project_name") or "").strip()[:120]
            tender = await _read_upload(form, "tender", TENDER_TYPES, max_tender_bytes(), "tender")
            if tender[0] == ".md" and len(tender[2]) > max_tender_text_bytes():
                raise _text_too_large(len(tender[2]))       # before a slot or a job folder is taken
            panel = await _read_upload(form, "panel_list", PANEL_TYPES, max_panel_bytes(), "panel list")
        finally:
            await form.close()          # the spooled upload temp files; the bytes are in memory now
        # the parsed form, not the raw bytes: a browser picks a new multipart boundary on every send
        fp = idempotency.fingerprint(key_session, container_type, project_name, *([panels] if panels else []),
                                     [tender[1], hashlib.sha256(tender[2]).hexdigest()],
                                     [panel[1], hashlib.sha256(panel[2]).hexdigest()])
        if key:
            # a finished resend is answered without taking a run slot (no 429 while the server is busy)
            try:
                stored = await run_in_threadpool(idempotency.lookup, f"/api/tender/link|{key_session}", key, fp)
            except idempotency.KeyReused as e:
                raise Refusal(422, "idempotency_key_reused", str(e)) from None
            if stored is not None:
                return idempotency.replayed(stored)
        about = {"ref": ref, "tender": _shown_name(tender[1], "tender"), "panel_list": _shown_name(panel[1], "panel list")}

        def run(started: Callable[[], None]) -> Dict[str, Any]:
            def work() -> Dict[str, Any]:
                started()
                return _once(key_session, key, fp,
                             lambda: _upload_job(session, tender, panel, container_type, project_name, panels, count_first=True))
            return _locked_run(session, work)

        return await run_in_threadpool(_tracked, session, about, run)
    except Refusal as r:
        return r.response()


def _demo_job(session: str) -> Dict[str, Any]:
    t0 = time.perf_counter()
    source = {name: (DEMO_DIR / name).read_bytes() for name in (DEMO_TENDER, DEMO_REV_A, DEMO_REV_B)}
    runs = {}
    for rev, panel in (("rev_a", DEMO_REV_A), ("rev_b", DEMO_REV_B)):
        job = _new_job(link_root() / session)
        tender_path = _write_input(job, DEMO_TENDER, source[DEMO_TENDER])
        panel_path = _write_input(job, panel, source[panel])
        uploaded = {"tender": hashlib.sha256(source[DEMO_TENDER]).hexdigest(),
                    "panel_list": hashlib.sha256(source[panel]).hexdigest()}
        runs[rev] = _run_job(session, job, tender_path, panel_path, uploaded, demo=True)
    return {"ok": True, "synthetic": True, "session_id": session, **runs,
            "stale_statements": runs["rev_b"]["stale_statements"],
            "duration_ms": int((time.perf_counter() - t0) * 1000)}


@router.post("/api/tender/link/demo")
async def api_tender_link_demo():
    """No input: copy the SYNTHETIC examples/facade-demo files into a fresh job, run rev A, then rev B against it."""
    session = "demo-" + secrets.token_hex(4)
    try:
        return await run_in_threadpool(_locked_run, session, lambda: _demo_job(session))
    except Refusal as r:
        return r.response()


@router.get("/api/tender/link/status/{session}")
def api_tender_link_status(session: str, ref: str = ""):
    """For the page of this session: "running" and "waiting" runs (file names, seconds so far), and with ``ref`` the
    outcome of that run once it is there - so a reload in the middle of a run loses nothing."""
    if not SESSION_RE.match(session):
        return JSONResponse({"ok": False, "error_code": "not_found", "detail": "no such session"}, status_code=404)
    with _STATUS_GUARD:
        active = [dict(e) for e in _ACTIVE.get(session, [])]
        finished = _FINISHED.get((session, ref)) if ref else None
    now = time.monotonic()
    runs = [{"ref": e.get("ref"), "tender": e.get("tender"), "panel_list": e.get("panel_list"), "running": e["running"],
             "seconds": round(now - e["since"], 1)} for e in active]
    return JSONResponse({"ok": True, "running": [r for r in runs if r["running"]], "waiting": [r for r in runs if not r["running"]],
                         "finished": finished}, headers={"Cache-Control": "no-store"})


@router.get("/api/tender/link/file/{session}/{job}/{name}")
def api_tender_link_file(session: str, job: str, name: str):
    from packing_assistant.bidbook.link_view import WORD_FILES
    from packing_assistant.tender_packing_link import BIDBOOK_FILE, LINK_FILE, PLAN_FILE, REPORT_FILE

    known = (REPORT_FILE, BIDBOOK_FILE, LINK_FILE, PLAN_FILE, *WORD_FILES.values())
    if not SESSION_RE.match(session) or not JOB_RE.match(job) or name not in known:
        return JSONResponse({"ok": False, "error_code": "not_found", "detail": "no such deliverable"}, status_code=404)
    target = link_root() / session / job / "out" / name
    if not target.is_file():
        return JSONResponse({"ok": False, "error_code": "not_found", "detail": "no such deliverable"}, status_code=404)
    if name.endswith(".docx"):
        return Response(target.read_bytes(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Content-Disposition": f'attachment; filename="{name}"'})
    media = "application/json" if name.endswith(".json") else "text/markdown"
    return PlainTextResponse(target.read_text(encoding="utf-8"), media_type=f"{media}; charset=utf-8",
                             headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/demo")
def demo_page():
    """The one-click page. Behind the token like every route but /, /workbench and /api/health. The HTML is English;
    with ?lang=zh its script (/demo/page.js) puts the Chinese strings in."""
    return FileResponse(PAGES / "demo.html", media_type="text/html",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/demo/page.js")
def demo_script():
    """The page's script for both languages, with the strings of pages/strings.json in front of it."""
    limits = {"rows": max_plan_rows(), "pieces": f"{max_plan_pieces() or 0:,}"}
    head = f"window.CB_STRINGS = {json.dumps(_strings(), ensure_ascii=False)};\nwindow.CB_LIMITS = {json.dumps(limits)};\n"
    return Response(head + (PAGES / "demo.js").read_text(encoding="utf-8"), media_type="text/javascript; charset=utf-8",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
