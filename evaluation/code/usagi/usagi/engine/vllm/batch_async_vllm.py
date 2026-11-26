import asyncio
import csv
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from argparse import Namespace
import time
from collections import deque 
from typing import AsyncGenerator, List
from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from transformers import AutoTokenizer
from vllm import AsyncEngineArgs, AsyncLLMEngine, SamplingParams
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


class BatchASyncVLLMEngine(Strategy):
    def __init__(self, args: Namespace, max_seqs: int, max_timeout: float, max_tokens: int, dispatch_delay: float = 0.0, metrics: bool = False, metrics_dir: str = "metrics") -> None:
        """
        Initialize the BatchASyncVLLMEngine with the given arguments.
        Args:
            args (Namespace): The arguments for configuring the VLLM engine.
            max_seqs (int): Maximum number of sequences for batching.
            max_timeout (float): Maximum timeout for batching.
            max_tokens (int): Maximum number of tokens for batching.
            dispatch_delay (float): Per-batch delay in seconds injected before submitting requests to the engine.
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
                self.metrics_writer.writerow(["request_id", "timestamp", "queue_time", "processing_time", "e2e_latency"])
                self.metrics_fh.flush()

                batch_metrics_file = os.path.join(self.metrics_dir, "batch_metrics.csv")
                self.batch_metrics_fh = open(batch_metrics_file, "w", newline='')
                self.batch_metrics_writer = csv.writer(self.batch_metrics_fh)
                self.batch_metrics_writer.writerow(["batch_id", "batch_start_wall", "batch_duration_s", "inter_batch_idle_s", "intra_imbalance_s"])
                self.batch_metrics_fh.flush()
                logger.info(f"Metrics collection enabled. Saving to {self.metrics_file}")


            # Batching Setup
            self.batch_size = max_seqs
            self.max_wait_time = max_timeout
            self.max_tokens = max_tokens
            self.dispatch_delay = dispatch_delay

            # Batch metrics state
            self._batch_id = 0
            self._prev_batch_end_time: float | None = None

            engine_args = AsyncEngineArgs.from_cli_args(args)
            model_name = engine_args.model

            ## This is tricky, because vLLM hardcoded Qwen3-0.6b in the default config
            ## Solution: Give priority to the ENV 
            if settings.MODEL_NAME:
                model_name = settings.MODEL_NAME

            # Check if the model is already downloaded, otherwise download it
            if not is_model_downloaded(model_name):
                download_model(model_name)

            engine_args.model = os.path.join(settings.STORAGE_PATH, model_name)

            # Init tokenizer using the tokenizer downloaded
            self.tokenizer = AutoTokenizer.from_pretrained(engine_args.model)

            if os.getenv("VLLM_ENABLE_V1_MULTIPROCESSING") == "0": # Valid only for lambda deployements
                engine_args.mm_processor_cache_gb = 0

            # Init vLLM
            logger.info("Initializing AsyncVLLMEngine with args: %s", args)
            self.engine = AsyncLLMEngine.from_engine_args(engine_args)

            self.batch_queue = asyncio.Queue()
            self.postponed_queue = deque()
            self.batch_task = asyncio.create_task(self._batch_loop())

            if self.metrics:
                self.metrics_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metrics-writer")
                self.metrics_task = asyncio.create_task(self._metrics_writer_loop())
            
            logger.info("BatchASyncVLLMEngine initialized successfully.")

        except Exception as e:
            logger.error("Error initializing BatchASyncVLLMEngine: %s", str(e))
            raise e
        

    async def _metrics_writer_loop(self):
        """
        Consumes raw timestamp data, calculates metrics, formats them, 
        and writes to disk asynchronously.
        """
        logger.info("Starting metrics writer loop...")
        while True:
            try:
                # Get raw data: metadata list, start time of batch, end time of batch
                data = await self.metrics_queue.get()
                
                # Unpack the tuple
                batch_metadata, processing_start_time, end_time, batch_id, batch_start_wall, inter_batch_idle_s, intra_imbalance_s = data

                # Perform calculations OFF the main generation loop
                rows_to_write = []
                for req_id, arrival_time_monotonic, arrival_time_wall in batch_metadata:
                    queue_time = processing_start_time - arrival_time_monotonic
                    processing_time = end_time - processing_start_time
                    e2e_latency = end_time - arrival_time_monotonic

                    rows_to_write.append([
                        req_id,
                        arrival_time_wall,
                        f"{queue_time:.4f}",
                        f"{processing_time:.4f}",
                        f"{e2e_latency:.4f}"
                    ])

                batch_row = [
                    batch_id,
                    f"{batch_start_wall:.6f}",
                    f"{end_time - processing_start_time:.4f}",
                    f"{inter_batch_idle_s:.4f}",
                    f"{intra_imbalance_s:.4f}",
                ]

                loop = asyncio.get_running_loop()
                if rows_to_write:
                    await loop.run_in_executor(self.metrics_executor, self._write_metric_to_disk, rows_to_write)
                await loop.run_in_executor(self.metrics_executor, self._write_batch_metric_to_disk, batch_row)
                
            except Exception as e:
                logger.error(f"Error in metrics writer loop: {e}")

    def _write_metric_to_disk(self, rows: List[list]):
        """I/O blocking function, to be executed in an executor."""
        if not self.metrics_file or not rows:
            return
        try:
            self.metrics_writer.writerows(rows)
            self.metrics_fh.flush()
        except Exception as e:
            logger.error(f"Failed to write metric to disk: {e}")

    def _write_batch_metric_to_disk(self, row: list):
        """I/O blocking function for batch-level metrics."""
        try:
            self.batch_metrics_writer.writerow(row)
            self.batch_metrics_fh.flush()
        except Exception as e:
            logger.error(f"Failed to write batch metric to disk: {e}")

    async def _batch_loop(self):
        """Background task to process requests in batches."""
        while True:
            batch = []
            futures = []
            batch_metadata = []
            tokens = 0

            try:
                if self.postponed_queue:
                    # Fill the batch from postponed queue first
                    while self.postponed_queue and len(batch) < self.batch_size and tokens < self.max_tokens:
                        item = self.postponed_queue.popleft()
                        tokens += item[0].n_tokens
                        logging.debug("Adding postponed request to batch. Current batch size: %d, total tokens: %d", len(batch)+1, tokens)
                        batch.append(item[0])
                        futures.append(item[1])
                        batch_metadata.append((item[2], item[3], item[4])) # request_id, arrival_time, arrival_time_wall
                else:
                    # Wait for at least one request
                    item = await self.batch_queue.get()
                    tokens += item[0].n_tokens  # n_tokens
                    logging.debug("Starting new batch. Batching request with prompt length %d", tokens)
                    batch.append(item[0])
                    futures.append(item[1])
                    batch_metadata.append((item[2], item[3], item[4])) # request_id, arrival_time, arrival_time_wall

                # Take time stamp
                start_time = time.monotonic()
            
                # Collect more requests up to batch_size or until max_wait_time or max_tokens is reached
                try:
                    while len(batch) < self.batch_size:
                        remaining_time = self.max_wait_time - (time.monotonic() - start_time)
                        if remaining_time <= 0:
                            break
                        if tokens >= self.max_tokens:
                            break

                        item = await asyncio.wait_for(
                            self.batch_queue.get(), 
                            timeout=remaining_time
                        )

                        if tokens + item[0].n_tokens > self.max_tokens:
                            # If so, re-enqueue and break
                            self.postponed_queue.append(item)
                            break
                        
                        tokens += item[0].n_tokens

                        logging.debug("Adding request to batch. Current batch size: %d, total tokens: %d", len(batch)+1, tokens)

                        batch.append(item[0])
                        futures.append(item[1])
                        batch_metadata.append((item[2], item[3], item[4])) # request_id, arrival_time, arrival_time_wall
                except asyncio.TimeoutError:
                    pass
            
                # Consolidate requests
                combined_prompts = [req.prompt for req in batch]
                sampling_params = [req.sampling_params for req in batch]

                processing_start_time = time.monotonic()
                batch_start_wall = time.time()
                inter_batch_idle_s = (processing_start_time - self._prev_batch_end_time) if self._prev_batch_end_time is not None else 0.0
                batch_id = self._batch_id
                self._batch_id += 1

                try:
                    outputs, min_finish, max_finish = await self._generate_async(combined_prompts, sampling_params)

                    end_time = time.monotonic()
                    self._prev_batch_end_time = end_time
                    intra_imbalance_s = max_finish - min_finish

                    for i, future in enumerate(futures):
                        if not future.done():
                            future.set_result(outputs[i])

                    if self.metrics:
                        self.metrics_queue.put_nowait((batch_metadata, processing_start_time, end_time, batch_id, batch_start_wall, inter_batch_idle_s, intra_imbalance_s))
                    
                except Exception as e:
                    logger.error("Error in batch generation: %s", str(e), exc_info=True)
                    for f in futures:
                        if not f.done():
                            f.set_exception(e)
                
            except Exception as e:
                logger.error("Error in batch processing loop: %s", str(e), exc_info=True)
                for f in futures:
                    if not f.done():
                        f.set_exception(e)

    async def _generate_async(self, combined_prompts: list, sampling_params: list):
        """
        Submit each request individually to AsyncLLMEngine and collect final outputs,
        preserving the input order via asyncio.gather.

        Returns:
            tuple: (outputs, min_finish_time, max_finish_time) where finish times
                   are monotonic timestamps used to compute intra-batch imbalance.
        """
        # Per-batch dispatch delay injected before submitting any request
        if self.dispatch_delay > 0:
            await asyncio.sleep(self.dispatch_delay)

        async def collect_one(prompt: str, params: SamplingParams, req_id: str):
            final = None
            async for out in self.engine.generate(prompt, params, req_id):
                final = out
            return final, time.monotonic()

        logger.debug(f"Dispatching batch of {len(combined_prompts)} prompts")
        tasks = [
            collect_one(prompt, params, f"batch-{random_uuid()}")
            for prompt, params in zip(combined_prompts, sampling_params)
        ]
        raw = await asyncio.gather(*tasks)
        outputs = [r[0] for r in raw]
        finish_times = [r[1] for r in raw]
        logger.debug(f"Batch completed: {len(outputs)} results")
        return outputs, min(finish_times), max(finish_times)
    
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

        logger.info("Forwarding request to vLLM engine...")

        arrival_time = time.monotonic()
        arrival_time_wall = time.time()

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

            # Create a future to hold the result
            loop = asyncio.get_event_loop()
            future = loop.create_future()

            n_tokens = len(self.tokenizer.encode(prompt, add_special_tokens=True))

            # Enqueue the request
            request_id = f"cmpl-{random_uuid()}"
            await self.batch_queue.put((Namespace(prompt=prompt, sampling_params=sampling_params, n_tokens=n_tokens), future, request_id, arrival_time, arrival_time_wall))

            # Wait for the result
            final_result = await future

            # Fake stream response
            if request.stream is True:
                logger.debug("Streaming not supported in BatchASyncVLLMEngine, returning non-streaming response.")
                async def stream_results() -> AsyncGenerator[bytes, None]:
                    previous_texts = [""] * request.n
    
                    choices = []
                    for output in final_result.outputs:
                        previous_text = previous_texts[output.index]
                        current_text = output.text
                        delta_text = output.text[len(previous_text):]

                        # Update tracking
                        previous_texts[output.index] = current_text

                        delta = Delta(
                            role="assistant",
                            content=delta_text if delta_text else None
                        )

                        choice = ChatCompletionResponseChoice(
                            index=output.index,
                            delta=delta,
                            finish_reason=output.finish_reason
                        )
                        choices.append(choice)

                    # Calculate usage
                    prompt_tokens = len(final_result.prompt_token_ids) if final_result.prompt_token_ids else 0
                    completion_tokens = sum(len(output.token_ids) for output in final_result.outputs) if final_result.outputs else 0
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
                        object="chat.completion.chunk",
                        created=int(time.time())
                    )
                    
                    # SSE format
                    yield f"data: {response.model_dump_json()}\n\n".encode("utf-8")
                    # Send [DONE]
                    yield b"data: [DONE]\n\n"

                return StreamingResponse(stream_results(), media_type="text/event-stream")     

            # Non-streaming response
            choices = []
            for output in final_result.outputs:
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
                usage=usage,
                object="chat.completion",
                model=settings.MODEL_NAME,
                created=int(time.time())
            )

            return JSONResponse(status_code=200, content=response.model_dump())

        except Exception as e:
            logger.error("Error generating chat completion: %s", str(e))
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

        arrival_time = time.monotonic()
        arrival_time_wall = time.time()

        try:
            prompt = request.prompt

            # Create sampling parameters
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

            # Create a future to hold the result
            loop = asyncio.get_event_loop()
            future = loop.create_future()

            n_tokens = len(self.tokenizer.encode(prompt, add_special_tokens=True))

            # Enqueue the request
            request_id = f"cmpl-{random_uuid()}"
            await self.batch_queue.put((Namespace(prompt=prompt, sampling_params=sampling_params, n_tokens=n_tokens), future, request_id, arrival_time, arrival_time_wall))

            # Wait for the result
            final_result = await future

            # Fake stream response
            if request.stream is True:
                logger.debug("Streaming not supported in BatchASyncVLLMEngine, returning non-streaming response.")
                async def stream_results() -> AsyncGenerator[bytes, None]:
                    previous_texts = [""] * request.n
    
                    choices = []
                    for output in final_result.outputs:
                        previous_text = previous_texts[output.index]
                        current_text = output.text
                        delta_text = output.text[len(previous_text):]

                        # Update tracking
                        previous_texts[output.index] = current_text

                        delta = Delta(
                            content=delta_text if delta_text else None
                        )

                        choice = CompletionResponseChoice(
                            index=output.index,
                            text=delta_text,
                            finish_reason=output.finish_reason
                        )
                        choices.append(choice)

                    # Calculate usage
                    prompt_tokens = len(final_result.prompt_token_ids) if final_result.prompt_token_ids else 0
                    completion_tokens = sum(len(output.token_ids) for output in final_result.outputs) if final_result.outputs else 0
                    usage = Usage(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=prompt_tokens + completion_tokens
                    )

                    response = CompletionResponse(
                        id=request_id,
                        choices=choices,
                        object="text_completion.chunk",
                        model=settings.MODEL_NAME,
                        usage=usage,
                        created=int(time.time())
                    )
                    
                    # SSE format
                    yield f"data: {response.model_dump_json()}\n\n".encode("utf-8")
                    # Send [DONE]
                    yield b"data: [DONE]\n\n"

                return StreamingResponse(stream_results(), media_type="text/event-stream")

            # Non-streaming response
            choices = []
            for output in final_result.outputs:
                choice = CompletionResponseChoice(
                    index=output.index,
                    text=output.text,
                    finish_reason=output.finish_reason
                )
                choices.append(choice)


            # Calculate usage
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
                object="text_completion",
                model=settings.MODEL_NAME,
                usage=usage,
                created=int(time.time())
            )
            return JSONResponse(status_code=200, content=response.model_dump())

        except Exception as e:
            logger.error("Error generating completion: %s", str(e))
            return JSONResponse(status_code=500, content={"error": str(e)})

    def __del__(self):
        """
        Cleanup resources on deletion.
        """
        try:
            self.batch_task.cancel()
            if self.metrics and hasattr(self, 'metrics_task'):
                self.metrics_task.cancel()
                self.metrics_executor.shutdown(wait=False)
                self.metrics_fh.close()
                self.batch_metrics_fh.close()
            logger.info("BatchASyncVLLMEngine resources cleaned up.")
        except Exception as e:
            logger.error("Error during cleanup of BatchASyncVLLMEngine: %s", str(e))
