"""Native-cutover path tests — native_enabled=True + mocked link, real net nahi."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import companion_link as cl  # noqa: E402
from actions import phone_agent as pa  # noqa: E402
from actions import termux_control as tc  # noqa: E402
from core import phone_router as pr  # noqa: E402


def _ok(result="native-ok"):
    def _fake(action, prm=None, timeout=0):
        return {"id": "x", "ok": True, "result": result}
    return _fake


def _native_on(monkeypatch):
    monkeypatch.setattr(cl, "native_enabled", lambda: True)


def test_router_open_app_native(monkeypatch):
    _native_on(monkeypatch)
    seen = {}

    def _fake(action, prm=None, timeout=0):
        seen.update(action=action, prm=prm)
        return {"id": "x", "ok": True, "result": "app khol diya"}

    with patch.object(cl, "request", side_effect=_fake):
        handled, res = pr.try_termux_first(
            "open_app", {"device": "", "app": "youtube"})
    assert handled and "khol diya" in res
    assert seen["action"] == "app_open"
    assert seen["prm"].get("package") == "com.google.android.youtube"
    print("PASS router native")


def test_router_off_stays_termux(monkeypatch):
    # native_enabled False (conftest default) → termux _request lagna chahiye
    from actions import termux_control as _tc
    seen = []

    def _fake(act, prm=None, timeout=0):
        seen.append(act)
        return {"id": "x", "ok": True, "result": "app khol diya"}

    with patch.object(_tc, "_request", side_effect=_fake):
        handled, res = pr.try_termux_first(
            "open_app", {"device": "", "app": "youtube"})
    assert handled and seen[0] == "app_open"
    print("PASS router termux fallback")


def test_phone_agent_comp_ask_native(monkeypatch):
    _native_on(monkeypatch)
    seen = {}

    def _fake(action, prm=None, timeout=0):
        seen.update(action=action, prm=prm)
        return {"id": "x", "ok": True, "result": "tap ok"}

    with patch.object(cl, "request", side_effect=_fake):
        out = pa._comp_ask("ui", {"op": "tap", "x": 1, "y": 2})
    assert out["result"] == "tap ok" and seen["action"] == "ui"
    print("PASS agent native")


def test_termux_control_forwards_native(monkeypatch):
    _native_on(monkeypatch)
    seen = {}

    def _fake(action, prm=None, timeout=0):
        seen.update(action=action, prm=prm)
        return {"id": "x", "ok": True, "result": "57% (discharging)"}

    with patch.object(cl, "request", side_effect=_fake):
        out = tc.termux_control({"action": "battery"})
    assert "57%" in out and seen["action"] == "battery"
    print("PASS termux-control forward")


def test_termux_control_open_maps_app_open(monkeypatch):
    _native_on(monkeypatch)
    seen = {}

    def _fake(action, prm=None, timeout=0):
        seen.update(action=action, prm=prm)
        return {"id": "x", "ok": True, "result": "link khol diya"}

    with patch.object(cl, "request", side_effect=_fake):
        out = tc.termux_control({"action": "open", "url": "https://x.com"})
    assert "khol diya" in out and seen["action"] == "app_open"
    assert seen["prm"].get("url") == "https://x.com"
    print("PASS open mapping")


def test_termux_control_legacy_when_native_off(monkeypatch):
    from actions import termux_control as _tc
    seen = []

    def _fake(act, prm=None, timeout=0):
        seen.append(act)
        return {"id": "x", "ok": True, "result": "torch on"}

    with patch.object(_tc, "_request", side_effect=_fake):
        out = tc.termux_control({"action": "torch", "state": "on"})
    assert "torch on" in out and seen[0] == "torch"
    print("PASS legacy intact")


def test_termux_control_clear_recents_maps_close(monkeypatch):
    _native_on(monkeypatch)
    seen = {}

    def _fake(action, prm=None, timeout=0):
        seen.update(action=action, prm=prm)
        return {"id": "x", "ok": True, "result": "apps band kar diye"}

    with patch.object(cl, "request", side_effect=_fake):
        out = tc.termux_control({"action": "clear_recents"})
    assert "band" in out and seen["action"] == "app_close"
    print("PASS clear_recents mapping")


def test_termux_control_apperror_skips_legacy(monkeypatch):
    _native_on(monkeypatch)
    from actions import termux_control as _tc

    def _boom(action, prm=None, timeout=0, rid=None):
        raise cl.AppError("PIN pad nahi mila (test)")

    legacy_hit = []

    def _legacy(act, prm=None, timeout=0):
        legacy_hit.append(act)
        return {"id": "x", "ok": True, "result": "legacy"}

    with patch.object(cl, "request", side_effect=_boom):
        with patch.object(_tc, "_request", side_effect=_legacy):
            out = tc.termux_control({"action": "unlock"})
    assert "Nahi ho paya" in out and "PIN pad" in out
    assert not legacy_hit, "legacy nahi chalna chahiye tha!"
    print("PASS apperror fast-return")


def test_termux_control_transport_fail_fast_no_legacy(monkeypatch):
    _native_on(monkeypatch)
    from actions import termux_control as _tc

    def _boom(action, prm=None, timeout=0, rid=None):
        raise RuntimeError("App ne 5s me jawab nahi diya (test)")

    legacy_hit = []

    def _legacy(act, prm=None, timeout=0):
        legacy_hit.append(act)
        return {"id": "x", "ok": True, "result": "legacy"}

    with patch.object(cl, "request", side_effect=_boom):
        with patch.object(_tc, "_request", side_effect=_legacy):
            out = tc.termux_control({"action": "torch", "state": "on"})
    assert "Nahi ho paya" in out and "sampark" in out
    assert not legacy_hit, "dead legacy pe wait nahi hona chahiye tha!"
    print("PASS transport fast-fail")


def test_link_routes_telegram_only():
    from actions import nostr_link as _nx
    got = {}

    def _fake_nx(action, params=None, timeout=20.0, rid=""):
        got["action"] = action
        return {"id": "x", "ok": True, "result": "nx-only"}

    with patch.object(_nx, "request", side_effect=_fake_nx):
        r = cl.request("status", {}, timeout=10)
    assert r.get("result") == "nx-only" and got.get("action") == "status"
    print("PASS nostr-only")


if __name__ == "__main__":
    print("pytest se chalao (monkeypatch fixture chahiye).")
