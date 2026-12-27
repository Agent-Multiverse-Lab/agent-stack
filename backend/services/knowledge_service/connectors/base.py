from dataclasses import dataclass

from backend.services.knowledge_service.base import BaseKnowledge


@dataclass
class KnowledgeBaseConfig:
    additional_params: dict
    query_options: dict


class ReadOnlyConnectors(BaseKnowledge):
    supports_document_read = False


class UpstreamError(ValueError):
    def __init__(self, message, *, code):
        self.code = code
        super().__init__(message)
