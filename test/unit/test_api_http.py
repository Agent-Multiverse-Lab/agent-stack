"""HTTP 适配层的冲突状态码、上传边界和响应头。"""

import unittest
from tempfile import TemporaryFile

from fastapi import HTTPException, UploadFile

from backend.api.errors import agent_response, knowledge_response
from backend.api.responses.files import download_response
from backend.api.sse import event_stream
from backend.api.uploads import MAX_DOCUMENT_SIZE, prepare_attachment_uploads
from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.knowledge_service.errors import KnowledgeConflict


class ApiHttpTest(unittest.IsolatedAsyncioTestCase):
    async def test_conflicts_and_invalid_input_keep_their_status_codes(self):
        async def fail(error):
            raise error

        for respond, error, expected in (
            (knowledge_response, KnowledgeConflict("revision"), 409),
            (knowledge_response, ValueError("input"), 422),
            (agent_response, AgentRunConflictError("run"), 409),
            (agent_response, KnowledgeConflict("revision"), 422),
        ):
            with self.subTest(error=error, expected=expected):
                with self.assertRaises(HTTPException) as caught:
                    await respond(fail(error))
                self.assertEqual(expected, caught.exception.status_code)
                self.assertEqual(str(error), caught.exception.detail)

        with self.assertRaises(HTTPException) as caught:
            await agent_response(fail(ValueError("cursor")), invalid=400)
        self.assertEqual(400, caught.exception.status_code)

    async def test_attachment_size_limit_reads_only_one_extra_byte(self):
        with TemporaryFile() as file:
            file.truncate(MAX_DOCUMENT_SIZE)
            upload = UploadFile(file, filename="note.TXT")
            (item,) = await prepare_attachment_uploads([upload])
            self.assertEqual(len(item.content), MAX_DOCUMENT_SIZE)
            file.write(b"ab")
            file.seek(0)
            with self.assertRaises(HTTPException) as caught:
                await prepare_attachment_uploads([upload])
            self.assertEqual(400, caught.exception.status_code)
            self.assertEqual(MAX_DOCUMENT_SIZE + 1, file.tell())

    def test_download_keeps_content_type_and_encodes_the_filename(self):
        response = download_response(b"data", "文 档/a.pdf", media_type="application/pdf")
        self.assertEqual("application/pdf", response.headers["content-type"])
        self.assertEqual("attachment; filename*=UTF-8''%E6%96%87%20%E6%A1%A3%2Fa.pdf", response.headers["content-disposition"])

    def test_event_stream_disables_proxy_buffering_and_caching(self):
        response = event_stream(iter(()))
        self.assertEqual("text/event-stream", response.media_type)
        self.assertEqual("no-cache", response.headers["cache-control"])
        self.assertEqual("no", response.headers["x-accel-buffering"])
