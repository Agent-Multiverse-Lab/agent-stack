"""知识库接口的异常映射。"""

from fastapi.routing import APIRoute

from backend.api.errors import knowledge_response


class KnowledgeRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            return await knowledge_response(handler(request))

        return handle
