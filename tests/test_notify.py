"""Tests for background-agent webhook (agent/notify.py + task_queue callbacks).

Dependency-free: only stdlib + agent.notify / agent.task_queue (both stdlib-only
at import time). Run:  py tests/test_notify.py   (or pytest)
"""

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.notify import (
    NotifyCenter, format_notification, run_background,
    MAX_QUEUE, MAX_BODY_LEN,
)
from agent.task_queue import TaskQueue, TaskPriority


def t_queue_order_and_cap():
    c = NotifyCenter()
    for i in range(MAX_QUEUE + 3):
        c.push(f"t{i}", f"body{i}")
    assert len(c) == MAX_QUEUE, f"cap failed: {len(c)}"
    first = c.pop()
    assert first["title"] == "t3", f"oldest-drop failed: {first['title']}"
    # FIFO order for the rest
    titles = [c.pop()["title"] for _ in range(len(c))]
    assert titles == [f"t{i}" for i in range(4, MAX_QUEUE + 3)], titles
    assert c.pop() is None and c.peek() is None
    print("ok: queue order + cap")


def t_body_truncation():
    c = NotifyCenter()
    c.push("x", "A" * (MAX_BODY_LEN + 500))
    assert len(c.peek()["body"]) == MAX_BODY_LEN
    print("ok: body truncation")


def t_requeue_drop():
    c = NotifyCenter()
    c.push("r", "retry-me")
    item = c.pop()
    for _ in range(10):
        kept = c.requeue_front(item)
        item = c.pop()
        if not kept:
            break
    assert len(c) == 0, "poison message was not dropped"
    print("ok: requeue + poison drop")


def t_format():
    msg = format_notification("agent_task", "goal → done")
    assert "BACKGROUND" in msg and "goal → done" in msg
    print("ok: format_notification")


def t_run_background_success():
    c = NotifyCenter()
    logged = []
    th = run_background("lbl", "my-goal", lambda: "the-result",
                        center=c, log=logged.append)
    th.join(timeout=5)
    assert not th.is_alive(), "background thread hung"
    item = c.pop()
    assert item and item["title"] == "lbl" and "the-result" in item["body"], item
    assert logged and "lbl" in logged[0]
    print("ok: run_background success")


def t_run_background_failure_never_raises():
    c = NotifyCenter()

    def boom():
        raise RuntimeError("kaboom")

    th = run_background("lbl", "g", boom, center=c)
    th.join(timeout=5)
    item = c.pop()
    assert item and "failed" in item["body"] and "kaboom" in item["body"], item
    print("ok: run_background failure delivered, no raise")


class _StubExecutor:
    """Stand-in for AgentExecutor — no google/planner imports."""

    def __init__(self, result="stub-done", fail=False):
        self.result = result
        self.fail = fail
        self.calls = []

    def execute(self, goal, speak=None, cancel_flag=None):
        self.calls.append(goal)
        if speak:
            speak("progress-msg")
        if self.fail:
            raise RuntimeError("stub-boom")
        return self.result


def _wait_for(cond, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def t_queue_on_complete():
    from agent import notify as notify_mod
    q = TaskQueue(max_concurrent=2)
    q._executor = _StubExecutor(result="task-result-123")
    q.start()
    try:
        got = {}

        def on_complete(tid, res):
            notify_mod.get_notify_center().push("agent_task", f"g → {res}")
            got["res"] = res

        tid = q.submit("do-stuff", TaskPriority.NORMAL,
                       speak=lambda m: None, on_complete=on_complete)
        assert _wait_for(lambda: "res" in got), "on_complete never fired"
        assert got["res"] == "task-result-123", got
        st = q.get_status(tid)
        assert st["status"] == "completed", st
        print("ok: task_queue on_complete + notify")
    finally:
        q.stop()
        notify_mod.get_notify_center().clear()


def t_queue_on_error():
    q = TaskQueue(max_concurrent=2)
    q._executor = _StubExecutor(fail=True)
    q.start()
    try:
        got = {}
        tid = q.submit("bad-task", TaskPriority.NORMAL,
                       on_error=lambda t, e: got.setdefault("err", e))
        assert _wait_for(lambda: "err" in got), "on_error never fired"
        assert "stub-boom" in got["err"], got
        st = q.get_status(tid)
        assert st["status"] == "failed", st
        print("ok: task_queue on_error")
    finally:
        q.stop()


def t_parallel_tasks_dont_block():
    """Two tasks must overlap in time (parallel), not run serially."""
    q = TaskQueue(max_concurrent=2)

    class Slow:
        def execute(self, goal, speak=None, cancel_flag=None):
            time.sleep(0.6)
            return goal

    q._executor = Slow()
    q.start()
    try:
        done = []
        t0 = time.time()
        q.submit("a", on_complete=lambda t, r: done.append(r))
        q.submit("b", on_complete=lambda t, r: done.append(r))
        assert _wait_for(lambda: len(done) == 2, timeout=10), done
        dt = time.time() - t0
        assert dt < 1.1, f"tasks ran serially? took {dt:.2f}s"
        print(f"ok: parallel tasks ({dt:.2f}s for 2x0.6s tasks)")
    finally:
        q.stop()


if __name__ == "__main__":
    t_queue_order_and_cap()
    t_body_truncation()
    t_requeue_drop()
    t_format()
    t_run_background_success()
    t_run_background_failure_never_raises()
    t_queue_on_complete()
    t_queue_on_error()
    t_parallel_tasks_dont_block()
    print("\nALL NOTIFY TESTS PASSED ✅")
