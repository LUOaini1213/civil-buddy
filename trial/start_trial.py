# -*- coding: utf-8 -*-
"""Starts the Civil Buddy trial on this computer: takes a free local port, runs the gateway and opens the page.

Everything stays on this computer: the server listens on 127.0.0.1 only, no key and no network are used, and all results
go into the "output" folder next to the start file. One folder runs once: a second start opens the page of the first."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import secrets
import socket
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

APP = Path(__file__).resolve().parents[1]          # the folder that holds gateway/ and packing_assistant/
KEYS = ("CIVIL_TOKEN", "CIVIL_API_KEY", "CIVIL_API_BASE", "CIVIL_MODEL", "OPENAI_API_KEY", "CIVIL_JOB_ROOT")
RUNNING = "running.json"                           # in the output folder: where this folder's copy listens
WHO = "/trial-copy"                                # answers the mark in running.json, so another program is not taken for ours


#: Asks this computer only, never through a proxy: with one set for the whole computer (an office network, a VPN) the
#: question would go there, and the page would never be reported as ready.
ask = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


class Stop(SystemExit):
    """One plain sentence, in English and Chinese, instead of a wall of Python."""


def listen(port: int) -> socket.socket | None:
    """Takes this port and keeps it (no gap in which a second start could take it too). None: somebody uses it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":                    # without this, Windows lets two programs share a port
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        sock.bind(("127.0.0.1", port))
        sock.listen(128)
    except OSError:
        sock.close()
        return None
    return sock


def free_port(first: int = 8000, tries: int = 40) -> socket.socket:
    """The first port from `first` on that nobody uses on this computer, already taken."""
    for port in range(first, first + tries):
        sock = listen(port)
        if sock is not None:
            return sock
    raise Stop(f"\n  No free port between {first} and {first + tries - 1}. Close other programs or restart the computer, then try again."
               "\n  找不到可用端口。请关掉别的程序，或者重启电脑再试。\n")


def prepare(home: Path) -> Path:
    """Results go to <home>/output; settings of other programs on this computer must not leak in."""
    out = home / "output"
    try:
        out.mkdir(parents=True, exist_ok=True)
        probe = out / f"write-test-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        raise Stop("\n  The program cannot save files in this folder. Move the whole folder to a place of your own, for example C:\\CivilBuddy."
                   "\n  这个文件夹不能保存文件。请把整个文件夹移到自己能写的地方，例如 C:\\CivilBuddy。\n") from None
    os.environ.update(PACKING_OUTPUT_DIR=str(out), PACKING_TRACE_DIR=str(out / "traces"),
                      CB_DB_PATH=str(out / "civilbuddy.db"), PACKING_SKIP_SKJOLBER="1", PYTHON_DOTENV_DISABLED="1",
                      CIVIL_LINK_KEEP_JOBS="200")
    for name in KEYS:
        os.environ.pop(name, None)
    return out


def only_copy(out: Path):
    """Holds a lock for as long as this program lives (Windows drops it even when the window is closed). None: another
    copy of the same folder holds it."""
    handle = open(out / "running.lock", "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


#: The first start on a slow computer takes a minute or more (the virus scanner reads every file once).
STARTS_WITHIN_S = 240


def running_page(out: Path, seconds: float = STARTS_WITHIN_S + 30) -> str | None:
    """The page of the copy that already runs from this folder, once it answers with its own mark. It may still be
    starting: two quick double-clicks are half a second apart."""
    begun, told_to_wait = time.time(), False
    end = begun + seconds
    while True:
        if not told_to_wait and time.time() - begun > 2:
            told_to_wait = True
            print("  The first window is still starting. Use that one; you can close this one."
                  "\n  第一个窗口还在启动。请用那一个，这个窗口可以关掉。", flush=True)
        try:
            told = json.loads((out / RUNNING).read_text(encoding="utf-8"))
            base = f"http://127.0.0.1:{int(told['port'])}"
            with ask(base + WHO, timeout=3) as answer:
                if answer.read(100).decode("ascii", "replace") == told["mark"]:
                    return base + "/demo"
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            pass                                   # the port of an old window may belong to anything by now
        if time.time() >= end:
            return None
        time.sleep(0.3)


def chinese_windows() -> bool:
    try:
        import ctypes

        return ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x04
    except (AttributeError, OSError):
        return False


def with_mark(app, mark: str):
    """The gateway, and one address more that says which copy this is."""
    async def marked(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == WHO:
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": mark.encode("ascii")})
        else:
            await app(scope, receive, send)
    return marked


def tell_when_ready(page: str, out: Path, browser: bool, seconds: float = STARTS_WITHIN_S) -> bool:
    """Prints the address (and opens it) only when the page answers."""
    end = time.time() + seconds
    while time.time() < end:
        try:
            with ask(page, timeout=3) as answer:
                if answer.status == 200:
                    break
        except (OSError, http.client.HTTPException):
            time.sleep(0.3)
    else:
        return False
    print(f"\n  Ready. Page:     {page}")
    print(f"  中文网页:        {page}?lang=zh")
    print(f"  Results / 结果:  {out}")
    print("\n  Keep this window open while you use the page; close it to stop.")
    print("  用的时候别关这个窗口，关掉就停了。\n", flush=True)
    if browser:
        webbrowser.open(page + ("?lang=zh" if chinese_windows() else ""))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="use this port instead of the first free one from 8000")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)

    print("\n  Civil Buddy trial / 试用版\n", flush=True)
    out = prepare(APP.parent)
    lock = only_copy(out)
    if lock is None:
        page = running_page(out)
        if page is None:
            raise Stop("\n  Civil Buddy is already starting from this folder, but its page does not answer. Close every Civil Buddy window and start again."
                       "\n  这个文件夹里的程序已经在启动，但是网页没有反应。请关掉所有 Civil Buddy 窗口，再打开一次。\n")
        print(f"  Civil Buddy is already running. Use the first window and this page: {page}")
        print("  程序已经在运行。请用第一个窗口和上面这个网页；现在这个窗口可以关掉。\n", flush=True)
        if not args.no_browser:
            webbrowser.open(page + ("?lang=zh" if chinese_windows() else ""))
        return 2                                   # start.bat waits for a key, so the sentence can be read

    if args.port:
        sock = listen(args.port)
        if sock is None:
            lock.close()
            raise Stop(f"\n  Port {args.port} is used by another program. Start again without --port, and a free one is chosen."
                       f"\n  端口 {args.port} 被别的程序占用了。去掉 --port 再启动，会自动选一个空的。\n")
    else:
        sock = free_port()
    port, mark = sock.getsockname()[1], secrets.token_hex(8)
    (out / RUNNING).write_text(json.dumps({"port": port, "mark": mark}), encoding="utf-8")
    os.chdir(APP)
    sys.path.insert(0, str(APP))
    print("  Starting. The first time it can take a minute or two.  正在启动，第一次可能要一两分钟。", flush=True)
    try:
        import uvicorn

        from gateway.app import app
    except Exception:  # noqa: BLE001 - whatever broke, a person needs one sentence; the reason goes to a file
        (out / "start-error.log").write_text(traceback.format_exc(), encoding="utf-8")
        raise Stop("\n  The program could not start. Unzip the pack again into a short folder, for example C:\\CivilBuddy, and start it there."
                   "\n  程序没能启动。请把压缩包重新解压到一个路径短的文件夹，例如 C:\\CivilBuddy，再打开。"
                   f"\n  If it happens again, send us / 还是不行，就把这个文件发给我们: {out / 'start-error.log'}\n") from None

    page = f"http://127.0.0.1:{port}/demo"
    threading.Thread(target=tell_when_ready, args=(page, out, not args.no_browser), daemon=True).start()
    server = uvicorn.Server(uvicorn.Config(with_mark(app, mark), log_level="warning", access_log=False))
    try:
        server.run(sockets=[sock])
    finally:
        try:
            (out / RUNNING).unlink()
        except OSError:
            pass
        lock.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0) from None
