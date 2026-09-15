"""Termux MQTT bridge tests — broker mock, real connection nahi chahiye."""
import base64
import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import termux_control as tc  # noqa: E402


def test_crypto_roundtrip():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(b"s3cr3t").digest())
    f = Fernet(key)
    assert json.loads(f.decrypt(f.encrypt(b'{"a":1}')).decode()) == {"a": 1}
    # Galat secret se decrypt fail hona chahiye
    bad = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"nope").digest()))
    try:
        bad.decrypt(f.encrypt(b"x"))
        raise AssertionError("should have raised")
    except Exception:
        pass
    print("PASS crypto")


def _fake_request_ok(action="battery", result="72%"):
    def _fake(act, prm=None, timeout=0):
        assert act == action
        return {"id": "abc", "ok": True, "result": result}
    return _fake


def test_battery_formats_hindi():
    with patch.object(tc, "_request",
                      side_effect=_fake_request_ok("battery", "72% (DISCHARGING)")):
        out = tc.termux_control({"action": "battery"})
    assert "72%" in out
    print("PASS battery:", out[:60])


def test_no_pair_guard():
    with patch.object(tc, "get_termux_config",
                      return_value={"phone_id": "", "broker": "b",
                                    "port": 1883, "secret": "", "timeout": 60}):
        out = tc.termux_control({"action": "battery"})
    assert "pair" in out.lower()
    print("PASS no-pair guard:", out[:70])


def test_deny_blocks_exec():
    with patch.object(tc, "_request") as m:
        out = tc.termux_control({"action": "exec",
                                 "command": "rm -rf / --no-preserve-root"})
    m.assert_not_called()
    assert "allowed nahi" in out
    print("PASS deny-list")


def test_sms_send_validates():
    out = tc.termux_control({"action": "sms_send", "number": "123",
                             "text": "hi"})
    assert "10 digit" in out
    print("PASS sms validate")


def test_file_pull_saves_b64():
    import tempfile
    blob = base64.b64encode(b"FAKEJPG").decode()
    with patch.object(tc, "_request", return_value={"id": "x", "ok": True, "result": {
            "name": "p.jpg", "data_b64": blob}}):
        dest = str(Path(tempfile.gettempdir()) / "reya_test_pull.jpg")
        out = tc.termux_control({"action": "photo_pull", "path": dest})
    assert dest in out and Path(dest).read_bytes() == b"FAKEJPG"
    Path(dest).unlink()
    print("PASS file pull:", out[:60])


def test_pair_writes_config(tmp_path=None):
    import tempfile
    import unittest.mock as mock
    real_path = tc.CFG_PATH
    with tempfile.TemporaryDirectory() as td:
        with mock.patch.object(tc, "CFG_PATH", Path(td) / "termux.json"):
            out = tc.termux_control({"action": "pair"})
            saved = json.loads((Path(td) / "termux.json").read_text())
    assert saved.get("phone_id", "").startswith("phone-")
    assert len(saved.get("secret", "")) > 20
    assert "PHONE_ID" in out and "SECRET" in out
    assert real_path is not None
    print("PASS pair")


def test_unknown_action_help():
    with patch.object(tc, "_request",
                      side_effect=AssertionError("network nahi chahiye")):
        out = tc.termux_control({"action": "kuchbhi"})
    assert "pair" in out
    print("PASS help text")


def test_recent_uses_nostr_feed(monkeypatch):
    from actions import nostr_link as nx
    monkeypatch.setattr(nx, "_ensure_conns", lambda *a, **k: None)
    nx.reset()
    with nx._EVENTS_LOCK:
        nx._EVENTS.append({"id": "t1", "action": "event", "event": "notification",
                           "title": "TestApp pe msg", "body": "hello-test"})
    out = tc.termux_control({"action": "recent"})
    nx.reset()
    assert "TestApp pe msg" in out and "hello-test" in out, out
    print("PASS recent-nostr-feed")


def test_clear_recents_maps_app_close(monkeypatch):
    from actions import companion_link as cl
    got = {}
    monkeypatch.setattr(cl, "native_enabled", lambda: True)
    monkeypatch.setattr(cl, "request",
                        lambda a, p=None, timeout=60: got.update(action=a) or
                        {"id": "x", "ok": True, "result": "apps band kar diye"})
    out = tc.termux_control({"action": "clear_recents"})
    assert got.get("action") == "app_close", got
    assert "band" in out, out
    print("PASS clear_recents-app_close")


if __name__ == "__main__":
    test_crypto_roundtrip()
    test_battery_formats_hindi()
    test_no_pair_guard()
    test_deny_blocks_exec()
    test_sms_send_validates()
    test_file_pull_saves_b64()
    test_pair_writes_config()
    test_unknown_action_help()
    print("ALL TERMUX TESTS PASS")
