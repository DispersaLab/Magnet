wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../../../../magnet/src/wit/affinity-strategy.wit",
});

use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};
use magnet::affinity::host_state;

// If every instance that has the post cached is above this cost, fall through
// to least-loaded so we don't pile traffic on an overloaded instance.
const LOAD_THRESHOLD: u64 = 500;

// Affinity bonus: the cached backend's score is multiplied by this factor
// relative to an equally-loaded non-cached backend.  Load balancing wins
// naturally when the cached backend's active_cost grows proportionally.
const AFFINITY_BONUS: f64 = 100.0;

struct PostStorageAffinity;

impl Guest for PostStorageAffinity {
    fn init() {}

    fn score_instances(
        _headers: Vec<(String, String)>,
        body: Vec<u8>,
        instance_loads: Vec<InstanceLoad>,
    ) -> Vec<InstanceScore> {
        let s = match core::str::from_utf8(&body) {
            Ok(v) => v,
            Err(_) => return least_loaded(&instance_loads),
        };

        // get_media: route by media_id with "m:" prefix
        if let Some(mid) = json_num_field(s, "media_id").or_else(|| json_str_field(s, "media_id")) {
            let key = format!("m:{}", mid).into_bytes();
            return score_by_key(&key, &instance_loads);
        }

        // get_post / timeline: route by post_id with "p:" prefix
        if let Some(pid) = extract_post_id(&body) {
            let key = format!("p:{}", pid).into_bytes();
            return score_by_key(&key, &instance_loads);
        }

        least_loaded(&instance_loads)
    }

    fn on_backend_event(instance_id: u32, payload: Vec<u8>) {
        let s = match core::str::from_utf8(&payload) {
            Ok(v) => v,
            Err(_) => return,
        };

        let key = match json_str_field(s, "key") {
            Some(k) => k,
            None => return,
        };

        if contains(s, "\"load_post\"") {
            let k = format!("p:{}", key);
            host_state::store(instance_id, k.as_bytes(), b"1");
        } else if contains(s, "\"evict_post\"") {
            let k = format!("p:{}", key);
            host_state::delete(instance_id, k.as_bytes());
        } else if contains(s, "\"load_media\"") {
            let k = format!("m:{}", key);
            host_state::store(instance_id, k.as_bytes(), b"1");
        } else if contains(s, "\"evict_media\"") {
            let k = format!("m:{}", key);
            host_state::delete(instance_id, k.as_bytes());
        }
    }
}

fn score_by_key(key: &[u8], instance_loads: &[InstanceLoad]) -> Vec<InstanceScore> {
    let best_cached = instance_loads
        .iter()
        .filter(|l| {
            l.active_cost < LOAD_THRESHOLD && host_state::query(l.instance_id, key).is_some()
        })
        .min_by_key(|l| l.active_cost);

    match best_cached {
        Some(target) => {
            let target_id = target.instance_id;
            instance_loads
                .iter()
                .map(|l| InstanceScore {
                    instance_id: l.instance_id,
                    score: if l.instance_id == target_id {
                        AFFINITY_BONUS / (l.active_cost as f64 + 1.0)
                    } else {
                        1.0 / (l.active_cost as f64 + 1.0)
                    },
                    cost: 1,
                })
                .collect()
        }
        None => least_loaded(instance_loads),
    }
}

fn least_loaded(loads: &[InstanceLoad]) -> Vec<InstanceScore> {
    loads
        .iter()
        .map(|l| InstanceScore {
            instance_id: l.instance_id,
            score: 1.0 / (l.active_cost as f64 + 1.0),
            cost: 1,
        })
        .collect()
}

// --- Minimal JSON helpers (no serde to keep the WASM binary small) ---

fn extract_post_id(body: &[u8]) -> Option<String> {
    let s = core::str::from_utf8(body).ok()?;
    // {"post_ids":[<num>, ...]}
    if let Some(v) = json_first_num_in_array(s, "post_ids") {
        return Some(v);
    }
    // {"post_id": <num>}  or  {"post_id": "<str>"}
    json_num_field(s, "post_id").or_else(|| json_str_field(s, "post_id"))
}

fn contains(s: &str, needle: &str) -> bool {
    s.find(needle).is_some()
}

// Returns the string value of `"field":"<value>"`.
fn json_str_field(s: &str, field: &str) -> Option<String> {
    let needle = quoted(field);
    let after_key = &s[s.find(needle.as_str())? + needle.len()..];
    let after_colon = after_key.trim_start_matches([' ', '\t', ':']);
    let inner = after_colon.trim_start_matches('"');
    let end = inner.find('"')?;
    Some(inner[..end].to_string())
}

// Returns the numeric value of `"field": <num>`.
fn json_num_field(s: &str, field: &str) -> Option<String> {
    let needle = quoted(field);
    let after_key = &s[s.find(needle.as_str())? + needle.len()..];
    let after_colon = after_key.trim_start_matches([' ', '\t', ':']);
    let end = after_colon.find(|c: char| !c.is_ascii_digit() && c != '-')?;
    let num = &after_colon[..end];
    if num.is_empty() {
        None
    } else {
        Some(num.to_string())
    }
}

// Returns the first number inside `"field": [<num>, ...]`.
fn json_first_num_in_array(s: &str, field: &str) -> Option<String> {
    let needle = quoted(field);
    let after_key = &s[s.find(needle.as_str())? + needle.len()..];
    let after_colon = after_key.trim_start_matches([' ', '\t', ':']);
    let inside = after_colon
        .trim_start_matches('[')
        .trim_start_matches([' ', '\t']);
    let end = inside.find(|c: char| !c.is_ascii_digit() && c != '-')?;
    let num = &inside[..end];
    if num.is_empty() {
        None
    } else {
        Some(num.to_string())
    }
}

fn quoted(field: &str) -> String {
    let mut s = String::with_capacity(field.len() + 2);
    s.push('"');
    s.push_str(field);
    s.push('"');
    s
}

export!(PostStorageAffinity);
