"""实体 Schema 的分层边界。"""

import ast
import unittest

from test import PROJECT_ROOT


class EntitySchemaBoundaryTest(unittest.TestCase):
    def test_entities_do_not_define_imperative_pydantic_validators(self):
        forbidden_validators = {
            "field_validator",
            "model_validator",
            "root_validator",
            "validator",
        }
        forbidden_methods = {"model_post_init", "__pydantic_post_init__"}
        api = PROJECT_ROOT / "backend" / "api"
        schemas = [*(api / "entities").glob("*.py"), *(api / "router").rglob("schemas.py")]

        violations: list[str] = []
        for path in sorted(schemas):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module is not None
                    and node.module.startswith("pydantic")
                ):
                    for name in node.names:
                        if name.name in forbidden_validators:
                            violations.append(f"{path.name}:{node.lineno} imports {name.name}")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name in forbidden_methods:
                        violations.append(f"{path.name}:{node.lineno} defines {node.name}")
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
                            violations.append(f"{path.name}:{node.lineno} uses {name}")

        self.assertEqual([], violations)
