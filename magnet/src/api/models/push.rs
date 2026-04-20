use serde::Serialize;

#[derive(Serialize)]
pub struct PushBatch {
    pub instance_id: usize,
    pub requests: Vec<PushRequest>,
}

#[derive(Serialize)]
pub struct PushRequest {
    pub request_id: String,
    pub payload: serde_json::Value,
    pub kv_score: usize,
    pub total_input_tokens: usize,
}
