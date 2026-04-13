import logging
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from usagi.api.models.openai import ChatCompletionRequest, CompletionRequest
from usagi.engine.utils import list_models
from usagi.engine.backend import AsyncBackend, get_backend
from usagi.utils import fake_delay_if_needed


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
    models = list_models()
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


