"""Cross-platform helpers for interacting with an active LinkedIn Chrome tab or session cookies.

On macOS, this auto-detects any open Google Chrome tab whose URL contains
`filter_url` (default: 'linkedin.com') using AppleScript—no hardcoded tab IDs
or local paths required.
"""

import base64
import json
import os
import platform
import subprocess
import urllib.parse
from typing import Any, Dict, Optional


def is_macos() -> bool:
    return platform.system().lower() == "darwin"


def _escape_applescript_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def run_js_on_tab(
    js_code: str,
    filter_url: str = "linkedin.com",
    tab_id: Optional[str] = None,
    timeout: float = 6.0,
) -> Any:
    """Execute JavaScript in the first matching Google Chrome tab (macOS only)."""
    if not is_macos():
        raise RuntimeError(
            "Chrome AppleScript bridge is only supported on macOS. "
            "On Windows/Linux, export Connections.csv from LinkedIn Settings -> Data Privacy "
            "and import it with: python3 extract_connections.py --import-csv Connections.csv"
        )

    wrapped = f"""
    (() => {{
        try {{
            const fn = () => {{ {js_code} }};
            const res = fn();
            const s = typeof res === "string" ? res : JSON.stringify(res);
            return encodeURIComponent(s);
        }} catch(e) {{
            return encodeURIComponent("ERR: " + e.message);
        }}
    }})()
    """
    b64 = base64.b64encode(wrapped.encode("utf-8")).decode("ascii")
    esc_filter = _escape_applescript_str(filter_url or "linkedin.com")

    if tab_id is not None:
        esc_id = _escape_applescript_str(str(tab_id))
        ascript = f'''
        tell application "Google Chrome"
            repeat with w in windows
                repeat with t in tabs of w
                    if ((id of t) as text) is "{esc_id}" then
                        return (execute t javascript "eval(atob('{b64}'))")
                    end if
                end repeat
            end repeat
            return "NO_TAB"
        end tell
        '''
    else:
        ascript = f'''
        tell application "Google Chrome"
            repeat with w in windows
                repeat with t in tabs of w
                    if (URL of t as string) contains "{esc_filter}" then
                        return (execute t javascript "eval(atob('{b64}'))")
                    end if
                end repeat
            end repeat
            return "NO_TAB"
        end tell
        '''

    p = subprocess.Popen(
        ["osascript"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, err = p.communicate(input=ascript.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        return None
    except Exception:
        p.kill()
        return None

    raw = out.decode("utf-8", errors="replace").strip()
    if not raw or raw in ("NO_TAB", "missing value"):
        return None

    decoded = urllib.parse.unquote(raw, encoding="utf-8", errors="replace")
    try:
        return json.loads(decoded)
    except Exception:
        return decoded


def set_tab_url(
    url: str,
    filter_url: str = "linkedin.com",
    timeout: float = 6.0,
    tab_id: Optional[str] = None,
) -> str:
    """Navigate an open Chrome tab (by tab_id or URL substring) to `url`."""
    if not is_macos():
        return "UNSUPPORTED_OS"

    esc_url = _escape_applescript_str(url)
    esc_filter = _escape_applescript_str(filter_url or "linkedin.com")
    if tab_id is not None:
        esc_id = _escape_applescript_str(str(tab_id))
        ascript = f'''
        tell application "Google Chrome"
            repeat with w in windows
                repeat with t in tabs of w
                    if ((id of t) as text) is "{esc_id}" then
                        set URL of t to "{esc_url}"
                        return "OK"
                    end if
                end repeat
            end repeat
            return "NO_TAB"
        end tell
        '''
    else:
        ascript = f'''
        tell application "Google Chrome"
            repeat with w in windows
                repeat with t in tabs of w
                    if (URL of t as string) contains "{esc_filter}" then
                        set URL of t to "{esc_url}"
                        return "OK"
                    end if
                end repeat
            end repeat
            return "NO_TAB"
        end tell
        '''
    p = subprocess.Popen(
        ["osascript"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, _ = p.communicate(input=ascript.encode("utf-8"), timeout=timeout)
        return out.decode("utf-8", errors="replace").strip()
    except Exception:
        p.kill()
        return "ERR"


def find_or_open_tab(
    filter_url: str = "linkedin.com",
    initial_url: str = "https://www.linkedin.com/feed/",
    timeout: float = 6.0,
) -> Optional[str]:
    """Return the Chrome tab ID matching `filter_url`, or open one in the front window."""
    if not is_macos():
        return None
    esc_filter = _escape_applescript_str(filter_url or "linkedin.com")
    esc_init = _escape_applescript_str(initial_url)
    ascript = f'''
    tell application "Google Chrome"
        repeat with w in windows
            repeat with t in tabs of w
                if (URL of t as string) contains "{esc_filter}" then
                    return (id of t) as text
                end if
            end repeat
        end repeat
        tell front window
            set nt to make new tab with properties {{URL:"{esc_init}"}}
            return (id of nt) as text
        end tell
    end tell
    '''
    p = subprocess.Popen(
        ["osascript"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, _ = p.communicate(input=ascript.encode("utf-8"), timeout=timeout)
        val = out.decode("utf-8", errors="replace").strip()
        return val if val else None
    except Exception:
        p.kill()
        return None


def detect_linkedin_tab(filter_url: str = "linkedin.com") -> Optional[str]:
    """Return the current URL of the detected LinkedIn tab, or None if not open."""
    if not is_macos():
        return None
    res = run_js_on_tab("return window.location.href;", filter_url=filter_url)
    return res if isinstance(res, str) and "linkedin.com" in res else None


def load_cookie_header(profile: Optional[Dict[str, Any]] = None) -> str:
    """Load optional LinkedIn Cookie header from env var or cookies.json."""
    browser_cfg = (profile or {}).get("browser", {})
    env_name = browser_cfg.get("cookie_env_var") or "LINKEDIN_COOKIE"
    if os.environ.get(env_name):
        return os.environ[env_name].strip()
    if os.environ.get("LINKEDIN_LI_AT"):
        return f"li_at={os.environ['LINKEDIN_LI_AT'].strip()}"

    cookies_path = browser_cfg.get("cookies_file") or "cookies.json"
    base_dir = (profile or {}).get("_base_dir") or os.getcwd()
    if not os.path.isabs(cookies_path):
        cookies_path = os.path.join(base_dir, cookies_path)

    if os.path.exists(cookies_path):
        try:
            with open(cookies_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return "; ".join(f"{k}={v}" for k, v in data.items() if v)
            if isinstance(data, list):
                return "; ".join(
                    f"{item['name']}={item['value']}"
                    for item in data
                    if isinstance(item, dict) and item.get("name") and item.get("value")
                )
        except Exception:
            pass
    return ""
