from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
import asyncio
import csv
import logging
import os
import time
from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from transformers import AutoTokenizer
from vllm import AsyncEngineArgs, AsyncLLMEngine, SamplingParams
from vllm.v1.metrics.stats import RequestStateStats
from typing import List
from vllm.utils import random_uuid
from usagi.utils.config import settings
from collections.abc import AsyncGenerator
from usagi.engine.backend import Strategy
from usagi.engine.utils import download_model, is_model_downloaded
from usagi.api.models.openai import (
    ChatCompletionResponseChoice, 
    CompletionRequest, 
    CompletionResponseChoice, 
    Message, 
    Delta, 
    ChatCompletionResponse, 
    ChatCompletionRequest, 
    CompletionResponse, 
    Usage,
    PromptTokenUsageInfo
)

# Configure logging
logger = logging.getLogger(__name__)


class AsyncVLLMEngine(Strategy):
    def __init__(self, args: Namespace, metrics: bool = False, metrics_dir: str = "metrics") -> None:
        """
        Initialize the AsyncVLLMEngine with the given arguments.
        Args:
            args (Namespace): The arguments for configuring the VLLM engine.
            metrics (bool): Whether to enable metrics collection.
            metrics_dir (str): Directory to save metrics.
        """
        
        try:
            # Metrics setup
            self.metrics = metrics
            self.metrics_dir = metrics_dir
            self.metrics_file = None

            self.metrics_queue = asyncio.Queue()

            if self.metrics:
                if not os.path.exists(self.metrics_dir):
                    os.makedirs(self.metrics_dir)

                filename = "metrics.csv"
                self.metrics_file = os.path.join(self.metrics_dir, filename)
                self.metrics_fh = open(self.metrics_file, "w", newline='')
                self.metrics_writer = csv.writer(self.metrics_fh)
                self.metrics_writer.writerow(["request_id", "timestamp", "queue_time", "processing_time", "e2e_latency", "prefill", "prompt_tokens", "completion_tokens", "cached_tokens"])
                self.metrics_fh.flush()
                logger.info(f"Metrics collection enabled. Saving to {self.metrics_file}")

            # Init vLLM

            engine_args = AsyncEngineArgs.from_cli_args(args)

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
        
            # This workaround is needed for deployment on lambda, it avoid failure when using the custom UniProc Executor (see the Dockerfile example/aws_lambda/Dockerfile.exp)
            if os.getenv("VLLM_ENABLE_V1_MULTIPROCESSING") == "0":
                engine_args.mm_processor_cache_gb = 0

            if self.metrics:
                self.metrics_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metrics-writer")
                self.metrics_task = asyncio.create_task(self._metrics_writer_loop())

            # Init vLLM
            logger.info("Initializing AsyncVLLMEngine with args: %s", args)
            self.engine = AsyncLLMEngine.from_engine_args(engine_args)

        except Exception as e:
            logger.error(f"Error initializing AsyncVLLMEngine: {e}")
            raise e

    async def _metrics_writer_loop(self):
        """Writes metrics to files asynchronously."""
        logger.info("Starting metrics writer loop...")
        while True:
            try:
                entry = await self.metrics_queue.get()

                req_id, arrival_time_wall, queue_ts, scheduled_ts, end_time_ts, first_token_ts, prompt_tokens, completion_tokens = (
                    entry["request_id"],
                    entry["arrival_time_wall"],
                    entry["queue_ts"],
                    entry["scheduled_ts"],
                    entry["end_time_ts"],
                    entry["first_token_ts"],
                    entry["prompt_tokens"],
                    entry["completion_tokens"],
                )

                queue_time = scheduled_ts - queue_ts
                e2e_latency = end_time_ts - queue_ts
                processing_time = end_time_ts - scheduled_ts
                prefill = first_token_ts - scheduled_ts

                row = [req_id, arrival_time_wall, queue_time, processing_time, e2e_latency, prefill, prompt_tokens, completion_tokens, entry.get("cached_tokens")]

                loop = asyncio.get_running_loop()
                await loop.run_in_executor(self.metrics_executor, self._write_metric_to_disk, row)
                
            except Exception as e:
                logger.error(f"Error in metrics writer loop: {e}")

    def _write_metric_to_disk(self, row: list[str | float]):
        """I/O blocking function, to be executed in an executor."""
        if not self.metrics_file or not row:
            return
        try:
            self.metrics_writer.writerow(row)
            self.metrics_fh.flush()
        except Exception as e:
            logger.error(f"Failed to write metric to disk: {e}")

    def _empty_response(self, request: ChatCompletionRequest | CompletionRequest, prompt: str) -> Response:
        inputs = self.engine.input_processor.input_preprocessor.preprocess(prompt)
        prompt_tokens = len(inputs["prompt_token_ids"])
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

        arrival_time_wall = time.time()

        try:
            # Apply chat template to the messages
            prompt = self.tokenizer.apply_chat_template(
                conversation=[{"role": msg.role, "content": msg.content} for msg in request.messages],
                tokenize=False,
                add_generation_prompt=True,
            )

            if request.max_tokens == 0:
                return self._empty_response(request, prompt)

            # Create sampling parameters
            sampling_params = SamplingParams(
                n=request.n,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                top_k=request.top_k,
                top_p=request.top_p,
                frequency_penalty=request.frequency_penalty,
                presence_penalty=request.presence_penalty,
            )

            # Generate response using vLLM
            request_id = f"cmpl-{random_uuid()}"
            results_generator = self.engine.generate(prompt, sampling_params, request_id)

            async def stream_results() -> AsyncGenerator[bytes, None]:
                previous_texts = [""] * request.n  # Track previous text for delta
                first_chunk = True
                
                async for result in results_generator:
                    choices = []
                    for output in result.outputs:
                        # Calculate delta (incremental text)
                        previous_text = previous_texts[output.index]
                        current_text = output.text
                        delta_text = current_text[len(previous_text):]
                        
                        # Update tracking
                        previous_texts[output.index] = current_text
                        
                        # Create delta choice
                        delta = Delta(
                            role="assistant" if first_chunk else None,
                            content=delta_text if delta_text else None
                        )
                        
                        choice = ChatCompletionResponseChoice(
                            index=output.index,
                            delta=delta,
                            finish_reason=output.finish_reason,
                        )
                        choices.append(choice)
                    
                    first_chunk = False
                    
                    # Calculate usage
                    prompt_tokens = len(result.prompt_token_ids) if result.prompt_token_ids else 0
                    completion_tokens = sum(len(output.token_ids) for output in result.outputs) if result.outputs else 0
                    usage = Usage(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=prompt_tokens + completion_tokens,
                        prompt_tokens_details=PromptTokenUsageInfo(
                            cached_tokens=result.num_cached_tokens
                        ),
                    )

                    response = ChatCompletionResponse(
                        id=request_id,
                        choices=choices,
                        model=settings.MODEL_NAME,
                        usage=usage,
                        object="chat.completion.chunk",
                        created=int(time.time())
                    )
                    
                    # SSE format
                    yield f"data: {response.model_dump_json()}\n\n".encode("utf-8")

                    if result.finished and self.metrics:
                        if result.metrics is not None:
                            if isinstance(result.metrics, RequestStateStats):
                                prompt_tokens = len(result.prompt_token_ids) if result.prompt_token_ids else 0
                                completion_tokens = sum(len(o.token_ids) for o in result.outputs) if result.outputs else 0
                                await self.metrics_queue.put({
                                    "request_id": request_id,
                                    "arrival_time_wall": arrival_time_wall,
                                    "queue_ts": result.metrics.queued_ts,
                                    "scheduled_ts": result.metrics.scheduled_ts,
                                    "end_time_ts": result.metrics.last_token_ts,
                                    "first_token_ts": result.metrics.first_token_ts,
                                    "prompt_tokens": prompt_tokens,
                                    "completion_tokens": completion_tokens,
                                    "cached_tokens": getattr(result, "num_cached_tokens", None),
                                })
                        else:
                            logger.info(f"No metrics available for request {request_id}")
                # Send [DONE]
                yield b"data: [DONE]\n\n"

            if request.stream is True:
                return StreamingResponse(stream_results(), media_type="text/event-stream")

            # Non-streaming response
            dummy = ChatCompletionResponseChoice(
                index=0,
                message=Message(role="assistant", content=""),
                finish_reason="stop"
            )
            choices = [dummy for _ in range(request.n)]

            final_result = None
            async for result in results_generator:
                final_result = result
                for output in result.outputs:
                    choice = ChatCompletionResponseChoice(
                        index=output.index,
                        message=Message(role="assistant", content=output.text),
                        finish_reason=output.finish_reason,
                    )
                    choices[output.index] = choice
            
            prompt_tokens = 0
            completion_tokens = 0
            if final_result is not None:
                if final_result.prompt_token_ids is not None:
                    prompt_tokens = len(final_result.prompt_token_ids)
                if final_result.outputs is not None:
                    completion_tokens = sum(len(output.token_ids) for output in final_result.outputs)

            if self.metrics and final_result is not None:
                if final_result.metrics is not None:
                    if isinstance(final_result.metrics, RequestStateStats):
                        await self.metrics_queue.put({
                            "request_id": request_id,
                            "arrival_time_wall": arrival_time_wall,
                            "queue_ts": final_result.metrics.queued_ts,
                            "scheduled_ts": final_result.metrics.scheduled_ts,
                            "end_time_ts": final_result.metrics.last_token_ts,
                            "first_token_ts": final_result.metrics.first_token_ts,
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "cached_tokens": getattr(final_result, "num_cached_tokens", None),
                        })
                else:
                    logger.info(f"No metrics available for request {request_id}")

            usage = Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                prompt_tokens_details=PromptTokenUsageInfo(
                    cached_tokens=getattr(final_result, "num_cached_tokens", None)
                ),
            )

            response = ChatCompletionResponse(
                id=request_id,
                choices=choices,
                model=settings.MODEL_NAME,
                usage=usage,
                object="chat.completion",
                created=int(time.time()),
            )

            # Return dict (parsed from JSON)
            return JSONResponse(
                status_code=200,
                content=response.model_dump()
            )
        
        except Exception as e:
            logger.error(f"Error during chat completion: {e}", exc_info=True)
            return JSONResponse(
                status_code=500,
                content={"error": str(e)}
            )

    async def completion(self, request: CompletionRequest, raw_request: Request) -> Response:
        """
        Generate a completion response based on the given request.
        """

        arrival_time_wall = time.time()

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
                presence_penalty=request.presence_penalty,
            )

            request_id = f"cmpl-{random_uuid()}"
            results_generator = self.engine.generate(request.prompt, sampling_params, request_id)

            async def stream_result() -> AsyncGenerator[bytes, None]:
                previous_texts = [""] * request.n  # Track previous text for delta
                
                async for result in results_generator:
                    choices = []
                    for output in result.outputs:
                        # Calculate delta (incremental text)
                        previous_text = previous_texts[output.index]
                        current_text = output.text
                        delta_text = current_text[len(previous_text):]
                        
                        # Update tracking
                        previous_texts[output.index] = current_text
                        
                        choice = CompletionResponseChoice(
                            index=output.index,
                            text=delta_text,  # Send incremental text
                            finish_reason=output.finish_reason,
                        )
                        choices.append(choice)

                    # Calculate usage
                    prompt_tokens = len(result.prompt_token_ids) if result.prompt_token_ids else 0
                    completion_tokens = sum(len(output.token_ids) for output in result.outputs) if result.outputs else 0
                    usage = Usage(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=prompt_tokens + completion_tokens,
                        prompt_tokens_details=PromptTokenUsageInfo(
                            cached_tokens=result.num_cached_tokens
                        ),
                    )
                    
                    response = CompletionResponse(
                        id=request_id,
                        choices=choices,
                        model=settings.MODEL_NAME,
                        usage=usage,
                        object="text_completion.chunk",
                        created=int(time.time())
                    )
                    
                    # SSE format
                    yield f"data: {response.model_dump_json()}\n\n".encode("utf-8")
                    
                    if result.finished and self.metrics:
                        if result.metrics is not None:
                            if isinstance(result.metrics, RequestStateStats):
                                prompt_tokens = len(result.prompt_token_ids) if result.prompt_token_ids else 0
                                completion_tokens = sum(len(o.token_ids) for o in result.outputs) if result.outputs else 0
                                await self.metrics_queue.put({
                                    "request_id": request_id,
                                    "arrival_time_wall": arrival_time_wall,
                                    "queue_ts": result.metrics.queued_ts,
                                    "scheduled_ts": result.metrics.scheduled_ts,
                                    "end_time_ts": result.metrics.last_token_ts,
                                    "first_token_ts": result.metrics.first_token_ts,
                                    "prompt_tokens": prompt_tokens,
                                    "completion_tokens": completion_tokens,
                                    "cached_tokens": getattr(result, "num_cached_tokens", None),
                                })
                        else:
                            logger.info(f"No metrics available for request {request_id}")
                # Send [DONE]
                yield b"data: [DONE]\n\n"

            if request.stream is True:
                return StreamingResponse(stream_result(), media_type="text/event-stream")

            # Non-streaming response
            dummy = CompletionResponseChoice(index=0, text="", finish_reason="stop")
            choices = [dummy for _ in range(request.n)]

            final_result = None
            async for result in results_generator:
                final_result = result
                for output in result.outputs:
                    choice = CompletionResponseChoice(
                        index=output.index,
                        text=output.text,
                        finish_reason=output.finish_reason,
                    )
                    choices[output.index] = choice
                    

            prompt_tokens = 0
            completion_tokens = 0
            if final_result is not None:
                if final_result.prompt_token_ids is not None:
                    prompt_tokens = len(final_result.prompt_token_ids)
                if final_result.outputs is not None:
                    completion_tokens = sum(len(output.token_ids) for output in final_result.outputs)

            if self.metrics and final_result is not None:
                if final_result.metrics is not None:
                    if isinstance(final_result.metrics, RequestStateStats):
                        await self.metrics_queue.put({
                            "request_id": request_id,
                            "arrival_time_wall": arrival_time_wall,
                            "queue_ts": final_result.metrics.queued_ts,
                            "scheduled_ts": final_result.metrics.scheduled_ts,
                            "end_time_ts": final_result.metrics.last_token_ts,
                            "first_token_ts": final_result.metrics.first_token_ts,
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "cached_tokens": getattr(final_result, "num_cached_tokens", None),
                        })
                else:
                    logger.info(f"No metrics available for request {request_id}")
            
            usage = Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                prompt_tokens_details=PromptTokenUsageInfo(
                    cached_tokens=getattr(final_result, "num_cached_tokens", None)
                ),
            )
            
            response = CompletionResponse(
                id=request_id,
                choices=choices,
                model=settings.MODEL_NAME,
                usage=usage,
                object="text_completion",
                created=int(time.time()),
            )
            
            return JSONResponse(
                status_code=200,
                content=response.model_dump()   
            )
        
        except Exception as e:
            logger.error(f"Error during completion: {e}", exc_info=True)
            return JSONResponse(
                status_code=500,
                content={"error": str(e)}
            )