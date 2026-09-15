"""phone_agent Companion transport — mocked _request + LLM, real net nahi."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import phone_agent as pa  # noqa: E402
from actions import termux_control as tc  # noqa: E402


NODES = "Search\t500\t200\t1\nSettings\t300\t800\t1\nplain text row\t100\t100\t0\n"


def _ok(result="ok"):
    def _fake(act, prm=None, timeout=0):
        return {"id": "x", "ok": True, "result": result}
    return _fake


def test_nodes_to_els():
    els = pa._nodes_to_els(NODES)
    assert len(els) == 3
    assert els[0]["clickable"] and els[0]["x"] == 500
    assert [e["i"] for e in els] == [1, 2, 3]
    assert pa._nodes_to_els("(khaali screen)") == []
    assert pa._nodes_to_els("") == []
    print("PASS nodes parse")


def test_companion_path_tv_never():
    assert pa._companion_path("Tv") is False
    assert pa._companion_path("smart tv par") is False
    print("PASS tv stays adb")


def test_companion_path_needs_pair():
    with patch.object(tc, "get_termux_config",
                      return_value={"phone_id": "", "secret": ""}):
        assert pa._companion_path("") is False
    with patch.object(tc, "get_termux_config",
                      return_value={"phone_id": "p", "secret": "s",
                                    "broker": "b", "port": 1883, "timeout": 60}):
        assert pa._companion_path("") is True
    print("PASS pair gate")


def test_companion_run_done():
    import or_client

    def _fake_req(act, prm=None, timeout=0):
        if act == "uscreen":
            return {"id": "x", "ok": True, "result": NODES}
        return {"id": "x", "ok": True, "result": "ok"}

    with patch.object(tc, "_request", side_effect=_fake_req):
        with patch.object(or_client.client, "chat_json",
                          return_value={"action": "done", "result": "ho gaya"}):
            out = pa._companion_run("kuch karo", 5, lambda m: None)
    assert "ho gaya" in out
    print("PASS companion loop done")


def test_companion_run_tap_then_done():
    import or_client
    seen = []

    def _fake_req(act, prm=None, timeout=0):
        seen.append((act, dict(prm or {})))
        if act == "uscreen":
            return {"id": "x", "ok": True, "result": NODES}
        return {"id": "x", "ok": True, "result": "ok"}

    calls = [{"action": "tap", "id": 1, "note": "t"},
             {"action": "done", "result": "tap ho gaya"}]

    with patch.object(tc, "_request", side_effect=_fake_req):
        with patch.object(or_client.client, "chat_json", side_effect=calls):
            out = pa._companion_run("search dabao", 5, lambda m: None)
    assert "tap ho gaya" in out
    taps = [p for a, p in seen if a == "ui" and p.get("op") == "tap"]
    assert taps and taps[0]["x"] == 500 and taps[0]["y"] == 200
    print("PASS companion tap")


def test_phone_agent_prefers_companion():
    with patch.object(pa, "_companion_path", return_value=True):
        with patch.object(pa, "_companion_run", return_value="companion done") as m:
            out = pa.phone_agent({"goal": "x karo", "device": ""})
    assert out == "companion done" and m.called
    print("PASS prefer companion")


def test_phone_agent_falls_back_to_adb():
    with patch.object(pa, "_companion_path", return_value=True):
        with patch.object(pa, "_companion_run",
                          side_effect=RuntimeError("offline")):
            with patch.object(pa, "_need_adb", return_value="NO ADB HERE"):
                out = pa.phone_agent({"goal": "x karo", "device": ""})
    assert out == "NO ADB HERE"
    print("PASS adb fallback")


if __name__ == "__main__":
    test_nodes_to_els()
    test_companion_path_tv_never()
    test_companion_path_needs_pair()
    test_companion_run_done()
    test_companion_run_tap_then_done()
    test_phone_agent_prefers_companion()
    test_phone_agent_falls_back_to_adb()
    print("ALL PHONE_AGENT COMPANION TESTS PASS")
