# actions/notion_control.py
# REYA Notion tool — memory / tasks / notes sab Notion me.
#
# Voice examples:
#   "notion me yaad rakh mera bhai rahul hai" → remember
#   "notion se meri pasand bata"              → recall
#   "notion me task add kar doodh laana kal"  → add_task
#   "mere tasks bata"                          → list_tasks
#   "doodh wala task done kar"                 → done_task
#   "ye research notion me save kar"           → save_note
#
# Token + parent page Settings me dalte hain (UI → NOTION section).
# Kuch set nahi ho to saaf Hindi me batata hai, crash nahi karta.

import re
import threading
from datetime import datetime

from core.notion_db import (
    NClient, configured, ensure_databases, get_notion_config,
    text_blocks, _title, _rich, _select, _date,
    _prop_text, _prop_select, _prop_date,
    MEMORY_CATEGORIES, TASK_STATUSES,
)


def _need() -> tuple:
    """(ok, client|errmsg)."""
    ok, reason = configured()
    if not ok:
        return False, (reason + " Token + page URL Settings (NOTION) me daalo, sir.")
    try:
        return True, NClient()
    except Exception as e:
        return False, f"Notion connect nahi hua, sir: {e}"


def _log(player, msg: str):
    print(f"[notion] {msg[:120]}")
    if player:
        try:
            player.write_log(f"[notion] {msg[:70]}")
        except Exception:
            pass


# ── memory ──
def _mem_upsert(client: NClient, db: str, category: str, key: str,
                value: str) -> None:
    today = datetime.now().strftime("%Y-%m-%d")
    props = {"Key": _title(key), "Category": _select(category),
             "Value": _rich(value[:380]), "Updated": _date(today)}
    existing = client.query(db, {"property": "Key",
                                 "title": {"equals": key}}, page_size=1)
    if existing:
        client.update_page(existing[0]["id"], props)
    else:
        client.create_page(db, props)


def _mem_all(client: NClient, db: str) -> list[dict]:
    rows = client.query(db, sorts=[{"property": "Updated",
                                    "direction": "descending"}],
                        page_size=100)
    out = []
    for r in rows:
        p = r.get("properties", {})
        out.append({"id": r.get("id", ""),
                    "key": _prop_text(p.get("Key", {})),
                    "category": _prop_select(p.get("Category", {})) or "notes",
                    "value": _prop_text(p.get("Value", {})),
                    "updated": _prop_date(p.get("Updated", {}))})
    return out


# ── tasks ──
def _task_add(client: NClient, db: str, title: str, due: str,
              priority: str) -> None:
    if priority not in ("low", "normal", "high"):
        priority = "normal"
    client.create_page(db, {"Task": _title(title),
                            "Status": _select("Todo"),
                            "Due": _date(due),
                            "Priority": _select(priority)})


def _task_find(client: NClient, db: str, title: str) -> list[dict]:
    return client.query(db, {"property": "Task",
                             "title": {"contains": title}}, page_size=10)


# ── main entry ──
def notion_control(parameters: dict = None, response=None, player=None,
                   session_memory=None) -> str:
    params = (parameters or {})
    action = str(params.get("action", "") or "").strip().lower()
    _log(player, f"action={action}")

    if action in ("setup", "connect", "init"):
        try:
            made = ensure_databases()
            return ("Notion setup ho gaya, sir — Memory, Tasks, Notes "
                    "databases ready hain.")
        except Exception as e:
            return f"Setup fail, sir: {e}"

    if action == "status":
        ok, reason = configured()
        return ("Notion connected hai, sir." if ok
                else f"Notion set nahi, sir: {reason}")

    ok, client = _need()
    if not ok:
        return client  # errmsg
    cfg = get_notion_config()

    try:
        # ── remember ──
        if action == "remember":
            category = str(params.get("category", "notes") or "notes").lower()
            if category not in MEMORY_CATEGORIES:
                category = "notes"
            key = str(params.get("key", "") or "").strip().replace(" ", "_")[:80]
            value = str(params.get("value", "") or "").strip()
            if not key or not value:
                return "Kya yaad rakhu, sir? Naam aur baat dono chahiye."
            _mem_upsert(client, cfg["memory_db"], category, key, value)
            return f"Notion me yaad kar liya, sir: {key}."

        # ── forget ──
        if action == "forget":
            key = str(params.get("key", "") or "").strip()
            if not key:
                return "Kya bhoolu, sir? Naam batao."
            rows = client.query(cfg["memory_db"], {"property": "Key",
                                                   "title": {"contains": key}},
                                page_size=5)
            if not rows:
                return f"Notion me '{key}' mila nahi, sir."
            for r in rows:
                client.archive_page(r["id"])
            return f"Bhool gaya, sir — {len(rows)} entry hatayi."

        # ── recall ──
        if action == "recall":
            q = str(params.get("query", "") or "").strip().lower()
            entries = _mem_all(client, cfg["memory_db"])
            if not entries:
                return "Notion memory khaali hai, sir — pehle kuch yaad karwao."
            if q:
                words = [w for w in re.split(r"\W+", q) if len(w) > 2]
                hit = [e for e in entries
                       if any(w in (e["key"] + " " + e["value"]).lower()
                              for w in words)]
                entries = hit or entries[:5]
            lines = [f"{e['key'].replace('_', ' ')}: {e['value']}"
                     for e in entries[:8]]
            return "Notion me ye yaad hai, sir — " + " | ".join(lines)

        # ── add_task ──
        if action == "add_task":
            title = str(params.get("title", "") or "").strip()
            if not title:
                return "Kaunsa task, sir? Naam batao."
            due = str(params.get("due", "") or "").strip()
            if due and not re.match(r"^\d{4}-\d{2}-\d{2}$", due):
                due = ""  # galat format ho to bina date ke rakho
            _task_add(client, cfg["tasks_db"], title, due,
                      str(params.get("priority", "normal") or "normal").lower())
            return (f"Task Notion me daal diya, sir: {title}"
                    + (f" ({due})" if due else ""))

        # ── list_tasks ──
        if action == "list_tasks":
            st = str(params.get("status", "") or "").strip().capitalize()
            filt = ({"property": "Status", "select": {"equals": st}}
                    if st in TASK_STATUSES else None)
            rows = client.query(cfg["tasks_db"], filt, page_size=15)
            if not rows:
                return "Koi task nahi mila, sir — list khaali hai."
            lines = []
            for r in rows:
                p = r.get("properties", {})
                t = _prop_text(p.get("Task", {}))
                s = _prop_select(p.get("Status", {}))
                d = _prop_date(p.get("Due", {}))
                lines.append(f"{t} [{s}]" + (f" ({d})" if d else ""))
            return "Tasks, sir — " + " | ".join(lines)

        # ── done_task ──
        if action == "done_task":
            title = str(params.get("title", "") or "").strip()
            if not title:
                return "Kaunsa task done karu, sir?"
            rows = _task_find(client, cfg["tasks_db"], title)
            if not rows:
                return f"'{title}' naam ka task mila nahi, sir."
            for r in rows[:3]:
                client.update_page(r["id"], {"Status": _select("Done")})
            return f"Done kar diya, sir: {title}."

        # ── save_note ──
        if action == "save_note":
            title = str(params.get("title", "") or "").strip() or "Note"
            content = str(params.get("content", "") or "").strip()
            if not content:
                return "Note me likhu kya, sir? Content khaali hai."
            tags = [t.strip() for t in
                    str(params.get("tags", "") or "").replace(",", " ").split()
                    if t.strip()][:5]
            props = {"Title": _title(title[:150]),
                     "Source": {"url": str(params.get("source", "") or "") or None}}
            if tags:
                props["Tags"] = {"multi_select": [{"name": t[:30]} for t in tags]}
            pid = client.create_page(cfg["notes_db"], props)
            blocks = text_blocks(content)
            if blocks:
                client.append_blocks(pid, blocks)
            return f"Notion me note save ho gaya, sir: {title}."

        # ── search_notes / read_note ──
        if action in ("search_notes", "search", "read_note", "read"):
            q = (str(params.get("query", "") or "").strip()
                 or str(params.get("title", "") or "").strip())
            if not q:
                return "Kya dhoondhu Notion me, sir?"
            rows = client.search(q, page_size=5)
            if not rows:
                return f"Notion me '{q}' kuch nahi mila, sir."
            out = []
            for r in rows:
                p = r.get("properties", {})
                for k in ("Title", "Task", "Key"):
                    t = _prop_text(p.get(k, {}))
                    if t:
                        out.append(t)
                        break
            return ("Mila, sir — " + " | ".join(out[:5])) if out \
                else "Kuch pages mile par naam padh nahi paya, sir."

        # ── journal ──
        if action == "journal":
            text = str(params.get("text", "") or "").strip()
            if not text:
                return "Journal me likhu kya, sir?"
            title = "Journal " + datetime.now().strftime("%Y-%m-%d")
            pid = client.create_page(
                cfg["notes_db"],
                {"Title": _title(title),
                 "Tags": {"multi_select": [{"name": "journal"}]}})
            client.append_blocks(pid, text_blocks(
                datetime.now().strftime("%H:%M") + " — " + text))
            return "Journal likh diya, sir."

        return ("Notion action samajh nahi aaya, sir. remember / recall / "
                "add_task / list_tasks / done_task / save_note / search batao.")
    except Exception as e:
        return f"Notion me dikkat aayi, sir: {str(e)[:150]}"


def notion_push_memory_async(entries: dict) -> None:
    """memory_manager se background push — awaaz me delay na ho."""
    def _run():
        try:
            ok, client = _need()
            if not ok:
                return
            cfg = get_notion_config()
            for cat, items in (entries or {}).items():
                if cat not in MEMORY_CATEGORIES or not isinstance(items, dict):
                    continue
                for key, entry in items.items():
                    val = entry.get("value") if isinstance(entry, dict) else entry
                    if not val:
                        continue
                    try:
                        _mem_upsert(client, cfg["memory_db"], cat,
                                    str(key), str(val))
                    except Exception:
                        pass
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


def notion_add_task_async(title: str, due: str = "",
                          priority: str = "normal") -> None:
    """reminder se background entry — alarm local, hisaab Notion me."""
    def _run():
        try:
            ok, client = _need()
            if not ok:
                return
            _task_add(client, get_notion_config()["tasks_db"],
                      title, due, priority)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()
