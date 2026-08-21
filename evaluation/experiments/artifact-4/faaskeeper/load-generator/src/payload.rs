//! Request bodies for the two arms: a `write_event` in DynamoDB-typed form (str -> S, int -> N,
//! bytes -> B), and a serialized `DistributorEvent` with its `magnet_counter`. Both carry the
//! top-level `id` Magnet routes on.

use rand::RngCore;
use serde_json::{Value, json};

use base64::Engine;
use base64::engine::general_purpose::STANDARD as B64;

/// DistributorEventType::SET_DATA, from functions/aws/control/distributor_events.py.
const EVENT_TYPE_SET_DATA: u8 = 1;

pub fn random_data(size: usize) -> Vec<u8> {
    let mut buf = vec![0u8; size];
    rand::rng().fill_bytes(&mut buf);
    buf
}

pub fn encode(data: &[u8]) -> String {
    B64.encode(data)
}

pub fn write_event(
    request_id: &str,
    session_id: &str,
    path: &str,
    data_b64: &str,
    create: bool,
) -> Value {
    let mut event = json!({
        "id": request_id,
        "op": {"S": if create { "create_node" } else { "set_data" }},
        "path": {"S": path},
        "session_id": {"S": session_id},
        "version": {"N": "-1"},
        "data": {"B": data_b64},
    });
    if create {
        event["flags"] = json!({"N": "0"});
    }
    event
}

pub fn distributor_event(
    request_id: &str,
    session_id: &str,
    path: &str,
    data_b64: &str,
    counter_seq: u64,
    lock_timestamp: i64,
) -> Value {
    json!({
        "id": request_id,
        "type": {"N": EVENT_TYPE_SET_DATA.to_string()},
        "session_id": {"S": session_id},
        "event_id": {"S": request_id},
        "lock_timestamp": {"N": lock_timestamp.to_string()},
        "path": {"S": path},
        "data": {"B": data_b64},
        "counter": {"L": [{"N": counter_seq.to_string()}]},
        "magnet_counter": counter_seq,
    })
}
