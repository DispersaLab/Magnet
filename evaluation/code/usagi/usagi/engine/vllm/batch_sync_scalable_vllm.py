import asyncio
from concurrent.futures import ThreadPoolExecutor
import csv
import logging
import os
from argparse import Namespace
import time
import multiprocessing as mp
from collections import deque 
from datetime import datetime
from typing import AsyncGenerator, Dict, List, Any
from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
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


#  Worker Function 
def _worker_entrypoint(
    rank: int,
    gpu_ids: str,
    model_args: dict,
    input_queue: mp.Queue,
    output_queue: mp.Queue
):
    """
    Independent process that runs a vLLM instance.
    """
    os.environ["CUDA_VISIBLE_DEVICES"] = gpu_ids    
    
    try:
        args = Namespace(**model_args)
        engine_args = EngineArgs.from_cli_args(args)
        
        logger.info(f"[Worker {rank}] Initializing LLM on GPUs {gpu_ids}...")
        llm = LLM(**vars(engine_args))
        logger.info(f"[Worker {rank}] Ready.")

        while True:
            # Block until a batch is available
            batch_data = input_queue.get()
            
            if batch_data is None: 
                break
                
            batch_id, prompts, sampling_params_list = batch_data
            
            worker_start_time = time.monotonic()

            try:
                outputs = llm.generate(prompts, sampling_params_list)
                
                output_queue.put((batch_id, outputs, None, worker_start_time)) # None = no error
            except Exception as e:
                logger.error(f"[Worker {rank}] Error processing batch {batch_id}: {e}")
                output_queue.put((batch_id, None, str(e), worker_start_time))
                
    except Exception as e:
        logger.exception(f"[Worker {rank}] Critical failure during initialization")

class BatchSyncScalableVLLMEngine(Strategy):
    def __init__(self, args: Namespace, max_seqs: int, max_timeout: float, max_tokens: int, parallelism: int, metrics: bool = False, metrics_dir: str = "metrics") -> None:
        """
        Initialize the BatchSyncScalableVLLMEngine with the given arguments.
        Args:
            args (Namespace): The arguments for configuring the VLLM engine.
            max_seqs (int): Maximum number of sequences for batching.
            max_timeout (float): Maximum timeout for batching.
            max_tokens (int): Maximum number of tokens for batching.
            parallelism (int): Degree of parallelism for serverless vLLM.
            metrics (bool): Whether to enable metrics collection.
            metrics_dir (str): Directory to save metrics.
        """
    
        try:
            # Metrics Configuration
            self.metrics = metrics
            self.metrics_dir = metrics_dir
            self.metrics_file = None

            self.metrics_queue = asyncio.Queue()

            if self.metrics:
                if not os.path.exists(self.metrics_dir):
                    os.makedirs(self.metrics_dir)
                
                # Create a unique filename based on start time
                filename = "metrics.csv"
                self.metrics_file = os.path.join(self.metrics_dir, filename)
                
                self.metrics_fh = open(self.metrics_file, "w", newline='')
                self.metrics_writer = csv.writer(self.metrics_fh)
                self.metrics_writer.writerow(["request_id", "timestamp", "queue_time", "processing_time", "e2e_latency"])
                self.metrics_fh.flush()
                logger.info(f"Metrics collection enabled. Saving to {self.metrics_file}")


            # Batching Setup
            self.batch_size = max_seqs
            self.max_wait_time = max_timeout
            self.max_tokens = max_tokens
            
            # Data parallelism setup
            self.parallelism = parallelism
            if self.parallelism < 1:
                raise ValueError("Parallelism must be at least 1")
            
            self.gpus_per_worker = 1
            
            engine_args = EngineArgs.from_cli_args(args)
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

            # Multiprocessing Setup 
            ctx = mp.get_context('spawn')
            self.input_queue = ctx.Queue()
            self.output_queue = ctx.Queue()

            # Track in-flight batches to resolve Futures: {batch_id: [Future, ...]}
            # Moreover, it contains metrics info for each batch to log once the batch is done
            self.in_flight_batches: Dict[str, Dict[str, Any]] = {}
            self.workers = []

            for i in range(self.parallelism):
                gpu_ids = str(i * self.gpus_per_worker)  # Simple mapping, adjust if needed
                p = ctx.Process(
                    target=_worker_entrypoint, 
                    args=(
                        i, 
                        gpu_ids, 
                        vars(engine_args), 
                        self.input_queue, 
                        self.output_queue
                    ),
                    daemon=False
                )
                p.start()
                self.workers.append(p)
                logger.info(f"Started worker {i} on GPUs {gpu_ids}")

            self.request_queue = asyncio.Queue()
            self.postponed_queue = deque()

            self.batch_task = asyncio.create_task(self._batch_loop())
            self.result_task = asyncio.create_task(self._result_loop())

            if self.metrics:
                self.metrics_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metrics-writer")
                self.metrics_task = asyncio.create_task(self._metrics_writer_loop())

            self.worker_semaphore = asyncio.Semaphore(self.parallelism)

            logger.info("ServerlessVLLMEngine initialized successfully.")
        except Exception as e:
            logger.error("Error initializing ServerlessVLLMEngine: %s", str(e))
            raise e

    async def _metrics_writer_loop(self):
        """Writes metrics to files asynchronously."""
        logger.info("Starting metrics writer loop...")
        while True:
            try:
                entry = await self.metrics_queue.get()
                
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(self.metrics_executor, self._write_metric_to_disk, entry)
                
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
            
    async def _result_loop(self):
        """Background task to collect results from worker processes and resolve Futures."""
        loop = asyncio.get_event_loop()
        while True:
            try:
                batch_id, outputs, error, worker_start_time = await loop.run_in_executor(None, self.output_queue.get)

                # Release the semaphore to allow new batches to be dispatched
                self.worker_semaphore.release()

                if batch_id in self.in_flight_batches:
                    batch_data = self.in_flight_batches.pop(batch_id)
                    futures = batch_data["futures"]

                    # Metrics data
                    metrics_batch = []
                    request_ids = batch_data.get("request_ids", [])
                    arrival_times = batch_data.get("arrival_times", [])
                    arrival_times_wall = batch_data.get("arrival_times_wall", [])
                    end_time = time.monotonic()


                    if error:
                        for f in futures:
                            if not f.done():
                                f.set_exception(Exception(error))
                    else:
                        for i, f in enumerate(futures):
                            if not f.done():
                                f.set_result(outputs[i])

                        # Collect metrics for this batch
                        for i, (req_id, arrival_time, arrival_time_wall) in enumerate(zip(request_ids, arrival_times, arrival_times_wall)):
                            queue_time = worker_start_time - arrival_time
                            processing_time = end_time - worker_start_time
                            e2e_latency = end_time - arrival_time

                            metrics_batch.append([
                                req_id,
                                arrival_time_wall,
                                queue_time,
                                processing_time,
                                e2e_latency,
                            ])

                        # Send metrics to the metrics writer loop
                        if metrics_batch:
                            self.metrics_queue.put_nowait(metrics_batch)
                            
                else:
                    logger.error(f"Received result for unknown batch_id {batch_id}")
            except Exception as e:
                logger.error("Error in result collection loop: %s", str(e), exc_info=True)
    
    async def _batch_loop(self):
        """
        Aggregates requests and dispatches batches to workers.
        Now supports multiple in-flight batches.
        """
        while True:
            await self.worker_semaphore.acquire()  # Ensure we don't dispatch more batches than workers

            # Storage for current batch
            batch_reqs = []
            futures = []
            
            # Temporary storage for metrics before packing into batch_id dict
            batch_request_ids = []
            batch_arrival_times = []
            batch_arrival_times_wall = []

            tokens = 0

            try:
                if self.postponed_queue:
                    while self.postponed_queue and len(batch_reqs) < self.batch_size and tokens < self.max_tokens:
                        item = self.postponed_queue.popleft()
                        req_ns, fut, req_id, arrival_time, arrival_time_wall = item
                        tokens += req_ns.n_tokens
                        batch_reqs.append(req_ns)
                        futures.append(fut)

                        # Metrics tracking
                        batch_request_ids.append(req_id)
                        batch_arrival_times.append(arrival_time)
                        batch_arrival_times_wall.append(arrival_time_wall)
                else:
                    item = await self.request_queue.get()
                    req_ns, fut, req_id, arrival_time, arrival_time_wall = item # Unpack new size
                    
                    tokens += req_ns.n_tokens
                    batch_reqs.append(req_ns)
                    futures.append(fut)
                    
                    # Metrics tracking
                    batch_request_ids.append(req_id)
                    batch_arrival_times.append(arrival_time)
                    batch_arrival_times_wall.append(arrival_time_wall)

                start_time = time.monotonic()

                # Accumulate more
                try:
                    while len(batch_reqs) < self.batch_size:
                        remaining_time = self.max_wait_time - (time.monotonic() - start_time)
                        if remaining_time <= 0 or tokens >= self.max_tokens:
                            break

                        item = await asyncio.wait_for(self.request_queue.get(), timeout=remaining_time)
                        req_ns, fut, req_id, arrival_time, arrival_time_wall = item # Unpack
                        
                        if tokens + req_ns.n_tokens > self.max_tokens:
                            self.postponed_queue.append(item)
                            break
                        
                        tokens += req_ns.n_tokens
                        batch_reqs.append(req_ns)
                        futures.append(fut)

                        # Metrics tracking
                        batch_request_ids.append(req_id)
                        batch_arrival_times.append(arrival_time)
                        batch_arrival_times_wall.append(arrival_time_wall)
                        
                except asyncio.TimeoutError:
                    pass

                if not batch_reqs:
                    self.worker_semaphore.release()  # No batch to dispatch, release the semaphore
                    continue


                batch_id = str(random_uuid())

                self.in_flight_batches[batch_id] = {
                    "futures": futures,
                    "request_ids": batch_request_ids,
                    "arrival_times": batch_arrival_times,
                    "arrival_times_wall": batch_arrival_times_wall

                }
                
                prompts = [req.prompt for req in batch_reqs]
                sampling_params_list = [req.sampling_params for req in batch_reqs]
                
                loop = asyncio.get_event_loop()
                await loop.run_in_executor(
                    None, 
                    self.input_queue.put, 
                    (batch_id, prompts, sampling_params_list)
                )
                
                logger.debug(f"Dispatched batch {batch_id} with {len(prompts)} reqs to workers.")

            except Exception as e:
                self.worker_semaphore.release()  # Ensure semaphore is released on error
                logger.error("Error in batch processing loop: %s", str(e), exc_info=True)
                for f in futures:
                    if not f.done():
                        f.set_exception(e)
    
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

            request_id = f"gen-{random_uuid()}"
            await self.request_queue.put((
                Namespace(prompt=prompt, sampling_params=sampling_params, n_tokens=n_tokens), 
                future,
                request_id,
                arrival_time,
                arrival_time_wall
            ))

            # Wait for the result
            final_result = await future

            # Fake stream response
            if request.stream is True:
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

            n_tokens = len(self.tokenizer.encode(request.prompt, add_special_tokens=True))

            # Enqueue the request
            request_id = f"cmpl-{random_uuid()}"
            await self.request_queue.put((
                Namespace(prompt=request.prompt, sampling_params=sampling_params, n_tokens=n_tokens), 
                future,
                request_id,
                arrival_time,
                arrival_time_wall
            ))

            # Wait for the result
            final_result = await future

            # Fake stream response
            if request.stream is True:
                async def stream_results() -> AsyncGenerator[bytes, None]:
                    previous_texts = [""] * request.n
    
                    choices = []
                    for output in final_result.outputs:
                        previous_text = previous_texts[output.index]
                        current_text = output.text
                        delta_text = output.text[len(previous_text):]

                        # Update tracking
                        previous_texts[output.index] = current_text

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

    def shutdown(self):
        """Explicitly kill workers to release GPUs."""
        logger.info("Shutting down workers...")
        self.batch_task.cancel()
        self.result_task.cancel()

        if self.metrics and hasattr(self, 'metrics_task'):
            self.metrics_task.cancel()
        
        for _ in self.workers:
            self.input_queue.put(None)
            
        for p in self.workers:
            p.join(timeout=2)
            if p.is_alive():
                logger.warning(f"Force killing worker {p.pid}")
                p.terminate() 

    def __del__(self):
        self.shutdown()
