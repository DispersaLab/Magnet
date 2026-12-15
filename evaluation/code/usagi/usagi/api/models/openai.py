from typing import Optional
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

# TODO Here we should support all openai apis

# Models for OpenAI-compatible API requests
# Requests
class ContentBlock(BaseModel):
    """Single content block in a multimodal message (OpenAI format).
    
    Attributes:
        type (str): The type of content block (e.g., "text", "image_url")
        text (str): The text content (for type="text")
    """
    model_config = ConfigDict(extra='ignore')

    type: str
    text: Optional[str] = None


class Message(BaseModel):
    """Message model for chat completion requests.
    
    Attributes:
        role (str): The role of the message sender (e.g., "user", "assistant")
        content (str | list[ContentBlock]): The content of the message.
            The OpenAI SDK may send content as a list of content blocks
            instead of a plain string; these are normalized to a single string.
    """
    model_config = ConfigDict(extra='ignore')

    role: str
    content: Optional[str | list[ContentBlock]] = None

    @field_validator('role')
    def validate_role(cls, role):
        if role not in ["user", "assistant", "system", "tool", "function"]:
            raise ValueError("Role must be 'user', 'assistant', 'system', 'tool', or 'function'")
        return role

    @field_validator('content')
    def normalize_content(cls, v):
        """Flatten list of content blocks into a single string."""
        if isinstance(v, list):
            return " ".join(block.text for block in v if block.text is not None)
        return v


class ChatCompletionRequest(BaseModel):
    """Request model for chat completion API.
    
    Attributes:
        model (str): The model to use for completion
        messages (list[Message]): The conversation history
        max_tokens (int): Maximum number of tokens to generate
        temperature (float): Sampling temperature (0.0 to 1.0)
        top_k (int): Top-k sampling parameter
        top_p (float): Top-p sampling parameter
        frequency_penalty (float): Penalty for repeated tokens
        presence_penalty (float): Penalty for new tokens
        stream (bool): Whether to stream the response
        n (int): Number of completions to generate
    """
    # Ignore unknown fields sent by the OpenAI SDK (e.g. logprobs, store, ...)
    model_config = ConfigDict(extra='ignore')

    model: str = ""
    messages: list[Message]
    max_tokens: int = 250
    max_completion_tokens: Optional[int] = None  # OpenAI SDK >= 1.x alias for max_tokens
    temperature: Optional[float] = 0.0
    top_k: Optional[int] = 1
    top_p: Optional[float] = 1.0
    frequency_penalty: Optional[float] = 0.0
    presence_penalty: Optional[float] = 0.0
    stream: Optional[bool] = False
    n: Optional[int] = 1

    @model_validator(mode='after')
    def resolve_max_tokens(self):
        """Use max_completion_tokens as max_tokens if the latter was not explicitly set."""
        if self.max_completion_tokens is not None:
            self.max_tokens = self.max_completion_tokens
        return self

    @field_validator('temperature')
    def validate_temperature(cls, v):
        if v is None:
            return 0.0
        if not (0.00 <= v <= 5.00):
            raise ValueError("Temperature must be between 0.0 and 5.0")
        return v

    @field_validator('top_p')
    def validate_top_p(cls, v):
        if v is None:
            return 1.0
        if not (0.00 <= v <= 1.00):
            raise ValueError("Top_p must be between 0.0 and 1.0")
        return v

    @field_validator('frequency_penalty')
    def validate_frequency_penalty(cls, v):
        if v is None:
            return 0.0
        if not (-2.00 <= v <= 2.00):
            raise ValueError("Frequency penalty must be between -2.0 and 2.0")
        return v

    @field_validator('presence_penalty')
    def validate_presence_penalty(cls, v):
        if v is None:
            return 0.0
        if not (-2.00 <= v <= 2.00):
            raise ValueError("Presence penalty must be between -2.0 and 2.0")
        return v
    
    @field_validator('n')
    def validate_n(cls, v):
        if v is None:
            return 1
        if v == 0:
            raise ValueError("N must be greater than 0")
        return v


# Legacy completion api   
class CompletionRequest(BaseModel):
    """Completion model for completion requests.

    Attributes:
        model (str): The model to use for
        prompt (str): The prompt to generate completions for.
        max_tokens (int): Maximum number of tokens to generate
        temperature (float): Sampling temperature (0.0 to 1.0)
        top_p (float): Top-p sampling parameter
        n (int): Number of completions to generate
        presence_penalty (float): Penalty for new tokens
        frequency_penalty (float): Penalty for repeated tokens
        top_k (int): Top-k sampling parameter
        stream (bool): Whether to stream the response
    """
    model_config = ConfigDict(extra='ignore')

    model: str
    prompt: str
    max_tokens: int = 250
    temperature: Optional[float] = 0.0
    top_p: Optional[float] = 1.0
    n: Optional[int] = 1
    presence_penalty: Optional[float] = 0.0
    frequency_penalty: Optional[float] = 0.0
    top_k: Optional[int] = 1
    stream: Optional[bool] = False

    @field_validator('frequency_penalty')
    def validate_frequency_penalty(cls, v):
        if v is None:
            return 0.0
        if not (-2.00 <= v <= 2.00):
            raise ValueError("Frequency penalty must be between -2.0 and 2.0")
        return v

    @field_validator('presence_penalty')
    def validate_presence_penalty(cls, v):
        if v is None:
            return 0.0
        if not (-2.00 <= v <= 2.00):
            raise ValueError("Presence penalty must be between -2.0 and 2.0")
        return v

    @field_validator('temperature')
    def validate_temperature(cls, v):
        if v is None:
            return 0.0
        if not (0.00 <= v <= 5.00):
            raise ValueError("Temperature must be between 0.0 and 5.0")
        return v

    @field_validator('top_p')
    def validate_top_p(cls, v):
        if v is None:
            return 1.0
        if not (0.00 <= v <= 1.00):
            raise ValueError("Top_p must be between 0.0 and 1.0")
        return v

    @field_validator('n')
    def validate_n(cls, v):
        if v is None:
            return 1
        if v == 0:
            raise ValueError("N must be greater than 0")
        return v


class PromptTokenUsageInfo(BaseModel):
    cached_tokens: Optional[int] = None


# Usage model (shared by both chat and completion responses)
class Usage(BaseModel):
    """Token usage statistics.
    
    Attributes:
        prompt_tokens (int): Number of tokens in the prompt
        completion_tokens (int): Number of tokens in the completion
        total_tokens (int): Total number of tokens (prompt + completion)
    """
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    prompt_tokens_details: Optional[PromptTokenUsageInfo] = None


# Responses
class Delta(BaseModel):
    """Delta model for chat completion requests.

    Attributes:
        role (str): The role of the message
        content (bytes): The content of the message
    """
    role: Optional[str] = None
    content: Optional[str] = None
    

class ChatCompletionResponseChoice(BaseModel):
    """Response choice model for chat completion API.
    
    Attributes:
        index (int): The index of the choice
        message (Message): The generated message
        delta (Delta): The delta of the generated message
        finish_reason (str): The reason for finishing the generation 
    """
    index: int
    message: Optional[Message] = None
    delta: Optional[Delta] = None
    finish_reason: Optional[str] = None


class ChatCompletionResponse(BaseModel):
    """Response model for chat completion API.
    
    Attributes:
        id (str): The unique identifier for the completion
        object (str): The type of object returned
        created (int): Timestamp of creation
        model (str): The model used for completion
        choices (list[ChatCompletionResponseChoice]): List of generated choices
        usage (Usage): Token usage statistics
    """
    id: str
    object: str = "chat.completion"
    created: int
    model: Optional[str] = None
    choices: list[ChatCompletionResponseChoice]
    usage: Optional[Usage] = None


class Model(BaseModel):
    """Model model for chat completion requests.

    Attributes:
        id (str): The unique identifier for the model
        object (str): The type of object returned
        owned_by (str): The owner of the model
        created (int): Timestamp of creation
    """
    id: str
    object: str = "model"
    created: int = 1677649963
    owned_by: str = "Usagi"


class ModelList(BaseModel):
    """List of models available.

    Attributes:
        object (str): The type of object returned
        data (list[Model]): List of models
    """
    object: str = "list"
    data: list[Model]


class CompletionResponseChoice(BaseModel):
    """Choice model for completion response.
    
    Attributes:
        text (str): The generated text
        index (int): The index of the choice
        finish_reason (str): The reason for finishing the generation
    """
    text: str
    index: int
    finish_reason: Optional[str] = None
    

class CompletionResponse(BaseModel):
    """Response model for completion API.
    
    Attributes:
        id (str): The unique identifier for the completion
        object (str): The type of object returned
        created (int): Timestamp of creation
        model (str): The model used for completion
        choices (list[CompletionResponseChoice]): List of generated choices
        usage (Usage): Token usage statistics
    """
    id: str
    object: str = "text_completion"
    created: int
    model: Optional[str] = None
    choices: list[CompletionResponseChoice]
    usage: Optional[Usage] = None