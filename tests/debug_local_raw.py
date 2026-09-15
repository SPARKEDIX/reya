"""Debug: raw llama-server response shape for LFM2.5."""
import json
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import local_llm  # noqa: E402

local_llm.ensure_started()
r = requests.post(
    f"{local_llm.BASE_URL}/chat/completions",
    json={
        "model": "local-lfm",
        "messages": [
            {"role": "system", "content": "Reply with ONLY one JSON object."},
            {"role": "user", "content": 'Say {"ok": true} and nothing else.'},
        ],
        "max_tokens": 256,
        "temperature": 0.1,
        "stream": False,
    },
    timeout=300,
)
print("HTTP:", r.status_code)
data = r.json()
msg = data["choices"][0]["message"]
print("KEYS:", list(msg.keys()))
for k, v in msg.items():
    s = str(v)
    print(f"--- {k} ({len(s)} chars) ---")
    print(s[:1500])
local_llm.stop()
