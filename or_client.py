"""Momo LLM client — generic OpenAI-compatible API.

Config (config/api_keys.json):
  llm_api_key    : API key for your provider
  llm_base_url   : Base URL, e.g. https://api.openai.com/v1
                   or https://openrouter.ai/api/v1
                   or http://localhost:11434/v1
  llm_model      : Model ID, e.g. gpt-4o-mini, llama-3.3-70b, qwen3-coder
  llm_model_name : Optional friendly display name (defaults to llm_model)

Legacy: if only `openrouter_api_key` exists, it is reused as llm_api_key
with base_url https://openrouter.ai/api/v1 (set llm_model yourself).

All callers use `from or_client import client` and keep working:
  client.chat(prompt, system, model, max_tokens, temperature)
  client.chat_json(prompt, system, model, max_tokens)
  client.vision(prompt, image_b64, mime, system, model, max_tokens)
  client.vision_from_file(prompt, image_path, system, model, max_tokens)
  client.multi_turn(messages, model, max_tokens, temperature)
"""

import json
import sys
import time
import base64
import logging
from pathlib import Path
from typing import Optional

import requests

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("llm_client")


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR = _get_base_dir()
API_KEY_PATH = BASE_DIR / "config" / "api_keys.json"

DEFAULT_MAX_TOKENS = 4096
DEFAULT_TEMPERATURE = 0.7
REQUEST_TIMEOUT = 60
MAX_RETRIES = 2
RETRY_DELAY = 2

# Kept for backward-compat imports; no longer used as a pool.
TEXT_MODELS: list[str] = []
VISION_MODELS: list[str] = []


def _load_config() -> dict:
    """Returns {api_key, base_url, model, model_name} or raises RuntimeError."""
    try:
        with open(API_KEY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise RuntimeError(f"api_keys.json not found at: {API_KEY_PATH}")
    except Exception as e:
        raise RuntimeError(f"Failed to read api_keys.json: {e}")

    api_key = str(data.get("llm_api_key", "") or "").strip()
    base_url = str(data.get("llm_base_url", "") or "").strip().rstrip("/")
    model = str(data.get("llm_model", "") or "").strip()
    model_name = str(data.get("llm_model_name", "") or "").strip() or model

    # Legacy migration: old openrouter-only setups
    if not api_key and str(data.get("openrouter_api_key", "") or "").strip():
        api_key = str(data["openrouter_api_key"]).strip()
        if not base_url:
            base_url = "https://openrouter.ai/api/v1"

    if not api_key:
        raise RuntimeError("llm_api_key is empty in api_keys.json")
    if not base_url:
        raise RuntimeError("llm_base_url is empty in api_keys.json (e.g. https://api.openai.com/v1)")
    if not model:
        raise RuntimeError("llm_model is empty in api_keys.json (e.g. gpt-4o-mini)")

    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "model_name": model_name,
    }


class LLMClient:
    """Minimal OpenAI-compatible chat client (/chat/completions)."""

    def _headers(self, api_key: str) -> dict:
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    def _call(
        self,
        messages: list[dict],
        model: Optional[str] = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = DEFAULT_TEMPERATURE,
        response_format: Optional[dict] = None,
    ) -> str:
        cfg = _load_config()
        use_model = (model or "").strip() or cfg["model"]
        url = f"{cfg['base_url']}/chat/completions"

        payload: dict = {
            "model": use_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if response_format:
            payload["response_format"] = response_format

        last_err: str = ""
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = requests.post(
                    url,
                    headers=self._headers(cfg["api_key"]),
                    json=payload,
                    timeout=REQUEST_TIMEOUT,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    content = (
                        data.get("choices", [{}])[0]
                        .get("message", {})
                        .get("content", "")
                    )
                    if content and content.strip():
                        return content.strip()
                    last_err = "empty response"
                else:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                    logger.warning(
                        f"[LLM] {use_model} → {last_err} "
                        f"(attempt {attempt}/{MAX_RETRIES})"
                    )
                    # Don't retry auth / not-found errors
                    if resp.status_code in (401, 403, 404):
                        break
            except requests.exceptions.Timeout:
                last_err = "timeout"
                logger.warning(f"[LLM] {use_model} → Timeout (attempt {attempt}/{MAX_RETRIES})")
            except Exception as e:
                last_err = str(e)
                logger.error(f"[LLM] {use_model} → Unexpected error: {e}")

            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY)

        if "429" in last_err or "Rate limit" in last_err or "rate_limit" in last_err:
            raise RuntimeError(
                f"[LLM] Quota over (model={use_model}): daily/token limit reached — "
                f"koi dusra model use nahi ho raha, yahi configured model hai. "
                f"Quota daily reset hota hai, ya Settings me llm_model badlo. "
                f"Server: {last_err[:200]}"
            )
        raise RuntimeError(
            f"[LLM] Request failed (model={use_model}, url={url}). "
            f"Last error: {last_err}. Check llm_base_url / llm_api_key / llm_model."
        )

    def chat(
        self,
        prompt: str,
        system: str = (
            "You are a component of REYA, a helpful AI assistant. "
            "Be concise, helpful, and precise."
        ),
        model: Optional[str] = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]
        return self._call(messages, model, max_tokens, temperature)

    def chat_json(
        self,
        prompt: str,
        system: str = (
            "Return ONLY valid JSON. "
            "No markdown fences, no extra text, no explanation."
        ),
        model: Optional[str] = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> dict:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]
        raw = self._call(messages, model, max_tokens, temperature=0.2)

        clean = raw.strip()
        if clean.startswith("```"):
            parts = clean.split("```")
            clean = parts[1] if len(parts) > 1 else clean
            if clean.startswith("json"):
                clean = clean[4:]
        clean = clean.strip().rstrip("`").strip()

        try:
            return json.loads(clean)
        except json.JSONDecodeError as e:
            logger.error(
                f"[LLM] JSON parse failed: {e}\n"
                f"Raw response (first 300 chars): {raw[:300]}"
            )
            raise ValueError(
                f"Model returned unparseable JSON: {e}\n"
                f"Raw output: {raw[:200]}"
            )

    def vision(
        self,
        prompt: str,
        image_b64: str,
        mime: str = "image/png",
        system: str = "Analyze the image and describe what you see clearly and concisely.",
        model: Optional[str] = None,
        max_tokens: int = 1024,
    ) -> str:
        messages = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{mime};base64,{image_b64}"
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            },
        ]
        return self._call(messages, model, max_tokens, temperature=0.2)

    def vision_from_file(
        self,
        prompt: str,
        image_path: str,
        system: str = "Analyze the image and describe what you see clearly and concisely.",
        model: Optional[str] = None,
        max_tokens: int = 1024,
    ) -> str:
        path = Path(image_path)
        mime_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }
        mime = mime_map.get(path.suffix.lower(), "image/png")

        with open(path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")

        return self.vision(prompt, image_b64, mime, system, model, max_tokens)

    def multi_turn(
        self,
        messages: list[dict],
        model: Optional[str] = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        temperature: float = DEFAULT_TEMPERATURE,
    ) -> str:
        return self._call(messages, model, max_tokens, temperature)

    def available_models(self) -> dict:
        try:
            cfg = _load_config()
        except Exception as e:
            return {"configured": False, "error": str(e)}
        return {
            "configured": True,
            "base_url": cfg["base_url"],
            "model": cfg["model"],
            "model_name": cfg["model_name"],
        }


# Backward-compat alias (old imports keep working)
OpenRouterClient = LLMClient

client = LLMClient()


if __name__ == "__main__":
    print("=" * 55)
    print("  Momo — LLM Client Self-Test (OpenAI-compatible)")
    print("=" * 55)

    print("\n[TEST 1] Config...")
    try:
        info = client.available_models()
        print(f"  Config : {info}")
        print(f"  Status : {'PASS' if info.get('configured') else 'FAIL'}")
    except Exception as e:
        print(f"  Status : FAIL — {e}")

    print("\n[TEST 2] Basic chat...")
    try:
        reply = client.chat("Introduce yourself in one sentence.")
        print(f"  Response : {reply}")
        print("  Status   : PASS")
    except Exception as e:
        print(f"  Status   : FAIL — {e}")

    print("\n[TEST 3] JSON mode...")
    try:
        data = client.chat_json(
            'List 3 programming languages. Format: {"languages": ["a", "b", "c"]}',
            system="Return only valid JSON. No extra text.",
        )
        print(f"  Response : {data}")
        print("  Status   : PASS")
    except Exception as e:
        print(f"  Status   : FAIL — {e}")

    print("\n[TEST 4] Multi-turn conversation...")
    try:
        history = [
            {"role": "system", "content": "You are a helpful assistant. Be brief."},
            {"role": "user", "content": "My name is Tony."},
            {"role": "assistant", "content": "Hello Tony, how can I help you?"},
            {"role": "user", "content": "What is my name?"},
        ]
        reply = client.multi_turn(history)
        print(f"  Response : {reply}")
        print("  Status   : PASS")
    except Exception as e:
        print(f"  Status   : FAIL — {e}")

    print("\n" + "=" * 55)
    print("  All tests complete.")
    print("=" * 55)
