import logging
from time import perf_counter
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from usagi.api.models.openai import ChatCompletionRequest, CompletionRequest
from usagi.engine.utils import list_models
from usagi.engine.backend import AsyncBackend, get_backend
from usagi.engine.vllm.async_vllm import AsyncVLLMEngine
from usagi.utils import fake_delay_if_needed
from usagi.utils.config import settings


logger = logging.getLogger(__name__)
router = APIRouter()

@router.get("/health")
async def health_check():
    """
    Checks the health of the API server.
    Returns a simple status message.
    """
    return {"status": "ok"}

@router.get("/models")
async def get_models() -> Response:
    """
    Returns a list of available models.
    Use Openai api.
    """
    started = perf_counter()
    models = list_models()
    logger.debug("list_models took %.3f ms", (perf_counter() - started) * 1000)
    return JSONResponse(status_code=200, content=models.model_dump())

@router.get("/status")
async def get_status():
    """
    Returns the current status of the Usagi API.
    """
    return {"status": "running", "version": "0.1.0"}

@router.post("/chat/completions")
async def chat_completion(request: ChatCompletionRequest, raw_request: Request, backend: AsyncBackend = Depends(get_backend)) -> Response:
    """
    Handles OpenAI-compatible chat completion requests.
    """
    await fake_delay_if_needed()
    return await backend.generate(request, raw_request)

@router.post("/completions")
async def completion(request: CompletionRequest, raw_request: Request, backend: AsyncBackend = Depends(get_backend)) -> Response:
    """
    Handles OpenAI-compatible completion requests.
    """
    await fake_delay_if_needed()
    return await backend.completion(request, raw_request)


@router.post("/completions/render")
async def render(
    request: CompletionRequest,
    backend: AsyncBackend = Depends(get_backend),
):
    strategy = backend.strategy
    if not isinstance(strategy, AsyncVLLMEngine):
        raise HTTPException(501, "Rendering requires vllm-async")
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
    return {"token_ids": inputs["prompt_token_ids"]}
