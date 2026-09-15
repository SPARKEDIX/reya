"""Local LLM smoke test — LFM2.5 server start + phone-style JSON decision."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.local_llm import available, chat_json, status, stop  # noqa: E402

SYS = (
    "You operate an Android phone. Reply with ONLY one JSON object: "
    '{"action": "tap"|"done"|"fail", "id": <element number>, '
    '"note": "2-4 words", "result": "summary for done/fail"}. '
    "Never invent element ids."
)
PROMPT = (
    "GOAL: WhatsApp kholo\nSTEP: 1/12\nHISTORY (last actions):\n(start)\n"
    "SCREEN ELEMENTS (* = tappable):\n"
    '[1] *ImageView "Search" (500,150)\n'
    '[2] *TextView "WhatsApp" (200,400)\n'
    '[3] *TextView "Settings" (200,600)'
)


def main() -> int:
    print("available:", available())
    assert available(), "model/bin missing"
    t0 = time.time()
    try:
        d = chat_json(PROMPT, system=SYS, max_tokens=256)
    finally:
        dt = time.time() - t0
    print("RESULT:", json.dumps(d))
    print(f"TIME: {dt:.1f}s (isme model load bhi shamil hai)")
    assert isinstance(d, dict) and d.get("action") in (
        "tap", "type", "swipe", "key", "open_url", "shell", "done", "fail",
    ), f"bad action: {d}"
    if d.get("action") == "tap":
        assert d.get("id") == 2, f"galat element tap kiya: {d} (WhatsApp=2 hona chahiye)"
    print("status:", status())
    stop()
    print("SMOKE PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
