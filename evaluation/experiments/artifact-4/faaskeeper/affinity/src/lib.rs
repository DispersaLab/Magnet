wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../../../../magnet/src/wit/affinity-strategy.wit",
});

use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};
use magnet::affinity::host_state;

/// Distinct from round-robin's u32::MAX namespace.
const SESSION_NS: u32 = u32::MAX - 1;
/// Round-robin cursor used to break ties between equally loaded candidates.
const CURSOR_NS: u32 = u32::MAX - 2;
const CURSOR_KEY: &[u8] = b"cursor";

struct SessionFifoAffinity;

impl Guest for SessionFifoAffinity {
    fn init() {}

    fn score_instances(
        _headers: Vec<(String, String)>,
        body: Vec<u8>,
        instance_loads: Vec<InstanceLoad>,
    ) -> Vec<InstanceScore> {
        // 1. No candidates → empty result.
        if instance_loads.is_empty() {
            return vec![];
        }

        // 2. Extract session_id from DynamoDB-typed JSON body.
        let session_id = match extract_session_id(&body) {
            Some(id) => id,
            None => return least_loaded(&instance_loads),
        };

        let key = session_id.as_bytes();

        // 3. Check for an existing assignment in host KV.
        if let Some(assigned_bytes) = host_state::query(SESSION_NS, key) {
            if assigned_bytes.len() == 4 {
                let assigned = u32::from_le_bytes(
                    assigned_bytes.try_into().unwrap(),
                );
                if instance_loads.iter().any(|l| l.instance_id == assigned) {
                    return score_with_winner(assigned, &instance_loads);
                } else {
                    // Stale assignment — backend no longer a candidate.
                    host_state::delete(SESSION_NS, key);
                }
            }
        }

        // 4. Pick the least-loaded candidate, breaking ties round-robin. With a single
        // backend there is nothing to balance, so the cursor is never touched and this
        // path stays exactly what it was before the cursor existed.
        let cursor = if instance_loads.len() == 1 { 0 } else { read_cursor() };
        let winner_id = pick_candidate(&instance_loads, cursor);
        let claim = winner_id.to_le_bytes();

        // 5. Atomically claim the session with test-and-set.
        match host_state::test_and_set(SESSION_NS, key, &claim) {
            None => {
                // We won the race — our claim was written, so this session consumed the slot.
                if instance_loads.len() > 1 {
                    store_cursor(cursor.wrapping_add(1));
                }
                score_with_winner(winner_id, &instance_loads)
            }
            Some(existing) => {
                if existing.len() == 4 {
                    let actual = u32::from_le_bytes(
                        existing.try_into().unwrap(),
                    );
                    if instance_loads.iter().any(|l| l.instance_id == actual) {
                        // Another caller already claimed for `actual`; honor it.
                        score_with_winner(actual, &instance_loads)
                    } else {
                        // The stored value is stale (backend gone); overwrite.
                        host_state::store(
                            SESSION_NS,
                            key,
                            &winner_id.to_le_bytes(),
                        );
                        score_with_winner(winner_id, &instance_loads)
                    }
                } else {
                    // Malformed stored value — just use our winner.
                    score_with_winner(winner_id, &instance_loads)
                }
            }
        }
    }

    fn on_backend_event(_instance_id: u32, _payload: Vec<u8>) {}
}

fn read_cursor() -> u32 {
    match host_state::query(CURSOR_NS, CURSOR_KEY) {
        Some(bytes) if bytes.len() == 4 => u32::from_le_bytes(bytes.try_into().unwrap()),
        _ => 0,
    }
}

fn store_cursor(cursor: u32) {
    host_state::store(CURSOR_NS, CURSOR_KEY, &cursor.to_le_bytes());
}

/// Least-loaded candidate. Ties go round-robin: sessions are assigned one at a time during
/// setup, so every instance reads a cost of zero and `min_by_key` alone would pin them all
/// to the first backend.
fn pick_candidate(loads: &[InstanceLoad], cursor: u32) -> u32 {
    let min_cost = loads.iter().map(|l| l.active_cost).min().unwrap();
    let tied: Vec<u32> = loads
        .iter()
        .filter(|l| l.active_cost == min_cost)
        .map(|l| l.instance_id)
        .collect();
    tied[(cursor as usize) % tied.len()]
}

/// Build scores: winner gets 1.0, all others get 0.0, cost = 1.
fn score_with_winner(winner_id: u32, loads: &[InstanceLoad]) -> Vec<InstanceScore> {
    loads
        .iter()
        .map(|l| InstanceScore {
            instance_id: l.instance_id,
            score: if l.instance_id == winner_id { 1.0 } else { 0.0 },
            cost: 1,
        })
        .collect()
}

/// Fallback when no session_id is present: pick least-loaded candidate.
fn least_loaded(loads: &[InstanceLoad]) -> Vec<InstanceScore> {
    let winner_id = loads
        .iter()
        .min_by_key(|l| l.active_cost)
        .unwrap()
        .instance_id;
    score_with_winner(winner_id, loads)
}

/// Hand-rolled scan for DynamoDB-typed `"session_id":{"S":"<value>"}`.
/// No serde, no external deps.
fn extract_session_id(body: &[u8]) -> Option<String> {
    let marker = b"\"session_id\"";
    let start = body.windows(marker.len()).position(|w| w == marker)?;
    let mut pos = start + marker.len();

    // skip whitespace
    while pos < body.len() && body[pos].is_ascii_whitespace() {
        pos += 1;
    }
    // expect ':'
    if pos >= body.len() || body[pos] != b':' {
        return None;
    }
    pos += 1;
    // skip whitespace
    while pos < body.len() && body[pos].is_ascii_whitespace() {
        pos += 1;
    }
    // expect '{'
    if pos >= body.len() || body[pos] != b'{' {
        return None;
    }
    pos += 1;
    // skip whitespace
    while pos < body.len() && body[pos].is_ascii_whitespace() {
        pos += 1;
    }
    // expect '"S"'
    if pos + 3 > body.len() || &body[pos..pos + 3] != b"\"S\"" {
        return None;
    }
    pos += 3;
    // skip whitespace
    while pos < body.len() && body[pos].is_ascii_whitespace() {
        pos += 1;
    }
    // expect ':'
    if pos >= body.len() || body[pos] != b':' {
        return None;
    }
    pos += 1;
    // skip whitespace
    while pos < body.len() && body[pos].is_ascii_whitespace() {
        pos += 1;
    }
    // expect opening '"'
    if pos >= body.len() || body[pos] != b'"' {
        return None;
    }
    pos += 1;
    // read until closing '"'
    let value_start = pos;
    while pos < body.len() && body[pos] != b'"' {
        pos += 1;
    }
    if pos >= body.len() {
        return None;
    }

    String::from_utf8(body[value_start..pos].to_vec()).ok()
}

export!(SessionFifoAffinity);
