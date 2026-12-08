"""工作区无须启动 Cube，执行凭据和节点依赖仅交给独立 Runner。"""

import os
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]


class SandboxDeploymentTest(unittest.TestCase):
    def test_workspace_and_runner_boundaries(self):
        services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
        runner = services["sandbox-runner"]
        self.assertIn("server.sandbox_runner.main", runner["command"])
        self.assertIn("cube-api", runner["depends_on"])
        self.assertNotIn("env_file", runner)
        self.assertNotIn("docker.sock", str(runner["volumes"]))
        for name in ("api", "worker"):
            app = services[name]
            self.assertEqual(app["volumes"], runner["volumes"])
            self.assertNotIn("sandbox-runner", app["depends_on"])
            self.assertFalse(any(dep.startswith("cube-") for dep in app["depends_on"]))
            for secret in ("CUBE_ADMIN_TOKEN", "CUBE_DB_PASSWORD", "CUBE_TEMPLATE_CALLBACK_TOKEN", "CUBE_API_KEY"):
                self.assertEqual(app["environment"][secret], "")
        self.assertEqual(services["api"]["environment"]["SANDBOX_RUNNER_SECRET"], "")
        for key in ("SANDBOX_QUEUE_NAME", "SANDBOX_RUNNER_SECRET", "REDIS_URL"):
            self.assertEqual(services["worker"]["environment"][key], runner["environment"][key])

    def test_cube_preparation_validates_credentials_before_side_effects(self):
        prepare = runpy.run_path(str(ROOT / "docker/cube/prepare.py"))["main"]
        config = dict.fromkeys(("CUBE_ADMIN_TOKEN", "CUBE_DB_PASSWORD", "CUBE_TEMPLATE_CALLBACK_TOKEN"), "a" * 32)
        config["CUBE_NODE_IP"] = "192.0.2.1"
        for key in config:
            with self.subTest(missing=key), patch.dict(os.environ, {**config, key: ""}), patch("subprocess.run") as run:
                with self.assertRaises(ValueError):
                    prepare()
                run.assert_not_called()
