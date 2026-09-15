"""Notion backend tests — network mock, real token nahi chahiye."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import notion_db  # noqa: E402
from core.notion_db import NClient, page_id_from_url  # noqa: E402


def test_page_id_from_url():
    url = ("https://www.notion.so/REYA-1a2b3c4d5e6f7890abcdef1234567890"
           "?pvs=4")
    assert page_id_from_url(url) == "1a2b3c4d-5e6f-7890-abcd-ef1234567890"
    assert page_id_from_url("1a2b3c4d-5e6f-7890-abcd-ef1234567890") == \
        "1a2b3c4d-5e6f-7890-abcd-ef1234567890"
    assert page_id_from_url("") == ""
    assert page_id_from_url("not a url") == ""
    print("PASS page_id")


class FakeResp:
    def __init__(self, code=200, body=None):
        self.status_code = code
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def test_create_page_payload():
    calls = {}

    def fake_req(method, url, headers=None, json=None, timeout=None):
        calls["method"] = method
        calls["url"] = url
        calls["headers"] = headers or {}
        calls["json"] = json
        return FakeResp(200, {"id": "page-123"})

    with patch.object(notion_db.requests, "request", side_effect=fake_req):
        c = NClient("test-token")
        pid = c.create_page("db-1", {"Task": notion_db._title("doodh")})
    assert pid == "page-123"
    assert calls["url"].endswith("/pages")
    assert calls["headers"].get("Authorization") == "Bearer test-token"
    props = calls["json"]["properties"]
    assert props["Task"]["title"][0]["text"]["content"] == "doodh"
    print("PASS create_page payload")


def test_headers_have_version():
    c = NClient("tok")
    h = c._headers()
    assert h["Notion-Version"] == notion_db.NOTION_VERSION
    assert h["Authorization"] == "Bearer tok"
    print("PASS headers")


def test_query_pagination():
    pages = [
        {"results": [{"id": "a"}], "has_more": True, "next_cursor": "c1"},
        {"results": [{"id": "b"}], "has_more": False},
    ]

    def fake_req(method, url, headers=None, json=None, timeout=None):
        return FakeResp(200, pages.pop(0))

    with patch.object(notion_db.requests, "request", side_effect=fake_req):
        out = NClient("t").query("db", page_size=10)
    assert [r["id"] for r in out] == ["a", "b"]
    print("PASS pagination")


def test_error_surfaces_clearly():
    def fake_req(method, url, headers=None, json=None, timeout=None):
        return FakeResp(401, {"message": "unauthorized"})

    with patch.object(notion_db.requests, "request", side_effect=fake_req):
        try:
            NClient("bad").query("db")
            raise AssertionError("should have raised")
        except RuntimeError as e:
            assert "401" in str(e)
    print("PASS error surface")


def test_notion_control_without_config():
    from unittest.mock import patch
    from actions import notion_control as nc
    # Config chahe jo ho — unconfigured path test karo (real Notion ko chhuna nahi)
    with patch.object(nc, "configured", return_value=(False, "Token missing (test)")):
        out = nc.notion_control({"action": "status"})
        assert "Notion" in out
        out2 = nc.notion_control({"action": "remember", "key": "x", "value": "y"})
        assert "Settings" in out2
    print("PASS no-config guard:", out[:60])


def test_memory_local_still_works():
    from memory import memory_manager as mm
    m = mm.load_memory()
    assert isinstance(m, dict) and "identity" in m
    print("PASS memory local")


if __name__ == "__main__":
    test_page_id_from_url()
    test_create_page_payload()
    test_headers_have_version()
    test_query_pagination()
    test_error_surfaces_clearly()
    test_notion_control_without_config()
    test_memory_local_still_works()
    print("ALL NOTION TESTS PASS")
