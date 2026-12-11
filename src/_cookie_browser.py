"""Browser profile discovery and cookie extraction helpers for _cookie_manager_cls()."""

import json
import logging
import sys
import time
from pathlib import Path
from typing import Dict, Optional



logger = logging.getLogger(__name__)
from ._cookie_types import (  # noqa: E402
    BrowserCookieDiscovery as BrowserCookieDiscovery,
    CookieData as CookieData,
    CookieStatus as CookieStatus,
    _BROWSER_COOKIE_ACCESS_LOCK as _BROWSER_COOKIE_ACCESS_LOCK,
    _BrowserCookieAccessTimeout as _BrowserCookieAccessTimeout,
    _GEMINI_HOST as _GEMINI_HOST,
    _GEMINI_HOST_COOKIES as _GEMINI_HOST_COOKIES,
    _GEMINI_SECURE_SESSION_COOKIE as _GEMINI_SECURE_SESSION_COOKIE,
    _GEMINI_SESSION_COOKIE as _GEMINI_SESSION_COOKIE,
    _GOOGLE_ACCOUNTS_COOKIE as _GOOGLE_ACCOUNTS_COOKIE,
    _GOOGLE_ACCOUNTS_HOST as _GOOGLE_ACCOUNTS_HOST,
    _GOOGLE_CHALLENGE_COOKIE as _GOOGLE_CHALLENGE_COOKIE,
    _SUPPORTED_BROWSERS as _SUPPORTED_BROWSERS,
    _bounded_macos_keychain_reader as _bounded_macos_keychain_reader,
    _browser_cookie_timeout_seconds as _browser_cookie_timeout_seconds,
    gemini_cookie_jar as gemini_cookie_jar,
)



def _cookie_manager_cls():
    from .cookie_manager import CookieManager
    return CookieManager

class _CookieBrowserMixin:
    @staticmethod
    def get_cookies_from_browser(
        browser: str = "chrome",
        profile: str = "",
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, str]:
        """Compatibility adapter. A named profile is a local extraction only."""
        if not profile:
            return _cookie_manager_cls().discover_browser_cookies(browser, timeout_seconds=timeout_seconds).cookies
        try:
            candidates = _cookie_manager_cls()._read_browser_candidates(browser, timeout_seconds)
        except (Exception, _BrowserCookieAccessTimeout):
            return {}
        return _cookie_manager_cls()._select_named_cookie_candidate(candidates, profile)

    @staticmethod
    def discover_browser_cookies(
        browser: str = "chrome",
        profile: str = "",
        *,
        expected_psid: str | None = None,
        timeout_seconds: float | None = None,
    ) -> BrowserCookieDiscovery:
        """Find a locally readable browser Cookie that authenticates to Gemini."""
        try:
            import browser_cookie3  # noqa: F401 - distinguishes unavailable browser support
        except ImportError:
            return BrowserCookieDiscovery(reason="BROWSER_COOKIE_DEPENDENCY_MISSING")

        if browser not in _SUPPORTED_BROWSERS:
            return BrowserCookieDiscovery(reason="BROWSER_COOKIE_NOT_FOUND")
        if browser == "safari" and sys.platform != "darwin":
            return BrowserCookieDiscovery(reason="BROWSER_COOKIE_NOT_FOUND")
        if profile:
            attempt_browsers = [browser]
        else:
            fallback_browsers = [
                name for name in _SUPPORTED_BROWSERS
                if name != browser and (name != "safari" or sys.platform == "darwin")
            ]
            attempt_browsers = [browser, *fallback_browsers]
        reasons: set[str] = set()
        for attempt_browser in attempt_browsers:
            browser_reasons: set[str] = set()
            try:
                candidates = _cookie_manager_cls()._read_browser_candidates(attempt_browser, timeout_seconds, browser_reasons)
            except _BrowserCookieAccessTimeout:
                reasons.add("BROWSER_COOKIE_ACCESS_TIMEOUT")
                break
            except PermissionError:
                reasons.add("BROWSER_COOKIE_ACCESS_DENIED")
                continue
            except Exception as error:
                logger.debug("Browser Cookie read failed browser=%s error_type=%s", attempt_browser, type(error).__name__)
                continue
            finally:
                reasons.update(browser_reasons)

            candidates = [(name, jar) for name, jar in candidates
                          if jar.get("__Secure-1PSID") and (not profile or name.casefold() == profile.strip().casefold())]
            if expected_psid is not None:
                matching = [(name, jar) for name, jar in candidates if jar["__Secure-1PSID"] == expected_psid]
                if candidates and not matching:
                    reasons.add("BROWSER_COOKIE_ACCOUNT_MISMATCH")
                candidates = matching
            if not candidates:
                continue

            # The generic library reader can return the same jar as a named
            # profile. Prefer the named profile so the diagnostic is precise.
            named = [jar for name, jar in candidates if name != "auto"]
            sources = [(f"browser_{attempt_browser}" + (f":{name}" if name != "auto" else ""), jar)
                       for name, jar in candidates if name != "auto" or jar not in named]
            result = _cookie_manager_cls()._validate_browser_candidates(sources)
            if result.reason == "BROWSER_COOKIE_RATE_LIMITED":
                return result
            if result.cookies:
                return result
            if result.reason:
                reasons.add(result.reason)

        for reason in ("BROWSER_COOKIE_ACCESS_TIMEOUT", "BROWSER_COOKIE_AUTH_UNVERIFIED", "BROWSER_COOKIE_AUTH_REJECTED",
                       "BROWSER_COOKIE_ACCESS_DENIED", "BROWSER_COOKIE_ACCOUNT_MISMATCH"):
            if reason in reasons:
                return BrowserCookieDiscovery(reason=reason)
        return BrowserCookieDiscovery(reason="BROWSER_COOKIE_NOT_FOUND")

    @staticmethod
    def _read_browser_candidates(
        browser: str,
        timeout_seconds: float | None,
        reasons: set[str] | None = None,
        *,
        require_psid: bool = True,
    ) -> list[tuple[str, dict[str, str]]]:
        from ._cookie_profile import profile_mode, read_profile_candidates

        if profile_mode():
            # Dedicated-profile mode never touches the everyday browser's cookie store.
            return read_profile_candidates(browser, reasons, require_psid=require_psid)
        import browser_cookie3

        if browser == "safari" and sys.platform != "darwin":
            return []
        reader = getattr(browser_cookie3, "chrome" if browser == "chrome-beta" else browser, None)
        if not callable(reader):
            return []
        cookie_names = _cookie_manager_cls()._google_cookie_names()
        reasons = reasons if reasons is not None else set()
        with _bounded_macos_keychain_reader(browser_cookie3, _browser_cookie_timeout_seconds(timeout_seconds)):
            candidates = _cookie_manager_cls()._browser_cookie_candidates(
                browser_cookie3, browser, reader, cookie_names, require_psid=require_psid, reasons=reasons,
            )
            if not candidates and browser != "chrome-beta" and "BROWSER_COOKIE_ACCESS_DENIED" not in reasons:
                cookies = _cookie_manager_cls()._read_cookie_jar(reader(domain_name="google.com"), cookie_names)
                if cookies and (not require_psid or cookies.get("__Secure-1PSID")):
                    candidates = [("auto", cookies)]
        return candidates

    @staticmethod
    def list_browser_cookie_profiles(
        browser: str = "chrome",
        validate: bool = True,
        timeout_seconds: Optional[float] = None,
    ) -> list[dict[str, object]]:
        """Return browser cookie profile diagnostics without exposing cookie values."""
        try:
            import browser_cookie3  # noqa: F401 - distinguishes unavailable browser support
        except ImportError:
            return [{"browser": browser, "error": "browser-cookie3 not installed",
                     "error_code": "BROWSER_COOKIE_DEPENDENCY_MISSING"}]

        if browser not in _SUPPORTED_BROWSERS:
            return [{"browser": browser, "error": f"unsupported browser: {browser}"}]

        reasons: set[str] = set()
        try:
            candidates = _cookie_manager_cls()._read_browser_candidates(browser, timeout_seconds, reasons, require_psid=False)
        except PermissionError:
            reasons.add("BROWSER_COOKIE_ACCESS_DENIED")
            candidates = []
        except _BrowserCookieAccessTimeout:
            return [
                {
                    "browser": browser,
                    "error": "Browser cookie access timed out while waiting for macOS Keychain.",
                    "error_code": "BROWSER_COOKIE_ACCESS_TIMEOUT",
                }
            ]
        except Exception as e:
            return [{"browser": browser, "error": "Browser Cookie access failed.", "error_code": "BROWSER_COOKIE_ACCESS_FAILED", "error_type": type(e).__name__}]

        selected_profile = _cookie_manager_cls()._chrome_selected_profile_directory() if browser == "chrome" else ""
        profiles = [
            {
                "browser": browser,
                "profile": profile_name,
                "chrome_selected_profile": bool(selected_profile and profile_name == selected_profile),
                "chrome_selected_profile_directory": selected_profile,
                "has_psid": bool(cookies.get("__Secure-1PSID")),
                "has_psidts": bool(cookies.get("__Secure-1PSIDTS")),
                "cookie_count": len(cookies),
            }
            for profile_name, cookies in candidates
        ]
        if validate and candidates:
            validation_candidates = [(name, cookies) for name, cookies in candidates if cookies.get("__Secure-1PSID")]
            validation = _cookie_manager_cls()._validate_cookie_candidate_profiles(validation_candidates)
            validation_by_profile = {item["profile"]: item for item in validation}
            for profile in profiles:
                profile.update(validation_by_profile.get(profile["profile"], {}))
        if "BROWSER_COOKIE_ACCESS_DENIED" in reasons:
            profiles.append({"browser": browser, "error": "The operating system denied access to browser Cookie storage.",
                             "error_code": "BROWSER_COOKIE_ACCESS_DENIED"})
        return profiles

    @staticmethod
    def _read_cookie_jar(cookie_jar, cookie_names: set[str]) -> Dict[str, str]:
        cookies: Dict[str, str] = {}
        gemini_host_cookies: set[str] = set()
        now = time.time()
        for cookie in cookie_jar:
            if cookie.name not in cookie_names or not cookie.value:
                continue
            domain = cookie.domain.lstrip(".").lower()
            if getattr(cookie, "path", "/") != "/":
                continue
            if cookie.name == _GOOGLE_ACCOUNTS_COOKIE:
                if cookie.domain.lower() != _GOOGLE_ACCOUNTS_HOST:
                    continue
            elif cookie.name in (_GEMINI_SESSION_COOKIE, _GEMINI_SECURE_SESSION_COOKIE):
                if cookie.domain.lower() != _GEMINI_HOST:
                    continue
            elif cookie.name == _GOOGLE_CHALLENGE_COOKIE:
                # Only the observed parent-domain cookie can retain this scope.
                if cookie.domain.lower() != ".google.com":
                    continue
            elif domain not in {"google.com", _GEMINI_HOST}:
                continue
            expires = getattr(cookie, "expires", None)
            if isinstance(expires, (int, float)) and expires <= now:
                continue
            # Other Google products use the same names, including COMPASS.
            # Never widen sibling domains or path-scoped cookies into Gemini's jar.
            if domain == _GEMINI_HOST:
                gemini_host_cookies.add(cookie.name)
            elif cookie.name in gemini_host_cookies:
                continue
            cookies[cookie.name] = cookie.value
        return cookies

    @staticmethod
    def _chrome_base_path() -> Optional[Path]:
        """返回当前平台的 Chrome 用户数据目录路径。"""
        if sys.platform == "darwin":
            return Path.home() / "Library/Application Support/Google/Chrome"
        elif sys.platform == "win32":
            return Path.home() / "AppData/Local/Google/Chrome/User Data"
        else:
            return Path.home() / ".config/google-chrome"

    @staticmethod
    def _browser_base_paths(browser: str) -> list[Path]:
        """返回当前平台下指定浏览器的用户数据目录候选。"""
        home = Path.home()
        if sys.platform == "darwin":
            base = home / "Library/Application Support"
            paths = {
                "chrome": base / "Google/Chrome",
                "chrome-beta": base / "Google/Chrome Beta",
                "safari": home / "Library/Containers/com.apple.Safari/Data/Library/Cookies",
                "edge": base / "Microsoft Edge",
                "brave": base / "BraveSoftware/Brave-Browser",
                "opera": base / "com.operasoftware.Opera",
                "firefox": home / "Library/Application Support/Firefox/Profiles",
            }
        elif sys.platform == "win32":
            base = home / "AppData/Local"
            paths = {
                "chrome": base / "Google/Chrome/User Data",
                "chrome-beta": base / "Google/Chrome SxS/User Data",
                "edge": base / "Microsoft/Edge/User Data",
                "brave": base / "BraveSoftware/Brave-Browser/User Data",
                "opera": base / "Opera Software/Opera Stable",
                "firefox": home / "AppData/Roaming/Mozilla/Firefox/Profiles",
            }
        else:
            base = home / ".config"
            paths = {
                "chrome": base / "google-chrome",
                "chrome-beta": base / "google-chrome-beta",
                "edge": base / "microsoft-edge",
                "brave": base / "BraveSoftware/Brave-Browser",
                "opera": base / "opera",
                "firefox": home / ".mozilla/firefox",
            }
        return [p for p in [paths.get(browser)] if p is not None]

    @staticmethod
    def _browser_cookie_candidates(
        browser_cookie3,
        browser: str,
        cookie_function,
        cookie_names: set[str],
        require_psid: bool = True,
        reasons: set[str] | None = None,
    ) -> list[tuple[str, Dict[str, str]]]:
        """从指定浏览器枚举可用的 Cookie 候选。

        Chrome 使用 profile 目录枚举；Firefox/Edge/Brave/Opera 使用
        浏览器自带的 Cookie 数据库读取。

        Auto 候选始终要求 __Secure-1PSID（与历史行为一致），仅 profile
        候选在 require_psid=False 时允许无 PSID。
        """
        if browser == "chrome":
            base = _cookie_manager_cls()._chrome_base_path()
            bases = [base] if base else []
        else:
            bases = _cookie_manager_cls()._browser_base_paths(browser)

        if not bases:
            return []

        candidates: list[tuple[str, Dict[str, str]]] = []
        seen_profiles: set[str] = set()
        reasons = reasons if reasons is not None else set()

        for base in bases:
            try:
                base.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except PermissionError:
                reasons.add("BROWSER_COOKIE_ACCESS_DENIED")
                continue

            # Chrome's generic reader may select a different Chrome channel.
            if browser != "chrome-beta":
                try:
                    cookies = _cookie_manager_cls()._read_cookie_jar(cookie_function(domain_name="google.com"), cookie_names)
                    if cookies.get("__Secure-1PSID") and "auto" not in seen_profiles:
                        seen_profiles.add("auto")
                        candidates.append(("auto", cookies))
                except PermissionError:
                    reasons.add("BROWSER_COOKIE_ACCESS_DENIED")
                except Exception as e:
                    logger.debug("跳过 %s 自动 Cookie error_type=%s", browser, type(e).__name__)

            # Chrome 族浏览器：枚举 Profile 目录
            if browser in ("chrome", "chrome-beta", "edge", "brave", "opera"):
                try:
                    named_profiles = sorted(path for path in base.iterdir() if path.name.startswith("Profile "))
                except PermissionError:
                    reasons.add("BROWSER_COOKIE_ACCESS_DENIED")
                    named_profiles = []
                for profile_dir in (base / "Default", *named_profiles):
                    profile_name = profile_dir.name
                    if profile_name in seen_profiles:
                        continue
                    for path in (profile_dir / "Network/Cookies", profile_dir / "Cookies"):
                        try:
                            # browser-cookie3 may translate an OS-denied read
                            # into a generic BrowserCookieError via SQLite.
                            with path.open("rb"):
                                pass
                            profile_cookies = _cookie_manager_cls()._read_cookie_jar(
                                (browser_cookie3.chrome if browser in {"chrome", "chrome-beta"} else cookie_function)(
                                    cookie_file=str(path), domain_name="google.com",
                                ), cookie_names,
                            )
                        except (FileNotFoundError, NotADirectoryError):
                            continue
                        except PermissionError:
                            logger.warning(
                                "Browser Cookie file access denied browser=%s profile=%s path=%s",
                                browser,
                                profile_name,
                                path,
                            )
                            reasons.add("BROWSER_COOKIE_ACCESS_DENIED")
                            continue
                        except Exception as e:
                            logger.debug("Skipping %s profile Cookie error_type=%s", browser, type(e).__name__)
                            continue
                        if profile_cookies.get("__Secure-1PSID") or not require_psid:
                            seen_profiles.add(profile_name)
                            candidates.append((profile_name, profile_cookies))
                            break

            # Firefox：Profiles 目录下的 cookies.sqlite
            elif browser == "firefox":
                for profile_dir in sorted(base.glob("*")):
                    if not profile_dir.is_dir():
                        continue
                    profile_name = profile_dir.name
                    if profile_name in seen_profiles:
                        continue
                    cookie_db = profile_dir / "cookies.sqlite"
                    if not cookie_db.exists():
                        continue
                    try:
                        import sqlite3

                        conn = sqlite3.connect(f"file:{cookie_db}?mode=ro", uri=True)
                        try:
                            cur = conn.execute(
                                "SELECT name, value FROM moz_cookies WHERE base_domain LIKE '%google.com'",
                            )
                            profile_cookies = {
                                row[0]: row[1]
                                for row in cur
                                if row[0] in cookie_names
                                and row[0] not in {_GOOGLE_ACCOUNTS_COOKIE, _GEMINI_SESSION_COOKIE}
                                and row[1]
                            }
                        finally:
                            conn.close()
                    except Exception as e:
                        logger.debug("跳过 Firefox profile %s Cookie error_type=%s", profile_name, type(e).__name__)
                        continue
                    if profile_cookies.get("__Secure-1PSID") or not require_psid:
                        seen_profiles.add(profile_name)
                        candidates.append((profile_name, profile_cookies))

        if not candidates:
            return []
        if browser == "chrome":
            selected = _cookie_manager_cls()._chrome_selected_profile_directory()
            if selected:
                candidates.sort(key=lambda candidate: candidate[0] != selected)
        return candidates

    @staticmethod
    def _chrome_selected_profile_directory() -> str:
        base = _cookie_manager_cls()._chrome_base_path()
        if base is None:
            return ""
        local_state = base / "Local State"
        try:
            data = json.loads(local_state.read_text())
        except (OSError, json.JSONDecodeError) as e:
            logger.debug("无法读取 Chrome Local State error_type=%s", type(e).__name__)
            return ""
        profile_info = data.get("profile") if isinstance(data, dict) else {}
        if not isinstance(profile_info, dict):
            return ""
        selected = profile_info.get("last_used") or profile_info.get("last_active_profiles")
        if isinstance(selected, str):
            return selected
        if isinstance(selected, list) and selected and isinstance(selected[0], str):
            return selected[0]
        return ""

__all__ = ['_CookieBrowserMixin']
