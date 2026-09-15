#!/data/data/com.termux/files/usr/bin/python3
# reya-ask.py — home-screen button se REYA-agent ko sawal, jawab toast me.
# Use:  python ~/reya-ask.py --action read_otp
#       python ~/reya-ask.py --action battery
#       python ~/reya-mqtt-agent.py agent se jawab aata hai (wohi phone!).
# Agent band ho to seedha Termux:API se chhote kaam khud kar leta hai.
import base64
import hashlib
import json
import subprocess
import sys
import threading
import time
import uuid

# --- CONFIG: agent wali values yaha bhi (deploy pe auto-bhar jayengi) ---
BROKER = "__BROKER__"
PORT = 1883
PHONE_ID = "__PHONE_ID__"
SECRET = "__SECRET__"
TIMEOUT = 45
# -------------------------------------------------------------------------

KEY = base64.urlsafe_b64encode(hashlib.sha256(SECRET.encode()).digest())

try:
    import paho.mqtt.client as mqtt
    from cryptography.fernet import Fernet
except ImportError as e:
    sys.exit("lib missing: %s" % e)

FERNET = Fernet(KEY)
CMD = "reya/%s/cmd" % PHONE_ID
RES = "reya/%s/res" % PHONE_ID

# Agent band ho to ye seedhe kar lo (koi brain nahi chahiye)
LOCAL = {
    "battery": ["termux-battery-status"],
    "wifi": ["termux-wifi-connectioninfo"],
    "torch-on": ["termux-torch on"],
    "torch-off": ["termux-torch off"],
    "vibrate": ["termux-vibrate -d 400"],
}


def toast(msg):
    try:
        subprocess.run(["termux-toast", str(msg)[:300]], timeout=10)
    except Exception:
        pass
    print(msg)


def short_answer(action, result):
    """Lambi report ko 1-line jawab banao (button ke liye)."""
    s = result if isinstance(result, str) else json.dumps(result)
    if action == "read_otp":
        import re
        m = re.search(r"OTP:\s*(\d{4,8})", s)
        return m.group(0) if m else s[:120]
    if action == "battery":
        import re
        m = re.search(r"\d{1,3}%[^.]*", s)
        return ("Battery " + m.group(0)) if m else s[:120]
    return s[:150]


def ask_agent(action, params):
    import paho.mqtt.client as _m  # noqa
    rid = uuid.uuid4().hex[:12]
    box = {}
    done = threading.Event()

    def _on_msg(_c, _u, msg):
        try:
            d = json.loads(FERNET.decrypt(msg.payload).decode())
        except Exception:
            return
        if d.get("id") == rid:
            box["r"] = d
            done.set()

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
    c.on_message = _on_msg
    import socket as _sock
    _old_to = _sock.getdefaulttimeout()
    _sock.setdefaulttimeout(20)
    try:
        c.connect(BROKER, PORT, keepalive=30)
        c.subscribe(RES, qos=1)
        c.loop_start()
        payload = FERNET.encrypt(json.dumps(
            {"id": rid, "action": action, "params": params or {},
             "ts": int(time.time())}).encode()).decode()
        c.publish(CMD, payload, qos=1)
        ok = done.wait(TIMEOUT)
    finally:
        try:
            _sock.setdefaulttimeout(_old_to)
        except Exception:
            pass
        try:
            c.loop_stop()
            c.disconnect()
        except Exception:
            pass
    if not ok:
        return None
    r = box.get("r", {})
    return r.get("result") if r.get("ok") else "FAIL: %s" % r.get("error", "?")


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--action", required=True)
    ap.add_argument("--param", action="append", default=[],
                    help="key=value extra params")
    a = ap.parse_args()
    params = {}
    for p in a.param:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip()] = v.strip()
    # Agent ko pucho; na mile to LOCAL wale khud karo
    res = None
    try:
        res = ask_agent(a.action, params)
    except Exception as e:
        res = None
        print("agent miss: %s" % str(e)[:80])
    if res is None and a.action in LOCAL:
        try:
            r = subprocess.run(LOCAL[a.action], capture_output=True, text=True,
                               timeout=20)
            res = (r.stdout or "").strip()[:300] or "Ho gaya."
        except Exception as e:
            res = "Fail: %s" % e
    if res is None:
        res = "Agent band hai — Termux khol ke agent chalao."
    toast(short_answer(a.action, res))


if __name__ == "__main__":
    main()
