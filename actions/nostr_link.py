"""Nostr transport — phone ka EKMATRA raasta (multi-relay, WSS).

Koi company nahi, koi account/token nahi, koi quota nahi, koi nayi app nahi:
  PC <--WSS--> 3 public relay <--WSS--> PHONE  (dono side bahar dial-out,
  NAT-proof, ghar ho ya Delhi). Content Fernet (id/action/params/ts) —
  relay sirf dibba dekhte hain, chitthi nahi.

Pata (addressing, NIP-01):
  PC keypair (priv companion.json me, auto-banta) + PHONE keypair (vault me).
  Command: PC sign, tags [["p", ph_pub]] ; phone sub authors=[pc_pub]+#p.
  Jawab:   phone sign, tags [["p", pc_pub]] ; PC sub authors=[ph_pub]+#p.
  Hello:   phone sign, tags [["p", pc_pub]], content {"hello": phone_id}
           (author==ph_pub se PC seekhta hai — koi transfer nahi!).
Relays: damus + nos.lol + primal (1 mare to 2 zinda — andar hi hedge).

Speed: persistent socket (~0.3-1s typical). Har command pe ack (rid) +
andar retry — 100/100 completion target.
"""

import json
import threading
import time
import uuid
from pathlib import Path

from .link_errors import AppError, TransportError

try:
    import websocket as _ws
    _WS_OK = True
except ImportError:
    _WS_OK = False

try:
    from coincurve import PrivateKey as _Priv
    _EC_OK = True
except ImportError:
    _EC_OK = False

BASE_DIR = Path(__file__).resolve().parent.parent
COMPANION_CFG = BASE_DIR / "config" / "companion.json"
TERMUX_CFG = BASE_DIR / "config" / "termux.json"

RELAYS = [
    "wss://nos.lol",
    "wss://relay.primal.net",
    "wss://relay.nostr.band",
]
KIND = 1
TIMEOUT_S = 20.0


def _need():
    if not _WS_OK:
        raise TransportError("'websocket-client' nahi — 'pip install websocket-client' chalao.")
    if not _EC_OK:
        raise TransportError("'coincurve' nahi — 'pip install coincurve' chalao.")


def _fernet(secret: str):
    from cryptography.fernet import Fernet
    import base64
    import hashlib
    if not secret:
        raise TransportError("Secret nahi — pehle QR pair karo.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def _load_json(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_json(p: Path, d: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1), encoding="utf-8")


def _cfg() -> dict:
    c = _load_json(COMPANION_CFG)
    t = _load_json(TERMUX_CFG)
    return {"phone_id": str(c.get("phone_id", "") or "").strip(),
            "secret": str(t.get("secret", "") or ""),
            "pc_priv": str(c.get("nostr_priv", "") or "").strip(),
            "ph_pub": str(c.get("nostr_ph_pub", "") or "").strip()}


def _ensure_keys() -> tuple[str, str]:
    """PC keypair (priv hex, pub hex). Pehli baar auto-banta hai."""
    _need()
    c = _cfg()
    if c["pc_priv"]:
        try:
            pub = _Priv.from_hex(c["pc_priv"]).public_key.format(compressed=True)[1:].hex()
            return c["pc_priv"], pub
        except Exception:
            pass
    k = _Priv()
    priv, pub = k.to_hex(), k.public_key.format(compressed=True)[1:].hex()
    d = _load_json(COMPANION_CFG)
    d["nostr_priv"] = priv
    _save_json(COMPANION_CFG, d)
    return priv, pub


def _norm_nick(n: str) -> str:
    """Nickname normalize: lower, a-z0-9_- only, max 32. Empty = default device."""
    import re as _re
    n = str(n or "").strip().lower().replace(" ", "_")
    n = _re.sub(r"[^a-z0-9_\-]", "", n)[:32]
    return n


def pc_pub() -> str:
    return _ensure_keys()[1]


def _load_companion() -> dict:
    d = _load_json(COMPANION_CFG)
    return d if isinstance(d, dict) else {}


def _save_companion(d: dict) -> None:
    _save_json(COMPANION_CFG, d)


def list_paired_devices() -> dict:
    """Returns {nickname|default: {phone_id, paired: bool}} for UI/voice."""
    c = _load_companion()
    out: dict = {}
    pid = str(c.get("phone_id", "") or "")
    if pid:
        out["default"] = {"phone_id": pid,
                          "paired": bool(c.get("nostr_ph_pub", "")),
                          "nickname": str(c.get("default_nick", "") or "")}
    devs = c.get("devices", {})
    if isinstance(devs, dict):
        for nick, info in devs.items():
            if isinstance(info, dict):
                out[str(nick)] = {"phone_id": str(info.get("phone_id", "")),
                                  "paired": bool(info.get("ph_pub", ""))}
    return out


def _cfg_for(device: str = "") -> dict:
    """Config for default device or nickname. Falls back to default."""
    base = _cfg()
    nick = _norm_nick(device)
    if not nick:
        return base
    c = _load_companion()
    devs = c.get("devices", {})
    if isinstance(devs, dict) and nick in devs and isinstance(devs[nick], dict):
        info = devs[nick]
        pid = str(info.get("phone_id", "") or "")
        sec = str(info.get("secret", "") or "")
        php = str(info.get("ph_pub", "") or "")
        if pid and sec:
            return {"phone_id": pid, "secret": sec,
                    "pc_priv": base["pc_priv"], "ph_pub": php}
    # nickname unknown — return base so caller gets clear "not paired" error
    # + stash wanted nick for error message
    base["_wanted_nick"] = nick
    return base


def _sign(priv_hex: str, pub: str, content: str, tags: list, created_at: int = 0) -> dict:
    created_at = created_at or int(time.time())
    evt = [0, pub, created_at, KIND, tags, content]
    sid = __import__("hashlib").sha256(
        json.dumps(evt, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    sig = _Priv.from_hex(priv_hex).sign_schnorr(bytes.fromhex(sid)).hex()
    return {"id": sid, "pubkey": pub, "created_at": created_at, "kind": KIND,
            "tags": tags, "content": content, "sig": sig}


# ── relay connections (persistent, auto-reconnect) ──
_CONNS: dict = {}
_CONNS_LOCK = threading.Lock()
_INBOX: dict = {}
_INBOX_LOCK = threading.Lock()
_EVENTS: list = []
_EVENTS_LOCK = threading.Lock()
_SEEN: set = set()
_SEEN_LOCK = threading.Lock()
_HELLO = {}
_SUBS = {"cmd": None}  # pc sub id per conn handled inside worker


def _inbox_put(rid: str, data: dict) -> None:
    with _SEEN_LOCK:
        if rid in _SEEN:
            return
        _SEEN.add(rid)
        while len(_SEEN) > 500:
            _SEEN.pop()
    with _INBOX_LOCK:
        if rid not in _INBOX:
            _INBOX[rid] = data


def reset() -> None:
    with _CONNS_LOCK:
        conns = list(_CONNS.values())
        _CONNS.clear()
    for ws in conns:
        try:
            ws.close()
        except Exception:
            pass
    with _INBOX_LOCK:
        _INBOX.clear()
    with _EVENTS_LOCK:
        _EVENTS.clear()
    with _SEEN_LOCK:
        _SEEN.clear()
    _HELLO.clear()


def _route(url: str, msg: list) -> None:
    """Ek relay-event: hello-seekh ya rid-inbox. (Fernet yahi khulta hai.)"""
    if not isinstance(msg, list) or len(msg) < 3 or msg[0] != "EVENT":
        return
    ev = msg[2]
    if not isinstance(ev, dict):
        return
    content = str(ev.get("content", "") or "")
    if not content:
        return
    # hello (plain JSON, secret-free): {"hello": phone_id}
    try:
        hello = json.loads(content)
    except Exception:
        hello = None
    if isinstance(hello, dict) and hello.get("hello"):
        ph = str(ev.get("pubkey", "") or "")
        if len(ph) == 64:
            _HELLO["ph_pub"] = ph
            _HELLO["phone_id"] = str(hello.get("hello", "") or "")
            # PC config me lock (lifetime pairing) + nickname devices map
            try:
                d = _load_json(COMPANION_CFG)
                hello_id = str(hello.get("hello", "") or "")
                if d.get("nostr_ph_pub") != ph:
                    # Only overwrite default if hello matches default phone_id
                    # or default not yet paired (first phone).
                    if not d.get("phone_id") or hello_id == str(d.get("phone_id", "")) or not d.get("nostr_ph_pub"):
                        d["nostr_ph_pub"] = ph
                        if hello_id:
                            d["phone_id"] = hello_id
                # nickname devices: match by phone_id OR pending_nick
                devs = d.get("devices", {})
                if not isinstance(devs, dict):
                    devs = {}
                    d["devices"] = devs
                pend = str(d.get("pending_nick", "") or "")
                matched = ""
                for nick, info in devs.items():
                    if isinstance(info, dict) and hello_id and hello_id == str(info.get("phone_id", "")):
                        matched = str(nick)
                        break
                if not matched and pend:
                    matched = pend
                if matched:
                    if matched not in devs or not isinstance(devs[matched], dict):
                        devs[matched] = {}
                    devs[matched]["ph_pub"] = ph
                    if hello_id:
                        devs[matched]["phone_id"] = hello_id
                    # first named device becomes default_nick if none set
                    if not d.get("default_nick"):
                        d["default_nick"] = matched
                if "pending_nick" in d and matched:
                    d.pop("pending_nick", None)
                _save_json(COMPANION_CFG, d)
            except Exception:
                pass
        return
    # command-jawab (Fernet): author phone hona chahiye (post-pair check)
    cfg = _cfg()
    if cfg["ph_pub"] and str(ev.get("pubkey", "") or "") != cfg["ph_pub"]:
        return
    try:
        data = json.loads(_fernet(cfg["secret"]).decrypt(content.encode()).decode())
    except Exception:
        return
    rid = str(data.get("id", "") or "")
    if rid:
        if data.get("action") == "event":
            with _EVENTS_LOCK:
                _EVENTS.append(data)
                _EVENTS[:] = _EVENTS[-50:]
        else:
            _inbox_put(rid, data)


def events_drain() -> list:
    with _EVENTS_LOCK:
        out = list(_EVENTS)
        _EVENTS.clear()
    return out


def _worker(url: str) -> None:
    import time as _t
    backoff = 1.0
    while True:
        with _CONNS_LOCK:
            if url not in _CONNS:
                return
        try:
            ws = _ws.create_connection(url, timeout=15)
            with _CONNS_LOCK:
                if url not in _CONNS:
                    try:
                        ws.close()
                    except Exception:
                        pass
                    return
                _CONNS[url] = ws
            backoff = 1.0
            # sub: PC ko matlab (#p=pc_pub), hello samet
            _, pub = _ensure_keys()
            sub = "reya-" + uuid.uuid4().hex[:8]
            filt: dict = {"kinds": [KIND], "#p": [pub], "since": int(_t.time()) - 3600}
            cfg = _cfg()
            if cfg["ph_pub"]:
                filt["authors"] = [cfg["ph_pub"]]
            ws.send(json.dumps(["REQ", sub, filt]))
            ws.settimeout(60)
            while True:
                with _CONNS_LOCK:
                    if url not in _CONNS:
                        try:
                            ws.close()
                        except Exception:
                            pass
                        return
                try:
                    raw = ws.recv()
                except Exception:
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if isinstance(msg, list) and msg and msg[0] in ("EVENT", "EOSE", "OK", "NOTICE", "CLOSED"):
                    if msg[0] == "EVENT":
                        try:
                            _route(url, msg)
                        except Exception:
                            pass
        except Exception:
            pass
        try:
            _t.sleep(min(backoff, 15.0))
        except Exception:
            pass
        backoff = min(backoff * 2.0, 15.0)


def _ensure_conns(relays: list | None = None) -> None:
    _need()
    for url in (relays or RELAYS):
        with _CONNS_LOCK:
            if url in _CONNS:
                continue
            _CONNS[url] = None
        t = threading.Thread(target=_worker, args=(url,), daemon=True,
                             name=f"nostr-{url.split('/')[2]}")
        t.start()


def _publish(content: str, tags: list, relays: list | None = None) -> int:
    """Sab relay pe EVENT. Returns bhej count."""
    _need()
    priv, pub = _ensure_keys()
    ev = _sign(priv, pub, content, tags)
    wire = json.dumps(["EVENT", ev])
    n = 0
    with _CONNS_LOCK:
        items = [(u, w) for u, w in _CONNS.items()
                 if (relays is None or u in relays) and w is not None]
    for url, ws in items:
        try:
            ws.send(wire)
            n += 1
        except Exception:
            pass
    # connected-nahi-abhi: thoda ruko, phir jo jud gaya uspe bhejo
    if n == 0:
        time.sleep(3.0)
        with _CONNS_LOCK:
            items = [(u, w) for u, w in _CONNS.items()
                     if (relays is None or u in relays) and w is not None]
        for url, ws in items:
            try:
                ws.send(wire)
                n += 1
            except Exception:
                pass
    return n


def wait_pair(timeout: float = 180.0, relays: list | None = None) -> dict:
    """Phone-hello ka wait (QR ke baad). Returns {ph_pub, phone_id}."""
    _ensure_conns(relays)
    t0 = time.time()
    last_show = 0.0
    while time.time() - t0 < timeout:
        if _HELLO.get("ph_pub"):
            return dict(_HELLO)
        c = _cfg()
        if c["ph_pub"]:
            return {"ph_pub": c["ph_pub"], "phone_id": c["phone_id"]}
        if time.time() - last_show > 15:
            last_show = time.time()
            with _CONNS_LOCK:
                n = sum(1 for w in _CONNS.values() if w is not None)
            print(f"[nx] sun raha hu... {int(time.time()-t0)}s ({n} relay jude)",
                  flush=True)
        time.sleep(1.0)
    raise TransportError("pair timeout — app me QR scan + agent ON karo")


def request(action: str, params: dict | None = None, timeout: float = TIMEOUT_S,
            rid: str = "", relays: list | None = None, device: str = "") -> dict:
    """Relay pe order, jawab lao. AppError seedha, baaki TransportError.
    device=nickname diya ho to us specific phone pe bhejo, warna default.
    """
    _need()
    cfg = _cfg_for(device) if str(device or "").strip() else _cfg()
    if not cfg["phone_id"] or not cfg["secret"]:
        want = _norm_nick(device)
        if want:
            raise TransportError(f"Device '{want}' paired nahi — pehle us naam se QR banao.")
        raise TransportError("Phone paired nahi (QR pehle).")
    if not cfg["ph_pub"]:
        want = str(cfg.get("_wanted_nick", "") or _norm_nick(device))
        if want:
            raise TransportError(f"Device '{want}' pair pending — uska QR scan karo.")
        raise TransportError("Nostr pair pending — app me QR scan karo.")
    f = _fernet(cfg["secret"])
    rid = rid or uuid.uuid4().hex[:12]
    tok = f.encrypt(json.dumps(
        {"id": rid, "action": action, "params": params or {},
         "ts": int(time.time())}).encode()).decode()
    tags = [["p", cfg["ph_pub"]]]
    _ensure_conns(relays)
    with _INBOX_LOCK:
        _INBOX.pop(rid, None)
    if _publish(tok, tags, relays) == 0:
        raise TransportError("koi relay juda nahi (net check karo)")
    deadline = time.time() + timeout
    republished = False
    while time.time() < deadline:
        with _INBOX_LOCK:
            data = _INBOX.pop(rid, None)
        if data is not None:
            if isinstance(data, dict) and data.get("ok") is False:
                raise AppError(str(data.get("error", "phone error"))[:300])
            return data if isinstance(data, dict) else {"result": data}
        # andar-retry: same rid, naya event (phone MsgDedupe sambhal lega)
        if not republished and time.time() > deadline - timeout + 2.0 and timeout > 5:
            republished = True
            try:
                _publish(tok, tags, relays)
            except Exception:
                pass
        time.sleep(0.2)
    raise TransportError(f"jawab {int(timeout)}s me nahi aaya (relay/phone check karo)")


def offer_qr(nickname: str = "") -> str:
    """Nostr pairing QR v3 (phone scan karega). Returns PNG path (persistent).

    - nickname empty: default device ka QR (purani pairing invalidate NAHI hoti,
      same id+secret reuse hota hai — baar-baar pair nahi karna padta).
    - nickname diya: us naam ka alag device (nayi id/secret sirf pehli baar,
      baad me reuse). Payload me "name" jata hai taaki app me naam dikhe.
    - Hamesha stable file bhi banti hai: reya-nostr-qr-persistent.png
      (default) ya reya-nostr-qr-<nick>.png — isko kabhi bhi kisi bhi
      mobile se scan karke connect ho sakte ho.
    """
    _need()
    import qrcode
    import secrets as _secrets
    nick = _norm_nick(nickname)
    if nick:
        d = _load_companion()
        devs = d.get("devices", {})
        if not isinstance(devs, dict):
            devs = {}
            d["devices"] = devs
        info = devs.get(nick, {})
        if not isinstance(info, dict):
            info = {}
        phone_id = str(info.get("phone_id", "") or "")
        secret = str(info.get("secret", "") or "")
        if not phone_id or not secret:
            phone_id = "phone-%s-%s" % (nick[:12], _secrets.token_hex(2))
            secret = _secrets.token_urlsafe(24)
            info["phone_id"] = phone_id
            info["secret"] = secret
            devs[nick] = info
            d["devices"] = devs
            d["pending_nick"] = nick
            _save_companion(d)
        else:
            # QR dobara dikhaya — hello mapping ke liye pending set rakho
            if not info.get("ph_pub"):
                d["pending_nick"] = nick
                _save_companion(d)
        payload = {"v": 3, "id": phone_id, "secret": secret,
                   "pc_pub": pc_pub(), "relays": RELAYS, "name": nick}
    else:
        cfg = _cfg()
        phone_id = cfg["phone_id"]
        secret = cfg["secret"]
        if not phone_id or not secret:
            # nayi pairing (purane pair-qr jaisi, par Nostr wali)
            phone_id = "phone-" + _secrets.token_hex(2)
            secret = _secrets.token_urlsafe(24)
            d = _load_json(COMPANION_CFG)
            d["phone_id"] = phone_id
            _save_json(COMPANION_CFG, d)
            t = _load_json(TERMUX_CFG)
            t["secret"] = secret
            _save_json(TERMUX_CFG, t)
        payload = {"v": 3, "id": phone_id, "secret": secret,
                   "pc_pub": pc_pub(), "relays": RELAYS}
    qr = qrcode.QRCode(border=1)
    qr.add_data(json.dumps(payload, separators=(",", ":")))
    qr.make(fit=True)
    # timestamped (history) + persistent (stable, dobara maangne ki zarurat nahi)
    ts_png = str(BASE_DIR / ("reya-nostr-qr-%d.png" % int(time.time())))
    try:
        qr.make_image().save(ts_png)
    except Exception:
        ts_png = ""
    if nick:
        png = str(BASE_DIR / ("reya-nostr-qr-%s.png" % nick))
    else:
        png = str(BASE_DIR / "reya-nostr-qr-persistent.png")
    try:
        qr.make_image().save(png)
    except Exception as e:
        png = ts_png or f"(PNG fail: {e})"
    print("---- REYA Nostr QR (phone se scan karo) ----")
    print("PNG: " + png)
    if nick:
        print("device nickname: %s" % nick)
    print("id: %s | pc_pub: %s..." % (phone_id, pc_pub()[:16]))
    print("Note: ye QR persistent hai — save karke kabhi bhi scan kar sakte ho.")
    return png


def ensure_persistent_qr(nickname: str = "") -> str:
    """Startup/auto-show ke liye: bina pairing invalidate kiye QR PNG lao."""
    try:
        return offer_qr(nickname=nickname)
    except Exception as e:
        raise TransportError(str(e)[:200])


def request_to(nickname: str, action: str, params: dict | None = None,
               timeout: float = TIMEOUT_S) -> dict:
    """Specific nickname device pe order. Wrapper over request(device=)."""
    return request(action, params, timeout=timeout, device=nickname)


if __name__ == "__main__":
    import sys as _sys
    if len(_sys.argv) > 1 and _sys.argv[1] == "ping":
        import time as _t
        for op in ("battery", "info"):
            ta = _t.perf_counter_ns()
            try:
                out = request(op, {}, timeout=40)
                tb = _t.perf_counter_ns()
                print(f"CMD {op}: {(tb - ta) / 1e6:.1f} ms -> {str(out)[:150]}")
            except Exception as e:
                tb = _t.perf_counter_ns()
                print(f"CMD {op}: {(tb - ta) / 1e6:.1f} ms -> FAIL {type(e).__name__}: {str(e)[:120]}")
    elif len(_sys.argv) > 1 and _sys.argv[1] == "wait-pair":
        print(wait_pair())
    elif len(_sys.argv) > 1 and _sys.argv[1] == "pubkey":
        print(pc_pub())
    elif len(_sys.argv) > 1 and _sys.argv[1] == "qr":
        nick = _sys.argv[2] if len(_sys.argv) > 2 else ""
        print(offer_qr(nickname=nick))
    elif len(_sys.argv) > 1 and _sys.argv[1] == "devices":
        print(list_paired_devices())
    else:
        print("use: py -m actions.nostr_link ping | wait-pair | pubkey | qr [nickname] | devices")
