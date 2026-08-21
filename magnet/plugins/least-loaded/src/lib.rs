wit_bindgen::generate!({
    world: "affinity-plugin",
    path: "../../src/wit/affinity-strategy.wit",
});

use exports::magnet::affinity::affinity::{Guest, InstanceLoad, InstanceScore};

struct LeastLoaded;

impl Guest for LeastLoaded {
    fn init() {}

    fn score_instances(
        _headers: Vec<(String, String)>,
        _body: Vec<u8>,
        instance_loads: Vec<InstanceLoad>,
    ) -> Vec<InstanceScore> {
        instance_loads
            .iter()
            .map(|l| InstanceScore {
                instance_id: l.instance_id,
                score: 1.0 / (l.active_cost as f64 + 1.0),
                cost: 1,
            })
            .collect()
    }

    fn on_backend_event(_instance_id: u32, _payload: Vec<u8>) {}
}

export!(LeastLoaded);
