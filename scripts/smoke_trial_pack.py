"""Starts a built trial pack the way a tester does and checks that it works.

Unzips into a new folder whose name has a space and Chinese characters, runs start.bat with nothing but Windows on the PATH
(no Python, no Git, no key), runs the built-in example, uploads the English and the Chinese sample files and a list as a
Chinese Excel saves it (.csv in GB18030), downloads every result, checks the Word reply, starts the pack a second time, and
checks that it wrote only into its own output folder. Windows only.

    python scripts/smoke_trial_pack.py dist/civil-buddy-trial-0.5.0-windows.zip
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

#: the built-in example (also uploaded as the sample files): containers for list A and list B, sentences to check again
CONTAINERS = [2, 3]
STALE = ["S2", "S3", "S4", "S6", "S7"]


def listing(folder: Path, skip: str | None = None) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*")
            if p.is_file() and (skip is None or p.relative_to(folder).parts[0] != skip)}


def clean_environment(profile: Path) -> dict[str, str]:
    """What a computer without any developer tools has."""
    windows = os.environ["SystemRoot"]
    env = {"SystemRoot": windows, "windir": windows, "ComSpec": rf"{windows}\System32\cmd.exe", "SystemDrive": os.environ["SystemDrive"],
           "PATH": rf"{windows}\System32;{windows}", "PATHEXT": ".COM;.EXE;.BAT;.CMD", "NUMBER_OF_PROCESSORS": "2", "OS": "Windows_NT",
           "PROCESSOR_ARCHITECTURE": "AMD64"}
    for name in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
        folder = profile if name == "USERPROFILE" else profile / name
        folder.mkdir(parents=True, exist_ok=True)
        env[name] = str(folder)
    # A tester's computer may carry settings of other programs; the pack must ignore them.
    env.update(CIVIL_TOKEN="left-over", OPENAI_API_KEY="left-over", PYTHONPATH=r"C:\nowhere", PYTHONHOME=r"C:\nowhere")
    return env


def post(url: str, files: dict[str, Path] | None = None, fields: dict[str, str] | None = None) -> dict:
    boundary = uuid.uuid4().hex
    body = b""
    for name, value in (fields or {}).items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    for name, path in (files or {}).items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{path.name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + path.read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode() if body else b""
    request = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(request, timeout=90) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"POST {url} -> {error.code}: {error.read()[:400]!r}") from error


def word_file(markdown: Path, target: Path) -> None:
    """The sample tender as a minimal Word file, without needing python-docx here."""
    from xml.sax.saxutils import escape

    lines = "".join(f"<w:p><w:r><w:t xml:space=\"preserve\">{escape(line.lstrip('# '))}</w:t></w:r></w:p>"
                    for line in markdown.read_text(encoding="utf-8").splitlines())
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + lines + "</w:body></w:document>",
    }
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + text)


def gb18030_list(workbook: Path, target: Path) -> None:
    """The sample list as "CSV" the way a Chinese Excel saves it. The cells are read without needing openpyxl here."""
    from xml.etree import ElementTree as ET

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(workbook) as z:
        shared = ET.fromstring(z.read("xl/sharedStrings.xml")) if "xl/sharedStrings.xml" in z.namelist() else []
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    def text(node) -> str:
        return "".join(t.text or "" for t in node.iter(f"{{{ns['m']}}}t"))

    lines = []
    for row in sheet.iterfind(".//m:row", ns):
        cells = [""] * 8
        for cell in row.iterfind("m:c", ns):
            value = cell.findtext("m:v", "", ns)
            cells[ord(cell.get("r")[0]) - 65] = text(shared[int(value)]) if cell.get("t") == "s" else text(cell) or value
        lines.append(",".join(cells))
    target.write_bytes("\r\n".join(lines).encode("gb18030"))


def word_text(data: bytes) -> str:
    """The text of the Word reply; stops when a part Word needs is missing or is no XML, or when there is no table."""
    from io import BytesIO
    from xml.etree import ElementTree as ET

    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(BytesIO(data)) as z:
        parts = {name: ET.fromstring(z.read(name)) for name in z.namelist()}
    missing = {"[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml", "word/_rels/document.xml.rels"} - set(parts)
    table = parts["word/document.xml"].find(f".//{w}tbl")
    if missing or table is None or len({len(r.findall(f"{w}tc")) for r in table.findall(f"{w}tr")}) != 1:
        raise SystemExit(f"FAIL the Word file is not whole: {sorted(missing) or 'its clause table'}")
    return "".join(t.text or "" for t in parts["word/document.xml"].iter(f"{w}t"))


def expect(what: str, got, want) -> None:
    if got != want:
        raise SystemExit(f"FAIL {what}: got {got!r}, expected {want!r}")
    print(f"  ok  {what}: {got}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--page", type=Path, help="save the text of /demo here")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("The trial pack is for Windows.")
    with tempfile.TemporaryDirectory(prefix="civil 试用 ", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp).resolve()
        with zipfile.ZipFile(args.archive) as z:
            z.extractall(work)
        (home,) = [p for p in work.iterdir() if p.is_dir()]
        profile = work / "profile"
        env = clean_environment(profile)
        before = listing(home)
        print(f"  note  {len(before)} files, {sum((home / f).stat().st_size for f in before) / 1e6:.0f} MB unzipped")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        started = time.time()
        log = (work / "console.txt").open("wb")
        process = subprocess.Popen(["cmd.exe", "/c", str(home / "start.bat"), "--no-browser", "--port", str(port)],
                                   cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        base = f"http://127.0.0.1:{port}"
        try:
            page = None
            while time.time() - started < 90 and process.poll() is None:
                try:
                    with urllib.request.urlopen(f"{base}/demo", timeout=3) as answer:
                        page = answer.read().decode("utf-8")
                        break
                except OSError:
                    time.sleep(0.3)
            if page is None:
                raise SystemExit("FAIL it did not start:\n" + (work / "console.txt").read_text("utf-8", "replace")[-3000:])
            print(f"  ok  started after {time.time() - started:.1f} s in {home}")
            expect("the page shows the example button", "Run the linked demo" in page, True)
            if args.page:
                args.page.write_text(page, encoding="utf-8")

            with urllib.request.urlopen(f"{base}/demo/page.js", timeout=10) as answer:
                expect("the page has its words in Chinese", "运行自带的例子" in answer.read().decode("utf-8"), True)
            demo = post(f"{base}/api/tender/link/demo")
            expect("example, list A: containers", demo["rev_a"]["plan"]["containers_used"], CONTAINERS[0])
            expect("example, list B: containers", demo["rev_b"]["plan"]["containers_used"], CONTAINERS[1])
            expect("example: sentences to check again", demo["rev_b"]["stale_statements"], STALE)

            samples, session = home / "samples", {"session_id": "web-smoke001"}
            first = post(f"{base}/api/tender/link", {"tender": samples / "facade_itt_doc.md", "panel_list": samples / "facade_panels.xlsx"}, session)
            second = post(f"{base}/api/tender/link", {"tender": samples / "facade_itt_doc.md", "panel_list": samples / "facade_panels_rev_b.xlsx"}, session)
            expect("own files: containers", [r["plan"]["containers_used"] for r in (first, second)], CONTAINERS)
            expect("own files: sentences to check again", second["stale_statements"], STALE)
            table = work / "list.csv"
            table.write_text("Mark,Qty,Length,Width,Height,Weight\nP01,2,3000,1500,200,450\n", encoding="utf-8")
            other = post(f"{base}/api/tender/link", {"tender": samples / "facade_itt_doc.md", "panel_list": table}, {"session_id": "web-smoke002"})
            expect("a list as .csv is read", other["ok"], True)
            tender = work / "招标.docx"
            word_file(samples / "facade_itt_doc.md", tender)
            other = post(f"{base}/api/tender/link", {"tender": tender, "panel_list": samples / "facade_panels.xlsx"}, {"session_id": "web-smoke003"})
            expect("a tender as .docx is read: containers", other["plan"]["containers_used"], CONTAINERS[0])
            got = {}
            for item in second["files"]:
                with urllib.request.urlopen(base + item["url"], timeout=30) as answer:
                    got[item["name"]] = answer.read()
            expect("own files: every result downloads", bool(got) and all(len(data) > 100 for data in got.values()), True)
            reply = word_text(got["logistics-reply.docx"])
            expect("the Word reply has the result", second["view"]["en"]["headline"]["text"] in reply, True)
            expect("the Word reply has an open field for the company, not the demo's", ("[TO FILL: your company]" in reply, "Harbourline" in reply), (True, False))

            zh = {"session_id": "web-smoke004"}
            tender, saved = samples / "中文-招标文件节选.docx", work / "清单（另存为 CSV）.csv"
            gb18030_list(samples / "中文-构件清单A.xlsx", saved)
            totals = []
            for name in (samples / "中文-构件清单A.xlsx", samples / "中文-构件清单B.xlsx", saved):
                other = post(f"{base}/api/tender/link", {"tender": tender, "panel_list": name}, zh)
                facts = dict(other["view"]["zh"]["reading"]["facts"])
                totals.append((other["plan"] and other["plan"]["can_fit"] and other["plan"]["containers_used"], facts.get("件数"), facts.get("总重")))
                expect("the page shows the file's own name", other["inputs"]["panel_list"]["original_name"], name.name)
            expect("Chinese samples: containers, pieces, mass", totals, [(2, "36", "8,424 kg"), (3, "60", "14,280 kg"), (2, "36", "8,424 kg")])
            with urllib.request.urlopen(base + next(f["url"] for f in other["files"] if f["name"] == "logistics-reply.zh.docx"), timeout=30) as answer:
                expect("the Chinese Word reply", "条款对照表" in word_text(answer.read()), True)

            again = subprocess.run(["cmd.exe", "/c", str(home / "start.bat"), "--no-browser"], cwd=work, env=env, stdin=subprocess.DEVNULL,
                                   capture_output=True, timeout=90).stdout.decode("utf-8", "replace")
            expect("a second start points to the first", ("already running" in again, f"{base}/demo" in again), (True, True))
        except BaseException:
            print("---- the last lines in the tester's window ----\n" + (work / "console.txt").read_text("utf-8", "replace")[-4000:])
            raise
        finally:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
            process.wait(timeout=30)
            log.close()
        expect("files changed outside its output folder", sorted(listing(home, "output") - before), [])
        expect("results are in the output folder", (home / "output").is_dir() and any((home / "output").rglob("*.md")), True)
        # Font caches of matplotlib and the like would show up here: a tester's profile stays as it was.
        print("  note  files written to the user profile:", sorted(listing(profile))[:8] or "none")
        console = (work / "console.txt").read_text("utf-8", "replace")
        expect("no traceback in the window", "Traceback" in console, False)
    print("TRIAL PACK PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
