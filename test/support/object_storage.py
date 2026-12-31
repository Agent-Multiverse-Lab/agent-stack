"""测试使用本地隔离的 S3 服务，默认启动临时 RustFS 容器。"""

import os
import secrets
import subprocess
import time
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

import httpx
from urllib3 import PoolManager

from backend.infrastructure.storage import minio
from backend.infrastructure.storage.minio import MinioStorage


class LocalSTSClient(PoolManager):
    """MinIO 的对象接口就绪时，临时凭据服务可能还在初始化。"""

    def urlopen(self, method, url, **kwargs):
        deadline = time.monotonic() + 5
        while True:
            response = super().urlopen(method, url, **kwargs)
            if response.status != 400 or b"Server not initialized, please try again" not in response.data:
                return response
            if time.monotonic() >= deadline:
                return response
            time.sleep(0.1)


@contextmanager
def isolated_minio():
    """服务测试与 CI 共用。已隔离的容器可通过环境变量传入同一网络内的测试实例。"""
    port = os.getenv("SANDBOX_TEST_MINIO_PORT")
    container = None
    try:
        if port:
            user = os.environ["SANDBOX_TEST_MINIO_USER"]
            password = os.environ["SANDBOX_TEST_MINIO_PASSWORD"]
        else:
            user, password = "teststorage", secrets.token_urlsafe(24)
            container = subprocess.check_output(
                ["docker", "run", "--rm", "-d", "-p", "127.0.0.1::9000",
                 "--tmpfs", "/data:size=512m,mode=1777",
                 "-e", "RUSTFS_VOLUMES=/data", "-e", "RUSTFS_ADDRESS=0.0.0.0:9000",
                 "-e", "RUSTFS_ACCESS_KEY", "-e", "RUSTFS_SECRET_KEY",
                 "rustfs/rustfs:1.0.0-rc.6"],
                env={**os.environ, "RUSTFS_ACCESS_KEY": user, "RUSTFS_SECRET_KEY": password},
                text=True,
            ).strip()
            bound = subprocess.check_output(["docker", "port", container, "9000/tcp"], text=True)
            port = bound.strip().rsplit(":", 1)[1]
        endpoint = f"127.0.0.1:{int(port)}"
        with httpx.Client(trust_env=False, timeout=1) as client:
            for _ in range(100):
                try:
                    if client.get(f"http://{endpoint}/minio/health/ready").is_success:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("测试对象存储未就绪")
        storage = MinioStorage()
        storage.minio_endpoint, storage.minio_access_key, storage.minio_secret_key = endpoint, user, password
        yield storage
    finally:
        if container:
            subprocess.run(["docker", "stop", "-t", "2", container], check=True)


@contextmanager
def isolated_storage():
    """让使用全局存储的服务连接同一个测试实例。"""
    # 上传结果使用实例上的 endpoint 拼接 URL，客户端、地址和凭据必须一起切换。
    with isolated_minio() as local, patch.object(minio, "_storage_instance", local):
        yield local


@contextmanager
def knowledge_bucket(storage):
    """仅在隔离的对象存储内为用例创建独立桶。"""
    from backend.services.knowledge_service import operations

    fs = storage.get_client()
    bucket = "kb-test-" + uuid4().hex
    fs.make_bucket(bucket)
    original, operations._KNOWLEDGE_BUCKET = operations._KNOWLEDGE_BUCKET, bucket
    try:
        yield bucket
    finally:
        operations._KNOWLEDGE_BUCKET = original
        storage.delete_objects_by_prefix(bucket, "")
        fs.remove_bucket(bucket)
