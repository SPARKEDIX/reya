"""Tests for transcription sanitizing (main._clean_transcription).

Run:  py tests/test_transcription.py   (or pytest)
Skips gracefully if heavy deps (sounddevice/PyQt) are missing.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from main import _clean_transcription
except ImportError as e:
    print(f"SKIP: cannot import main ({e})")
    raise SystemExit(0)


def t_strips_ctrl_tokens():
    out = _clean_transcription("<ctrl46> <ctrl46> <ctrl46> <ctrl46>")
    assert out == "", f"expected empty, got {out!r}"
    print("ok: pure ctrl-token garbage -> empty")


def t_strips_mixed():
    out = _clean_transcription("band kar raha <ctrl46> hoon")
    assert out == "band kar raha hoon", f"got {out!r}"
    print("ok: mixed text cleaned")


def t_case_insensitive():
    out = _clean_transcription("<CTRL100>hello<Ctrl7>")
    assert out == "hello", f"got {out!r}"
    print("ok: case-insensitive")


def t_keeps_normal_text():
    s = "YouTube khol diya, sir. Kya aur chahiye?"
    assert _clean_transcription(s) == s
    assert _clean_transcription("") == ""
    assert _clean_transcription(None) == ""
    print("ok: normal text untouched, empty safe")


def t_strips_control_chars():
    out = _clean_transcription("hello\x00\x07\x1b[31mworld\x08")
    assert out == "hello[31mworld", f"got {out!r}"
    print("ok: raw control chars stripped")


if __name__ == "__main__":
    t_strips_ctrl_tokens()
    t_strips_mixed()
    t_case_insensitive()
    t_keeps_normal_text()
    t_strips_control_chars()
    print("\nALL TRANSCRIPTION TESTS PASSED ✅")
