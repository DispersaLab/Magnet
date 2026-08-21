import asyncio
import json
import logging
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Dict, List, Optional, Set

import aiohttp
import boto3

from faaskeeper.stats import StorageStatistics
from faaskeeper.version import SystemCounter
from faaskeeper.watch import WatchType
from functions.aws.config import Config
from functions.aws.control.channel import Client
from functions.aws.control.distributor_events import DistributorEventType, builder
from functions.aws.magnet_models import PushBatch, PushRequest
from functions.aws.model.watches import Watches
from functions.aws.stats import TimingStatistics

mandatory_event_fields = [
    "op",
    "path",
    "session_id",
    "version",
    "sourceIP",
    "sourcePort",
    "data",
]

config = Config.instance(False)

"""
    The data received from the queue includes:
    - client IP and port
    - updates

    We support the following cases:
    - create_node - writing user node (no data) and writing children in parent node
    - set_data - update counter and data
    - delete_node - delete node and overwrite parent nodes
"""

# FIXME: configure
regions = ["us-east-1"]
# verbose_output = config.verbose
# verbose_output = False
# FIXME: proper data structure
region_clients = {}
region_watches = {}
epoch_counters: Dict[str, Set[str]] = {}
for r in regions:
    region_clients[r] = boto3.client("lambda", region_name=r)
    region_watches[r] = Watches(config.deployment_name, r)
    epoch_counters[r] = set()
executor = ThreadPoolExecutor(max_workers=2 * len(regions))


def get_object(obj: dict):
    return next(iter(obj.values()))


## MAGNET SPECIFIC MODIFICATIONS

# How long a single /api/pull may block (must match the pull client's timeout).
PULL_BUDGET_MS = 45_000
# Headroom kept free so the in-flight record can finish and /api/ready can be sent.
DRAIN_MARGIN_MS = 30_000

# One client for streaming the requests back to the scheduler
_http_client: Optional[aiohttp.ClientSession] = None

# One client to pull the requests from the scheduler
_pull_client: Optional[aiohttp.ClientSession] = None


def get_pull_client() -> aiohttp.ClientSession:
    global _pull_client
    if _pull_client is None:
        timeout = aiohttp.ClientTimeout(total=45.0)
        _pull_client = aiohttp.ClientSession(timeout=timeout)
    return _pull_client


def get_http_client() -> aiohttp.ClientSession:
    global _http_client
    if _http_client is None:
        connector = aiohttp.TCPConnector(limit=0, keepalive_timeout=30.0)
        timeout = aiohttp.ClientTimeout(total=300.0, sock_connect=10.0)
        _http_client = aiohttp.ClientSession(connector=connector, timeout=timeout)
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


async def _pull_batch(instance_id: int) -> Optional[List[PushRequest]]:
    """Pull a batch of requests from the scheduler. None means the queue is empty (204)."""
    url = f"{config.magnet_address}/api/pull/{instance_id}"
    async with get_pull_client().post(url) as response:
        if response.status == 204:
            return None

        response.raise_for_status()
        # /api/pull returns a bare JSON array of {request_id, payload}
        entry_ts = time.time()
        return [PushRequest(**r, entry_ts=entry_ts) for r in await response.json()]


def _process_record(request: PushRequest) -> dict:
    """Apply one DistributorEvent to user storage. Returns the result dict."""
    start_ts = time.time()
    write_event = dict(request.payload)
    # The scheduler echoes the injected body verbatim; neither of these is a
    # DynamoDB-typed value, so they must not reach the deserialization below.
    write_event.pop("id", None)
    counter_seq = int(write_event.pop("magnet_counter"))

    # Standing in for the SQS SequenceNumber, which is what orders writes in the
    # queue-driven path. Here the load generator is the sole source of ordering.
    counter = SystemCounter.from_raw_data([counter_seq])
    event_type = DistributorEventType(int(write_event["type"]["N"]))
    operation = builder(counter, event_type, write_event)

    ret = None
    for r in regions:
        ret = operation.execute(config.system_storage, config.user_storage, epoch_counters[r])

    for r in regions:
        epoch_counters[r].update(operation.epoch_counters())

    if not ret:
        return {"status": "failure", "reason": "distributor failure", "start_ts": start_ts}
    return {**ret, "start_ts": start_ts}


async def _process_and_complete(request: PushRequest) -> None:
    """
    Process a single record and send a completion notification back to the scheduler.

    Every request MUST get a /api/complete call: the injecting client is blocked on that
    same HTTP connection, so a missed completion hangs it until the scheduler times out.
    """
    complete_url = f"{config.magnet_address}/api/complete/{request.request_id}"

    try:
        ret = await asyncio.to_thread(_process_record, request)
    except Exception:
        logging.error(f"Unhandled failure processing {request.request_id}")
        import traceback

        traceback.print_exc()
        ret = {"status": "failure", "reason": "distributor failure"}
    # exec_ts is the batch's arrival; start_ts is per request and is what orders them.
    ret = {**ret, "exec_ts": request.entry_ts}

    try:
        await get_http_client().post(complete_url, json=ret)
    except Exception as e:
        logging.error(f"Failed to complete {request.request_id}: {e}")


async def _run_batch(batch: PushBatch, context) -> int:
    """
    Drain the pushed batch, optionally pulling more work, then signal readiness.

    Records are processed strictly one at a time regardless of MAGNET_MAX_IN_FLIGHT:
    the distributor establishes FaaSKeeper's total order, so overlapping the writes
    themselves is not allowed. Pull only changes whether more work is fetched.
    """
    pending: deque = deque(batch.requests)
    processed = 0

    def _time_left_ms() -> int:
        return context.get_remaining_time_in_millis() if context else DRAIN_MARGIN_MS + 1

    try:
        if config.magnet_pull_enabled:
            while True:
                while pending:
                    await _process_and_complete(pending.popleft())
                    processed += 1

                if _time_left_ms() < PULL_BUDGET_MS + DRAIN_MARGIN_MS:
                    break

                try:
                    reqs = await _pull_batch(batch.instance_id)
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    continue
                except Exception as e:
                    logging.error(f"Instance {batch.instance_id}: pull error: {e}")
                    break

                if reqs is None:
                    # 204: the queue is empty.
                    break
                pending.extend(reqs)
        else:
            # Push-only: never touch /api/pull.
            while pending:
                await _process_and_complete(pending.popleft())
                processed += 1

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

    Also fronts the SQS trigger: the writer's distributor_push still enqueues onto the
    distributor queue, and that work must keep being drained, so SQS-shaped events are
    handed to the original queue-driven handler untouched.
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


def launch_watcher(region: str, json_in: dict):
    """
    (1) Submit watcher
    (2) Wait for completion
    (3) Remove ephemeral counter.
    """
    # FIXME process result
    region_clients[region].invoke(
        FunctionName=f"{config.deployment_name}-watch",
        InvocationType="RequestResponse",
        Payload=json.dumps(json_in).encode(),
    )


# def query_watch_id(region: str, node_path: str):
#    return region_watches[region].get_watch_counters(node_path)

timing_stats = TimingStatistics.instance()


def handler(event: dict, context):

    events = event["Records"]
    logging.info(f"Begin processing {len(events)} events")

    processed_events = 0
    StorageStatistics.instance().reset()
    try:
        if config.benchmarking:
            begin = time.time()
        watches_submitters: List[Future] = []
        for record in events:

            if config.benchmarking:
                begin_parse = time.time()
            counter: SystemCounter
            if "dynamodb" in record and record["eventName"] == "INSERT":
                write_event = record["dynamodb"]["NewImage"]
                event_type = DistributorEventType(int(write_event["type"]["N"]))

                # when launching from a trigger, the binary vlaue is not
                # automatically base64 decoded
                # however, we can't put base64 encoded data to boto3:
                # it ALWAYS applies encoding,
                # regardless of the format of data
                # https://github.com/boto/boto3/issues/3291
                # https://github.com/aws/aws-cli/issues/1097
                # if "data" in write_event:
                #    write_event["data"]["B"] = base64.b64decode(
                #       write_event["data"]["B"]
                #    )

            elif "body" in record:
                write_event = json.loads(record["body"])
                event_type = DistributorEventType(int(write_event["type"]["N"]))
                if "data" in record["messageAttributes"]:
                    write_event["data"] = {
                        "B": record["messageAttributes"]["data"]["binaryValue"]
                    }
                counter = SystemCounter.from_raw_data(
                    [int(record["attributes"]["SequenceNumber"])]
                )
            else:
                raise NotImplementedError()
            if config.benchmarking:
                end_parse = time.time()
                timing_stats.add_result("parse", end_parse - begin_parse)

            """
                (1) Parse the incoming event.
                (2) Extend the epoch counter.
                (3) Apply the update.
                (4) Distribute the watch notifications, if needed.
                (5) Notify client.
            """

            try:

                client = Client.deserialize(write_event)

                operation = builder(counter, event_type, write_event)

                begin_write = time.time()
                # write new data
                for r in regions:
                    ret = operation.execute(
                        config.system_storage, config.user_storage, epoch_counters[r]
                    )
                end_write = time.time()
                timing_stats.add_result("write", end_write - begin_write)

                if config.benchmarking:
                    begin_watch = time.time()
                # start watch delivery
                for r in regions:
                    # if event_type == DistributorEventType.SET_DATA:
                    #    watches_submitters.append(
                    #        executor.submit(launch_watcher, r, watches)
                    #    )
                    # FIXME: other watchers
                    # FIXME: reenable submission
                    # Query watches from DynaamoDB to decide later
                    # if they should even be scheduled.
                    region_watches[r].query_watches(
                        operation.node.path, [WatchType.GET_DATA]
                    )

                if config.benchmarking:
                    end_watch = time.time()
                    timing_stats.add_result("watch_query", end_watch - begin_watch)

                for r in regions:
                    epoch_counters[r].update(operation.epoch_counters())
                if config.benchmarking:
                    begin_notify = time.time()
                if ret:
                    # notify client about success
                    config.client_channel.notify(
                        client,
                        ret,
                    )
                    processed_events += 1
                else:
                    config.client_channel.notify(
                        client,
                        {"status": "failure", "reason": "distributor failure"},
                    )
                if config.benchmarking:
                    end_notify = time.time()
                    timing_stats.add_result("notify", end_notify - begin_notify)

            except Exception:
                print("Failure!")
                import traceback

                traceback.print_exc()
                config.client_channel.notify(
                    client,
                    {"status": "failure", "reason": "distributor failure"},
                )
        if config.benchmarking:
            begin_watch_wait = time.time()
        for f in watches_submitters:
            f.result()
        if config.benchmarking:
            end_watch_wait = time.time()
            timing_stats.add_result("watch_notify", end_watch_wait - begin_watch_wait)
            end = time.time()
            timing_stats.add_result("total", end - begin)
            timing_stats.add_repetition()

        if (
            config.benchmarking
            and timing_stats.repetitions % config.benchmarking_frequency == 0
        ):
            timing_stats.print()

    except Exception:
        print("Failure!")
        import traceback

        traceback.print_exc()

    # print(f"Successfully processed {processed_events} records out of {len(events)}")
    print(
        f"Request: {context.aws_request_id} "
        f"Read: {StorageStatistics.instance().read_units}\t"
        f"Write: {StorageStatistics.instance().write_units}"
    )
