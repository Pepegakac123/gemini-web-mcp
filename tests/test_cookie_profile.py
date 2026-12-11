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


def test_ask_gemini_uses_ui_transport_and_never_http(monkeypatch):
    from unittest.mock import AsyncMock
    from src.surfaces import assist
    monkeypatch.delenv("GEMINI_COOKIE_SOURCE", raising=False)
    monkeypatch.delenv("GEMINI_TRANSPORT", raising=False)
    ui = AsyncMock(return_value="ui answer")
    http = AsyncMock(side_effect=AssertionError("HTTP transport must not run"))
    monkeypatch.setattr("src.infrastructure.ui_chat_browser.ask_via_ui", ui)
    monkeypatch.setattr(assist._chat_service, "generate_stream", http)
    result = _call_ask({"prompt": "hi"})
    assert result.content[0].text == "ui answer"
    assert ui.await_args.kwargs == {"temporary": True, "model": "hydrogen", "thinking": "medium"}
    http.assert_not_awaited()


def test_ask_gemini_ui_rejects_sessions_instead_of_falling_back(monkeypatch):
    monkeypatch.delenv("GEMINI_COOKIE_SOURCE", raising=False)
    result = _call_ask({"prompt": "hi", "start_session": True})
    assert "UI transport supports plain single-turn" in result.content[0].text
