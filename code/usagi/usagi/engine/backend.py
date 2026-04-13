from __future__ import annotations
from abc import ABC, abstractmethod
from typing import List, Optional
from fastapi import Request, Response
from usagi.api.models.openai import ChatCompletionRequest, ChatCompletionResponse
from usagi.api.models.openai import CompletionRequest
from usagi.engine.utils import with_cancellation

class AsyncBackend():
    """Abstact class for async backends."""

    def __init__(self, strategy: Strategy) -> None:
        """
        Initialize the backend with a given strategy.
        Args:
            strategy (Strategy): The inference backend to use.
        """
        self._strategy = strategy

    @property
    def strategy(self) -> Strategy:
        """
        Get the current strategy.
        Returns:
            Strategy: The current backend strategy.
        """
        return self._strategy
    
    @strategy.setter
    def strategy(self, strategy: Strategy) -> None:
        """Set a new backend."""
        self._strategy = strategy

    @with_cancellation
    async def generate(self, request: ChatCompletionRequest, raw_request: Request) -> Response:
        """
        Generate a chat completion response asynchronously.
        Args:
            request (ChatCompletionRequest): The chat completion request.
            raw_request (Request): The raw FastAPI request object.
        Returns:
            ChatCompletionResponse: The generated chat completion response.
        """
        return await self._strategy.generate(request, raw_request)
    
    @with_cancellation
    async def completion(self, request: CompletionRequest, raw_request: Request) -> Response:
        """
        Generate a completion response asynchronously.
        Args:
            request (CompletionRequest): The completion request.
            raw_request (Request): The raw FastAPI request object.
        Returns:
            Response: The generated completion response.
        """
        return await self._strategy.completion(request, raw_request)

class Strategy(ABC):
    """Abstract class for inference backends"""

    @abstractmethod
    async def generate(self, request: ChatCompletionRequest, raw_request: Request) -> Response:
        """Generate a chat completion response asynchronously."""
        pass

    @abstractmethod
    async def completion(self, request: CompletionRequest, raw_request: Request) -> Response:
        """Generate a completion response asynchronously."""
        pass



# Global singleton instance 
_backend_instance: Optional[AsyncBackend] = None

def get_backend() -> AsyncBackend:
    """Get the global backend instance."""
    if _backend_instance is None:
        raise RuntimeError("Backend not initialized. Call initialize_backend() first.")
    return _backend_instance


def initialize_backend(strategy: Strategy) -> AsyncBackend:
    """Initialize the global backend instance."""
    global _backend_instance
    if _backend_instance is None:
        _backend_instance = AsyncBackend(strategy)
    return _backend_instance