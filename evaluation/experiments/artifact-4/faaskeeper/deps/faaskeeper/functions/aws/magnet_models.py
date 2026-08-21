from pydantic import BaseModel
from typing import Any


class PushRequest(BaseModel):
    """A single request inside a batch sent by the scheduler."""
    request_id: str
    payload: dict[str, Any]
    entry_ts: float = 0.0



class PushBatch(BaseModel):
    """Batch of requests pushed by the scheduler Executor."""
    instance_id: int
    requests: list[PushRequest]