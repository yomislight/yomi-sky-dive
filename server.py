#!/usr/bin/env python3
"""Yomi Sky Dive web page: a local control panel for yomi.py.

Serves http://127.0.0.1:8765 on this Mac only. Every API call must carry the random
token embedded in the page, so other websites open in the browser cannot drive the Mac.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import anthropic
import pyautogui

import yomi

HOST, PORT = "127.0.0.1", 8765
HERE = Path(__file__).parent
TOKEN = secrets.token_urlsafe(24)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.lines: list[str] = []
        self.running = False
        self.recorder = None  # (process, path) while recording
        self.spend = yomi.Spend(1.0)
        self.args = SimpleNamespace(fast=False, effort="low", confirm=False, voice="Meijia",
                                    model=yomi.MODEL, compat=False, instant=True)
        self.client: anthropic.Anthropic | None = None
        self.screen: yomi.Screen | None = None
        self.setup_error: str | None = None

    def log(self, *parts, **_ignored) -> None:
        text = " ".join(str(p) for p in parts)
        with self.lock:
            self.lines.extend(text.split("\n"))
            del self.lines[:-2000]  # keep the page light

    def snapshot(self, after: int) -> dict:
        with self.lock:
            total = len(self.lines)
            start = max(0, min(after, total))
            return {
                "lines": self.lines[start:],
                "next": total,
                "running": self.running,
                "recording": self.recorder is not None,
                "spent": round(self.spend.total, 4),
                "budget": self.spend.budget,
                "model": self.args.model,
                "instant": self.args.instant,
                "speaking": yomi.speaking(),
                "setup_error": self.setup_error,
            }


S = State()
yomi.print = S.log  # everything yomi prints goes to the page


def setup() -> None:
    problem = yomi.load_secrets()
    if problem:
        S.setup_error = problem
        return
    if "openrouter" in os.environ.get("ANTHROPIC_BASE_URL", ""):
        S.args.model = yomi.OPENROUTER_MODEL
        S.args.compat = True
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.05
    S.screen = yomi.Screen()
    try:
        S.screen.screenshot()
    except PermissionError as err:
        S.setup_error = str(err)
        return
    S.client = anthropic.Anthropic()
    yomi.start_overlay()  # the big on-screen pointer
    if not yomi.GUARD.start():  # Esc twice stops, and the AI waits while the person uses the Mac
        S.log("❌ 这次不能用 Esc 停止，也不会自动让开（没有辅助功能权限）；把鼠标甩到角落仍然有效")
    S.log(f"🪂 Yomi Sky Dive 准备好了｜屏幕 {S.screen.points_w}x{S.screen.points_h}｜模型 {S.args.model}")


def run_in_background(task: str) -> None:
    def work() -> None:
        try:
            S.log(f"\n🎙️  {task}")
            yomi.safe_run(S.client, S.screen, task, S.args, S.spend)
        finally:
            with S.lock:
                S.running = False

    yomi.CANCEL.clear()
    with S.lock:
        S.running = True
    threading.Thread(target=work, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    def _allowed(self) -> bool:
        if self.headers.get("Host") not in ALLOWED_HOSTS:  # blocks DNS-rebinding tricks
            return False
        return secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def _send(self, code: int, body: bytes, kind: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode())

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path == "/":
            if self.headers.get("Host") not in ALLOWED_HOSTS:
                return self._send(403, b"forbidden", "text/plain")
            page = (HERE / "web" / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", TOKEN)
            return self._send(200, page.encode(), "text/html; charset=utf-8")
        if url.path == "/api/state":
            if not self._allowed():
                return self._json(403, {"error": "forbidden"})
            after = int(parse_qs(url.query).get("after", ["0"])[0] or 0)
            return self._json(200, S.snapshot(after))
        self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        if not self._allowed():
            return self._json(403, {"error": "forbidden"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        path = urlparse(self.path).path

        if path == "/api/run":
            task = str(data.get("task", "")).strip()
            if S.setup_error or not S.client:
                return self._json(409, {"error": S.setup_error or "还没准备好"})
            if not task:
                return self._json(400, {"error": "指令是空的"})
            if S.running:
                return self._json(409, {"error": "上一个指令还在跑"})
            if S.spend.over() and not yomi.find_shortcut(task, S.args):  # shortcuts are free
                return self._json(409, {"error": "已经到预算上限，调高预算再继续"})
            run_in_background(task)
            return self._json(200, {"ok": True})

        if path == "/api/stop":
            yomi.CANCEL.set()
            S.log("⏹  收到停止，马上停")
            return self._json(200, {"ok": True})

        if path == "/api/clear":  # empties the page's history; spending is kept
            with S.lock:
                S.lines.clear()
            return self._json(200, {"ok": True})

        if path == "/api/record":
            want = bool(data.get("on"))
            if want and S.recorder is None:
                S.recorder = yomi.start_recording()
            elif not want and S.recorder is not None:
                rec, S.recorder = S.recorder, None
                threading.Thread(target=yomi.stop_recording, args=rec, daemon=True).start()
            return self._json(200, {"recording": S.recorder is not None})

        if path == "/api/budget":
            try:
                value = float(data.get("budget"))
            except (TypeError, ValueError):
                return self._json(400, {"error": "预算要是数字"})
            S.spend.budget = max(0.05, min(value, 3.0))  # hard ceiling of $3 per session
            return self._json(200, {"budget": S.spend.budget})

        if path == "/api/instant":
            S.args.instant = bool(data.get("on"))
            return self._json(200, {"instant": S.args.instant})

        if path == "/api/quit":
            yomi.CANCEL.set()
            if S.recorder:
                yomi.stop_recording(*S.recorder)
                S.recorder = None
            self._json(200, {"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return None

        return self._json(404, {"error": "not found"})


def main() -> None:
    setup()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    url = f"http://{HOST}:{PORT}/"
    print(f"🪂 Yomi Sky Dive 网页：{url}")
    print("   关掉这个终端窗口，或在网页按「结束」，就会停止。")
    if S.setup_error:
        print(f"❌ {S.setup_error}")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if S.recorder:
            yomi.stop_recording(*S.recorder)
        yomi.stop_overlay()
        print("👋 已结束")


if __name__ == "__main__":
    main()
