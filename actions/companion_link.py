"""Native Companion link — PC seedha app se, Termux-free.

Same scheme as Termux bridge (Fernet + reya/{id}/cmd|res), bas phone_id
alag (config/companion.json). Cutover flag: use_native=true hote hi
router/agent/mission/events isi se baat karte hain.

Transport order: ntfy + MQTT HEDGED (same rid, phone dedupe karta hai),
jo pehle terminal jawab de wahi jeete. Jawab na aaye to ~40% budget pe
retry round-2 (same rid). App-error turant raise (AppError, dobara nahi).
"""

import json
import sys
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
    from cryptography.fernet import Fernet  # noqa: F401 (re-export parity)
    _CRYPTO_OK = True
except ImportError:
    _CRYPTO_OK = False


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CFG_PATH = BASE_DIR / "config" / "companion.json"
TERMUX_CFG = BASE_DIR / "config" / "termux.json"


def get_companion_config() -> dict:
    try:
        d = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        d = d if isinstance(d, dict) else {}
    except Exception:
        d = {}
    try:
        t = json.loads(TERMUX_CFG.read_text(encoding="utf-8"))
    except Exception:
        t = {}
    return {
        "phone_id": str(d.get("phone_id", "") or "").strip(),
        "broker": str(d.get("broker", "") or "broker.hivemq.com").strip(),
        "port": int(d.get("port", 1883) or 1883),
        "secret": str(t.get("secret", "") or ""),
        "timeout": int(d.get("timeout", 60) or 60),
        "use_native": bool(d.get("use_native", False)),
        "ably_key": str(d.get("ably_key", "") or "").strip(),
    }


def save_companion_config(phone_id: str = "", broker: str = "", port: int = 0,
                          timeout: int = 0, use_native: bool | None = None) -> None:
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
    if timeout:
        d["timeout"] = int(timeout)
    if use_native is not None:
        d["use_native"] = bool(use_native)
    CFG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CFG_PATH.write_text(json.dumps(d, indent=4, ensure_ascii=False), encoding="utf-8")


def native_enabled() -> bool:
    """Cutover switch — ek jagah. Tests isko patch karte hain."""
    try:
        _ncfg = get_companion_config()
        return bool(_ncfg.get("use_native") and _ncfg.get("phone_id")
                    and _ncfg.get("secret"))
    except Exception:
        return False


def _topics(phone_id: str) -> tuple[str, str, str]:
    base = f"reya/{phone_id}"
    return f"{base}/cmd", f"{base}/res", f"{base}/status"


def _new_client():
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
    except Exception:
        return mqtt.Client()


class AppError(RuntimeError):
    """App ne jawab diya par kaam FAIL (e.g. 'PIN pad nahi mila').

    Transport-error NAHI — dobara bhejna bekaar, caller seedha ye bole.
    (RuntimeError ka subclass: purane except-block pakadte rahenge.)
    """


# ── persistent connection pool (har call pe redial nahi) ─────────────
# Pehli call connect karti hai (~2-8s), aage reuse (~1s). Fail ho to
# entry drop + neeche hopping-fallback (purana reliable rasta).

_POOL: dict = {}
_POOL_LOCK = threading.Lock()
_PENDING: dict = {}
_PENDING_LOCK = threading.Lock()
_POOL_WAIT = 20  # pooled jawab ka max wait, phir hopping


def _pool_dispatch(_c, _u, msg, f):
    try:
        data = json.loads(f.decrypt(msg.payload).decode())
    except Exception:
        return
    rid = data.get("id", "")
    if not rid:
        return
    with _PENDING_LOCK:
        slot = _PENDING.get(rid)
    if slot is not None:
        try:
            slot[0]["res"] = data
            slot[1].set()
        except Exception:
            pass


def _pool_drop(key) -> None:
    with _POOL_LOCK:
        ent = _POOL.pop(key, None)
    if ent is not None:
        try:
            ent["client"].loop_stop()
        except Exception:
            pass
        try:
            ent["client"].disconnect()
        except Exception:
            pass


def _pool_get(cfg, f, res_topic):
    """Live pooled client (primary endpoint) ya None."""
    import socket as _sock
    key = (cfg["broker"], cfg["port"], cfg["phone_id"], cfg["secret"])
    with _POOL_LOCK:
        ent = _POOL.get(key)
        if ent is not None:
            try:
                if ent["client"].is_connected():
                    return ent["client"]
            except Exception:
                pass
            _POOL.pop(key, None)
        else:
            ent = None
    if ent is not None:
        try:
            ent["client"].loop_stop()
        except Exception:
            pass
        try:
            ent["client"].disconnect()
        except Exception:
            pass
    host = (cfg["broker"] or "broker.hivemq.com").strip()
    port = int(cfg["port"] or 1883)
    c = None
    _old_to = _sock.getdefaulttimeout()
    _sock.setdefaulttimeout(8)
    try:
        c = _new_client()
        conn = threading.Event()
        conn_rc: dict = {}

        def _oc(_c, _u, _fl, rc, *a):
            conn_rc["rc"] = rc
            if rc == 0:
                conn.set()

        c.on_message = lambda _c, _u, msg, _f=f: _pool_dispatch(_c, _u, msg, _f)
        c.on_connect = _oc
        c.connect(host, port, keepalive=30)
        end = time.time() + 8
        while time.time() < end and not conn.is_set():
            try:
                c.loop(timeout=1.0)
            except Exception:
                break
        if not conn.is_set() or conn_rc.get("rc") != 0:
            try:
                c.disconnect()
            except Exception:
                pass
            return None
        c.subscribe(res_topic, qos=1)
        c.loop_start()
        with _POOL_LOCK:
            for k in list(_POOL.keys()):
                if k != key:
                    _POOL.pop(k, None)
            _POOL[key] = {"client": c}
        return c
    except Exception:
        try:
            if c is not None:
                c.disconnect()
        except Exception:
            pass
        return None
    finally:
        try:
            _sock.setdefaulttimeout(_old_to)
        except Exception:
            pass


def _request_pooled(cfg, f, cmd_topic, res_topic, payload, rid, wait):
    """Pooled fast-path. Returns dict (jawab) ya None (hopping karo)."""
    key = (cfg["broker"], cfg["port"], cfg["phone_id"], cfg["secret"])
    try:
        client = _pool_get(cfg, f, res_topic)
    except Exception:
        return None
    if client is None:
        return None
    box: dict = {}
    done = threading.Event()
    with _PENDING_LOCK:
        _PENDING[rid] = (box, done)
    try:
        rc, _mid = client.publish(cmd_topic, payload, qos=1)
        if rc != 0:
            _pool_drop(key)
            return None
        if done.wait(wait):
            return box.get("res")
        # Jawab nahi = conn mara hua (half-open). Entry fek do taaki
        # agli call fresh redial kare — warna har call 20s yahin jalegi.
        _pool_drop(key)
        return None
    except Exception:
        _pool_drop(key)
        return None
    finally:
        with _PENDING_LOCK:
            _PENDING.pop(rid, None)


def request(action: str, params: dict | None = None, timeout: int = 0, device: str = "") -> dict:
    """Native app ko order — SIRF Nostr (baaki sab bahar, user order).
    device=nickname diya ho to us specific phone pe, warna default.
    """
    from actions import nostr_link as _nx
    from actions.link_errors import AppError as _AppError
    try:
        _dev = str(device or "").strip()
        if _dev:
            return _nx.request(action, params or {}, timeout=float(timeout or 20),
                               device=_dev)
        return _nx.request(action, params or {}, timeout=float(timeout or 20))
    except _AppError as e:
        raise RuntimeError(str(e)[:300])
    except Exception as e:
        raise RuntimeError(str(e)[:300])

    if not _MQTT_OK:  # ——— neeche purana hedge (DORMANT, chalta nahi) ———
        raise RuntimeError("'paho-mqtt' nahi — 'pip install paho-mqtt' chalao.")
    from actions.termux_control import _fernet, _iter_brokers
    cfg = get_companion_config()
    if not cfg["phone_id"]:
        raise RuntimeError("Native phone paired nahi — pehle provision karo.")
    if not cfg["secret"]:
        raise RuntimeError("Secret nahi (termux.json) — pehle 'termux pair' wala setup.")
    f = _fernet(cfg["secret"])
    cmd_topic, res_topic, _ = _topics(cfg["phone_id"])
    rid = uuid.uuid4().hex[:12]
    payload = f.encrypt(json.dumps(
        {"id": rid, "action": action, "params": params or {},
         "ts": int(time.time())}).encode()).decode()

    total = timeout or cfg["timeout"] or 60
    deadline = time.time() + total
    t0 = deadline - total

    # HEDGED: ntfy + MQTT ek saath, SAME rid (phone dedupe karta hai).
    # Jo pehle terminal jawab de wahi jeete (ok ho ya app-error).
    # Transport-fail wale raste bas haarte hain, error nahi banate.
    outcomes: dict = {}
    _workers: list = []
    # Retry tez: pehla jawab 2-4s me na aaye to turant dobara (same id).
    # Healthy answer waise bhi isse pehle aa jata hai — retry sirf
    # slow/lost case me lagti hai (extra traffic nahi healthy path pe).
    _round2_at = t0 + min(4.0, max(2.0, total * 0.15))
    _round2_fired = [False]

    def _fire_round():
        def _do_ntfy():
            try:
                from actions import ntfy_link as _nl
            except Exception:
                return
            try:
                outcomes["ntfy"] = ("ok", _nl.request(
                    action, params or {},
                    timeout=min(max(5, int(deadline - time.time())), 25),
                    rid=rid))
            except _nl.NtfyTransportError as _e:
                outcomes["ntfy"] = ("net", _e)
            except Exception as _e:
                outcomes["ntfy"] = ("err", AppError(str(_e)[:200]))

        def _do_mqtt():
            try:
                outcomes["mqtt"] = ("ok", _request_mqtt(
                    cfg, f, cmd_topic, res_topic, payload, rid, deadline, total))
            except AppError as _e:
                outcomes["mqtt"] = ("err", _e)
            except Exception as _e:
                outcomes["mqtt"] = ("net", _e)

        for _fn in (_do_ntfy, _do_mqtt):
            _th = threading.Thread(target=_fn, daemon=True)
            _workers.append(_th)
            _th.start()

    def _terminal():
        for _k in ("ntfy", "mqtt"):
            _v = outcomes.get(_k)
            if _v is not None and _v[0] == "ok":
                return ("ok", _v[1])
        for _k in ("ntfy", "mqtt"):
            _v = outcomes.get(_k)
            if _v is not None and _v[0] == "err":
                return ("err", _v[1])
        return (None, None)

    _fire_round()
    while time.time() < deadline:
        _kind, _val = _terminal()
        if _kind == "ok":
            return _val
        if _kind == "err":
            raise _val
        if not _round2_fired[0] and time.time() >= _round2_at:
            _round2_fired[0] = True
            print("[link] retry round-2 (same id)")
            _fire_round()
        # Round-2 se pehle dead-threads pe mat ruko (retry ka mauka do);
        # round-2 ke baad sab mare hon to deadline ka wait bekaar hai.
        if _round2_fired[0] and all(not _th.is_alive() for _th in _workers):
            break
        time.sleep(0.3)
    # Timeout: kisi ne app-error diya ho to wahi sach, warna transport-fail.
    _kind, _val = _terminal()
    if _kind == "err":
        raise _val
    _e1 = outcomes.get("ntfy")
    _e2 = outcomes.get("mqtt")
    _last = ""
    for _v in (_e1, _e2):
        if _v is not None and _v[0] == "net" and str(_v[1]):
            _last = str(_v[1])[:120]
            break
    raise RuntimeError(
        f"App ne {total}s me jawab nahi diya (aakhri: {_last or 'jawab nahi aaya'}). "
        "Agent app me ON hai? Net on hai?")


def _request_mqtt(cfg, f, cmd_topic, res_topic, payload, rid, deadline, total):
    """MQTT path (pooled + hopping). Returns dict ya raise (AppError/transport)."""
    remaining0 = max(5, int(deadline - time.time()))
    try:
        fast = _request_pooled(cfg, f, cmd_topic, res_topic, payload,
                               rid, min(remaining0, _POOL_WAIT))
    except Exception as e:
        print(f"[link] pool miss, hopping: {str(e)[:80]}")
        fast = None
    if fast is not None:
        if not fast.get("ok"):
            raise AppError(str(fast.get("error", "app ne fail kaha"))[:200])
        return fast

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

    from actions.termux_control import _iter_brokers
    brokers = list(_iter_brokers(cfg))
    per = max(5, remaining0 // max(1, len(brokers)))
    last_err = "jawab nahi aaya"
    import socket as _sock
    for host, port, tls in brokers:
        remaining = deadline - time.time()
        if remaining <= 1:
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
            raise AppError(str(res.get("error", "app ne fail kaha"))[:200])
        raise RuntimeError(
            f"App ne {total}s me jawab nahi diya (aakhri: {last_err}). "
            "Agent app me ON hai? Net on hai?")
    return res


def pair_new(broker: str = "", port: int = 0) -> dict:
    """Nayi pairing: id+secret banao, PC config save, QR payload do.

    App me MainActivity > 'QR scan karke pair karo' se scan hote hi
    vault+MQTT save + agent ON. (purani pairing overwrite hoti hai)
    """
    import secrets as _secrets
    phone_id = "phone-" + _secrets.token_hex(2)
    secret = _secrets.token_urlsafe(24)
    save_companion_config(phone_id=phone_id)
    try:
        t = json.loads(TERMUX_CFG.read_text(encoding="utf-8"))
        if not isinstance(t, dict):
            t = {}
    except Exception:
        t = {}
    t["secret"] = secret
    TERMUX_CFG.parent.mkdir(parents=True, exist_ok=True)
    TERMUX_CFG.write_text(json.dumps(t, indent=4, ensure_ascii=False),
                          encoding="utf-8")
    return {"v": 1, "id": phone_id, "secret": secret,
            "broker": broker or "", "port": port or 0}


def print_qr(payload: dict) -> str:
    """ASCII QR (terminal/chat me scannable) + PNG file. Returns PNG path."""
    import qrcode
    text = json.dumps(payload, separators=(",", ":"))
    qr = qrcode.QRCode(border=1)
    qr.add_data(text)
    qr.make(fit=True)
    png = str(BASE_DIR / "reya-pair-qr.png")
    try:
        qr.make_image().save(png)
    except Exception as e:
        png = f"(PNG fail: {e})"
    print("---- REYA PAIR QR (phone se scan karo) ----")
    qr.print_ascii(invert=True)
    print("------------------------------------------")
    print(f"PNG: {png}")
    return png


if __name__ == "__main__":
    import sys as _sys
    if len(_sys.argv) > 1 and _sys.argv[1] in ("pair-qr", "pair_qr"):
        _p = pair_new()
        print_qr(_p)
        print("Scan ke baad app me agent ON hoga. PC config save ho gayi.")
    else:
        print("use: py -m actions.companion_link pair-qr")
