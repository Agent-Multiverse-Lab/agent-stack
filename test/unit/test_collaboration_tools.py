import unittest

from langchain_core.utils.function_calling import convert_to_openai_tool

from backend.services.extension_service.tools.builtin.collaboration import COLLABORATION_TOOLS
from backend.services.extension_service.tools.service import list_tools


class CollaborationToolsTest(unittest.TestCase):
    def test_registry_and_model_schema_do_not_expose_caller_identity(self):
        args = {
            "list_agents": set(),
            "create_session": {"name", "description", "agent_id", "mode"},
            "list_sessions": {"scope", "offset"},
            "send_message": {"target", "content"},
            "wait_sessions": {"targets", "after_cursor", "timeout_seconds"},
            "submit_input": {"target", "description"},
            "get_result": {"input_id", "turn_id"},
            "wait_inputs": {"input_ids", "timeout_seconds"},
            "spawn_agent": {"agent_slug", "description"},
            "send_task": {"thread_id", "description"},
            "get_turn": {"turn_id"},
            "wait_for_turns": {"turn_ids", "mode"},
            "cancel_turn": {"turn_id"},
        }
        self.assertEqual({tool.name for tool in COLLABORATION_TOOLS}, set(args))
        self.assertEqual({item.slug for item in list_tools(category="collaboration")}, set(args))
        for tool in COLLABORATION_TOOLS:
            schema = convert_to_openai_tool(tool)["function"]["parameters"]
            self.assertEqual(set(schema["properties"]), args[tool.name])
            self.assertTrue(tool.description)
