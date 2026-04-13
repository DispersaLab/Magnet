//! KV block hash computation matching vLLM v0.11+ `sha256_cbor` algorithm.
//!
//! # Requirements
//!
//! - vLLM **must** be started with a fixed `PYTHONHASHSEED` (e.g. `PYTHONHASHSEED=42`).
//!   Without it vLLM uses `os.urandom(32)` for `NONE_HASH`, making hashes
//!   non-reproducible across restarts.
//! - Set `VLLM_KV_EVENTS_USE_INT_BLOCK_HASHES=1` to receive `u64` hashes in
//!   ZMQ events instead of raw bytes.  Our listener already stores `u64` block
//!   hashes, so this env var must be set on the vLLM side.

use ciborium::Value as CborValue;
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct BlockHash(pub [u8; 32]);

impl BlockHash {
    pub fn to_u64(self) -> u64 {
        u64::from_be_bytes(self.0[24..32].try_into().unwrap())
    }

    pub fn none_hash(seed: &str) -> Self {
        let mut buf = Vec::new();
        ciborium::into_writer(&CborValue::Text(seed.to_string()), &mut buf).unwrap();
        sha256_cbor_raw(&buf)
    }
}

impl From<BlockHash> for u64 {
    fn from(b: BlockHash) -> u64 {
        b.to_u64()
    }
}

#[derive(Debug, Clone)]
pub enum ExtraKeys {
    None,
    Keys(Vec<ExtraKey>),
}

#[derive(Debug, Clone)]
pub enum ExtraKey {
    Text(String),
    Bytes(Vec<u8>),
    Int(u64),
}

impl From<&ExtraKey> for CborValue {
    fn from(k: &ExtraKey) -> Self {
        match k {
            ExtraKey::Text(s) => CborValue::Text(s.clone()),
            ExtraKey::Bytes(b) => CborValue::Bytes(b.clone()),
            ExtraKey::Int(n) => CborValue::Integer((*n).into()),
        }
    }
}

impl From<&ExtraKeys> for CborValue {
    fn from(e: &ExtraKeys) -> Self {
        match e {
            ExtraKeys::None => CborValue::Null,
            ExtraKeys::Keys(keys) => CborValue::Array(keys.iter().map(CborValue::from).collect()),
        }
    }
}

#[derive(Debug, Clone)]
pub struct BlockHashComputer {
    pub block_size: usize,
    none_hash: BlockHash,
}

impl BlockHashComputer {
    pub fn new(block_size: usize, pythonhashseed: &str) -> Self {
        assert!(block_size > 0);
        Self {
            block_size,
            none_hash: BlockHash::none_hash(pythonhashseed),
        }
    }

    pub fn compute(
        &self,
        parent: Option<BlockHash>,
        tokens: &[u32],
        extra: &ExtraKeys,
    ) -> Vec<BlockHash> {
        let mut current_parent = parent.unwrap_or(self.none_hash);

        tokens
            .chunks(self.block_size)
            .filter(|c| c.len() == self.block_size)
            .map(|chunk| {
                let h = self.hash_block(current_parent, chunk, extra);
                current_parent = h;
                h
            })
            .collect()
    }

    pub fn hash_block(&self, parent: BlockHash, tokens: &[u32], extra: &ExtraKeys) -> BlockHash {
        let payload = CborValue::Array(vec![
            CborValue::Bytes(parent.0.to_vec()),
            CborValue::Array(
                tokens
                    .iter()
                    .map(|&t| CborValue::Integer(t.into()))
                    .collect(),
            ),
            CborValue::from(extra),
        ]);

        let mut buf = Vec::new();
        ciborium::into_writer(&payload, &mut buf).unwrap();

        sha256_cbor_raw(&buf)
    }
}

#[inline]
fn sha256_cbor_raw(data: &[u8]) -> BlockHash {
    let digest = Sha256::digest(data);
    BlockHash(digest.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn computer() -> BlockHashComputer {
        BlockHashComputer::new(16, "42")
    }

    #[test]
    fn deterministic() {
        let c = computer();
        let tokens: Vec<u32> = (0..32).collect();
        let h1 = c.compute(None, &tokens, &ExtraKeys::None);
        let h2 = c.compute(None, &tokens, &ExtraKeys::None);
        assert_eq!(h1, h2);
        assert_eq!(h1.len(), 2);
    }

    #[test]
    fn partial_block_discarded() {
        let c = computer();
        let tokens: Vec<u32> = (0..20).collect();
        assert_eq!(c.compute(None, &tokens, &ExtraKeys::None).len(), 1);
    }

    #[test]
    fn parent_chaining() {
        let c = computer();
        let tokens: Vec<u32> = (0..16).collect();
        let fake_parent = BlockHash([1u8; 32]);
        assert_ne!(
            c.compute(None, &tokens, &ExtraKeys::None),
            c.compute(Some(fake_parent), &tokens, &ExtraKeys::None),
        );
    }

    #[test]
    fn extra_differentiates() {
        let c = computer();
        let tokens: Vec<u32> = (0..16).collect();
        let h_base = c.compute(None, &tokens, &ExtraKeys::None);
        let h_lora = c.compute(
            None,
            &tokens,
            &ExtraKeys::Keys(vec![ExtraKey::Text("my-lora".into())]),
        );
        assert_ne!(h_base, h_lora);
    }

    #[test]
    fn none_hash_depends_on_seed() {
        let h1 = BlockHash::none_hash("42");
        let h2 = BlockHash::none_hash("99");
        assert_ne!(h1, h2);
    }

    #[test]
    fn to_u64_matches_vllm_formula() {
        let bh = BlockHash([
            0xde, 0xad, 0xbe, 0xef, 0xca, 0xfe, 0xba, 0xbe, 0x00, 0x11, 0x22, 0x33, 0x44, 0x55,
            0x66, 0x77, 0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff, 0x01, 0x02, 0x03, 0x04,
            0x05, 0x06, 0x07, 0x08,
        ]);
        assert_eq!(bh.to_u64(), 0x0102030405060708_u64);
    }
}
