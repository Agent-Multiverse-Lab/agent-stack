"""沙箱任务和回执的队列协议及配置约束。"""

import unittest

from cryptography.fernet import InvalidToken
from pydantic import SecretStr

from backend.configs import config
from backend.sandbox import transport, worker


class SandboxQueueTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, config, "sandbox_queue_name", config.sandbox_queue_name)
        self.addCleanup(setattr, config, "sandbox_service_secret", config.sandbox_service_secret)
        config.sandbox_queue_name = "arq:sandbox-test"
        config.sandbox_service_secret = SecretStr("s" * 32)

    def test_queue_codec_authenticates_jobs_and_sanitizes_failed_results(self):
        job = {"f": "execute_command", "a": ["id"]}
        payload = transport.serialize(job)
        self.assertEqual(transport.deserialize(payload), job)
        failed = transport.serialize({"s": False, "r": "private error"})
        self.assertEqual(transport.deserialize(failed), {"s": False, "r": "Sandbox job failed"})
        with self.assertRaises(InvalidToken):
            transport.deserialize(b"forged")
        config.sandbox_service_secret = SecretStr("x" * 32)
        with self.assertRaises(InvalidToken):
            transport.deserialize(payload)

    def test_worker_rejects_unsafe_queue_and_missing_secret(self):
        config.sandbox_queue_name = config.arq_queue_name
        with self.assertRaisesRegex(ValueError, "dedicated ARQ queue"):
            worker.build_worker()
        config.sandbox_queue_name = "arq:sandbox-test"
        config.sandbox_service_secret = SecretStr("")
        with self.assertRaisesRegex(ValueError, "SANDBOX_SERVICE_SECRET"):
            worker.build_worker()
