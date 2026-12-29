"""工作区无须启动 Cube，执行凭据和节点依赖仅交给独立沙箱服务。"""

import subprocess
import sys
import unittest

import yaml

from test import PROJECT_ROOT


class SandboxDeploymentTest(unittest.TestCase):
    def test_workspace_and_service_boundaries(self):
        services = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
        sandbox = services["sandbox-service"]
        self.assertIn("backend.sandbox.main", sandbox["command"])
        self.assertEqual(sandbox["environment"]["SANDBOX_PROVIDER"], "cube")
        self.assertIn("cube-api", sandbox["depends_on"])
        self.assertNotIn("env_file", sandbox)
        self.assertNotIn("docker.sock", str(sandbox["volumes"]))
        for name in ("api", "agent-worker"):
            app = services[name]
            self.assertEqual(app["volumes"], sandbox["volumes"])
            self.assertNotIn("sandbox-service", app["depends_on"])
            self.assertFalse(any(dep.startswith("cube-") for dep in app["depends_on"]))
            for secret in ("CUBE_ADMIN_TOKEN", "CUBE_DB_PASSWORD", "CUBE_TEMPLATE_CALLBACK_TOKEN", "CUBE_API_KEY"):
                self.assertEqual(app["environment"][secret], "")
        self.assertEqual(services["api"]["environment"]["SANDBOX_SERVICE_SECRET"], "")
        for key in ("SANDBOX_QUEUE_NAME", "SANDBOX_SERVICE_SECRET", "REDIS_URL"):
            self.assertEqual(services["agent-worker"]["environment"][key], sandbox["environment"][key])

    def test_docker_overlay_limits_engine_access_and_disables_cube(self):
        class OverlayLoader(yaml.SafeLoader):
            pass

        OverlayLoader.add_constructor("!override", OverlayLoader.construct_mapping)
        base = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
        overlay = (PROJECT_ROOT / "docker-compose.sandbox-docker.yml").read_text(encoding="utf-8")
        services = yaml.load(overlay, Loader=OverlayLoader)["services"]
        sandbox = services["sandbox-service"]
        self.assertIn("depends_on: !override", overlay)
        self.assertEqual(set(sandbox["depends_on"]), {"postgres", "redis", "app-init"})
        self.assertEqual(sandbox["depends_on"]["app-init"]["condition"], "service_completed_successfully")
        self.assertEqual(sandbox["environment"]["SANDBOX_PROVIDER"], "docker")
        self.assertEqual(services["agent-worker"]["environment"]["SANDBOX_PROVIDER"], "docker")
        self.assertEqual(services["api"]["environment"]["SANDBOX_PROVIDER"], "docker")
        self.assertNotIn("SANDBOX_SERVICE_SECRET", services["api"]["environment"])
        self.assertEqual(sandbox["environment"]["CUBE_API_KEY"], "")
        *shares, socket = sandbox["volumes"]
        self.assertEqual(socket["target"], sandbox["environment"]["SANDBOX_DOCKER_SOCKET"])
        self.assertFalse(socket["bind"]["create_host_path"])
        root = sandbox["environment"]["SANDBOX_DOCKER_HOST_SAVE_DIR"]
        self.assertEqual(shares, [f"{root}/workspaces:/app/save/workspaces", f"{root}/skills:/app/save/skills:ro", f"{root}/skill-views:/app/save/skill-views"])
        for name in ("api", "agent-worker"):
            self.assertEqual(services[name]["volumes"], shares)
        for name in base:
            if name.startswith("cube"):
                self.assertEqual(services[name]["profiles"], ["cube"], name)

    def test_cube_preparation_validates_credentials_before_side_effects(self):
        prepare = PROJECT_ROOT / "docker/cube/prepare.py"
        config = dict.fromkeys(("CUBE_ADMIN_TOKEN", "CUBE_DB_PASSWORD", "CUBE_TEMPLATE_CALLBACK_TOKEN"), "a" * 32)
        config["CUBE_NODE_IP"] = "192.0.2.1"
        for key in config:
            with self.subTest(missing=key):
                # 禁用外部命令查找。若先调用 psql 会得到 FileNotFoundError。
                result = subprocess.run(
                    [sys.executable, "-I", str(prepare)], env={**config, key: "", "PATH": ""},
                    capture_output=True, text=True, timeout=5,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ValueError:", result.stderr)
                self.assertNotIn("FileNotFoundError", result.stderr)
