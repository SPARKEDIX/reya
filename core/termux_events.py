# core/termux_events.py
# Phone webhooks suno — call/SMS/battery/storage khabar aate hi REYA bole.
#
# Kaam kaise karta hai:
#   Phone ka watcher (reya-mqtt-agent.py) nayi ghatna dekhte hi encrypted event
#   bhejta hai -> ye listener use pakad ke notify-center me daalta hai ->
#   REYA khud bol padti hai jab tum shaant hoge (beech me nahi kategi).
# Khaas khabrein (missed call, battery) Notion journal me bhi likhi jaati hain.
# Listener REYA ke saath khud start hota hai (main.py hook), alag se kuch nahi.

import json
import threading
import time
from collections import deque

RECENT_MAX = 30

_lock = threading.RLock()
RECENT: deque = deque(maxlen=RECENT_MAX)
_started = False

# Journal me sirf milestone — har WhatsApp msg journal me nahi (spam hoga).
JOURNAL_TYPES = {"call_missed", "battery_low", "battery_full", "storage_low"}


def _notify(title: str, body: str) -> None:
    try:
        from agent.notify import get_notify_center
        get_notify_center().push(title, body)
    except Exception as e:
        print(f"[tx-events] notify miss: {e}")


def _journal(text: str) -> None:
    try:
        from actions.notion_control import notion_control
        notion_control({"action": "journal", "text": text})
    except Exception:
        pass  # Notion set nahi ho to khamoshi se skip


def _handle_event(data: dict) -> bool:
    """Ek event digest karo. Returns True agar apna tha."""
    if not isinstance(data, dict):
        return False
    etype = str(data.get("type", "") or "").strip()
    title = str(data.get("title", "") or "").strip()
    body = str(data.get("body", "") or "").strip()
    if not etype or not title:
        return False
    item = {"ts": int(data.get("ts") or time.time()),
            "type": etype, "title": title, "body": body}
    with _lock:
        RECENT.append(item)
    _notify("\U0001F4F1 " + title, body[:200])
    if etype in JOURNAL_TYPES:
        _journal("Phone: %s — %s" % (title, body[:150]))
    print(f"[tx-events] {etype}: {title} — {body[:80]}")
    return True


def get_recent(n: int = 10) -> list[dict]:
    with _lock:
        items = list(RECENT)
    return items[-max(1, min(30, n)):][::-1]


def _listen_loop() -> None:
    try:
        import paho.mqtt.client as mqtt
    except ImportError:
        print("[tx-events] paho-mqtt nahi — listener band.")
        return
    from actions import termux_control as tc
    while True:
        try:
            cfg = tc.get_termux_config()
            if not cfg.get("phone_id") or not cfg.get("secret"):
                time.sleep(30)
                continue
            f = tc._fernet(cfg["secret"])
            cmd_t, res_t, _ = tc._topics(cfg["phone_id"])
            evt_t = "reya/%s/events" % cfg["phone_id"]
            # Native cutover: app ka events topic bhi (same secret)
            native_evt = ""
            try:
                from actions import companion_link as _cl
                _ncfg = _cl.get_companion_config()
                if _ncfg.get("phone_id"):
                    native_evt = "reya/%s/events" % _ncfg["phone_id"]
            except Exception:
                native_evt = ""

            def _on_msg(_c, _u, msg):
                try:
                    data = json.loads(f.decrypt(msg.payload).decode())
                except Exception:
                    return
                try:
                    _handle_event(data)
                except Exception as e:
                    print(f"[tx-events] handle miss: {e}")

            c = None
            connected = ""
            for host, port, tls in tc._iter_brokers(cfg):
                try:
                    try:
                        nc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
                    except Exception:
                        nc = mqtt.Client()
                    if tls:
                        nc.tls_set()
                    import threading as _th
                    conn = _th.Event()

                    def _oc(_c, _u, _f, rc, *a, _e=conn):
                        if rc == 0:
                            _e.set()

                    nc.on_message = _on_msg
                    nc.on_connect = _oc
                    import socket as _sock
                    _old_to = _sock.getdefaulttimeout()
                    _sock.setdefaulttimeout(10)
                    try:
                        nc.connect(host, port, keepalive=60)
                    finally:
                        try:
                            _sock.setdefaulttimeout(_old_to)
                        except Exception:
                            pass
                    # Nakli-LIVE skip: CONNACK rc=0 chahiye
                    end = time.time() + 8
                    while time.time() < end and not conn.is_set():
                        try:
                            nc.loop(timeout=1.0)
                        except Exception:
                            break
                    if not conn.is_set():
                        try:
                            nc.disconnect()
                        except Exception:
                            pass
                        continue
                    c = nc
                    connected = "%s:%s" % (host, port)
                    break
                except Exception:
                    try:
                        nc.disconnect()
                    except Exception:
                        pass
                    continue
            if c is None or not connected:
                raise RuntimeError("koi broker reachable nahi")
            c.subscribe(evt_t, qos=1)
            if native_evt and native_evt != evt_t:
                c.subscribe(native_evt, qos=1)
                print("[tx-events] +native: %s" % native_evt)
            print("[tx-events] sun raha hoon: %s (%s)" % (evt_t, connected))
            c.loop_forever()
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"[tx-events] reconnect 15s me... ({str(e)[:100]})")
            time.sleep(15)


def start_listener() -> bool:
    """Idempotent — kitni baar bulao, ek hi listener chalega."""
    global _started
    with _lock:
        if _started:
            return True
        _started = True
    threading.Thread(target=_listen_loop, daemon=True,
                     name="TermuxEvents").start()
    return True
