# core/notion_db.py
# REYA ka Notion backend — memory, tasks, notes sab Notion me, laptop pe kuch nahi.
#
# Setup (UI Settings me):
#   1. notion.so/my-integrations → integration + capabilities
#      (Read/Update/Insert content) → token (ntn_…)
#   2. Notion me "REYA" page → Share → integration ko Invite
#   3. Settings me token + page URL daalo → "CONNECT & SETUP" dabao
#   4. Ye module Memory / Tasks / Notes databases khud bana lega.
#
# Config (config/api_keys.json me, baaki keys ke saath):
#   notion_token, notion_parent_page (URL ya ID),
#   notion_memory_db, notion_tasks_db, notion_notes_db (auto-filled)
#
# Koi nayi pip library nahi — sirf requests (pehle se hai).

import json
import re
import sys
import time
from pathlib import Path
from typing import Optional

import requests

NOTION_VERSION = "2022-06-28"
API_BASE = "https://api.notion.com/v1"
TIMEOUT = 20


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"

MEMORY_CATEGORIES = ("identity", "preferences", "projects",
                     "relationships", "wishes", "notes")
TASK_STATUSES = ("Todo", "Doing", "Done")


def _read_config() -> dict:
    try:
        data = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_notion_config() -> dict:
    """{token, parent_page_id, memory_db, tasks_db, notes_db} — missing = ''."""
    d = _read_config()
    return {
        "token": str(d.get("notion_token", "") or "").strip(),
        "parent_page_id": page_id_from_url(str(d.get("notion_parent_page", "") or "")),
        "memory_db": str(d.get("notion_memory_db", "") or "").strip(),
        "tasks_db": str(d.get("notion_tasks_db", "") or "").strip(),
        "notes_db": str(d.get("notion_notes_db", "") or "").strip(),
    }


def save_notion_config(token: str = "", parent_page: str = "",
                       memory_db: str = "", tasks_db: str = "",
                       notes_db: str = "") -> None:
    """Settings se aaye values merge karke api_keys.json me likho."""
    try:
        data = json.loads(API_CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    if token:
        data["notion_token"] = token.strip()
    if parent_page:
        data["notion_parent_page"] = parent_page.strip()
    if memory_db:
        data["notion_memory_db"] = memory_db.strip()
    if tasks_db:
        data["notion_tasks_db"] = tasks_db.strip()
    if notes_db:
        data["notion_notes_db"] = notes_db.strip()
    API_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    API_CONFIG_PATH.write_text(json.dumps(data, indent=4, ensure_ascii=False),
                               encoding="utf-8")


def page_id_from_url(url_or_id: str) -> str:
    """Notion page URL ya raw ID → 8-4-4-4-12 ID. Galat input → ''."""
    s = (url_or_id or "").strip()
    if not s:
        return ""
    # Query/fragment hatao (?pvs=4 wali poonchh ID me na ghuse)
    base = re.split(r"[?#]", s, maxsplit=1)[0].rstrip("/")
    # Raw ID (dashes ke saath) → jaisi hai waisi
    if re.match(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        base, re.I,
    ):
        return base
    # Notion URL: ID hamesha aakhir me, '-' ya '/' ke baad 32 hex
    # (title me hex letters ho sakte hain — e.g. "REYA" ka 'a')
    m = re.search(r"[-/]([0-9a-f]{32})$", base, re.I)
    if m:
        h = m.group(1).lower()
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    # Bina-dash paste kiya hua seedha ID
    t = base.replace("-", "")
    if re.fullmatch(r"[0-9a-f]{32}", t, re.I):
        h = t.lower()
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"
    return ""


def configured() -> tuple[bool, str]:
    """(ok, reason) — token + parent page + 3 DBs sab hain ya nahi."""
    c = get_notion_config()
    if not c["token"]:
        return False, "Notion token missing — Settings me daalo."
    if not c["parent_page_id"]:
        return False, "Notion parent page URL missing — Settings me REYA page ka link daalo."
    missing = [k for k in ("memory_db", "tasks_db", "notes_db") if not c[k]]
    if missing:
        return False, ("Databases bani nahi — Settings me CONNECT & SETUP dabao. "
                       f"Missing: {', '.join(missing)}")
    return True, "Notion connected."


class NClient:
    """Thin Notion REST client. Sirf zaroori calls, retry minimal."""

    def __init__(self, token: str = ""):
        cfg = get_notion_config()
        self.token = (token or "").strip() or cfg["token"]
        if not self.token:
            raise RuntimeError("Notion token set nahi — Settings me daalo.")

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        }

    def _req(self, method: str, path: str, payload: Optional[dict] = None,
             timeout: int = TIMEOUT) -> dict:
        url = API_BASE + path
        last_err = ""
        for attempt in (1, 2):
            try:
                r = requests.request(method, url, headers=self._headers(),
                                     json=payload, timeout=timeout)
                if r.status_code in (200, 201):
                    try:
                        return r.json()
                    except Exception:
                        return {}
                last_err = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code in (400, 401, 403, 404):
                    break
            except Exception as e:
                last_err = str(e)[:150]
            time.sleep(1)
        raise RuntimeError(f"Notion API fail ({method} {path}): {last_err}. "
                           "Token/page share check karo.")

    # ── databases ──
    def create_database(self, parent_page_id: str, title: str,
                        properties: dict) -> str:
        data = self._req("POST", "/databases", {
            "parent": {"type": "page_id", "page_id": parent_page_id},
            "title": [{"type": "text", "text": {"content": title}}],
            "properties": properties,
        })
        return str(data.get("id", ""))

    def query(self, db_id: str, db_filter: Optional[dict] = None,
              sorts: Optional[list] = None, page_size: int = 25) -> list[dict]:
        payload: dict = {"page_size": max(1, min(100, page_size))}
        if db_filter:
            payload["filter"] = db_filter
        if sorts:
            payload["sorts"] = sorts
        out: list[dict] = []
        cursor = None
        while True:
            if cursor:
                payload["start_cursor"] = cursor
            data = self._req("POST", f"/databases/{db_id}/query", payload)
            out.extend(data.get("results", []))
            if not data.get("has_more") or len(out) >= 100:
                break
            cursor = data.get("next_cursor")
        return out

    # ── pages ──
    def create_page(self, db_id: str, properties: dict,
                    children: Optional[list] = None) -> str:
        payload: dict = {
            "parent": {"database_id": db_id},
            "properties": properties,
        }
        if children:
            payload["children"] = children
        data = self._req("POST", "/pages", payload)
        return str(data.get("id", ""))

    def update_page(self, page_id: str, properties: dict) -> None:
        self._req("PATCH", f"/pages/{page_id}", {"properties": properties})

    def archive_page(self, page_id: str) -> None:
        self._req("PATCH", f"/pages/{page_id}", {"archived": True})

    def append_blocks(self, page_id: str, children: list) -> None:
        for i in range(0, len(children), 50):
            self._req("PATCH", f"/blocks/{page_id}/children",
                      {"children": children[i:i + 50]})

    def search(self, query: str, page_size: int = 10) -> list[dict]:
        data = self._req("POST", "/search", {
            "query": query, "page_size": max(1, min(50, page_size)),
        })
        return data.get("results", [])


# ── property helpers (Notion ke verbose JSON ko chhota rakho) ──
def _title(text: str) -> dict:
    return {"title": [{"type": "text", "text": {"content": (text or "")[:200]}}]}


def _rich(text: str) -> dict:
    return {"rich_text": [{"type": "text", "text": {"content": (text or "")[:2000]}}]}


def _select(name: str) -> dict:
    return {"select": {"name": name}}


def _date(iso: str) -> dict:
    return {"date": {"start": iso} if iso else None}


def _prop_text(prop: dict) -> str:
    """title/rich_text property → plain string."""
    if not isinstance(prop, dict):
        return ""
    t = prop.get("type")
    if t == "title":
        arr = prop.get("title", [])
    elif t == "rich_text":
        arr = prop.get("rich_text", [])
    else:
        return ""
    return "".join(a.get("plain_text", "") for a in arr if isinstance(a, dict))


def _prop_select(prop: dict) -> str:
    try:
        return str((prop.get("select") or {}).get("name", "") or "")
    except Exception:
        return ""


def _prop_date(prop: dict) -> str:
    try:
        return str((prop.get("date") or {}).get("start", "") or "")
    except Exception:
        return ""


def text_blocks(text: str, chunk: int = 1900) -> list[dict]:
    """Lamba content → paragraph blocks (2000-char limit ke hisab se)."""
    text = (text or "").strip()
    if not text:
        return []
    out = []
    for para in text.split("\n"):
        para = para.strip()
        if not para:
            continue
        for i in range(0, len(para), chunk):
            out.append({
                "object": "block",
                "type": "paragraph",
                "paragraph": {"rich_text": [{
                    "type": "text",
                    "text": {"content": para[i:i + chunk]},
                }]},
            })
    return out or [{
        "object": "block", "type": "paragraph",
        "paragraph": {"rich_text": []},
    }]


MEMORY_PROPS = {
    "Key": {"title": {}},
    "Category": {"select": {"options": [
        {"name": c, "color": "default"} for c in MEMORY_CATEGORIES]}},
    "Value": {"rich_text": {}},
    "Updated": {"date": {}},
}
TASKS_PROPS = {
    "Task": {"title": {}},
    "Status": {"select": {"options": [
        {"name": "Todo", "color": "red"},
        {"name": "Doing", "color": "yellow"},
        {"name": "Done", "color": "green"}]}},
    "Due": {"date": {}},
    "Priority": {"select": {"options": [
        {"name": "low", "color": "gray"},
        {"name": "normal", "color": "blue"},
        {"name": "high", "color": "red"}]}},
}
NOTES_PROPS = {
    "Title": {"title": {}},
    "Tags": {"multi_select": {"options": []}},
    "Source": {"url": {}},
    "Created": {"created_time": {}},
}


def ensure_databases(token: str = "", parent_page: str = "") -> dict:
    """Parent REYA page ke andar Memory/Tasks/Notes DBs banao (jo missing ho).
    IDs config me save karo. Returns {memory_db, tasks_db, notes_db}."""
    cfg = get_notion_config()
    tok = (token or "").strip() or cfg["token"]
    parent = page_id_from_url(parent_page) or cfg["parent_page_id"]
    if not tok:
        raise RuntimeError("Notion token missing — Settings me daalo.")
    if not parent:
        raise RuntimeError("Parent page URL missing — Settings me REYA page ka link daalo.")
    client = NClient(tok)
    # Parent reachable hai? (share bhool gaye to yahi fail hoga, saaf error)
    client._req("GET", f"/pages/{parent}")
    made: dict = {}
    for key, title, props in (
        ("memory_db", "REYA Memory", MEMORY_PROPS),
        ("tasks_db", "REYA Tasks", TASKS_PROPS),
        ("notes_db", "REYA Notes", NOTES_PROPS),
    ):
        if cfg[key]:
            made[key] = cfg[key]
            continue
        db_id = client.create_database(parent, title, props)
        if not db_id:
            raise RuntimeError(f"'{title}' database nahi bani.")
        made[key] = db_id
    save_notion_config(memory_db=made["memory_db"], tasks_db=made["tasks_db"],
                       notes_db=made["notes_db"])
    return made


def migrate_local_memory() -> dict:
    """memory/long_term.json → Notion Memory DB (one-time shift)."""
    from datetime import datetime  # lazy: import cost zero
    ok, reason = configured()
    if not ok:
        raise RuntimeError(reason)
    mem_path = BASE_DIR / "memory" / "long_term.json"
    if not mem_path.exists():
        return {"pushed": 0, "note": "local memory file nahi mili — kuch migrate nahi hua."}
    data = json.loads(mem_path.read_text(encoding="utf-8"))
    cfg = get_notion_config()
    client = NClient()
    today = datetime.now().strftime("%Y-%m-%d")
    pushed = skipped = 0
    for cat, items in (data or {}).items():
        if cat not in MEMORY_CATEGORIES or not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = entry.get("value") if isinstance(entry, dict) else entry
            if not val:
                skipped += 1
                continue
            # Duplicate na bane: same Key ho to update karo
            existing = client.query(cfg["memory_db"], {
                "property": "Key", "title": {"equals": str(key)}},
                page_size=1)
            props = {"Key": _title(str(key)),
                     "Category": _select(cat),
                     "Value": _rich(str(val)[:380]),
                     "Updated": _date(entry.get("updated", today)
                                      if isinstance(entry, dict) else today)}
            if existing:
                client.update_page(existing[0]["id"], props)
            else:
                client.create_page(cfg["memory_db"], props)
            pushed += 1
    return {"pushed": pushed, "skipped": skipped}


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    import argparse
    ap = argparse.ArgumentParser(description="REYA Notion setup + migration")
    ap.add_argument("--setup", action="store_true",
                    help="Missing databases banao (token+page Settings/config me hona chahiye)")
    ap.add_argument("--status", action="store_true", help="Connection status dikhao")
    ap.add_argument("--migrate", action="store_true",
                    help="Local memory/long_term.json → Notion (one-time)")
    args = ap.parse_args()
    if args.status:
        ok, reason = configured()
        print(("✅ " if ok else "❌ ") + reason)
        print(json.dumps(get_notion_config(), indent=2))
    elif args.setup:
        print(json.dumps(ensure_databases(), indent=2))
        print("✅ Databases ready.")
    elif args.migrate:
        print(json.dumps(migrate_local_memory(), indent=2))
        print("✅ Migration done.")
    else:
        ap.print_help()
