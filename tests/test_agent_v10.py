"""Agent v10 tests — unlock app ke andar, agent single-send."""
import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _load():
    spec = importlib.util.spec_from_file_location(
        "agentv10", str(Path(__file__).resolve().parent.parent
                        / "termux" / "reya-mqtt-agent.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_open_single_send():
    mod = _load()
    calls = []

    def _fake(op, prm=None, timeout=25):
        calls.append(op)
        return "ok-" + op

    with patch.object(mod, "_companion_send", side_effect=_fake):
        out = mod.h_app_open({"package": "com.x.y"})
    assert calls == ["open_app"], calls  # unlock app ke andar, yahan nahi
    assert out == "ok-open_app"
    print("PASS single-send open")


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


def test_close_single_send():
    mod = _load()
    calls = []

    def _fake(op, prm=None, timeout=25):
        calls.append(op)
        return "ok"

    with patch.object(mod, "_companion_send", side_effect=_fake):
        mod.h_app_close({})
        assert calls == ["close_app"], calls
    print("PASS single-send close")


def test_uscreen_shot_still_dict():
    mod = _load()

    def _fake(op, prm=None, timeout=25):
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
    test_open_single_send()
    test_open_empty_asks_name_not_package()
    test_close_single_send()
    test_uscreen_shot_still_dict()
    print("ALL AGENT V10 TESTS PASS")
