use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::utils::ChatMessage;

// Message model for chat completion requests
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub role: String,
    pub content: String,
}

impl From<&Message> for ChatMessage {
    fn from(m: &Message) -> Self {
        ChatMessage {
            role: m.role.clone(),
            content: m.content.clone(),
        }
    }
}

// Chat Completion Request
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatCompletionRequest {
    #[serde(default)]
    pub model: String,
    pub messages: Vec<Message>,
    /// Deprecated: use max_completion_tokens instead.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_tokens: Option<i32>,
    /// Preferred over max_tokens when both are present.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_completion_tokens: Option<i32>,
    #[serde(default = "default_temperature")]
    pub temperature: f32,
    #[serde(default = "default_top_k")]
    pub top_k: i32,
    #[serde(default = "default_top_p")]
    pub top_p: f32,
    #[serde(default = "default_frequency_penalty")]
    pub frequency_penalty: f32,
    #[serde(default = "default_presence_penalty")]
    pub presence_penalty: f32,
    #[serde(default)]
    pub stream: bool,
    #[serde(default = "default_n")]
    pub n: i32,
}

impl ChatCompletionRequest {
    pub fn effective_max_tokens(&self) -> i32 {
        self.max_completion_tokens
            .or(self.max_tokens)
            .unwrap_or(default_max_tokens())
    }
}

// Legacy Completion Request
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompletionRequest {
    pub model: String,
    pub prompt: String,
    #[serde(default = "default_max_tokens")]
    pub max_tokens: i32,
    #[serde(default = "default_temperature")]
    pub temperature: f32,
    #[serde(default = "default_top_p")]
    pub top_p: f32,
    #[serde(default = "default_n")]
    pub n: i32,
    #[serde(default = "default_presence_penalty")]
    pub presence_penalty: f32,
    #[serde(default = "default_frequency_penalty_completion")]
    pub frequency_penalty: f32,
    #[serde(default = "default_top_k")]
    pub top_k: i32,
    #[serde(default)]
    pub stream: bool,
}

// Default value functions
fn default_max_tokens() -> i32 {
    250
}
fn default_temperature() -> f32 {
    0.0
}
fn default_top_k() -> i32 {
    1
}
fn default_top_p() -> f32 {
    1.0
}
fn default_frequency_penalty() -> f32 {
    0.0
}
fn default_frequency_penalty_completion() -> f32 {
    0.0
}
fn default_presence_penalty() -> f32 {
    0.0
}
fn default_n() -> i32 {
    1
}

#[derive(PartialEq, Eq, Debug)]
pub enum RequestKind {
    ChatCompletion,
    TextCompletion,
}

// Common interface for extracting routing information
pub trait RoutableRequest: Serialize {
    /// Get RequestKind for this request
    fn get_kind(&self) -> RequestKind;

    /// For chat completions: messages with role + content preserved.
    /// Returns `None` for text completions.
    fn get_chat_messages(&self) -> Option<Vec<ChatMessage>>;

    /// For text completions: borrow the raw prompt string.
    /// Returns `None` for chat completions.
    fn as_text_prompt(&self) -> Option<&str>;

    /// Get the json
    fn get_json(&self) -> Value {
        serde_json::to_value(self).unwrap()
    }

    /// Get number of output tokens requested (max_tokens)
    fn get_expected_tokens(&self) -> usize;

    /// Get the model name
    fn get_model(&self) -> &str;

    /// Check if streaming is enabled
    fn is_streaming(&self) -> bool;
}

impl RoutableRequest for ChatCompletionRequest {
    fn get_kind(&self) -> RequestKind {
        RequestKind::ChatCompletion
    }

    fn get_chat_messages(&self) -> Option<Vec<ChatMessage>> {
        Some(self.messages.iter().map(ChatMessage::from).collect())
    }

    fn as_text_prompt(&self) -> Option<&str> {
        None
    }

    fn get_model(&self) -> &str {
        &self.model
    }

    fn get_expected_tokens(&self) -> usize {
        self.effective_max_tokens() as usize
    }

    fn is_streaming(&self) -> bool {
        self.stream
    }
}

impl RoutableRequest for CompletionRequest {
    fn get_kind(&self) -> RequestKind {
        RequestKind::TextCompletion
    }

    fn get_chat_messages(&self) -> Option<Vec<ChatMessage>> {
        None
    }

    fn as_text_prompt(&self) -> Option<&str> {
        Some(&self.prompt)
    }

    fn get_model(&self) -> &str {
        &self.model
    }

    fn get_expected_tokens(&self) -> usize {
        self.max_tokens as usize
    }

    fn is_streaming(&self) -> bool {
        self.stream
    }
}
