from pydantic import BaseModel
from typing import Any


class PushRequest(BaseModel):
    """A single request inside a batch sent by the scheduler."""
    request_id: str
    payload: dict[str, Any]  # Raw OpenAI request body
    kv_score: int = 0            # Consecutive KV blocks matched at routing time
    total_input_tokens: int = 0  # Total input tokens in the request prompt


class PushBatch(BaseModel):
    """Batch of requests pushed by the scheduler Executor."""
    instance_id: int
    requests: list[PushRequest]