# actions/adb_control.py
# Momo ADB control — multiple Android devices via ADB.
#
# Devices auto-save to config/adb_devices.json with auto-detected model name,
# so user never repeats IPs. Optional nickname per device.
#
# Actions:
#   connect     → ip (+port 5555) + optional nickname → adb connect, auto-name, save
#   pair        → Android 11+ wireless: ip + port + pairing code
#   disconnect  → drop one device (nickname or address) / all
#   list        → adb devices + saved names
#   set_default → pick default device for voice commands without a name
#   rename      → set/change nickname: rename(old_nickname_or_address, new_name)
#   tap         → tap x y on device
#   swipe       → swipe x1 y1 x2 y2 [duration_ms]
#   type        → type text (spaces handled)
#   key         → keyevent: home | back | enter | volume_up ... or numeric code
#   open_app    → open by name or package (TV leanback auto, auto-search)
#   close_app   → force-stop by name or package + back to home
#   app_list    → installed packages (optional filter)
#   open_url    → open URL on device browser
#   shell       → raw shell command (advanced)
#   screenshot  → screencap to Desktop
#   info        → model, android version, battery

import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
STORE_PATH = BASE_DIR / "config" / "adb_devices.json"

KEY_MAP = {
    "home": "KEYCODE_HOME",
    "back": "KEYCODE_BACK",
    "enter": "KEYCODE_ENTER",
    "search": "KEYCODE_SEARCH",
    "menu": "KEYCODE_MENU",
    "power": "KEYCODE_POWER",
    "volume_up": "KEYCODE_VOLUME_UP",
    "volume_down": "KEYCODE_VOLUME_DOWN",
    "mute": "KEYCODE_VOLUME_MUTE",
    "endcall": "KEYCODE_ENDCALL",
    "end_call": "KEYCODE_ENDCALL",
    "play": "KEYCODE_MEDIA_PLAY_PAUSE",
    "play_pause": "KEYCODE_MEDIA_PLAY_PAUSE",
    "next": "KEYCODE_MEDIA_NEXT",
    "prev": "KEYCODE_MEDIA_PREVIOUS",
    "previous": "KEYCODE_MEDIA_PREVIOUS",
    "up": "KEYCODE_DPAD_UP",
    "down": "KEYCODE_DPAD_DOWN",
    "left": "KEYCODE_DPAD_LEFT",
    "right": "KEYCODE_DPAD_RIGHT",
    "ok": "KEYCODE_DPAD_CENTER",
    "center": "KEYCODE_DPAD_CENTER",
    "tab": "KEYCODE_TAB",
    "escape": "KEYCODE_ESCAPE",
    "esc": "KEYCODE_ESCAPE",
    "delete": "KEYCODE_DEL",
    "wake": "KEYCODE_WAKEUP",
    "sleep": "KEYCODE_SLEEP",
}


def _adb_bin() -> str | None:
    found = shutil.which("adb")
    if found:
        return found
    # Fallback: common install spots (user downloaded zip but forgot PATH)
    home = Path.home()
    candidates = [
        home / "platform-tools" / "adb.exe",
        Path(r"C:\platform-tools\adb.exe"),
        Path(str(home / "AppData" / "Local" / "Android" / "Sdk" / "platform-tools" / "adb.exe")),
        Path(str(home / "Downloads" / "platform-tools" / "adb.exe")),
    ]
    for c in candidates:
        try:
            if c.exists():
                return str(c)
        except Exception:
            continue
    return None


def _need_adb() -> str | None:
    if not _adb_bin():
        return (
            "ADB not found. Install Android Platform Tools and add `adb` to PATH "
            "(https://developer.android.com/tools/adb), then retry, sir."
        )
    return None


def _run_adb(args: list[str], timeout: int = 15) -> subprocess.CompletedProcess:
    # encoding=utf-8 zaroori: Hindi/emoji wale UI dump cp1252 me crash karte hain
    return subprocess.run(
        [_adb_bin() or "adb"] + args,
        capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",
    )


def _load_store() -> dict:
    if not STORE_PATH.exists():
        return {"devices": [], "default": None}
    try:
        data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"devices": [], "default": None}
        data.setdefault("devices", [])
        data.setdefault("default", None)
        return data
    except Exception:
        return {"devices": [], "default": None}


def _save_store(store: dict) -> None:
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STORE_PATH.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


# ── device-name cleanup (Hindi postpositions + TV aliases) ──────────
# Model kabhi-kabhi device me "tv par", "tv pe", "smart tv me" bhej deta
# hai — seedha match fail ho jata tha aur galat device (default phone)
# pe kaam ho jata tha. Isliye pehle safai, phir TV-alias match.
_DEVICE_POSTPOSITIONS = (
    "par", "pr", "pe", "per", "me", "mein", "main", "ko", "ka", "ki",
    "ke", "se", "on", "in", "at",
)

_TV_HINTS = (
    "tv", "t v", "television", "smart tv", "smarttv", "android tv",
    "mi tv", "mitv", "xiaomi", "fire tv", "firetv", "google tv",
    "bravia", "mibox", "mi stick", "chromecast",
)


def _clean_device_ident(raw: str) -> str:
    q = re.sub(r"\s+", " ", (raw or "").strip().lower())
    # "tv par" → "tv", "smart tv me" → "smart tv"
    for _ in range(2):
        hit = False
        for post in sorted(_DEVICE_POSTPOSITIONS, key=len, reverse=True):
            if q.endswith(" " + post):
                q = q[: -len(post)].strip()
                hit = True
                break
        if not hit:
            break
    return re.sub(r"\s+", " ", q).strip(" -,.!")


def _is_tv_hint(s: str) -> bool:
    q = f" {(s or '').lower()} "
    return any(h in q or q.strip() == h for h in _TV_HINTS)


def _is_tv_like_entry(d: dict) -> bool:
    blob = f"{d.get('nickname', '')} {d.get('auto_name', '')} {d.get('address', '')}".lower()
    return any(h in blob for h in ("tv", "mitv", "mibox", "bravia", "firetv",
                                   "fire tv", "android tv", "google tv", "chromecast"))


# Spoken-app cleanup: "youtube khol" / "instagram kholo" / "open chrome"
# → "youtube" / "instagram" / "chrome". (Same idea as PC open_app.)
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


def _clean_spoken(raw: str) -> str:
    q = re.sub(r"\s+", " ", (raw or "").strip().lower())
    for prefix in sorted(_STRIP_LEADING, key=len, reverse=True):
        if q.startswith(prefix + " ") or q == prefix:
            q = q[len(prefix):].strip()
            break
    for suffix in sorted(_STRIP_TRAILING, key=len, reverse=True):
        if q.endswith(" " + suffix):
            q = q[: -len(suffix)].strip()
            break
    return re.sub(r"\s+", " ", q).strip()


def _find_saved(store: dict, ident: str) -> dict | None:
    key = _norm(ident)
    if not key:
        return None
    for d in store["devices"]:
        if _norm(d.get("nickname", "")) == key or _norm(d.get("address", "")) == key:
            return d
        # bare IP match (without port)
        addr = (d.get("address") or "")
        if key == _norm(addr.split(":")[0]):
            return d
    # Hindi postposition safai: "tv par" / "tv pe" → "tv"
    cleaned = _clean_device_ident(ident)
    if cleaned and cleaned != key:
        for d in store["devices"]:
            if _norm(d.get("nickname", "")) == cleaned or _norm(d.get("address", "")) == cleaned:
                return d
            addr = (d.get("address") or "")
            if cleaned == _norm(addr.split(":")[0]):
                return d
    # TV alias: "television" / "smart tv" / "mi tv" → saved TV device
    if _is_tv_hint(ident) or _is_tv_hint(cleaned):
        for d in store["devices"]:
            if _is_tv_like_entry(d):
                return d
    return None


def _shell_prop(address: str, prop: str) -> str:
    try:
        r = _run_adb(["-s", address, "shell", "getprop", prop], timeout=8)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _auto_name(address: str) -> str:
    model = _shell_prop(address, "ro.product.model")
    brand = _shell_prop(address, "ro.product.brand")
    if model:
        name = f"{brand} {model}".strip() if brand else model
        return re.sub(r"\s+", " ", name)[:40]
    # USB serial fallback
    return address


def _resolve_target(store: dict, device: str = "") -> tuple[str | None, str]:
    """Returns (address, display) or (None, error_message)."""
    ident = (device or "").strip()
    if ident:
        saved = _find_saved(store, ident)
        if saved:
            return saved["address"], saved.get("nickname") or saved.get("auto_name") or saved["address"]
        # raw address given directly (not saved yet)
        if re.match(r"^[\w.\-]+(:\d+)?$", ident):
            return ident, ident
        opts = ", ".join(
            f"{d.get('nickname') or d.get('auto_name') or d['address']}" for d in store["devices"]
        ) or "no saved devices"
        return None, f"Device '{ident}' not known, sir. Saved: {opts}. Say connect first."

    # No device given → default → single saved → single live
    if store.get("default"):
        saved = _find_saved(store, store["default"])
        if saved:
            return saved["address"], saved.get("nickname") or saved.get("auto_name") or saved["address"]
    if len(store["devices"]) == 1:
        d = store["devices"][0]
        return d["address"], d.get("nickname") or d.get("auto_name") or d["address"]
    if not store["devices"]:
        return None, "No ADB device saved yet, sir. Say e.g. 'connect my phone 192.168.1.10'."
    opts = ", ".join(
        f"{d.get('nickname') or d.get('auto_name') or d['address']}" for d in store["devices"]
    )
    return None, f"Which device, sir? Saved: {opts}. Set one as default."


def _remember(address: str, nickname: str = "") -> dict:
    """Insert/update saved device, returns the entry."""
    store = _load_store()
    auto = _auto_name(address)
    nick = (nickname or "").strip()
    existing = _find_saved(store, address)
    if existing:
        existing["address"] = address
        existing["auto_name"] = auto or existing.get("auto_name", address)
        if nick:
            existing["nickname"] = nick
        existing["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    else:
        if not nick:
            # auto nickname from model, deduped
            base = re.sub(r"[^\w]+", "_", auto.lower()).strip("_") or "phone"
            nick = base
            i = 2
            taken = {_norm(d.get("nickname", "")) for d in store["devices"]}
            while _norm(nick) in taken:
                nick = f"{base}_{i}"
                i += 1
        store["devices"].append({
            "nickname": nick,
            "address": address,
            "auto_name": auto or address,
            "last_seen": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
        existing = store["devices"][-1]
    if not store.get("default"):
        store["default"] = existing.get("nickname") or existing["address"]
    _save_store(store)
    try:
        _kick_app_index(address, existing.get("nickname", ""))
    except Exception:
        pass
    return existing


# ── connection ops ───────────────────────────────────────────────

def _do_connect(ip: str, port: str = "5555", nickname: str = "") -> str:
    err = _need_adb()
    if err:
        return err
    ip = (ip or "").strip()
    if not ip:
        return "Please tell the device IP, sir. E.g. connect 192.168.1.10."
    address = ip if ":" in ip else f"{ip}:{port or '5555'}"
    try:
        r = _run_adb(["connect", address], timeout=12)
        out = ((r.stdout or "") + " " + (r.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return (f"Connection to {address} timed out, sir. "
                "Phone same WiFi pe hai? VPN off karo, aur router me AP isolation off rakho.")
    if re.search(r"connected to", out, re.I):
        entry = _remember(address, nickname)
        disp = entry.get("nickname") or entry.get("auto_name") or address
        return f"Connected to {entry.get('auto_name', address)} as '{disp}', sir. Saved — no need to repeat the IP."
    if "already connected" in out.lower():
        entry = _remember(address, nickname)
        return f"Already connected to '{entry.get('nickname')}', sir."
    low = out.lower()
    if "refused" in low or "failed to connect" in low or "no route" in low:
        return (f"Could not connect to {address}, sir. ({out[:100]}) "
                "Phone ne refuse kiya — 2 kaaran hote hai: (1) port badal gaya, Scan dobara dabao; "
                "(2) pehli baar hai to Pairing Code dalke Connect dabao.")
    if "unauthorized" in low:
        return (f"Phone ne allow nahi kiya, sir. Phone pe aaya 'Allow wireless debugging?' "
                "prompt accept karo, phir Connect dobara dabao.")
    return f"Could not connect to {address}, sir. ({out[:120]}) Make sure wireless debugging is ON."


def _do_pair(ip: str, port: str, code: str) -> str:
    err = _need_adb()
    if err:
        return err
    if not ip or not port or not code:
        return "For pairing I need IP, pairing port and the 6-digit code, sir."
    try:
        r = _run_adb(["pair", f"{ip}:{port}", code.strip()], timeout=15)
        out = ((r.stdout or "") + " " + (r.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return "Pairing timed out, sir."
    if "success" in out.lower():
        return f"Paired with {ip}, sir. Now say connect {ip} to finish."
    return f"Pairing failed, sir. ({out[:150]})"


def _split_host_port(ip: str, port: str = "") -> tuple[str, str]:
    ip = (ip or "").strip()
    port = (port or "").strip()
    if ":" in ip and not port:
        host, _, p = ip.rpartition(":")
        if p.isdigit():
            return host.strip(), p
    return ip, port or "5555"


def _do_pair_then_connect(ip: str, port: str, code: str, nickname: str = "") -> str:
    """One-shot: pair with code, then auto-connect (finds fresh connect port)."""
    err = _need_adb()
    if err:
        return err
    host, pair_port = _split_host_port(ip, port)
    code = (code or "").strip()
    if not host or not pair_port or not code:
        return ("Pairing ke liye IP + Port + 6-digit code teeno chahiye, sir. "
                "Phone me 'Pair device with pairing code' kholo — wahi teeno dikhenge.")
    pair_res = _do_pair(host, pair_port, code)
    if "Paired with" not in pair_res:
        return pair_res  # already a clear message
    # Pair ok → connect port alag hota hai; WiFi scan se fresh port dhoondo
    connect_addr = ""
    try:
        from actions.adb_discovery import scan as mdns_scan
        found = mdns_scan(timeout=3.0)
        for d in found:
            ips = d.get("addresses", [])
            if d.get("kind") == "connect" and ips and ips[0] == host:
                connect_addr = f"{ips[0]}:{d['port']}" if d.get("port") else ips[0]
                break
    except Exception:
        pass
    if not connect_addr:
        return (f"{pair_res} Connect port scan me nahi mila, sir. "
                "Phone ki Wireless debugging wali main screen ka 'IP address & Port' batao, "
                "ya Scan dabake Connect karo.")
    conn_res = _do_connect(connect_addr, nickname=nickname)
    return f"{pair_res}\n{conn_res}"


def _do_disconnect(device: str = "", all_: bool = False) -> str:
    err = _need_adb()
    if err:
        return err
    store = _load_store()
    if all_:
        try:
            _run_adb(["disconnect"], timeout=10)
        except Exception:
            pass
        store["devices"] = []
        store["default"] = None
        _save_store(store)
        return "Disconnected all devices and cleared the saved list, sir."
    if not device:
        return "Which device to disconnect, sir? Give nickname or IP."
    saved = _find_saved(store, device)
    address = saved["address"] if saved else device
    try:
        _run_adb(["disconnect", address], timeout=10)
    except Exception:
        pass
    if saved:
        store["devices"] = [d for d in store["devices"] if d is not saved]
        if store.get("default") in (saved.get("nickname"), saved.get("address")):
            store["default"] = (store["devices"][0].get("nickname")
                                if store["devices"] else None)
        _save_store(store)
        return f"Disconnected '{saved.get('nickname')}', sir."
    return f"Disconnected {address}, sir."


def _do_list() -> str:
    err = _need_adb()
    if err:
        return err
    store = _load_store()
    try:
        r = _run_adb(["devices", "-l"], timeout=10)
        lines = [ln for ln in (r.stdout or "").splitlines()[1:] if ln.strip()]
    except Exception as e:
        return f"Could not list devices: {e}"
    if not lines and not store["devices"]:
        return "No devices connected or saved, sir."
    out = []
    for ln in lines:
        parts = ln.split()
        serial, state = parts[0], (parts[1] if len(parts) > 1 else "?")
        saved = _find_saved(store, serial)
        tag = f" ('{saved['nickname']}' — {saved.get('auto_name', '')})" if saved else " (unsaved)"
        mark = " [default]" if store.get("default") in (
            saved.get("nickname") if saved else None, serial) else ""
        out.append(f"• {serial} — {state}{tag}{mark}")
    for d in store["devices"]:
        if not any(d["address"] in ln for ln in lines):
            out.append(f"• {d['address']} — offline ('{d.get('nickname')}')")
    return "Devices:\n" + "\n".join(out)


# ── control ops ──────────────────────────────────────────────────

def _live_devices() -> list[tuple[str, str]]:
    """Live `adb devices` → [(serial, state)]."""
    try:
        r = _run_adb(["devices"], timeout=10)
        out: list[tuple[str, str]] = []
        for ln in (r.stdout or "").splitlines()[1:]:
            parts = ln.strip().split()
            if len(parts) >= 2:
                out.append((parts[0], parts[1]))
        return out
    except Exception:
        return []


def _try_direct_connect(address: str, timeout: int = 10) -> bool:
    """`adb connect <address>` (adb khud mDNS naam resolve kar leta hai).
    Returns True agar uske baad address live-online hai."""
    try:
        r = _run_adb(["connect", address], timeout=timeout)
        out = ((r.stdout or "") + " " + (r.stderr or "")).lower()
        if "connected to" in out or "already connected" in out:
            return True
    except Exception:
        pass
    try:
        return any(s == address and st == "device" for s, st in _live_devices())
    except Exception:
        return False


def _mdns_reconnect(saved: dict, store: dict | None = None) -> str | None:
    """mDNS scan karke SAME device ko fresh IP:port pe dhoondho (WiFi port
    change / DHCP IP change case), connect karo. Returns fresh address ya None.

    NOTE: mDNS instance naam (adb-XXXX) saved "ip:port" se match nahi ho
    sakta — isliye identity brand+model (getprop) se verify hoti hai.
    Pehle se jude ya saved devices ko disconnect NAHI karte (TV safe)."""
    try:
        from actions.adb_discovery import scan as mdns_scan
        found = mdns_scan(timeout=3.0)
    except Exception as e:
        print(f"[ADB] ⚠️ mdns scan failed: {e}")
        return None
    if not found:
        return None
    saved_addr = (saved.get("address") or "").lower()
    saved_ip = saved_addr.split(":")[0]
    try:
        live_all = {s for s, _ in _live_devices()}
        live_online = {s for s, st in _live_devices() if st == "device"}
    except Exception:
        live_all, live_online = set(), set()
    try:
        saved_all = {(d.get("address") or "").lower()
                     for d in (store or _load_store()).get("devices", [])}
    except Exception:
        saved_all = {saved_addr}
    cands: list[tuple[int, str]] = []
    for d in found:
        if d.get("kind") != "connect":
            continue
        ips = d.get("addresses", [])
        if not ips or not d.get("port"):
            continue
        addr = f"{ips[0]}:{d['port']}"
        score = 0 if ips[0] == saved_ip else 1  # same LAN IP pehle, baaki model-verify
        cands.append((score, addr))
    cands.sort()
    for _, addr in cands:
        if addr not in live_online and not _try_direct_connect(addr, timeout=6):
            continue
        if _same_physical_device(saved, addr):
            return addr
        # Galat device nikla: sirf tabhi disconnect karo jab humne khud
        # abhi joda ho AUR wo saved list me na ho (TV / pehle-jude safe).
        if addr not in live_all and addr.lower() not in saved_all:
            try:
                _run_adb(["disconnect", addr], timeout=8)
            except Exception:
                pass
    return None


def _same_physical_device(saved: dict, live_serial: str) -> bool:
    """Live serial kya saved entry wala hi phone hai? (model compare)."""
    try:
        model = _shell_prop(live_serial, "ro.product.model") or ""
        brand = _shell_prop(live_serial, "ro.product.brand") or ""
        ident = f"{brand} {model}".strip().lower()
        auto = (saved.get("auto_name") or "").lower()
        return bool(ident) and bool(auto) and (ident in auto or auto in ident)
    except Exception:
        return False


def _target_or_err(device: str) -> tuple[str | None, str, str]:
    store = _load_store()
    addr, disp = _resolve_target(store, device)
    if not addr:
        return None, "", disp  # disp holds error text
    try:
        live = _live_devices()
        online = [s for s, st in live if st == "device"]
        if addr in online:
            return addr, disp, ""

        saved = _find_saved(store, addr) or _find_saved(store, disp)
        nick = (saved.get("nickname") if saved else "") or disp

        # 1) single live device — SIRF tabhi shift karo jab wahi phone ho
        #    (pehle blind-shift tha: TV manga, phone live → galat device pe kaam!)
        if len(online) == 1:
            fresh = online[0]
            if not (device or "").strip() or (saved and _same_physical_device(saved, fresh)):
                if saved and saved.get("address") != fresh:
                    saved["address"] = fresh
                    saved["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    _save_store(store)
                    print(f"[ADB] 🔄 '{nick}' stale {addr} → live {fresh}")
                return fresh, nick or fresh, ""

        # 2) self-heal: seedha reconnect (TV ka stable :5555 / mDNS naam /
        #    wahi IP:port — dropped connection, bina scan ke jud jata hai)
        if _try_direct_connect(addr):
            print(f"[ADB] 🔌 auto-reconnected {addr}")
            if saved:
                saved["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                _save_store(store)
            return addr, nick, ""

        # 3) self-heal: mDNS rescan — phone ka WiFi port badal gaya ho to
        #    fresh IP:port dhoondh ke jodo (pairing purani, code nahi lagega)
        if saved:
            fresh = _mdns_reconnect(saved, store)
            if fresh:
                saved["address"] = fresh
                saved["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                _save_store(store)
                print(f"[ADB] 🔄 auto-reconnect '{nick}': {addr} → {fresh}")
                try:
                    _kick_app_index(fresh, nick)
                except Exception:
                    pass
                return fresh, nick, ""

        # 4) haar maan li — imaandaar message, kya try kiya sab batao
        if online:
            def _lbl(s: str) -> str:
                e = _find_saved(store, s)
                return f"'{e.get('nickname')}'" if e and e.get("nickname") else s
            opts = ", ".join(_lbl(s) for s in online)
            return None, "", (f"'{disp}' ({addr}) offline hai, sir. "
                              f"Live devices: {opts}. Rescan+reconnect try kiya, nahi juda.")
        hint = ("TV" if "tv" in nick.lower() or ":5555" in addr
                else "phone me Wireless debugging ON hai")
        return None, "", (f"'{disp}' se jud nahi paya, sir (rescan bhi kiya). "
                          f"Check karo {hint}, phir dobara bolo.")
    except Exception:
        pass
    return addr, disp, ""


# Common name → tokens actually found in package names.
# (e.g. BGMI lives in com.pubg.imobile — "bgmi" appears nowhere in it)
_APP_ALIASES: dict[str, list[str]] = {
    "bgmi": ["pubg", "imobile", "battlegrounds"],
    "pubg": ["pubg", "imobile"],
    "cod": ["callofduty", "codmobile", "activision"],
    "callofduty": ["callofduty", "activision"],
    "freefire": ["freefire", "garena"],
    "ff": ["freefire", "garena"],
    "coc": ["clashofclans", "supercell"],
    "clashofclans": ["clashofclans", "supercell"],
    "candy": ["candycrush", "king"],
    "candycrush": ["candycrush"],
    "subway": ["subwaysurf", "sybo"],
    "subwaysurfers": ["subwaysurf"],
    "ludo": ["ludoking", "ludo"],
    "ludoking": ["ludoking"],
    "whatsapp": ["whatsapp"],
    "watsapp": ["whatsapp"],
    "whatsappbusiness": ["whatsapp"],
    "facebook": ["facebook", "katana"],
    "fb": ["facebook", "katana"],
    "messenger": ["messenger", "orca"],
    "instagram": ["instagram"],
    "insta": ["instagram"],
    "threads": ["threads", "instagram"],
    "snapchat": ["snapchat"],
    "snap": ["snapchat"],
    "telegram": ["telegram"],
    "tg": ["telegram"],
    "twitter": ["twitter"],
    "x": ["twitter"],
    "youtube": ["youtube"],
    "yt": ["youtube"],
    "youtubemusic": ["music"],
    "ytmusic": ["music"],
    "studio": ["studio", "creator"],
    "ytstudio": ["studio", "creator"],
    "youtubestudio": ["studio", "creator"],
    "chrome": ["chrome"],
    "gmail": ["gmail", "googlemail", "gm"],
    "maps": ["maps"],
    "googlemaps": ["maps"],
    "photos": ["photos"],
    "googlephotos": ["photos"],
    "drive": ["drive", "docs"],
    "googledrive": ["drive", "docs"],
    "gpay": ["gpay", "tez"],
    "googlepay": ["gpay", "tez"],
    "paytm": ["paytm"],
    "phonepe": ["phonepe"],
    "bhim": ["bhim", "upi"],
    "amazon": ["amazon"],
    "flipkart": ["flipkart"],
    "myntra": ["myntra"],
    "zomato": ["zomato"],
    "swiggy": ["swiggy"],
    "ola": ["ola"],
    "uber": ["uber"],
    "irctc": ["irctc"],
    "hotstar": ["hotstar"],
    "jiohotstar": ["hotstar"],
    "netflix": ["netflix", "ninja"],
    "prime": ["amazonvideo", "primevideo"],
    "primevideo": ["amazonvideo"],
    "sonyliv": ["sonyliv"],
    "zeefive": ["zee5"],
    "zee5": ["zee5"],
    "spotify": ["spotify"],
    "jiosavan": ["jiosaavn", "saavn"],
    "saavn": ["saavn"],
    "wynk": ["wynk"],
    "gaana": ["gaana"],
    "mxplayer": ["mxtech", "mxplayer"],
    "mx": ["mxtech", "mxplayer"],
    "vlc": ["videolan", "vlc"],
    "kodi": ["kodi", "xbmc"],
    "stremio": ["stremio"],
    "kine": ["kinemaster"],
    "kinemaster": ["kinemaster"],
    "capcut": ["capcut", "bytedance"],
    "vn": ["vlognow", "vnvideo"],
    "lightroom": ["lightroom", "adobe"],
    "picsart": ["picsart"],
    "camera": ["camera"],
    "clock": ["clock", "deskclock"],
    "alarm": ["clock"],
    "calculator": ["calculator"],
    "calc": ["calculator"],
    "calendar": ["calendar"],
    "contacts": ["contacts"],
    "dialer": ["dialer", "incallui"],
    "phone": ["dialer", "incallui"],
    "messages": ["messaging", "message"],
    "sms": ["messaging"],
    "settings": ["settings"],
    "playstore": ["vending", "playstore"],
    "playgames": ["playgames"],
    "files": ["filemanager", "myfiles"],
    "filemanager": ["filemanager"],
    "gallery": ["gallery"],
    "notes": ["notes", "keep"],
    "keep": ["keep"],
    "docs": ["docs"],
    "sheets": ["sheets"],
    "slides": ["slides"],
    "meet": ["meet"],
    "duo": ["duo"],
    "teams": ["teams"],
    "zoom": ["zoom"],
    "skype": ["skype"],
    "linkedin": ["linkedin"],
    "naukri": ["naukri"],
    "groww": ["groww"],
    "zerodha": ["zerodha", "kite"],
    "kite": ["kite"],
    "cred": ["cred"],
    "payzapp": ["payzapp"],
    "bharti": ["airtel"],
    "airtel": ["airtel"],
    "jio": ["jio"],
    "myjio": ["myjio"],
    "vi": ["myvi"],
}

_LITE_MARKERS = ("lite", ".go", "beta")

# Spin-off suffixes: the MAIN app wins over derivatives.
# (instagram beats com.instagram.edits / basel, youtube beats ...creator/...music)
_VARIANT_MARKERS = (
    "edits", "basel", "studio", "creator", "music",
    "lite", "go", "beta", "business", "pro", "plus", "mini", "clone",
)


def _variant_penalty(p: str, token: str) -> float:
    """+2 if `token` is a full dot-segment but a spin-off word follows it.

    com.instagram.edits vs com.instagram.android for token 'instagram':
    'edits' follows → penalty, main app wins. Exact/tail matches unaffected
    when the variant word IS what was asked (e.g. token 'music').
    """
    segs = p.lower().split(".")
    if token and token in segs:
        idx = max(i for i, s in enumerate(segs) if s == token)
        if any(s in _VARIANT_MARKERS for s in segs[idx + 1:]):
            return 2.0
    return 0.0


def _tail_bonus(p: str, token: str) -> float:
    return -0.5 if token and p.lower().rsplit(".", 1)[-1] == token else 0.0


def _pick_package(pm_output: str, keyword: str, tv: bool = False) -> str | None:
    """Pure helper: best package match for a keyword from `pm list packages`."""
    kw = re.sub(r"[\s._\-]+", "", _clean_spoken(keyword))
    if not kw:
        return None
    pkgs = []
    for line in (pm_output or "").splitlines():
        line = line.strip()
        if line.startswith("package:"):
            pkgs.append(line[len("package:"):].strip())
    if not pkgs:
        return None

    def _lite_penalty(p: str) -> float:
        pl = p.lower()
        return 0.5 if any(m in pl for m in _LITE_MARKERS) else 0.0

    def _tv_bonus(p: str) -> float:
        if not tv:
            return 0.0
        tv_markers = (".tv", "leanback", "ninja", "livingroom", ".tvoem", "android.tv")
        return -2.0 if any(m in p.lower() for m in tv_markers) else 0.0

    scored: list[tuple[float, str]] = []

    def _score_token(token: str, base: float) -> None:
        for p in pkgs:
            norm = re.sub(r"[\s._\-]+", "", p.lower())
            if token == norm or norm.endswith(token) or norm.startswith(token):
                score = base
            elif token in norm:
                score = base + 1.0
            else:
                continue
            scored.append((score + _lite_penalty(p) + _tv_bonus(p)
                           + _variant_penalty(p, token) + _tail_bonus(p, token), p))

    # 1) direct keyword
    _score_token(kw, 0.0)
    # 2) aliases (bgmi → pubg/imobile ...)
    for token in _APP_ALIASES.get(kw, []):
        _score_token(token, 0.5)

    if scored:
        scored.sort(key=lambda t: (t[0], len(t[1])))
        return scored[0][1]

    # 3) fuzzy fallback for typos (facebok, watsapp ...) — stdlib only
    import difflib
    norms = [re.sub(r"[\s._\-]+", "", p.lower()) for p in pkgs]
    tails = [p.rsplit(".", 1)[-1].lower() for p in pkgs]
    for cand in difflib.get_close_matches(kw, norms + tails, n=5, cutoff=0.6):
        for p, norm, tail in zip(pkgs, norms, tails):
            if cand in (norm, tail):
                return p
    return None


def _is_tv(addr: str) -> bool:
    chars = (_shell_prop(addr, "ro.build.characteristics") or "").lower()
    return "tv" in chars


def _launch_package(addr: str, pkg: str, tv: bool) -> str | None:
    """Tries TV+phone launcher categories. Returns working category or None."""
    cats = (["android.intent.category.LEANBACK_LAUNCHER",
             "android.intent.category.LAUNCHER"] if tv else
            ["android.intent.category.LAUNCHER",
             "android.intent.category.LEANBACK_LAUNCHER"])
    for cat in cats:
        r = _run_adb(["-s", addr, "shell", "monkey", "-p", pkg,
                      "-c", cat, "1"], timeout=12)
        out = (r.stdout or "") + (r.stderr or "")
        if "No activities found" not in out:
            return cat
    return None


def _pm_list(addr: str) -> str:
    r = _run_adb(["-s", addr, "shell", "pm", "list", "packages"], timeout=15)
    return r.stdout or ""


def _resolve_pkg(addr: str, pkg: str, app: str, tv: bool, key: str = "") -> tuple[str | None, str]:
    """Spoken/app name → package via cached index (alias→labels→segments)."""
    if pkg:
        return pkg, "direct"
    if not (app or "").strip():
        return None, ""
    try:
        from actions.adb_apps import resolve_app, device_key
        run = lambda a, t=15: (_run_adb(["-s", addr] + a, timeout=t).stdout or "")
        return resolve_app(addr, key or device_key("", addr), app, "", tv, run)
    except Exception:
        # Fallback: old direct search (no cache)
        try:
            found = _pick_package(_pm_list(addr), app, tv)
            return (found, "searched") if found else (None, "")
        except Exception:
            return None, ""


def _kick_app_index(address: str, nickname: str = "") -> None:
    """Background me app index refresh — connect ke turant baad, user ko wait nahi."""
    try:
        from actions.adb_apps import refresh_in_background, load_cache, is_stale, device_key
        key = device_key(nickname, address)
        cache = load_cache(key)
        if cache and not is_stale(cache):
            return
        run = lambda a, t=20: (_run_adb(["-s", address] + a, timeout=t).stdout or "")
        refresh_in_background(key, run, full=True)
    except Exception as e:
        print(f"[ADB] ⚠️ app index kick failed: {e}")


def _token_from_pkg(pkg: str) -> str:
    parts = re.split(r"[._\-]+", pkg.lower())
    stop = {"com", "android", "google", "app", "mobile", "tv"}
    for p in reversed(parts):
        if p and p not in stop and len(p) > 2:
            return p
    return parts[-1] if parts else pkg


def _esc(text: str) -> str:
    # adb shell input text needs %s for spaces and escaping of special chars
    t = (text or "").strip()
    t = t.replace(" ", "%s")
    return re.sub(r"([\'\"\(\)\&\|\;\<\>\!\$])", r"\\\1", t)


_ON_WORDS  = ("on", "chalu", "chaalu", "khol", "kholo", "enable", "start", "true", "1")
_OFF_WORDS = ("off", "band", "disable", "stop", "false", "0")


def _on_off(s: str, default: str = "toggle") -> str:
    q = _norm(s)
    if q in _ON_WORDS:
        return "on"
    if q in _OFF_WORDS:
        return "off"
    return default


def _tap_text(addr: str, patterns: list[str]) -> bool:
    """Screen pe text/desc wala button dhoondh ke tap karo (no LLM, no coords).

    Pehle exact match, phir contains — shortest label first. Quick-settings
    tile (torch) aur recents 'Clear all' jaise kaam isi se hote hain.
    """
    from actions.phone_agent import _dump_xml  # lazy: phone_agent imports us
    import xml.etree.ElementTree as ET

    xml = _dump_xml(addr)
    if not xml:
        return False
    try:
        root = ET.fromstring(xml)
    except Exception:
        return False
    pats = [p.lower() for p in patterns]
    exact: list[tuple[int, int, int]] = []
    partial: list[tuple[int, int, int]] = []
    for node in root.iter("node"):
        for attr in ("text", "content-desc"):
            t = (node.get(attr) or "").strip()
            if not t:
                continue
            tl = t.lower()
            m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.get("bounds", "") or "")
            if not m:
                continue
            x1, y1, x2, y2 = map(int, m.groups())
            if x2 <= x1 or y2 <= y1:
                continue
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            if tl in pats:
                exact.append((len(t), cx, cy))
            elif any(p in tl or tl in p for p in pats):
                partial.append((len(t), cx, cy))
    for _, cx, cy in sorted(exact) + sorted(partial):
        try:
            _run_adb(["-s", addr, "shell", "input", "tap", str(cx), str(cy)], timeout=8)
            return True
        except Exception:
            continue
    return False


def _switch_state(addr: str, kind: str) -> str | None:
    """settings global se on/off padho: '1' | '0' | None."""
    try:
        key = {"wifi": "wifi_on", "bluetooth": "bluetooth_on"}[kind]
        r = _run_adb(["-s", addr, "shell", "settings", "get", "global", key], timeout=8)
        v = (r.stdout or "").strip()
        return "on" if v == "1" else ("off" if v == "0" else None)
    except Exception:
        return None


def _get_phone_password() -> str:
    """memory/long_term.json se phone PIN/password nikaalo.

    Keys checked: notes.phone_password, 'other notes'.phone_password,
    ya koi bhi category me phone_password / phone_pin / pin / password.
    """
    try:
        mem_path = BASE_DIR / "memory" / "long_term.json"
        data = json.loads(mem_path.read_text(encoding="utf-8"))
        # 1) seedhe known jagah
        for cat in ("notes", "other notes", "other_notes"):
            v = ((data.get(cat) or {}).get("phone_password") or {})
            if isinstance(v, dict) and str(v.get("value", "")).strip():
                return str(v["value"]).strip()
            if isinstance(v, str) and v.strip():
                return v.strip()
        # 2) kahi bhi phone/pin/password jaisa key
        for cat, items in data.items():
            if not isinstance(items, dict):
                continue
            for key, entry in items.items():
                kl = key.lower()
                if ("password" in kl or "pin" in kl) and "phone" in kl:
                    val = entry.get("value") if isinstance(entry, dict) else entry
                    if val and str(val).strip():
                        return str(val).strip()
        # 3) last resort: notes me akela pin/password key
        for cat in ("notes",):
            for key in ("pin", "password", "lock_pin", "screen_lock"):
                entry = (data.get(cat) or {}).get(key)
                val = entry.get("value") if isinstance(entry, dict) else entry
                if val and str(val).strip():
                    return str(val).strip()
    except Exception as e:
        print(f"[ADB] ⚠️ password load failed: {e}")
    return ""


def _is_online(addr: str) -> bool:
    try:
        r = _run_adb(["-s", addr, "shell", "echo", "ok"], timeout=8)
        return r.returncode == 0 and "ok" in (r.stdout or "")
    except Exception:
        return False


def _is_locked(addr: str) -> bool | None:
    """True=locked, False=unlocked, None=pata nahi chala."""
    # Method 1: dumpsys window — mShowingLockscreen (kuch ROM me line hoti hi nahi)
    try:
        r = _run_adb(["-s", addr, "shell", "dumpsys", "window"], timeout=10)
        low_nospace = (r.stdout or "").lower().replace(" ", "")
        if "mshowinglockscreen=true" in low_nospace:
            return True
        if "mshowinglockscreen=false" in low_nospace:
            return False
        if "mdreaminglockscreen=true" in low_nospace:
            return True
    except Exception:
        pass
    # Method 2: dumpsys trust — deviceLocked (main user wali pehli line; Secure Folder baad me)
    try:
        r = _run_adb(["-s", addr, "shell", "dumpsys", "trust"], timeout=10)
        m = re.search(r"devicelocked=(\d)", (r.stdout or "").lower().replace(" ", ""))
        if m:
            return m.group(1) == "1"
    except Exception:
        pass
    # Method 3: koi real app focused hai → unlocked (keyguard pe mFocusedApp keyguard hota hai)
    try:
        focus = _current_package(addr)
        if focus and "keyguard" not in focus.lower() and "systemui" not in focus.lower():
            return False
    except Exception:
        pass
    return None


def _current_package(addr: str) -> str:
    try:
        r = _run_adb(["-s", addr, "shell", "dumpsys", "activity", "activities"], timeout=10)
        out = r.stdout or ""
        m = re.search(r"(?:mFocusedApp|topResumedActivity|ResumedActivity)[^\n]*?([a-zA-Z][\w.]*\/)", out)
        if m:
            return m.group(1).rstrip("/").strip()
        m = re.search(r"mFocusedApp[^\n]*? ([a-z][\w.]+)", out)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    try:
        r = _run_adb(["-s", addr, "shell", "dumpsys", "window"], timeout=10)
        m = re.search(r"mCurrentFocus[^\n]*? ([a-z][\w.]+)\/", r.stdout or "")
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def _pid_alive(addr: str, pkg: str) -> bool:
    try:
        r = _run_adb(["-s", addr, "shell", "pidof", pkg], timeout=8)
        if (r.stdout or "").strip():
            return True
        # kuch ROM me pidof nahi — ps fallback
        r2 = _run_adb(["-s", addr, "shell", "ps", "-A"], timeout=10)
        return pkg in (r2.stdout or "")
    except Exception:
        return False


def _enter_pin(addr: str, pwd: str) -> None:
    """PIN/password type karo: digits → keyevent, text → input text + ENTER."""
    pwd = (pwd or "").strip()
    if not pwd:
        return
    if re.fullmatch(r"\d+", pwd):
        for ch in pwd:
            _run_adb(["-s", addr, "shell", "input", "keyevent", f"KEYCODE_{ch}"], timeout=8)
            time.sleep(0.15)
        _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_ENTER"], timeout=8)
    else:
        _run_adb(["-s", addr, "shell", "input", "text", _esc(pwd)], timeout=8)
        time.sleep(0.3)
        _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_ENTER"], timeout=8)


def _do_unlock(addr: str, password: str = "") -> tuple[bool, str]:
    """Wakeup + swipe + PIN. Returns (unlocked, message)."""
    _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=8)
    time.sleep(0.6)
    try:
        _run_adb(["-s", addr, "shell", "wm", "dismiss-keyguard"], timeout=8)
    except Exception:
        pass
    _run_adb(["-s", addr, "shell", "input", "swipe", "500", "1800", "500", "700", "300"],
             timeout=8)
    time.sleep(1.0)
    locked = _is_locked(addr)
    if locked is False:
        return True, "Phone unlock ho gaya, sir."
    pwd = (password or "").strip() or _get_phone_password()
    if locked is True or locked is None:
        if not pwd:
            if locked is True:
                return False, ("Phone abhi bhi locked hai, sir. Memory me koi PIN/password "
                               "save nahi mila — ek baar bolo 'mera phone password X yaad rakh', "
                               "phir unlock bolna, khud khol dunga.")
            return False, ("Unlock ki koshish ki (swipe), sir. Screen on hai par confirm nahi "
                           "ho paya — phone dekh lo, PIN/pattern laga hoga to ek baar haath se kholo.")
        # PIN pad lane ke liye ek swipe aur, phir password
        _run_adb(["-s", addr, "shell", "input", "swipe", "500", "1800", "500", "700", "300"],
                 timeout=8)
        time.sleep(0.8)
        _enter_pin(addr, pwd)
        time.sleep(1.2)
        locked2 = _is_locked(addr)
        if locked2 is False:
            return True, "Phone unlock ho gaya (saved password se), sir."
        if locked2 is True:
            return False, ("Saved password try kiya par phone abhi bhi locked hai, sir. "
                           "Password badal gaya ho to naya bolo 'phone password X yaad rakh'. "
                           "Ya fingerprint/pattern laga hai to ek baar haath se kholo.")
        # unknown state → pid/focus se nahi, uiautomator se andaza
        return True, ("Password daal diya, sir. Screen state confirm nahi hua — "
                      "agar abhi bhi lock dikhe to ek baar haath se check kar lo.")
    return True, "Phone unlock ho gaya, sir."


def adb_control(parameters: dict = None, response=None, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = (params.get("action", "") or "").lower().strip().replace(" ", "_")
    device = (params.get("device", "") or "").strip()

    def _log(msg: str):
        print(f"[ADB] {msg[:100]}")
        if player:
            try:
                player.write_log(f"[adb] {msg[:70]}")
            except Exception:
                pass

    try:
        # Router: Termux-first (kahin se bhi, zero pairing), na ho to neeche ADB.
        # Fail silent hai — user ko pata bhi nahi chalega kahan se hua.
        # EXCEPT Tier-1 (open/close/lock/unlock): reason aaya to ADB mat chhuo —
        # default phone ke liye ADB band hai, Companion ka sach wapas do.
        try:
            from core.phone_router import try_termux_first
            _handled, _res = try_termux_first(action, params)
            if _handled:
                _log(f"termux-first: {action}")
                return _res
            if _res:
                _log(f"companion-miss: {action}")
                return _res
        except Exception as _e:
            print(f"[router] hook miss: {_e}")

        if action in ("connect", "add"):
            ip = params.get("ip", "") or device
            # allow "192.168.1.5:5555" inside device field
            if not params.get("ip") and ":" in device and not _find_saved(_load_store(), device):
                ip = device
            mode = (params.get("mode", "") or "").lower().strip()
            if mode == "usb":
                # TV / USB-debugging devices: seedha IP:5555, pairing nahi hota
                res = _do_connect(ip, "5555", params.get("nickname", ""))
            else:
                code = str(params.get("code", "") or "").strip()
                if code:
                    # Pairing code mila → pair + auto-connect ek saath
                    res = _do_pair_then_connect(ip, str(params.get("port", "")),
                                                code, params.get("nickname", ""))
                else:
                    res = _do_connect(ip, str(params.get("port", "5555")),
                                      params.get("nickname", ""))
            _log(res)
            return res

        if action == "pair":
            res = _do_pair(params.get("ip", ""), str(params.get("port", "")),
                           str(params.get("code", "")))
            _log(res)
            return res

        if action == "disconnect":
            res = _do_disconnect(device, bool(params.get("all", False)))
            _log(res)
            return res

        if action == "list":
            res = _do_list()
            _log("list devices")
            return res

        if action == "scan":
            try:
                from actions.adb_discovery import scan as mdns_scan, format_devices
            except Exception as e:
                return f"Discovery module failed: {e}"
            if player:
                try:
                    player.write_log("[adb] scanning WiFi for phones...")
                except Exception:
                    pass
            found = mdns_scan(timeout=float(params.get("timeout", 4.0)))
            res = format_devices(found)
            _log(f"scan: {len(found)} found")
            return res

        if action == "set_default":
            store = _load_store()
            saved = _find_saved(store, device)
            if not saved:
                return f"Device '{device}' not saved, sir. Connect it first."
            store["default"] = saved.get("nickname") or saved["address"]
            _save_store(store)
            return f"Default device is now '{store['default']}', sir."

        if action == "rename":
            store = _load_store()
            old = device or params.get("old_name", "")
            new = params.get("nickname", "") or params.get("new_name", "")
            saved = _find_saved(store, old)
            if not saved or not new.strip():
                return "Give current name and a new nickname, sir. E.g. rename phone to mummy_phone."
            if _find_saved(store, new) and _norm(new) != _norm(saved.get("nickname", "")):
                return f"Nickname '{new}' already used, sir. Pick another."
            saved["nickname"] = new.strip()
            if store.get("default") == _norm(old):
                store["default"] = saved["nickname"]
            _save_store(store)
            return f"Renamed to '{saved['nickname']}', sir. I'll remember it."

        # ── device control below needs a resolved target ──
        err = _need_adb()
        if err:
            return err
        addr, disp, errmsg = _target_or_err(device)
        if not addr:
            return errmsg

        if action == "tap":
            x, y = params.get("x"), params.get("y")
            if x is None or y is None:
                return "Give tap coordinates, sir. E.g. tap 500 1200."
            r = _run_adb(["-s", addr, "shell", "input", "tap", str(x), str(y)])
            if r.returncode != 0:
                return f"Tap nahi gaya on '{disp}', sir. Device offline hai — pehle connect bolo."
            return f"Tapped {x},{y} on '{disp}', sir."

        if action == "swipe":
            try:
                x1, y1, x2, y2 = (params.get(k) for k in ("x1", "y1", "x2", "y2"))
                dur = str(params.get("duration_ms", params.get("duration", "300")))
                r = _run_adb(["-s", addr, "shell", "input", "swipe",
                          str(x1), str(y1), str(x2), str(y2), dur])
                if r.returncode != 0:
                    return f"Swipe nahi gaya on '{disp}', sir. Device offline hai."
                return f"Swiped on '{disp}', sir."
            except Exception as e:
                return f"Swipe failed: {e}"

        if action == "type":
            text = params.get("text", "")
            if not text:
                return "What should I type on the device, sir?"
            r = _run_adb(["-s", addr, "shell", "input", "text", _esc(text)])
            if r.returncode != 0:
                return f"Type nahi gaya on '{disp}', sir. Device offline hai."
            return f"Typed on '{disp}', sir."

        if action == "key":
            key = (params.get("key", "") or params.get("keys", "")).lower().strip()
            code = KEY_MAP.get(key, key.upper() if key else "")
            if not code:
                return "Which key, sir? home, back, enter, volume_up..."
            if not code.startswith("KEYCODE_") and not code.isdigit():
                code = KEY_MAP.get(key, "KEYCODE_ENTER")
            r = _run_adb(["-s", addr, "shell", "input", "keyevent", str(code)])
            if r.returncode != 0:
                return f"Key {key} nahi gaya on '{disp}', sir. Device offline hai."
            return f"Pressed {key} on '{disp}', sir."

        if action == "open_app":
            pkg = params.get("package", "").strip()
            app = params.get("app", "") or params.get("text", "")
            app = (app or "").strip()
            tv = _is_tv(addr)
            if not pkg and not app:
                return "Kaunsa app kholu, sir? Naam bolo, package mai dhoondh lunga."
            if not _is_online(addr):
                return (f"'{disp}' offline hai, sir — app nahi khola. "
                        "Pehle 'connect' bolo, phir dobara bolo.")
            # Locked phone pe app kabhi foreground nahi aata — pehle unlock try
            try:
                locked = _is_locked(addr)
                if locked is True:
                    _do_unlock(addr)
                    time.sleep(0.8)
            except Exception:
                pass
            # wakeup bhi (screen off pe monkey silent-fail hota hai)
            try:
                _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], timeout=8)
                time.sleep(0.5)
            except Exception:
                pass
            from actions.adb_apps import device_key
            # nickname vs address key mismatch se bachne ke liye dono try
            keys_to_try = [device_key(disp, addr), device_key("", addr)]
            pkg_found, how = None, ""
            last_key = keys_to_try[0]
            for k in keys_to_try:
                pkg_found, how = _resolve_pkg(addr, pkg, app, tv, k)
                last_key = k
                if pkg_found:
                    break
            pkg = pkg_found or ""
            if not pkg:
                return (f"'{app}' naam ka app '{disp}' me nahi mila, sir. "
                        "app_list se installed apps dekho.")
            cat = _launch_package(addr, pkg, tv)
            if not cat:
                # direct package galat ho sakta hai (TV variant alag hota hai) — retry via search
                retry = _pick_package(_pm_list(addr), _token_from_pkg(pkg), tv)
                if retry and retry != pkg:
                    cat = _launch_package(addr, retry, tv)
                    if cat:
                        pkg = retry
            if not cat:
                return (f"App {pkg} khul nahi paya on '{disp}', sir. "
                        "Phone locked/offline ho sakta hai — pehle unlock bolo, phir dobara try karo.")
            # VERIFY — monkey silent-fail karta hai, isliye jhootha success mat bolo
            time.sleep(1.5)
            alive = _pid_alive(addr, pkg)
            focus = _current_package(addr)
            if alive or (focus and (pkg == focus or pkg.startswith(focus) or focus.startswith(pkg))):
                return f"Opened {pkg} on '{disp}', sir. Screen pe check karo — foreground me hai."
            # ek retry: launcher category dusri wali se
            try:
                _run_adb(["-s", addr, "shell", "am", "start", pkg], timeout=12)
                time.sleep(1.5)
                if _pid_alive(addr, pkg):
                    return f"Opened {pkg} on '{disp}', sir (retry se)."
            except Exception:
                pass
            return (f"{pkg} launch command gaya par app foreground me nahi dikha on '{disp}', sir. "
                    "Phone locked hai ya app crash hua — unlock karke dobara bolo.")

        if action == "close_app":
            pkg = params.get("package", "").strip()
            app = (params.get("app", "") or "").strip()
            tv = _is_tv(addr)
            if not pkg and not app:
                return "Kaunsa app band karu, sir?"
            if not _is_online(addr):
                return f"'{disp}' offline hai, sir — close nahi hua."
            from actions.adb_apps import device_key
            pkg_found, how = None, ""
            for k in (device_key(disp, addr), device_key("", addr)):
                pkg_found, how = _resolve_pkg(addr, pkg, app, tv, k)
                if pkg_found:
                    break
            pkg = pkg_found or ""
            if not pkg:
                return f"'{app or pkg}' mila nahi, sir. Pehle home dabake dekh lo?"
            _run_adb(["-s", addr, "shell", "am", "force-stop", pkg])
            _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_HOME"])
            time.sleep(1.0)
            if not _pid_alive(addr, pkg):
                return f"Closed {pkg} on '{disp}', sir. Home pe wapas aa gaya."
            return (f"{pkg} ko force-stop bheja par process abhi bhi dikh raha on '{disp}', sir. "
                    "Ek baar recents clear bolo ya haath se swipe karke hata do.")

        if action == "app_list":
            filt = (params.get("filter", "") or params.get("text", "") or "").strip().lower()
            from actions.adb_apps import device_key, load_cache, is_stale
            cache = load_cache(device_key(disp, addr))
            pkgs: list[str] = []
            labels: dict[str, str] = {}
            if cache and not is_stale(cache) and cache.get("packages"):
                pkgs = cache["packages"]
                labels = cache.get("labels", {}) or {}
            else:
                try:
                    out = _pm_list(addr)
                except subprocess.TimeoutExpired:
                    return "App list timed out, sir."
                pkgs = [ln[len("package:"):].strip() for ln in out.splitlines()
                        if ln.strip().startswith("package:")]
            if filt:
                pkgs = [p for p in pkgs
                        if filt in p.lower() or filt in (labels.get(p, "") or "").lower()]
            if not pkgs:
                return "Koi app nahi mila, sir."
            def _show(p: str) -> str:
                lab = (labels.get(p, "") or "").strip()
                return f"{lab} ({p})" if lab and lab.lower() not in p.lower() else p
            show = pkgs[:25]
            more = f"\n...aur {len(pkgs) - 25} more." if len(pkgs) > 25 else ""
            return f"Apps on '{disp}' ({len(pkgs)}):\n" + "\n".join(_show(p) for p in show) + more

        if action == "scan_apps":
            from actions.adb_apps import device_key, build_index, save_cache
            key = device_key(disp, addr)
            if player:
                try:
                    player.write_log("[adb] scanning installed apps...")
                except Exception:
                    pass
            run = lambda a, t=30: (_run_adb(["-s", addr] + a, timeout=t).stdout or "")
            try:
                idx = build_index(run, full=True)
            except Exception as e:
                return f"App scan failed, sir: {e}"
            if not idx["packages"]:
                return "Koi app scan nahi hua, sir. Device online hai?"
            save_cache(key, idx["packages"], idx["labels"])
            return (f"Scanned {len(idx['packages'])} apps on '{disp}' "
                    f"({len(idx['labels'])} names), sir. Ab naam bolo, khul jayega.")

        if action == "open_url":
            url = params.get("url", "").strip()
            if not url:
                return "Which URL to open, sir?"
            if not url.startswith("http"):
                url = "https://" + url
            _run_adb(["-s", addr, "shell", "am", "start", "-a",
                      "android.intent.action.VIEW", "-d", url])
            return f"Opened {url} on '{disp}', sir."

        if action == "shell":
            cmd = params.get("command", "").strip()
            if not cmd:
                return "Give a shell command, sir."
            r = _run_adb(["-s", addr, "shell", cmd], timeout=20)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            return (out[:1500] or "Done.") if r.returncode == 0 else f"Shell error: {out[:300]}"

        if action == "screenshot":
            name = re.sub(r"[^\w\-]+", "_", disp.lower()).strip("_") or "device"
            dest = Path.home() / "Desktop" / f"momo_adb_{name}_{int(time.time())}.png"
            try:
                r = subprocess.run([_adb_bin() or "adb", "-s", addr, "exec-out", "screencap", "-p"],
                                   capture_output=True, timeout=20)
                if r.returncode == 0 and r.stdout[:4] == b"\x89PNG":
                    dest.write_bytes(r.stdout)
                    return f"Screenshot saved: {dest.name}."
                return "Screenshot failed, sir. Is the device still online?"
            except Exception as e:
                return f"Screenshot failed: {e}"

        if action in ("call", "dial"):
            number = re.sub(r"[^\d+]", "", (params.get("number", "") or params.get("text", "") or ""))
            if not number:
                return "Kisko call karu, sir? Number do — e.g. call, number 98765 43210."
            _run_adb(["-s", addr, "shell", "am", "start", "-a",
                      "android.intent.action.CALL", "-d", f"tel:{number}"], timeout=12)
            _log(f"calling {number}")
            return f"Calling {number} on '{disp}', sir. Kaatne ke liye bolo 'call kaat'."

        if action in ("endcall", "end_call", "cut_call"):
            _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_ENDCALL"], timeout=8)
            _log("call ended")
            return f"Call kaat diya on '{disp}', sir."

        if action == "sms":
            number = re.sub(r"[^\d+]", "", (params.get("number", "") or ""))
            text = (params.get("text", "") or "").strip()
            if not number:
                return "Kisko SMS bheju, sir? Number do — e.g. sms, number 98765 43210, text 'ghar aa raha hu'."
            base = ["-s", addr, "shell", "am", "start", "-a",
                    "android.intent.action.SENDTO", "-d", f"sms:{number}"]
            if text:
                _run_adb(base + ["--es", "sms_body", text], timeout=12)
                time.sleep(1.5)
                # Send button pe focus le jaake dabao (best-effort, app par nirbhar)
                _run_adb(["-s", addr, "shell", "input", "keyevent", "22"], timeout=8)
                time.sleep(0.5)
                _run_adb(["-s", addr, "shell", "input", "keyevent", "66"], timeout=8)
                _log(f"sms to {number}")
                return (f"{number} ko SMS bhejne ki koshish ki, sir. "
                        "Agar Send pe focus na gaya ho to phone pe ek baar Send dabana padega.")
            _run_adb(base, timeout=12)
            return f"{number} ka SMS chat khol diya, sir. Text batao, bhej dunga."

        if action in ("clear_recents", "recents", "recent_apps", "clear_all"):
            _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_APP_SWITCH"], timeout=8)
            time.sleep(1.2)
            tapped = _tap_text(addr, ["Clear all", "Close all", "Delete all", "Clear"])
            if not tapped:
                _run_adb(["-s", addr, "shell", "am", "kill-all"], timeout=12)
            _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_HOME"], timeout=8)
            _log("recents cleared")
            if tapped:
                return "Recent apps saaf kar diye, sir."
            return ("Background apps maar diye (kill-all), sir. "
                    "Kuch skins me recent-list me naam dikhta reh sakta hai, par apps band hain.")

        if action in ("torch", "flashlight", "torchlight"):
            _run_adb(["-s", addr, "shell", "cmd", "statusbar", "expand-settings"], timeout=8)
            time.sleep(1.2)
            ok = _tap_text(addr, ["Flashlight", "Torch", "Flash light"])
            _run_adb(["-s", addr, "shell", "cmd", "statusbar", "collapse"], timeout=8)
            if not ok:
                return ("Torch ka button quick-settings me nahi mila, sir. "
                        "Ek baar shade khol ke Flashlight tile add kar lo, phir ho jayega.")
            _log("torch toggled")
            return "Torch ka button daba diya (on/off toggle), sir."

        if action in ("wifi", "bluetooth"):
            want = _on_off(params.get("state", "") or params.get("text", ""), "toggle")
            cur = _switch_state(addr, action)
            target = (not (cur == "on")) if want == "toggle" else (want == "on")
            _run_adb(["-s", addr, "shell", "svc", action,
                      "enable" if target else "disable"], timeout=10)
            time.sleep(1.0)
            now = _switch_state(addr, action) or ("on" if target else "off")
            _log(f"{action} -> {now}")
            return f"{action.capitalize()} {now.upper()} kar diya on '{disp}', sir."

        if action in ("volume", "sound"):
            direction = (params.get("direction", "") or params.get("text", "")
                         or params.get("state", "") or "").lower().strip()
            try:
                steps = max(1, min(10, int(params.get("steps", params.get("level", 3)))))
            except Exception:
                steps = 3
            if "mute" in direction:
                code = "KEYCODE_VOLUME_MUTE"
                steps = 1
            elif "up" in direction or "badh" in direction or "tez" in direction:
                code = "KEYCODE_VOLUME_UP"
            elif "down" in direction or "kam" in direction or "dheemi" in direction or "dheeme" in direction:
                code = "KEYCODE_VOLUME_DOWN"
            else:
                return "Volume up, down ya mute? E.g. volume down, steps 2."
            for _ in range(steps):
                _run_adb(["-s", addr, "shell", "input", "keyevent", code], timeout=8)
                time.sleep(0.2)
            _log(f"volume {direction} x{steps}")
            return f"Volume {direction} kar diya on '{disp}', sir."

        if action == "brightness":
            raw = str(params.get("level", params.get("text", params.get("state", "")))).strip()
            m = re.search(r"(\d+)", raw)
            if not m:
                return "Brightness 0-100 me batao, sir. E.g. brightness 70."
            lvl = max(0, min(100, int(m.group(1))))
            val = int(lvl * 255 / 100)
            _run_adb(["-s", addr, "shell", "settings", "put", "system",
                      "screen_brightness_mode", "0"], timeout=8)
            _run_adb(["-s", addr, "shell", "settings", "put", "system",
                      "screen_brightness", str(val)], timeout=8)
            _log(f"brightness {lvl}")
            return f"Brightness {lvl}% kar diya on '{disp}', sir."

        if action == "lock":
            if not _is_online(addr):
                return f"'{disp}' offline hai, sir. Pehle connect karo."
            _run_adb(["-s", addr, "shell", "input", "keyevent", "KEYCODE_SLEEP"], timeout=8)
            return f"Phone lock kar diya, sir."

        if action == "unlock":
            if not _is_online(addr):
                return (f"'{disp}' offline/unreachable hai, sir. "
                        "Same WiFi + wireless debugging ON rakho, phir 'connect' bolo.")
            pwd_arg = str(params.get("password", params.get("pin", params.get("code", ""))) or "").strip()
            ok, msg = _do_unlock(addr, pwd_arg)
            _log(f"unlock -> {ok}: {msg[:60]}")
            return msg

        if action in ("notifications", "notification", "shade"):
            want = _on_off(params.get("state", "") or params.get("text", ""), "open")
            if want == "off":
                _run_adb(["-s", addr, "shell", "cmd", "statusbar", "collapse"], timeout=8)
                return "Notification shade band kar diya, sir."
            _run_adb(["-s", addr, "shell", "cmd", "statusbar", "expand-notifications"], timeout=8)
            return "Notification shade khol diya, sir."

        if action == "info":
            model = _shell_prop(addr, "ro.product.model") or "?"
            android = _shell_prop(addr, "ro.build.version.release") or "?"
            try:
                b = _run_adb(["-s", addr, "shell", "dumpsys", "battery"], timeout=10).stdout
                lvl = re.search(r"level:\s*(\d+)", b or "")
                lvl = lvl.group(1) + "%" if lvl else "?"
            except Exception:
                lvl = "?"
            return f"{disp}: {model}, Android {android}, battery {lvl}."

        return f"Unknown ADB action: '{action}'. Try: connect, pair, scan, scan_apps, list, tap, swipe, type, key, open_app, close_app, app_list, open_url, shell, screenshot, info, rename, set_default, disconnect, call, endcall, sms, clear_recents, torch, wifi, bluetooth, volume, brightness, lock, unlock, notifications."
    except subprocess.TimeoutExpired:
        return "ADB timed out, sir. Check the device connection."
    except Exception as e:
        return f"ADB error: {e}"
