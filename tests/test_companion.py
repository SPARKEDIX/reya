"""Companion (no-ADB phone control) tests — _request mock, real net nahi."""
import base64
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import termux_control as tc  # noqa: E402
from core import phone_router as pr  # noqa: E402


def _ok(result="ho gaya"):
    def _fake(act, prm=None, timeout=0):
        return {"id": "x", "ok": True, "result": result}
    return _fake


def test_provision_ok():
    with patch.object(tc, "_request", side_effect=_ok("paired")):
        out = tc.termux_control({"action": "provision"})
    assert "paired" in out
    print("PASS provision")


def test_app_open_needs_package():
    out = tc.termux_control({"action": "app_open"})
    assert "Naam bolo" in out
    print("PASS app_open validate")


def test_app_open_ok():
    seen = {}

    def _fake(act, prm=None, timeout=0):
        seen.update(act=act, prm=prm, timeout=timeout)
        return {"id": "x", "ok": True, "result": "app khol diya"}

    with patch.object(tc, "_request", side_effect=_fake):
        out = tc.termux_control(
            {"action": "app_open", "package": "com.youtube.android"})
    assert "khol diya" in out and seen["prm"]["package"] == "com.youtube.android"
    assert seen.get("timeout", 0) >= 100  # unlock-first chain budget
    print("PASS app_open")


def test_app_close_lock_unlock():
    with patch.object(tc, "_request", side_effect=_ok("band ho gaya")):
        assert "band" in tc.termux_control({"action": "app_close"})
    with patch.object(tc, "_request", side_effect=_ok("lock ho gaya")):
        assert "lock" in tc.termux_control({"action": "lock"})
    with patch.object(tc, "_request", side_effect=_ok("unlock ho gaya")):
        assert "unlock" in tc.termux_control({"action": "unlock"})
    print("PASS close/lock/unlock")


def test_ui_passthrough():
    seen = {}

    def _fake(act, prm=None, timeout=0):
        seen.update(act=act, prm=prm)
        return {"id": "x", "ok": True, "result": "tap ok"}

    with patch.object(tc, "_request", side_effect=_fake):
        out = tc.termux_control(
            {"action": "ui", "op": "tap", "x": 100, "y": 200})
    assert "tap ok" in out
    assert seen["act"] == "ui" and seen["prm"]["x"] == 100
    print("PASS ui")


def test_uscreen_text():
    with patch.object(tc, "_request", side_effect=_ok("YouTube\nHome")):
        out = tc.termux_control({"action": "uscreen", "op": "text"})
    assert "YouTube" in out
    print("PASS uscreen text")


def test_uscreen_shot_saves():
    import tempfile
    blob = base64.b64encode(b"FAKEPNG").decode()

    def _fake(act, prm=None, timeout=0):
        assert act == "uscreen"
        return {"id": "x", "ok": True, "result": {
            "name": "REYA-shot-1.png", "data_b64": blob}}

    with patch.object(tc, "_request", side_effect=_fake):
        dest = str(Path(tempfile.gettempdir()) / "reya_test_shot.png")
        out = tc.termux_control({"action": "uscreen", "op": "shot",
                                 "path": dest})
    assert dest in out and Path(dest).read_bytes() == b"FAKEPNG"
    Path(dest).unlink()
    print("PASS uscreen shot")


def test_router_open_app_companion_first():
    seen = []

    def _fake(act, prm=None, timeout=45):
        seen.append(act)
        return {"id": "x", "ok": True, "result": "app khol diya"}

    with patch.object(tc, "_request", side_effect=_fake):
        handled, res = pr.try_termux_first(
            "open_app", {"device": "", "app": "youtube"})
    assert handled and "khol diya" in res and seen[0] == "app_open"
    print("PASS router open_app")


def test_router_open_app_fallback():
    def _fake(act, prm=None, timeout=45):
        if act == "app_open":
            raise RuntimeError("pair nahi")
        return {"id": "x", "ok": True, "result": "Link khol diya."}

    with patch.object(tc, "_request", side_effect=_fake):
        handled, res = pr.try_termux_first(
            "open_app", {"device": "", "app": "youtube",
                         "url": "https://youtube.com"})
    assert handled and "Link" in res
    print("PASS router open_app fallback")


def test_router_close_lock():
    with patch.object(tc, "_request", side_effect=_ok("band ho gaya")):
        handled, res = pr.try_termux_first("close_app", {"device": ""})
        assert handled and "band" in res
    with patch.object(tc, "_request", side_effect=_ok("lock ho gaya")):
        handled, res = pr.try_termux_first("lock", {"device": ""})
        assert handled and "lock" in res
    print("PASS router close/lock")


def test_router_close_falls_back_to_adb():
    with patch.object(tc, "_request",
                      side_effect=RuntimeError("offline")):
        handled, res = pr.try_termux_first("close_app", {"device": ""})
        assert handled is False
        assert "ADB band" in res  # reason wapas, ADB-fallback nahi
    print("PASS router close fallback")


def test_router_tier1_unpaired_message():
    with patch.object(tc, "get_termux_config",
                      return_value={"phone_id": "", "broker": "b",
                                    "port": 1883, "secret": "", "timeout": 60}):
        handled, res = pr.try_termux_first("unlock", {"device": ""})
        assert handled is False and "pair" in res.lower()
    print("PASS tier1 unpaired message")


def test_router_tv_lock_stays_adb():
    with patch.object(tc, "get_termux_config",
                      return_value={"phone_id": "p", "broker": "b",
                                    "port": 1883, "secret": "s", "timeout": 60}):
        assert pr.try_termux_first(
            "lock", {"device": "Tv"}) == (False, "")
    print("PASS tv lock stays adb")


def test_app_list_sync_saves_index(tmp_path=None):
    import tempfile
    lines = "YouTube|com.google.android.youtube\nZomato|com.application.zomato\n"

    def _fake(act, prm=None, timeout=0):
        assert act == "app_list"
        return {"id": "x", "ok": True, "result": lines}

    with patch.object(tc, "_request", side_effect=_fake):
        with tempfile.TemporaryDirectory() as td:
            import pathlib
            with patch.object(tc, "BASE_DIR", pathlib.Path(td)):
                (pathlib.Path(td) / "config").mkdir()
                out = tc.termux_control({"action": "app_list_sync"})
    assert "2 apps" in out
    print("PASS app_list_sync")


def test_router_resolves_from_index():
    import json
    from pathlib import Path as _P
    idx_path = _P(__file__).resolve().parent.parent / "config" / "app_index.json"
    had = idx_path.exists()
    old = idx_path.read_text(encoding="utf-8") if had else None
    try:
        idx_path.write_text(json.dumps({"testapp xyz": "com.example.testapp"},
                                       ensure_ascii=False), encoding="utf-8")
        seen = []

        def _fake(act, prm=None, timeout=45):
            seen.append((act, (prm or {}).get("package", "")))
            return {"id": "x", "ok": True, "result": "app khol diya"}

        with patch.object(tc, "_request", side_effect=_fake):
            handled, res = pr.try_termux_first(
                "open_app", {"device": "", "app": "testapp xyz"})
        assert handled and seen[0] == ("app_open", "com.example.testapp")
    finally:
        if had:
            idx_path.write_text(old, encoding="utf-8")
        elif idx_path.exists():
            idx_path.unlink()
    print("PASS router index resolve")


def test_miss_sync_retry_opens():
    """Nayi app: miss → auto-sync → retry → khul gayi (user ko kuch nahi)."""
    import pathlib
    idx_path = pathlib.Path(
        __file__).resolve().parent.parent / "config" / "app_index.json"
    had = idx_path.exists()
    old = idx_path.read_text(encoding="utf-8") if had else None
    calls = []

    def _fake(act, prm=None, timeout=45):
        calls.append(act)
        if act == "app_list":
            return {"id": "x", "ok": True, "result": "Nayi Anokhi App|com.example.nayi\n"}
        if act == "app_open":
            return {"id": "x", "ok": True, "result": "app khol diya"}
        raise AssertionError("unexpected " + act)

    try:
        idx_path.write_text("{}", encoding="utf-8")
        with patch.object(tc, "_request", side_effect=_fake):
            handled, res = pr.try_termux_first(
                "open_app", {"device": "", "app": "nayi anokhi app"})
        assert handled and "khol diya" in res
        assert "app_list" in calls
    finally:
        if had:
            idx_path.write_text(old, encoding="utf-8")
        elif idx_path.exists():
            idx_path.unlink()
    print("PASS miss-sync-retry")


def test_alias_wins_and_saves(tmp_path=None):
    import tempfile
    import pathlib

    with patch.object(pr, "_app_aliases",
                      return_value={"valo": "com.application.zomato"}):
        seen = []

        def _fake(act, prm=None, timeout=45):
            seen.append((act, (prm or {}).get("package", "")))
            return {"id": "x", "ok": True, "result": "app khol diya"}

        with patch.object(tc, "_request", side_effect=_fake):
            handled, _ = pr.try_termux_first(
                "open_app", {"device": "", "app": "valo"})
    assert handled and seen[0][1] == "com.application.zomato"

    def _fake2(act, prm=None, timeout=0):
        return {"id": "x", "ok": True, "result": "x"}

    with patch.object(tc, "_request", side_effect=_fake2):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(tc, "BASE_DIR", pathlib.Path(td)):
                (pathlib.Path(td) / "config").mkdir()
                out = tc.termux_control({"action": "app_alias",
                                         "spoken": "valo",
                                         "package": "com.application.zomato"})
    assert "Yaad kar liya" in out
    print("PASS alias learn+resolve")


def test_router_media_next():
    seen = {}

    def _fake(act, prm=None, timeout=45):
        seen.update(act=act, prm=prm)
        return {"id": "x", "ok": True, "result": "next ok"}

    with patch.object(tc, "_request", side_effect=_fake):
        handled, res = pr.try_termux_first(
            "key", {"device": "", "key": "next"})
    assert handled and seen["prm"] == {"op": "next"}
    print("PASS router media next")


if __name__ == "__main__":
    test_provision_ok()
    test_app_open_needs_package()
    test_app_open_ok()
    test_app_close_lock_unlock()
    test_ui_passthrough()
    test_uscreen_text()
    test_uscreen_shot_saves()
    test_router_open_app_companion_first()
    test_router_open_app_fallback()
    test_router_close_lock()
    test_router_close_falls_back_to_adb()
    test_router_tier1_unpaired_message()
    test_router_tv_lock_stays_adb()
    test_router_media_next()
    test_app_list_sync_saves_index()
    test_router_resolves_from_index()
    test_miss_sync_retry_opens()
    test_alias_wins_and_saves()
    print("ALL COMPANION TESTS PASS")
