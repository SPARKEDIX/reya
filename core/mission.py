# core/mission.py
# Mission Mode pipeline (laptop side):
#   1. pull    : ghar LAN pe phone dikhe to /sdcard/REYA-Mission kheench lao,
#                verify karke phone se safai (jagah khaali).
#   2. process : photo dedupe (dhash) → audio transcribe (faster-whisper, local,
#                zero token) → important baatein (regex) → debrief (1 LLM call).
#   3. store   : Notion journal + chuninda photos, hamesha local debrief.txt.
#
# Lambi processing background me chalti hai (REYA awaaz nahi rokegi).

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE_DIR = (Path(sys.executable).parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent.parent)
MISSIONS_DIR = BASE_DIR / "missions"
PHONE_MROOT = "/sdcard/REYA-Mission"
DONE_FILE = MISSIONS_DIR / ".done.json"

_whisper_model = None


def _log(msg: str):
    print(f"[mission] {msg[:150]}")


def _adb_bin() -> str:
    try:
        from actions.adb_control import _adb_bin as _finder
        found = _finder()
        if found:
            return found
    except Exception:
        pass
    return "adb"


def _run_adb(args: list[str], timeout: int = 30):
    bin_ = _adb_bin()
    return subprocess.run([bin_] + args, capture_output=True, text=True,
                          timeout=timeout, encoding="utf-8", errors="replace")


def find_phone_serial() -> str:
    """Pehle `adb devices`, na mile to mDNS discover + connect. '' = nahi mila."""
    try:
        r = _run_adb(["devices"], timeout=10)
        for line in (r.stdout or "").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device" and ":" in parts[0]:
                return parts[0]
    except Exception:
        pass
    try:
        r = _run_adb(["mdns", "services"], timeout=30)
        m = re.search(r"(\d+\.\d+\.\d+\.\d+:\d+)", r.stdout or "")
        if m:
            _run_adb(["connect", m.group(1)], timeout=20)
            time.sleep(1)
            return m.group(1)
    except Exception as e:
        _log(f"mdns miss: {e}")
    return ""


def _done() -> dict:
    try:
        d = json.loads(DONE_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _mark_done(name: str, info: dict) -> None:
    MISSIONS_DIR.mkdir(parents=True, exist_ok=True)
    d = _done()
    d[name] = info
    DONE_FILE.write_text(json.dumps(d, indent=2, ensure_ascii=False),
                         encoding="utf-8")


def pull_missions() -> dict:
    """Phone se naye mission kheench lao. Returns {pulled:[...], error}. """
    serial = find_phone_serial()
    if not serial:
        return {"pulled": [], "error": "Phone LAN pe nahi dikha — same WiFi + wireless debugging on karo."}
    MISSIONS_DIR.mkdir(parents=True, exist_ok=True)
    r = _run_adb(["-s", serial, "pull", PHONE_MROOT,
                  str(MISSIONS_DIR / "_inbox")], timeout=300)
    if r.returncode != 0 and "does not exist" in (r.stderr or ""):
        return {"pulled": [], "error": ""}
    inbox = MISSIONS_DIR / "_inbox" / "REYA-Mission"
    if not inbox.exists():
        inbox = MISSIONS_DIR / "_inbox"
    pulled = []
    done = _done()
    for child in sorted(inbox.iterdir() if inbox.exists() else []):
        if not child.is_dir() or child.name.startswith("_") and child.name != "_test":
            if child.name.startswith("."):
                continue
        if not child.is_dir():
            continue
        name = child.name
        if name in done or name.startswith("_"):
            continue
        dest = MISSIONS_DIR / name
        if dest.exists():
            continue
        child.rename(dest)
        pulled.append(name)
    # Phone se safai (jo utar aaya wahi udao)
    for name in pulled:
        _run_adb(["-s", serial, "shell", "rm", "-rf",
                  f"{PHONE_MROOT}/{name}"], timeout=60)
        _log(f"phone se safai: {name}")
    try:
        left = MISSIONS_DIR / "_inbox"
        if left.exists() and not any(left.iterdir()):
            left.rmdir()
    except Exception:
        pass
    return {"pulled": pulled, "error": ""}


# ── photo dedupe (PIL dhash, koi nayi lib nahi) ──
def _dhash(path: Path) -> int | None:
    try:
        from PIL import Image
        img = Image.open(path).convert("L").resize((9, 8))
        px = list(img.tobytes())
        h = 0
        for y in range(8):
            for x in range(8):
                h = (h << 1) | (1 if px[y * 9 + x] > px[y * 9 + x + 1] else 0)
        return h
    except Exception:
        return None


def _ham(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def dedupe_photos(photos: list[Path]) -> tuple[list[Path], int]:
    """(rakhne layak, hatayi). <15KB + near-duplicate (dhash≤6) hatao."""
    keep: list[Path] = []
    hashes: list[int] = []
    dropped = 0
    for p in sorted(photos):
        try:
            if p.stat().st_size < 15 * 1024:
                dropped += 1
                p.unlink(missing_ok=True)
                continue
        except Exception:
            continue
        h = _dhash(p)
        if h is None:
            keep.append(p)
            continue
        if any(_ham(h, o) <= 6 for o in hashes):
            dropped += 1
            try:
                p.unlink()
            except Exception:
                pass
            continue
        hashes.append(h)
        keep.append(p)
    return keep, dropped


# ── transcribe (local, zero token) ──
def _model():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        _whisper_model = WhisperModel("base", device="cpu",
                                      compute_type="int8")
    return _whisper_model


def transcribe_audio(files: list[Path]) -> list[dict]:
    """[{file, text}] — khaali/<10KB skip. Model ek baar load, phir fast."""
    out = []
    model = None
    for f in sorted(files):
        try:
            if f.stat().st_size < 10 * 1024:
                continue
        except Exception:
            continue
        try:
            if model is None:
                model = _model()
            segs, _ = model.transcribe(str(f), beam_size=3, vad_filter=True,
                                       vad_parameters={"min_silence_duration_ms": 800})
            text = " ".join(s.text.strip() for s in segs).strip()
            if text:
                out.append({"file": f.name, "text": text})
        except Exception as e:
            _log(f"transcribe miss {f.name}: {e}")
    return out


# ── important baatein (regex, zero token) ──
_MONEY = re.compile(r"(?:₹|rs\.?|rupees?|inr)\s?[\d,]+|\b\d[\d,]*\s?(?:rs\.?|inr|rupees?)", re.I)
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
_TIME = re.compile(r"\b\d{1,2}[:.]\d{2}\s?(?:am|pm|baje)?|\b\d{1,2}\s?baje\b", re.I)
_KEYWORDS = ("paisa", "paise", "payment", "kharcha", "meeting", "kal", "parso",
             "address", "pata", "time", "doctor", "hospital", "police", "birthday",
             "shaadi", "flight", "train", "ticket", "kaam", "yaad", "promise")


def extract_highlights(transcript: list[dict]) -> list[str]:
    hits: list[str] = []
    seen = set()
    for seg in transcript:
        t = seg.get("text", "")
        tl = t.lower()
        money = _MONEY.findall(t)
        phones = _PHONE.findall(t)
        times = _TIME.findall(t)
        kw = [k for k in _KEYWORDS if k in tl]
        if money or phones or times or kw:
            tag = []
            if money:
                tag.append("paisa: " + ", ".join(money[:3]))
            if phones:
                tag.append("number: " + ", ".join(phones[:2]))
            if times:
                tag.append("time: " + ", ".join(times[:2]))
            line = f"[{seg.get('file', '')}] {t[:140]}"
            if tag:
                line += "  (" + "; ".join(tag) + ")"
            if line not in seen:
                seen.add(line)
                hits.append(line)
        if len(hits) >= 25:
            break
    return hits


def _spread_pick(items: list, n: int) -> list:
    if len(items) <= n:
        return list(items)
    step = len(items) / n
    return [items[int(i * step)] for i in range(n)]


def _debrief_llm(name: str, transcript: list[dict], n_photo: int) -> str:
    try:
        from or_client import client
        blob = "\n".join(f"- {s['text'][:200]}" for s in transcript[:40])
        if not blob.strip():
            return ""
        return client.chat(
            f"Ye bahar ghumte time ki recording ka text hai. Hindi me de do:\n"
            f"1) 2-line summary  2) Top 5 important baatein (paise/naam/time/vaade pe focus)\n\n"
            f"Photos: {n_photo}\nTranscript:\n{blob[:6000]}",
            system="Tum REYA ke debrief writer ho. Chhota, saaf Hindi. No extra baat.",
            max_tokens=600, temperature=0.2)
    except Exception as e:
        _log(f"debrief LLM miss: {e}")
        return ""


def _notion_save(name: str, summary: str, highlights: list[str],
                 transcript: list[dict], photos: list[Path]) -> str:
    try:
        from core.notion_db import NClient, configured, get_notion_config, \
            _title, _date, text_blocks
        ok, _ = configured()
        if not ok:
            return "notion-skip"
        cfg = get_notion_config()
        client = NClient()
        today = datetime.now().strftime("%Y-%m-%d")
        body = summary.strip() or "Summary nahi ban paya."
        lines = [body, "", f"Photos: {len(photos)} | Audio notes: {len(transcript)}"]
        if highlights:
            lines += ["", "Important:"]
            lines += [f"• {h[:180]}" for h in highlights[:15]]
        if transcript:
            lines += ["", "Baat-cheet:"]
            for s in transcript[:60]:
                lines += [f"[{s.get('file', '')}] {s.get('text', '')[:300]}"]
        pid = client.create_page(
            cfg["notes_db"],
            {"Title": _title(f"Mission {name}"[:150]),
             "Tags": {"multi_select": [{"name": "mission"}]}},
            text_blocks("\n".join(lines))[:90])
        # Chuninda photos (spread, ≤12, Notion 5MB limit safe)
        for ph in _spread_pick(photos, 12):
            try:
                fid = _notion_upload(client, ph)
                if fid:
                    client.append_blocks(pid, [{
                        "object": "block", "type": "image",
                        "image": {"type": "file_upload",
                                  "file_upload": {"id": fid}}}])
            except Exception as e:
                _log(f"photo upload miss {ph.name}: {e}")
        return "notion-ok"
    except Exception as e:
        _log(f"notion miss: {e}")
        return "notion-fail"


def _notion_upload(client, path: Path) -> str:
    data = path.read_bytes()
    if len(data) > 18 * 1024 * 1024:
        return ""
    suffix = path.suffix.lower()
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".webp": "image/webp"}.get(suffix, "image/jpeg")
    up = client._req("POST", "/files/uploads",
                     {"mode": "single_part", "filename": path.name,
                      "content_type": mime})
    url = up.get("upload_url", "")
    fid = up.get("id", "")
    if not url or not fid:
        return ""
    import requests
    r = requests.put(url, data=data,
                     headers={"Content-Type": mime}, timeout=120)
    if r.status_code not in (200, 201):
        return ""
    return fid


def _notify(text: str) -> None:
    try:
        from agent.notify import get_notify_center
        get_notify_center().push("Mission debrief", text)
    except Exception:
        pass


def process_mission(name: str) -> dict:
    """Ek mission dir process karo → debrief. Returns summary dict."""
    d = MISSIONS_DIR / name
    photos = sorted(d.glob("IMG_*")) + sorted(d.glob("*.jpg"))
    audios = sorted(d.glob("AUD_*")) + sorted(d.glob("*.m4a"))
    photos = [p for p in photos if p.is_file()]
    audios = [a for a in audios if a.is_file()]

    keep, dropped = dedupe_photos(photos)
    transcript = transcribe_audio(audios)
    highlights = extract_highlights(transcript)
    summary = _debrief_llm(name, transcript, len(keep))
    if not summary:
        summary = (f"Mission {name}: {len(keep)} photos, {len(transcript)} audio notes. "
                   + (f"Important: {highlights[0][:150]}" if highlights else "Koi khaas baat nahi."))
    notion_st = _notion_save(name, summary, highlights, transcript, keep)

    debrief = [f"Mission {name} — {datetime.now().strftime('%d %b, %I:%M %p')}",
               summary, "",
               f"Photos: {len(keep)} (duplicate {dropped} hatayi) | Audio: {len(transcript)}"]
    if highlights:
        debrief += ["", "Important baatein:"]
        debrief += [f"• {h[:180]}" for h in highlights[:10]]
    (d / "debrief.txt").write_text("\n".join(debrief), encoding="utf-8")
    (d / "transcript.json").write_text(json.dumps(transcript, indent=2,
                                                  ensure_ascii=False), encoding="utf-8")
    _mark_done(name, {"photos": len(keep), "audios": len(transcript),
                      "notion": notion_st,
                      "at": datetime.now().strftime("%Y-%m-%d %H:%M")})
    _notify(f"{name}: {summary[:180]}")
    return {"name": name, "photos": len(keep), "dropped": dropped,
            "audios": len(transcript), "highlights": len(highlights),
            "notion": notion_st, "summary": summary}


def pull_and_process_all() -> dict:
    pulled = pull_missions()
    done_names = []
    for name in pulled.get("pulled", []):
        try:
            process_mission(name)
            done_names.append(name)
        except Exception as e:
            _log(f"process miss {name}: {e}")
    return {"pulled": pulled.get("pulled", []), "processed": done_names,
            "error": pulled.get("error", "")}


def latest_debrief() -> str:
    try:
        cands = sorted((MISSIONS_DIR).glob("*/debrief.txt"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        if cands:
            return cands[0].read_text(encoding="utf-8")
    except Exception:
        pass
    return ""


def local_status() -> dict:
    try:
        dirs = [p for p in MISSIONS_DIR.iterdir()
                if p.is_dir() and not p.name.startswith(("_", "."))]
    except Exception:
        dirs = []
    done = _done()
    pending = [p.name for p in dirs if p.name not in done]
    return {"missions": len(dirs), "pending": pending,
            "done": sorted(done.keys())[-5:]}
