import asyncio
import json
import logging
import time
import aiohttp
from collections import deque
from typing import Optional

from faaskeeper.stats import StorageStatistics
from functions.aws.config import Config
from functions.aws.control.channel import Client
from functions.aws.operations import Executor
from functions.aws.operations import builder as operations_builder
from functions.aws.stats import TimingStatistics
from functions.aws.magnet_models import PushBatch, PushRequest

## MAGNET SPECIFIC MODIFICATIONS

# How long a single /api/pull may block (must match the pull client's timeout).
PULL_BUDGET_MS = 45_000
# Headroom kept free so in-flight work can finish and /api/ready can be sent.
DRAIN_MARGIN_MS = 30_000

# One client for streaming the requests back to the scheduler
_http_client: aiohttp.ClientSession | None = None

# One client to pull the requests from the scheduler
_pull_client: aiohttp.ClientSession | None = None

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


async def _close_clients() -> None:
    """
    Drop both sessions at the end of the invocation.

    An aiohttp session is bound to the event loop that created it, and every invocation
    runs its own asyncio.run(), so a cached session would be unusable on the next one.
    """
    global _http_client, _pull_client
    for client in (_http_client, _pull_client):
        if client is not None and not client.closed:
            await client.close()
    _http_client = None
    _pull_client = None


async def _pull_batch(instance_id: int) -> list[PushRequest] | None:
    """Pull a batch of requests from the scheduler. None means the queue is empty (204)."""
    client = get_pull_client()
    config = Config.instance(False)
    url = f"{config.magnet_address}/api/pull/{instance_id}"
    async with client.post(url) as response:
        if response.status == 204:
            return None

        response.raise_for_status()
        # /api/pull returns a bare JSON array of {request_id, payload}
        entry_ts = time.time()
        return [PushRequest(**r, entry_ts=entry_ts) for r in await response.json()]


def _process_record(request: PushRequest) -> dict:
    """Run one write through the standard FaaSKeeper write path. Returns the result dict."""
    start_ts = time.time()
    write_event = dict(request.payload)
    # The scheduler echoes the injected body verbatim, including the "id" field we set to
    # route it. It is a bare string, not a DynamoDB-typed value, so it must not reach the
    # get_object() unwrapping below.
    write_event.pop("id", None)
    # The SQS path derives this from MessageDeduplicationId; Client.deserialize needs it.
    write_event["timestamp"] = {"S": request.request_id}

    client_obj = Client.deserialize(write_event)
    parsed_event = {x: get_object(y) for x, y in write_event.items()}
    op = parsed_event["op"]

    executor, error = operations_builder(op, request.request_id, parsed_event)
    if executor is None:
        return {"status": "failure", "reason": error, "start_ts": start_ts}

    ret = execute_operation(executor, client_obj)
    if ret and ret.get("status") == "failure":
        logging.error(f"Failed processing request {request.request_id}: {ret}")
    # commit_and_unlock returns {} on success; report it explicitly.
    return {**ret, "start_ts": start_ts} if ret else {"status": "success", "start_ts": start_ts}


async def _process_and_complete(request: PushRequest) -> None:
    """
    Process a single record and send a completion notification back to the scheduler.

    Every request MUST get a /api/complete call: the injecting client is blocked on that
    same HTTP connection, so a missed completion hangs it until the scheduler times out.
    """
    config = Config.instance(False)
    complete_url = f"{config.magnet_address}/api/complete/{request.request_id}"

    try:
        # execute_operation is synchronous and I/O-bound (DynamoDB/S3/SQS); run it off the
        # event loop so several records can actually overlap when max_in_flight > 1.
        ret = await asyncio.to_thread(_process_record, request)
    except Exception:
        logging.error(f"Unhandled failure processing {request.request_id}")
        import traceback

        traceback.print_exc()
        ret = {"status": "failure", "reason": "unknown"}
    # exec_ts is the batch's arrival; start_ts is per request and is what orders them.
    ret = {**ret, "exec_ts": request.entry_ts}

    try:
        await get_http_client().post(complete_url, json=ret)
    except Exception as e:
        logging.error(f"Failed to complete {request.request_id}: {e}")


async def _run_batch(batch: PushBatch, context) -> int:
    """
    Drain the pushed batch, optionally pulling more work, then signal readiness.

    Mirrors usagi's scheduler_server.run_batch, with two Lambda-specific differences:
    the pull loop also stops when the invocation runs low on time, and the HTTP sessions
    are torn down before returning (they are bound to this invocation's event loop).
    """
    config = Config.instance(False)
    in_flight: set[asyncio.Task] = set()
    pending: deque[PushRequest] = deque(batch.requests)
    busy: set[str] = set()
    max_in_flight = config.magnet_max_in_flight

    def _session_of(req: PushRequest) -> str:
        return req.payload.get("session_id", {}).get("S", "")

    def _spawn(req: PushRequest) -> None:
        session = _session_of(req)
        busy.add(session)
        task = asyncio.create_task(_process_and_complete(req))
        in_flight.add(task)

        def _release(t: asyncio.Task) -> None:
            in_flight.discard(t)
            busy.discard(session)

        task.add_done_callback(_release)

    def _take_spawnable() -> Optional[PushRequest]:
        """First pending request whose session has nothing in flight; order preserved."""
        for i, req in enumerate(pending):
            if _session_of(req) not in busy:
                del pending[i]
                return req
        return None

    def _time_left_ms() -> int:
        return context.get_remaining_time_in_millis() if context else DRAIN_MARGIN_MS + 1

    processed = 0
    try:
        if config.magnet_pull_enabled:
            pull_task: Optional[asyncio.Task] = None

            while True:
                while max_in_flight == 0 or len(in_flight) < max_in_flight:
                    req = _take_spawnable()
                    if req is None:
                        break
                    _spawn(req)
                    processed += 1
                    await asyncio.sleep(0)

                # Stop pulling once a pull could outlive the invocation; drain what we have.
                if _time_left_ms() < PULL_BUDGET_MS + DRAIN_MARGIN_MS:
                    break

                # Only ask for more work when there is room to run it, so requests stay in
                # the scheduler's queue instead of piling up in this invocation's `pending`.
                if pull_task is None and (
                    max_in_flight == 0 or len(in_flight) < max_in_flight
                ):
                    pull_task = asyncio.create_task(_pull_batch(batch.instance_id))

                # At capacity there is no pull outstanding, so wait on the running work only;
                # in_flight is non-empty whenever that happens.
                waiters: set[asyncio.Task] = set(in_flight)
                if pull_task is not None:
                    waiters.add(pull_task)
                done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)

                if pull_task in done:
                    try:
                        reqs = pull_task.result()
                        if reqs is not None:
                            pending.extend(reqs)
                        elif not in_flight and not pending:
                            # 204 and nothing left to do.
                            break
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass
                    except Exception as e:
                        logging.error(f"Instance {batch.instance_id}: pull error: {e}")
                        if not in_flight and not pending:
                            break
                    finally:
                        pull_task = None

            if pull_task and not pull_task.done():
                pull_task.cancel()
        else:
            while pending:
                while max_in_flight == 0 or len(in_flight) < max_in_flight:
                    req = _take_spawnable()
                    if req is None:
                        break
                    _spawn(req)
                    processed += 1
                    await asyncio.sleep(0)
                if pending and in_flight:
                    await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)

        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)

        try:
            ready_url = f"{config.magnet_address}/api/ready/{batch.instance_id}"
            await get_http_client().post(ready_url)
        except Exception as e:
            logging.error(f"Instance {batch.instance_id}: failed to signal ready: {e}")
    finally:
        await _close_clients()

    return processed


def magnet_handler(event: dict, context):
    """
    Entry point behind the Function URL, invoked by Magnet's POST /push.

    The SQS/stream triggers are still wired up, so queue-shaped events are handed to the
    original queue-driven handler untouched.
    """
    if "Records" in event:
        return handler(event, context)

    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "")
    path = http.get("path", "") or event.get("rawPath", "")

    if method == "GET" and path.endswith("/health"):
        return {"statusCode": 200, "body": "ok"}
    if method != "POST":
        return {"statusCode": 404, "body": "not found"}

    StorageStatistics.instance().reset()
    entry_ts = time.time()
    batch = PushBatch(**json.loads(event.get("body") or "{}"))
    for request in batch.requests:
        request.entry_ts = entry_ts
    processed = asyncio.run(_run_batch(batch, context))

    return {
        "statusCode": 202,
        "body": json.dumps({"accepted": len(batch.requests), "processed": processed}),
    }

## END MAGNET SPECIFIC MODIFICATIONS

config = Config.instance()
timing_stats = TimingStatistics.instance()


def execute_operation(op_exec: Executor, client: Client) -> Optional[dict]:

    try:

        status, ret = op_exec.lock_and_read(config.system_storage)
        if not status:
            return ret

        assert config.distributor_queue
        op_exec.distributor_push(client, config.distributor_queue)

        status, ret = op_exec.commit_and_unlock(config.system_storage)
        if not status:
            return ret

        return ret

    except Exception:
        # Report failure to the user
        logging.error("Failure!")
        import traceback

        traceback.print_exc()
        return {"status": "failure", "reason": "unknown"}


def get_object(obj: dict):
    return next(iter(obj.values()))

## Here we should implement something similar to Magnet/evaluation/code/usagi/usagi/api/scheduler_server.py
def handler(event: dict, context):

    events = event["Records"]
    logging.info(f"Begin processing {len(events)} events")
    processed_events = 0
    StorageStatistics.instance().reset()
    for record in events:
        # FIXME: abstract away, hide the DynamoDB conversion
        if "dynamodb" in record and record["eventName"] == "INSERT":
            write_event = record["dynamodb"]["NewImage"]
            event_id = record["eventID"]

        elif "body" in record:
            write_event = json.loads(record["body"])
            if "data" in record["messageAttributes"]:
                write_event["data"] = {
                    "B": record["messageAttributes"]["data"]["binaryValue"]
                }
            event_id = record["attributes"]["MessageDeduplicationId"]
            write_event["timestamp"] = {"S": event_id}
        else:
            raise NotImplementedError()

        client = Client.deserialize(write_event)

        # FIXME: hide DynamoDB serialization somewhere else
        parsed_event = {x: get_object(y) for x, y in write_event.items()}
        op = parsed_event["op"]

        executor, error = operations_builder(op, event_id, parsed_event)
        if executor is None:
            config.client_channel.notify(client, error)
            continue

        ret = execute_operation(executor, client)

        if ret:
            if ret["status"] == "failure":
                logging.error(f"Failed processing write event {event_id}: {ret}")
            else:
                processed_events += 1
            config.client_channel.notify(client, ret)
            continue
        else:
            processed_events += 1

        if (
            config.benchmarking
            and timing_stats.repetitions % config.benchmarking_frequency == 0
        ):
            timing_stats.print()

    print(f"Successfully processed {processed_events} records out of {len(events)}")
    print(
        f"Request: {context.aws_request_id} "
        f"Read: {StorageStatistics.instance().read_units}\t"
        f"Write: {StorageStatistics.instance().write_units}"
    )
