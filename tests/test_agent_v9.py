"""Agent v9 chain tests — phone file PC pe import, companion mock.

NOTE (v12+): unlock app ke ANDAR hota hai (svcDo → ensureUnlocked), isliye
agent seedha open_app/close_app/tap bhejta hai — "unlock-first" assertions
v11-era ke hain, yahan v12+ behavior assert hota hai (live-verified).
"""
import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _load():
    spec = importlib.util.spec_from_file_location(
        "agentv9", str(Path(__file__).resolve().parent.parent
                       / "termux" / "reya-mqtt-agent.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_open_unlocks_first():
    mod = _load()
    calls = []

    def _fake(op, prm=None, timeout=25):
        calls.append(op)
        return "ok-" + op

    with patch.object(mod, "_companion_send", side_effect=_fake):
        out = mod.h_app_open({"package": "com.x.y"})
    # v12+: unlock app ke andar (ensureUnlocked) — agent seedha open_app bhejta hai
    assert calls == ["open_app"], calls
    assert out == "ok-open_app"
    print("PASS direct open_app (unlock app-ke-andar)")


def test_open_aborts_when_unlock_fails():
    mod = _load()

    def _fake(op, prm=None, timeout=25):
        if op == "open_app":
            raise RuntimeError("PIN app me set nahi")
        return "ok"

    with patch.object(mod, "_companion_send", side_effect=_fake):
        try:
            mod.h_app_open({"package": "com.x.y"})
            raise AssertionError("rukna chahiye tha")
        except RuntimeError as e:
            assert "PIN app me set nahi" in str(e)
    print("PASS unlock-fail aborts open")


def test_open_empty_asks_name_not_package():
    mod = _load()
    with patch.object(mod, "_companion_send",
                      side_effect=AssertionError("call nahi hona chahiye")):
        try:
            mod.h_app_open({})
            raise AssertionError("rukna chahiye tha")
        except RuntimeError as e:
            assert "naam do" in str(e).lower()
            assert "package ya url" not in str(e).lower()
    print("PASS no package-begging")


def test_close_and_ui_unlock_first():
    mod = _load()
    calls = []

    def _fake(op, prm=None, timeout=25):
        calls.append(op)
        return "ok"

    with patch.object(mod, "_companion_send", side_effect=_fake):
        mod.h_app_close({})
        assert calls == ["close_app"], calls
        calls.clear()
        mod.h_ui({"op": "tap", "x": 1, "y": 2})
        assert calls == ["tap"], calls
    print("PASS close/ui direct (unlock app-ke-andar)")


def test_uscreen_shot_still_dict():
    mod = _load()

    def _fake(op, prm=None, timeout=25):
        assert op in ("unlock", "screenshot")
        if op == "screenshot":
            return "Photo ho gayi. screenshot: REYA-shot-123.png"
        return "pehle se khula hai"

    with patch.object(mod, "_companion_send", side_effect=_fake):
        with patch.object(mod, "_b64_file",
                          return_value={"name": "s.png", "data_b64": "AA"}):
            out = mod.h_uscreen({"op": "shot"})
    assert out["data_b64"] == "AA"
    print("PASS shot dict intact")


if __name__ == "__main__":
    test_open_unlocks_first()
    test_open_aborts_when_unlock_fails()
    test_open_empty_asks_name_not_package()
    test_close_and_ui_unlock_first()
    test_uscreen_shot_still_dict()
    print("ALL AGENT V9 TESTS PASS")
