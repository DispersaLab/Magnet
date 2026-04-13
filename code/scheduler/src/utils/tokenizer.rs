//! HuggingFace tokenizer wrapper.

use std::path::Path;

use anyhow::{Context, Result};
use tokenizers::Tokenizer as HfTokenizer;

use crate::utils::chat_template::{self, ChatMessage, ChatTemplateProcessor};

/// Input to the tokeniser — either a chat or a raw text prompt.
pub enum TokenizerInput<'a> {
    /// `POST /v1/chat/completions`
    Chat {
        messages: &'a [ChatMessage],
        add_generation_prompt: bool,
    },
    /// `POST /v1/completions`
    Text(&'a str),
}

pub struct HuggingFaceTokenizer {
    tokenizer: HfTokenizer,
    chat_template: Option<String>,
    bos_token: Option<String>,
    eos_token: Option<String>,
}

impl HuggingFaceTokenizer {
    /// Load a tokenizer from the HuggingFace Hub, given a model ID.
    pub fn from_pretrained(model_id: &str) -> Result<Self> {
        let api =
            hf_hub::api::sync::Api::new().context("failed to initialize huggingface hub api")?;
        let repo = api.model(model_id.to_string());

        // Fetch the core tokenizer.json file (required)
        let tokenizer_path = repo
            .get("tokenizer.json")
            .context("failed to fetch tokenizer.json from HuggingFace Hub")?;

        let tokenizer = HfTokenizer::from_file(&tokenizer_path)
            .map_err(|e| anyhow::anyhow!("failed to load tokenizer: {e}"))?;

        // Attempt to fetch tokenizer_config.json for the chat template (optional)
        let chat_template = if let Ok(config_path) = repo.get("tokenizer_config.json") {
            let path_str = config_path.to_str().context("invalid path encoding")?;
            // If the config exists but parsing fails, we safely fallback to None
            chat_template::load_chat_template_from_config(path_str).unwrap_or(None)
        } else {
            None
        };

        Ok(Self {
            tokenizer,
            chat_template,
            bos_token: None,
            eos_token: None,
        })
    }

    /// Load from a directory containing `tokenizer.json` and optionally
    /// `tokenizer_config.json` (for the chat template and special tokens).
    pub fn from_dir(dir: impl AsRef<Path>) -> Result<Self> {
        let dir = dir.as_ref();

        let tokenizer = HfTokenizer::from_file(dir.join("tokenizer.json"))
            .map_err(|e| anyhow::anyhow!("failed to load tokenizer: {e}"))?;

        let config_path = dir.join("tokenizer_config.json");
        let chat_template = if config_path.exists() {
            let path_str = config_path.to_str().context("invalid path encoding")?;
            chat_template::load_chat_template_from_config(path_str)?
        } else {
            None
        };

        Ok(Self {
            tokenizer,
            chat_template,
            bos_token: None,
            eos_token: None,
        })
    }

    /// Load from a single `tokenizer.json` file (no chat template).
    pub fn from_file(path: impl AsRef<Path>) -> Result<Self> {
        let tokenizer = HfTokenizer::from_file(path.as_ref())
            .map_err(|e| anyhow::anyhow!("failed to load tokenizer: {e}"))?;
        Ok(Self {
            tokenizer,
            chat_template: None,
            bos_token: None,
            eos_token: None,
        })
    }

    /// Create from an already-constructed `HfTokenizer`.
    pub fn from_tokenizer(tokenizer: HfTokenizer) -> Self {
        Self {
            tokenizer,
            chat_template: None,
            bos_token: None,
            eos_token: None,
        }
    }

    /// Override (or set) the Jinja chat template at runtime.
    pub fn set_chat_template(&mut self, template: impl Into<String>) {
        self.chat_template = Some(template.into());
    }

    /// Convert a request into a flat list of token ids.
    pub fn tokenize(&self, input: &TokenizerInput<'_>) -> Result<Vec<u32>> {
        let text = match input {
            TokenizerInput::Text(prompt) => prompt.to_string(),
            TokenizerInput::Chat {
                messages,
                add_generation_prompt,
            } => self.apply_chat_template(messages, *add_generation_prompt)?,
        };

        let encoding = self
            .tokenizer
            .encode(text.as_str(), false)
            .map_err(|e| anyhow::anyhow!("tokenization failed: {e}"))?;

        Ok(encoding.get_ids().to_vec())
    }

    pub fn apply_chat_template(
        &self,
        messages: &[ChatMessage],
        add_generation_prompt: bool,
    ) -> Result<String> {
        match &self.chat_template {
            Some(template) => {
                let processor = ChatTemplateProcessor::new(
                    template.clone(),
                    self.bos_token.clone(),
                    self.eos_token.clone(),
                );
                processor.apply_chat_template(messages, add_generation_prompt)
            }
            None => {
                // Fallback: simple default rendering if no template is provided.
                let mut rendered = String::new();
                for msg in messages {
                    rendered.push_str(&format!("{}: {}\n", msg.role, msg.content));
                }
                if add_generation_prompt {
                    rendered.push_str("assistant: ");
                }
                Ok(rendered)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Helper function to create a minimal dummy tokenizer for unit tests
    /// by loading a basic BPE model from a raw JSON string.
    fn create_dummy_tokenizer() -> HfTokenizer {
        let minimal_json = r#"{
            "version": "1.0",
            "model": {
                "type": "BPE",
                "vocab": { "[UNK]": 0 },
                "merges": [],
                "unk_token": "[UNK]"
            }
        }"#;

        HfTokenizer::from_bytes(minimal_json.as_bytes())
            .expect("Failed to create dummy tokenizer from minimal JSON")
    }

    /// Helper function to create dummy chat messages.
    fn create_dummy_messages() -> Vec<ChatMessage> {
        vec![
            ChatMessage {
                role: "system".to_string(),
                content: "You are a helpful assistant.".to_string(),
            },
            ChatMessage {
                role: "user".to_string(),
                content: "Hello!".to_string(),
            },
        ]
    }

    #[test]
    fn test_from_tokenizer() {
        let hf_tok = create_dummy_tokenizer();
        let wrapper = HuggingFaceTokenizer::from_tokenizer(hf_tok);

        assert!(wrapper.chat_template.is_none());
        assert!(wrapper.bos_token.is_none());
        assert!(wrapper.eos_token.is_none());
    }

    #[test]
    fn test_set_chat_template() {
        let mut wrapper = HuggingFaceTokenizer::from_tokenizer(create_dummy_tokenizer());
        let jinja_template = "{{ message.role }}: {{ message.content }}";

        wrapper.set_chat_template(jinja_template);
        assert_eq!(wrapper.chat_template.unwrap(), jinja_template);
    }

    #[test]
    fn test_fallback_chat_template_rendering() {
        let wrapper = HuggingFaceTokenizer::from_tokenizer(create_dummy_tokenizer());
        let messages = create_dummy_messages();

        // Test without generation prompt
        let rendered = wrapper.apply_chat_template(&messages, false).unwrap();
        let expected = "system: You are a helpful assistant.\nuser: Hello!\n";
        assert_eq!(rendered, expected);

        // Test with generation prompt
        let rendered_with_prompt = wrapper.apply_chat_template(&messages, true).unwrap();
        let expected_with_prompt =
            "system: You are a helpful assistant.\nuser: Hello!\nassistant: ";
        assert_eq!(rendered_with_prompt, expected_with_prompt);
    }

    #[test]
    fn test_tokenize_text() {
        let wrapper = HuggingFaceTokenizer::from_tokenizer(create_dummy_tokenizer());
        let input = TokenizerInput::Text("Hello world");

        // Note: Because our dummy tokenizer is completely empty and un-trained,
        // it will likely drop unrecognized tokens and return an empty vec or just UNK.
        // We are primarily testing the Rust enum routing and error handling here.
        let result = wrapper.tokenize(&input);
        assert!(
            result.is_ok(),
            "Tokenizing plain text should not return an error"
        );
    }

    #[test]
    fn test_tokenize_chat_fallback() {
        let wrapper = HuggingFaceTokenizer::from_tokenizer(create_dummy_tokenizer());
        let messages = create_dummy_messages();
        let input = TokenizerInput::Chat {
            messages: &messages,
            add_generation_prompt: true,
        };

        let result = wrapper.tokenize(&input);
        assert!(
            result.is_ok(),
            "Tokenizing chat messages should not return an error"
        );
    }

    #[test]
    fn test_from_pretrained_network() {
        // We use a very small, popular tokenizer to test network fetching
        let result = HuggingFaceTokenizer::from_pretrained("Qwen/Qwen3.5-0.8B");

        assert!(result.is_ok(), "Failed to fetch qwen tokenizer from hub");
        let wrapper = result.unwrap();

        // Check if basic tokenization works with the downloaded model
        let input = TokenizerInput::Text("Hello world");
        let tokens = wrapper.tokenize(&input).unwrap();
        assert!(
            !tokens.is_empty(),
            "Downloaded tokenizer produced no tokens"
        );
    }
}
