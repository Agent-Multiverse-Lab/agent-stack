"""验证测试上传和进程原有的对象存储互不影响。"""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from backend.infrastructure.storage import get_storage, minio
from test.support import object_storage


def test_upload_uses_test_endpoint_and_restores_storage_after_error(monkeypatch):
    original = minio.MinioStorage()
    original.minio_endpoint = "original.invalid:9000"
    original._client = Mock()
    monkeypatch.setattr(minio, "_storage_instance", original)

    local = minio.MinioStorage()
    local.minio_endpoint = "127.0.0.1:12345"
    local._client = Mock()
    monkeypatch.setattr(object_storage, "isolated_minio", lambda: nullcontext(local))

    with pytest.raises(InterruptedError), object_storage.isolated_storage():
        result = get_storage().upload_file("test-bucket", "sample.md", b"sample")
        assert result.object_url == "http://127.0.0.1:12345/test-bucket/sample.md"
        raise InterruptedError

    assert get_storage() is original
    assert original.minio_endpoint == "original.invalid:9000"
    assert not original._client.mock_calls
    local._client.put_object.assert_called_once()


def test_only_sts_startup_is_transient(monkeypatch):
    starting = Mock(status=400, data=b"<Message>Server not initialized, please try again</Message>")
    bad_request = Mock(status=400, data=b"<Message>Invalid policy</Message>")
    opened = Mock(side_effect=[starting, bad_request])
    monkeypatch.setattr(object_storage.PoolManager, "urlopen", opened)
    monkeypatch.setattr(object_storage.time, "sleep", Mock())
    with object_storage.LocalSTSClient() as client:
        assert client.urlopen("POST", "http://127.0.0.1/") is bad_request
    assert opened.call_count == 2


def test_sts_startup_timeout_keeps_original_error(monkeypatch):
    starting = Mock(status=400, data=b"Server not initialized, please try again")
    opened = Mock(return_value=starting)
    monkeypatch.setattr(object_storage.PoolManager, "urlopen", opened)
    monkeypatch.setattr(object_storage.time, "monotonic", Mock(side_effect=[0, 6]))
    with object_storage.LocalSTSClient() as client:
        assert client.urlopen("POST", "http://127.0.0.1/") is starting
    assert opened.call_count == 1
