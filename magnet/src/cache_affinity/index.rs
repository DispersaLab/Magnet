//! Cache index — singleton that owns all vLLM instance state and exposes
//! prefix-matching scoring for routing decisions.
//!
//! # Design
//!
//! ```text
//!  CacheIndex  (singleton, Arc<RwLock<…>>)
//!    ├── HuggingFaceTokenizer         — shared across all instances
//!    ├── BlockHashComputer            — shared, derived from tokenizer config
//!    └── instances: Vec<InstanceEntry>
//!          ├── instance_id: usize
//!          ├── instance_ip: String
//!          ├── KVCacheListener        — ZMQ subscriber for this vLLM worker
//!          └── blocks: Arc<DashMap<u64, BlockEntry>>  
//! ```

use std::{path::PathBuf, sync::Arc};

use anyhow::{Result, bail};
use dashmap::DashMap;
use log::{debug, info};
use tokio::sync::RwLock;

use crate::cache_affinity::listener::{BlockEntry, KVCacheListener};
use crate::utils::chat_template::ChatMessage;
use crate::utils::hasher::{BlockHashComputer, ExtraKeys};
use crate::utils::tokenizer::{HuggingFaceTokenizer, TokenizerInput};

/// Whether the incoming request is a chat or text completion.
/// Determines how the prompt is tokenised before hashing.
#[derive(Debug, Clone)]
pub enum RequestKind<'a> {
    /// `/v1/chat/completions` — pass the message list directly.
    ChatCompletion {
        messages: &'a [ChatMessage],
        add_generation_prompt: bool,
    },
    /// `/v1/completions` — raw prompt string.
    TextCompletion(&'a str),
}

/// Score entry returned by `cache_scores`.
#[derive(Debug, Clone)]
pub struct InstanceScore {
    pub instance_id: usize,
    pub instance_ip: String,
    /// Number of consecutive matching KV blocks from the start of the hash chain.
    pub score: usize,
}

struct InstanceEntry {
    id: usize,
    ip: String,
    listener: KVCacheListener,
    blocks: Arc<DashMap<u64, BlockEntry>>,
}

/// Singleton wrapper.  Clone cheaply — it's just an `Arc`.
#[derive(Clone)]
pub struct CacheIndex(Arc<RwLock<Inner>>);

struct Inner {
    tokenizer: HuggingFaceTokenizer,
    computer: BlockHashComputer,
    instances: Vec<InstanceEntry>,
    next_id: usize,
}

impl CacheIndex {
    /// Create a tokenizer-only index (no KV-cache tracking).
    ///
    /// Used by `LoadAwareRouting` to count input tokens without requiring
    /// `PYTHONHASHSEED` or block-size configuration.
    pub async fn only_tokenizer(model_source: &str) -> Result<Self> {
        info!(
            "Initializing tokenizer-only CacheIndex for model '{}'",
            model_source
        );
        let tokenizer = Self::load_tokenizer(model_source).await?;
        let computer = BlockHashComputer::new(16, "0"); // defaults, unused
        Ok(Self(Arc::new(RwLock::new(Inner {
            tokenizer,
            computer,
            instances: Vec::new(),
            next_id: 0,
        }))))
    }

    /// Create the index.
    ///
    /// `model_source` can be:
    /// - a HuggingFace model id (`"meta-llama/Llama-3.1-8B-Instruct"`)
    /// - an absolute or relative local path (`"/models/llama3"`)
    ///
    /// `block_size` must match the vLLM config (default 16).
    /// `pythonhashseed` must match the `PYTHONHASHSEED` env var on the vLLM
    /// process (needed to reproduce `NONE_HASH`).
    pub async fn new(model_source: &str, block_size: usize, pythonhashseed: &str) -> Result<Self> {
        info!("Initializing CacheIndex for model '{}'", model_source);

        let tokenizer = Self::load_tokenizer(model_source).await?;

        let computer = BlockHashComputer::new(block_size, pythonhashseed);

        Ok(Self(Arc::new(RwLock::new(Inner {
            tokenizer,
            computer,
            instances: Vec::new(),
            next_id: 0,
        }))))
    }

    /// Register a new vLLM worker. Starts the ZMQ listener immediately.
    pub async fn add_instance(
        &self,
        ip: &str,
        pub_port: u16,
        replay_port: u16,
        topic: &str,
        summary_interval_secs: Option<u64>,
        metrics_dir: Option<PathBuf>,
    ) -> usize {
        let mut inner = self.0.write().await;
        let id = inner.next_id;
        inner.next_id += 1;

        let mut listener = KVCacheListener::new(
            id,
            ip.to_owned(),
            pub_port,
            replay_port,
            topic.to_owned(),
            summary_interval_secs,
            metrics_dir,
        );

        let blocks = listener.blocks();
        listener.start();

        info!(
            "Registered instance {} at {}:{} on topic '{}'",
            id, ip, pub_port, topic
        );

        inner.instances.push(InstanceEntry {
            id,
            ip: ip.to_owned(),
            listener,
            blocks,
        });

        id
    }

    /// Remove a vLLM worker by id, shutting down its listener.
    pub async fn remove_instance(&self, instance_id: usize) {
        let mut inner = self.0.write().await;
        if let Some(pos) = inner.instances.iter().position(|e| e.id == instance_id) {
            let entry = inner.instances.remove(pos);
            entry.listener.shutdown();
            info!("Removed instance {}", instance_id);
        }
    }

    /// Count the number of input tokens for a given request.
    ///
    /// Useful for load estimation when KV-cache scoring is not needed.
    pub async fn count_tokens<'a>(&self, request: RequestKind<'a>) -> Result<usize> {
        let inner = self.0.read().await;
        Ok(Self::tokenize_request(&inner.tokenizer, &request)?.len())
    }

    /// Compute per-instance KV cache scores for a given request.
    ///
    /// Returns `(scores, total_input_tokens)` where:
    /// - `scores` is sorted **descending** by score (best match first)
    /// - `total_input_tokens` is the total number of input tokens in the request prompt
    ///
    /// Returns an error if no workers are registered yet.
    pub async fn cache_scores<'a>(
        &self,
        request: RequestKind<'a>,
    ) -> Result<(Vec<InstanceScore>, usize)> {
        let inner = self.0.read().await;

        if inner.instances.is_empty() {
            bail!("no instances registered");
        }

        // 1. Tokenise
        let tokens = Self::tokenize_request(&inner.tokenizer, &request)?;
        debug!("Tokenised prompt: {} tokens", tokens.len());
        let total_input_tokens = tokens.len();

        // 2. Compute hash chain
        let hashes = inner.computer.compute(None, &tokens, &ExtraKeys::None);
        debug!("Hash chain length: {} blocks", hashes.len());

        if hashes.is_empty() {
            // Prompt shorter than one block — all instances tie at 0.
            let mut scores: Vec<InstanceScore> = inner
                .instances
                .iter()
                .map(|e| InstanceScore {
                    instance_id: e.id,
                    instance_ip: e.ip.clone(),
                    score: 0,
                })
                .collect();
            scores.sort_by(|a, b| b.score.cmp(&a.score));
            return Ok((scores, total_input_tokens));
        }

        // 3. Score each instance: walk the hash chain and count consecutive hits.
        let mut scores: Vec<InstanceScore> = inner
            .instances
            .iter()
            .map(|entry| {
                let score = hashes
                    .iter()
                    .take_while(|bh| entry.blocks.contains_key(&bh.to_u64()))
                    .count();
                InstanceScore {
                    instance_id: entry.id,
                    instance_ip: entry.ip.clone(),
                    score,
                }
            })
            .collect();

        // Sort descending: best match first.
        scores.sort_by(|a, b| b.score.cmp(&a.score));

        debug!(
            "Cache scores: {:?}",
            scores
                .iter()
                .map(|s| (s.instance_id, s.score))
                .collect::<Vec<_>>()
        );

        Ok((scores, total_input_tokens))
    }

    async fn load_tokenizer(source: &str) -> Result<HuggingFaceTokenizer> {
        let path = std::path::Path::new(source);
        if path.exists() {
            info!("Loading tokenizer from local path: {}", source);
            Ok(HuggingFaceTokenizer::from_dir(path)?)
        } else {
            info!("Fetching tokenizer from HuggingFace Hub: {}", source);
            Ok(HuggingFaceTokenizer::from_pretrained(source)?)
        }
    }

    fn tokenize_request(
        tokenizer: &HuggingFaceTokenizer,
        request: &RequestKind<'_>,
    ) -> Result<Vec<u32>> {
        let input = match request {
            RequestKind::TextCompletion(prompt) => TokenizerInput::Text(prompt),
            RequestKind::ChatCompletion {
                messages,
                add_generation_prompt,
            } => TokenizerInput::Chat {
                messages,
                add_generation_prompt: *add_generation_prompt,
            },
        };
        Ok(tokenizer.tokenize(&input)?)
    }
}

#[cfg(test)]
mod tests {
    use dashmap::DashMap;
    use std::str::FromStr;
    use std::sync::Arc;
    use tokenizers::Tokenizer as HfTokenizer;

    use super::*;
    use crate::utils::hasher::BlockHashComputer;
    use crate::utils::tokenizer::HuggingFaceTokenizer;

    /// Returns an `Inner` with a WordLevel tokenizer: "hello"→1, "world"→2.
    /// Use this when tests need the tokenizer to actually emit token ids.
    fn make_inner_word_level(block_size: usize) -> Inner {
        let hf = HfTokenizer::from_str(
            r#"{
            "version": "1.0",
            "truncation": null, "padding": null,
            "added_tokens": [],
            "normalizer": null,
            "pre_tokenizer": {"type": "Whitespace"},
            "post_processor": null, "decoder": null,
            "model": {
                "type": "WordLevel",
                "vocab": {"[UNK]": 0, "hello": 1, "world": 2, "foo": 3, "bar": 4},
                "unk_token": "[UNK]"
            }
        }"#,
        )
        .unwrap();
        Inner {
            tokenizer: HuggingFaceTokenizer::from_tokenizer(hf),
            computer: BlockHashComputer::new(block_size, "42"),
            instances: Vec::new(),
            next_id: 0,
        }
    }

    fn write_minimal_tokenizer_json(dir: &std::path::Path) {
        let json = r#"{
            "version": "1.0",
            "truncation": null, "padding": null,
            "added_tokens": [],
            "normalizer": null,
            "pre_tokenizer": {"type": "Whitespace"},
            "post_processor": null, "decoder": null,
            "model": {
                "type": "BPE",
                "dropout": null, "unk_token": null,
                "continuing_subword_prefix": null,
                "end_of_word_suffix": null,
                "fuse_unk": false, "byte_fallback": false,
                "vocab": {"hello": 0, "world": 1, "foo": 2, "bar": 3},
                "merges": []
            }
        }"#;
        std::fs::write(dir.join("tokenizer.json"), json).unwrap();
    }

    /// Build a minimal Inner directly (bypasses async constructor and network).
    fn make_inner(block_size: usize) -> Inner {
        let hf = HfTokenizer::from_str(
            r#"{
            "version": "1.0",
            "truncation": null, "padding": null,
            "added_tokens": [],
            "normalizer": null,
            "pre_tokenizer": {"type": "Whitespace"},
            "post_processor": null, "decoder": null,
            "model": {
                "type": "BPE",
                "dropout": null, "unk_token": null,
                "continuing_subword_prefix": null,
                "end_of_word_suffix": null,
                "fuse_unk": false, "byte_fallback": false,
                "vocab": {"hello": 0, "world": 1, "foo": 2, "bar": 3},
                "merges": []
            }
        }"#,
        )
        .unwrap();

        Inner {
            tokenizer: HuggingFaceTokenizer::from_tokenizer(hf),
            computer: BlockHashComputer::new(block_size, "42"),
            instances: Vec::new(),
            next_id: 0,
        }
    }

    #[test]
    fn score_partial_prefix_match() {
        let inner = make_inner(1);

        let tokens = vec![0u32, 1u32, 2u32];
        let hashes = inner.computer.compute(None, &tokens, &ExtraKeys::None);
        assert_eq!(hashes.len(), 3);

        // Populate only first 2 blocks
        let blocks: Arc<DashMap<u64, BlockEntry>> = Arc::new(DashMap::new());
        for bh in &hashes[..2] {
            blocks.insert(
                bh.to_u64(),
                BlockEntry {
                    timestamp: 0.0,
                    block_size: 1,
                    parent_block_hash: None,
                    lora_id: None,
                    token_ids: vec![0],
                },
            );
        }

        let score = hashes
            .iter()
            .take_while(|bh| blocks.contains_key(&bh.to_u64()))
            .count();
        assert_eq!(score, 2);
    }

    #[test]
    fn scores_sorted_descending() {
        // Two fake entries, manually craft scores
        let mut scores = vec![
            InstanceScore {
                instance_id: 0,
                instance_ip: "10.0.0.1".into(),
                score: 3,
            },
            InstanceScore {
                instance_id: 1,
                instance_ip: "10.0.0.2".into(),
                score: 7,
            },
            InstanceScore {
                instance_id: 2,
                instance_ip: "10.0.0.3".into(),
                score: 1,
            },
        ];
        scores.sort_by(|a, b| b.score.cmp(&a.score));
        assert_eq!(scores[0].score, 7);
        assert_eq!(scores[1].score, 3);
        assert_eq!(scores[2].score, 1);
    }

    #[tokio::test]
    async fn new_from_local_dir() {
        let dir = std::env::temp_dir().join("magnet_ci_new");
        std::fs::create_dir_all(&dir).unwrap();
        write_minimal_tokenizer_json(&dir);
        let result = CacheIndex::new(dir.to_str().unwrap(), 16, "42").await;
        assert!(result.is_ok());
    }

    #[tokio::test]
    async fn only_tokenizer_from_local_dir() {
        let dir = std::env::temp_dir().join("magnet_ci_only_tok");
        std::fs::create_dir_all(&dir).unwrap();
        write_minimal_tokenizer_json(&dir);
        let result = CacheIndex::only_tokenizer(dir.to_str().unwrap()).await;
        assert!(result.is_ok());
    }

    #[tokio::test]
    async fn count_tokens_returns_nonzero() {
        let inner = make_inner_word_level(2);
        let index = CacheIndex(Arc::new(RwLock::new(inner)));
        let n = index
            .count_tokens(RequestKind::TextCompletion("hello world"))
            .await
            .unwrap();
        assert_eq!(n, 2);
    }

    #[tokio::test]
    async fn cache_scores_no_instances_errors() {
        let inner = make_inner(2);
        let index = CacheIndex(Arc::new(RwLock::new(inner)));
        let result = index
            .cache_scores(RequestKind::TextCompletion("hello"))
            .await;
        assert!(result.is_err());
    }

    #[tokio::test]
    async fn cache_scores_prompt_shorter_than_block_all_zero() {
        // block_size=100 >> 2-token prompt → hashes empty → all scores 0
        let mut inner = make_inner(100);
        let listener = KVCacheListener::new(
            0,
            "127.0.0.1".to_owned(),
            15555,
            15556,
            "test".to_owned(),
            None,
            None,
        );
        let blocks = listener.blocks();
        inner.instances.push(InstanceEntry {
            id: 0,
            ip: "127.0.0.1".to_owned(),
            listener,
            blocks,
        });
        let index = CacheIndex(Arc::new(RwLock::new(inner)));
        let (scores, _) = index
            .cache_scores(RequestKind::TextCompletion("hello world"))
            .await
            .unwrap();
        assert_eq!(scores.len(), 1);
        assert_eq!(scores[0].score, 0);
    }

    #[tokio::test]
    async fn cache_scores_scoring_path() {
        // WordLevel tokenizer: "hello world" → [1, 2]
        let mut inner = make_inner_word_level(1);
        let tokens = vec![1u32, 2u32];
        let hashes = inner.computer.compute(None, &tokens, &ExtraKeys::None);

        // Instance 0: all blocks cached.
        let listener0 = KVCacheListener::new(
            0,
            "127.0.0.1".to_owned(),
            0,
            0,
            "".to_owned(),
            None,
            None,
        );
        let blocks0 = listener0.blocks();
        for bh in &hashes {
            blocks0.insert(
                bh.to_u64(),
                BlockEntry {
                    timestamp: 0.0,
                    block_size: 1,
                    parent_block_hash: None,
                    lora_id: None,
                    token_ids: vec![0],
                },
            );
        }
        inner.instances.push(InstanceEntry {
            id: 0,
            ip: "10.0.0.1".to_owned(),
            listener: listener0,
            blocks: blocks0,
        });

        // Instance 1: no blocks.
        let listener1 = KVCacheListener::new(
            1,
            "127.0.0.1".to_owned(),
            0,
            0,
            "".to_owned(),
            None,
            None,
        );
        let blocks1 = listener1.blocks();
        inner.instances.push(InstanceEntry {
            id: 1,
            ip: "10.0.0.2".to_owned(),
            listener: listener1,
            blocks: blocks1,
        });

        let index = CacheIndex(Arc::new(RwLock::new(inner)));
        let (scores, total) = index
            .cache_scores(RequestKind::TextCompletion("hello world"))
            .await
            .unwrap();

        assert_eq!(total, 2);
        assert_eq!(scores[0].instance_id, 0);
        assert_eq!(scores[0].score, 2);
        assert_eq!(scores[1].score, 0);
    }

    #[tokio::test]
    async fn add_and_remove_instance() {
        let inner = make_inner(16);
        let index = CacheIndex(Arc::new(RwLock::new(inner)));
        let id0 = index
            .add_instance("127.0.0.1", 25555, 25556, "test", None, None)
            .await;
        let id1 = index
            .add_instance("127.0.0.1", 25557, 25558, "test2", None, None)
            .await;
        assert_eq!(id0, 0);
        assert_eq!(id1, 1);
        index.remove_instance(id0).await;
        index.remove_instance(999).await; // no-op: non-existent id
        index.remove_instance(id1).await;
    }
}
