import logging
from argparse import ArgumentParser, Namespace
from usagi.utils.config import settings

logger = logging.getLogger(__name__)

def parse_args() -> tuple[Namespace, list[str]]:
    """
    Parse command-line arguments for Usagi and the engine.
        Returns:
        tuple[Namespace, list[str]]: A tuple containing the parsed Usagi arguments and a list of engine arguments.
    """
    usagi_parser = ArgumentParser(description="Usagi Benchmark")

    # Usagi-specific arguments
    usagi_parser.add_argument("--host", type=str, default=settings.HOST, help="Host for the API server")
    usagi_parser.add_argument("--port", type=int, default=settings.PORT, help="Port for the API server")
    usagi_parser.add_argument("--workers", type=int, default=settings.WORKERS, help="Number of worker processes")
    usagi_parser.add_argument("--reload", action="store_true", default=settings.DEBUG, help="Enable auto-reload")
    usagi_parser.add_argument("--max-seqs", type=int, default=settings.MAX_SEQS, help="Maximum number of sequences for batching (only for batch vllm)")
    usagi_parser.add_argument("--max-timeout", type=float, default=settings.MAX_TIMEOUT, help="Maximum timeout for requests (only for batch vllm)")
    usagi_parser.add_argument("--max-tokens", type=int, default=settings.MAX_TOKENS, help="Maximum number of tokens for batching (only for batch vllm)")
    usagi_parser.add_argument("--parallelism", type=int, default=settings.PARALLELISM, help="Degree of parallelism for serverless vLLM (only for serverless vllm)")
    usagi_parser.add_argument("--metrics", action="store_true", default=False, help="Enable metrics collection")
    usagi_parser.add_argument("--metrics-dir", type=str, default=settings.METRICS_DIR, help="Directory to save metrics")
    usagi_parser.add_argument("--scheduler_addr", type=str, default=settings.SCHEDULER_URL, help="Scheduler url (only for vllm-serverless)")
    usagi_parser.add_argument("--scheduler-max-in-flight", type=int, default=settings.SCHEDULER_MAX_IN_FLIGHT, help="Max concurrent in-flight requests to vLLM per Usagi instance (0 = unlimited)")
    usagi_parser.add_argument("--scheduler-prefill-concurrency", type=int, default=settings.SCHEDULER_PREFILL_CONCURRENCY, help="Max concurrent prefills. 0 = unlimited")
    usagi_parser.add_argument("--dispatch-delay", type=float, default=settings.DISPATCH_DELAY, help="Per-batch dispatch delay in seconds injected before submitting requests to the engine (only for vllm-async-batch)")

    # Parse known args for Usagi. The rest are for the engine.
    usagi_args, engine_args_list = usagi_parser.parse_known_args()

    logger.info(f"Parsed args for the server: {usagi_args}")
    logger.info(f"Parsed args for the engine: {engine_args_list}")

    return usagi_args, engine_args_list