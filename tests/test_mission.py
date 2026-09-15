"""Mission pipeline tests — phone/ADB/model mock, real net nahi chahiye."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import mission as M  # noqa: E402
from actions import mission_control as mc  # noqa: E402


def _img(path: Path, color: tuple, size=(800, 600)):
    import numpy as np
    from PIL import Image
    base = np.zeros((size[1], size[0], 3), dtype=np.int16)
    base[:, :] = color
    noise = np.random.randint(-40, 40, (size[1], size[0], 3))
    arr = np.clip(base + noise, 0, 255).astype("uint8")
    Image.fromarray(arr).save(path, "JPEG", quality=90)


def test_dedupe_drops_dup_and_tiny(tmp_path):
    a = tmp_path / "IMG_1.jpg"
    b = tmp_path / "IMG_2.jpg"
    c = tmp_path / "IMG_3.jpg"
    tiny = tmp_path / "IMG_4.jpg"
    _img(a, (200, 30, 30))
    _img(b, (200, 30, 30))  # same jaisi
    _img(c, (30, 30, 200))  # alag
    tiny.write_bytes(b"x" * 100)
    keep, dropped = M.dedupe_photos([a, b, c, tiny])
    assert len(keep) == 2 and dropped == 2
    assert not tiny.exists()  # tiny delete hui
    print("PASS dedupe")


def test_highlights_catch_money_phone_time():
    tr = [{"file": "AUD_1.m4a",
           "text": "Sharma ko 2500 rupaye kal 5 baje dena, number 98765 43210 pe call karna"}]
    hits = M.extract_highlights(tr)
    blob = " | ".join(hits)
    assert "2500" in blob and "98765" in blob and "5 baje" in blob
    print("PASS highlights:", blob[:100])


def test_highlights_empty_transcript():
    assert M.extract_highlights([]) == []
    assert M.extract_highlights([{"file": "x", "text": "mausam achha hai"}]) == []
    print("PASS highlights-empty")


def test_spread_pick():
    assert M._spread_pick([1, 2, 3], 12) == [1, 2, 3]
    assert M._spread_pick(list(range(100)), 10) == [0, 10, 20, 30, 40, 50, 60, 70, 80, 90]
    print("PASS spread")


def test_status_without_phone():
    with patch("actions.termux_control._request",
               side_effect=RuntimeError("offline (test)")):
        out = mc.mission_control({"action": "status"})
    assert "Laptop" in out
    print("PASS status-offline:", out[:80])


def test_unknown_action_help():
    out = mc.mission_control({"action": "kuchbhi"})
    assert "start" in out and "debrief" in out
    print("PASS help")


def test_debrief_empty():
    with patch.object(M, "latest_debrief", return_value=""):
        assert "nahi" in mc.mission_control({"action": "debrief"})
    print("PASS debrief-empty")


def test_pull_reports_no_phone():
    with patch.object(M, "find_phone_serial", return_value=""):
        out = mc.mission_control({"action": "pull"})
    assert "nahi" in out.lower() or "WiFi" in out
    print("PASS pull-nophone:", out[:80])


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        test_dedupe_drops_dup_and_tiny(Path(td))
    test_highlights_catch_money_phone_time()
    test_highlights_empty_transcript()
    test_spread_pick()
    test_status_without_phone()
    test_unknown_action_help()
    test_debrief_empty()
    test_pull_reports_no_phone()
    print("ALL MISSION TESTS PASS")
