use serde::{Deserialize, Serialize};
use serde_json::Value;

// Message model for chat completion requests
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub role: String,
    pub content: String,
}

// Chat Completion Request
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatCompletionRequest {
    #[serde(default)]
    pub model: String,
    pub messages: Vec<Message>,
    #[serde(default = "default_max_tokens")]
    pub max_tokens: i32,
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

// Common interface for extracting routing information
pub trait RoutableRequest: Serialize {
    /// Extract the prompt/content for KV-cache routing
    fn get_prompts(&self) -> Option<Vec<String>>;

    /// Get the json
    fn get_json(&self) -> Value {
        serde_json::to_value(self).unwrap()
    }

    /// Get the model name
    fn get_model(&self) -> &str;

    /// Check if streaming is enabled
    fn is_streaming(&self) -> bool;
}

impl RoutableRequest for ChatCompletionRequest {
    fn get_prompts(&self) -> Option<Vec<String>> {
        Some(self.messages.iter().map(|m| m.content.clone()).collect())
    }

    fn get_model(&self) -> &str {
        &self.model
    }

    fn is_streaming(&self) -> bool {
        self.stream
    }
}

impl RoutableRequest for CompletionRequest {
    fn get_prompts(&self) -> Option<Vec<String>> {
        Some(vec![self.prompt.clone()])
    }

    fn get_model(&self) -> &str {
        &self.model
    }

    fn is_streaming(&self) -> bool {
        self.stream
    }
}
