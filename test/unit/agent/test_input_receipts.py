"""输入回执只允许重放相同操作和相同意图。"""

import pytest

from backend.services.agent_service.errors import AgentRunConflictError
from backend.services.agent_service.models.inputs import AgentInputReceipt
from backend.services.agent_service.receipts import intent_hash, require_replay


@pytest.fixture
def receipt():
    intent = {"text": "比较图像", "options": {"files": ["a", "b"], "model": "vision"}}
    return AgentInputReceipt(event_type="message", intent_hash=intent_hash(intent), response={"input_id": "i-1"})


def test_replay_accepts_reordered_object_keys_without_changing_the_response(receipt):
    retry = {"options": {"model": "vision", "files": ["a", "b"]}, "text": "比较图像"}
    require_replay(receipt, "message", intent_hash(retry))
    assert receipt.response == {"input_id": "i-1"}


@pytest.mark.parametrize(("event", "files"), [("resume", ["a", "b"]), ("message", ["b", "a"]), ("message", ["a"])])
def test_replay_rejects_changes_to_operation_or_ordered_inputs(receipt, event, files):
    retry = {"text": "比较图像", "options": {"files": files, "model": "vision"}}
    with pytest.raises(AgentRunConflictError, match="Idempotency-Key"):
        require_replay(receipt, event, intent_hash(retry))


@pytest.mark.parametrize("number", [float("inf"), float("-inf"), float("nan")])
def test_non_json_numbers_cannot_be_recorded_as_intent(number):
    with pytest.raises(ValueError):
        intent_hash({"options": {"temperature": number}})
