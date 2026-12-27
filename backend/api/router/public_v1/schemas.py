"""公开知识库接口仅接收检索参数，返回最小命中信息。"""

from pydantic import BaseModel, ConfigDict, Field


class PersonalBase(BaseModel):
    kb_id: str
    name: str


class PersonalQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kb_id: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")
    query: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")
    limit: int = Field(default=5, ge=1, le=20)


class PersonalHit(BaseModel):
    file_id: str
    file_name: str
    content: str
    score: float | None


class PersonalResults(BaseModel):
    kb_id: str
    hits: list[PersonalHit]
