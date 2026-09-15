# actions/phone_agent.py
# Reya phone agent — the LLM (OpenAI-compatible API) drives the phone itself.
#
# Flow: goal (e.g. "mummy ko WhatsApp pe call karo") →
#   1. uiautomator dump se screen ke clickable elements nikaalo (text + coords)
#   2. LLM ko goal + elements do → wo JSON me next action batata hai
#   3. tap / type / swipe / key / open_url / shell execute karo
#   4. done/fail ya max_steps tak repeat
#
# Vision model nahi chahiye — text LLM hi UI tree padh ke decide karta hai,
# isliye jo bhi advanced model api_keys.json me hai wahi kaam karega.
#
# Transport: default phone → Companion (MQTT/ntfy, bina ADB);
# TV/dusra device → ADB. (Companion-first v1.5+)

import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

from actions.adb_control import (
    _run_adb, _target_or_err, _esc, _need_adb, KEY_MAP,
    _is_online, _is_locked, _do_unlock, _launch_package,
    _resolve_pkg, _is_tv, _pid_alive, _current_package,
)
from actions.adb_apps import device_key

DEFAULT_MAX_STEPS = 12

_SYSTEM = (
    "You operate an Android phone for the user. You get the current screen as "
    "a numbered element list: [id] type \"text\" (x,y). "
    "Reply with ONLY one JSON object, no other text. Schema: "
    "{\"action\": \"tap\"|\"type\"|\"swipe\"|\"key\"|\"open_url\"|\"shell\"|\"done\"|\"fail\", "
    "\"id\": <element number for tap>, "
    "\"text\": \"text to type (type appends; tap the field first)\", "
    "\"key\": \"back|home|enter|search|delete...\", "
    "\"x1\": <swipe start x>, \"y1\": <...>, \"x2\": <...>, \"y2\": <...>, "
    "\"url\": \"https://... (open_url only)\", "
    "\"command\": \"shell command, only starting with input/am/pm/settings (shell only)\", "
    "\"result\": \"final summary for done/fail\", "
    "\"note\": \"2-4 words on why this step\"}. "
    "Rules: one small step at a time; tap the text field before type; "
    "if the goal is complete reply done; if stuck/login-wall/captcha reply fail. "
    "Never invent element ids — use only listed ones."
)

_SAFE_SHELL = ("input", "am", "pm", "settings", "cmd", "dumpsys", "getprop")

_YT_PKG = "com.google.android.youtube"
_YTM_PKG = "com.google.android.apps.youtube.music"

_PLAY_WORDS = ("play", "chalao", "chala", "baja", "bajao", "sunao", "suna",
               "suno", "lagao", "lagade", "dekho", "dekh", "watch")
_SEARCH_WORDS = ("search", "dhoondh", "dhundh", "dhund", "find", "nikaal",
                 "nikal", "dikhao", "dikha")
_APP_MENTION = re.compile(r"\b(you\s*tube|yt\s*music|ytmusic|youtube|yt)\b", re.I)
_FILLER = re.compile(
    r"\b(par|pe|me|main|mein|ko|ka|ki|ke|se|per|on|in|the|a|an|ek|koi|wala|wali|"
    r"wale|please|pls|zara|accha|achha|tha|thi|hai|karo|kar|do)\b", re.I)
_DEVICE_WORDS = re.compile(
    r"\b(smart\s*tv|android\s*tv|television|tv|mobile|phone)\b", re.I)


def _strip_query(goal: str) -> str:
    """Goal me se app-name/device/filler/verbs hatake search keywords nikaalo."""
    q = _APP_MENTION.sub(" ", goal)
    q = _DEVICE_WORDS.sub(" ", q)  # "TV par yt pe X" → X (warna "TV X" search hota)
    q = _FILLER.sub(" ", q)
    q = re.sub(r"\b(search|play|chalao|chala|baja|bajao|sunao|suna|suno|"
               r"lagao|dekho|dekh|khol|kholo|open)\s*$", "", q, flags=re.I).strip()
    return re.sub(r"\s+", " ", q).strip(" -,.!")


def _open_url_intent(addr: str, url: str) -> None:
    """URL seedha intent se kholo (browser/YT app khud sambhalega)."""
    if not url.startswith("http"):
        url = "https://" + url
    _run_adb(["-s", addr, "shell", "am", "start", "-a",
              "android.intent.action.VIEW", "-d", url], timeout=12)


def _tap_first_yt_result(addr: str) -> bool:
    """YouTube search results me pehla video dabao. True = tap gaya."""
    xml = _dump_xml(addr)
    if not xml:
        return False
    try:
        root = ET.fromstring(xml)
    except Exception:
        return False
    for node in root.iter("node"):
        text = ((node.get("text") or "") + " " +
                (node.get("content-desc") or "")).strip().lower()
        if not text or len(text) < 3:
            continue
        if any(w in text for w in ("search", "voice", "filter", "sort", "upload",
                                   "library", "home", "shorts", "subscriptions")):
            continue
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]",
                     node.get("bounds", "") or "")
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 - x1 < 100 or y2 - y1 < 30:
            continue
        try:
            _run_adb(["-s", addr, "shell", "input", "tap",
                      str((x1 + x2) // 2), str((y1 + y2) // 2)], timeout=10)
            return True
        except Exception:
            continue
    return False


def _dpad(addr: str, key: str, n: int = 1, gap: float = 0.6) -> bool:
    """TV D-pad keys (up/down/left/right/ok/back...)."""
    code = {"up": "KEYCODE_DPAD_UP", "down": "KEYCODE_DPAD_DOWN",
            "left": "KEYCODE_DPAD_LEFT", "right": "KEYCODE_DPAD_RIGHT",
            "ok": "KEYCODE_DPAD_CENTER", "center": "KEYCODE_DPAD_CENTER",
            "back": "KEYCODE_BACK", "home": "KEYCODE_HOME"}.get(
                (key or "").lower().strip(), "KEYCODE_DPAD_CENTER")
    try:
        for _ in range(max(1, n)):
            _run_adb(["-s", addr, "shell", "input", "keyevent", code], timeout=8)
            time.sleep(gap)
        return True
    except Exception:
        return False


def _tv_dpad_play(addr: str) -> bool:
    """TV YouTube: search pe focus le jake play dabane ka best-effort dance."""
    try:
        for key in ("up", "up", "left", "ok"):
            _dpad(addr, key, 1, 0.7)
        time.sleep(2.0)
        for key in ("down", "down", "ok"):
            _dpad(addr, key, 1, 0.7)
        return True
    except Exception:
        return False


def _fast_open_app(addr: str, disp: str, app: str) -> str | None:
    """Naam se app kholo (ADB resolve+launch+verify). Hit pe string, miss pe None."""
    try:
        from actions.adb_apps import device_key as _dk
        tv = _is_tv(addr)
        pkg, _how = None, ""
        for k in (_dk(disp, addr), _dk("", addr)):
            pkg, _how = _resolve_pkg(addr, "", app, tv, k)
            if pkg:
                break
        if not pkg:
            return None
        cat = _launch_package(addr, pkg, tv)
        if not cat:
            return None
        time.sleep(1.5)
        if _pid_alive(addr, pkg):
            return f"{app} khol diya, sir."
        return None
    except Exception:
        return None


def _fast_path(goal: str, addr: str, disp: str) -> str | None:
    """Common goals 1 shot me (LLM round-trip zero). Hit pe string else None."""
    g = (goal or "").lower()
    if not _APP_MENTION.search(goal):
        # Seedha URL diya ho to khol do
        um = re.search(r"https?://\S+|www\.\S+\\.?(com|in|org|net|io|ai)[\w./?=&%+-]*",
                       goal or "")
        if um and re.search(r"\b(khol|kholo|open|dekho|chala)\b", g):
            _open_url_intent(addr, um.group(0))
            return "Link khol diya phone pe, sir."
        # Bina app-mention fast open try (WhatsApp khol etc.)
        m = re.search(r"\b([a-z]{3,20})\s+(khol|kholo|open)\b", g)
        if m:
            hit = _fast_open_app(addr, disp, m.group(1))
            if hit:
                return hit
        return None

    q = _strip_query(goal)
    is_tv = _is_tv(addr)
    wants_play = any(w in g for w in _PLAY_WORDS)
    wants_search = any(w in g for w in _SEARCH_WORDS) or not wants_play

    # YouTube Music mention?
    if re.search(r"\byt\s*music\b|\bytmusic\b", g):
        pkg = _YTM_PKG
    else:
        pkg = _YT_PKG
    try:
        if q and (wants_search or wants_play):
            # Search URL intent — app khud results dikhata hai
            url = ("https://www.youtube.com/results?search_query=" +
                   quote_plus(q))
            if is_tv:
                _run_adb(["-s", addr, "shell", "am", "start", "-a",
                          "android.intent.action.VIEW", "-d", url], timeout=12)
                time.sleep(2.0)
                _tv_dpad_play(addr)
                return f"TV pe '{q}' search karke play ki koshish ki, sir."
            _open_url_intent(addr, url)
            time.sleep(3.0)
            if wants_play:
                # Pehla result tap karke play
                if _tap_first_yt_result(addr):
                    return f"'{q}' chala diya, sir."
                return f"'{q}' search khol diya — play dabana ho to bolo, sir."
            return f"'{q}' search khol diya phone pe, sir."
    except Exception as e:
        print(f"[phone_agent] fast-path miss: {e}")

    if re.search(r"\b(khol|kholo|open|dekho|chala)\b", g):
        _open_url_intent(addr, "https://www.youtube.com")
        return "YouTube khol diya phone pe, sir."

    return None


def _dump_xml(addr: str) -> str:
    """UI hierarchy XML, '' on failure (screen off / locked)."""
    try:
        r = _run_adb(["-s", addr, "shell", "uiautomator", "dump", "/dev/tty"], timeout=20)
        out = r.stdout or ""
        i = out.find("<hierarchy")
        if i >= 0:
            j = out.find("</hierarchy>")
            if j >= 0:
                return out[i:j + len("</hierarchy>")]
            return out[i:]
    except Exception:
        pass
    # fallback: dump to file + pull
    try:
        _run_adb(["-s", addr, "shell", "uiautomator", "dump", "/sdcard/window_dump.xml"], timeout=20)
        r = _run_adb(["-s", addr, "exec-out", "cat", "/sdcard/window_dump.xml"], timeout=15)
        out = r.stdout or ""
        i = out.find("<hierarchy")
        if i >= 0:
            j = out.find("</hierarchy>")
            if j >= 0:
                return out[i:j + len("</hierarchy>")]
            return out[i:]
    except Exception:
        pass
    return ""


def _compact(xml: str, limit: int = 120) -> list[dict]:
    """Clickable/textual nodes → [{i, kind, text, x, y}]."""
    els: list[dict] = []
    try:
        root = ET.fromstring(xml)
    except Exception:
        return els
    for node in root.iter("node"):
        clickable = node.get("clickable") == "true"
        scrollable = node.get("scrollable") == "true"
        text = (node.get("text") or "").strip()
        desc = (node.get("content-desc") or "").strip()
        cls = (node.get("class") or "").split(".")[-1]
        b = node.get("bounds", "")
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", b or "")
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 - x1 <= 0 or y2 - y1 <= 0:
            continue
        label = text or desc
        if not clickable and not scrollable and not label:
            continue
        els.append({
            "kind": cls or ("btn" if clickable else "txt"),
            "text": label[:60],
            "x": (x1 + x2) // 2,
            "y": (y1 + y2) // 2,
            "clickable": clickable,
        })
        if len(els) >= limit * 2:
            break
    # clickable + labelled first, then rest; renumber
    els.sort(key=lambda e: (not e["clickable"], not bool(e["text"])))
    out = []
    for i, e in enumerate(els[:limit], 1):
        out.append({"i": i, **e})
    return out


def _fmt(els: list[dict]) -> str:
    lines = []
    for e in els:
        mark = "*" if e["clickable"] else "-"
        lines.append(f'[{e["i"]}] {mark}{e["kind"]} "{e["text"]}" ({e["x"]},{e["y"]})')
    return "\n".join(lines) if lines else "(koi element nahi dikha — khaali screen)"


# ── Companion transport (ADB-free, default phone) ────────────────────
# Screen: uscreen/nodes (coords samet) → wahi [i] format (LLM same).
# Haath: ui tap/swipe/type/key. TV/dusra device → neeche ADB wala rasta.

def _companion_path(device: str) -> bool:
    """Default phone + Termux paired ho to Companion-rasta, warna ADB."""
    try:
        from core.phone_router import _is_other_device, _own_names
        if _is_other_device(device or ""):
            return False
        if (device or "").strip() and \
                (device or "").strip().lower() not in _own_names():
            return False
        from actions.termux_control import get_termux_config
        cfg = get_termux_config()
        return bool(cfg.get("phone_id") and cfg.get("secret"))
    except Exception:
        return False


def _comp_ask(action: str, prm: dict | None = None, timeout: int = 60):
    # Native ON ho to seedha app se (Termux-free), warna Termux bridge.
    try:
        from actions import companion_link as _cl
        if _cl.native_enabled():
            return _cl.request(action, prm or {}, timeout)
    except Exception:
        pass
    from actions.termux_control import _request
    return _request(action, prm or {}, timeout)


def _nodes_to_els(text: str) -> list[dict]:
    """screen_nodes (tab-sep lines) → _compact jaisi [{i,kind,text,x,y,clickable}]."""
    els: list[dict] = []
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        t = parts[0].strip()
        try:
            x, y = int(parts[1]), int(parts[2])
        except Exception:
            continue
        clickable = parts[3].strip() == "1"
        if not t and not clickable:
            continue
        els.append({"kind": "btn" if clickable else "txt",
                    "text": t[:60], "x": x, "y": y, "clickable": clickable})
        if len(els) >= 240:
            break
    els.sort(key=lambda e: (not e["clickable"], not bool(e["text"])))
    return [{"i": i, **e} for i, e in enumerate(els[:120], 1)]


_COMP_KEYS = ("back", "home", "recents", "notify", "notifications",
              "quick", "qs", "power", "lockscreen")


def _companion_run(goal: str, max_steps: int, _log) -> str:
    """LLM loop — aankh/haath Companion se, dimag wahi. Raises on transport fail."""
    from or_client import client  # lazy: keeps import light

    # Unlock best-effort (khula ho to turant, PIN app-vault se)
    try:
        _comp_ask("unlock", {}, timeout=45)
    except Exception:
        pass

    by_id: dict[int, dict] = {}
    history: list[str] = []
    taps: list[tuple[int, int]] = []

    for step in range(1, max_steps + 1):
        res = _comp_ask("uscreen", {"op": "nodes"}, timeout=30)
        raw = res.get("result", "")
        els = _nodes_to_els(raw if isinstance(raw, str) else "")
        if not els:
            try:
                _comp_ask("unlock", {}, timeout=45)
            except Exception:
                pass
            time.sleep(1.0)
            res = _comp_ask("uscreen", {"op": "nodes"}, timeout=30)
            raw = res.get("result", "")
            els = _nodes_to_els(raw if isinstance(raw, str) else "")
            if not els:
                return ("Phone ki screen nahi dikh rahi (off/locked?), sir. "
                        "Ek baar phone unlock karke dobara bolo.")
        by_id = {e["i"]: e for e in els}

        prompt = (
            f"GOAL: {goal}\nSTEP: {step}/{max_steps}\n"
            f"HISTORY (last actions):\n"
            + ("\n".join(history[-6:]) if history else "(start — pehle zaroori screen kholo)")
            + f"\nSCREEN ELEMENTS (* = tappable):\n{_fmt(els)}"
        )
        try:
            d = client.chat_json(prompt, system=_SYSTEM, max_tokens=400)
        except Exception as e:
            return f"LLM se baat nahi ho payi, sir: {e}"

        act = str(d.get("action", "")).lower().strip()
        note = str(d.get("note", ""))
        _log(f"c-step{step}: {act} {note}")

        if act == "done":
            res = str(d.get("result", "")).strip() or "Ho gaya, sir."
            _log(f"DONE: {res}")
            return res
        if act == "fail":
            res = str(d.get("result", "")).strip() or "Nahi ho paya."
            _log(f"FAIL: {res}")
            return f"Nahi ho paya, sir: {res}"

        try:
            if act == "tap":
                e = by_id.get(int(d.get("id", -1)))
                if not e:
                    history.append("tap: galat id, skip")
                    continue
                taps.append((e["x"], e["y"]))
                if len(taps) >= 3 and taps[-1] == taps[-2] == taps[-3]:
                    return ("Ek hi jagah 3 baar tap kiya, aage nahi badh raha, sir. "
                            "Screen dekho — login ya popup ho sakta hai.")
                _comp_ask("ui", {"op": "tap", "x": e["x"], "y": e["y"]}, timeout=30)
                history.append(f'tap [{e["i"]}] "{e["text"]}" ({note})')

            elif act == "type":
                txt = str(d.get("text", ""))
                if not txt:
                    history.append("type: khaali text, skip")
                    continue
                _comp_ask("ui", {"op": "type", "text": txt}, timeout=30)
                history.append(f'type "{txt[:40]}" ({note})')

            elif act == "swipe":
                x1, y1, x2, y2 = (int(d.get(k, 500)) for k in ("x1", "y1", "x2", "y2"))
                _comp_ask("ui", {"op": "swipe", "x1": x1, "y1": y1,
                                 "x2": x2, "y2": y2, "ms": 400}, timeout=30)
                history.append(f"swipe ({note})")

            elif act == "key":
                k = str(d.get("key", "back")).lower().strip()
                if k in _COMP_KEYS:
                    _comp_ask("ui", {"op": "key", "key": k}, timeout=30)
                    history.append(f"key {k} ({note})")
                else:
                    # enter/search/delete/go: Companion me key nahi —
                    # LLM screen ka button tap kare (agla step wahi karega)
                    history.append(f"key {k}: screen pe uska button tap karo")

            elif act == "open_url":
                url = str(d.get("url", "")).strip()
                if not url:
                    history.append("open_url: khaali url, skip")
                    continue
                if not url.startswith("http"):
                    url = "https://" + url
                _comp_ask("app_open", {"url": url}, timeout=60)
                history.append(f"open_url {url[:50]} ({note})")

            elif act == "shell":
                history.append("shell: companion pe allowed nahi, screen se karo")

            else:
                history.append(f"unknown action '{act}', skip")
                continue
        except Exception:
            # Transport fail (offline/pair/purana app) → caller ADB-fallback karega
            raise
        time.sleep(0.3)

    return (f"{max_steps} steps ho gaye par goal poora nahi hua, sir. "
            f"Last screen pe atka: {'; '.join(history[-2:]) if history else 'kuch nahi'}. "
            "Dobara chhote goal me tod ke bolo.")


def phone_agent(parameters: dict = None, response=None, player=None,
                session_memory=None) -> str:
    from or_client import client  # lazy: keeps import light

    params = parameters or {}
    goal = (params.get("goal", "") or "").strip()
    device = (params.get("device", "") or "").strip()
    try:
        max_steps = int(params.get("max_steps", DEFAULT_MAX_STEPS))
    except Exception:
        max_steps = DEFAULT_MAX_STEPS
    max_steps = max(2, min(20, max_steps))

    if not goal:
        return "Phone pe kya karu, sir? Goal batao — e.g. 'mummy ko WhatsApp pe call karo'."

    def _log(msg: str):
        print(f"[phone_agent] {msg[:120]}")
        if player:
            try:
                player.write_log(f"[phone] {msg[:70]}")
            except Exception:
                pass

    # Companion-first (bina ADB): default phone pe screen+tap Companion se.
    # Fail ho (offline/pair/purana app) to neeche ADB wala rasta.
    if _companion_path(device):
        _log(f"companion-path: {goal[:60]}")
        try:
            return _companion_run(goal, max_steps, _log)
        except Exception as e:
            _log(f"companion miss, ADB fallback: {str(e)[:80]}")

    err = _need_adb()
    if err:
        return err

    addr, disp, errmsg = _target_or_err(device)
    if not addr:
        return errmsg

    _log(f"goal: {goal} @ {disp}")
    # Fail-fast: offline phone pe poora loop chalane ka matlab nahi
    if not _is_online(addr):
        return (f"'{disp}' offline hai, sir. Pehle connect bolo, phir dobara bolo.")
    # Locked ho to memory password se khud kholo (fast, no LLM)
    try:
        if _is_locked(addr) is True:
            ok, msg = _do_unlock(addr)
            if not ok:
                return msg
    except Exception:
        pass
    # Fast-path: common goals 1 shot me, LLM round-trip zero
    try:
        fast = _fast_path(goal, addr, disp)
        if fast:
            _log(f"fast-path: {fast[:60]}")
            return fast
    except Exception as e:
        _log(f"fast-path miss: {e}")

    by_id: dict[int, dict] = {}
    history: list[str] = []
    taps: list[tuple[int, int]] = []

    for step in range(1, max_steps + 1):
        xml = _dump_xml(addr)
        if not xml:
            _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=8)
            time.sleep(1.0)
            xml = _dump_xml(addr)
            if not xml:
                return ("Phone ki screen nahi dikh rahi (off/locked?), sir. "
                        "Ek baar phone unlock karke dobara bolo.")
        els = _compact(xml)
        by_id = {e["i"]: e for e in els}

        prompt = (
            f"GOAL: {goal}\nSTEP: {step}/{max_steps}\n"
            f"HISTORY (last actions):\n"
            + ("\n".join(history[-6:]) if history else "(start — pehle zaroori screen kholo)")
            + f"\nSCREEN ELEMENTS (* = tappable):\n{_fmt(els)}"
        )
        try:
            d = client.chat_json(prompt, system=_SYSTEM, max_tokens=400)
        except Exception as e:
            return f"LLM se baat nahi ho payi, sir: {e}"

        act = str(d.get("action", "")).lower().strip()
        note = str(d.get("note", ""))
        _log(f"step{step}: {act} {note}")

        if act == "done":
            res = str(d.get("result", "")).strip() or "Ho gaya, sir."
            _log(f"DONE: {res}")
            return res
        if act == "fail":
            res = str(d.get("result", "")).strip() or "Nahi ho paya."
            _log(f"FAIL: {res}")
            return f"Nahi ho paya, sir: {res}"

        try:
            if act == "tap":
                e = by_id.get(int(d.get("id", -1)))
                if not e:
                    history.append(f"tap: galat id, skip")
                    continue
                taps.append((e["x"], e["y"]))
                if len(taps) >= 3 and taps[-1] == taps[-2] == taps[-3]:
                    return ("Ek hi jagah 3 baar tap kiya, aage nahi badh raha, sir. "
                            "Screen dekho — login ya popup ho sakta hai.")
                _run_adb(["-s", addr, "shell", "input", "tap",
                          str(e["x"]), str(e["y"])], timeout=10)
                history.append(f'tap [{e["i"]}] "{e["text"]}" ({note})')

            elif act == "type":
                txt = str(d.get("text", ""))
                if not txt:
                    history.append("type: khaali text, skip")
                    continue
                _run_adb(["-s", addr, "shell", "input", "text", _esc(txt)], timeout=10)
                history.append(f'type "{txt[:40]}" ({note})')

            elif act == "swipe":
                x1, y1, x2, y2 = (int(d.get(k, 500)) for k in ("x1", "y1", "x2", "y2"))
                _run_adb(["-s", addr, "shell", "input", "swipe",
                          str(x1), str(y1), str(x2), str(y2), "400"], timeout=10)
                history.append(f"swipe ({note})")

            elif act == "key":
                k = str(d.get("key", "back")).lower().strip()
                code = KEY_MAP.get(k, "KEYCODE_BACK")
                _run_adb(["-s", addr, "shell", "input", "keyevent", code], timeout=10)
                history.append(f"key {k} ({note})")

            elif act == "open_url":
                url = str(d.get("url", "")).strip()
                if not url:
                    history.append("open_url: khaali url, skip")
                    continue
                if not url.startswith("http"):
                    url = "https://" + url
                _run_adb(["-s", addr, "shell", "am", "start", "-a",
                          "android.intent.action.VIEW", "-d", url], timeout=12)
                history.append(f"open_url {url[:50]} ({note})")

            elif act == "shell":
                cmd = str(d.get("command", "")).strip()
                if not cmd or cmd.split()[0] not in _SAFE_SHELL:
                    history.append("shell: allowed nahi, skip")
                    continue
                _run_adb(["-s", addr, "shell", cmd], timeout=15)
                history.append(f"shell {cmd[:50]} ({note})")

            else:
                history.append(f"unknown action '{act}', skip")
                continue
        except Exception as e:
            history.append(f"step error: {e}")
        time.sleep(0.3)

    return (f"{max_steps} steps ho gaye par goal poora nahi hua, sir. "
            f"Last screen pe atka: {'; '.join(history[-2:]) if history else 'kuch nahi'}. "
            "Dobara chhote goal me tod ke bolo.")
