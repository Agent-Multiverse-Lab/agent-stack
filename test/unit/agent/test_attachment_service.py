"""附件引用的 UUID 契约。"""

import unittest

from backend.services.agent_service import attachments as attachment_service


class AttachmentReferenceTest(unittest.TestCase):
    def test_attachment_file_ids_are_uuid4_and_deduplicated(self):
        file_id = "759b114e-90d6-42d2-a052-bdccaa40c7b6"

        self.assertEqual(
            [file_id],
            attachment_service.attachment_file_ids(
                {"attachment_file_ids": [file_id, file_id]}
            ),
        )
        with self.assertRaisesRegex(ValueError, "UUID4"):
            attachment_service.attachment_file_ids(
                {"attachment_file_ids": ["invalid"]}
            )
