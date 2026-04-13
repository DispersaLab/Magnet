import asyncio
from collections import deque
import logging
from typing import Any

import aiohttp
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, StreamingResponse

from usagi.api.models.openai import ChatCompletionRequest, CompletionRequest
from usagi.api.models.scheduler import PushBatch, PushRequest
from usagi.engine.backend import AsyncBackend, get_backend
from usagi.utils.config import settings

logger = logging.getLogger(__name__)
router = APIRouter()

# One client for streaming the requests back to the scheduler
_http_client: aiohttp.ClientSession | None = None

# One client to pull the requests from the scheduler
_pull_client: aiohttp.ClientSession | None = None

# Single prefill semaphore — limits how many requests can prefill concurrently.
# None = unlimited.
_prefill_sem: asyncio.Semaphore | None = None


def init_prefill_semaphore(n: int) -> None:
    global _prefill_sem
    _prefill_sem = asyncio.Semaphore(n) if n > 0 else None


def get_pull_client() -> aiohttp.ClientSession:
    global _pull_client
    if _pull_client is None:
        timeout = aiohttp.ClientTimeout(total=45.0)
        _pull_client = aiohttp.ClientSession(timeout=timeout)
    return _pull_client


def get_http_client() -> aiohttp.ClientSession:
    global _http_client
    if _http_client is None:
        connector = aiohttp.TCPConnector(
            limit=0,  
            keepalive_timeout=30.0,
        )
        timeout = aiohttp.ClientTimeout(total=300.0, sock_connect=10.0)
        _http_client = aiohttp.ClientSession(
            connector=connector,
            timeout=timeout,
        )
    return _http_client


async def close_http_client() -> None:
    """Call this from the FastAPI lifespan shutdown hook."""
    global _http_client, _pull_client
    if _http_client is not None:
        await _http_client.close()
        _http_client = None
    if _pull_client is not None:
        await _pull_client.close()
        _pull_client = None


def _scheduler_url() -> str:
    return settings.SCHEDULER_URL.rstrip("/")

async def _process_and_complete(
    req: PushRequest,
    backend: AsyncBackend,
) -> None:
    """
    Process a single request through vLLM and stream the response back
    to the scheduler via POST /complete/{request_id}.
    """
    complete_url = f"{_scheduler_url()}/api/complete/{req.request_id}"
    client = get_http_client()

    sem = _prefill_sem
    sem_released = False

    if sem:
        await sem.acquire()

    try:
        payload: dict[str, Any] = req.payload

        if "messages" in payload:
            openai_req = ChatCompletionRequest(**payload)
            openai_req.stream = True
            response = await backend._strategy.generate(openai_req, None)  # type: ignore[arg-type]
        else:
            openai_req = CompletionRequest(**payload)
            openai_req.stream = True
            response = await backend._strategy.completion(openai_req, None)  # type: ignore[arg-type]

        if not isinstance(response, StreamingResponse):
            if sem:
                sem.release()
                sem_released = True
            body = response.body if hasattr(response, "body") else b""
            async with client.post(complete_url, data=body,
                                   headers={"content-type": "application/json"}) as resp:
                await resp.read()
            return

        async def chunk_gen():
            nonlocal sem_released
            first = True
            async for chunk in response.body_iterator:
                if first:
                    if sem:
                        sem.release()
                        sem_released = True
                    first = False
                if isinstance(chunk, str):
                    yield chunk.encode("utf-8")
                else:
                    yield bytes(chunk)

        async with client.post(complete_url, data=chunk_gen(),
                               headers={"content-type": "text/event-stream"}) as resp:
            await resp.read()

    except Exception as e:
        logger.error("Error processing request %s: %s", req.request_id, e, exc_info=True)
        error_body = f"data: {{\"error\": \"{e}\"}}\n\n".encode()
        try:
            async with client.post(complete_url, data=error_body) as resp:
                await resp.read()
        except Exception:
            pass
    finally:
        if sem and not sem_released:
            sem.release()


async def _pull_batch(instance_id: int) -> list[PushRequest] | None:
    """Pull a batch of requests from the scheduler queue.

    Returns None on 204 (queue empty). The Executor is NOT unblocked at this
    point — Usagi signals readiness explicitly via POST /api/ready once all
    in-flight tasks are complete.
    The scheduler caps the batch at the configured pull_batch_size for this instance.
    """
    url = f"{_scheduler_url()}/api/pull/{instance_id}"
    async with get_pull_client().get(url) as resp:
        if resp.status == 204:
            return None
        resp.raise_for_status()
        data = await resp.json()
    return [PushRequest(request_id=r["request_id"], payload=r["payload"],
                        kv_score=r.get("kv_score", 0), total_input_tokens=r.get("total_input_tokens", 0))
            for r in data]


@router.post("/push", status_code=202)
async def push_batch(
    batch: PushBatch,
    backend: AsyncBackend = Depends(get_backend),
):
    async def run_batch():
        in_flight: set[asyncio.Task] = set()
        pending_reqs: deque[PushRequest] = deque()

        def _spawn(req: PushRequest) -> None:
            task = asyncio.create_task(_process_and_complete(req, backend))
            in_flight.add(task)
            task.add_done_callback(in_flight.discard)

        if settings.SCHEDULER_PULL:
            pending_reqs = deque(batch.requests)
            pull_task: asyncio.Task | None = None
            max_in_flight = settings.SCHEDULER_MAX_IN_FLIGHT

            while True:
                # 1. Spawn from pending up to max_in_flight
                while pending_reqs and (max_in_flight == 0 or len(in_flight) < max_in_flight):
                    _spawn(pending_reqs.popleft())
                    await asyncio.sleep(0)

                # 2. Keep pull alive
                if pull_task is None:
                    pull_task = asyncio.create_task(_pull_batch(batch.instance_id))

                # 3. Race: in_flight tasks vs pull
                waiters: set[asyncio.Task] = set(in_flight)
                waiters.add(pull_task)
                done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)

                # 4. Handle pull result if it completed
                if pull_task in done:
                    try:
                        reqs = pull_task.result()
                        if reqs is not None:
                            pending_reqs.extend(reqs)
                        else:
                            # 204: queue empty — exit only if nothing left to process
                            if not in_flight and not pending_reqs:
                                break
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass
                    except Exception as e:
                        logger.error("Instance %d: pull error: %s", batch.instance_id, e)
                        if not in_flight and not pending_reqs:
                            break
                    finally:
                        pull_task = None

            if pull_task and not pull_task.done():
                pull_task.cancel()
        else:
            # Only push -> spawn the requests from the batch
            for req in batch.requests:
                _spawn(req)
                await asyncio.sleep(0)

            if in_flight:
                await asyncio.gather(*in_flight, return_exceptions=True)

        # Both conditions hold: queue empty AND in_flight empty -> signal ready.
        try:
            async with get_http_client().post(
                f"{_scheduler_url()}/api/ready/{batch.instance_id}"
            ) as resp:
                await resp.read()
        except Exception as e:
            logger.error("Instance %d: failed to signal ready: %s", batch.instance_id, e)

    asyncio.create_task(run_batch())
    return JSONResponse(status_code=202, content={"accepted": len(batch.requests)})