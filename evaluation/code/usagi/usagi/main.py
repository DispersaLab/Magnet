import uvicorn
import logging
import shlex
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from usagi.api import api_server, tokenize_server
from usagi.utils.logging import setup_logging
from usagi.utils.config import settings
from usagi.engine.backend import initialize_backend
from usagi.engine.vllm.async_vllm import AsyncVLLMEngine
from usagi.engine.vllm.sync_vllm import SyncVLLMEngine
from vllm.engine.arg_utils import EngineArgs
from vllm.engine.arg_utils import AsyncEngineArgs
from usagi.utils.parser import parse_args
from usagi.api import scheduler_server
from usagi.engine.vllm.batch_sync_vllm import BatchSyncVLLMEngine
from usagi.engine.vllm.batch_sync_scalable_vllm import BatchSyncScalableVLLMEngine
from usagi.engine.vllm.batch_async_vllm import BatchASyncVLLMEngine
from usagi.api.scheduler_server import close_http_client, init_prefill_semaphore


try:
    # vLLM > 0.10.0
    from vllm.utils.argparse_utils import FlexibleArgumentParser
except ImportError:
    #  vLLM <= 0.10.0
    from vllm.utils import FlexibleArgumentParser

# Initialize logging
setup_logging()
logger = logging.getLogger(__name__)

# Parse known args for Usagi. The rest are for the engine.
usagi_args, engine_args_list = parse_args()

settings.SCHEDULER_URL = usagi_args.scheduler_addr
settings.SCHEDULER_MAX_IN_FLIGHT = usagi_args.scheduler_max_in_flight
settings.SCHEDULER_PREFILL_CONCURRENCY = usagi_args.scheduler_prefill_concurrency

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Handles startup and shutdown events for the FastAPI application.
    """
    # Check if vllm_args_list is empty, use fallback from environment
    args_to_use = engine_args_list
        
    if not args_to_use:
        logger.warning("Engine arguments list is empty! Attempting to load from ENGINE_ARGS environment variable")
            
        if settings.ENGINE_ARGS:
            # Parse the string from environment variable using shlex to handle quoted strings properly
            args_to_use = shlex.split(settings.ENGINE_ARGS)
            logger.info(f"Loaded engine args from ENGINE_ARGS env: {args_to_use}")
        else:
            logger.warning("ENGINE_ARGS environment variable is not set and no arguments were provided in the command line. Using default arguments!")

    init_prefill_semaphore(settings.SCHEDULER_PREFILL_CONCURRENCY)
    logger.warning(f"Final engine to use: {settings.ENGINE} with args: {args_to_use}")
    logger.warning(f"Usagi starting with settings: {usagi_args}")
    
    if settings.ENGINE == "vllm-async":        
        # Parse vLLM arguments
        parser = FlexibleArgumentParser(description="vLLM API Server")
        AsyncEngineArgs.add_cli_args(parser)
        vllm_args = parser.parse_args(args_to_use)
        
        # Initialize the engine
        engine = AsyncVLLMEngine(vllm_args, usagi_args.metrics, usagi_args.metrics_dir)  # type: ignore
        initialize_backend(engine)
    elif settings.ENGINE == "vllm-sync":
        # Parse vLLM arguments
        parser = FlexibleArgumentParser(description="vLLM API Server")
        EngineArgs.add_cli_args(parser)
        vllm_args = parser.parse_args(args_to_use)
        
        # Initialize the engine
        engine = SyncVLLMEngine(vllm_args)  # type: ignore
        initialize_backend(engine)

    elif settings.ENGINE == "vllm-sync-batch":
        # Parse vLLM arguments
        parser = FlexibleArgumentParser(description="vLLM API Server")
        EngineArgs.add_cli_args(parser)
        vllm_args = parser.parse_args(args_to_use)
        
        # Initialize the engine
        engine = BatchSyncVLLMEngine(vllm_args, usagi_args.max_seqs, usagi_args.max_timeout, usagi_args.max_tokens, usagi_args.metrics, usagi_args.metrics_dir)  # type: ignore
        initialize_backend(engine)

    elif settings.ENGINE == "vllm-async-batch":
        parser = FlexibleArgumentParser(description="vLLM API Server")
        AsyncEngineArgs.add_cli_args(parser)
        vllm_args = parser.parse_args(args_to_use)

        engine = BatchASyncVLLMEngine(vllm_args, usagi_args.max_seqs, usagi_args.max_timeout, usagi_args.max_tokens, usagi_args.dispatch_delay, usagi_args.metrics, usagi_args.metrics_dir)  # type: ignore
        initialize_backend(engine)

    elif settings.ENGINE == "vllm-sync-batch-scalable":
        parser = FlexibleArgumentParser(description="vLLM API Server")
        EngineArgs.add_cli_args(parser)
        vllm_args = parser.parse_args(args_to_use)

        engine = BatchSyncScalableVLLMEngine(vllm_args, usagi_args.max_seqs, usagi_args.max_timeout, usagi_args.max_tokens, usagi_args.parallelism, usagi_args.metrics, usagi_args.metrics_dir)  # type: ignore
        initialize_backend(engine)
    else:
        logger.info("Usagi application started (no engine initialized)")
        yield

    logger.info("Usagi started!")
    yield
    await close_http_client()
    logger.info("Usagi application stopped")


# Create FastAPI application
app = FastAPI(
    title=settings.APP_NAME,
    description="Usagi Benchmark",
    version="0.1.0",
    docs_url="/docs" if settings.ENVIRONMENT == "development" else None,
    redoc_url="/redoc" if settings.ENVIRONMENT == "development" else None,
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    body = await request.body()
    logger.error("=== 422 VALIDATION ERROR ===")
    logger.error(f"URL:    {request.url}")
    logger.error(f"Body:   {body.decode('utf-8', errors='replace')}")
    logger.error(f"Errors: {exc.errors()}")
    logger.error("============================")
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors()},
    )


# /health for guideLLM 0.5.0
@app.get("/api/health")
async def root_health_check():
    return {"status": "ok"}

# /health for vllm-router worker health check
@app.get("/health")
async def vllm_router_health_check():
    return {"status": "ok"}

# Middleware configuration
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_HOSTS,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# Include API routes
app.include_router(api_server.router, prefix="/api/v1")
app.include_router(scheduler_server.router, prefix="/api")
app.include_router(tokenize_server.router, prefix="/api")

def main():
    """
    This function is now only responsible for starting the Uvicorn server.
    Argument parsing is handled at the module level.
    """
    uvicorn.run(
        app,
        host=usagi_args.host,
        port=usagi_args.port,
        workers=usagi_args.workers,
        reload=usagi_args.reload,
    )

if __name__ == "__main__":
    main()
