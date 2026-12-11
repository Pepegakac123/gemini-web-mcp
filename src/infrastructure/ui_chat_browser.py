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

import logging

from .._cookie_profile import profile_dir
from .task_approval_browser import TaskApprovalBrowserUnavailable, _chrome_executable, _open_browser

logger = logging.getLogger(__name__)
_APP_URL = "https://gemini.google.com/app"
_POLL = 1.0
_EDITOR_TIMEOUT = 45.0
_START_TIMEOUT = 30.0
_lock = asyncio.Lock()  # one Chrome per profile at a time

# Reply state for the response that appeared after `before` replies existed (guards against stale replies).
_STATE_JS = """((before) => {
  const all = document.querySelectorAll('model-response');
  const last = all[all.length - 1];
  const fresh = all.length > before;
  const pending = !!document.querySelector('pending-response');
  const done = fresh && !pending && !!last.querySelector('message-actions');
  const body = fresh && last.querySelector('message-content');
  return JSON.stringify({done, started: fresh || pending, text: body ? body.innerText : ''});
})"""


async def _eval(pipe: Any, session: str, expression: str) -> Any:
    reply = await pipe.call("Runtime.evaluate", {
        "expression": expression, "returnByValue": True, "awaitPromise": True,
    }, session=session)
    if "exceptionDetails" in reply:
        raise TaskApprovalBrowserUnavailable("The Gemini page returned an unverified result.")
    return reply["result"].get("value")


async def _click(pipe: Any, session: str, element_js: str) -> None:
    """Real mouse click at the centre of the element returned by `element_js`."""
    point = await _eval(pipe, session, f"(() => {{ const b = ({element_js}).getBoundingClientRect(); "
                                       "return {x: b.x + b.width / 2, y: b.y + b.height / 2} })()")
    await pipe.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point}, session=session)
    for kind, buttons in (("mousePressed", 1), ("mouseReleased", 0)):
        await pipe.call("Input.dispatchMouseEvent", {
            "type": kind, **point, "button": "left", "buttons": buttons, "clickCount": 1}, session=session)


# Mode picker radios are ordered Auto, Hydrogen, Neon, Carbon, then (submenu) the three thinking levels.
_MODEL_INDEX = {"auto": 0, "hydrogen": 1, "neon": 2, "carbon": 3}
_THINKING_INDEX = {"low": 4, "medium": 5, "high": 6}
_RADIOS = "[...document.querySelectorAll('[role=menuitemradio]')]"


async def _open_picker(pipe: Any, session: str) -> None:
    """The picker button toggles, so click only while the radios are absent."""
    for _ in range(4):
        if await _eval(pipe, session, f"{_RADIOS}.length >= 4"):
            return
        await _click(pipe, session, "document.querySelector('bard-mode-switcher button')")
        await asyncio.sleep(1.5)
    raise TaskApprovalBrowserUnavailable("Timed out waiting for the mode picker.")


async def _select_mode(pipe: Any, session: str, model: str | None, thinking: str | None) -> None:
    """Pick model and thinking level in the mode picker (labels are localized, order is not)."""
    if model not in (None, *_MODEL_INDEX) or thinking not in (None, *_THINKING_INDEX):
        raise TaskApprovalBrowserUnavailable("Unsupported model or thinking level for the UI transport.")
    if model is not None:
        await _open_picker(pipe, session)
        await _click(pipe, session, f"{_RADIOS}[{_MODEL_INDEX[model]}]")  # picking closes the menu
        await asyncio.sleep(1)
    if thinking is not None:
        await _open_picker(pipe, session)
        # The thinking submenu is the last plain menuitem with text; it opens on click.
        await _click(pipe, session, "[...document.querySelectorAll('[role=menuitem]')]"
                                    ".filter(e => e.innerText.trim()).pop()")
        await _wait_for(pipe, session, f"{_RADIOS}.length >= 7", 10, "the thinking levels")
        await _click(pipe, session, f"{_RADIOS}[{_THINKING_INDEX[thinking]}]")
        await asyncio.sleep(1)


async def _wait_for(pipe: Any, session: str, expression: str, timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = await _eval(pipe, session, expression)
        if value:
            return value
        await asyncio.sleep(_POLL)
    raise TaskApprovalBrowserUnavailable(f"Timed out waiting for {what}.")


async def ask_via_ui(
    prompt: str, *, temporary: bool = True, timeout: float = 300.0,
    model: str | None = None, thinking: str | None = None,
) -> str:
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
            # Desktop layout: the compact one hides parts of the composer toolbar.
            await pipe.call("Emulation.setDeviceMetricsOverride", {
                "width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=session)
            await _wait_for(pipe, session, "!!document.querySelector('.ql-editor')", _EDITOR_TIMEOUT, "the composer")
            if temporary:
                clicked = await _eval(pipe, session,
                                      "(() => { const b = document.querySelector('temp-chat-button button'); "
                                      "if (b) b.click(); return !!b })()")
                if not clicked:
                    raise TaskApprovalBrowserUnavailable("Temporary Chat control not found; refusing to save history.")
                await asyncio.sleep(1.5)
                await _wait_for(pipe, session, "!!document.querySelector('.ql-editor')", _EDITOR_TIMEOUT, "the composer")
            await _select_mode(pipe, session, model, thinking)
            await _eval(pipe, session, "document.querySelector('.ql-editor').focus()")
            await pipe.call("Input.insertText", {"text": prompt}, session=session)
            before = await _eval(pipe, session, "document.querySelectorAll('model-response').length")
            for kind in ("keyDown", "keyUp"):
                await pipe.call("Input.dispatchKeyEvent", {
                    "type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
                    "text": "\r" if kind == "keyDown" else "",
                }, session=session)
            state = json.loads(await _wait_for(
                pipe, session, f"(() => {{ const s = {_STATE_JS}({before}); return JSON.parse(s).started ? s : '' }})()",
                _START_TIMEOUT, "Gemini to start answering"))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                state = json.loads(await _eval(pipe, session, f"{_STATE_JS}({before})"))
                if state["done"] and state["text"].strip():
                    path = await _eval(pipe, session, "location.pathname")
                    logger.info("ui chat finished path=%s temporary=%s", path, temporary)
                    if temporary and path != "/app":  # a saved chat navigates to /app/<id>
                        logger.warning("Temporary Chat was requested but the chat has its own URL (%s).", path)
                    return state["text"].strip()
                await asyncio.sleep(_POLL)
            raise TaskApprovalBrowserUnavailable("Gemini did not finish answering in time.")
