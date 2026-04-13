# Some methods are based on https://github.com/vllm-project/vllm/blob/main/vllm/entrypoints/utils.py
# Original code licensed under Apache 2.0 License.

import asyncio
import functools
import os
from fastapi import Request
from huggingface_hub import snapshot_download
from usagi.api.models.openai import ModelList
from usagi.utils.config import settings
import logging
from usagi.api.models.openai import Model
import boto3

# Configure logging
logger = logging.getLogger(__name__)

async def listen_for_disconnect(request: Request) -> None:
    """Returns if a disconnect message is received"""
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            # If load tracking is enabled *and* the counter exists, decrement
            # it. Combines the previous nested checks into a single condition
            # to satisfy the linter rule.
            if getattr(
                request.app.state, "enable_server_load_tracking", False
            ) and hasattr(request.app.state, "server_load_metrics"):
                request.app.state.server_load_metrics -= 1
            break

def with_cancellation(handler_func):
    """Decorator that allows a route handler to be cancelled by client
    disconnections.

    This does _not_ use request.is_disconnected, which does not work with
    middleware. Instead this follows the pattern from
    starlette.StreamingResponse, which simultaneously awaits on two tasks- one
    to wait for an http disconnect message, and the other to do the work that we
    want done. When the first task finishes, the other is cancelled.

    A core assumption of this method is that the body of the request has already
    been read. This is a safe assumption to make for fastapi handlers that have
    already parsed the body of the request into a pydantic model for us.
    This decorator is unsafe to use elsewhere, as it will consume and throw away
    all incoming messages for the request while it looks for a disconnect
    message.

    In the case where a `StreamingResponse` is returned by the handler, this
    wrapper will stop listening for disconnects and instead the response object
    will start listening for disconnects.
    """

    # Functools.wraps is required for this wrapper to appear to fastapi as a
    # normal route handler, with the correct request type hinting.
    @functools.wraps(handler_func)
    async def wrapper(*args, **kwargs):
        # The request is either the third positional arg or `raw_request`
        request = args[2] if len(args) > 1 else kwargs["raw_request"]

        handler_task = asyncio.create_task(handler_func(*args, **kwargs))
        cancellation_task = asyncio.create_task(listen_for_disconnect(request))

        done, pending = await asyncio.wait(
            [handler_task, cancellation_task], return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()

        if handler_task in done:
            return handler_task.result()
        return None

    return wrapper

# List available models
def list_models() -> ModelList:
    """List available models."""
    models = []
    for creator in os.listdir(settings.STORAGE_PATH):
        owner = os.path.basename(creator)
        for model in os.listdir(os.path.join(settings.STORAGE_PATH, creator)):
            name = os.path.basename(model)
            created_at = os.path.getctime(os.path.join(settings.STORAGE_PATH, creator, model))
            models.append(Model(id=f"{owner}/{name}", created=int(created_at), owned_by=owner))
        
    return ModelList(data=models) 

# Check if the model directory is present
def is_model_downloaded(model_name: str) -> bool:
    """Check if the model is already downloaded in the models directory."""
    model_path = os.path.join(settings.STORAGE_PATH, model_name)
    return os.path.exists(model_path)

# Download the model from the specified source
def download_model(model_name: str) -> None:
    """Download the model from the specified source."""
    # Check if the download directory exists
    if not os.path.exists(settings.STORAGE_PATH):
        os.makedirs(settings.STORAGE_PATH)

    # Check the MODEL_REGISTRY and call the correct method
    if settings.MODEL_REGISTRY == "hf":
        download_from_hf(model_name)
    elif settings.MODEL_REGISTRY == "s3":
        download_from_s3(model_name)
    else:
        raise ValueError(f"Invalid MODEL_REGISTRY: {settings.MODEL_REGISTRY}")
    
def download_from_hf(model_name: str) -> None:
    """Download the model from the Hugging Face Hub."""
    
    snapshot_download(repo_id=model_name, local_dir=os.path.join(settings.STORAGE_PATH, model_name))

def download_from_s3(model_name: str) -> None:
    """Download the model from the S3 bucket."""
    
    # Create an S3 client
    s3 = boto3.client('s3')

    logger.info(f"Downloading model {model_name} from S3...")

    # Create the directory
    os.makedirs(os.path.join(settings.STORAGE_PATH, model_name), exist_ok=True)
    

    # TODO: change this or at least make it customizable
    prefix = "models/" + model_name

    # Download the model
    try:
        paginator = s3.get_paginator('list_objects_v2')
        page_iterator = paginator.paginate(Bucket=settings.S3_BUCKET_NAME, Prefix=prefix)
        for page in page_iterator:
            if 'Contents' in page:
                for obj in page['Contents']:
                    key = obj['Key']
                    file_path = os.path.join(settings.STORAGE_PATH, model_name, os.path.basename(key))
                    if not os.path.exists(os.path.dirname(file_path)):
                        os.makedirs(os.path.dirname(file_path))
                    logger.info(f"Downloading {key} to {file_path}")
                    s3.download_file(settings.S3_BUCKET_NAME, key, file_path)
    except Exception as e:
        logger.error(f"Error downloading model {model_name} from S3: {e}")
        raise e