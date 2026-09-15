# actions/termux_control.py
# REYA ↔ Phone bridge — MQTT postbox se, kahin se bhi. Koi app install nahi,
# laptop pe sirf Python (paho-mqtt). Same WiFi zaroori NAHI, ADB bilkul NAHI.
#
# Kaam kaise karta hai:
#   REYA --(encrypted order)--> free broker --> Phone (Termux agent) --> jawab wapas
# Dono sirf *bahar* connect karte hain, isliye NAT/firewall/WiFi kuch rok nahi pata.
# Chitthi Fernet-encrypted hoti hai — broker wala bhi padh nahi sakta.
#
# Pehli baar:
#   1. Phone me F-Droid se Termux + Termux:API, phir termux/setup-termux.sh
#   2. Yaha action=pair → phone_id + secret milega
#   3. termux/reya-mqtt-agent.py phone me daalo, upar CONFIG me 3 values bharo, chalao
#   4. action=status se test karo
#
# UI-tap wale kaam (Insta DM, ticket booking) iske NAHI — wo adb/phone_agent se.

import base64
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

try:
    import paho.mqtt.client as mqtt
    _MQTT_OK = True
except ImportError:
    _MQTT_OK = False

try:
    from cryptography.fernet import Fernet, InvalidToken
    _CRYPTO_OK = True
except ImportError:
    _CRYPTO_OK = False

DEFAULT_BROKER = "broker.hivemq.com"
DEFAULT_PORT = 1883
TIMEOUT = 60
MAX_OUT = 3000

# Backup brokers — HiveMQ pehle (verified: CONNACK=0, PUB-OK).
# emqx:1883 NOT first: TCP khulta hai par MQTT session nahi banta (nakli-LIVE).
# (host, port, tls)
FALLBACK_BROKERS = [
    ("broker.emqx.io", 1883, False),
    ("broker.hivemq.com", 8883, True),
    ("broker.emqx.io", 8883, True),
]


def _iter_brokers(cfg: dict):
    """Config wala broker pehle, phir backups (dupes nahi)."""
    seen = set()
    prim = (str(cfg.get("broker") or DEFAULT_BROKER).strip(),
            int(cfg.get("port") or DEFAULT_PORT), False)
    seen.add((prim[0].lower(), prim[1]))
    yield prim
    for host, port, tls in FALLBACK_BROKERS:
        if (host.lower(), port) in seen:
            continue
        seen.add((host.lower(), port))
        yield (host, port, tls)


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CFG_PATH = BASE_DIR / "config" / "termux.json"

# Galti se bhi phone brick na ho — exec me ye patterns kabhi nahi jayenge.
_DENY = (
    r"\brm\s+-rf\s+/( |$)", r"\bmkfs\b", r"\bdd\s+.*of=/dev/",
    r":\(\)\s*{\s*:\|:\s*&\s*}", r"\bflash_image\b",
)


def _load_cfg() -> dict:
    try:
        d = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def get_termux_config() -> dict:
    d = _load_cfg()
    return {
        "phone_id": str(d.get("phone_id", "") or "").strip(),
        "broker": str(d.get("broker", "") or "").strip() or DEFAULT_BROKER,
        "port": int(d.get("port", DEFAULT_PORT) or DEFAULT_PORT),
        "secret": str(d.get("secret", "") or ""),
        "timeout": int(d.get("timeout", TIMEOUT) or TIMEOUT),
    }


def save_termux_config(phone_id: str = "", broker: str = "", port: int = 0,
                       secret: str = "", timeout: int = 0) -> None:
    try:
        d = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            d = {}
    except Exception:
        d = {}
    if phone_id:
        d["phone_id"] = phone_id.strip()
    if broker:
        d["broker"] = broker.strip()
    if port:
        d["port"] = int(port)
    if secret:
        d["secret"] = secret
    if timeout:
        d["timeout"] = int(timeout)
    CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CFG_PATH.write_text(json.dumps(d, indent=4, ensure_ascii=False),
                        encoding="utf-8")


def _topics(phone_id: str) -> tuple[str, str, str]:
    base = f"reya/{phone_id}"
    return f"{base}/cmd", f"{base}/res", f"{base}/status"


def _fernet(secret: str) -> "Fernet":
    if not _CRYPTO_OK:
        raise RuntimeError("'cryptography' lib nahi — 'pip install cryptography' chalao.")
    if not secret:
        raise RuntimeError("Secret set nahi — pehle action=pair chalao, sir.")
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def _new_client():
    """paho v1/v2 dono pe chalne wala client."""
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
    except Exception:
        return mqtt.Client()


def _request(action: str, params: dict, timeout: int = 0) -> dict:
    """Phone ko encrypted order bhejo, matching jawab ka wait karo.

    Config wala broker pehle, jawab na aaye to backup brokers bhi try
    (phone kisi bhi reachable broker pe ho sakta hai — Jio/Airtel block fix).
    """
    if not _MQTT_OK:
        raise RuntimeError("'paho-mqtt' nahi — 'pip install paho-mqtt' chalao.")
    cfg = get_termux_config()
    if not cfg["phone_id"]:
        raise RuntimeError("Phone judaa nahi — pehle action=pair chalao, sir.")
    f = _fernet(cfg["secret"])
    cmd_topic, res_topic, _ = _topics(cfg["phone_id"])
    rid = uuid.uuid4().hex[:12]
    payload = f.encrypt(json.dumps(
        {"id": rid, "action": action, "params": params or {},
         "ts": int(time.time())}).encode()).decode()

    box: dict = {}
    done = threading.Event()

    def _on_msg(_c, _u, msg):
        try:
            data = json.loads(f.decrypt(msg.payload).decode())
        except Exception:
            return
        if data.get("id") == rid:
            box["res"] = data
            done.set()

    total = timeout or cfg["timeout"] or TIMEOUT
    brokers = list(_iter_brokers(cfg))
    per = max(10, total // max(1, len(brokers)))
    deadline = time.time() + total
    last_err = "jawab nahi aaya"
    answered = False
    import socket as _sock
    for host, port, tls in brokers:
        remaining = deadline - time.time()
        if remaining <= 1 or answered:
            break
        wait = min(per, remaining)
        c = None
        _old_to = _sock.getdefaulttimeout()
        _sock.setdefaulttimeout(10)
        try:
            c = _new_client()
            if tls:
                try:
                    c.tls_set()
                except Exception as e:
                    last_err = "%s:%s TLS fail (%s)" % (host, port, str(e)[:60])
                    continue
            conn = threading.Event()
            conn_rc: dict = {}

            def _oc(_c, _u, _f, rc, *a):
                conn_rc["rc"] = rc
                if rc == 0:
                    conn.set()

            c.on_message = _on_msg
            c.on_connect = _oc
            try:
                c.connect(host, port, keepalive=30)
            except Exception as e:
                last_err = "%s:%s connect fail (%s)" % (host, port, str(e)[:80])
                continue
            # Nakli-LIVE pakdo: CONNACK rc=0 aana hi chahiye
            end = time.time() + min(8, wait)
            while time.time() < end and not conn.is_set():
                try:
                    c.loop(timeout=1.0)
                except Exception:
                    break
            if not conn.is_set() or conn_rc.get("rc") != 0:
                last_err = "%s:%s CONNACK nahi (skip)" % (host, port)
                try:
                    c.disconnect()
                except Exception:
                    pass
                continue
            c.subscribe(res_topic, qos=1)
            c.loop_start()
            rc, _mid = c.publish(cmd_topic, payload, qos=1)
            if rc != 0:
                last_err = "%s:%s publish fail (rc=%s)" % (host, port, rc)
                continue
            if done.wait(wait):
                answered = True
                break
            last_err = "%s:%s pe jawab nahi (%ds)" % (host, port, int(wait))
        finally:
            try:
                _sock.setdefaulttimeout(_old_to)
            except Exception:
                pass
            try:
                if c is not None:
                    c.loop_stop()
                    c.disconnect()
            except Exception:
                pass
    res = box.get("res", {})
    if not res.get("ok"):
        if res:
            raise RuntimeError(str(res.get("error", "phone ne fail kaha"))[:200])
        raise RuntimeError(
            f"Phone ne {total}s me jawab nahi diya, sir (aakhri: {last_err}). "
            "Agent phone me chal raha? Net on hai? (python reya-mqtt-agent.py)")
    return res


def _short(text: str, limit: int = MAX_OUT) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…(kटा)"


def _save_b64(path: str, b64: str, default_name: str) -> str:
    raw = base64.b64decode(b64)
    if not path:
        path = os.path.join(tempfile.gettempdir(), default_name)
    with open(path, "wb") as fh:
        fh.write(raw)
    return path


def termux_control(parameters: dict = None, response=None, player=None,
                   session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action", "") or "").strip().lower()

    def _log(msg: str):
        print(f"[termux] {msg[:120]}")
        if player:
            try:
                player.write_log(f"[termux] {msg[:70]}")
            except Exception:
                pass

    # ── pair: phone_id + secret banao, phone me daalne layak config do ──
    if action == "pair":
        secret = secrets.token_urlsafe(24)
        phone_id = "phone-" + secrets.token_hex(2)
        cfg = get_termux_config()
        save_termux_config(phone_id=phone_id, secret=secret)
        _log(f"paired {phone_id}")
        return (
            f"Pair ready, sir. Phone ke reya-mqtt-agent.py me CONFIG aise bharo:\n"
            f"BROKER = \"{cfg['broker']}\"\n"
            f"PHONE_ID = \"{phone_id}\"\n"
            f"SECRET = \"{secret}\"\n"
            "Phir phone me agent chalao aur 'phone ka haal bata' bolke test karo.")

    _log(f"action={action}")

    # ── native cutover: use_native ON ho to seedha app se (Termux-free).
    # Naam same (contract match). Fail ho to neeche legacy Termux-rasta.
    # NOTE: clear_recents → app_close; open → app_open (URL wala).
    _NATIVE_OK = {
        "status", "open", "media", "info", "volume", "brightness",
        "torch", "vibrate", "speak", "clipboard_get", "clipboard_set",
        "sms_list", "sms_send", "read_otp", "call_log", "location",
        "battery", "photo", "notifications", "wifi_info", "contacts",
        "app_open", "app_close", "clear_recents", "app_list", "ui", "uscreen",
        "download", "wallpaper", "dialog", "lock", "unlock",
    }
    _NATIVE_TO = {"app_open": 120, "app_close": 90, "ui": 90, "uscreen": 90,
                  "photo": 90, "download": 150, "location": 60,
                  "unlock": 90, "lock": 60}
    if action in _NATIVE_OK:
        try:
            from actions import companion_link as _cl
        except Exception:
            _cl = None
        if _cl is not None and _cl.native_enabled():
            try:
                _nact = {"open": "app_open",
                         "clear_recents": "app_close"}.get(action, action)
                _nprm = {k: v for k, v in params.items()
                         if k not in ("action", "device")}
                _r = _cl.request(_nact, _nprm,
                                 timeout=_NATIVE_TO.get(action, 60))
                _res = _r.get("result", "ho gaya")
                return ("Ho gaya, sir — " + _short(
                    _res if isinstance(_res, str)
                    else json.dumps(_res, ensure_ascii=False)))
            except _cl.AppError as _e:
                # App ne jawab de diya (fail) — seedha sach bolo.
                return f"Nahi ho paya, sir: {str(_e)[:180]}"
            except Exception as _e:
                # Native try ho chuka — legacy Termux mara hua hai
                # (uninstalled), uspe wait bekaar. Turant imaandaar jawab.
                return (f"Nahi ho paya, sir: phone se sampark nahi ho paya "
                        f"({str(_e)[:100]}). Agent app me ON hai? Net on hai?")

    def _ask(act: str, prm: dict | None = None, timeout: int = 0):
        for pat in _DENY:
            blob = act + " " + json.dumps(prm or {}, ensure_ascii=False)
            if re.search(pat, blob):
                raise RuntimeError("Ye command allowed nahi, sir (phone safety).")
        return _request(act, prm or {}, timeout)

    try:
        if action == "status":
            try:
                r = _ask("status", {}, timeout=20)
                return "Phone live hai, sir — " + _short(str(r.get("result", "ok")), 400)
            except Exception as e:
                return (f"Phone offline lag raha, sir: {str(e)[:150]} "
                        "Agent phone me chal raha?")

        if action == "exec":
            cmd = str(params.get("command", "") or "").strip()
            if not cmd:
                return "Command khaali hai, sir."
            r = _ask("exec", {"command": cmd})
            return "Ho gaya, sir — " + _short(str(r.get("result", "(koi output nahi)")))

        if action in ("sms_list", "call_log", "notifications", "contacts"):
            r = _ask(action, {"limit": str(params.get("limit", "5") or "5"),
                              "query": str(params.get("query", "") or "")})
            return _short(str(r.get("result", "khaali")), 800)

        if action == "sms_send":
            num = "".join(ch for ch in str(params.get("number", "")) if ch.isdigit())
            txt = str(params.get("text", "") or "").strip()
            if len(num) < 10 or not txt:
                return "Number (10 digit) + text dono chahiye, sir."
            r = _ask("sms_send", {"number": num, "text": txt})
            return _short(str(r.get("result", "bhej diya")))

        if action in ("read_otp", "location", "battery", "wifi_info",
                      "clipboard_get"):
            r = _ask(action, {})
            return _short(str(r.get("result", "?")), 600)

        if action in ("speak", "clipboard_set"):
            txt = str(params.get("text", "") or "").strip()
            if not txt:
                return "Text do, sir."
            r = _ask(action, {"text": txt})
            return _short(str(r.get("result", "ho gaya")))

        if action == "torch":
            st = str(params.get("state", "on") or "on").lower()
            r = _ask("torch", {"state": "on" if st == "on" else "off"})
            return _short(str(r.get("result", "ho gaya")))

        if action == "vibrate":
            r = _ask("vibrate", {})
            return _short(str(r.get("result", "ho gaya")))

        if action == "photo":
            r = _ask("photo", {"camera": str(params.get("camera", "0") or "0")},
                     timeout=90)
            return _short(str(r.get("result", "ho gayi")))

        if action in ("photo_pull", "file_pull"):
            remote = str(params.get("remote", "") or "").strip()
            local = str(params.get("path", "") or "").strip() or \
                str(params.get("local", "") or "").strip()
            r = _ask("file_pull", {"remote": remote})
            res = r.get("result")
            if not isinstance(res, dict) or not res.get("data_b64"):
                return _short(str(res or "file nahi mili"))
            path = _save_b64(local, res["data_b64"],
                             res.get("name") or "reya_pull.bin")
            return f"File PC pe aa gayi, sir: {path}"

        if action == "recent":
            # "Phone me kya hua?" — Nostr event-feed (LIVE).
            # Purana core.termux_events listener Termux ke saath mar chuka —
            # kabhi use mat karna (hamesha khaali bolega).
            try:
                from actions import nostr_link as _nx
                _nx._ensure_conns()
                items = []
                for _ in range(10):
                    items = _nx.events_drain()
                    if items:
                        break
                    time.sleep(1.0)
            except Exception:
                items = []
            if not items:
                return ("Abhi koi khabar nahi, sir — phone se koi notification/event "
                        "nahi aaya. (Agent phone me ON hona chahiye.)")
            lines = ["%s: %s" % (e.get("title", "?"),
                                 (e.get("body", "") or "")[:80])
                     for e in items]
            return "Phone ki khabrein, sir — " + " | ".join(lines)

        if action in ("open", "media", "info", "volume", "brightness"):
            prm = {}
            for k in ("app", "package", "url", "op", "level"):
                v = str(params.get(k, "") or "").strip()
                if v:
                    prm[k] = v
            r = _ask(action, prm, timeout=60)
            res = r.get("result", "ho gaya")
            return _short(res if isinstance(res, str) else json.dumps(res))

        if action in ("app_list", "app_list_sync"):
            r = _ask("app_list", {}, timeout=120)
            text = str(r.get("result", "") or "")
            idx = {}
            for line in text.splitlines():
                if "|" not in line:
                    continue
                label, pkg = line.split("|", 1)
                label, pkg = label.strip(), pkg.strip()
                if label and pkg:
                    idx[label.lower()] = pkg
            if not idx:
                return "App list khaali aayi, sir: " + _short(text, 300)
            if action == "app_list_sync":
                (BASE_DIR / "config" / "app_index.json").write_text(
                    json.dumps(idx, indent=1, ensure_ascii=False),
                    encoding="utf-8")
                return (f"App index sync ho gaya, sir: {len(idx)} apps. "
                        "Ab koi bhi app naam se khulegi — URL/package kabhi nahi mangunga.")
            return (f"{len(idx)} apps hain phone me. Poori list sync ke liye "
                    "'app list sync' bolo. " + ", ".join(sorted(idx)[:15]))

        if action == "app_alias":
            spoken = str(params.get("spoken", "") or params.get("app", "") or "").strip().lower()
            pkg = str(params.get("package", "") or "").strip()
            if not spoken or not pkg:
                return ("Alias ke liye naam + package do, sir. Jaise: spoken 'valo', "
                        "package 'com.application.zomato'.")
            ap = BASE_DIR / "config" / "app_alias.json"
            try:
                d = json.loads(ap.read_text(encoding="utf-8"))
            except Exception:
                d = {}
            if not isinstance(d, dict):
                d = {}
            d[spoken] = pkg
            ap.write_text(json.dumps(d, indent=1, ensure_ascii=False),
                          encoding="utf-8")
            return (f"Yaad kar liya, sir: '{spoken}' matlab {pkg}. "
                    "Ab se naam bolte hi khul jayegi.")

        if action == "provision":
            r = _ask("provision", {}, timeout=30)
            return "Ho gaya, sir — " + _short(str(r.get("result", "pair ho gaya")))

        if action == "app_open":
            prm = {}
            for k in ("package", "app", "url"):
                v = str(params.get(k, "") or "").strip()
                if v:
                    prm[k] = v
            if not prm:
                return "Kaunsi app kholu, sir? Naam bolo (jaise YouTube) — package/URL kabhi nahi chahiye."
            r = _ask("app_open", prm, timeout=120)
            return "Ho gaya, sir — " + _short(str(r.get("result", "khul gaya")))

        if action == "app_close":
            r = _ask("app_close", {}, timeout=90)
            return "Ho gaya, sir — " + _short(str(r.get("result", "band ho gaya")))

        if action in ("lock", "unlock"):
            r = _ask(action, {}, timeout=60 if action == "lock" else 90)
            return "Ho gaya, sir — " + _short(str(r.get("result", "ho gaya")))

        if action == "ui":
            prm = {"op": str(params.get("op", "tap") or "tap")}
            for k in ("x", "y", "x1", "y1", "x2", "y2", "ms",
                      "text", "key", "dir"):
                v = params.get(k, "")
                if v not in (None, ""):
                    prm[k] = v
            r = _ask("ui", prm, timeout=90)
            return "Ho gaya, sir — " + _short(str(r.get("result", "ho gaya")))

        if action == "uscreen":
            op = str(params.get("op", "text") or "text").lower()
            r = _ask("uscreen", {"op": op}, timeout=90)
            res = r.get("result")
            if op == "shot" and isinstance(res, dict) and res.get("data_b64"):
                local = str(params.get("path", "") or "").strip() or \
                    str(params.get("local", "") or "").strip()
                path = _save_b64(local, res["data_b64"],
                                 res.get("name") or "reya_screen.png")
                return f"Screenshot PC pe aa gaya, sir: {path}"
            return _short(res if isinstance(res, str) else json.dumps(res))

        if action == "file_push":
            return ("Abhi phone→PC hi hota hai is pipe se, sir — PC→phone file "
                    "same WiFi pe hogi (bol to wo bhi jod du).")

        return ("Termux action samajh nahi aaya, sir. status / recent / open / media / info / "
                "volume / brightness / exec / sms_list / sms_send / read_otp / call_log / "
                "location / battery / photo / photo_pull / file_pull / notifications / speak / "
                "torch / vibrate / clipboard_get / clipboard_set / wifi_info / contacts / "
                "provision / app_open / app_close / app_list / app_list_sync / lock / unlock / ui / uscreen / pair me se bolo.")
    except Exception as e:
        return f"Termux fail, sir: {str(e)[:200]}"
