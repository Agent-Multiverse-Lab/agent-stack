"""应用管理和只面向终端身份的调用协议。"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")]
EXTERNAL_ID = r"^[a-zA-Z0-9][a-zA-Z0-9_.@:-]{0,127}$"


class CreateApp(BaseModel, extra="forbid"):
    name: Name
    agent_id: str = Field(min_length=1, max_length=64, pattern=r"^[^\x00]+$")
    model_spec: str = Field(max_length=256, pattern=r"^[^:\x00]+:[^\x00]+$")


class UpdateApp(BaseModel, extra="forbid"):
    name: Name | None = None
    enabled: bool | None = Field(None, strict=True)


class RegisterUser(BaseModel, extra="forbid"):
    external_id: str = Field(pattern=EXTERNAL_ID)


class UserStatus(BaseModel, extra="forbid"):
    enabled: bool = Field(strict=True)


class CreateKey(BaseModel, extra="forbid"):
    name: Name
    days: int | None = Field(None, ge=1, le=365, strict=True)


class IssuedKey(BaseModel):
    id: str
    secret: str


class KeySummary(BaseModel):
    id: str
    name: str
    suffix: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    valid: bool


class EndUserSummary(BaseModel):
    id: int
    external_id: str
    enabled: bool
    created_at: datetime
    input_count: int


class AppSummary(BaseModel):
    id: str
    name: str
    agent_id: str
    model_spec: str
    enabled: bool
    keys: list[KeySummary]
    users: list[EndUserSummary]
    input_count: int


class StartSession(BaseModel, extra="forbid"):
    title: str | None = Field(None, max_length=255, pattern=r"^[^\x00]*$")


class SendInput(BaseModel, extra="forbid"):
    text: str = Field(min_length=1, max_length=32000, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")


class SessionInfo(BaseModel):
    session_id: str
    title: str
    agent_id: str


class SessionList(BaseModel):
    items: list[SessionInfo]
    next_cursor: str | None


class AnswerInput(BaseModel, extra="forbid"):
    waitpoint_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    answers: dict[
        Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^[^\x00]+$")],
        Annotated[str, StringConstraints(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")],
    ] = Field(min_length=1, max_length=128)


class Choice(BaseModel):
    label: str
    value: str


class Question(BaseModel):
    question_id: str
    question: str
    tool_name: str | None = None
    options: list[Choice]


class PendingInteraction(BaseModel):
    waitpoint_id: str
    name: Literal["ask_user", "tool_approval"]
    source: Literal["agent", "subagent"]
    questions: list[Question]


class InputResult(BaseModel):
    input_id: str
    status: str
    output: str | None = None
    pending_interaction: PendingInteraction | None = None
