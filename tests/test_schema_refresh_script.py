import json
from io import BytesIO

import pytest

from app.infrastructure import schema_refresh


def test_refresh_instance_posts_to_schema_refresh(monkeypatch):
    captured = {}

    class FakeResponse(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["timeout"] = timeout
        return FakeResponse(json.dumps({"tables": [{"name": "orders"}]}).encode())

    monkeypatch.setattr(schema_refresh, "urlopen", fake_urlopen)

    assert schema_refresh.refresh_instance("http://localhost:8000/", timeout=3) == 1
    assert captured == {
        "url": "http://localhost:8000/api/v1/schema/refresh",
        "method": "POST",
        "timeout": 3,
    }


def test_refresh_instance_rejects_invalid_url():
    with pytest.raises(ValueError, match="完整的 http:// 或 https:// URL"):
        schema_refresh.refresh_instance("localhost:8000")


def test_main_attempts_every_instance_even_if_one_fails(monkeypatch, capsys):
    visited = []

    def fake_refresh_instance(base_url, timeout):
        visited.append(base_url)
        if "bad" in base_url:
            raise OSError("connection failed")
        return 2

    monkeypatch.setattr(schema_refresh, "refresh_instance", fake_refresh_instance)

    exit_code = schema_refresh.main(
        ["--url", "http://good:8000", "--url", "http://bad:8000"]
    )

    assert exit_code == 1
    assert visited == ["http://good:8000", "http://bad:8000"]
    assert "已刷新，发现 2 张表" in capsys.readouterr().out
