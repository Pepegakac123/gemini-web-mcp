"""Chat through the real gemini.google.com UI in the dedicated Chrome profile.

No cookies leave Chrome and no private HTTP endpoint is called: the prompt is typed
into the composer and sent with Enter, and the reply is read from the page DOM.
Selectors avoid localized labels (the UI language follows the account).
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from .._cookie_profile import profile_dir
from .task_approval_browser import TaskApprovalBrowserUnavailable, _chrome_executable, _open_browser

_APP_URL = "https://gemini.google.com/app"
_POLL = 1.0
_EDITOR_TIMEOUT = 45.0
_START_TIMEOUT = 30.0
_lock = asyncio.Lock()  # one Chrome per profile at a time

# Returns the reply once Gemini has finished (action bar rendered, spinner gone).
_STATE_JS = """(() => {
  const done = document.querySelector('model-response:last-of-type message-actions');
  const pending = document.querySelector('pending-response');
  const body = document.querySelector('model-response:last-of-type message-content');
  return JSON.stringify({done: !!done && !pending, started: !!(pending || body), text: body ? body.innerText : ''});
})()"""


async def _eval(pipe: Any, session: str, expression: str) -> Any:
    reply = await pipe.call("Runtime.evaluate", {
        "expression": expression, "returnByValue": True, "awaitPromise": True,
    }, session=session)
    if "exceptionDetails" in reply:
        raise TaskApprovalBrowserUnavailable("The Gemini page returned an unverified result.")
    return reply["result"].get("value")


async def _wait_for(pipe: Any, session: str, expression: str, timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = await _eval(pipe, session, expression)
        if value:
            return value
        await asyncio.sleep(_POLL)
    raise TaskApprovalBrowserUnavailable(f"Timed out waiting for {what}.")


async def ask_via_ui(prompt: str, *, temporary: bool = True, timeout: float = 300.0) -> str:
    """Send one prompt in a fresh chat and return Gemini's reply text.

    temporary=True opens Gemini's Temporary Chat first (nothing saved to history).
    """
    async with _lock:
        profile = profile_dir()
        if not profile.is_dir():
            raise TaskApprovalBrowserUnavailable("No Gemini profile. Run `gemini-mcp-login` first.")
        async with _open_browser(_chrome_executable(), profile_dir=str(profile)) as pipe:
            cookies = (await pipe.call("Storage.getCookies"))["cookies"]
            if not any(c.get("name") == "__Secure-1PSID" for c in cookies):
                raise TaskApprovalBrowserUnavailable("Not signed in. Run `gemini-mcp-login` first.")
            target = await pipe.call("Target.createTarget", {"url": _APP_URL})
            attached = await pipe.call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
            session = attached["sessionId"]
            await _wait_for(pipe, session, "!!document.querySelector('.ql-editor')", _EDITOR_TIMEOUT, "the composer")
            if temporary:
                clicked = await _eval(pipe, session,
                                      "(() => { const b = document.querySelector('temp-chat-button button'); "
                                      "if (b) b.click(); return !!b })()")
                if not clicked:
                    raise TaskApprovalBrowserUnavailable("Temporary Chat control not found; refusing to save history.")
                await asyncio.sleep(1.5)
                await _wait_for(pipe, session, "!!document.querySelector('.ql-editor')", _EDITOR_TIMEOUT, "the composer")
            await _eval(pipe, session, "document.querySelector('.ql-editor').focus()")
            await pipe.call("Input.insertText", {"text": prompt}, session=session)
            for kind in ("keyDown", "keyUp"):
                await pipe.call("Input.dispatchKeyEvent", {
                    "type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
                    "text": "\r" if kind == "keyDown" else "",
                }, session=session)
            state = json.loads(await _wait_for(
                pipe, session, f"(() => {{ const s = {_STATE_JS}; return JSON.parse(s).started ? s : '' }})()",
                _START_TIMEOUT, "Gemini to start answering"))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                state = json.loads(await _eval(pipe, session, _STATE_JS))
                if state["done"] and state["text"].strip():
                    return state["text"].strip()
                await asyncio.sleep(_POLL)
            raise TaskApprovalBrowserUnavailable("Gemini did not finish answering in time.")
