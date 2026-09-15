"""REYA coding-agent — mini-SWE style bash-only loop, OpenAI-compatible.

Design (halka, in-build, parallel-safe):
- Sirf 1 tool: bash. Model har step pe 1 JSON deta hai:
  {"thought": "...", "command": "...", "done": false}
  Hum command ko project folder me chalate hai, output wapas model ko dete hai.
- Koi tool-calling API nahi chahiye — koi bhi OpenAI-compatible model
  (Groq / OpenRouter / Ollama / llama.cpp) chal jayega.
- Alag API key: config/api_keys.json me code_base_url / code_api_key /
  code_model. Khali ho to llm_* wali key fallback (backward compat).
- Parallel: main.py isko run_background() thread pe chalata hai, isliye
  REYA baat karti rehti hai, result notify-pump se auto-announce hota hai.
- Sirf stdlib + requests (already in requirements.txt). Koi pip install nahi.

Safety:
- Har command project_dir me cwd ke saath chalta hai (jail).
- Dangerous patterns block (disk format, system delete, shutdown...).
- Per-command timeout + max steps + output truncation.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import requests

# ---------------------------------------------------------------- config ---

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
# dev_agent wala folder hi reuse — purane projects dikhte rahenge.
PROJECTS_DIR = Path.home() / "Desktop" / "MomoProjects"

DEFAULT_MAX_STEPS = 25
CMD_TIMEOUT = 30
MAX_OUTPUT = 4000
REQUEST_TIMEOUT = 90

SYSTEM_PROMPT = """You are a senior software engineer working inside a Windows PC.
You have ONLY one tool: Windows shell (cmd.exe). You cannot see files except via shell output.
Work directory is already created. All commands run with cwd = project folder.

Rules:
1. Every reply must be ONLY valid JSON, no markdown, no extra text:
   {"thought": "short plan", "command": "single shell command or empty", "done": true/false}
2. One command per step. Prefer python for file writes (python -c or heredoc is unreliable on cmd, so use: python -c "open('file','w').write('...')" with care, or echo).
   Better: use `python -c` small scripts, `mkdir`, `dir`, `type <file>`, `pip install`, `npm install`, `node`, `python main.py`.
   Shell is cmd.exe — use Windows-compatible commands (dir/type/mkdir/echo), NOT linux-only (ls/cat/grep). `python` and `pip` work cross-platform.
3. First explore (dir), then write files, then run, then fix errors from output.
4. When project runs correctly OR max effort reached, reply with "command": "" and "done": true.
5. Never output destructive commands (format disk, del C:\\Windows, shutdown, registry wipe).
"""


def _load_code_config() -> dict:
    """code_* keys, fallback llm_*. Raises RuntimeError with clear msg."""
    try:
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise RuntimeError(f"api_keys.json not found at {API_CONFIG_PATH}")
    except Exception as e:
        raise RuntimeError(f"api_keys.json read failed: {e}")

    base_url = str(data.get("code_base_url") or data.get("llm_base_url") or "").strip().rstrip("/")
    api_key = str(data.get("code_api_key") or data.get("llm_api_key") or "").strip()
    model = str(data.get("code_model") or data.get("llm_model") or "").strip()

    if not api_key:
        raise RuntimeError("Coding API key empty — Settings me CODING AGENT key dalo (ya LLM key).")
    if not base_url:
        raise RuntimeError("Coding base URL empty — Settings me CODING AGENT base URL dalo.")
    if not model:
        raise RuntimeError("Coding model empty — Settings me CODING AGENT model dalo.")
    return {"api_key": api_key, "base_url": base_url, "model": model}


# ------------------------------------------------------------------ LLM ---

def _chat(messages: list[dict], max_tokens: int = 1500, temperature: float = 0.3) -> str:
    cfg = _load_code_config()
    url = f"{cfg['base_url']}/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    last_err = ""
    for _ in range(2):
        try:
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {cfg['api_key']}",
                         "Content-Type": "application/json"},
                json=payload,
                timeout=REQUEST_TIMEOUT,
            )
            if r.status_code == 200:
                content = (r.json().get("choices", [{}])[0]
                           .get("message", {}).get("content", ""))
                if content and content.strip():
                    return content.strip()
                last_err = "empty response"
            else:
                last_err = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code in (401, 403, 404):
                    break
        except requests.exceptions.Timeout:
            last_err = "timeout"
        except Exception as e:
            last_err = str(e)[:200]
        time.sleep(2)
    raise RuntimeError(f"Coding LLM failed ({cfg['model']}): {last_err}")


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        parts = t.split("```")
        t = parts[1] if len(parts) > 1 else t
        if t.lstrip().startswith("json"):
            t = t.lstrip()[4:]
    return t.strip().rstrip("`").strip()


def _parse_step(raw: str) -> dict:
    """Lenient JSON parse — model kabhi-kabhi text jod deta hai."""
    clean = _strip_fences(raw)
    try:
        d = json.loads(clean)
        return {
            "thought": str(d.get("thought", ""))[:300],
            "command": str(d.get("command", "") or ""),
            "done": bool(d.get("done", False)),
        }
    except Exception:
        # Plain-text fallback: koi command jaisi line hai to wahi chalao
        m = re.search(r'"command"\s*:\s*"([^"]+)"', clean)
        if m:
            return {"thought": clean[:300], "command": m.group(1), "done": False}
        return {"thought": clean[:300], "command": "", "done": False}


# ----------------------------------------------------------------- shell ---

_DANGEROUS = re.compile(
    r"(format\s+[a-z]:|diskpart|mkfs|shutdown|reboot|del\s+/[sq].*c:\\windows"
    r"|rm\s+-rf\s+/( |$)|rm\s+-rf\s+~|reg\s+delete.*hklm|:?\(\)\s*\{\s*:)",
    re.IGNORECASE,
)


def _is_blocked(command: str) -> bool:
    return bool(command and _DANGEROUS.search(command))


def _run_bash(command: str, cwd: Path, timeout: int = CMD_TIMEOUT) -> str:
    if not command.strip():
        return "(no command)"
    if _is_blocked(command):
        return "BLOCKED: destructive command not allowed."
    try:
        r = subprocess.run(
            command,
            shell=True,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout, cwd=str(cwd),
        )
        out = ""
        if r.stdout and r.stdout.strip():
            out += r.stdout.strip()
        if r.stderr and r.stderr.strip():
            out += ("\n" if out else "") + "STDERR:\n" + r.stderr.strip()
        out = out.strip() or f"(exit {r.returncode}, no output)"
        if len(out) > MAX_OUTPUT:
            out = out[:MAX_OUTPUT] + "\n...[truncated]"
        return f"[exit {r.returncode}] {out}"
    except subprocess.TimeoutExpired:
        return f"Timed out after {timeout}s — long-running server is likely working."
    except Exception as e:
        return f"Run error: {e}"


def _open_vscode(project_dir: Path) -> bool:
    candidates = [
        "code",
        rf"C:\Users\{Path.home().name}\AppData\Local\Programs\Microsoft VS Code\bin\code.cmd",
        r"C:\Program Files\Microsoft VS Code\bin\code.cmd",
    ]
    for cmd in candidates:
        try:
            subprocess.Popen([cmd, str(project_dir)], shell=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.2)
            return True
        except Exception:
            continue
    return False


# ----------------------------------------------------------------- agent ---

def _slug(name: str, fallback: str) -> str:
    s = re.sub(r"[^\w\-]+", "_", (name or "").strip(), flags=re.UNICODE).strip("_")
    return s[:40] or fallback


def _run_project(goal: str, language: str, project_name: str,
                 max_steps: int, timeout: int,
                 player=None) -> str:
    def log(msg: str):
        print(f"[CodingAgent] {msg}")
        try:
            if player:
                player.write_log(f"[CodingAgent] {msg}")
        except Exception:
            pass

    proj = _slug(project_name, "reya_project")
    if not project_name:
        # goal se chhota naam banao
        words = re.findall(r"[A-Za-z0-9]+", goal)[:3]
        proj = _slug("_".join(words).lower() or "reya_project", "reya_project")
    project_dir = PROJECTS_DIR / proj
    project_dir.mkdir(parents=True, exist_ok=True)
    log(f"Project: {proj} @ {project_dir}")

    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": (
            f"GOAL: {goal}\nLanguage: {language}\n"
            f"Work directory: {project_dir} (already cwd)\n"
            f"Max {max_steps} steps. Start: first `dir` se explore karo, "
            f"phir files banao, phir run karke fix karo."
        )},
    ]

    last_output = ""
    for step in range(1, max_steps + 1):
        try:
            raw = _chat(messages)
        except RuntimeError as e:
            return f"{e} Project folder: {project_dir}"
        parsed = _parse_step(raw)
        cmd, done = parsed["command"].strip(), parsed["done"]
        log(f"step {step}/{max_steps}: {parsed['thought'][:80]}")

        # history linear rakho (mini-SWE style), purana output trim karo
        messages.append({"role": "assistant", "content": raw[:2000]})
        if done and not cmd:
            last_output = "(agent done)"
            break
        if not cmd:
            messages.append({"role": "user", "content": "(no command — give next command or done:true)"})
            continue
        out = _run_bash(cmd, cwd=project_dir, timeout=timeout)
        last_output = out
        log(f"→ {cmd[:70]} = {out[:90].replace(chr(10), ' ')}")
        messages.append({"role": "user", "content": f"$ {cmd}\n{out}"})

    try:
        files = [p.relative_to(project_dir).as_posix()
                 for p in project_dir.rglob("*") if p.is_file()]
    except Exception:
        files = []
    _open_vscode(project_dir)

    files_txt = ", ".join(files[:15]) + (f" +{len(files)-15} more" if len(files) > 15 else "")
    msg = (f"Project '{proj}' ready, sir. {len(files)} files at {project_dir}. "
           f"Files: {files_txt or 'none'}.")
    return f"{msg}\n\nLast output:\n{last_output[:600]}"


def coding_agent(parameters: dict | None = None, response=None,
                 player=None, session_memory=None, speak=None) -> str:
    """REYA tool entry — signature baki actions jaisa (background-safe)."""
    p = parameters or {}
    goal = str(p.get("description") or p.get("goal") or "").strip()
    language = str(p.get("language") or "python").strip()
    project_name = str(p.get("project_name") or "").strip()
    try:
        max_steps = max(3, min(50, int(p.get("max_steps", DEFAULT_MAX_STEPS))))
    except Exception:
        max_steps = DEFAULT_MAX_STEPS
    try:
        timeout = max(10, min(120, int(p.get("timeout", CMD_TIMEOUT))))
    except Exception:
        timeout = CMD_TIMEOUT

    if not goal:
        return "Please describe the project you want me to build, sir."
    try:
        result = _run_project(goal, language, project_name, max_steps, timeout, player)
    except RuntimeError as e:
        return str(e)
    except Exception as e:
        return f"Coding agent failed: {e}"
    try:
        if speak:
            speak(result.split("\n")[0][:220])
    except Exception:
        pass
    return result
