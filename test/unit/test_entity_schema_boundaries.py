"""路由与业务模型的声明式校验边界。"""

import ast
import unittest

from test import PROJECT_ROOT


class EntitySchemaBoundaryTest(unittest.TestCase):
    def test_router_models_are_grouped_in_schemas(self):
        root = PROJECT_ROOT / "backend" / "api" / "router"
        violations = []
        for path in sorted(root.rglob("*.py")):
            if path.name == "schemas.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and any(
                    isinstance(base, ast.Name) and base.id == "BaseModel"
                    or isinstance(base, ast.Attribute) and base.attr == "BaseModel"
                    for base in node.bases
                ):
                    violations.append(f"{path.relative_to(root)}:{node.lineno} defines {node.name}")
        self.assertEqual([], violations)

    def test_schemas_do_not_define_imperative_pydantic_validators(self):
        forbidden_validators = {
            "field_validator",
            "model_validator",
            "root_validator",
            "validator",
        }
        forbidden_methods = {"model_post_init", "__pydantic_post_init__"}
        backend = PROJECT_ROOT / "backend"
        schemas = {
            *backend.rglob("schemas.py"),
            backend / "services" / "agent_service" / "schedules.py",
            backend / "services" / "extension_service" / "skills" / "service.py",
            backend / "services" / "extension_service" / "tools" / "service.py",
            backend / "services" / "workspace_service" / "files.py",
        }

        violations: list[str] = []
        for path in sorted(schemas):
            relative_path = path.relative_to(backend)
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module is not None
                    and node.module.startswith("pydantic")
                ):
                    for name in node.names:
                        if name.name in forbidden_validators:
                            violations.append(f"{relative_path}:{node.lineno} imports {name.name}")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name in forbidden_methods:
                        violations.append(f"{relative_path}:{node.lineno} defines {node.name}")
                    for decorator in node.decorator_list:
                        target = decorator.func if isinstance(decorator, ast.Call) else decorator
                        name = (
                            target.id
                            if isinstance(target, ast.Name)
                            else target.attr
                            if isinstance(target, ast.Attribute)
                            else None
                        )
                        if name in forbidden_validators:
                            violations.append(f"{relative_path}:{node.lineno} uses {name}")

        self.assertEqual([], violations)
