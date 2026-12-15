import logging
import os
from argparse import Namespace
import time
from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from collections.abc import AsyncGenerator
from transformers import AutoTokenizer
from vllm import LLM, SamplingParams, EngineArgs
from usagi.engine.backend import Strategy
from vllm.utils import random_uuid
from usagi.engine.utils import download_model, is_model_downloaded
from usagi.utils.config import settings
from usagi.api.models.openai import (
    ChatCompletionResponseChoice, 
    CompletionRequest, 
    CompletionResponseChoice, 
    Delta,
    Message, 
    ChatCompletionResponse, 
    ChatCompletionRequest, 
    CompletionResponse, 
    Usage
)

# Configure logging
logger = logging.getLogger(__name__)

class SyncVLLMEngine(Strategy):
    def __init__(self, args: Namespace) -> None:
        """
        Initialize the SyncVLLMEngine with the given arguments.
        Args:
            args (Namespace): The arguments for configuring the VLLM engine.
        """
    
        try:
            engine_args = EngineArgs.from_cli_args(args)

            model_name = engine_args.model

            ## This is tricky, because vLLM hardcoded Qwen3-0.6b in the default config
            ## Solution: Give priority to the ENV 
            if settings.MODEL_NAME:
                model_name = settings.MODEL_NAME

            # Check if the model is already downloaded, otherwise download it
            # TODO: Move this elsewhere
            if not is_model_downloaded(model_name):
                download_model(model_name)

            engine_args.model = os.path.join(settings.STORAGE_PATH, model_name)

            # Init tokenizer using the tokenizer downloaded 
            self.tokenizer = AutoTokenizer.from_pretrained(engine_args.model)
            
            if os.getenv("VLLM_ENABLE_V1_MULTIPROCESSING") == "0": # Valid only for lambda deployements
                engine_args.mm_processor_cache_gb = 0

            # Init vLLM
            logger.info("Initializing SyncVLLMEngine with args: %s", args)

            self.engine = LLM(**vars(engine_args))
            
        except Exception as e:
            logger.error(f"Error initializing SyncVLLMEngine: {e}")
            raise e
    
    def _empty_response(self, request: ChatCompletionRequest | CompletionRequest, prompt: str) -> Response:
        prompt_tokens = len(self.tokenizer.encode(prompt, add_special_tokens=True))
        fields = {
            "id": f"cmpl-{random_uuid()}",
            "model": settings.MODEL_NAME,
            "created": int(time.time()),
            "usage": Usage(prompt_tokens=prompt_tokens, completion_tokens=0, total_tokens=prompt_tokens),
        }
        if isinstance(request, ChatCompletionRequest):
            response = ChatCompletionResponse(
                **fields,
                object="chat.completion.chunk" if request.stream else "chat.completion",
                choices=[ChatCompletionResponseChoice(
                    index=i,
                    delta=Delta(role="assistant", content="") if request.stream else None,
                    message=None if request.stream else Message(role="assistant", content=""),
                    finish_reason="length",
                ) for i in range(request.n)],
            )
        else:
            response = CompletionResponse(
                **fields,
                object="text_completion.chunk" if request.stream else "text_completion",
                choices=[CompletionResponseChoice(index=i, text="", finish_reason="length")
                         for i in range(request.n)],
            )
        if not request.stream:
            return JSONResponse(status_code=200, content=response.model_dump())

        async def stream_result() -> AsyncGenerator[bytes, None]:
            yield f"data: {response.model_dump_json()}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

        return StreamingResponse(stream_result(), media_type="text/event-stream")

    async def generate(self, request: ChatCompletionRequest, raw_request: Request) -> Response:
        """
        Generate a chat completion response based on the given request.
        Args:
            request (ChatCompletionRequest): The chat completion request.
            raw_request (Request): The raw FastAPI request.
        Returns:
            ChatCompletionResponse: The generated chat completion response.
        """
        
        logger.info("Forwarding request to vLLM engine...")

        try:
            # Apply chat template to the messages
            prompt = self.tokenizer.apply_chat_template(
                conversation=[{"role": msg.role, "content": msg.content} for msg in request.messages],
                tokenize=False,
                add_generation_prompt=True
            )

            # Create sampling parameters
            if request.max_tokens == 0:
                return self._empty_response(request, prompt)

            sampling_params = SamplingParams(
                n=request.n,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                top_k=request.top_k,
                top_p=request.top_p,
                frequency_penalty=request.frequency_penalty,
                presence_penalty=request.presence_penalty
            )

            # Generate response using vLLM
            request_id = f"cmpl-{random_uuid()}"
            result_generator = self.engine.generate(prompt, sampling_params)

            # Non-streaming response
            choices = []
            # Btw, there should be only one result (excluding choices)
            final_result = None
            for result in result_generator:
                final_result = result
                for output in result.outputs:
                    choice = ChatCompletionResponseChoice(
                        index=output.index,
                        message=Message(role="assistant", content=output.text),
                        finish_reason=output.finish_reason
                    )
                    choices.append(choice)
            
            # Provide metrics
            prompt_tokens = 0
            completion_tokens = 0

            if final_result is not None:
                if final_result.prompt_token_ids is not None:
                    prompt_tokens = len(final_result.prompt_token_ids)
                if final_result.outputs is not None:
                    completion_tokens = sum(len(output.token_ids) for output in final_result.outputs)

            usage = Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens
            )

            response = ChatCompletionResponse(
                id=request_id,
                choices=choices,
                model=settings.MODEL_NAME,
                usage=usage,
                object="chat.completion",
                created=int(time.time())
            )

            return JSONResponse(status_code=200, content=response.model_dump())
        
        except Exception as e:
            logger.error(f"Error during chat completion: {e}", exc_info=True)
            return JSONResponse(status_code=500, content={"error": str(e)})


    async def completion(self, request: CompletionRequest, raw_request: Request) -> Response:
        """
        Generate a completion response based on the given request.
        Args:
            request (CompletionRequest): The completion request.
            raw_request (Request): The raw FastAPI request.
        Returns:
            CompletionResponse: The generated completion response.
        """

        logger.info("Forwarding completion request to vLLM engine...")
        try:
            if request.max_tokens == 0:
                return self._empty_response(request, request.prompt)

            sampling_params = SamplingParams(
                n=request.n,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                top_k=request.top_k,
                top_p=request.top_p,
                frequency_penalty=request.frequency_penalty,
                presence_penalty=request.presence_penalty
            )

            request_id = f"cmpl-{random_uuid()}"
            result_generator = self.engine.generate(request.prompt, sampling_params)

            
            choices = []
            final_result = None
            for result in result_generator:
                final_result = result
                for output in result.outputs:
                    choice = CompletionResponseChoice(
                        index=output.index,
                        text=output.text,
                        finish_reason=output.finish_reason
                    )
                    choices.append(choice)

            # Provide metrics
            prompt_tokens = 0
            completion_tokens = 0
            if final_result is not None:
                if final_result.prompt_token_ids is not None:
                    prompt_tokens = len(final_result.prompt_token_ids)
                if final_result.outputs is not None:
                    completion_tokens = sum(len(output.token_ids) for output in final_result.outputs)

            usage = Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens
            )

            response = CompletionResponse(
                id=request_id,
                choices=choices,
                model=settings.MODEL_NAME,
                usage=usage,
                object="text_completion",
                created=int(time.time())
            )

            return JSONResponse(status_code=200, content=response.model_dump())
        
        except Exception as e:
            logger.error(f"Error during completion: {e}", exc_info=True)
            return JSONResponse(status_code=500, content={"error": str(e)})

# TODO: Add streaming support