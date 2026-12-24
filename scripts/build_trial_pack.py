"""Builds the Windows trial pack: unzip, double-click, nothing to install.

It holds the official embeddable CPython (checked against a pinned SHA-256), the packages of trial/requirements.txt, and only
the committed files that the /demo page needs. Built on Windows with Python 3.11, normally by
.github/workflows/trial-pack.yml; scripts/smoke_trial_pack.py then starts the result the way a tester does.

    python scripts/build_trial_pack.py --version 0.5.0 --out dist
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import io
import json
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.11.9"                                   # the last 3.11 with Windows binaries on python.org
RUNTIME_URL = f"https://www.python.org/ftp/python/{PYTHON}/python-{PYTHON}-embed-amd64.zip"
RUNTIME_MD5 = "6d9aa08531d48fcc261ba667e2df17c4"      # as published on python.org/downloads/release/python-3119
RUNTIME_SHA256 = "009d6bf7e3b2ddca3d784fa09f90fe54336d5b60f0e0f305c37f400bf83cfd3b"
# demo/kb: the list of job posts is checked against its knowledge files before the first run
APP_PATHS = ("gateway", "packing_assistant", "contract", "demo/kb", "examples/facade-demo", "frontend", "knowledge", "knowledge_base",
             "workbench/seed.json", "trial/start_trial.py", "trial/requirements.txt", "LICENSE")
SAMPLES = ("facade_itt_doc.md", "facade_panels.xlsx", "facade_panels_rev_b.xlsx")
SAMPLES_ZH = ("中文-招标文件节选.docx", "中文-构件清单A.xlsx", "中文-构件清单B.xlsx")        # trial/make_samples.py
#: Windows opens paths of up to 259 characters. start.bat refuses a folder whose path is longer than MAX_HOME; what the
#: program writes below it (output, session, job, file) needs up to 126, so no file of the pack may need more than the rest.
MAX_HOME = 130
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def runtime_zip(local: Path | None) -> bytes:
    data = local.read_bytes() if local else urllib.request.urlopen(RUNTIME_URL, timeout=120).read()
    if hashlib.md5(data).hexdigest() != RUNTIME_MD5:
        raise SystemExit(f"python-{PYTHON}-embed-amd64.zip does not have the MD5 published on python.org")
    if sha256(data) != RUNTIME_SHA256:
        raise SystemExit(f"python-{PYTHON}-embed-amd64.zip has SHA-256 {sha256(data)}, expected {RUNTIME_SHA256}")
    return data


def committed(paths: tuple[str, ...]) -> bytes:
    """The files as committed at HEAD: nothing local can slip in."""
    done = subprocess.run(["git", "-c", "core.autocrlf=false", "archive", "--format=zip", "HEAD", "--", *paths],
                          cwd=ROOT, capture_output=True)
    if done.returncode:
        raise SystemExit(done.stderr.decode("utf-8", "replace"))
    return done.stdout


def prune(site: Path) -> None:
    """Drops what never runs: console scripts, the packages' own tests and type stubs. Licence files stay."""
    shutil.rmtree(site / "bin", ignore_errors=True)
    for folder in [p for p in site.rglob("tests") if p.is_dir() and p.parent != site]:
        shutil.rmtree(folder)
    for stub in site.rglob("*.pyi"):
        stub.unlink()


def packages(site: Path) -> list[dict]:
    rows = []
    for dist in metadata.distributions(path=[str(site)]):
        info = dist.metadata
        licence = info.get("License-Expression") or next(
            (c.split(" :: ")[-1] for c in info.get_all("Classifier") or [] if c.startswith("License ::")), "") or (
            (info.get("License") or "see its folder").strip().splitlines()[0][:80])
        rows.append({"name": info["Name"], "version": dist.version, "licence": licence})
    return sorted(rows, key=lambda r: r["name"].lower())


def build(version: str, out: Path, local_runtime: Path | None) -> Path:
    if VERSION.fullmatch(version) is None:
        raise SystemExit(f"not a version: {version}")
    if sys.platform != "win32" or sys.version_info[:2] != (3, 11):
        raise SystemExit("Build this on Windows with Python 3.11: the packages must fit the runtime in the pack.")
    name = f"civil-buddy-trial-{version}"
    stage, archive = out / name, out / f"{name}-windows.zip"
    for target in (stage, archive):
        if target.exists():
            raise SystemExit(f"{target} exists already; remove it or choose another --out")
    stage.mkdir(parents=True)

    with zipfile.ZipFile(io.BytesIO(runtime_zip(local_runtime))) as z:
        z.extractall(stage / "runtime")
    # A ._pth file makes this Python independent of any other Python on the computer.
    (stage / "runtime" / "python311._pth").write_text("python311.zip\n.\n..\\site-packages\n..\\app\nimport site\n", encoding="ascii")

    site = stage / "site-packages"
    subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile", "--only-binary", ":all:",
                    "--target", str(site), "-r", str(ROOT / "trial" / "requirements.txt")], check=True)
    prune(site)

    with zipfile.ZipFile(io.BytesIO(committed(APP_PATHS))) as z:
        z.extractall(stage / "app")
    with zipfile.ZipFile(io.BytesIO(committed(("trial", "LICENSE", *(f"examples/facade-demo/{s}" for s in SAMPLES))))) as z:
        (stage / "start.bat").write_bytes(z.read("trial/start.bat"))
        guide = z.read("trial/READ_ME_FIRST.txt").decode("utf-8")
        (stage / "READ_ME_FIRST.txt").write_bytes(guide.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8-sig"))
        (stage / "LICENSE.txt").write_bytes(z.read("LICENSE"))
        (stage / "samples").mkdir()
        for sample in SAMPLES:
            (stage / "samples" / sample).write_bytes(z.read(f"examples/facade-demo/{sample}"))
        for sample in SAMPLES_ZH:
            (stage / "samples" / sample).write_bytes(z.read(f"trial/samples/{sample}"))
    if b"\r\n" not in (stage / "start.bat").read_bytes():
        raise SystemExit("start.bat lost its Windows line ends")

    rows = packages(site)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    (stage / "VERSION.json").write_text(json.dumps({"version": version, "commit": commit, "python": PYTHON, "packages": rows}, indent=1) + "\n", encoding="utf-8")
    notice = [f"Python {PYTHON}: PSF License, runtime/LICENSE.txt", "", "Packages in site-packages (licence texts are in the *.dist-info folders):", ""]
    (stage / "THIRD_PARTY.txt").write_text("\r\n".join(notice + [f"{r['name']} {r['version']}: {r['licence']}" for r in rows]) + "\r\n", encoding="utf-8", newline="")

    files = sorted(p for p in stage.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    deepest = max((str(p.relative_to(stage)) for p in files), key=len)
    if MAX_HOME + len(deepest) > 259:
        raise SystemExit(f"{deepest} is too long for a folder path of {MAX_HOME} characters; lower the limit in start.bat and here")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in files:
            z.write(path, path.relative_to(out).as_posix())
    digest = sha256(archive.read_bytes())
    archive.with_suffix(".zip.sha256").write_bytes(f"{digest}  {archive.name}\n".encode("ascii"))       # no carriage return: "sha256sum -c" takes it for part of the name
    print(f"{archive} {archive.stat().st_size / 1e6:.1f} MB, {len(files)} files, {len(rows)} packages, sha256 {digest}")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--runtime-zip", type=Path, help="a local copy of the embeddable Python instead of a download")
    a = parser.parse_args()
    build(a.version, a.out.resolve(), a.runtime_zip)
