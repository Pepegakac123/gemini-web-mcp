from src import _cookie_profile as cp
from src.cookie_manager import CookieManager


def test_profile_mode_default_and_opt_out(monkeypatch):
    monkeypatch.delenv("GEMINI_COOKIE_SOURCE", raising=False)
    assert cp.profile_mode()
    monkeypatch.setenv("GEMINI_COOKIE_SOURCE", "browser")
    assert not cp.profile_mode()


def test_missing_profile_never_falls_back_to_browser(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_COOKIE_SOURCE", raising=False)
    monkeypatch.setenv("GEMINI_WEB_MCP_PROFILE", str(tmp_path / "nope"))
    reasons: set[str] = set()
    assert CookieManager._read_browser_candidates("chrome", None, reasons) == []
    assert "BROWSER_COOKIE_NOT_FOUND" in reasons


def test_profile_cookies_returned(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_COOKIE_SOURCE", raising=False)
    monkeypatch.setenv("GEMINI_WEB_MCP_PROFILE", str(tmp_path))

    async def fake_fetch(_profile):
        return {"__Secure-1PSID": "x", "NID": "y"}

    monkeypatch.setattr(cp, "_fetch", fake_fetch)
    got = CookieManager._read_browser_candidates("chrome", None)
    assert got == [("profile", {"__Secure-1PSID": "x", "NID": "y"})]
    assert CookieManager._read_browser_candidates("firefox", None) == []


def test_chrome_real_pipe_empty_profile(tmp_path, monkeypatch):
    """Real Chromium over the DevTools pipe: an empty profile yields no cookies."""
    import shutil
    import pytest
    if not (shutil.which("chromium") or shutil.which("google-chrome")):
        pytest.skip("no Chrome")
    monkeypatch.setenv("GEMINI_WEB_MCP_PROFILE", str(tmp_path))
    assert cp._run(lambda: cp._fetch(tmp_path)) == {}


def _call_ask(arguments):
    import asyncio
    from mcp import Client
    from src.surfaces import function

    async def run():
        async with Client(function.mcp, mode="auto", cache=None) as client:
            return await client.call_tool("ask-gemini", arguments)
    return asyncio.run(run())


def _ui_env(monkeypatch):
    from unittest.mock import AsyncMock
    from src.surfaces import assist
    monkeypatch.delenv("GEMINI_COOKIE_SOURCE", raising=False)
    monkeypatch.delenv("GEMINI_TRANSPORT", raising=False)
    http = AsyncMock(side_effect=AssertionError("HTTP transport must not run"))
    monkeypatch.setattr(assist._chat_service, "generate_stream", http)
    return http


def test_ask_gemini_uses_ui_transport_and_never_http(monkeypatch):
    from unittest.mock import AsyncMock
    from src.infrastructure.ui_chat_browser import UiReply
    http = _ui_env(monkeypatch)
    ui = AsyncMock(return_value=UiReply("ui answer", None))
    monkeypatch.setattr("src.infrastructure.ui_chat_browser.ask_via_ui", ui)
    result = _call_ask({"prompt": "hi"})
    assert result.content[0].text == "ui answer"
    assert ui.await_args.kwargs == {"temporary": True, "files": [], "session_id": None,
                                    "model": "hydrogen", "thinking": "medium"}
    http.assert_not_awaited()


def test_ask_gemini_ui_session_saves_chat_and_returns_handle(monkeypatch):
    from unittest.mock import AsyncMock
    from src.infrastructure.ui_chat_browser import UiReply
    _ui_env(monkeypatch)
    ui = AsyncMock(return_value=UiReply("hello", "ea1dbc94a636d773"))
    monkeypatch.setattr("src.infrastructure.ui_chat_browser.ask_via_ui", ui)
    started = _call_ask({"prompt": "hi", "start_session": True})
    assert started.content[0].text.endswith("Session handle: ea1dbc94a636d773")
    assert ui.await_args.kwargs["temporary"] is False
    _call_ask({"prompt": "more", "session_id": "ea1dbc94a636d773"})
    assert ui.await_args.kwargs["session_id"] == "ea1dbc94a636d773"
    assert ui.await_args.kwargs["model"] is None  # a session inherits its model


def test_ask_gemini_ui_attaches_files_and_inlines_text(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from src.infrastructure.ui_chat_browser import UiReply
    _ui_env(monkeypatch)
    note = tmp_path / "note.txt"
    note.write_text("x")
    ui = AsyncMock(return_value=UiReply("ok", None))
    monkeypatch.setattr("src.infrastructure.ui_chat_browser.ask_via_ui", ui)
    _call_ask({"prompt": "read", "inputs": [str(note), "https://example.com/page"]})
    assert ui.await_args.kwargs["files"] == [str(note)]
    assert "https://example.com/page" in ui.await_args.args[0]


def test_ask_gemini_ui_rejects_notebooks_instead_of_falling_back(monkeypatch):
    _ui_env(monkeypatch)
    result = _call_ask({"prompt": "hi", "notebook_ids": ["notebooks/x"]})
    assert "Notebooks are not available over the UI transport" in result.content[0].text


def _call_research(arguments):
    import asyncio
    from mcp import Client
    from src.surfaces import function

    async def run():
        async with Client(function.mcp, mode="auto", cache=None) as client:
            return await client.call_tool("run-research", arguments)
    return asyncio.run(run())


def test_research_ui_start_and_status(monkeypatch):
    from unittest.mock import AsyncMock
    from src.infrastructure.ui_chat_browser import UiResearch
    _ui_env(monkeypatch)
    start = AsyncMock(return_value="ea1dbc94a636d773")
    status = AsyncMock(return_value=UiResearch("finished", "the report"))
    monkeypatch.setattr("src.infrastructure.ui_chat_browser.start_research", start)
    monkeypatch.setattr("src.infrastructure.ui_chat_browser.research_status", status)
    started = _call_research({"query": "topic"})
    assert "ui-research:ea1dbc94a636d773" in started.content[0].text
    done = _call_research({"operation_id": "ui-research:ea1dbc94a636d773"})
    assert "finished" in done.content[0].text and "the report" in done.content[0].text
    assert status.await_args.args[0] == "ea1dbc94a636d773"
