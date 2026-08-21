wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../src/wit/affinity-strategy.wit",
});

use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};
use magnet::affinity::host_state;

struct RoundRobin;

impl Guest for RoundRobin {
    fn init() {}

    fn score_instances(
        _headers: Vec<(String, String)>,
        _body: Vec<u8>,
        instance_loads: Vec<InstanceLoad>,
    ) -> Vec<InstanceScore> {
        let n = instance_loads.len();
        if n == 0 {
            return vec![];
        }

        // Read global counter from shared KV. u32::MAX is used as namespace so the
        // counter never collides with a real backend instance_id (which start at 0).
        // Using KV instead of a static AtomicU32 so the counter is shared across
        // all WASM pool slots when wasm_pool_size > 1.
        const KEY: &[u8] = b"__rr";
        let current = host_state::query(u32::MAX, KEY)
            .and_then(|v| <[u8; 8]>::try_from(v).ok())
            .map(u64::from_le_bytes)
            .unwrap_or(0);
        let idx = (current % n as u64) as usize;
        host_state::store(u32::MAX, KEY, &(current + 1).to_le_bytes());

        let selected_id = instance_loads[idx].instance_id;
        instance_loads
            .iter()
            .map(|l| InstanceScore {
                instance_id: l.instance_id,
                score: if l.instance_id == selected_id {
                    1.0
                } else {
                    0.0
                },
                cost: 1,
            })
            .collect()
    }

    fn on_backend_event(_instance_id: u32, _payload: Vec<u8>) {}
}

export!(RoundRobin);
