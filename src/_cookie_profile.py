"""Dedicated Chrome profile cookie source (safer than reading the everyday browser).

Log in once with `gemini-mcp-login`; cookies are then read from that separate
profile through Chrome itself over a DevTools pipe. Set GEMINI_COOKIE_SOURCE=browser
to restore the legacy browser_cookie3 extraction from the everyday browser.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path

from .infrastructure.task_approval_browser import (
    TaskApprovalBrowserUnavailable, _chrome_executable, _open_browser,
)

_READ_TIMEOUT = 30.0


def profile_mode() -> bool:
    return os.getenv("GEMINI_COOKIE_SOURCE", "profile").strip().lower() != "browser"


def ui_transport() -> bool:
    """Profile mode talks to Gemini through its real UI unless GEMINI_TRANSPORT=http."""
    return profile_mode() and os.getenv("GEMINI_TRANSPORT", "ui").strip().lower() != "http"


def profile_dir() -> Path:
    configured = os.getenv("GEMINI_WEB_MCP_PROFILE", "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".gemini-web-mcp" / "chrome-profile"


async def _fetch(profile: Path) -> dict[str, str]:
    async with _open_browser(_chrome_executable(), profile_dir=str(profile)) as pipe:
        result = await asyncio.wait_for(pipe.call("Storage.getCookies"), _READ_TIMEOUT)
    # Chrome returns every cookie in the profile; keep only Google's.
    return {c["name"]: c["value"] for c in result.get("cookies", [])
            if str(c.get("domain", "")).lstrip(".").endswith("google.com")}


def _run(coro_factory):
    """Run a coroutine from sync code, even when the caller's thread has a running loop."""
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = asyncio.run(coro_factory())
        except BaseException as error:  # re-raised in the caller's thread
            box["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box["value"]


def read_profile_candidates(
    browser: str, reasons: set[str] | None, *, require_psid: bool = True,
) -> list[tuple[str, dict[str, str]]]:
    reasons = reasons if reasons is not None else set()
    if browser != "chrome":  # one dedicated profile; skip the fallback-browser loop
        return []
    profile = profile_dir()
    if not profile.is_dir():
        reasons.add("BROWSER_COOKIE_NOT_FOUND")
        return []
    try:
        cookies = _run(lambda: _fetch(profile))
    except (TaskApprovalBrowserUnavailable, OSError, asyncio.TimeoutError):
        reasons.add("BROWSER_COOKIE_ACCESS_DENIED")  # e.g. profile locked by a running login window
        return []
    if require_psid and not cookies.get("__Secure-1PSID"):
        reasons.add("BROWSER_COOKIE_NOT_FOUND")
        return []
    return [("profile", cookies)] if cookies else []


def login() -> int:
    """Open the dedicated profile in a normal window so the user can sign in by hand."""
    profile = profile_dir()
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    print(f"Sign in to Google at gemini.google.com, then close the window.\nProfile: {profile}")
    return subprocess.call([_chrome_executable(), f"--user-data-dir={profile}", "--no-first-run",
                            "https://gemini.google.com/"])


def main() -> None:
    sys.exit(login())
