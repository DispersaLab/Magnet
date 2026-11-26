from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictStr

from usagi.engine.backend import AsyncBackend, get_backend
from usagi.engine.vllm.async_vllm import AsyncVLLMEngine
from usagi.utils.config import settings

router = APIRouter()


class TokenizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: StrictStr
    prompt: StrictStr


@router.post("/tokenize")
async def tokenize(
    request: TokenizeRequest,
    backend: AsyncBackend = Depends(get_backend),
):
    strategy = backend.strategy
    if not isinstance(strategy, AsyncVLLMEngine):
        raise HTTPException(501, "Tokenization requires vllm-async")
    if request.model != settings.MODEL_NAME:
        raise HTTPException(404, "Unknown model")

    engine = strategy.engine
    if engine.model_config.is_encoder_decoder:
        raise HTTPException(501, "Only decoder-only text prompts are supported")
    try:
        inputs = engine.input_processor.input_preprocessor.preprocess(request.prompt)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if inputs["type"] != "token":
        raise HTTPException(501, "Only text token inputs are supported")
    tokens = inputs["prompt_token_ids"]
    return {
        "tokens": tokens,
        "count": len(tokens),
        "max_model_len": engine.model_config.max_model_len,
    }
