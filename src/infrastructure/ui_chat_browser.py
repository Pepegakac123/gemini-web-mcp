"""Chat through the real gemini.google.com UI in the dedicated Chrome profile.

No cookies leave Chrome and no private HTTP endpoint is called: the prompt is typed
into the composer and sent with Enter, and the reply is read from the page DOM.
Selectors avoid localized labels (the UI language follows the account).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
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
        logger.debug("Gemini page script failed: %s", str(reply["exceptionDetails"])[:300])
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
    await _wait_for(pipe, session, "!!document.querySelector('bard-mode-switcher button')", 20, "the mode picker button")
    await asyncio.sleep(1)  # the toolbar re-renders right after it appears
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


_IMAGE_VIDEO_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif", ".mp4", ".mov", ".webm", ".avi"})
_SESSION_ID = re.compile(r"^[a-f0-9]{16}$")
_MAX_FILES = 10
# Hidden upload inputs: documents/code live in images-files-uploader; images and video in the other one.
_DOC_INPUT = "images-files-uploader input[type=file]"
_MEDIA_INPUT = 'input[type="file"][accept="image/*,video/*"]'
_ATTACHMENTS_READY = ("(n => { const a = document.querySelectorAll('input-area-v2 gem-attachment');"
                      " return a.length === n && ![...a].some(e => e.querySelector('mat-spinner')) })")


@dataclass(frozen=True)
class UiReply:
    text: str
    session_id: str | None  # chat id from /app/<id>; None for a temporary chat


@asynccontextmanager
async def _chat_page(session_id: str | None = None) -> AsyncIterator[tuple[Any, str]]:
    """Open Gemini (or an existing chat) in the dedicated profile, signed in, desktop layout."""
    if session_id is not None and not _SESSION_ID.match(session_id):
        raise TaskApprovalBrowserUnavailable("Invalid session id for the UI transport.")
    async with _lock:
        profile = profile_dir()
        if not profile.is_dir():
            raise TaskApprovalBrowserUnavailable("No Gemini profile. Run `gemini-mcp-login` first.")
        async with _open_browser(_chrome_executable(), profile_dir=str(profile)) as pipe:
            cookies = (await pipe.call("Storage.getCookies"))["cookies"]
            if not any(c.get("name") == "__Secure-1PSID" for c in cookies):
                raise TaskApprovalBrowserUnavailable("Not signed in. Run `gemini-mcp-login` first.")
            url = f"{_APP_URL}/{session_id}" if session_id else _APP_URL
            target = await pipe.call("Target.createTarget", {"url": url})
            attached = await pipe.call("Target.attachToTarget", {"targetId": target["targetId"], "flatten": True})
            session = attached["sessionId"]
            # Desktop layout: the compact one hides parts of the composer toolbar.
            await pipe.call("Emulation.setDeviceMetricsOverride", {
                "width": 1400, "height": 900, "deviceScaleFactor": 1, "mobile": False}, session=session)
            await _wait_for(pipe, session, "!!document.querySelector('.ql-editor')", _EDITOR_TIMEOUT, "the composer")
            if session_id is not None:
                path = await _eval(pipe, session, "location.pathname")
                if path != f"/app/{session_id}":
                    raise TaskApprovalBrowserUnavailable("Session not found (Gemini did not open that chat).")
            yield pipe, session


async def _enable_temporary(pipe: Any, session: str) -> None:
    clicked = await _eval(pipe, session, "(() => { const b = document.querySelector('temp-chat-button button'); "
                                         "if (b) b.click(); return !!b })()")
    if not clicked:
        raise TaskApprovalBrowserUnavailable("Temporary Chat control not found; refusing to save history.")
    await asyncio.sleep(1.5)
    await _wait_for(pipe, session, "!!document.querySelector('.ql-editor')", _EDITOR_TIMEOUT, "the composer")


async def _attach_files(pipe: Any, session: str, files: Sequence[str]) -> None:
    if len(files) > _MAX_FILES:
        raise TaskApprovalBrowserUnavailable(f"At most {_MAX_FILES} files per message.")
    await pipe.call("DOM.enable", session=session)
    root = (await pipe.call("DOM.getDocument", {"depth": 0}, session=session))["root"]["nodeId"]
    for path in files:
        if not Path(path).is_file():
            raise TaskApprovalBrowserUnavailable("An attached file does not exist.")
    groups = {_MEDIA_INPUT: [f for f in files if Path(f).suffix.lower() in _IMAGE_VIDEO_EXTS]}
    groups[_DOC_INPUT] = [f for f in files if f not in groups[_MEDIA_INPUT]]
    for selector, group in groups.items():
        if not group:
            continue
        node = (await pipe.call("DOM.querySelector", {"nodeId": root, "selector": selector}, session=session))
        if not node.get("nodeId"):
            raise TaskApprovalBrowserUnavailable("The Gemini upload control was not found.")
        await pipe.call("DOM.setFileInputFiles", {"nodeId": node["nodeId"], "files": group}, session=session)
    await _wait_for(pipe, session, f"{_ATTACHMENTS_READY}({len(files)})", 120, "the attachments to upload")


async def _send_prompt(pipe: Any, session: str, prompt: str) -> int:
    """Type the prompt, press Enter, return how many replies existed before sending."""
    await _eval(pipe, session, "document.querySelector('.ql-editor').focus()")
    await pipe.call("Input.insertText", {"text": prompt}, session=session)
    before = await _eval(pipe, session, "document.querySelectorAll('model-response').length")
    for kind in ("keyDown", "keyUp"):
        await pipe.call("Input.dispatchKeyEvent", {
            "type": kind, "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13,
            "text": "\r" if kind == "keyDown" else "",
        }, session=session)
    await _wait_for(pipe, session, f"(() => {{ const s = {_STATE_JS}({before}); return JSON.parse(s).started ? s : '' }})()",
                    _START_TIMEOUT, "Gemini to start answering")
    return before


async def _read_reply(pipe: Any, session: str, before: int, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = json.loads(await _eval(pipe, session, f"{_STATE_JS}({before})"))
        if state["done"] and state["text"].strip():
            return state["text"].strip()
        await asyncio.sleep(_POLL)
    raise TaskApprovalBrowserUnavailable("Gemini did not finish answering in time.")


async def _session_id_of(pipe: Any, session: str) -> str | None:
    match = re.fullmatch(r"/app/([a-f0-9]{16})", await _eval(pipe, session, "location.pathname"))
    return match.group(1) if match else None


async def ask_via_ui(
    prompt: str, *, temporary: bool = True, timeout: float = 300.0,
    model: str | None = None, thinking: str | None = None,
    session_id: str | None = None, files: Sequence[str] = (),
) -> UiReply:
    """Send one prompt and return Gemini's reply.

    - Fresh chat (session_id None): temporary=True uses Temporary Chat (nothing saved, no session id);
      temporary=False saves the chat and returns its id so a later call can continue it.
    - session_id: reopen that saved chat and continue it; model/thinking are inherited from the chat.
    - files: local paths uploaded with the prompt.
    """
    if session_id is not None and temporary:
        temporary = False  # only a saved chat can be reopened
    async with _chat_page(session_id) as (pipe, session):
        if session_id is None:
            if temporary:
                await _enable_temporary(pipe, session)
            await _select_mode(pipe, session, model, thinking)
        if files:
            await _attach_files(pipe, session, files)
        before = await _send_prompt(pipe, session, prompt)
        text = await _read_reply(pipe, session, before, timeout)
        new_id = await _session_id_of(pipe, session)
        if temporary and new_id is not None:
            logger.warning("Temporary Chat was requested but the chat has its own URL (%s).", new_id)
        return UiReply(text=text, session_id=new_id if not temporary else None)


_TOOLS_BUTTON = ("[...document.querySelectorAll('input-area-v2 button')]"
                 ".find(b => /narzędzia|tools/i.test(b.getAttribute('aria-label') || ''))")
_PLAN_WIDGET = "document.querySelector('deep-research-confirmation-widget')"


async def _hover(pipe: Any, session: str, element_js: str) -> None:
    point = await _eval(pipe, session, f"(() => {{ const b = ({element_js}).getBoundingClientRect(); "
                                       "return {x: b.x + b.width / 2, y: b.y + b.height / 2} })()")
    for dx in (-20, -5, 0, 3):  # submenus open on pointer movement, not on click
        await pipe.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point["x"] + dx, "y": point["y"]},
                        session=session)


async def start_research(query: str, *, model: str | None = None, thinking: str | None = None,
                         plan_timeout: float = 180.0) -> str:
    """Start Deep Research and return the chat id; the report is read later with `research_status`.

    Drives: Tools > More tools > Deep Research, send the query, wait for Gemini's plan, press Start.
    """
    async with _chat_page() as (pipe, session):
        await _select_mode(pipe, session, model, thinking)
        await _wait_for(pipe, session, f"!!({_TOOLS_BUTTON})", 20, "the tools button")
        more = "[...document.querySelectorAll('[role=menuitem]')].filter(e => e.innerText.trim()).pop()"
        item = "[...document.querySelectorAll('[role^=menuitem]')].find(e => /Deep Research/.test(e.innerText))"
        chip = ("[...document.querySelectorAll('input-area-v2 *')].some(e => /Deep Research/.test(e.innerText || '')"
                " && e.children.length < 3 && !e.closest('[role^=menu], simplified-input-menu'))")
        for _ in range(3):  # menus animate; pace the steps and verify the mode actually turned on
            await _click(pipe, session, _TOOLS_BUTTON)
            await asyncio.sleep(1.5)
            await _wait_for(pipe, session, f"!!({more})", 10, "the tools menu")
            await _hover(pipe, session, more)
            await asyncio.sleep(1.5)
            await _wait_for(pipe, session, f"!!({item})", 10, "the Deep Research entry")
            await _click(pipe, session, item)
            await asyncio.sleep(1.5)
            if await _eval(pipe, session, chip):
                break
        else:
            raise TaskApprovalBrowserUnavailable("Deep Research mode could not be enabled.")
        before = await _send_prompt(pipe, session, query)
        await _wait_for(pipe, session, f"!!({_PLAN_WIDGET}) && document.querySelectorAll('model-response').length > {before}",
                        plan_timeout, "the research plan")
        # Widget buttons: details, edit plan, start. Start is last; its label is not stable across locales.
        await _wait_for(pipe, session, f"{_PLAN_WIDGET}.querySelectorAll('button').length >= 2", 20, "the plan buttons")
        await _click(pipe, session, f"[...{_PLAN_WIDGET}.querySelectorAll('button')].pop()")
        await asyncio.sleep(3)
        chat = await _session_id_of(pipe, session)
        if chat is None:
            raise TaskApprovalBrowserUnavailable("Deep Research started but its chat id was not observed.")
        return chat


@dataclass(frozen=True)
class UiResearch:
    state: str  # "running" | "awaiting_start" | "finished" (finished is inferred: no spinner, no plan widget)
    text: str


async def research_status(chat_id: str, *, wait_seconds: float = 0.0) -> UiResearch:
    """Reopen a research chat and report its state; optionally wait up to `wait_seconds` for it to finish."""
    js = """(() => { const all = document.querySelectorAll('model-response'); const last = all[all.length - 1];
      return JSON.stringify({n: all.length, pending: !!document.querySelector('pending-response'),
        plan: !!(last && last.querySelector('deep-research-confirmation-widget')),
        actions: !!(last && last.querySelector('message-actions')),
        text: last ? (last.querySelector('message-content') || last).innerText : ''}) })()"""
    deadline = time.monotonic() + wait_seconds
    while True:
        async with _chat_page(chat_id) as (pipe, session):
            await asyncio.sleep(3)  # the chat renders after the composer
            data = json.loads(await _eval(pipe, session, js))
        if data["pending"] or not data["n"]:
            state = "running"
        elif data["plan"]:
            state = "awaiting_start"
        else:
            state = "finished" if data["actions"] else "running"
        if state != "running" or time.monotonic() >= deadline:
            return UiResearch(state=state, text=data["text"].strip())
        await asyncio.sleep(20)
