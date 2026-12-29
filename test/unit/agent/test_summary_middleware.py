import json
import unittest
from types import SimpleNamespace

from deepagents.backends import CompositeBackend, FilesystemBackend
from langgraph.constants import TAG_NOSTREAM

from backend.services.agent_service.base_context import BaseContext
from backend.services.agent_service.middlewares.summary_middleware import (
    DEFAULT_SUMMARY_PROMPT,
    S2CSummarizationMiddleware,
    _build_tool_result_preview,
    create_summary_middleware,
    create_summary_middleware_from_context,
)


class _DummyModel:
    _llm_type = "test-chat"
    profile = {"max_input_tokens": 128_000}

    def _get_ls_params(self):
        return {"ls_provider": "test"}

    def with_retry(self, **_kwargs):
        return self

    def invoke(self, _prompt, config=None):
        return SimpleNamespace(text="summary")

    async def ainvoke(self, prompt, config=None):
        return self.invoke(prompt, config=config)


def _backend():
    return CompositeBackend(
        default=FilesystemBackend(root_dir=".", virtual_mode=True),
        routes={},
        artifacts_root="/workspace/outputs",
    )


class SummaryMiddlewareTest(unittest.TestCase):
    def test_web_search_preview_retains_relevant_content_when_snippet_is_empty(self):
        result = {"results": [{
            "url": "https://example.org/page", "title": "Guide", "snippet": "",
            "relevant_content": "Visible evidence", "raw_content": "long text " * 200,
        }]}
        preview, omitted = _build_tool_result_preview(
            json.dumps(result), 128, tool_name="web_search", raw_content=result,
        )
        self.assertGreater(omitted, 0)
        self.assertEqual(json.loads(preview)["results"][0]["content_preview"], "Visible evidence")

    def test_factory_uses_workspace_output_paths_and_disables_streaming(self):
        middleware = create_summary_middleware(
            model=_DummyModel(),
            backend=_backend(),
            trigger=("tokens", 100 * 1024),
            keep=("messages", 10),
            summary_prompt=DEFAULT_SUMMARY_PROMPT,
            trim_tokens_to_summarize=100 * 1024,
        )

        self.assertIsInstance(middleware, S2CSummarizationMiddleware)
        self.assertEqual(
            middleware._history_path_prefix,
            "/workspace/outputs/conversation_history",
        )
        self.assertEqual(
            middleware._large_tool_results_prefix,
            "/workspace/outputs/large_tool_results",
        )
        self.assertIn(TAG_NOSTREAM, middleware._SUMMARY_INVOKE_CONFIG["tags"])

    def test_context_factory_maps_summary_configuration(self):
        context = BaseContext(
            model="run-specific/model",
            summary_threshold=64,
            summary_keep_messages=8,
            summary_tool_result_token_limit=256,
        )
        model = _DummyModel()

        middleware = create_summary_middleware_from_context(
            context,
            backend=_backend(),
            model=model,
        )

        self.assertEqual(middleware._lc_helper.trigger, ("tokens", 64 * 1024))
        self.assertEqual(middleware._lc_helper.keep, ("messages", 8))
        self.assertEqual(middleware.tool_result_offload_token_limit, 256)


if __name__ == "__main__":
    unittest.main()
