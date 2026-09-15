"""Termux events tests — broker mock, real connection nahi chahiye."""
import sys
import threading
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import termux_events as te  # noqa: E402


class _FakeCenter:
    def __init__(self):
        self.pushed = []

    def push(self, title, body):
        self.pushed.append((title, body))
        return len(self.pushed)


def _reset():
    with te._lock:
        te.RECENT.clear()
        te._started = False


def test_handle_event_routes_to_notify_and_buffer():
    _reset()
    fake = _FakeCenter()
    with patch("agent.notify.get_notify_center", return_value=fake):
        ok = te._handle_event({"type": "call_missed", "title": "Missed call",
                               "body": "Papa ki missed call aayi.", "ts": 1})
    assert ok is True
    assert len(te.get_recent()) == 1
    assert fake.pushed and "Missed call" in fake.pushed[0][0]
    print("PASS route:", fake.pushed[0][0][:50])


def test_handle_event_ignores_garbage():
    _reset()
    fake = _FakeCenter()
    with patch("agent.notify.get_notify_center", return_value=fake):
        assert te._handle_event({}) is False
        assert te._handle_event({"title": "x"}) is False
        assert te._handle_event("nope") is False
    assert te.get_recent() == [] and fake.pushed == []
    print("PASS garbage ignored")


def test_recent_newest_first_and_capped():
    _reset()
    fake = _FakeCenter()
    with patch("agent.notify.get_notify_center", return_value=fake):
        with patch.object(te, "_journal", return_value=None):
            for i in range(35):
                te._handle_event({"type": "sms", "title": f"T{i}",
                                  "body": "b", "ts": i})
    items = te.get_recent(50)
    assert len(items) == te.RECENT_MAX
    assert items[0]["title"] == "T34"
    print("PASS recent order+cap")


def test_start_listener_idempotent_offline():
    _reset()
    empty = {"phone_id": "", "broker": "b", "port": 1883,
             "secret": "", "timeout": 60}
    with patch("actions.termux_control.get_termux_config",
               return_value=empty):
        assert te.start_listener() is True
        assert te.start_listener() is True
    print("PASS idempotent (background thread retry mode me)")


if __name__ == "__main__":
    test_handle_event_routes_to_notify_and_buffer()
    test_handle_event_ignores_garbage()
    test_recent_newest_first_and_capped()
    test_start_listener_idempotent_offline()
    print("ALL TX-EVENTS TESTS PASS")
