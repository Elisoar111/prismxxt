"""Capture the Xuexitong session cookie from a local Chromium browser.

Usage:
  python scripts/capture_xuexitong_cookie.py --url "<course url>" [--port 9334] [--timeout 900]

A dedicated browser profile inside the workspace (build/xxt-profile) is started
with a loopback DevTools port. The user signs in by hand (password, SMS or QR);
this script only reads cookies over loopback CDP and writes the header to a
local file. It never contacts any remote host and stores nothing else.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from studyflow.platforms.xuexitong.browser import cdp, launcher  # noqa: E402

REQUIRED = ("_uid",)
SESSION_MARKERS = ("p_auth", "p_auth_token", "vc3")
CHROME_PATHS = (
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
)
FLAGS = (
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-blink-features=AutomationControlled",
    "--autoplay-policy=no-user-gesture-required",
    "--window-size=1280,920",
)


def browser_exe(name: str) -> str | None:
    if name == "chrome":
        for pattern in CHROME_PATHS:
            candidate = Path(os.path.expandvars(pattern))
            if candidate.is_file():
                return str(candidate)
        return None
    found = launcher.find_browser()
    if found is None:
        return None
    return found[1]


def start(profile: Path, url: str, port: int, exe: str) -> None:
    if cdp.available(port):
        return
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(  # noqa: S603 - fixed executable, fixed argument list
        [exe, "--remote-debugging-port=" + str(port), "--user-data-dir=" + str(profile),
         *FLAGS, url],
        close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    if not cdp.wait_available(port, 20.0):
        raise SystemExit("[fail] BROWSER_UNAVAILABLE")


def cookies_of(connection: "cdp.Connection") -> list[dict]:
    rows = connection.call("Network.getAllCookies", timeout=15).get("cookies")
    picked = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if "chaoxing.com" not in str(row.get("domain") or ""):
            continue
        name, value = str(row.get("name") or ""), row.get("value")
        if name and isinstance(value, str):
            picked.append({"name": name, "value": value})
    return picked


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://mooc1.chaoxing.com/")
    parser.add_argument("--port", type=int, default=9334)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--browser", default="chrome", choices=("chrome", "edge"))
    parser.add_argument("--profile", default="build/xxt-profile")
    parser.add_argument("--out", default="build/xuexitong-cookie.txt")
    args = parser.parse_args()

    exe = browser_exe(args.browser)
    if exe is None:
        print("[fail] BROWSER_NOT_INSTALLED", flush=True)
        return 3
    start(ROOT / args.profile, args.url, args.port, exe)
    print("[open] " + args.browser + " on port " + str(args.port) + ", profile " + args.profile, flush=True)
    print("[wait] 请在打开的浏览器窗口里完成学习通登录（扫码 / 短信 / 密码都可）", flush=True)

    deadline = time.monotonic() + max(30.0, args.timeout)
    last = ""
    while time.monotonic() < deadline:
        for target in cdp.page_targets(args.port):
            if "chaoxing.com" not in target.url:
                continue
            try:
                with cdp.Connection(target.websocket_url, timeout=20.0) as connection:
                    rows = cookies_of(connection)
            except cdp.CDPError:
                continue
            header = "; ".join(row["name"] + "=" + row["value"] for row in rows)
            if not header or header == last:
                continue
            last = header
            names = sorted({row["name"] for row in rows})
            print("[cookies] " + str(len(names)) + " names: " + ", ".join(names), flush=True)
            if all(need in names for need in REQUIRED) and any(m in names for m in SESSION_MARKERS):
                path = ROOT / args.out
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(header, encoding="utf-8")
                digest = hashlib.sha256(header.encode("utf-8")).hexdigest()[:12]
                print("[saved] " + str(path) + " length=" + str(len(header)) + " sha256=" + digest, flush=True)
                return 0
        time.sleep(1.0)
    print("[fail] LOGIN_TIMEOUT", flush=True)
    return 4


if __name__ == "__main__":
    raise SystemExit(main())
