# actions/open_app.py
# Reya — Cross-Platform App Launcher (exact-match first, no blind Start-menu Enter)

import os
import re
import time
import shutil
import subprocess
import platform
import webbrowser
from pathlib import Path

try:
    import psutil
    _PSUTIL = True
except ImportError:
    _PSUTIL = False

_APP_ALIASES = {
    "whatsapp":           {"Windows": "WhatsApp",               "Darwin": "WhatsApp",            "Linux": "whatsapp"},
    "chrome":             {"Windows": "chrome",                 "Darwin": "Google Chrome",       "Linux": "google-chrome"},
    "google chrome":      {"Windows": "chrome",                 "Darwin": "Google Chrome",       "Linux": "google-chrome"},
    "firefox":            {"Windows": "firefox",                "Darwin": "Firefox",             "Linux": "firefox"},
    "spotify":            {"Windows": "Spotify",                "Darwin": "Spotify",             "Linux": "spotify"},
    "vscode":             {"Windows": "code",                   "Darwin": "Visual Studio Code",  "Linux": "code"},
    "visual studio code": {"Windows": "code",                   "Darwin": "Visual Studio Code",  "Linux": "code"},
    "vs code":            {"Windows": "code",                   "Darwin": "Visual Studio Code",  "Linux": "code"},
    "discord":            {"Windows": "Discord",                "Darwin": "Discord",             "Linux": "discord"},
    "telegram":           {"Windows": "Telegram",               "Darwin": "Telegram",            "Linux": "telegram"},
    "instagram":          {"Windows": "Instagram",              "Darwin": "Instagram",           "Linux": "instagram"},
    "tiktok":             {"Windows": "TikTok",                 "Darwin": "TikTok",              "Linux": "tiktok"},
    "notepad":            {"Windows": "notepad.exe",            "Darwin": "TextEdit",            "Linux": "gedit"},
    "calculator":         {"Windows": "calc.exe",               "Darwin": "Calculator",          "Linux": "gnome-calculator"},
    "terminal":           {"Windows": "cmd.exe",                "Darwin": "Terminal",            "Linux": "gnome-terminal"},
    "cmd":                {"Windows": "cmd.exe",                "Darwin": "Terminal",            "Linux": "bash"},
    "explorer":           {"Windows": "explorer.exe",           "Darwin": "Finder",              "Linux": "nautilus"},
    "file explorer":      {"Windows": "explorer.exe",           "Darwin": "Finder",              "Linux": "nautilus"},
    "paint":              {"Windows": "mspaint.exe",            "Darwin": "Preview",             "Linux": "gimp"},
    "word":               {"Windows": "winword",                "Darwin": "Microsoft Word",      "Linux": "libreoffice --writer"},
    "excel":              {"Windows": "excel",                  "Darwin": "Microsoft Excel",     "Linux": "libreoffice --calc"},
    "powerpoint":         {"Windows": "powerpnt",               "Darwin": "Microsoft PowerPoint","Linux": "libreoffice --impress"},
    "vlc":                {"Windows": "vlc",                    "Darwin": "VLC",                 "Linux": "vlc"},
    "zoom":               {"Windows": "Zoom",                   "Darwin": "zoom.us",             "Linux": "zoom"},
    "slack":              {"Windows": "Slack",                  "Darwin": "Slack",               "Linux": "slack"},
    "steam":              {"Windows": "steam",                  "Darwin": "Steam",               "Linux": "steam"},
    "task manager":       {"Windows": "taskmgr.exe",            "Darwin": "Activity Monitor",    "Linux": "gnome-system-monitor"},
    "settings":           {"Windows": "ms-settings:",           "Darwin": "System Preferences",  "Linux": "gnome-control-center"},
    "powershell":         {"Windows": "powershell.exe",         "Darwin": "Terminal",            "Linux": "bash"},
    "edge":               {"Windows": "msedge",                 "Darwin": "Microsoft Edge",      "Linux": "microsoft-edge"},
    "brave":              {"Windows": "brave",                  "Darwin": "Brave Browser",       "Linux": "brave-browser"},
    "obsidian":           {"Windows": "Obsidian",               "Darwin": "Obsidian",            "Linux": "obsidian"},
    "notion":             {"Windows": "Notion",                 "Darwin": "Notion",              "Linux": "notion"},
    "blender":            {"Windows": "blender",                "Darwin": "Blender",             "Linux": "blender"},
    "capcut":             {"Windows": "CapCut",                 "Darwin": "CapCut",              "Linux": "capcut"},
    "postman":            {"Windows": "Postman",                "Darwin": "Postman",             "Linux": "postman"},
    "figma":              {"Windows": "Figma",                  "Darwin": "Figma",               "Linux": "figma"},
}

# Known web destinations — "youtube khol" means youtube.com,
# NOT an installed "YouTube Studio" app. Longer keys win.
_WEBSITES = {
    "youtube studio": "https://studio.youtube.com",
    "yt studio":      "https://studio.youtube.com",
    "youtube music":  "https://music.youtube.com",
    "yt music":       "https://music.youtube.com",
    "youtube":        "https://www.youtube.com",
    "yt":             "https://www.youtube.com",
    "gmail":          "https://mail.google.com",
    "google drive":   "https://drive.google.com",
    "google maps":    "https://maps.google.com",
    "maps":           "https://maps.google.com",
    "github":         "https://github.com",
    "chatgpt":        "https://chatgpt.com",
}

# Leading/trailing command words users add ("youtube khol", "open chrome")
_STRIP_LEADING = (
    "please open", "please launch", "please start",
    "open", "launch", "start", "run", "khol", "kholo", "kholna", "khol do",
)
_STRIP_TRAILING = (
    "app", "application", "ko", "karo", "kar", "please",
    "khol", "kholo", "kholna", "khol do",
    "open karo", "open kar", "launch karo", "start karo",
    "open", "launch", "start", "run",
)


def _clean_query(raw: str) -> str:
    q = (raw or "").strip().lower()
    q = re.sub(r"\s+", " ", q)
    for prefix in sorted(_STRIP_LEADING, key=len, reverse=True):
        if q.startswith(prefix + " ") or q == prefix:
            q = q[len(prefix):].strip()
            break
    for suffix in sorted(_STRIP_TRAILING, key=len, reverse=True):
        if q.endswith(" " + suffix):
            q = q[: -len(suffix)].strip()
            break
    return re.sub(r"\s+", " ", q).strip()


def _normalize(raw: str) -> str:
    """Exact alias match only — no substring guessing.

    Old code did `alias in key or key in alias`, so 'studio'
    matched 'visual studio code' and random Start-menu hits won.
    """
    system = platform.system()
    key = _clean_query(raw)
    if not key:
        return raw.strip()
    if key in _APP_ALIASES:
        return _APP_ALIASES[key].get(system, key)
    return key


def _website_for(query: str) -> str | None:
    q = _clean_query(query)
    if not q:
        return None
    for name in sorted(_WEBSITES, key=len, reverse=True):
        if q == name:
            return _WEBSITES[name]
    # bare domain / url pasted by user
    if " " not in q and (q.startswith("http") or "." in q):
        if q.startswith("http"):
            return q
        if re.match(r"^(www\.)?[\w-]+\.(com|in|org|net|io|ai|dev).*$", q):
            return "https://" + q
    return None


def _is_running(app_name: str) -> bool:
    if not _PSUTIL:
        return True
    app_lower = app_name.lower().replace(" ", "").replace(".exe", "")
    if len(app_lower) < 3:
        return False
    try:
        for proc in psutil.process_iter(["name"]):
            try:
                proc_name = (proc.info.get("name") or "").lower().replace(" ", "").replace(".exe", "")
                if app_lower == proc_name or app_lower in proc_name:
                    return True
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        pass
    return False


def _start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    if platform.system() == "Windows":
        for raw in (
            os.environ.get("ProgramData", r"C:\ProgramData") + r"\Microsoft\Windows\Start Menu\Programs",
            os.environ.get("AppData", "") + r"\Microsoft\Windows\Start Menu\Programs",
        ):
            if raw:
                p = Path(raw)
                if p.is_dir():
                    dirs.append(p)
    return dirs


def _find_start_menu_match(query: str) -> Path | None:
    """Find best Start-menu shortcut: EXACT name first, then startswith.

    Never substring-match ('youtube' must prefer 'YouTube.lnk'
    over 'YouTube Studio.lnk', never 'Studio' -> 'Visual Studio Code').
    """
    q = _clean_query(query)
    if not q:
        return None
    cands: list[tuple[int, Path]] = []
    for base in _start_menu_dirs():
        try:
            for lnk in base.rglob("*.lnk"):
                name = lnk.stem.strip().lower()
                if name == q:
                    cands.append((100, lnk))
                elif name.startswith(q + " ") or name.startswith(q + "-"):
                    cands.append((80, lnk))
                elif q.startswith(name) and len(name) >= 4:
                    # e.g. query "youtube app" vs installed "youtube"
                    cands.append((60, lnk))
        except Exception:
            continue
    if not cands:
        return None
    cands.sort(key=lambda t: (-t[0], len(t[1].stem)))
    return cands[0][1]


def _launch_windows(app_name: str) -> bool:
    # 1) known website (youtube etc.) — open in default browser
    url = _website_for(app_name)
    if url:
        try:
            print(f"[open_app] 🌐 website: {app_name} → {url}")
            webbrowser.open(url)
            time.sleep(1.0)
            return True
        except Exception as e:
            print(f"[open_app] ⚠️ browser open failed: {e}")

    # 2) direct binary on PATH (chrome, code, vlc, ...)
    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen([binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.5)
            return True
        except Exception:
            pass

    # 3) Windows shell `start` — resolves App Paths + UWP exactly
    try:
        r = subprocess.run(
            ["cmd", "/c", "start", "", app_name],
            capture_output=True, timeout=10,
        )
        if r.returncode == 0:
            time.sleep(2.0)
            return True
    except Exception:
        pass

    # 4) exact Start-menu shortcut
    match = _find_start_menu_match(app_name)
    if match is not None:
        try:
            print(f"[open_app] 📌 start-menu: {match}")
            os.startfile(str(match))  # noqa: S606 — local user action
            time.sleep(2.0)
            return True
        except Exception as e:
            print(f"[open_app] ⚠️ startfile lnk failed: {e}")

    # 5) protocol / exe via startfile (ms-settings:, notepad.exe, ...)
    try:
        os.startfile(app_name)  # noqa: S606 — local user action
        time.sleep(1.5)
        return True
    except Exception:
        pass

    # 6) last resort: Win-key search (old behaviour, fuzzy)
    try:
        import pyautogui
        pyautogui.PAUSE = 0.1
        pyautogui.press("win")
        time.sleep(0.6)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(0.8)
        pyautogui.press("enter")
        time.sleep(3.0)
        return True
    except Exception as e:
        print(f"[open_app] ⚠️ Windows launch failed: {e}")
        return False


def _launch_macos(app_name: str) -> bool:
    url = _website_for(app_name)
    if url:
        try:
            webbrowser.open(url)
            time.sleep(1.0)
            return True
        except Exception:
            pass
    try:
        result = subprocess.run(["open", "-a", app_name], capture_output=True, timeout=8)
        if result.returncode == 0:
            time.sleep(1.0)
            return True
    except Exception:
        pass

    try:
        result = subprocess.run(["open", "-a", f"{app_name}.app"], capture_output=True, timeout=8)
        if result.returncode == 0:
            time.sleep(1.0)
            return True
    except Exception:
        pass

    try:
        import pyautogui
        pyautogui.hotkey("command", "space")
        time.sleep(0.6)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(0.8)
        pyautogui.press("enter")
        time.sleep(1.5)
        return True
    except Exception as e:
        print(f"[open_app] ⚠️ macOS Spotlight failed: {e}")
        return False


def _launch_linux(app_name: str) -> bool:
    url = _website_for(app_name)
    if url:
        try:
            webbrowser.open(url)
            time.sleep(1.0)
            return True
        except Exception:
            pass
    binary = (
        shutil.which(app_name) or
        shutil.which(app_name.lower()) or
        shutil.which(app_name.lower().replace(" ", "-"))
    )
    if binary:
        try:
            subprocess.Popen([binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.0)
            return True
        except Exception:
            pass

    try:
        subprocess.run(["xdg-open", app_name], capture_output=True, timeout=5)
        return True
    except Exception:
        pass

    try:
        desktop_name = app_name.lower().replace(" ", "-")
        subprocess.run(["gtk-launch", desktop_name], capture_output=True, timeout=5)
        return True
    except Exception:
        pass

    return False


_OS_LAUNCHERS = {
    "Windows": _launch_windows,
    "Darwin":  _launch_macos,
    "Linux":   _launch_linux,
}


def open_app(
    parameters=None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    app_name = (parameters or {}).get("app_name", "").strip()

    if not app_name:
        return "Please specify which application to open, sir."

    system   = platform.system()
    launcher = _OS_LAUNCHERS.get(system)

    if launcher is None:
        return f"Unsupported OS: {system}"

    normalized = _normalize(app_name)
    print(f"[open_app] 🚀 Launching: {app_name} → {normalized} ({system})")

    if player:
        player.write_log(f"[open_app] {app_name}")

    try:
        success = launcher(normalized)

        if success:
            # websites report the URL so user knows browser khula
            url = _website_for(normalized)
            if url:
                return f"Opened {app_name} in browser ({url}), sir."
            return f"Opened {app_name} successfully, sir."

        if normalized != app_name:
            success = launcher(app_name)
            if success:
                return f"Opened {app_name} successfully, sir."

        return (
            f"I tried to open {app_name}, sir, but couldn't confirm it launched. "
            f"It may still be loading or might not be installed."
        )

    except Exception as e:
        print(f"[open_app] ❌ {e}")
        return f"Failed to open {app_name}, sir: {e}"
