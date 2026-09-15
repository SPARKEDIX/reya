#!/usr/bin/env python3
# REYA phone agent — Termux me chalao. PC se MQTT orders sunke kaam karta hai.
#
# ============ CONFIG (sirf ye 3 bharo — REYA me action=pair se milega) ============
BROKER = "broker.emqx.io"
PORT = 1883
PHONE_ID = "PASTE_PHONE_ID_HERE"
SECRET = "PASTE_SECRET_HERE"
# =================================================================================
# Backup brokers — HiveMQ pehle (verified working), phir emqx, phir TLS.
# Order galti se bhi mat badalna test kiye bina (emqx:1883 nakli-LIVE deta hai).
BROKERS = [
    ("broker.hivemq.com", 1883, False),
    (BROKER, PORT, False),
    ("broker.hivemq.com", 8883, True),
    ("broker.emqx.io", 8883, True),
]
#
# Phone me pehli baar (Termux app me, ek-ek karke):
#   pkg update -y
#   pkg install -y python cryptography termux-api
#   pip install paho-mqtt
#   termux-setup-storage      (popup me ALLOW dabao)
#   termux-wake-lock          ( Termux ko sone se rokne ke liye )
#
# Chalane ke liye (roz):
#   python ~/reya-mqtt-agent.py
# Band karne ke liye: VolumeDown + C
#
# Note: SMS/location/notifications ke liye Android permissions maangega —
# jo maange ALLOW kar dena, warna wo wala kaam nahi hoga.

import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

try:
    import paho.mqtt.client as mqtt
except ImportError:
    sys.exit("paho-mqtt nahi hai — Termux me chalao:  pip install paho-mqtt")

try:
    from cryptography.fernet import Fernet
except ImportError:
    sys.exit("cryptography nahi hai — Termux me chalao:  pkg install -y python cryptography")

MAX_FILE = 700 * 1024  # isse badi file MQTT se nahi bhejenge

KEY = base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest())
FERNET = Fernet(KEY)
CMD = "reya/%s/cmd" % PHONE_ID
RES = "reya/%s/res" % PHONE_ID
STATUS = "reya/%s/status" % PHONE_ID


def sh(cmd, timeout=60):
    """Shell chalao -> (code, out)."""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"


AGENT_LOG = os.path.expanduser("~/agent.log")


def _alog(line):
    """Black-box: har order + natija. Fail pe yahi bolega kya hua tha."""
    try:
        if os.path.exists(AGENT_LOG) and os.path.getsize(AGENT_LOG) > 200 * 1024:
            os.remove(AGENT_LOG)
        with open(AGENT_LOG, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%m-%d %H:%M:%S"), line[:300]))
    except Exception:
        pass


def jload(out):
    try:
        return json.loads(out) if out.strip() else []
    except Exception:
        return []


def enc(obj):
    return FERNET.encrypt(json.dumps(obj).encode()).decode()


def dec(payload):
    return json.loads(FERNET.decrypt(payload).decode())


# ---------------- handlers ----------------
def h_status(p):
    _, model = sh("getprop ro.product.model")
    _, ver = sh("getprop ro.build.version.release")
    _, pct = sh("termux-battery-status | grep -o '\"percentage\": *[0-9]*'")
    return "online | %s (Android %s) | %s | agent %s" % (
        model or "phone", ver or "?", pct.replace('"', "") or "battery?",
        AGENT_VERSION)


def h_exec(p):
    import re
    bad = (r"rm\s+-rf\s+/( |$)", r"\bmkfs\b", r"flash_image")
    cmd = str(p.get("command", ""))
    if any(re.search(b, cmd) for b in bad):
        return "Ye command allowed nahi (sirf / root delete block hai)."
    code, out = sh(cmd, timeout=120)
    return out[:2500] or ("(koi output nahi, code %d)" % code)


def h_sms_list(p):
    try:
        n = max(1, min(20, int(p.get("limit", 5) or 5)))
    except Exception:
        n = 5
    _, out = sh("termux-sms-list -l %d -t inbox" % n)
    msgs = jload(out)
    if not msgs:
        return "Inbox khaali hai."
    return " | ".join("%s: %s" % (m.get("number", "?"),
                                  str(m.get("body", ""))[:80]) for m in msgs[:5])


def h_sms_send(p):
    num = "".join(c for c in str(p.get("number", "")) if c.isdigit())
    txt = str(p.get("text", ""))
    code, _ = sh("termux-sms-send -n %s '%s'" % (num, txt.replace("'", "'\\''")))
    return "SMS bhej diya %s ko." % num if code == 0 else "SMS fail."


def h_read_otp(p):
    import re
    _, out = sh("termux-sms-list -l 10 -t inbox")
    for m in jload(out):
        body = str(m.get("body", ""))
        otp = re.search(r"(?<!\d)(\d{4,8})(?!\d)", body)
        if otp and re.search(r"otp|code|verify|password", body, re.I):
            return "OTP: %s (%s)" % (otp.group(1), m.get("number", "?"))
    return "Pichle 10 SMS me koi OTP nahi."


def h_call_log(p):
    try:
        n = max(1, min(20, int(p.get("limit", 5) or 5)))
    except Exception:
        n = 5
    _, out = sh("termux-call-log -l %d" % n)
    calls = jload(out)
    if not calls:
        return "Call log khaali."
    return " | ".join("%s (%s)" % (c.get("name") or c.get("number", "?"),
                                   c.get("type", "?")) for c in calls[:5])


def h_location(p):
    _, out = sh("termux-location -p gps -r once", timeout=50)
    if not out:
        _, out = sh("termux-location -p network -r once", timeout=50)
    try:
        loc = json.loads(out)
        return "%s, %s (accuracy ~%sm)" % (loc.get("latitude"),
                                           loc.get("longitude"),
                                           loc.get("accuracy"))
    except Exception:
        return "Location nahi mili (GPS on + permission check karo)."


def h_battery(p):
    _, out = sh("termux-battery-status")
    try:
        b = json.loads(out)
        return "%s%% (%s, %s, %sC)" % (b.get("percentage"), b.get("status"),
                                       b.get("plugged") or "unplugged",
                                       b.get("temperature", "?"))
    except Exception:
        return out[:200] or "Battery nahi mili."


def h_wifi_info(p):
    _, out = sh("termux-wifi-connectioninfo")
    try:
        w = json.loads(out)
        return "WiFi: %s, IP %s, %s Mbps" % (w.get("ssid", "?"),
                                             w.get("ip", "?"),
                                             w.get("link_speed_mbps", "?"))
    except Exception:
        return out[:200] or "WiFi info nahi."


def h_clipboard_get(p):
    _, out = sh("termux-clipboard-get")
    return out[:300] or "Clipboard khaali."


def h_clipboard_set(p):
    txt = str(p.get("text", ""))
    sh("termux-clipboard-set '%s'" % txt.replace("'", "'\\''"))
    return "Clipboard me rakh diya."


def h_photo(p):
    cam = str(p.get("camera", "0") or "0")
    code, _ = sh("termux-camera-photo -c %s /sdcard/reya_photo.jpg" % cam,
                 timeout=60)
    if code != 0:
        return "Photo nahi hui (camera permission check karo)."
    size = os.path.getsize("/sdcard/reya_photo.jpg")
    return "Photo ho gayi (%d KB). 'photo lao' bolo to bhej dunga." % (size // 1024)


def _b64_file(path):
    if not path or not os.path.exists(path):
        return {"error": "File nahi mili: %s" % path}
    if os.path.getsize(path) > MAX_FILE:
        return {"error": "File badi hai (%d KB) — same WiFi wala rasta use karo."
                % (os.path.getsize(path) // 1024)}
    with open(path, "rb") as f:
        return {"name": os.path.basename(path),
                "data_b64": base64.b64encode(f.read()).decode()}


def h_file_pull(p):
    remote = str(p.get("remote", "") or "").strip()
    if not remote:
        return {"error": "remote path do."}
    if "reya_photo" in remote or not remote:
        remote = "/sdcard/reya_photo.jpg"
    return _b64_file(remote)


def h_notifications(p):
    _, out = sh("termux-notification-list")
    items = jload(out)
    if not items:
        return "Koi notification nahi."
    return " | ".join("%s: %s" % (str(n.get("packageName", "?")).split(".")[-1],
                                  str(n.get("title", ""))[:40]) for n in items[:8])


def h_speak(p):
    txt = str(p.get("text", ""))
    sh("termux-tts-speak '%s'" % txt.replace("'", "'\\''"))
    return "Bulwa diya."


def h_torch(p):
    sh("termux-torch %s" % ("on" if p.get("state") == "on" else "off"))
    return "Torch %s." % p.get("state", "on")


def h_vibrate(p):
    sh("termux-vibrate -d 400")
    return "Vibrate ho gaya."


def h_contacts(p):
    q = str(p.get("query", "") or "").lower()
    _, out = sh("termux-contact-list")
    people = jload(out)
    if q:
        people = [x for x in people if q in str(x.get("name", "")).lower()]
    if not people:
        return "Koi contact nahi."
    out_l = []
    for x in people[:8]:
        nums = x.get("number", [])
        out_l.append("%s: %s" % (x.get("name", "?"),
                                 nums[0].get("number") if nums else "?"))
    return " | ".join(out_l)


def h_dialog(p):
    kind = str(p.get("kind", "text") or "text").lower()
    title = str(p.get("title", "REYA") or "REYA")
    hint = str(p.get("hint", "") or "")
    if kind == "confirm":
        _, out = sh("termux-dialog confirm -i '%s' -t '%s'" %
                    (hint.replace("'", "'\\''"), title.replace("'", "'\\''")),
                    timeout=150)
    elif kind == "radio":
        opts = str(p.get("options", "") or "")
        _, out = sh("termux-dialog radio -v '%s' -t '%s'" %
                    (opts.replace("'", "'\\''"), title.replace("'", "'\\''")),
                    timeout=150)
    else:
        _, out = sh("termux-dialog text -i '%s' -t '%s'" %
                    (hint.replace("'", "'\\''"), title.replace("'", "'\\''")),
                    timeout=150)
    try:
        d = json.loads(out)
        if d.get("code") == -2:
            return "User ne cancel kiya."
        return "User bola: %s" % (d.get("text", "?"))
    except Exception:
        return out[:300] or "Koi jawab nahi."


def h_brightness(p):
    try:
        lvl = max(1, min(255, int(p.get("level", 128) or 128)))
    except Exception:
        lvl = 128
    sh("termux-brightness %d" % lvl)
    return "Brightness %d kar di." % lvl


def h_volume(p):
    stream = str(p.get("stream", "music") or "music").lower()
    if stream not in ("alarm", "music", "notification", "ring", "system",
                      "call"):
        stream = "music"
    try:
        lvl = max(0, min(15, int(p.get("level", 8) or 8)))
    except Exception:
        lvl = 8
    sh("termux-volume %s %d" % (stream, lvl))
    return "%s volume %d." % (stream, lvl)


def h_wallpaper(p):
    path = str(p.get("path", "") or "").strip()
    if not path or not os.path.exists(path):
        return "Wallpaper file nahi mili — pehle file_push/photo se rakho."
    code, _ = sh("termux-wallpaper -f '%s'" % path.replace("'", "'\\''"))
    return "Wallpaper laga diya." if code == 0 else "Wallpaper fail."


def h_sensors(p):
    _, out = sh("termux-sensor -s accelerometer,gyroscope,light,proximity "
                "-n 1", timeout=30)
    try:
        data = json.loads(out)
        bits = []
        for name in ("LSM6DSO Accelerometer", "accelerometer"):
            pass
        acc = data.get("LSM6DSO Accelerometer") or data.get("accelerometer")
        if acc:
            v = acc.get("values", [])
            bits.append("tilt=[%s]" % ",".join(str(round(x, 1)) for x in v))
        for key in ("light", "proximity", "Light", "Proximity"):
            for k, v in (data.items() if isinstance(data, dict) else []):
                if key.lower() in k.lower() and isinstance(v, dict):
                    vals = v.get("values", [])
                    if vals:
                        bits.append("%s=%s" % (k.split()[-1], vals[0]))
                    break
        return "Sensors: " + (" | ".join(bits) if bits else out[:200])
    except Exception:
        return out[:300] or "Sensors nahi mile."


def h_mic(p):
    try:
        secs = max(2, min(60, int(p.get("seconds", 10) or 10)))
    except Exception:
        secs = 10
    path = "/sdcard/reya_voice.m4a"
    # -l SECONDS me hai; -q recording finalize karta hai (bina iske file bekaar)
    code, _ = sh("timeout %d termux-microphone-record -f %s -l %d; "
                 "termux-microphone-record -q" % (secs + 20, path, secs),
                 timeout=secs + 30)
    if code != 0 or not os.path.exists(path):
        return {"error": "Recording fail (mic permission check karo)."}
    return _b64_file(path)


def h_find(p):
    sh("termux-volume ring 7; termux-volume music 15")
    sh("termux-vibrate -d 1500")
    sh("termux-tts-speak '%s'" % "Main yaha hoon".replace("'", "'\\''"))
    sh("termux-torch on")
    return "Phone baj raha + torch ON hai, sir. Mil jaye to 'torch off' bolna."


def h_wifi_scan(p):
    _, out = sh("termux-wifi-scaninfo", timeout=40)
    try:
        nets = json.loads(out)
        if not nets:
            return "Koi WiFi nahi dikha."
        nets = sorted(nets, key=lambda n: n.get("rssi", -999), reverse=True)
        return " | ".join("%s (%sdBm)" % (n.get("ssid", "?"),
                                          n.get("rssi", "?")) for n in nets[:8])
    except Exception:
        return out[:300] or "Scan fail (location on karo)."


def h_telephony(p):
    _, out = sh("termux-telephony-deviceinfo")
    try:
        d = json.loads(out)
        sim = d.get("simState") or d.get("sim_state", "?")
        op = d.get("networkOperatorName") or d.get("operator", "?")
        return "SIM: %s | Network: %s | roaming: %s" % (
            sim, op, d.get("networkRoaming", "?"))
    except Exception:
        return out[:300] or "Info nahi mili."


def h_nfc(p):
    _, out = sh("termux-nfc -w1", timeout=70)
    return out[:300] or "Koi NFC tag nahi mila (60s wait kiya)."


def h_download(p):
    url = str(p.get("url", "") or "").strip()
    if not url.startswith("http"):
        return {"error": "Sahi URL do."}
    code, _ = sh("command -v yt-dlp")
    if code != 0:
        c2, o2 = sh("pip install yt-dlp", timeout=300)
        if c2 != 0:
            return {"error": "yt-dlp install fail: %s" % o2[:150]}
    code, out = sh("yt-dlp --no-playlist -f 'bv*[height<=720]+ba/b[height<=720]/b' "
                   "-o '/sdcard/Download/%%(title).60s.%%(ext)s' '%s'" %
                   url.replace("'", "'\\''"), timeout=590)
    if code != 0:
        return {"error": "Download fail: %s" % out[-300:]}
    tail = out.strip().splitlines()
    dest = ""
    for line in reversed(tail):
        if "Destination:" in line:
            dest = line.split("Destination:")[-1].strip()
            break
    if dest and os.path.exists(dest) and os.path.getsize(dest) <= MAX_FILE:
        return _b64_file(dest)
    return "Download ho gaya phone me: %s" % (dest or "Download folder check karo.")


def h_open(p):
    url = str(p.get("url", "") or "").strip()
    if url:
        if not url.startswith("http"):
            url = "https://" + url
        code, out = sh("termux-open '%s'" % url.replace("'", ""))
        if code != 0 or "Error" in out:
            raise RuntimeError("Link nahi khula.")
        return "Link khol diya."
    raise RuntimeError("App-direct open Termux se nahi (ADB karega).")


def h_media(p):
    # next/prev/stop companion se (termux-media-player me nahi hai)
    op = str(p.get("op", "") or "info").lower()
    if op in ("next", "prev", "previous", "stop"):
        if op == "previous":
            op = "prev"
        return _companion_send("media", {"op": op}, timeout=20)
    # termux-media-player me sirf play/pause/info hai — toggle/next/prev ADB karega
    op = str(p.get("op", "") or "info").lower()
    if op == "stop":
        op = "pause"
    if op not in ("play", "pause", "info"):
        raise RuntimeError("Ye media key Termux se nahi (ADB karega).")
    code, out = sh("termux-media-player %s 2>&1 | head -c 300" % op)
    if code != 0:
        raise RuntimeError("Media control fail.")
    if op == "info" and (not out.strip() or "No track" in out):
        return "Kuch baj nahi raha."
    return out.strip()[:200] or "Ho gaya."


def h_info(p):
    _, model = sh("getprop ro.product.model")
    _, ver = sh("getprop ro.build.version.release")
    return "%s (Android %s)" % (model or "phone", ver or "?")


# ---------------- companion (REYA Companion APK, bina ADB) ----------------
# Termux -> app: `am broadcast` (explicit, blocked nahi).
# App -> Termux: /sdcard/Download/REYA-res-<id>.json (MediaStore, no perm).
COMPANION_ACTION = "com.reya.companion.CMD"
COMPANION_COMP = "com.reya.companion/.CommandReceiver"
COMPANION_DL = "/sdcard/Download"


def _companion_send(op, params=None, timeout=25):
    """App ko order bhejo, jawab wapas lao. Fail = RuntimeError."""
    import uuid as _uuid
    rid = _uuid.uuid4().hex[:12]
    args = json.dumps(params or {}, ensure_ascii=False).replace("'", "'\\''")
    cmd = ("am broadcast -a %s -n %s --es id '%s' --es op '%s' "
           "--es args '%s' --es secret '%s'") % (
        COMPANION_ACTION, COMPANION_COMP, rid, op, args,
        SECRET.replace("'", ""))
    code, out = sh(cmd, timeout=15)
    if code != 0:
        raise RuntimeError("companion tak baat nahi (%s)" % out[:100])
    path = "%s/REYA-res-%s.json" % (COMPANION_DL, rid)
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(path):
            try:
                d = json.load(open(path, encoding="utf-8"))
            finally:
                try:
                    os.remove(path)
                except Exception:
                    pass
            if not d.get("ok"):
                raise RuntimeError(str(d.get("result", "app ne fail kaha"))[:200])
            return d.get("result", "ho gaya")
        time.sleep(1)
    raise RuntimeError(
        "app ne %ss me jawab nahi (accessibility on? pair hua?)" % timeout)


def h_provision(p):
    _companion_send("provision", {}, timeout=15)
    return "App pair ho gayi."


def h_app_open(p):
    pkg = str(p.get("package", "") or "").strip()
    app = str(p.get("app", "") or "").strip()
    url = str(p.get("url", "") or "").strip()
    if not pkg and not app and not url:
        raise RuntimeError("app ka naam do (package nahi chahiye).")
    # Unlock app ke andar hota hai (khula ho to turant, band ho to PIN-tap).
    # v1.4+: spoken 'app' phone me hi resolve hota hai (ADB-style, no mapping).
    prm = {}
    if pkg:
        prm["package"] = pkg
    if app:
        prm["app"] = app
    if url:
        prm["url"] = url
    return _companion_send("open_app", prm, timeout=60)


def h_app_close(p):
    return _companion_send("close_app", {}, timeout=45)


def h_app_list(p):
    return _companion_send("app_list", {}, timeout=60)


def h_lock(p):
    return _companion_send("lock", {}, timeout=20)


def h_unlock(p):
    return _companion_send("unlock", {}, timeout=45)


def h_ui(p):
    op = str(p.get("op", "") or "tap").lower()
    if op not in ("tap", "swipe", "type", "key", "scroll"):
        raise RuntimeError("ui op: tap/swipe/type/key/scroll.")
    # Unlock app ke andar hota hai (svcDo -> ensureUnlocked), yahan nahi.
    prm = {"op": op}
    for k in ("x", "y", "x1", "y1", "x2", "y2", "ms", "text", "key", "dir"):
        if p.get(k) not in (None, ""):
            prm[k] = p[k]
    return _companion_send(op, prm, timeout=45)


def h_uscreen(p):
    op = str(p.get("op", "") or "text").lower()
    if op == "nodes":
        # ADB-free phone_agent: coords wali node list (v1.5+ Companion)
        return _companion_send("screen_nodes", {}, timeout=25)
    if op == "shot":
        r = _companion_send("screenshot", {}, timeout=25)
        import re as _re
        m = _re.search(r"(REYA-shot-\d+\.png)", str(r))
        if not m:
            return str(r)
        return _b64_file("%s/%s" % (COMPANION_DL, m.group(1)))
    return _companion_send("screen_text", {}, timeout=25)


def h_restart(p):
    import threading as _th

    def _later():
        time.sleep(3)
        os.execv(sys.executable, [sys.executable,
                                  os.path.abspath(__file__)])

    _th.Thread(target=_later, daemon=True).start()
    return "Agent restart ho raha (naya code load hoga)."


def h_mission(p):
    op = str(p.get("op", "status") or "status").lower()
    if op not in ("start", "stop", "status", "test"):
        return "op batao: start/stop/status."
    code, out = sh("bash $HOME/mission.sh %s" % op,
                   timeout=90 if op != "stop" else 120)
    return out.strip()[:400] or ("Mission %s ho gaya." % op)


HANDLERS = {
    "status": h_status, "exec": h_exec, "sms_list": h_sms_list,
    "sms_send": h_sms_send, "read_otp": h_read_otp, "call_log": h_call_log,
    "location": h_location, "battery": h_battery, "wifi_info": h_wifi_info,
    "clipboard_get": h_clipboard_get, "clipboard_set": h_clipboard_set,
    "photo": h_photo, "file_pull": h_file_pull,
    "notifications": h_notifications, "speak": h_speak, "torch": h_torch,
    "vibrate": h_vibrate, "contacts": h_contacts,
    "dialog": h_dialog, "brightness": h_brightness, "volume": h_volume,
    "wallpaper": h_wallpaper, "sensors": h_sensors, "mic": h_mic,
    "find_phone": h_find, "wifi_scan": h_wifi_scan,
    "telephony": h_telephony, "nfc": h_nfc, "download": h_download,
    "restart": h_restart, "mission": h_mission,
    "open": h_open, "media": h_media, "info": h_info,
    "provision": h_provision, "app_open": h_app_open,
    "app_close": h_app_close, "app_list": h_app_list, "lock": h_lock, "unlock": h_unlock,
    "ui": h_ui, "uscreen": h_uscreen,
}

AGENT_VERSION = "v13"
EVENTS = "reya/%s/events" % PHONE_ID
WATCH_STATE_FILE = os.path.expanduser("~/.reya-watch.json")
_CLIENT = None
_BG_ON = False  # heartbeat/watch threads sirf ek baar start honge (reconnect leak fix)


def _new_client():
    """paho-mqtt v1/v2 dono pe chalne wala client."""
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
    except Exception:
        return mqtt.Client()


def _try_connect():
    """Broker list me se pehle REAL broker se jodo.

    Sirf TCP khulna kaafi nahi (emqx:1883 nakli-LIVE deta hai) —
    CONNACK rc=0 aana chahiye, tabhi broker OK.
    """
    last_err = "koi broker nahi"
    for host, port, tls in BROKERS:
        ev = threading.Event()
        state = {}

        def _on_conn(_c, _u, _f, rc, *a):
            state["rc"] = rc
            if rc == 0:
                ev.set()

        c = None
        try:
            c = _new_client()
            if tls:
                try:
                    c.tls_set()  # system CA (ca-certificates chahiye)
                except Exception as e:
                    last_err = "TLS %s: %s" % (host, str(e)[:60])
                    continue
            c.on_message = on_msg
            c.on_connect = _on_conn
            try:
                c.connect(host, port, keepalive=60)
            except Exception as e:
                last_err = "%s:%s %s" % (host, port, str(e)[:80])
                continue
            end = time.time() + 10
            while time.time() < end and not ev.is_set():
                try:
                    c.loop(timeout=1.0)
                except Exception:
                    break
            if not ev.is_set() or state.get("rc") != 0:
                last_err = "%s:%s CONNACK nahi (nakli-LIVE skip)" % (host, port)
                print("[reya-agent] broker skip: %s" % last_err)
                try:
                    c.disconnect()
                except Exception:
                    pass
                continue
            print("[reya-agent] broker OK: %s:%s%s" % (host, port, " (TLS)" if tls else ""))
            return c
        except Exception as e:
            last_err = "%s:%s %s" % (host, port, str(e)[:80])
            print("[reya-agent] broker miss: %s" % last_err)
            try:
                if c is not None:
                    c.disconnect()
            except Exception:
                pass
    raise RuntimeError(last_err)


def _start_bg_once():
    """Heartbeat + watcher threads ek hi baar (har reconnect pe naye nahi)."""
    global _BG_ON
    if _BG_ON:
        return
    _BG_ON = True
    threading.Thread(target=heartbeat, daemon=True).start()
    threading.Thread(target=watch_loop, daemon=True).start()


def _load_watch_state():
    try:
        d = json.load(open(WATCH_STATE_FILE, encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_watch_state(s):
    try:
        open(WATCH_STATE_FILE, "w", encoding="utf-8").write(json.dumps(s))
    except Exception:
        pass


def _publish_event(client, etype, title, body):
    try:
        client.publish(EVENTS, enc({"type": etype, "title": title,
                                    "body": (body or "")[:300],
                                    "ts": int(time.time())}), qos=1)
        print("[watch] %s: %s" % (etype, title[:60]))
    except Exception as e:
        print("[watch] send miss: %s" % str(e)[:80])


def _otp_of(text):
    import re
    m = re.search(r"(?<!\d)(\d{4,8})(?!\d)", text or "")
    if m and re.search(r"otp|code|verify|password", text or "", re.I):
        return m.group(1)
    return ""


def _poll_calls(client, st):
    _, out = sh("termux-call-log -l 10")
    calls = jload(out)
    if not isinstance(calls, list) or not calls:
        return
    try:
        last = float(st.get("last_call_date") or 0)
    except Exception:
        last = 0
    newest = last
    fresh = []
    for c in calls:
        try:
            d = float(c.get("date") or 0)
        except Exception:
            continue
        newest = max(newest, d)
        if last and d > last:
            fresh.append((d, c))
    st["last_call_date"] = newest
    for _, c in sorted(fresh):
        if str(c.get("type", "")).upper() == "MISSED":
            name = c.get("name") or c.get("number", "?")
            _publish_event(client, "call_missed", "Missed call",
                           "%s ki missed call aayi." % name)


def _poll_sms(client, st):
    _, out = sh("termux-sms-list -l 15 -t inbox")
    msgs = jload(out)
    if not isinstance(msgs, list):
        return
    seen = set(st.get("seen_sms") or [])
    first = not seen
    keep = list(seen)
    for m in msgs:
        mid = "%s|%s|%s" % (m.get("number"),
                             m.get("date") or m.get("received"),
                             str(m.get("body", ""))[:24])
        if mid in seen:
            continue
        keep.append(mid)
        if first:
            continue  # pehli baar purana inbox mat uchhalo
        body = str(m.get("body", ""))
        num = m.get("number", "?")
        otp = _otp_of(body)
        if otp:
            _publish_event(client, "sms_otp", "OTP aaya",
                           "%s se OTP: %s" % (num, otp))
        else:
            _publish_event(client, "sms", "SMS aaya",
                                 "%s: %s" % (num, body[:120]))
    st["seen_sms"] = keep[-60:]


def _poll_notif(client, st):
    _, out = sh("termux-notification-list")
    items = jload(out)
    if not isinstance(items, list):
        return
    seen = set(st.get("seen_notif") or [])
    first = not seen
    keep = list(seen)
    for n in items:
        pkg = str(n.get("packageName", ""))
        title = str(n.get("title", "") or "")
        text = str(n.get("text", "") or n.get("content", "") or
                   n.get("subText", "") or n.get("bigText", "") or "")
        key = "%s|%s|%s" % (pkg, title, text[:60])
        if key in seen:
            continue
        keep.append(key)
        if first:
            continue
        if pkg in ("android", "com.android.systemui") or not (title or text):
            continue
        pl = pkg.lower()
        label = ("WhatsApp" if "whatsapp" in pl
                 else "Telegram" if "telegram" in pl
                 else "Instagram" if "instagram" in pl
                 else pkg.split(".")[-1])
        _publish_event(client, "notification", "%s pe msg" % label,
                       "%s: %s" % (title, text[:140]))
    st["seen_notif"] = keep[-60:]


def _poll_battery(client, st):
    _, out = sh("termux-battery-status")
    try:
        b = json.loads(out)
        pct = int(b.get("percentage") or 0)
    except Exception:
        return
    status = str(b.get("status", "")).upper()
    plugged = str(b.get("plugged", "")).upper()
    if pct <= 20 and pct > 0 and not st.get("batt_low"):
        st["batt_low"] = True
        _publish_event(client, "battery_low", "Battery low",
                       "Sirf %d%% bachi, charger lagao." % pct)
    elif pct >= 30:
        st["batt_low"] = False
    full = (status == "FULL") or (pct >= 99 and plugged and
                                  "UNPLUGGED" not in plugged)
    if full and not st.get("batt_full"):
        st["batt_full"] = True
        _publish_event(client, "battery_full", "Charging full",
                       "Battery %d%% — charger nikaal sakte ho." % pct)
    elif "DISCHARGING" in status:
        st["batt_full"] = False
    try:
        temp = float(b.get("temperature")) if b.get("temperature") is not None else None
    except Exception:
        temp = None
    if temp is not None:
        if temp >= 45 and not st.get("batt_hot"):
            st["batt_hot"] = True
            _publish_event(client, "battery_hot", "Phone garam",
                           "Temperature %sC — bhaari kaam roko." % temp)
        elif temp < 40:
            st["batt_hot"] = False


def _poll_storage(client, st):
    import re
    now = time.time()
    try:
        last = float(st.get("storage_ts") or 0)
    except Exception:
        last = 0
    if now - last < 3600:
        return
    st["storage_ts"] = now
    _, out = sh("df /sdcard | tail -1")
    m = re.search(r"(\d+)%", out)
    if m and int(m.group(1)) >= 90:
        _publish_event(client, "storage_low", "Storage full",
                       "Phone storage %s%% bhar gaya — safai karo." % m.group(1))


def watch_loop():
    st = _load_watch_state()
    print("[watch] nazar shuru: calls/sms/notif/battery/storage")
    while True:
        c = _CLIENT
        if c is None:
            time.sleep(5)
            continue
        for name, fn in (("calls", _poll_calls), ("sms", _poll_sms),
                         ("notif", _poll_notif), ("battery", _poll_battery),
                         ("storage", _poll_storage)):
            try:
                fn(c, st)
            except Exception as e:
                print("[watch] %s: %s" % (name, str(e)[:60]))
        _save_watch_state(st)
        time.sleep(20)


def on_msg(client, userdata, msg):
    global _CLIENT
    _CLIENT = client
    try:
        data = dec(msg.payload)
    except Exception:
        return  # apni chitthi nahi (galat secret wala)
    fn = HANDLERS.get(data.get("action", ""))
    rid = data.get("id", "")
    _alog("CMD %s %s" % (data.get("action", "?"),
                          json.dumps(data.get("params", {}) or {})[:150]))
    if not fn:
        _alog("FAIL %s action nahi aata" % rid)
        client.publish(RES, enc({"id": rid, "ok": False,
                                 "error": "action nahi aata"}), qos=1)
        return
    try:
        result = fn(data.get("params", {}) or {})
        _alog("OK %s %s" % (rid, str(result)[:120]))
        client.publish(RES, enc({"id": rid, "ok": True,
                                 "result": result}), qos=1)
    except Exception as e:
        _alog("FAIL %s %s" % (rid, str(e)[:150]))
        client.publish(RES, enc({"id": rid, "ok": False,
                                 "error": str(e)[:200]}), qos=1)
    print("[reya-agent] %s -> ok" % data.get("action", "?"))


def heartbeat():
    while True:
        try:
            c = _CLIENT
            if c is not None:
                c.publish(STATUS, enc({"phone": PHONE_ID, "ts": int(time.time()),
                                        "info": h_status({})}), qos=0)
        except Exception:
            pass
        time.sleep(60)


def main():
    import socket
    # Boot-time race fix: connect() default infinite block karta hai.
    # Timeout lagao taaki hang EXCEPTION bane aur retry loop khud sambhale.
    socket.setdefaulttimeout(20)
    if "PASTE_" in PHONE_ID or "PASTE_" in SECRET:
        sys.exit("Pehle upar CONFIG me PHONE_ID + SECRET bharo (REYA me action=pair se milega).")
    while True:
        try:
            print("[reya-agent] broker se jud raha...")
            client = _try_connect()
            client.subscribe(CMD, qos=1)
            client.publish(STATUS, enc({"phone": PHONE_ID, "ts": int(time.time()),
                                        "info": "agent start"}), qos=0)
            global _CLIENT
            _CLIENT = client
            _start_bg_once()
            print("[reya-agent] LIVE — REYA ke orders ka wait...")
            client.loop_forever()
        except KeyboardInterrupt:
            print("Band.")
            break
        except Exception as e:
            print("[reya-agent] reconnect 10s me... (%s)" % str(e)[:100])
            time.sleep(10)


if __name__ == "__main__":
    main()
