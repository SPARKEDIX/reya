"""Nostr lane tests — fake relay (localhost WSS-nahi-WS), zero cloud."""

import hashlib
import json
import threading
import time

import pytest

from actions import nostr_link as nx
from actions.link_errors import AppError, TransportError

SECRET = "unit-test-secret-0123456789abcdef"


def _matches(ev: dict, f: dict) -> bool:
    if "kinds" in f and ev.get("kind") not in f["kinds"]:
        return False
    if "authors" in f and ev.get("pubkey") not in f["authors"]:
        return False
    if "#p" in f:
        pts = {t[1] for t in ev.get("tags", []) if len(t) > 1 and t[0] == "p"}
        if not (pts & set(f["#p"])):
            return False
    if "since" in f and int(ev.get("created_at", 0)) < int(f["since"]):
        return False
    return True


class _FakeRelay:
    """Minimal NIP-01 relay (plain WS, localhost test ke liye).

    Asli relay jaisa GLOBAL fan-out: kisi bhi connection ka EVENT sab
    matching subs (har connection ke) ko jata hai.
    """

    def __init__(self):
        from websockets.sync.server import serve
        self._serve = serve
        self.events: list = []
        self.subs: dict = {}
        self.lock = threading.Lock()
        self.srv = None
        self.url = ""

    def start(self):
        me = self

        def _h(ws):
            my_sids: list = []
            try:
                for raw in ws:
                    try:
                        m = json.loads(raw)
                    except Exception:
                        continue
                    if not isinstance(m, list) or not m:
                        continue
                    if m[0] == "EVENT" and len(m) > 1 and isinstance(m[1], dict):
                        ev = m[1]
                        with me.lock:
                            me.events.append(ev)
                            targets = [(s, w, list(fl)) for s, (w, fl) in me.subs.items()]
                        try:
                            ws.send(json.dumps(["OK", ev.get("id", ""), True, ""]))
                        except Exception:
                            pass
                        for sid, w, flts in targets:
                            if any(_matches(ev, f) for f in flts):
                                try:
                                    w.send(json.dumps(["EVENT", sid, ev]))
                                except Exception:
                                    pass
                    elif m[0] == "REQ" and len(m) > 2:
                        sid = m[1]
                        flts = [x for x in m[2:] if isinstance(x, dict)]
                        with me.lock:
                            me.subs[sid] = (ws, flts)
                            old = [e for e in me.events
                                   if any(_matches(e, f) for f in flts)]
                        my_sids.append(sid)
                        for e in old[-50:]:
                            try:
                                ws.send(json.dumps(["EVENT", sid, e]))
                            except Exception:
                                pass
                        try:
                            ws.send(json.dumps(["EOSE", sid]))
                        except Exception:
                            pass
                    elif m[0] == "CLOSE" and len(m) > 1:
                        with me.lock:
                            me.subs.pop(m[1], None)
            except Exception:
                pass
            finally:
                with me.lock:
                    for s in my_sids:
                        me.subs.pop(s, None)

        self.srv = self._serve(_h, "127.0.0.1", 0)
        self.url = f"ws://127.0.0.1:{self.srv.socket.getsockname()[1]}"
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()
        return self.url

    def stop(self):
        try:
            self.srv.shutdown()
        except Exception:
            pass


@pytest.fixture()
def relay(tmp_path, monkeypatch):
    r = _FakeRelay()
    url = r.start()
    comp = tmp_path / "companion.json"
    term = tmp_path / "termux.json"
    from coincurve import PrivateKey
    comp.write_text(json.dumps({"phone_id": "phone-nx-t1"}), encoding="utf-8")
    term.write_text(json.dumps({"secret": SECRET}), encoding="utf-8")
    monkeypatch.setattr(nx, "COMPANION_CFG", comp)
    monkeypatch.setattr(nx, "TERMUX_CFG", term)
    nx.reset()
    yield {"relay": r, "url": url, "priv": PrivateKey()}
    nx.reset()
    r.stop()


def _fake_phone(relay_url, pc_pub, ph_priv, stop, fail=False):
    """Fake phone: hello + CMD poll -> execute -> CMD-signed jawab."""
    import websocket as wsc
    from actions.nostr_link import _fernet as _mkf
    f = _mkf(SECRET)
    ph_pub = ph_priv.public_key.format(compressed=True)[1:].hex()
    ws = wsc.create_connection(relay_url, timeout=10)
    hello = {"id": "h" * 64, "pubkey": ph_pub, "created_at": int(time.time()),
             "kind": 1, "tags": [["p", pc_pub]],
             "content": json.dumps({"hello": "phone-nx-t1"}), "sig": "00" * 64}
    ws.send(json.dumps(["EVENT", hello]))
    sub = "ph-sub"
    ws.send(json.dumps(["REQ", sub, {"kinds": [1], "authors": [pc_pub],
                                     "#p": [ph_pub]}]))
    ws.settimeout(5)
    while not stop[0]:
        try:
            raw = ws.recv()
        except Exception:
            continue
        try:
            m = json.loads(raw)
        except Exception:
            continue
        if not isinstance(m, list) or len(m) < 3 or m[0] != "EVENT":
            continue
        ev = m[2]
        try:
            cmd = json.loads(f.decrypt(str(ev.get("content", "")).encode()).decode())
        except Exception:
            continue
        rid = str(cmd.get("id", "") or "")
        if fail or cmd.get("action") == "fail":
            res = {"ok": False, "id": rid, "error": "fake app error"}
        else:
            res = {"ok": True, "id": rid, "echo": cmd.get("params", {}).get("ping", "")}
        out = {"pubkey": ph_pub, "created_at": int(time.time()), "kind": 1,
               "tags": [["p", pc_pub]],
               "content": f.encrypt(json.dumps(res).encode()).decode(),
               "sig": "00" * 64}
        try:
            ws.send(json.dumps(["EVENT", out]))
        except Exception:
            pass
    try:
        ws.close()
    except Exception:
        pass


def test_event_id_canonical(relay):
    priv, pub = nx._ensure_keys()
    ev = nx._sign(priv, pub, "hi", [["p", "ab" * 32]], created_at=1700000000)
    raw = json.dumps([0, pub, 1700000000, 1, [["p", "ab" * 32]], "hi"],
                     separators=(",", ":"), ensure_ascii=False).encode()
    assert ev["id"] == hashlib.sha256(raw).hexdigest()
    assert len(ev["sig"]) == 128


def test_request_roundtrip(relay):
    priv, pub = nx._ensure_keys()
    ph = relay["priv"]
    ph_pub = ph.public_key.format(compressed=True)[1:].hex()
    d = dict(json.loads(relay_url_companion(relay)))
    d["nostr_ph_pub"] = ph_pub
    (nx.COMPANION_CFG).write_text(json.dumps(d), encoding="utf-8")
    stop = [False]
    t = threading.Thread(target=_fake_phone,
                         args=(relay["url"], pub, ph, stop), daemon=True)
    t.start()
    try:
        out = nx.request("echo", {"ping": "p1"}, timeout=20,
                         relays=[relay["url"]])
        assert out["ok"] is True and out["echo"] == "p1"
    finally:
        stop[0] = True


def relay_url_companion(relay):
    return (nx.COMPANION_CFG).read_text(encoding="utf-8")


def test_app_error(relay):
    priv, pub = nx._ensure_keys()
    ph = relay["priv"]
    ph_pub = ph.public_key.format(compressed=True)[1:].hex()
    d = dict(json.loads(relay_url_companion(relay)))
    d["nostr_ph_pub"] = ph_pub
    (nx.COMPANION_CFG).write_text(json.dumps(d), encoding="utf-8")
    stop = [False]
    t = threading.Thread(target=_fake_phone,
                         args=(relay["url"], pub, ph, stop, True), daemon=True)
    t.start()
    try:
        with pytest.raises(AppError):
            nx.request("echo", {"ping": "x"}, timeout=20, relays=[relay["url"]])
    finally:
        stop[0] = True


def test_timeout_is_transport(relay):
    nx._ensure_keys()
    d = dict(json.loads(relay_url_companion(relay)))
    d["nostr_ph_pub"] = "cd" * 32
    (nx.COMPANION_CFG).write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(TransportError):
        nx.request("echo", {"ping": "x"}, timeout=4, relays=[relay["url"]])


def test_hello_pairing(relay):
    priv, pub = nx._ensure_keys()
    ph = relay["priv"]
    stop = [False]
    t = threading.Thread(target=_fake_phone,
                         args=(relay["url"], pub, ph, stop), daemon=True)
    t.start()
    try:
        got = nx.wait_pair(timeout=25, relays=[relay["url"]])
        assert len(got.get("ph_pub", "")) == 64
        assert got["phone_id"] == "phone-nx-t1"
        # config me lock hua?
        d = json.loads(relay_url_companion(relay))
        assert d.get("nostr_ph_pub") == got["ph_pub"]
    finally:
        stop[0] = True


def test_multirelay_one_dead(relay):
    priv, pub = nx._ensure_keys()
    ph = relay["priv"]
    ph_pub = ph.public_key.format(compressed=True)[1:].hex()
    d = dict(json.loads(relay_url_companion(relay)))
    d["nostr_ph_pub"] = ph_pub
    (nx.COMPANION_CFG).write_text(json.dumps(d), encoding="utf-8")
    stop = [False]
    t = threading.Thread(target=_fake_phone,
                         args=(relay["url"], pub, ph, stop), daemon=True)
    t.start()
    try:
        out = nx.request("echo", {"ping": "hedge"}, timeout=20,
                         relays=["ws://127.0.0.1:9", relay["url"]])
        assert out["echo"] == "hedge"
    finally:
        stop[0] = True
