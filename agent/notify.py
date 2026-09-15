"""Background-task webhook for the live voice model.

Problem: slow agents (agent_task, phone_agent, dev_agent) either block the
live conversation while they run, or finish silently so the model never
learns the result.

Solution: run them on background threads, push results into a thread-safe
queue, and let MomoLive's async pump deliver each item into the live
session — but only when the model is NOT speaking (else it waits and
announces automatically right after speech ends).

Only stdlib here, so unit tests stay dependency-free.
"""

import threading
import time
import traceback

MAX_QUEUE = 10
MAX_BODY_LEN = 600
MAX_SEND_RETRIES = 3


class NotifyCenter:
    """Thread-safe FIFO of (title, body, ts, tries). Delivery policy lives
    in MomoLive._notify_pump; this is just the queue."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: list[dict] = []

    def push(self, title: str, body: str) -> int:
        body = str(body or "")[:MAX_BODY_LEN]
        with self._lock:
            self._items.append({
                "title": str(title or "update")[:60],
                "body": body,
                "ts": time.time(),
                "tries": 0,
            })
            while len(self._items) > MAX_QUEUE:
                self._items.pop(0)
            return len(self._items)

    def peek(self) -> dict | None:
        with self._lock:
            return dict(self._items[0]) if self._items else None

    def pop(self) -> dict | None:
        with self._lock:
            return self._items.pop(0) if self._items else None

    def requeue_front(self, item: dict) -> bool:
        """Put back after a failed send. Returns False if it should be dropped."""
        with self._lock:
            item = dict(item)
            item["tries"] = int(item.get("tries", 0)) + 1
            if item["tries"] > MAX_SEND_RETRIES:
                return False
            self._items.insert(0, item)
            return True

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_center = NotifyCenter()


def get_notify_center() -> NotifyCenter:
    return _center


def format_notification(title: str, body: str) -> str:
    return (
        f"[BACKGROUND {title} — a background agent just finished. "
        f"Announce this to the user briefly (1-2 sentences), then continue "
        f"the conversation.]\n{body}"
    )


def run_background(label: str, goal: str, fn, center=None, log=None):
    """Run fn() on a daemon thread; push its result to the notify queue.

    Returns the Thread (so tests can .join() it; callers may ignore it).
    Never raises — failures are delivered as notifications too.
    """
    c = get_notify_center() if center is None else center

    def _job():
        try:
            res = fn()
        except Exception as e:
            traceback.print_exc()
            res = f"failed: {e}"
        try:
            c.push(label, f"{goal} → {res}")
            if log:
                log(f"[bg] {label} done: {str(res)[:70]}")
        except Exception:
            pass

    t = threading.Thread(target=_job, daemon=True, name=f"bg-{label}")
    t.start()
    return t
