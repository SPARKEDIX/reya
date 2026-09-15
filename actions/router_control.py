# actions/router_control.py
# REYA Router control — Sercomm AOT-4221SR (Airtel Xstream Fiber).
#
# Reverse-engineered from the router's own web UI (Backbone.js frontend):
#   login   → PUT /api/usersession/ {login, password, logout:false} → {sessionToken}
#   session → GET /api/usersession/sessions/<token> (holds dk when encrypted)
#   list    → GET /api/lans/1/hosts/ → [{MAC, hostName, ...}]
#   block   → POST /api/lans/1/macfilters/entries {MAC} (+ enable blacklist)
#   unblock → DELETE /api/lans/1/macfilters/entries/<id>
#   config  → GET/PUT /api/lans/1/macfilters/ {enableMACFilter, MACFilterMode}
#
# Notes:
# - Router https needs legacy TLS ciphers (SECLEVEL=0). LAN-only, safe.
# - Post-login bodies are SJCL-encrypted (AES-CCM + PBKDF2) with the dk
#   token — replicated here with the `cryptography` package.
# - SAFETY LOCK: apne PC / gateway ka MAC kabhi block nahi hoga.
# - Nicknames config/router_devices.json me auto-save hote hain (pehli baar
#   MAC/hostname se resolve, phir naam hi kaafi).

import base64
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import time
import uuid
from pathlib import Path

import requests
import urllib3
from requests.adapters import HTTPAdapter

urllib3.disable_warnings()


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CREDS_PATH = BASE_DIR / "config" / "router.json"
DEVICES_PATH = BASE_DIR / "config" / "router_devices.json"

DEFAULT_IP = "192.168.1.1"
TIMEOUT = 15


# ── TLS (router purane ciphers mangta hai) ──────────────────────────

class _LegacyTLSAdapter(HTTPAdapter):
    def init_poolmanager(self, *a, **kw):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("DEFAULT@SECLEVEL=0")
        except Exception:
            pass
        kw["ssl_context"] = ctx
        return super().init_poolmanager(*a, **kw)


# ── SJCL compat (AES-CCM + PBKDF2-HMAC-SHA256) ───────────────────────
# sjcl.encrypt(pw, text) envelope:
# {iv, v:1, iter, ks, ts, mode:"ccm", adata:"", cipher:"aes", salt, ct}
# ct = base64(ciphertext || tag), sab fields base64.

def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _b64d(s: str) -> bytes:
    s = (s or "").strip()
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s)


def sjcl_decrypt(password: str, envelope) -> str:
    if isinstance(envelope, str):
        envelope = json.loads(envelope)
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM
    pw = password.encode("utf-8")
    salt = _b64d(envelope["salt"])
    iv = _b64d(envelope["iv"])
    ct = _b64d(envelope["ct"])
    iters = int(envelope.get("iter", 1000))
    ks = int(envelope.get("ks", 128))
    ts = int(envelope.get("ts", 64))
    adata = envelope.get("adata", "").encode("utf-8")
    key = hashlib.pbkdf2_hmac("sha256", pw, salt, iters, dklen=ks // 8)
    aesccm = AESCCM(key, tag_length=ts // 8)
    pt = aesccm.decrypt(iv, ct, adata if adata else None)
    return pt.decode("utf-8")


def sjcl_encrypt(password: str, plaintext: str, iters: int = 10000) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM
    pw = password.encode("utf-8")
    salt = os.urandom(8)
    iv = os.urandom(12)  # 96-bit nonce (sjcl default)
    key = hashlib.pbkdf2_hmac("sha256", pw, salt, iters, dklen=16)
    aesccm = AESCCM(key, tag_length=8)  # ts=64
    ct = aesccm.encrypt(iv, plaintext.encode("utf-8"), b"")
    return json.dumps({
        "iv": _b64e(iv), "v": 1, "iter": iters, "ks": 128, "ts": 64,
        "mode": "ccm", "adata": "", "cipher": "aes",
        "salt": _b64e(salt), "ct": _b64e(ct),
    })


# ── stores ──────────────────────────────────────────────────────────

def _load_creds() -> dict:
    try:
        d = json.loads(CREDS_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _load_devmap() -> dict:
    try:
        d = json.loads(DEVICES_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_devmap(m: dict) -> None:
    DEVICES_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEVICES_PATH.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")


def _norm_mac(s: str) -> str:
    h = re.sub(r"[^0-9a-fA-F]", "", s or "")
    if len(h) != 12:
        return ""
    mac = ":".join(h[i:i + 2] for i in range(0, 12, 2)).upper()
    return mac


def _valid_unicast(mac: str) -> bool:
    try:
        first = int(mac.split(":")[0], 16)
        return (first & 1) == 0 and mac != "00:00:00:00:00:00" and mac != "FF:FF:FF:FF:FF:FF"
    except Exception:
        return False


def _own_macs() -> set:
    out = set()
    try:
        n = "%012X" % (uuid.getnode() & 0xFFFFFFFFFFFF)
        out.add(":".join(n[i:i + 2] for i in range(0, 12, 2)))
    except Exception:
        pass
    # arp table se apne interface MACs (best-effort)
    try:
        import subprocess
        r = subprocess.run(["getmac", "/fo", "csv", "/nh"], capture_output=True,
                           text=True, timeout=8)
        for ln in (r.stdout or "").splitlines():
            m = _norm_mac(ln.split(",")[0] if "," in ln else ln)
            if m:
                out.add(m)
    except Exception:
        pass
    return out


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


# ── session ─────────────────────────────────────────────────────────

class RouterSession:
    def __init__(self, ip: str = "", username: str = "", password: str = ""):
        creds = _load_creds()
        self.ip = (ip or creds.get("ip") or DEFAULT_IP).strip()
        self.username = (username or creds.get("username") or "admin").strip()
        self.password = (password if password else creds.get("password", "")) or ""
        self.base = f"https://{self.ip}"
        self.s = requests.Session()
        self.s.mount("https://", _LegacyTLSAdapter())
        self.s.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
        self.dk = ""
        self._logged_in = False

    def _req(self, method: str, path: str, **kw):
        url = self.base + path
        kw.setdefault("timeout", TIMEOUT)
        last = None
        for attempt in range(3):
            try:
                return self.s.request(method, url, verify=False, **kw)
            except requests.ConnectionError as e:
                last = e  # router throttling — thoda ruk ke retry
                time.sleep(2.5)
        raise last

    def _get_json(self, path: str):
        r = self._req("GET", path)
        try:
            data = r.json()
        except Exception:
            return None
        if isinstance(data, dict) and data.get("err") == 8:  # Please login!
            self._logged_in = False
            self.login()
            r = self._req("GET", path)
            data = r.json()
        return self._maybe_decrypt(data)

    def _maybe_decrypt(self, data):
        if self.dk and isinstance(data, dict) and "ct" in data and "iv" in data:
            try:
                return json.loads(sjcl_decrypt(self.dk, data))
            except Exception:
                pass
        return data

    def _post_json(self, path: str, payload: dict):
        body = json.dumps(payload)
        headers = {}
        if self.dk:
            body = sjcl_encrypt(self.dk, body)
            headers = {"Content-Type": "application/x-www-form-urlencoded"}
        else:
            headers = {"Content-Type": "application/json"}
        r = self._req("POST", path, data=body, headers=headers)
        try:
            data = r.json()
        except Exception:
            return None
        return self._maybe_decrypt(data)

    def _put_json(self, path: str, payload: dict):
        body = json.dumps(payload)
        headers = {}
        if self.dk:
            body = sjcl_encrypt(self.dk, body)
            headers = {"Content-Type": "application/x-www-form-urlencoded"}
        else:
            headers = {"Content-Type": "application/json"}
        r = self._req("PUT", path, data=body, headers=headers)
        if r.status_code in (401, 403):
            raise PermissionError(f"HTTP {r.status_code}: {r.text[:120]}")
        try:
            data = r.json()
        except Exception:
            return None
        return self._maybe_decrypt(data)

    def login(self) -> None:
        if not self.password:
            raise RuntimeError(
                "Router password set nahi hai, sir. REYA Settings me Router "
                "section me admin password dalo, phir dobara bolo.")
        try:
            data = self._put_json("/api/usersession/",
                                  {"login": self.username, "password": self.password,
                                   "logout": False})
        except PermissionError as e:
            msg = str(e)
            if "401" in msg:
                raise RuntimeError("Router ne login reject kiya, sir — username/password galat hai.")
            if "403" in msg:
                raise RuntimeError("Bahut galat attempts ho gaye, sir — router ne thodi der ke liye lock kiya. 1-2 min ruk ke bolo.")
            raise
        token = (data or {}).get("sessionToken", "") if isinstance(data, dict) else ""
        if not token:
            raise RuntimeError(f"Router login fail, sir ({str(data)[:100]}). Password check karo.")
        r = self._req("GET", f"/api/usersession/sessions/{token}",
                      timeout=TIMEOUT)
        try:
            sess = r.json()
        except Exception:
            sess = {}
        sess = self._maybe_decrypt(sess) if isinstance(sess, dict) else sess
        if isinstance(sess, dict):
            for k in ("dk", "deviceKey", "secret", "key", "encKey"):
                if sess.get(k):
                    self.dk = str(sess[k])
                    break
        self._logged_in = True

    def ensure(self) -> None:
        if not self._logged_in:
            self.login()

    # ── reads ──

    def list_hosts(self) -> list:
        self.ensure()
        data = self._get_json("/api/lans/1/hosts/")
        return data if isinstance(data, list) else []

    def get_filter_config(self) -> dict:
        self.ensure()
        data = self._get_json("/api/lans/1/macfilters/")
        return data if isinstance(data, dict) else {}

    def list_entries(self) -> list:
        self.ensure()
        data = self._get_json("/api/lans/1/macfilters/entries")
        return data if isinstance(data, list) else []

    # ── writes ──

    def set_filter(self, enable: bool, mode: str = "blacklist") -> dict:
        self.ensure()
        return self._put_json("/api/lans/1/macfilters/",
                              {"enableMACFilter": bool(enable), "MACFilterMode": mode}) or {}

    def add_entry(self, mac: str) -> dict:
        self.ensure()
        return self._post_json("/api/lans/1/macfilters/entries", {"MAC": mac}) or {}

    def del_entry(self, entry_id) -> bool:
        self.ensure()
        try:
            r = self._req("DELETE", f"/api/lans/1/macfilters/entries/{entry_id}")
            return r.status_code in (200, 201, 204)
        except Exception:
            return False

    def logout(self) -> None:
        try:
            self._put_json("/api/usersession/", {"logout": True})
        except Exception:
            pass
        self._logged_in = False


# ── device resolution (nickname → MAC) ──────────────────────────────

def _resolve_mac(sess: RouterSession, ident: str, hosts: list) -> tuple[str, str]:
    """Returns (mac, display) or (None, error). Learns nicknames."""
    q = (ident or "").strip()
    if not q:
        return None, "Kiska net band/on karna hai, sir? Naam, MAC ya IP bolo."
    devmap = _load_devmap()

    mac = _norm_mac(q)
    if mac:
        if not _valid_unicast(mac):
            return None, f"'{q}' sahi MAC nahi lag raha, sir."
        return mac, mac

    key = _norm(q)
    if key in {_norm(k) for k in devmap}:
        for nick, ent in devmap.items():
            if _norm(nick) == key and _norm_mac(ent.get("mac", "")):
                return _norm_mac(ent["mac"]), nick

    # live hosts: hostname / IP match
    for h in hosts:
        hn = _norm(h.get("hostName", ""))
        ip = (h.get("IPAddress", "") or h.get("ip", "") or "").strip()
        if hn and (hn == key or key in hn or hn in key):
            m = _norm_mac(h.get("MAC", ""))
            if m:
                _learn(devmap, h.get("hostName") or m, m, ip)
                return m, h.get("hostName") or m
        if ip and (q == ip or key == _norm(ip)):
            m = _norm_mac(h.get("MAC", ""))
            if m:
                _learn(devmap, h.get("hostName") or m, m, ip)
                return m, h.get("hostName") or m

    names = ", ".join(sorted({(h.get("hostName") or h.get("MAC", "")) for h in hosts if h.get("MAC")})) or "koi device nahi dikha"
    return None, (f"'{ident}' ko pehchan nahi paya, sir. Jude devices: {names}. "
                  "Pehli baar MAC bolo (phone WiFi settings me milta hai), phir naam yaad rahega.")


def _learn(devmap: dict, nick: str, mac: str, ip: str = "") -> None:
    try:
        devmap[nick] = {"mac": mac, "ip": ip or devmap.get(nick, {}).get("ip", "")}
        _save_devmap(devmap)
    except Exception:
        pass


def _host_label(h: dict) -> str:
    name = h.get("hostName") or "unknown"
    mac = _norm_mac(h.get("MAC", "")) or "?"
    ip = h.get("IPAddress", "") or h.get("ip", "") or "?"
    return f"{name} ({ip}, {mac})"


# ── main entry ──────────────────────────────────────────────────────

def router_control(parameters: dict = None, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = (params.get("action", "") or "list").lower().strip().replace(" ", "_")
    target = (params.get("device", "") or params.get("target", "") or "").strip()

    def _log(msg: str):
        print(f"[ROUTER] {msg[:100]}")
        if player:
            try:
                player.write_log(f"[router] {msg[:70]}")
            except Exception:
                pass

    try:
        sess = RouterSession(ip=params.get("ip", ""),
                             username=params.get("username", ""),
                             password=params.get("password", ""))
        if action == "list":
            hosts = sess.list_hosts()
            entries = sess.list_entries()
            blocked = {_norm_mac(e.get("MAC", "")) for e in entries if _norm_mac(e.get("MAC", ""))}
            cfg = sess.get_filter_config()
            sess.logout()
            if not hosts:
                return "Router pe koi device nahi dikha, sir."
            lines = []
            for h in hosts:
                m = _norm_mac(h.get("MAC", ""))
                mark = " [BLOCKED]" if m and m in blocked else ""
                lines.append(f"• {_host_label(h)}{mark}")
            mode = cfg.get("MACFilterMode", "?") if isinstance(cfg, dict) else "?"
            on = cfg.get("enableMACFilter", "?") if isinstance(cfg, dict) else "?"
            head = f"{len(hosts)} device(s) jude hain (filter: {on}, mode: {mode}):"
            res = head + "\n" + "\n".join(lines)
            _log(f"list: {len(hosts)} hosts")
            return res

        if action in ("block", "unblock"):
            hosts = sess.list_hosts()
            mac, disp = _resolve_mac(sess, target, hosts)
            if not mac:
                sess.logout()
                return disp
            # SAFETY LOCK — apna PC / gateway kabhi nahi
            if mac in _own_macs() or mac == _norm_mac("192.168.1.1"):
                sess.logout()
                return (f"'{disp}' yehi PC ya router khud hai, sir — isko block "
                        "nahi kar sakta (warna REYA hi disconnect ho jayegi).")
            entries = sess.list_entries()
            entry_id = None
            for e in entries:
                if _norm_mac(e.get("MAC", "")) == mac:
                    entry_id = e.get("id", e.get("ID", e.get("index")))
                    break
            if action == "block":
                if entry_id is not None:
                    sess.logout()
                    return f"'{disp}' pehle se blocked hai, sir."
                cfg = sess.get_filter_config()
                mode = str(cfg.get("MACFilterMode", "blacklist") or "blacklist").lower()
                enabled = cfg.get("enableMACFilter", False)
                if mode != "blacklist":
                    sess.logout()
                    return ("Router MAC filter whitelist mode me hai, sir — blacklist "
                            "pe switch kiye bina block nahi karunga (warna sab cut jayenge). "
                            "Router page se mode badal ke bolo.")
                if not enabled:
                    sess.set_filter(True, "blacklist")
                sess.add_entry(mac)
                devmap = _load_devmap()
                _learn(devmap, disp, mac, "")
                sess.logout()
                res = (f"'{disp}' ka net band kar diya, sir. (10-40 sec me lagu hoga — "
                       "router dheere apply karta hai.)")
                _log(f"block {disp} {mac}")
                return res
            else:
                if entry_id is None:
                    sess.logout()
                    return f"'{disp}' blocked list me hai hi nahi, sir — uska net pehle se on hai."
                ok = sess.del_entry(entry_id)
                sess.logout()
                res = (f"'{disp}' ka net on kar diya, sir." if ok
                       else f"'{disp}' ko unblock nahi kar paya, sir — router page check karo.")
                _log(f"unblock {disp} {mac} ok={ok}")
                return res

        if action == "status":
            cfg = sess.get_filter_config()
            entries = sess.list_entries()
            sess.logout()
            return (f"MAC filter: {cfg.get('enableMACFilter', '?')}, "
                    f"mode: {cfg.get('MACFilterMode', '?')}, "
                    f"blocked: {len(entries)} device(s), sir.")

        return "Action samajh nahi aaya, sir. list | block | unblock | status bolo."
    except RuntimeError as e:
        return str(e)
    except Exception as e:
        return f"Router se baat nahi ho payi, sir ({str(e)[:120]}). PC router wale WiFi/LAN pe hai?"
