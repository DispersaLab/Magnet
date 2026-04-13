from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional, List
import os

class Settings(BaseSettings):
    # Read settings from environment variables or .env file
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8')
 
    # Application settings
    APP_NAME: str = 'Usagi'
    ENVIRONMENT: str = 'development'
    CACHE_DIR: str = os.environ.get('XDG_CACHE_HOME', os.path.expanduser('~/.cache')) + '/usagi'

    # Engine settings
    ENGINE: str = 'vllm-async' # Options: vllm-async, vllm-sync, vllm-sync-batch, vllm-serverless
    MODEL_NAME: Optional[str] = None
    MODEL_REGISTRY: str = "hf" # Options: hf, local, s3
    ENGINE_ARGS: Optional[str] = None # Engine arguments as a single string

    # Scheduler Setting
    SCHEDULER_URL: str = "http://localhost:8080"
    SCHEDULER_PULL: bool = True
    SCHEDULER_MAX_IN_FLIGHT: int = 0  # 0 = unlimited
    SCHEDULER_PREFILL_CONCURRENCY: int = 0       # 0 = unlimited; max concurrent prefills

    # Serverless settings (only for serverless vllm)
    PARALLELISM: int = 1

    # Batching settings (only for batch vllm)
    MAX_SEQS: int = 50
    MAX_TIMEOUT: float = 0.100
    MAX_TOKENS: int = 262144
    
    # Storage settings
    STORAGE_PATH: str = CACHE_DIR + '/models'
    S3_BUCKET_NAME: Optional[str] = None 
    LAMBDA_MODE: bool = False # Unused for now

    # Development settings
    DEBUG: bool = False
    BENCHMARKING: bool = False
    ADD_DELAY: bool = False
    MEAN_DELAY: float = 0.0 # in ms
    SIGMA_DELAY: float = 0.5 # in ms
    SEED_DELAY: int = 42
    DISPATCH_DELAY: float = 0.0 # per-batch dispatch delay in seconds
    METRICS_DIR: str = ""

    # Server settings
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    WORKERS: int = 1

    # Security settings
    ALLOWED_HOSTS: List[str] = ["*"]

    # Logging settings
    LOG_LEVEL: str = 'INFO'  # Options: DEBUG, INFO, WARNING,
    LOG_FORMAT: str = 'json' # Options: json, plain

# Create global settings instance
settings = Settings()

