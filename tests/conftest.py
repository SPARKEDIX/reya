"""Shared fixtures: test isolation.

- companion_link pool/pending saaf (har test se pehle) taaki mocked
  FakeMqtt entries dusre tests me leak na hon.
- native_enabled default False (purane Termux-path tests apne mock pe chalen;
  native-path ke liye alag dedicated tests hain).
- Deterministic test creds (real config files se independent — fresh
  workspace me secrets khaali hote hain, QR-pairing pe bharte hain).
"""
import pytest


@pytest.fixture(autouse=True)
def _isolate_link_and_transport(monkeypatch):
    try:
        from actions import companion_link as cl
        with cl._POOL_LOCK:
            cl._POOL.clear()
        with cl._PENDING_LOCK:
            cl._PENDING.clear()
        monkeypatch.setattr(cl, "native_enabled", lambda: False)
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _test_phone_creds(monkeypatch):
    _tc_cfg = {"phone_id": "test-phone", "broker": "broker.hivemq.com",
               "port": 1883, "secret": "test-secret-0123456789abcdef",
               "timeout": 60}
    _cl_cfg = {"phone_id": "test-phone", "broker": "broker.hivemq.com",
               "port": 1883, "secret": "test-secret-0123456789abcdef",
               "timeout": 60, "use_native": False}
    try:
        import actions.termux_control as _tc
        monkeypatch.setattr(_tc, "get_termux_config",
                            lambda: dict(_tc_cfg))
    except Exception:
        pass
    try:
        import actions.companion_link as _cl
        monkeypatch.setattr(_cl, "get_companion_config",
                            lambda: dict(_cl_cfg))
    except Exception:
        pass
    yield
