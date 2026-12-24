"""The starter of the Windows trial pack: free port, clean settings, file rules. The whole pack is tested by smoke_trial_pack.py."""
from __future__ import annotations

import importlib.util
import os
import re
import socket
import subprocess
import tempfile
import unittest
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


class Starter(unittest.TestCase):
    def test_a_used_port_is_skipped(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            first = busy.getsockname()[1]
            self.assertGreater(START.free_port(first), first)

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
            for name in ("PACKING_OUTPUT_DIR", "PACKING_TRACE_DIR", "CB_DB_PATH"):
                self.assertTrue(os.environ[name].startswith(str(out)), name)


class Files(unittest.TestCase):
    def test_start_file(self):
        text = (ROOT / "trial" / "start.bat").read_bytes().decode("ascii")          # cmd.exe reads any code page as ASCII
        self.assertIn('"runtime\\python.exe" -X utf8 -B "app\\trial\\start_trial.py"', text)
        self.assertIn("Extract All", text)

    def test_guide_has_both_languages_and_names_real_files(self):
        text = (ROOT / "trial" / "READ_ME_FIRST.txt").read_text(encoding="utf-8")
        page = (ROOT / "gateway" / "pages" / "demo.html").read_text(encoding="utf-8")
        for label in ("Run the linked demo", "Your own files", "Link these two files"):
            self.assertGreaterEqual(text.count(label), 2, label)                    # in both languages
            self.assertIn(label, page)
        self.assertEqual(len(re.findall("start.bat", text)), 2)

    def test_everything_in_the_pack_is_committed(self):
        paths = [*BUILD.APP_PATHS, "trial/start.bat", "trial/READ_ME_FIRST.txt", *(f"examples/facade-demo/{s}" for s in BUILD.SAMPLES)]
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
