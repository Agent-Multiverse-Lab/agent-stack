import json
import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from backend.services.agent_service.mem0_index import index_entry, prioritize


class Mem0IndexTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "MEM0_ALLOWED_UIDS": "alice", "MEM0_BASE_URL": "https://memory.example.org",
            "MEM0_API_KEY": "dummy",
        }))
        self.requests = []
        self.rows = []

        def respond(request):
            self.requests.append(request)
            return httpx.Response(200, json={"results": self.rows})

        client = httpx.AsyncClient
        self.enterContext(patch(
            "httpx.AsyncClient",
            side_effect=lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
        ))

    async def test_opt_in(self):
        await index_entry("bob", "private")
        await prioritize("alice", "", "x")
        await prioritize("alice", "query", "")
        with patch.dict(os.environ, MEM0_BASE_URL="http://memory.example.org"):
            await index_entry("alice", "private")
        with patch.dict(os.environ, MEM0_ALLOWED_UIDS=""):
            await prioritize("alice", "query", "x")
        self.assertFalse(self.requests)

    async def test_rank_only_current_local_paragraphs(self):
        self.rows = [
            {"user_id": "bob", "memory": "B"},
            {"user_id": "alice", "memory": "deleted"},
            {"user_id": "alice", "memory": "C"},
            {"user_id": "alice", "memory": "C"},
            None,
        ]
        result = await prioritize("alice", "q" * 3000, "A\n\nB\n\nC")
        self.assertEqual(result, "C\n\nA\n\nB")
        request, = self.requests
        self.assertEqual(request.url.path, "/v3/memories/search/")
        self.assertEqual(json.loads(request.content), {
            "query": "q" * 2048, "filters": {"user_id": "alice"}, "top_k": 5,
        })

    async def test_write_verbatim(self):
        await index_entry("alice", "只用中文")
        request, = self.requests
        self.assertEqual(request.headers["authorization"], "Token dummy")
        self.assertEqual(request.url.path, "/v3/memories/add/")
        self.assertEqual(json.loads(request.content), {
            "user_id": "alice", "infer": False,
            "messages": [{"role": "user", "content": "只用中文"}],
        })

    async def test_timeout(self):
        with patch("httpx.AsyncClient", side_effect=httpx.ReadTimeout("timeout")):
            with self.assertLogs(level="WARNING"):
                self.assertEqual(await prioritize("alice", "query", "local"), "local")
                await index_entry("alice", "entry")
