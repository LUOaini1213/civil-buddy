# -*- coding: utf-8 -*-
"""Starts the Civil Buddy trial on this computer: picks a free local port, runs the gateway and opens the demo page.

Everything stays on this computer: the server listens on 127.0.0.1 only, no key and no network are used, and all results
go into the "output" folder next to the start file."""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP = Path(__file__).resolve().parents[1]          # the folder that holds gateway/ and packing_assistant/
KEYS = ("CIVIL_TOKEN", "CIVIL_API_KEY", "CIVIL_API_BASE", "CIVIL_MODEL", "OPENAI_API_KEY", "CIVIL_JOB_ROOT")


def free_port(first: int = 8000, tries: int = 40) -> int:
    """The first port from `first` on that nobody uses on this computer."""
    for port in range(first, first + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if sys.platform == "win32":            # without this, Windows lets two programs share a port
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise SystemExit(f"No free port between {first} and {first + tries - 1}. / 找不到可用端口，请关掉别的程序再试。")


def prepare(home: Path) -> Path:
    """Results go to <home>/output; settings of other programs on this computer must not leak in."""
    out = home / "output"
    out.mkdir(parents=True, exist_ok=True)
    os.environ.update(PACKING_OUTPUT_DIR=str(out), PACKING_TRACE_DIR=str(out / "traces"),
                      CB_DB_PATH=str(out / "civilbuddy.db"), PACKING_SKIP_SKJOLBER="1", PYTHON_DOTENV_DISABLED="1")
    for name in KEYS:
        os.environ.pop(name, None)
    return out


def open_when_ready(url: str, seconds: float = 60) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=3) as page:
                if page.status == 200:
                    webbrowser.open(url)
                    return True
        except OSError:
            time.sleep(0.3)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="use this port instead of the first free one from 8000")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)

    out = prepare(APP.parent)
    port = args.port or free_port()
    url = f"http://127.0.0.1:{port}/demo"
    os.chdir(APP)
    sys.path.insert(0, str(APP))
    print("\n  Civil Buddy trial / 试用版\n")
    print("  Starting, a few seconds...  正在启动，等几秒……", flush=True)
    import uvicorn

    if not args.no_browser:
        threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
    print(f"\n  Page / 网页:     {url}")
    print(f"  Results / 结果:  {out}")
    print("\n  Keep this window open while you use it; close it to stop.")
    print("  用的时候别关这个窗口，关掉就停了。\n", flush=True)
    uvicorn.run("gateway.app:app", host="127.0.0.1", port=port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
