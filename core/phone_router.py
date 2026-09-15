# core/phone_router.py
# Smart router — phone ka kaam PEHLE Termux (kahin se bhi, zero pairing),
# na ho to CHUPCHAAP ADB (ghar WiFi). User ko farak nahi padta, kaam hota hai.
#
# Rule: default phone + mapped action + termux paired + termux success
#       → Termux. Kuch bhi gadbad → (False, "") → caller ADB chalaye.

import json
import re

# Termux ke paas in apps ka package-pata (companion open_app ke liye).
# Naam nahi mila to ADB-index, uske baad app_list sync (v1.2) dekhega.
APP_MAP = {
    "youtube": "com.google.android.youtube",
    "yt": "com.google.android.youtube",
    "whatsapp": "com.whatsapp",
    "wa": "com.whatsapp",
    "instagram": "com.instagram.android",
    "insta": "com.instagram.android",
    "facebook": "com.facebook.katana",
    "fb": "com.facebook.katana",
    "messenger": "com.facebook.orca",
    "snapchat": "com.snapchat.android",
    "snap": "com.snapchat.android",
    "telegram": "org.telegram.messenger",
    "tg": "org.telegram.messenger",
    "signal": "org.thoughtcrime.securesms",
    "twitter": "com.twitter.android",
    "x": "com.twitter.android",
    "threads": "com.instagram.barcelona",
    "reddit": "com.reddit.frontpage",
    "linkedin": "com.linkedin.android",
    "discord": "com.discord",
    "chrome": "com.android.chrome",
    "gmail": "com.google.android.gm",
    "mail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "gmaps": "com.google.android.apps.maps",
    "camera": "com.android.camera2",
    "settings": "com.android.settings",
    "setting": "com.android.settings",
    "phone": "com.android.dialer",
    "dialer": "com.android.dialer",
    "messages": "com.google.android.apps.messaging",
    "sms": "com.google.android.apps.messaging",
    "spotify": "com.spotify.music",
    "jiosaavn": "com.jio.media.jiobeats",
    "saavn": "com.jio.media.jiobeats",
    "netflix": "com.netflix.mediaclient",
    "prime": "com.amazon.avod.thirdpartyclient",
    "primevideo": "com.amazon.avod.thirdpartyclient",
    "hotstar": "in.startv.hotstar",
    "disney": "in.startv.hotstar",
    "sonyliv": "com.sonyliv",
    "sony": "com.sonyliv",
    "zee5": "com.graymatrix.did",
    "zee": "com.graymatrix.did",
    "jiocinema": "com.jio.media.ondemand",
    "jio cinema": "com.jio.media.ondemand",
    "mxplayer": "com.mxtech.videoplayer.ad",
    "mx": "com.mxtech.videoplayer.ad",
    "vlc": "org.videolan.vlc",
    "photos": "com.google.android.apps.photos",
    "gallery": "com.google.android.apps.photos",
    "clock": "com.google.android.deskclock",
    "calendar": "com.google.android.calendar",
    "drive": "com.google.android.apps.docs",
    "docs": "com.google.android.apps.docs",
    "sheets": "com.google.android.apps.docs.editors.sheets",
    "slides": "com.google.android.apps.docs.editors.slides",
    "keep": "com.google.android.keep",
    "notes": "com.google.android.keep",
    "translate": "com.google.android.apps.translate",
    "lens": "com.google.ar.lens",
    "calculator": "com.google.android.calculator",
    "calc": "com.google.android.calculator",
    "meet": "com.google.android.apps.tachyon",
    "zoom": "us.zoom.videomeetings",
    "play store": "com.android.vending",
    "playstore": "com.android.vending",
    "paytm": "net.one97.paytm",
    "phonepe": "com.phonepe.app",
    "gpay": "com.google.android.apps.nbu.paisa.user",
    "googlepay": "com.google.android.apps.nbu.paisa.user",
    "bhim": "in.org.npci.upiapp",
    "upi": "in.org.npci.upiapp",
    "cred": "com.dreamplug.androidapp",
    "yono": "com.sbi.lotusintouch",
    "sbi": "com.sbi.lotusintouch",
    "hdfc": "com.snapwork.hdfc",
    "payzapp": "com.enstage.wibmo.hdfc",
    "icici": "com.csam.icici.bank.imobile",
    "imobile": "com.csam.icici.bank.imobile",
    "airtel": "com.myairtelapp",
    "myjio": "com.jio.myjio",
    "jio": "com.jio.myjio",
    "swiggy": "com.swiggy.android",
    "instamart": "com.swiggy.android",
    "zomato": "com.application.zomato",
    "blinkit": "com.grofers.customerapp",
    "zepto": "com.zeptoconsumerapp",
    "bigbasket": "com.bigbasket.mobileapp",
    "flipkart": "com.flipkart.android",
    "amazon": "in.amazon.mShop.android.shopping",
    "myntra": "com.myntra.android",
    "meesho": "com.meesho.supply",
    "ajio": "com.ril.ajio",
    "nykaa": "com.fsn.nykaa",
    "ola": "com.olacabs.customer",
    "uber": "com.ubercab",
    "rapido": "com.rapido.passenger",
    "redbus": "in.redbus.android",
    "makemytrip": "com.makemytrip",
    "mmt": "com.makemytrip",
    "goibibo": "com.goibibo",
    "irctc": "cris.org.in.prs.ima",
    "train": "cris.org.in.prs.ima",
    "bookmyshow": "com.bt.bms",
    "bms": "com.bt.bms",
    "truecaller": "com.truecaller",
    "kite": "com.zerodha.kite3",
    "zerodha": "com.zerodha.kite3",
    "groww": "com.nextbillion.groww",
    "upstox": "in.upstox.app",
    "samsung health": "com.sec.android.app.shealth",
    "health": "com.sec.android.app.shealth",
}

_TV_HINTS = ("tv", "television", "smart tv", "android tv", "mi tv",
             "fire tv", "chromecast", "bravia")


def _is_other_device(device: str) -> bool:
    """TV/dusra named device ho to router door rahe — seedha ADB."""
    d = (device or "").strip().lower()
    if not d:
        return False
    return any(h in d for h in _TV_HINTS)


def _app_index() -> dict:
    """Synced phone app index {label_lower: package} — app_list_sync banata hai."""
    try:
        import json
        from pathlib import Path
        p = (Path(__file__).resolve().parent.parent
             / "config" / "app_index.json")
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return {str(k).lower(): str(v) for k, v in d.items()}
    except Exception:
        pass
    return {}


def _app_aliases() -> dict:
    """User ke sikaye naam {spoken_lower: package} — config/app_alias.json."""
    try:
        import json
        from pathlib import Path
        p = (Path(__file__).resolve().parent.parent
             / "config" / "app_alias.json")
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return {str(k).lower(): str(v) for k, v in d.items()}
    except Exception:
        pass
    return {}


def _resolve_app(app: str) -> str:
    """alias → map → index exact → index fuzzy. '' = nahi mili."""
    a = (app or "").lower()
    if not a:
        return ""
    for src in (_app_aliases(), APP_MAP, _app_index()):
        if a in src:
            return src[a]
    # Fuzzy substring — 1-2 akshar wale naam bahar (warna "x" har cheez me milega)
    if len(a) >= 3:
        idx = _app_index()
        hits = [(k, v) for k, v in idx.items()
                if len(k) >= 3 and (a in k or k in a)]
        if hits:
            return sorted(hits, key=lambda kv: len(kv[0]))[0][1]
    # Space-insensitive exact ("my jio" == "myjio")
    a_ns = a.replace(" ", "")
    if len(a_ns) >= 3:
        for src in (_app_aliases(), APP_MAP, _app_index()):
            for k, v in src.items():
                if k.replace(" ", "") == a_ns:
                    return v
    return ""


def _suggest_text(app: str) -> str:
    """Dead-end nahi — closest-3 + alias sikhao offer."""
    import difflib
    names = list(_app_aliases()) + list(APP_MAP) + list(_app_index())
    close = difflib.get_close_matches((app or "").lower(), names, n=3, cutoff=0.55)
    base = "Ye app pehchani nahi: '%s'." % (app or "?")
    if close:
        base += " Kya matlab tha: %s?" % ", ".join(close)
    return base + " Sahi wali bolo — 'X matlab Y' kahoge to hamesha yaad rakhunga."


def _sync_index_now() -> int:
    """Fresh app_list kheench ke save. Returns count (0 = fail)."""
    try:
        # Native ON ho to seedha app se (Termux-free)
        try:
            from actions import companion_link as _cl
            if _cl.native_enabled():
                import re as _re2
                from pathlib import Path as _P
                r = _cl.request("app_list", {}, timeout=120)
                text = str(r.get("result", "") or "")
                idx = {}
                for line in text.splitlines():
                    if "|" not in line:
                        continue
                    label, pkg = line.split("|", 1)
                    label, pkg = label.strip(), pkg.strip()
                    if label and pkg:
                        idx[label.lower()] = pkg
                if idx:
                    (_P(__file__).resolve().parent.parent
                     / "config" / "app_index.json").write_text(
                        json.dumps(idx, indent=1, ensure_ascii=False),
                        encoding="utf-8")
                    return len(idx)
                return 0
        except Exception:
            pass
        from actions import termux_control as tc
        import re as _re
        out = tc.termux_control({"action": "app_list_sync"})
        m = _re.search(r"(\d+) apps", out or "")
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def _own_names() -> set:
    """Saved DEFAULT phone ke naam/address — UI nickname bhar de to bhi apna mano.
    (TV/default dusre devices isme nahi aate — sirf default entry.)"""
    try:
        import json
        from pathlib import Path
        store = json.loads((Path(__file__).resolve().parent.parent
                            / "config" / "adb_devices.json").read_text(encoding="utf-8"))
        devs = store.get("devices", []) if isinstance(store, dict) else []
        defkey = str((store.get("default", "") if isinstance(store, dict) else "")
                     or "").strip().lower()
        out: set = set()
        for dev in devs:
            if not isinstance(dev, dict):
                continue
            nick = str(dev.get("nickname", "") or "").strip().lower()
            if defkey and nick == defkey:
                for k in ("nickname", "address", "auto_name"):
                    v = str(dev.get(k, "") or "").strip().lower()
                    if v:
                        out.add(v)
                out.add(defkey)
                break
        return out
    except Exception:
        return set()


def _clean_app_name(raw: str) -> str:
    q = re.sub(r"\s+", " ", (raw or "").strip().lower())
    for w in ("khol", "kholo", "kholna", "open", "launch", "start", "app",
              "ko", "karo", "kr", "kar", "kro", "karke",
              "de", "do", "dikha", "dikhao", "bata", "batao",
              "chal", "chalao", "sun", "suno", "sunao",
              "laga", "lagao", "baja", "bajao",
              "dhoond", "dhoondo", "nikal", "nikalo", "bhej", "bhejo",
              "please", "yaar", "bhai", "mere", "mera", "mujhe",
              "ka", "ki", "ke", "se", "pe", "par", "mein", "me"):
        q = re.sub(r"\b" + w + r"\b", " ", q)
    return re.sub(r"\s+", " ", q).strip()


# termux-media-player me sirf play/pause hai — next/prev/stop companion app se
_MEDIA_KEYS = {
    "play": "play", "pause": "pause", "stop": "pause",
    "next": "next", "prev": "prev", "previous": "prev",
}


# Ye actions default phone pe SIRF Companion/Termux system se honge —
# ADB ko haath nahi lagana (user order). Fail ho to reason wapas taaki
# caller ADB-fallback ke bajaye sach bole.
_TIER1_NO_ADB = ("open_app", "close_app", "lock", "unlock")


def _fail_text(job: str, e: Exception | None) -> str:
    d = str(e or "").strip()[:150]
    base = "%s nahi hua, sir" % job
    if d:
        base += ": %s" % d
    return base + " (Phone ke liye ADB band hai — sirf Companion system.)"


def try_termux_first(action: str, params: dict) -> tuple[bool, str]:
    """Returns (handled, result). handled=False → caller ADB chalaye."""
    act = (action or "").strip().lower()
    device = str((params or {}).get("device", "") or "")
    if _is_other_device(device):
        return False, ""
    if device.strip() and device.strip().lower() not in _own_names():
        # Naam wala koi AUR device manga — galat phone pe mat karo, ADB dekhega
        return False, ""

    try:
        from actions.termux_control import _request, get_termux_config
    except Exception:
        return False, ""

    # Transport: native ON (companion_link, Termux-free) else Termux bridge.
    _native = False
    try:
        from actions import companion_link as _cl
        _native = _cl.native_enabled()
    except Exception:
        _native = False

    try:
        cfg = get_termux_config()
        if not cfg.get("phone_id") or not cfg.get("secret"):
            if act in _TIER1_NO_ADB:
                return False, ("Phone Termux se juda nahi hai, sir — pehle "
                               "'termux pair' bolo. (Phone ke liye ADB band hai.)")
            return False, ""
    except Exception:
        return False, ""

    def _ask(a: str, prm: dict | None = None, timeout: int = 45):
        if _native:
            return _cl.request(a, prm or {}, timeout)
        return _request(a, prm or {}, timeout)

    try:
        # ── app kholo (PC map fast-path, na mile to on-device resolve v1.4+) ──
        if act == "open_app":
            app = _clean_app_name(str(params.get("app", "") or params.get("package", "") or ""))
            pkg = _resolve_app(app)
            if not pkg and app:
                # Shayad nayi app — fresh list kheench ke ek retry
                if _sync_index_now() > 0:
                    pkg = _resolve_app(app)
            if pkg:
                try:
                    r = _ask("app_open", {"package": pkg, "app": app}, timeout=120)
                    return True, str(r.get("result", "khul gaya"))
                except Exception:
                    pass
            elif app:
                # Mapping miss — purana suggest-dead-end nahi, phone khud
                # PackageManager se resolve karega (Companion v1.4+, ADB-style).
                try:
                    r = _ask("app_open", {"app": app}, timeout=120)
                    return True, str(r.get("result", "khul gaya"))
                except Exception as e:
                    # Phone ne suggestion di ("kya matlab tha: ...") to wahi bolo
                    msg = str(e)[:200]
                    if "nahi mili" in msg or "matlab tha" in msg:
                        return False, msg
                    pass
            if not app and not pkg:
                return False, _suggest_text(app)
            url = str(params.get("url", "") or "").strip()
            if url:
                try:
                    r = _ask("open", {"url": url})
                    return True, str(r.get("result", "khul gaya"))
                except Exception as e:
                    return False, _fail_text("app kholna", e)
            # Dono raste fail — mapping miss thi to suggest, warna sach
            if not pkg and app:
                return False, _suggest_text(app)
            return False, _fail_text("app kholna", None)

        # ── link kholo ──
        if act == "open_url":
            url = str(params.get("url", "") or "").strip()
            if not url:
                return False, ""
            r = _ask("open", {"url": url})
            return True, str(r.get("result", "khul gaya"))

        # ── media keys (gaana play/pause/next) ──
        if act == "key":
            key = str(params.get("key", "") or "").lower().strip()
            op = _MEDIA_KEYS.get(key, "")
            if not op:
                return False, ""
            r = _ask("media", {"op": op})
            return True, str(r.get("result", "ho gaya"))

        # ── torch / vibrate ──
        if act == "torch":
            st = str(params.get("state", "on") or "on").lower()
            r = _ask("torch", {"state": "on" if st == "on" else "off"})
            return True, str(r.get("result", "ho gaya"))
        if act in ("vibrate",):
            r = _ask("vibrate", {})
            return True, str(r.get("result", "ho gaya"))

        # ── app band / lock / unlock (companion, bina ADB; na ho to ADB) ──
        if act == "close_app":
            try:
                r = _ask("app_close", {}, timeout=80)
                return True, str(r.get("result", "band ho gaya"))
            except Exception as e:
                return False, _fail_text("app band karna", e)
        if act in ("lock", "unlock"):
            try:
                r = _ask(act, {})
                return True, str(r.get("result", "ho gaya"))
            except Exception as e:
                return False, _fail_text(
                    "phone lock karna" if act == "lock" else "phone unlock karna", e)

        # ── volume / brightness ──
        if act == "volume":
            r = _ask("volume", {"level": str(params.get("steps", params.get("level", "8")))})
            return True, str(r.get("result", "ho gaya"))

        # ── sms bhejo ──
        if act == "sms":
            num = "".join(ch for ch in str(params.get("number", "")) if ch.isdigit())
            txt = str(params.get("text", "") or "").strip()
            if len(num) < 10 or not txt:
                return False, ""
            r = _ask("sms_send", {"number": num, "text": txt})
            return True, str(r.get("result", "bhej diya"))

        # ── phone ki jaankari ──
        if act == "info":
            r = _ask("info", {})
            return True, str(r.get("result", "?"))
    except Exception as e:
        print(f"[router] termux miss ({act}), ADB fallback: {str(e)[:80]}")
        return False, ""
    return False, ""
