"""每次接收一个有明确类型和幂等键的会话事件。"""

from typing import Annotated, Literal

from fastapi import Header
from pydantic import BaseModel, Field

CommandKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128, pattern=r"\S")]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]


class WireModel(BaseModel, extra="forbid"):
    pass


class InputText(WireModel):
    type: Literal["input_text"]
    text: str


class InputImage(WireModel):
    type: Literal["input_image"]
    image_url: str = Field(min_length=1)


class InputMessage(WireModel):
    role: Literal["user"]
    content: list[InputText | InputImage]


class MessageOptions(WireModel):
    mode: Literal["follow_up", "steer", "reject"] = "follow_up"
    model: str | None = None
    attachment_file_ids: list[Identifier] = Field(default_factory=list)


class MessageEvent(WireModel):
    type: Literal["agent.session.input.message"]
    input: list[InputMessage] = Field(min_length=1, max_length=1)
    options: MessageOptions = Field(default_factory=MessageOptions)


class Answer(WireModel):
    type: Literal["answer"]
    answers: dict[str, str] = Field(min_length=1)


class ResumeEvent(WireModel):
    type: Literal["agent.session.input.resume"]
    turn_id: Identifier | None = None
    expected_run_id: Identifier
    waitpoint_id: Identifier | None = None
    root_thread_id: Identifier | None = None
    response: Answer


class CancelEvent(WireModel):
    type: Literal["agent.session.input.cancel"]
    turn_id: Identifier | None = None
    expected_run_id: Identifier


class ContinueEvent(WireModel):
    type: Literal["agent.session.input.continue"]


class InputControlEvent(WireModel):
    type: Literal["agent.session.input.promote", "agent.session.input.cancel_input"]
    input_id: Identifier


SessionEvent = Annotated[
    MessageEvent | ResumeEvent | CancelEvent | ContinueEvent | InputControlEvent, Field(discriminator="type"),
]


class SessionEventCreate(WireModel):
    events: list[SessionEvent] = Field(min_length=1, max_length=1)
