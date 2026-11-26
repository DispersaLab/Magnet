# vLLM Router 0.1.17

Separate KV-aware baseline for vLLM 0.12.0.

> **Note:**  The [compatibility patch](../patches/vllm-0.12-events.patch) adapts `src/kv_index/decode.rs` to deserialize vLLM 0.12.0's positional MessagePack KV events.