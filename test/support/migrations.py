"""按文件名加载需要独立验证的迁移。"""

import importlib.util

from test import PROJECT_ROOT


def migration(name):
    path = PROJECT_ROOT / "migrate/versions" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
