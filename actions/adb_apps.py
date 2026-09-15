# actions/adb_apps.py
# Per-device app index: scan once, open by spoken name forever.
#
# Flow: connect → background me full index (pm list + display labels) cache.
# open/close: spoken name → alias → cached labels → package segments.
# Code me kabhi app add nahi karna padta; naya app install ho to rescan.
#
# Cache: config/adb_apps/<device_key>.json
#   {"updated": iso, "packages": [...], "labels": {pkg: "Display Name"}}

import json
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

CACHE_TTL_DAYS = 7

# Cache schema: bump when matching logic changes so old wrong
# indexes (e.g. -3-only lists) force a fresh foreground rescan.
CACHE_VERSION = 2

# Exact spoken name → canonical package, used only if installed.
# Fixes main-app vs spin-off confusion (YouTube vs YT Studio,
# Instagram vs Edits) even with zero cached labels.
_CANONICAL = {
    "youtube": "com.google.android.youtube",
    "yt": "com.google.android.youtube",
    "youtubemusic": "com.google.android.apps.youtube.music",
    "ytmusic": "com.google.android.apps.youtube.music",
    "youtubestudio": "com.google.android.apps.youtube.creator",
    "ytstudio": "com.google.android.apps.youtube.creator",
    "instagram": "com.instagram.android",
    "insta": "com.instagram.android",
    "whatsapp": "com.whatsapp",
    "facebook": "com.facebook.katana",
    "messenger": "com.facebook.orca",
    "telegram": "org.telegram.messenger",
    "snapchat": "com.snapchat.android",
    "spotify": "com.spotify.music",
    "netflix": "com.netflix.mediaclient",
    "chrome": "com.android.chrome",
    "gmail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "photos": "com.google.android.apps.photos",
    "drive": "com.google.android.apps.docs",
}


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def _cache_dir() -> Path:
    d = get_base_dir() / "config" / "adb_apps"
    d.mkdir(parents=True, exist_ok=True)
    return d


def device_key(nickname: str = "", address: str = "") -> str:
    base = (nickname or address or "default").strip()
    return re.sub(r"[^\w]+", "_", base).strip("_").lower() or "device"


def _norm(s: str) -> str:
    return re.sub(r"[\s._\-]+", "", (s or "").lower())


# ── pure parsers (offline-testable) ──────────────────────────────

def parse_pm_list(out: str) -> list[str]:
    pkgs = []
    for line in (out or "").splitlines():
        line = line.strip()
        if line.startswith("package:"):
            p = line[len("package:"):].strip()
            if p:
                pkgs.append(p)
    return pkgs


def parse_dumpsys_labels(dump: str) -> dict[str, str]:
    """Extracts {package: display label} from `dumpsys package` output."""
    labels: dict[str, str] = {}
    # Split into per-package blocks: "Package [com.foo] (...):"
    blocks = re.split(r"(?m)^Package \[([^\]]+)\]", dump or "")
    # blocks[0] = header junk, then pairs (pkg, body)
    for i in range(1, len(blocks) - 1, 2):
        pkg, body = blocks[i].strip(), blocks[i + 1]
        m = re.search(r"application-label(?:-\w+)?:'([^']+)'", body)
        if m and m.group(1).strip():
            labels[pkg] = m.group(1).strip()
    return labels


# ── cache ────────────────────────────────────────────────────────

def load_cache(key: str) -> dict | None:
    p = _cache_dir() / f"{key}.json"
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("packages"), list):
            data.setdefault("labels", {})
            return data
    except Exception:
        pass
    return None


def save_cache(key: str, packages: list[str], labels: dict[str, str]) -> None:
    p = _cache_dir() / f"{key}.json"
    p.write_text(json.dumps({
        "v": CACHE_VERSION,
        "updated": datetime.now().isoformat(timespec="seconds"),
        "packages": sorted(set(packages)),
        "labels": labels,
    }, indent=2, ensure_ascii=False), encoding="utf-8")


def is_fresh_schema(cache: dict | None) -> bool:
    try:
        return int((cache or {}).get("v", 1)) >= CACHE_VERSION
    except Exception:
        return False


def is_stale(cache: dict | None) -> bool:
    if not cache:
        return True
    try:
        ts = datetime.fromisoformat(cache.get("updated", "2000-01-01"))
        return datetime.now() - ts > timedelta(days=CACHE_TTL_DAYS)
    except Exception:
        return True


# ── build ────────────────────────────────────────────────────────

def build_index(run, full: bool = True) -> dict:
    """run(args, timeout) -> stdout. full=False = fast pm-list only.

    NOTE: no `-3` flag — system/preinstalled apps (YouTube, Maps, Gmail,
    Chrome) must be matchable too. Otherwise only spin-offs installed
    from Play Store (YT Studio, Edits) match and the wrong app opens.
    """
    packages = parse_pm_list(run(["shell", "pm", "list", "packages"], 15))
    labels: dict[str, str] = {}
    if full and packages:
        try:
            dump = run(["shell", "dumpsys", "package"], 60)
            labels = parse_dumpsys_labels(dump)
        except Exception:
            labels = {}
    return {"packages": packages, "labels": labels}


def refresh_in_background(key: str, run, full: bool = True) -> threading.Thread:
    def _job():
        try:
            idx = build_index(run, full)
            if idx["packages"]:
                old = load_cache(key) or {}
                labels = dict(old.get("labels", {}))
                labels.update(idx["labels"])
                save_cache(key, idx["packages"], labels)
                print(f"[ADB-Apps] Indexed {len(idx['packages'])} apps "
                      f"({len(labels)} labels) for '{key}'")
        except Exception as e:
            print(f"[ADB-Apps] ⚠️ background index failed: {e}")

    t = threading.Thread(target=_job, daemon=True, name=f"ADBApps-{key}")
    t.start()
    return t


# ── match spoken name → package ──────────────────────────────────

def match_index(index: dict, spoken: str, tv: bool = False) -> str | None:
    from actions.adb_control import _pick_package, _clean_spoken  # lazy: avoid import cycle

    kw = _norm(_clean_spoken(spoken))
    if not kw:
        return None
    packages = index.get("packages", [])
    labels = index.get("labels", {}) or {}
    pkg_set = set(packages)

    # 1) exact display-label match ("BGMI" → com.pubg.imobile)
    for pkg, lab in labels.items():
        if _norm(lab) == kw:
            return pkg
    # 2) canonical main app, if installed (YouTube over YT Studio,
    #    Instagram over Edits — even with zero cached labels)
    canon = _CANONICAL.get(kw)
    if canon and canon in pkg_set:
        return canon
    # 3) label contains
    contains = [(pkg, lab) for pkg, lab in labels.items()
                if lab and (kw in _norm(lab) or _norm(lab) in kw)]
    if contains:
        contains.sort(key=lambda t: len(t[1]))
        return contains[0][0]
    # 4) alias + package segments + fuzzy (existing matcher)
    pm_text = "\n".join(f"package:{p}" for p in packages)
    hit = _pick_package(pm_text, spoken, tv)
    if hit:
        return hit
    # 5) fuzzy on labels (typos in display names)
    import difflib
    lab_norms = {_norm(lab): pkg for pkg, lab in labels.items() if lab}
    for cand in difflib.get_close_matches(kw, list(lab_norms), n=3, cutoff=0.65):
        return lab_norms[cand]
    return None


def resolve_app(addr: str, key: str, app: str, pkg: str,
                tv: bool, run, allow_deep: bool = True) -> tuple[str | None, str]:
    """Returns (package, how): direct|cached|scanned|deep|''."""
    if pkg:
        return pkg, "direct"
    keyword = (app or "").strip()
    if not keyword:
        return None, ""

    cache = load_cache(key)
    if cache and cache.get("packages") and is_fresh_schema(cache):
        hit = match_index(cache, keyword, tv)
        if hit:
            if is_stale(cache):
                refresh_in_background(key, run, full=False)
            return hit, "cached"
        if is_stale(cache):
            pass  # fall through to fresh scan below
    elif cache and not is_fresh_schema(cache):
        cache = None  # old -3-only index: rescan, don't trust it

    # Fast foreground scan: pm list only (~1-2s, ALL packages incl. system)
    try:
        packages = parse_pm_list(run(["shell", "pm", "list", "packages"], 15))
    except Exception:
        packages = []
    if packages:
        labels = (cache or {}).get("labels", {}) if cache else {}
        save_cache(key, packages, labels)
        hit = match_index({"packages": packages, "labels": labels}, keyword, tv)
        if hit:
            refresh_in_background(key, run, full=True)  # labels peeche se
            return hit, "scanned"

    # Deep: full dumpsys with labels, foreground (slow, one-time)
    if allow_deep:
        try:
            idx = build_index(run, full=True)
        except Exception:
            idx = {"packages": [], "labels": {}}
        if idx["packages"]:
            save_cache(key, idx["packages"], idx["labels"])
            hit = match_index(idx, keyword, tv)
            if hit:
                return hit, "deep"
    return None, ""
