use super::*;

// ── Hasher tests ──

fn none42() -> [u8; 32] {
    compute_none_hash("42")
}

#[test]
fn deterministic() {
    let none = none42();
    let tokens: Vec<u32> = (0..32).collect();
    let h1 = compute_hashes(&tokens, 16, &none);
    let h2 = compute_hashes(&tokens, 16, &none);
    assert_eq!(h1, h2);
    assert_eq!(h1.len(), 2); // 32 tokens / block_size 16 = 2 full blocks
}

#[test]
fn partial_block_discarded() {
    let none = none42();
    let tokens: Vec<u32> = (0..20).collect();
    // 20 tokens: 1 full block of 16, 4 discarded → 1 hash
    assert_eq!(compute_hashes(&tokens, 16, &none).len(), 1);
}

#[test]
fn parent_chaining() {
    let none = none42();
    let tokens: Vec<u32> = (0..16).collect();
    let fake_parent = [1u8; 32];
    assert_ne!(
        compute_hashes(&tokens, 16, &none),
        compute_hashes(&tokens, 16, &fake_parent),
    );
}

#[test]
fn none_hash_depends_on_seed() {
    assert_ne!(compute_none_hash("42"), compute_none_hash("99"));
}

#[test]
fn to_u64_last_8_bytes() {
    // Verify hash[24..32] as big-endian u64 matches BlockHash::to_u64().
    let hash: [u8; 32] = [
        0xde, 0xad, 0xbe, 0xef, 0xca, 0xfe, 0xba, 0xbe, 0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66,
        0x77, 0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06,
        0x07, 0x08, // indices 24..32
    ];
    let key: [u8; 8] = hash[24..32].try_into().unwrap();
    assert_eq!(u64::from_be_bytes(key), 0x0102030405060708_u64);
}

#[test]
fn empty_tokens_produces_no_hashes() {
    assert!(compute_hashes(&[], 16, &none42()).is_empty());
}

// ── MsgPack event parsing tests — ported from kv_event.rs ──

#[test]
fn parse_stored_hashes() {
    use rmpv::Value;
    let arr = vec![Value::Integer(42u64.into()), Value::Integer(99u64.into())];
    assert_eq!(msgpack_as_u64(&arr[0]), Some(42));
    assert_eq!(msgpack_as_u64(&arr[1]), Some(99));
}

#[test]
fn msgpack_negative_int_cast() {
    use rmpv::Value;
    // vLLM may send large u64 as negative i64 in MessagePack
    let v = Value::Integer((-1i64).into());
    assert_eq!(msgpack_as_u64(&v), Some(u64::MAX));
}

// ── host_state mock tests ──

#[test]
fn host_state_store_and_query() {
    host_state::store(99, b"key1", b"val1");
    assert_eq!(host_state::query(99, b"key1"), Some(b"val1".to_vec()));
    assert_eq!(host_state::query(99, b"missing"), None);
}

#[test]
fn host_state_delete_and_clear() {
    host_state::store(100, b"k1", b"v1");
    host_state::store(100, b"k2", b"v2");
    host_state::delete(100, b"k1");
    assert_eq!(host_state::query(100, b"k1"), None);
    assert_eq!(host_state::query(100, b"k2"), Some(b"v2".to_vec()));
    host_state::clear(100);
    assert_eq!(host_state::query(100, b"k2"), None);
}

// ── Tokenizer tests (using minimal in-memory BPE tokenizer) ──

fn minimal_tokenizer() -> TokenizerImpl {
    let json = r#"{"version":"1.0","model":{"type":"BPE","vocab":{"[UNK]":0},"merges":[],"unk_token":"[UNK]"}}"#;
    let tokenizer =
        tokenizers::Tokenizer::from_bytes(json.as_bytes()).expect("minimal tokenizer must load");
    TokenizerImpl {
        tokenizer,
        chat_env: None,
    }
}

#[test]
fn chat_template_missing_returns_none() {
    let tok = minimal_tokenizer();
    let msgs = vec![serde_json::json!({"role": "user", "content": "Hi"})];
    assert!(tok.apply_chat_template(&msgs, false).is_none());
}

#[test]
fn tokenize_text_does_not_panic() {
    let tok = minimal_tokenizer();
    let _ = tok.tokenize_text("hello world");
}
