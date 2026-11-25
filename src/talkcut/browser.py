"""用本机的 Chrome / Edge 打开网页、读网页自己拿到的数据（抖音、视频号这类不给外部程序直接取的）。

做法：起一个独立的浏览器窗口（单独的资料夹，不碰用户平时用的浏览器），通过「远程调试」接口（CDP）：
打开页面 → 记下页面自己发出的数据请求和返回 → 读 cookie。跟用户自己用浏览器看是一回事，不破解、不绕验证。
要是平台弹登录 / 验证码，窗口就在用户眼前，用户扫一次码，之后这个资料夹记住登录。

TALKCUT_CDP=http://127.0.0.1:9222 可以接一个已经开着的浏览器（测试用）。
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

PORT = 9333


def _app_home() -> Path:
    return Path(os.environ.get("TALKCUT_HOME") or Path.home() / "talkcut-app")


def find_browser() -> str | None:
    sysname = platform.system()
    cands: list[str] = []
    if sysname == "Darwin":
        cands = ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                 str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    elif sysname == "Windows":
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
            if base:
                cands += [f"{base}\\Google\\Chrome\\Application\\chrome.exe", f"{base}\\Microsoft\\Edge\\Application\\msedge.exe"]
    else:
        cands = [shutil.which(x) or "" for x in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge")]
    return next((c for c in cands if c and Path(c).exists()), None)


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def endpoint() -> str:
    """返回 CDP 地址；没开就起一个独立资料夹的浏览器。"""
    env = os.environ.get("TALKCUT_CDP")
    if env:
        return env.rstrip("/")
    base = f"http://127.0.0.1:{PORT}"
    if _port_open(PORT):
        return base
    exe = find_browser()
    if not exe:
        raise RuntimeError("这台电脑上没找到 Chrome 或 Edge。抖音、视频号要用浏览器取；装一个 Chrome，或者把视频存到本地再给我文件。")
    prof = _app_home() / "browser-profile"
    prof.mkdir(parents=True, exist_ok=True)
    extra = ["--no-sandbox"] if platform.system() == "Linux" and hasattr(os, "geteuid") and os.geteuid() == 0 else []
    subprocess.Popen([exe, *extra, f"--remote-debugging-port={PORT}", f"--user-data-dir={prof}", "--no-first-run",
                      "--no-default-browser-check", "--window-size=1280,860", "about:blank"],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        if _port_open(PORT):
            time.sleep(1)
            return base
        time.sleep(0.5)
    raise RuntimeError("浏览器起不来（远程调试端口没开）。把浏览器全部关掉再试一次。")


class Tab:
    """一个标签页：打开网址，收集匹配的网络返回，最后关掉。"""

    def __init__(self, base: str):
        from websockets.sync.client import connect

        req = urllib.request.Request(f"{base}/json/new?about:blank", method="PUT")
        self.base = base
        self.info = json.loads(urllib.request.urlopen(req, timeout=10).read())
        self.ws = connect(self.info["webSocketDebuggerUrl"], max_size=64 * 1024 * 1024, open_timeout=10)
        self.seq = 0
        self.events: list[dict] = []

    def send(self, method: str, params: dict | None = None, timeout: float = 30) -> dict:
        self.seq += 1
        my = self.seq
        self.ws.send(json.dumps({"id": my, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            m = json.loads(self.ws.recv(timeout=max(0.1, end - time.time())))
            if m.get("id") == my:
                return m
            self.events.append(m)
        raise TimeoutError(method)

    def pump(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end:
            try:
                self.events.append(json.loads(self.ws.recv(timeout=max(0.1, end - time.time()))))
            except TimeoutError:
                break

    def capture(self, url: str, patterns: list[str], wait: float = 15, until=None) -> dict:
        """打开 url；返回 {bodies: {url: 文本}, eval: 页面里执行 until 的结果, cookies: [...]}。"""
        self.send("Network.enable")
        self.send("Page.enable")
        self.send("Page.navigate", {"url": url})
        rx = [re.compile(p) for p in patterns]
        want: dict[str, str] = {}
        bodies: dict[str, str] = {}
        end = time.time() + wait
        while time.time() < end:
            self.pump(1.0)
            for ev in self.events:
                if ev.get("method") == "Network.responseReceived":
                    u = ev["params"]["response"]["url"]
                    if any(r.search(u) for r in rx):
                        want[ev["params"]["requestId"]] = u
                if ev.get("method") == "Network.loadingFinished" and ev["params"]["requestId"] in want:
                    rid = ev["params"]["requestId"]
                    if len(bodies.get(want[rid], "")) < 500:
                        try:
                            b = self.send("Network.getResponseBody", {"requestId": rid}).get("result", {})
                            bodies[want[rid]] = b.get("body", "")
                        except TimeoutError:
                            pass
            self.events.clear()
            if not until and any(len(b) > 500 for b in bodies.values()):
                break
        ev = None
        if until:
            r = self.send("Runtime.evaluate", {"expression": until, "returnByValue": True})
            ev = r.get("result", {}).get("result", {}).get("value")
        cookies = self.send("Network.getCookies", {"urls": [url]}).get("result", {}).get("cookies", [])
        return {"bodies": bodies, "eval": ev, "cookies": cookies}

    def close(self):
        try:
            self.ws.close()
            urllib.request.urlopen(f"{self.base}/json/close/{self.info['id']}", timeout=5)
        except Exception:
            pass


def capture(url: str, patterns: list[str], wait: float = 15, until: str | None = None) -> dict:
    t = Tab(endpoint())
    try:
        return t.capture(url, patterns, wait, until)
    finally:
        t.close()
