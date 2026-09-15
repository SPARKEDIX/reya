"""Router tests — Termux first, ADB fallback. Network mock."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import phone_router as R  # noqa: E402

PAIRED = {"phone_id": "phone-x", "broker": "b", "port": 1883,
          "secret": "s", "timeout": 60}
EMPTY = {"phone_id": "", "broker": "b", "port": 1883, "secret": "", "timeout": 60}


def _req_ok(action, prm=None, timeout=0):
    return {"id": "1", "ok": True, "result": "done-%s" % action}


def test_open_app_mapped():
    with patch("actions.termux_control._request", side_effect=_req_ok) as m, \
         patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        ok, res = R.try_termux_first("open_app", {"app": "YouTube kholo"})
    assert ok is True and "done-app_open" in res
    called = m.call_args[0]
    assert called[0] == "app_open" and called[1]["package"] == "com.google.android.youtube"
    print("PASS open_app")


def test_open_app_hindi_verbs_cleaned():
    with patch("actions.termux_control._request", side_effect=_req_ok) as m, \
         patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        for spoken in ("insta open kr", "youtube khol yaar", "khol do whatsapp please"):
            ok, _ = R.try_termux_first("open_app", {"app": spoken})
            assert ok is True, spoken
    called = m.call_args[0]
    assert called[0] == "app_open"
    print("PASS hindi verbs")


def test_open_app_unknown_goes_adb():
    with patch("actions.termux_control.get_termux_config", return_value=PAIRED), \
         patch("actions.termux_control._request", side_effect=RuntimeError("down")):
        ok, res = R.try_termux_first("open_app", {"app": "koi-ajeeb-app-xyz"})
    assert ok is False and "pehchani nahi" in res
    print("PASS unknown-app-suggest")


def test_tv_never_termux():
    with patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        ok, _ = R.try_termux_first("open_app", {"app": "youtube", "device": "Tv"})
    assert ok is False
    print("PASS tv-stays-adb")


def test_media_split():
    with patch("actions.termux_control._request", side_effect=_req_ok), \
         patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        ok, _ = R.try_termux_first("key", {"key": "play"})
        assert ok is True
        ok2, _ = R.try_termux_first("key", {"key": "next"})
        assert ok2 is True  # companion media (bina ADB)
        ok3, _ = R.try_termux_first("key", {"key": "home"})
        assert ok3 is False
    print("PASS media-split")


def test_unpaired_or_broken_falls_back():
    with patch("actions.termux_control.get_termux_config", return_value=EMPTY):
        assert R.try_termux_first("battery", {}) == (False, "")
    with patch("actions.termux_control._request", side_effect=RuntimeError("down")), \
         patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        assert R.try_termux_first("torch", {"state": "on"}) == (False, "")
    print("PASS fallback")


def test_sms_validation():
    with patch("actions.termux_control._request", side_effect=_req_ok), \
         patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        ok, _ = R.try_termux_first("sms", {"number": "9876543210", "text": "hi"})
        assert ok is True
        ok2, _ = R.try_termux_first("sms", {"number": "123", "text": "hi"})
        assert ok2 is False
    print("PASS sms")


def test_tap_never_termux():
    with patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        for a in ("tap", "swipe", "type", "screenshot",
                  "connect", "pair", "call"):
            assert R.try_termux_first(a, {}) == (False, ""), a
    # lock/unlock/close_app ab companion se hote hain (bina ADB)
    with patch("actions.termux_control._request", side_effect=_req_ok), \
         patch("actions.termux_control.get_termux_config", return_value=PAIRED):
        for a in ("lock", "unlock", "close_app"):
            ok, _ = R.try_termux_first(a, {})
            assert ok is True, a
    print("PASS tap-stays-adb")


if __name__ == "__main__":
    test_open_app_mapped()
    test_open_app_unknown_goes_adb()
    test_tv_never_termux()
    test_media_split()
    test_unpaired_or_broken_falls_back()
    test_sms_validation()
    test_tap_never_termux()
    print("ALL ROUTER TESTS PASS")
