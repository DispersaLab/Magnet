//! KV cache event types for vLLM's event stream.
//!
//! Event format examples:
//!   BlockStored    -> ["BlockStored", [h1,h2], parent|null, [t1,..], block_size, lora|null, medium|null]
//!   BlockRemoved   -> ["BlockRemoved", [h1,h2], medium|null]
//!   AllBlocksCleared -> ["AllBlocksCleared"]
//!   KVEventBatch   -> [ts_f64, [event, event, ...]]

use serde::{
    Deserialize, Deserializer,
    de::{self, SeqAccess, Visitor},
};
use std::fmt;

#[derive(Debug, Clone, PartialEq)]
pub struct BlockStored {
    pub block_hashes: Vec<u64>,
    pub parent_block_hash: Option<u64>,
    pub token_ids: Vec<u32>,
    pub block_size: u32,
    pub lora_id: Option<u32>,
    pub medium: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct BlockRemoved {
    pub block_hashes: Vec<u64>,
    pub medium: Option<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct AllBlocksCleared {}

#[derive(Debug, Clone, PartialEq)]
pub enum KVCacheEvent {
    BlockStored(BlockStored),
    BlockRemoved(BlockRemoved),
    AllBlocksCleared(AllBlocksCleared),
}

#[derive(Debug)]
pub struct KVEventBatch {
    // Unix timestamp in seconds with fractional part for milliseconds, e.g., 1697059200.123
    pub timestamp: f64,
    pub events: Vec<KVCacheEvent>,
}

/// Custom deserialization for KVCacheEvent to handle the specific event format.
impl<'de> Deserialize<'de> for KVCacheEvent {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_seq(KVCacheEventVisitor)
    }
}

struct KVCacheEventVisitor;

impl<'de> Visitor<'de> for KVCacheEventVisitor {
    type Value = KVCacheEvent;

    fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        formatter.write_str("a msgpack array with a leading string tag")
    }

    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
        // The first element should be the event type as a string
        let tag: String = seq
            .next_element()?
            .ok_or_else(|| de::Error::invalid_length(0, &"at least one element expected"))?;

        match tag.as_str() {
            "BlockStored" => {
                let block_hashes: Vec<u64> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("block_hashes"))?;
                let parent_block_hash: Option<u64> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("parent_block_hash"))?;
                let token_ids: Vec<u32> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("token_ids"))?;
                let block_size: u32 = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("block_size"))?;
                let lora_id: Option<u32> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("lora_id"))?;
                let medium: Option<String> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("medium"))?;

                Ok(KVCacheEvent::BlockStored(BlockStored {
                    block_hashes,
                    parent_block_hash,
                    token_ids,
                    block_size,
                    lora_id,
                    medium,
                }))
            }

            "BlockRemoved" => {
                let block_hashes: Vec<u64> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("block_hashes"))?;
                let medium: Option<String> = seq
                    .next_element()?
                    .ok_or_else(|| de::Error::missing_field("medium"))?;

                Ok(KVCacheEvent::BlockRemoved(BlockRemoved {
                    block_hashes,
                    medium,
                }))
            }

            "AllBlocksCleared" => Ok(KVCacheEvent::AllBlocksCleared(AllBlocksCleared {})),

            _ => Err(de::Error::unknown_variant(
                tag.as_str(),
                &["BlockStored", "BlockRemoved", "AllBlocksCleared"],
            )),
        }
    }
}

impl<'de> Deserialize<'de> for KVEventBatch {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_seq(KVEventBatchVisitor)
    }
}

struct KVEventBatchVisitor;

impl<'de> Visitor<'de> for KVEventBatchVisitor {
    type Value = KVEventBatch;

    fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
        formatter.write_str("a msgpack array [ts: f64, events: array]")
    }

    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
        let timestamp: f64 = seq
            .next_element()?
            .ok_or_else(|| de::Error::missing_field("ts"))?;
        let events: Vec<KVCacheEvent> = seq
            .next_element()?
            .ok_or_else(|| de::Error::missing_field("events"))?;

        // Drain any extra fields added by newer vLLM versions.
        while seq.next_element::<serde::de::IgnoredAny>()?.is_some() {}

        Ok(KVEventBatch { timestamp, events })
    }
}

/*
    Tests
*/
#[cfg(test)]
mod tests {
    use super::*;

    /// Hand-encode a minimal KVEventBatch in msgpack (array_like) and check
    /// round-trip decoding.
    ///
    /// Layout encoded here:
    ///   fixarray(2)
    ///     float64(1234567890.5)          <- ts
    ///     fixarray(2)                    <- events
    ///       fixarray(7)                  <- BlockStored
    ///         "BlockStored"
    ///         fixarray(1) [42u64]        <- block_hashes
    ///         nil                        <- parent_block_hash
    ///         fixarray(2) [1u32, 2u32]   <- token_ids
    ///         16u32                      <- block_size
    ///         nil                        <- lora_id
    ///         nil                        <- medium
    ///       fixarray(3)                  <- BlockRemoved
    ///         "BlockRemoved"
    ///         fixarray(1) [42u64]        <- block_hashes
    ///         nil                        <- medium
    #[test]
    fn decode_batch() {
        use rmpv::Value;

        let batch_value = Value::Array(vec![
            Value::F64(1_234_567_890.5),
            Value::Array(vec![
                // BlockStored
                Value::Array(vec![
                    Value::String("BlockStored".into()),
                    Value::Array(vec![Value::Integer(42u64.into())]),
                    Value::Nil,
                    Value::Array(vec![
                        Value::Integer(1u32.into()),
                        Value::Integer(2u32.into()),
                    ]),
                    Value::Integer(16u32.into()),
                    Value::Nil,
                    Value::Nil,
                ]),
                // BlockRemoved
                Value::Array(vec![
                    Value::String("BlockRemoved".into()),
                    Value::Array(vec![Value::Integer(42u64.into())]),
                    Value::Nil,
                ]),
            ]),
        ]);

        let mut buf = Vec::new();
        rmpv::encode::write_value(&mut buf, &batch_value).unwrap();

        let batch: KVEventBatch = rmp_serde::from_slice(&buf).unwrap();

        assert_eq!(batch.timestamp, 1_234_567_890.5);
        assert_eq!(batch.events.len(), 2);

        match &batch.events[0] {
            KVCacheEvent::BlockStored(e) => {
                assert_eq!(e.block_hashes, vec![42]);
                assert_eq!(e.parent_block_hash, None);
                assert_eq!(e.token_ids, vec![1, 2]);
                assert_eq!(e.block_size, 16);
            }
            other => panic!("expected BlockStored, got {other:?}"),
        }

        match &batch.events[1] {
            KVCacheEvent::BlockRemoved(e) => {
                assert_eq!(e.block_hashes, vec![42]);
                assert_eq!(e.medium, None);
            }
            other => panic!("expected BlockRemoved, got {other:?}"),
        }
    }

    #[test]
    fn decode_all_blocks_cleared() {
        use rmpv::Value;

        let event_value = Value::Array(vec![Value::String("AllBlocksCleared".into())]);
        let mut buf = Vec::new();
        rmpv::encode::write_value(&mut buf, &event_value).unwrap();

        let event: KVCacheEvent = rmp_serde::from_slice(&buf).unwrap();
        assert_eq!(event, KVCacheEvent::AllBlocksCleared(AllBlocksCleared {}));
    }
}
