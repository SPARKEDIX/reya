"""Agent v11 black-box log tests — har order agent.log me."""
import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _load():
    spec = importlib.util.spec_from_file_location(
        "agentv11", str(Path(__file__).resolve().parent.parent
                        / "termux" / "reya-mqtt-agent.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeClient:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload, qos=1):
        self.sent.append((topic, payload))


class _FakeMsg:
    def __init__(self, payload):
        self.payload = payload


def test_order_logged(tmp_path=None):
    import tempfile
    mod = _load()
    with tempfile.TemporaryDirectory() as td:
        mod.AGENT_LOG = str(Path(td) / "agent.log")
        payload = mod.FERNET.encrypt(json.dumps(
            {"id": "abc123", "action": "status", "params": {},
             "ts": 1}).encode())
        c = _FakeClient()
        with open(Path(td, "x"), "w") as _:
            pass
        mod.on_msg(c, None, _FakeMsg(payload))
        log = Path(mod.AGENT_LOG).read_text(encoding="utf-8")
    assert "CMD status" in log and "OK abc123" in log
    assert c.sent  # jawab gaya
    print("PASS order log")


def test_fail_logged():
    import tempfile
    mod = _load()
    with tempfile.TemporaryDirectory() as td:
        mod.AGENT_LOG = str(Path(td) / "agent.log")
        payload = mod.FERNET.encrypt(json.dumps(
            {"id": "zz9", "action": "kuchbhi", "params": {},
             "ts": 1}).encode())
        c = _FakeClient()
        mod.on_msg(c, None, _FakeMsg(payload))
        log = Path(mod.AGENT_LOG).read_text(encoding="utf-8")
    assert "FAIL zz9" in log
    print("PASS fail log")


def test_log_rotates():
    import tempfile
    mod = _load()
    with tempfile.TemporaryDirectory() as td:
        lp = Path(td) / "agent.log"
        lp.write_bytes(b"x" * (201 * 1024))
        mod.AGENT_LOG = str(lp)
        mod._alog("hello")
        assert lp.stat().st_size < 201 * 1024
    print("PASS log rotate")


if __name__ == "__main__":
    test_order_logged()
    test_fail_logged()
    test_log_rotates()
    print("ALL AGENT V11 TESTS PASS")
