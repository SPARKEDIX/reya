"""Download LFM2.5-2.6B-QAD-Q4_0.gguf into models/ with resume + progress.

Official repo : LiquidAI/LFM2.5-2.6B-GGUF
File          : LFM2.5-2.6B-QAD-Q4_0.gguf (~1.59 GB, smallest 4-bit, QAD quality)
Usage         : python models/download_lfm.py
Re-runnable   : skips if file already complete.
"""
import os
import sys
import urllib.request

URL = "https://huggingface.co/LiquidAI/LFM2.5-2.6B-GGUF/resolve/main/LFM2.5-2.6B-QAD-Q4_0.gguf"
DEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "LFM2.5-2.6B-QAD-Q4_0.gguf")
CHUNK = 4 * 1024 * 1024


def _remote_size(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            n = r.headers.get("Content-Length")
            return int(n) if n else 0
    except Exception:
        return 0


def main() -> int:
    have = os.path.getsize(DEST) if os.path.exists(DEST) else 0
    total = _remote_size(URL)
    if total and have >= total > 0:
        print(f"[download] already complete: {DEST} ({have / 1e9:.2f} GB)")
        return 0
    if have:
        print(f"[download] resuming at {have / 1e6:.1f} MB" + (f" / {total / 1e9:.2f} GB" if total else ""))

    req = urllib.request.Request(URL)
    if have:
        req.add_header("Range", f"bytes={have}-")
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except Exception as e:
        print(f"[download] FAILED to connect: {e}")
        return 1

    # Server ignored Range -> restart from scratch
    if have and resp.status != 206:
        print("[download] server ignored resume, restarting")
        have = 0
        mode = "wb"
    else:
        mode = "ab" if have else "wb"

    done = have
    last_mark = done
    try:
        with open(DEST, mode) as f:
            while True:
                buf = resp.read(CHUNK)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if done - last_mark >= 50 * 1024 * 1024:
                    if total:
                        print(f"[download] {done / 1e9:.2f}/{total / 1e9:.2f} GB ({100.0 * done / total:.1f}%)", flush=True)
                    else:
                        print(f"[download] {done / 1e6:.0f} MB", flush=True)
                    last_mark = done
    except Exception as e:
        print(f"[download] INTERRUPTED at {done / 1e9:.2f} GB: {e} (re-run resumes)")
        return 1

    if total and done < total:
        print(f"[download] INCOMPLETE {done}/{total}, re-run to resume")
        return 1
    print(f"[download] DONE: {DEST} ({done / 1e9:.2f} GB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
