"""知识库接口的异常映射与文件响应。"""

from fastapi.routing import APIRoute

from backend.api.entities.knowledge import KnowledgeFileResponse
from backend.api.errors import knowledge_response


class KnowledgeRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            return await knowledge_response(handler(request))

        return handle


def serialize_knowledge_file(knowledge_file) -> KnowledgeFileResponse:
    """将知识文件模型转换为 API 响应。"""
    return KnowledgeFileResponse(
        file_id=knowledge_file.file_id,
        kb_id=knowledge_file.kb_id,
        folder_id=knowledge_file.folder_id,
        original_file_name=knowledge_file.original_file_name,
        original_object_name=knowledge_file.original_object_name,
        markdown_object_name=knowledge_file.markdown_object_name,
        content_type=knowledge_file.content_type,
        file_size=knowledge_file.file_size,
        status=knowledge_file.status,
        error_message=knowledge_file.error_message,
        created_at=knowledge_file.created_at,
        updated_at=knowledge_file.updated_at,
    )
