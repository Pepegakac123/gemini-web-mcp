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
