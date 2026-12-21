"""为集成测试的每个顶层会话准备独立的项目和工作目录。"""

import tempfile
from unittest.mock import patch
from uuid import uuid4

from backend.configs import config
from backend.database.models import AgentSession, Project
from backend.workspace.bindings import user_workspace


def project_session(case, **fields) -> AgentSession:
    if not hasattr(case, "workspace_data"):
        case.workspace_data = case.enterContext(tempfile.TemporaryDirectory())
        case.enterContext(patch.object(config, "user_data_dir", case.workspace_data))
    uid = fields["uid"]
    identifier = str(uuid4())
    path = f"projects/{identifier}"
    (user_workspace(uid, create=True) / path).mkdir(parents=True)
    project = Project(uid=uid, project_id=identifier, name="Test", directory_mode="linked", workdir_path=path)
    return AgentSession(project=project, **fields)


def bind_context(case, context):
    data = case.enterContext(tempfile.TemporaryDirectory())
    case.enterContext(patch.object(config, "user_data_dir", data))
    context.workdir_path = "projects/test"
    (user_workspace(context.uid, create=True) / context.workdir_path).mkdir(parents=True)
