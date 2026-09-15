# core/local_llm.py
# Lazy local LLM — LFM2.5-2.6B (QAD Q4_0) via llama-server, project ke andar.
#
# Design (i5 + 8GB RAM ke liye):
#   - Import/startup pe ZERO load — server sirf pehle chat_* call pe start hota hai.
#   - Kaam khatam + 5 min idle → server auto-stop → RAM free ("jab kaam hoga tabhi load").
#   - llama.cpp prebuilt binary (bin/llama/llama-server.exe) — pip build/compiler nahi chahiye.
#   - OpenAI-compatible /v1/chat/completions — or_client jaisa interface.
#   - LFM reasoning model hai (<think>...</think> me sochta hai) — JSON parse se pehle
#     think-block strip hota hai, warna phone_agent ka json.loads toot jayega.

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

try:
    from actions.phone_agent import _SYSTEM as _PHONE_SYSTEM  # noqa: F401 (re-export convenience)
except Exception:
    _PHONE_SYSTEM = ""


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _get_base_dir()
MODEL_PATH = BASE_DIR / "models" / "LFM2.5-2.6B-QAD-Q4_0.gguf"
SERVER_BIN = BASE_DIR / "bin" / "llama" / "llama-server.exe"

HOST = "127.0.0.1"
PORT = 8080
BASE_URL = f"http://{HOST}:{PORT}/v1"

# i5-10310U (4C/8T) + 8GB RAM: aadhe threads, taaki UI/voice na atke.
N_THREADS = 4
N_CTX = 4096
IDLE_TIMEOUT = 300  # sec — iske baad server band, RAM free
START_TIMEOUT = 240  # sec — 1.6GB load + slow disk ke liye margin

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

_lock = threading.RLock()
_proc: subprocess.Popen | None = None
_last_used: float = 0.0
_watcher: threading.Thread | None = None


def available() -> bool:
    """Model file + server binary dono project me hain ya nahi."""
    return MODEL_PATH.exists() and SERVER_BIN.exists()


def status() -> dict:
    with _lock:
        running = _proc is not None and _proc.poll() is None
        return {
            "available": available(),
            "model": str(MODEL_PATH),
            "model_gb": round(MODEL_PATH.stat().st_size / 1e9, 2) if MODEL_PATH.exists() else 0,
            "running": running,
            "idle_sec": round(time.time() - _last_used, 1) if _last_used else -1,
        }


def _touch() -> None:
    global _last_used
    _last_used = time.time()


def _wait_ready(timeout: int = START_TIMEOUT) -> None:
    """llama-server ke /health pe 'ok' aane tak wait (model load hota hai)."""
    deadline = time.time() + timeout
    last_err = ""
    while time.time() < deadline:
        with _lock:
            p = _proc
        if p is not None and p.poll() is not None:
            raise RuntimeError(f"llama-server turant band ho gaya (exit={p.returncode})")
        try:
            r = requests.get(f"http://{HOST}:{PORT}/health", timeout=5)
            if r.status_code == 200:
                try:
                    if r.json().get("status") in ("ok", "no slot available"):
                        return
                except Exception:
                    return  # 200 = ready enough
        except Exception as e:
            last_err = str(e)[:100]
        time.sleep(1.0)
    raise RuntimeError(f"llama-server ready nahi hua ({timeout}s). Last: {last_err}")


def _watcher_loop() -> None:
    """Background: IDLE_TIMEOUT se zyada idle → server stop → RAM free."""
    while True:
        time.sleep(30)
        with _lock:
            p = _proc
            idle = (time.time() - _last_used) if _last_used else 0
            if p is None:
                return
            if idle < IDLE_TIMEOUT:
                continue
        stop()


def ensure_started() -> None:
    """Pehli call pe server start karo. Pehle se chal raha ho to kuch nahi."""
    global _proc, _watcher
    if not available():
        missing = [str(p) for p in (MODEL_PATH, SERVER_BIN) if not p.exists()]
        raise RuntimeError(f"Local model file missing: {missing}. models/download_lfm.py chalao.")
    with _lock:
        if _proc is not None and _proc.poll() is None:
            _touch()
            return
        cmd = [
            str(SERVER_BIN),
            "-m", str(MODEL_PATH),
            "--host", HOST,
            "--port", str(PORT),
            "-c", str(N_CTX),
            "-t", str(N_THREADS),
            "--temp", "0.1",
            "--top-k", "50",
            "--repeat-penalty", "1.1",
        ]
        kwargs: dict = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            # Console window mat kholo — background me chupchaap chalao.
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        _proc = subprocess.Popen(cmd, **kwargs)
        _touch()
        if _watcher is None or not _watcher.is_alive():
            _watcher = threading.Thread(target=_watcher_loop, daemon=True)
            _watcher.start()
    print(f"[local_llm] starting llama-server ({MODEL_PATH.name}, ctx={N_CTX}, t={N_THREADS})…")
    _wait_ready()
    print("[local_llm] ready — http://127.0.0.1:8080/v1")
    with _lock:
        _touch()


def stop() -> None:
    """Server band karo, RAM turant free."""
    global _proc
    with _lock:
        p = _proc
        _proc = None
    if p is None:
        return
    try:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=15)
            except Exception:
                p.kill()
    except Exception:
        pass
    print("[local_llm] stopped — RAM free")


def _strip_think(text: str) -> str:
    """<think>...</think> reasoning hatao — sirf final answer rakho."""
    return _THINK_RE.sub("", text or "").strip()


def _extract_json_obj(text: str) -> str:
    """Text me se pehla { ... aakhri } JSON block nikaalo (fence/think tolerant)."""
    clean = (text or "").strip()
    if clean.startswith("```"):
        parts = clean.split("```")
        clean = parts[1] if len(parts) > 1 else clean
        if clean.lstrip().startswith("json"):
            clean = clean.lstrip()[4:]
    start, end = clean.find("{"), clean.rfind("}")
    if start >= 0 and end > start:
        return clean[start:end + 1].strip()
    return clean


def chat(prompt: str, system: str = "You are a helpful assistant. Be concise.",
         max_tokens: int = 512, temperature: float = 0.1) -> str:
    """Plain text completion via local server. Server need pe auto-start."""
    ensure_started()
    payload = {
        "model": "local-lfm",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    try:
        r = requests.post(f"{BASE_URL}/chat/completions", json=payload, timeout=300)
    finally:
        _touch()
    if r.status_code != 200:
        raise RuntimeError(f"local_llm HTTP {r.status_code}: {r.text[:200]}")
    try:
        msg = r.json()["choices"][0]["message"]
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
    except Exception as e:
        raise RuntimeError(f"local_llm bad response: {e}")
    content = _strip_think(content).strip()
    if not content and reasoning.strip():
        # Lamba reasoning me jawab fans gaya ho to reasoning-tail se JSON uthao,
        # warna aakhri non-khaali line (phone me kabhi-kabhi final wahi hota hai).
        cand = _extract_json_obj(reasoning)
        if cand.startswith("{"):
            content = cand
        else:
            lines = [ln.strip() for ln in reasoning.strip().splitlines() if ln.strip()]
            content = lines[-1] if lines else ""
    if not content:
        raise RuntimeError("local_llm empty response (content + reasoning dono khaali)")
    return content


def chat_json(prompt: str, system: str = "Return ONLY valid JSON. No extra text.",
              max_tokens: int = 512) -> dict:
    """JSON completion — phone_agent isi ko bulata hai. Fences/think tolerant."""
    raw = chat(prompt, system=system, max_tokens=max_tokens, temperature=0.1)
    clean = _extract_json_obj(raw)
    try:
        return json.loads(clean)
    except json.JSONDecodeError as e:
        raise ValueError(f"local_llm JSON parse failed: {e}. Raw: {raw[:200]}")
