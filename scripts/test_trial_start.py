"""The starter of the Windows trial pack: free port, one copy per folder, clean settings, file rules, the guide and the
Chinese samples. The whole pack is tested by smoke_trial_pack.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


START = load("start_trial", ROOT / "trial" / "start_trial.py")
BUILD = load("build_trial_pack", ROOT / "scripts" / "build_trial_pack.py")
SMOKE = load("smoke_trial_pack", ROOT / "scripts" / "smoke_trial_pack.py")


class Starter(unittest.TestCase):
    def test_a_used_port_is_skipped(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            first = busy.getsockname()[1]
            taken = START.free_port(first)
            self.addCleanup(taken.close)
            self.assertGreater(taken.getsockname()[1], first)
            self.assertIsNone(START.listen(taken.getsockname()[1]), "the port is kept, so a second start cannot take it")

    def test_no_free_port_says_so(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            with self.assertRaises(SystemExit) as stop:
                START.free_port(busy.getsockname()[1], tries=1)
            self.assertIn("No free port", str(stop.exception))

    def test_settings_of_other_programs_do_not_leak_in(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {k: "left-over" for k in START.KEYS}):
            out = START.prepare(Path(tmp))
            self.assertTrue(out.is_dir())
            self.assertEqual([k for k in START.KEYS if k in os.environ], [])
            # everything a person does on their own computer is one series of runs: as many are kept as the folder holds
            self.assertEqual("200", os.environ["CIVIL_LINK_KEEP_JOBS"])
            for name in ("PACKING_OUTPUT_DIR", "PACKING_TRACE_DIR", "CB_DB_PATH"):
                self.assertTrue(os.environ[name].startswith(str(out)), name)


    def quiet(self, *args):
        """main() of a copy whose folder is a temporary one: (what it said, exit)."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            try:
                code = START.main([*args])
            except SystemExit as stop:
                code = str(stop.code)
        return said.getvalue(), code

    def test_a_second_start_opens_the_first_copy(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, mock.patch.object(START, "APP", Path(tmp) / "app"), mock.patch.dict(os.environ):
            out = START.prepare(Path(tmp))
            first = START.only_copy(out)
            self.assertIsNotNone(first)
            self.assertIsNone(START.only_copy(out), "one folder, one copy")
            from http.server import BaseHTTPRequestHandler, HTTPServer

            class Copy(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"mark-1")

                def log_message(self, *args):
                    pass

            server = HTTPServer(("127.0.0.1", 0), Copy)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            port = server.server_address[1]
            (out / START.RUNNING).write_text(json.dumps({"port": port, "mark": "mark-1"}), encoding="utf-8")
            with mock.patch.object(START.webbrowser, "open") as opened, mock.patch.object(START, "chinese_windows", return_value=False):
                said, code = self.quiet()
            self.assertEqual(2, code)
            self.assertIn(f"already running. Use the first window and this page: http://127.0.0.1:{port}/demo", said)
            opened.assert_called_once_with(f"http://127.0.0.1:{port}/demo")
            # the first window may still be starting: that is said, and nobody is told to close it
            (out / START.RUNNING).unlink()
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertIsNone(START.running_page(out, seconds=2.6))
            self.assertIn("The first window is still starting. Use that one; you can close this one.", said.getvalue())
            self.assertGreater(START.running_page.__defaults__[0], START.tell_when_ready.__defaults__[0], "the second window waits longer than the first may need")
            (out / START.RUNNING).write_text(json.dumps({"port": port, "mark": "mark-1"}), encoding="utf-8")
            # a proxy set for the whole computer (an office network, a VPN) is not asked about our own page
            with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}):
                START.urllib.request.install_opener(None)       # as in a fresh start: an opener keeps the proxies it was made with
                self.addCleanup(START.urllib.request.install_opener, None)
                self.assertEqual(f"http://127.0.0.1:{port}/demo", START.running_page(out, seconds=0))
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertTrue(START.tell_when_ready(f"http://127.0.0.1:{port}/demo", out, False, seconds=5))
            # another program on that port is not ours
            (out / START.RUNNING).write_text(json.dumps({"port": port, "mark": "mark-2"}), encoding="utf-8")
            self.assertIsNone(START.running_page(out, seconds=0))
            # and one that does not even speak HTTP (the port of an old window belongs to anything by now)
            import socket

            talker = socket.create_server(("127.0.0.1", 0))
            self.addCleanup(talker.close)

            def talk():
                with contextlib.suppress(OSError):
                    while True:
                        line, _ = talker.accept()
                        line.sendall(b"SSH-2.0-x\r\n")
                        line.close()

            threading.Thread(target=talk, daemon=True).start()
            (out / START.RUNNING).write_text(json.dumps({"port": talker.getsockname()[1], "mark": "mark-1"}), encoding="utf-8")
            self.assertIsNone(START.running_page(out, seconds=0))
            self.assertFalse(START.tell_when_ready(f"http://127.0.0.1:{talker.getsockname()[1]}/demo", out, False, seconds=1))
            first.close()
            again = START.only_copy(out)
            self.assertIsNotNone(again, "after the first is closed the folder starts again")
            again.close()

    def test_a_taken_port_gives_one_sentence(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, mock.patch.object(START, "APP", Path(tmp) / "app"), mock.patch.dict(os.environ), \
                socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            port = busy.getsockname()[1]
            said, stop = self.quiet("--no-browser", "--port", str(port))
        self.assertIn(f"Port {port} is used by another program", stop)
        self.assertNotIn("Page", said, "no address before the page answers")
        self.assertNotIn("Errno", said + stop)

    def test_the_address_is_printed_when_the_page_answers(self):
        said = io.StringIO()
        with contextlib.redirect_stdout(said), mock.patch.object(START, "ask", side_effect=OSError):
            self.assertFalse(START.tell_when_ready("http://127.0.0.1:9/demo", Path("out"), False, seconds=0.5))
        self.assertEqual("", said.getvalue())
        answer = mock.MagicMock(status=200)
        answer.__enter__.return_value = answer
        with contextlib.redirect_stdout(said), mock.patch.object(START, "ask", return_value=answer):
            self.assertTrue(START.tell_when_ready("http://127.0.0.1:9/demo", Path("out"), False))
        self.assertIn("http://127.0.0.1:9/demo", said.getvalue())
        self.assertIn("Keep this window open", said.getvalue())


class Files(unittest.TestCase):
    def test_start_file(self):
        text = (ROOT / "trial" / "start.bat").read_bytes().decode("ascii")          # cmd.exe reads any code page as ASCII
        self.assertIn('"runtime\\python.exe" -X utf8 -B "app\\trial\\start_trial.py"', text)
        self.assertIn("Extract All", text)
        self.assertGreaterEqual(text.count("READ_ME_FIRST.txt"), 2)
        self.assertIn(f"%here:~{BUILD.MAX_HOME},1%", text)
        self.assertLess(text.index("goto toolong"), text.index("cd /d"), "checked before anything else can fail")

    @unittest.skipUnless(sys.platform == "win32", "start.bat runs on Windows")
    def test_a_folder_path_that_is_too_long_is_told(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = str(Path(tmp).resolve()) + "\\"
            self.assertLess(len(base), 100, "this test needs a shorter temporary folder")
            for length, said in ((BUILD.MAX_HOME, "Please unzip the whole folder first"), (BUILD.MAX_HOME + 1, "is too long for Windows"), (200, "is too long for Windows")):
                folder = base + ("项目 (A&B) 100% " + "x" * 200)[: length - len(base) - 1]
                os.makedirs(folder)
                (Path(folder) / "start.bat").write_bytes((ROOT / "trial" / "start.bat").read_bytes())
                done = subprocess.run(f'cmd.exe /s /c ""{folder}\\start.bat""', capture_output=True, stdin=subprocess.DEVNULL, cwd=tmp)
                self.assertIn(said, done.stdout.decode("ascii", "replace"), length)
                self.assertEqual(1, done.returncode)

    def test_guide_has_both_languages_and_names_real_files(self):
        text = (ROOT / "trial" / "READ_ME_FIRST.txt").read_text(encoding="utf-8")
        page = (ROOT / "gateway" / "pages" / "demo.html").read_text(encoding="utf-8")
        words = json.loads((ROOT / "gateway" / "pages" / "strings.json").read_text(encoding="utf-8"))
        chinese, english = text.split("【English】")
        for part, lang in ((chinese, "zh"), (english, "en")):                       # each language names the buttons of its own page
            shown = words[lang]
            for label in (shown["page"]["runDemo"], shown["page"]["ownTitle"].split(". ")[1], shown["page"]["uploadBtn"], shown["page"]["technical"],
                          shown["files"]["logistics-reply.zh.docx" if lang == "zh" else "logistics-reply.docx"],
                          *(shown["page"][k] for k in ("covered", "partial", "gap", "human_required", "stale"))):
                self.assertIn(label, part, lang)
            self.assertEqual(len(re.findall("start.bat", part)), 1, "start once")
            self.assertLessEqual(len(part.strip().splitlines()), 40, "one screen per language")
            for word in ("C:\\CivilBuddy", ".xls", ".doc", "OCR", "samples", "output"):
                self.assertIn(word, part)
        for label in ("Run the linked demo", "Your own files", "Link these two files"):
            self.assertIn(label, page)
        for name in ("facade_itt_doc.md", "facade_panels.xlsx", "facade_panels_rev_b.xlsx"):
            self.assertIn(name, english)
            self.assertIn(name, BUILD.SAMPLES)
        for name in BUILD.SAMPLES_ZH[:2]:
            self.assertIn(Path(name).stem, chinese)

    def test_chinese_samples_are_what_the_smoke_test_expects(self):
        # no package is installed where this runs first: the lists are read the way the smoke test turns them into a CSV
        for name, pieces, kg in ((BUILD.SAMPLES_ZH[1], 36, 8424), (BUILD.SAMPLES_ZH[2], 60, 14280)):
            with tempfile.TemporaryDirectory() as tmp:
                SMOKE.gb18030_list(ROOT / "trial" / "samples" / name, Path(tmp) / "list.csv")
                rows = [line.split(",") for line in (Path(tmp) / "list.csv").read_bytes().decode("gb18030").split("\r\n")]
            self.assertIn("编", rows[0][0])
            head, panels, total = rows[1], rows[2:-1], rows[-1]
            self.assertEqual(("板块编号", "宽(mm)", "高(mm)", "厚(mm)", "单重(kg)", "数量"), tuple(head[i] for i in (0, 2, 3, 4, 5, 6)))
            self.assertEqual((pieces, kg), (sum(int(r[6]) for r in panels), sum(int(r[5]) * int(r[6]) for r in panels)))
            self.assertEqual(("合计", str(kg), str(pieces)), (total[0], total[5], total[6]))
        with zipfile.ZipFile(ROOT / "trial" / "samples" / BUILD.SAMPLES_ZH[0]) as z:
            text = z.read("word/document.xml").decode("utf-8")
        for words in ("虚构", "4.2.1", "40HQ", "22 吨", "A 字架"):
            self.assertIn(words, text)

    def test_everything_in_the_pack_is_committed(self):
        paths = [*BUILD.APP_PATHS, "trial/start.bat", "trial/READ_ME_FIRST.txt", *(f"examples/facade-demo/{s}" for s in BUILD.SAMPLES),
                 *(f"trial/samples/{s}" for s in BUILD.SAMPLES_ZH)]
        known = subprocess.run(["git", "ls-files", "-z", "--", *paths], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.split("\0")
        for path in paths:
            self.assertTrue(any(k == path or k.startswith(path + "/") for k in known), path)

    def test_versions(self):
        for good in ("0.5.0", "1.2.3-ci.4"):
            self.assertIsNotNone(BUILD.VERSION.fullmatch(good))
        for bad in ("", "v0.5.0", "0.5", "../0.5.0", "0.5.0;x"):
            self.assertIsNone(BUILD.VERSION.fullmatch(bad))


if __name__ == "__main__":
    unittest.main()
