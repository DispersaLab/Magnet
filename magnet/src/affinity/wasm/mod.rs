mod guest_profile;
mod memory_profile;
mod timing;

use std::collections::HashMap;
use std::sync::Arc;
use std::time::Duration;

use anyhow::Result;
use async_trait::async_trait;
use dashmap::mapref::entry::Entry;
use dashmap::DashMap;
use log::{debug, error, info};
#[cfg(feature = "wasm-profiling")]
use std::path::PathBuf;
use tokio::sync::{Mutex, MutexGuard, Semaphore, SemaphorePermit};
#[cfg(feature = "wasm-profiling")]
use wasmtime::GuestProfiler;
use wasmtime::component::{Component, HasSelf, Linker};
use wasmtime::{Engine, Store};
use wasmtime_wasi::{
    DirPerms, FilePerms, ResourceTable, WasiCtx, WasiCtxBuilder, WasiCtxView, WasiView,
};

use crate::affinity::{AffinityStrategy, InstanceScore, PluginTiming};
#[cfg(feature = "memory-profiling")]
use memory_profile::HostDataStats;
use timing::PluginStats;

// Generate host-side bindings from the WIT definition.
// Path is relative to the crate root (Cargo.toml directory).
mod bindings {
    wasmtime::component::bindgen!({
        world: "affinity-plugin",
        path: "src/wit/affinity-strategy.wit",
        exports: { default: async },
    });
}

use bindings::AffinityPlugin;
use bindings::exports::magnet::affinity::affinity as plugin_iface;
use bindings::magnet::affinity::host_state::Host as HostStateTrait;

type Kv = Arc<DashMap<u32, DashMap<Vec<u8>, Vec<u8>>>>;

/// Starts memory profiling for the whole process. Call once, as the very
/// first thing in `main()`, before any WASM pool is built — this makes the
/// sampled timeline (and the `affinity_pool_init_completed` marker below)
/// cover the whole process lifetime, including pool init, not just steady
/// state. The returned guard must be held until process shutdown (its Drop
/// impl writes `hostdata-profiling.json`).
#[cfg(feature = "memory-profiling")]
pub fn start_memory_profiling() -> memory_profile::HostDataStatsDump {
    memory_profile::start()
}

/// Marks the moment the affinity WASM pool finished initializing. Call once,
/// immediately after `WasmAffinityStrategy::new()` returns in `main()`.
#[cfg(feature = "memory-profiling")]
pub fn affinity_pool_init_completed() {
    memory_profile::affinity_pool_init_completed();
}

struct HostData {
    wasi: WasiCtx,
    table: ResourceTable,
    /// Shared KV store: Arc cloned into each pool slot so all instances see the same state.
    kv: Kv,
    /// Shared HostData size/insert/delete counters: Arc cloned into each pool slot.
    #[cfg(feature = "memory-profiling")]
    host_data_stats: Arc<HostDataStats>,
    #[cfg(feature = "wasm-profiling")]
    call_start: Option<std::time::Instant>,
    #[cfg(feature = "wasm-profiling")]
    mem_bytes: usize,
}

impl WasiView for HostData {
    fn ctx(&mut self) -> WasiCtxView<'_> {
        WasiCtxView {
            ctx: &mut self.wasi,
            table: &mut self.table,
        }
    }
}

#[hotpath::measure_all]
impl HostStateTrait for HostData {
    fn query(&mut self, instance_id: u32, key: Vec<u8>) -> Option<Vec<u8>> {
        self.kv
            .get(&instance_id)?
            .get(&key)
            .map(|v| v.value().clone())
    }

    fn store(&mut self, instance_id: u32, key: Vec<u8>, value: Vec<u8>) {
        #[cfg(feature = "memory-profiling")]
        let (key_len, value_len) = (key.len(), value.len());
        let _old = self.kv.entry(instance_id).or_default().insert(key, value);
        #[cfg(feature = "memory-profiling")]
        {
            let old_size = _old.map(|v| key_len + v.len()).unwrap_or(0);
            self.host_data_stats
                .record_insert(old_size, key_len + value_len);
        }
    }

    fn delete(&mut self, instance_id: u32, key: Vec<u8>) {
        if let Some(m) = self.kv.get_mut(&instance_id) {
            let _removed = m.remove(&key);
            #[cfg(feature = "memory-profiling")]
            if let Some((k, v)) = _removed {
                self.host_data_stats.record_delete(k.len() + v.len());
            }
        }
    }

    fn clear(&mut self, instance_id: u32) {
        let _removed = self.kv.remove(&instance_id);
        #[cfg(feature = "memory-profiling")]
        if let Some((_, map)) = _removed {
            for entry in map.iter() {
                self.host_data_stats
                    .record_delete(entry.key().len() + entry.value().len());
            }
        }
    }

    fn test_and_set(
        &mut self,
        instance_id: u32,
        key: Vec<u8>,
        value: Vec<u8>,
    ) -> Option<Vec<u8>> {
        #[cfg(feature = "memory-profiling")]
        let (key_len, value_len) = (key.len(), value.len());
        let mut outer = self.kv.entry(instance_id).or_default();
        let inner: &mut DashMap<Vec<u8>, Vec<u8>> = &mut *outer;
        match inner.entry(key) {
            Entry::Occupied(o) => Some(o.get().clone()),
            Entry::Vacant(v) => {
                v.insert(value);
                #[cfg(feature = "memory-profiling")]
                self.host_data_stats.record_insert(0, key_len + value_len);
                None
            }
        }
    }
}

struct WasmInner {
    store: Store<HostData>,
    plugin: AffinityPlugin,
    #[cfg(feature = "wasm-profiling")]
    profiler: Arc<std::sync::Mutex<Option<GuestProfiler>>>,
}

/// RAII guard returned by `acquire()`.
///
/// Holds both the mutex guard for the WASM slot and the semaphore permit.
/// Drop order: `inner` (mutex) releases first, then `_permit` (semaphore)
/// returns — this preserves the invariant that a free slot always exists
/// when a permit is held.
struct PoolGuard<'a> {
    inner: MutexGuard<'a, WasmInner>,
    _permit: SemaphorePermit<'a>,
}

impl std::ops::Deref for PoolGuard<'_> {
    type Target = WasmInner;
    fn deref(&self) -> &WasmInner {
        &*self.inner
    }
}

impl std::ops::DerefMut for PoolGuard<'_> {
    fn deref_mut(&mut self) -> &mut WasmInner {
        &mut *self.inner
    }
}

/// Create one pool slot: a fresh Store + instantiated AffinityPlugin.
///
/// Called at startup for each slot and again after any trap to replace a
/// poisoned instance — a trapped WASM component cannot be reused.
async fn make_wasm_inner(
    engine: &Engine,
    component: &Component,
    linker: &Linker<HostData>,
    kv: &Kv,
    #[cfg(feature = "memory-profiling")] host_data_stats: &Arc<HostDataStats>,
    epoch_deadline: u64,
    wasi_env: &HashMap<String, String>,
    wasi_dirs: &HashMap<String, String>,
) -> Result<WasmInner> {
    let mut wasi_builder = WasiCtxBuilder::new();
    wasi_builder.inherit_stderr();
    for (k, v) in wasi_env {
        wasi_builder.env(k, v);
    }
    for (host_path, guest_path) in wasi_dirs {
        wasi_builder.preopened_dir(
            host_path,
            guest_path.as_str(),
            DirPerms::READ,
            FilePerms::READ,
        )?;
    }
    let mut store = Store::new(
        engine,
        HostData {
            wasi: wasi_builder.build(),
            table: ResourceTable::new(),
            kv: Arc::clone(kv),
            #[cfg(feature = "memory-profiling")]
            host_data_stats: Arc::clone(host_data_stats),
            #[cfg(feature = "wasm-profiling")]
            call_start: None,
            #[cfg(feature = "wasm-profiling")]
            mem_bytes: 0,
        },
    );
    #[cfg(feature = "wasm-profiling")]
    let profiler_arc = guest_profile::attach(&mut store, engine, component, epoch_deadline)?;

    let plugin = AffinityPlugin::instantiate_async(&mut store, component, linker).await?;
    // Warm up the instance so the first score_instances call doesn't pay a
    // cold-start (e.g. loading a tokenizer / compiling a chat template).
    if epoch_deadline > 0 {
        store.set_epoch_deadline(epoch_deadline);
    }
    plugin
        .magnet_affinity_affinity()
        .call_init(&mut store)
        .await?;
    Ok(WasmInner {
        store,
        plugin,
        #[cfg(feature = "wasm-profiling")]
        profiler: profiler_arc,
    })
}

pub struct WasmAffinityStrategy {
    pool: Vec<Mutex<WasmInner>>,
    /// Limits concurrent WASM calls to pool size; guarantees try_lock always succeeds.
    sem: Semaphore,
    kv: Kv,
    #[cfg(feature = "memory-profiling")]
    host_data_stats: Arc<HostDataStats>,
    epoch_deadline: u64,
    stats: PluginStats,
    engine: Engine,
    component: Component,
    linker: Arc<Linker<HostData>>,
    wasi_env: Arc<HashMap<String, String>>,
    wasi_dirs: Arc<HashMap<String, String>>,
    #[cfg(feature = "wasm-profiling")]
    profiler_output_dir: Option<PathBuf>,
}

#[hotpath::measure_all]
impl WasmAffinityStrategy {
    pub async fn new(
        plugin_path: &str,
        pool_size: usize,
        timeout_ms: u64,
        wasi_env: &HashMap<String, String>,
        wasi_dirs: &HashMap<String, String>,
    ) -> Result<Self> {
        let mut config = wasmtime::Config::new();
        config.wasm_component_model(true);
        config.epoch_interruption(true);

        let engine = Engine::new(&config)?;

        if timeout_ms > 0 {
            let ticker = engine.clone();
            std::thread::spawn(move || {
                loop {
                    std::thread::sleep(Duration::from_millis(1));
                    ticker.increment_epoch();
                }
            });
        }

        let component = Component::from_file(&engine, plugin_path)?;

        let mut linker: Linker<HostData> = Linker::new(&engine);
        wasmtime_wasi::p2::add_to_linker_async(&mut linker)?;
        AffinityPlugin::add_to_linker::<_, HasSelf<HostData>>(
            &mut linker,
            |state: &mut HostData| state,
        )?;
        let linker = Arc::new(linker);

        let kv: Kv = Arc::new(DashMap::new());
        // The shared singleton started by `start_memory_profiling()` in
        // main() (as the very first thing), so its timeline covers the whole
        // process — not just this pool's lifetime.
        #[cfg(feature = "memory-profiling")]
        let host_data_stats: Arc<HostDataStats> = memory_profile::stats();

        let pool_size = pool_size.max(1);
        info!(
            "Preparing WASM pool with {} plugin instance(s)...",
            pool_size
        );
        let mut pool = Vec::with_capacity(pool_size);
        #[cfg(feature = "wasm-profiling")]
        let mut slot_mem: Vec<usize> = Vec::with_capacity(pool_size);
        for i in 0..pool_size {
            let inner = make_wasm_inner(
                &engine,
                &component,
                &linker,
                &kv,
                #[cfg(feature = "memory-profiling")]
                &host_data_stats,
                timeout_ms,
                wasi_env,
                wasi_dirs,
            )
            .await?;
            #[cfg(feature = "wasm-profiling")]
            slot_mem.push(inner.store.data().mem_bytes);
            pool.push(Mutex::new(inner));
            debug!("Plugin instance {}/{} ready", i + 1, pool_size);
        }
        #[cfg(feature = "wasm-profiling")]
        {
            let total: usize = slot_mem.iter().sum();
            let avg = total / slot_mem.len().max(1);
            info!(
                "WASM pool memory after init — total: {:.2} MiB, avg per instance: {:.2} MiB",
                total as f64 / 1_048_576.0,
                avg as f64 / 1_048_576.0,
            );
        }
        info!("WASM pool ready ({} instance(s)).", pool_size);

        Ok(Self {
            sem: Semaphore::new(pool_size),
            pool,
            kv,
            #[cfg(feature = "memory-profiling")]
            host_data_stats,
            epoch_deadline: timeout_ms,
            stats: PluginStats::new(),
            engine,
            component,
            linker,
            wasi_env: Arc::new(wasi_env.clone()),
            wasi_dirs: Arc::new(wasi_dirs.clone()),
            #[cfg(feature = "wasm-profiling")]
            profiler_output_dir: std::env::var_os("WASM_PROFILE_OUTPUT_DIR").map(PathBuf::from),
        })
    }

    /// Acquire a free pool slot without blocking any tokio thread.
    ///
    /// The semaphore ensures that when we hold a permit exactly one slot is
    /// guaranteed to be free, so `try_lock` always succeeds on the first pass.
    async fn acquire(&self) -> PoolGuard<'_> {
        let permit = self.sem.acquire().await.expect("semaphore closed");
        for slot in &self.pool {
            if let Ok(guard) = slot.try_lock() {
                return PoolGuard {
                    inner: guard,
                    _permit: permit,
                };
            }
        }
        unreachable!("semaphore guarantees a free slot exists")
    }

    /// Replaces a trapped WASM instance in `inner`'s slot with a fresh one.
    /// Leaves the slot as-is (still poisoned) and logs if re-instantiation
    /// itself fails.
    async fn reinstantiate_slot(&self, inner: &mut PoolGuard<'_>) {
        match make_wasm_inner(
            &self.engine,
            &self.component,
            &self.linker,
            &self.kv,
            #[cfg(feature = "memory-profiling")]
            &self.host_data_stats,
            self.epoch_deadline,
            &self.wasi_env,
            &self.wasi_dirs,
        )
        .await
        {
            Ok(new_inner) => **inner = new_inner,
            Err(re) => error!("WASM slot re-instantiation failed: {re}"),
        }
    }
}

#[hotpath::measure_all]
#[async_trait]
impl AffinityStrategy for WasmAffinityStrategy {
    async fn score_instances(
        &self,
        headers: &[(String, String)],
        body: &[u8],
        instance_loads: &[(u32, u64)],
    ) -> Vec<InstanceScore> {
        let mut inner = self.acquire().await;

        let wit_loads: Vec<plugin_iface::InstanceLoad> = instance_loads
            .iter()
            .map(|(id, cost)| plugin_iface::InstanceLoad {
                instance_id: *id,
                active_cost: *cost,
            })
            .collect();

        let sw = self.stats.start_score();
        // Limit the borrow of store/plugin to this block so *inner can be
        // replaced in the error branch below.
        let result = {
            let WasmInner { store, plugin, .. } = &mut *inner;
            #[cfg(feature = "wasm-profiling")]
            if self.profiler_output_dir.is_some() {
                store.data_mut().call_start = Some(std::time::Instant::now());
                store.set_epoch_deadline(1);
            } else if self.epoch_deadline > 0 {
                store.set_epoch_deadline(self.epoch_deadline);
            }
            #[cfg(not(feature = "wasm-profiling"))]
            if self.epoch_deadline > 0 {
                store.set_epoch_deadline(self.epoch_deadline);
            }
            let r = plugin
                .magnet_affinity_affinity()
                .call_score_instances(&mut *store, headers, body, &wit_loads)
                .await;
            #[cfg(feature = "wasm-profiling")]
            if self.profiler_output_dir.is_some() {
                store.data_mut().call_start = None;
            }
            r
        };
        sw.end();

        match result {
            Ok(scores) => {
                debug!("WASM plugin returned scores: {:?}", scores);
                scores
                    .into_iter()
                    .map(|s| InstanceScore {
                        instance_id: s.instance_id,
                        score: s.score,
                        cost: s.cost,
                    })
                    .collect()
            }
            Err(e) => {
                error!("WASM score_instances trap: {}", e);
                // A trapped component cannot be reused — replace the slot.
                self.reinstantiate_slot(&mut inner).await;
                vec![]
            }
        }
    }

    async fn on_backend_event(&self, instance_id: u32, payload: &[u8]) {
        let mut inner = self.acquire().await;

        let sw = self.stats.start_event();
        let result = {
            let WasmInner { store, plugin, .. } = &mut *inner;
            #[cfg(feature = "wasm-profiling")]
            if self.profiler_output_dir.is_some() {
                store.data_mut().call_start = Some(std::time::Instant::now());
                store.set_epoch_deadline(1);
            } else if self.epoch_deadline > 0 {
                store.set_epoch_deadline(self.epoch_deadline);
            }
            #[cfg(not(feature = "wasm-profiling"))]
            if self.epoch_deadline > 0 {
                store.set_epoch_deadline(self.epoch_deadline);
            }
            let r = plugin
                .magnet_affinity_affinity()
                .call_on_backend_event(&mut *store, instance_id, payload)
                .await;
            #[cfg(feature = "wasm-profiling")]
            if self.profiler_output_dir.is_some() {
                store.data_mut().call_start = None;
            }
            r
        };
        sw.end();

        if let Err(e) = result {
            error!("WASM on_backend_event trap: {}", e);
            self.reinstantiate_slot(&mut inner).await;
        }
    }

    fn timing_snapshot(&self) -> PluginTiming {
        self.stats.snapshot()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Barrier};
    use std::thread;

    fn make_test_host(kv: Kv) -> HostData {
        HostData {
            wasi: WasiCtxBuilder::new().build(),
            table: ResourceTable::new(),
            kv,
        }
    }

    #[test]
    fn test_and_set_semantics() {
        let kv: Kv = Arc::new(DashMap::new());
        let mut host = make_test_host(kv);

        // Absent key → returns None, value is stored.
        let result = host.test_and_set(0, b"key1".to_vec(), b"value1".to_vec());
        assert!(result.is_none(), "first test_and_set on absent key should return None");
        assert_eq!(
            host.query(0, b"key1".to_vec()),
            Some(b"value1".to_vec()),
            "value should be stored after first test_and_set"
        );

        // Present key → returns Some(original), does NOT overwrite.
        let result = host.test_and_set(0, b"key1".to_vec(), b"value2".to_vec());
        assert_eq!(
            result,
            Some(b"value1".to_vec()),
            "second test_and_set should return the original value"
        );
        assert_eq!(
            host.query(0, b"key1".to_vec()),
            Some(b"value1".to_vec()),
            "value must NOT be overwritten by test_and_set"
        );

        // Delete then re-insert → absent again, returns None.
        host.delete(0, b"key1".to_vec());
        let result = host.test_and_set(0, b"key1".to_vec(), b"value3".to_vec());
        assert!(result.is_none(), "after delete, test_and_set should return None");
        assert_eq!(
            host.query(0, b"key1".to_vec()),
            Some(b"value3".to_vec()),
            "new value should be stored after delete + test_and_set"
        );
    }

    #[test]
    fn test_and_set_atomicity() {
        let kv: Kv = Arc::new(DashMap::new());
        let num_threads = 16;
        let barrier = Arc::new(Barrier::new(num_threads));

        let handles: Vec<_> = (0..num_threads)
            .map(|i| {
                let kv_clone = Arc::clone(&kv);
                let barrier_clone = Arc::clone(&barrier);
                thread::spawn(move || {
                    let mut host = make_test_host(kv_clone);
                    barrier_clone.wait();
                    host.test_and_set(
                        0,
                        b"race".to_vec(),
                        format!("thread-{i}").into_bytes(),
                    )
                })
            })
            .collect();

        let results: Vec<Option<Vec<u8>>> =
            handles.into_iter().map(|h| h.join().unwrap()).collect();

        // Exactly one thread wins (gets None).
        let winners: Vec<usize> = results
            .iter()
            .enumerate()
            .filter_map(|(i, r)| r.is_none().then_some(i))
            .collect();
        assert_eq!(
            winners.len(),
            1,
            "exactly one thread should win (get None), got {winners:?}"
        );

        // Every loser gets Some(winner_value).
        let winner_value = results
            .iter()
            .find_map(|r| r.clone())
            .expect("at least one loser must exist");
        for (i, result) in results.iter().enumerate() {
            if let Some(v) = result {
                assert_eq!(
                    *v, winner_value,
                    "loser thread {i} got {v:?}, expected {winner_value:?}"
                );
            }
        }

        // Final state of the shared KV matches the winner's value.
        let stored = kv
            .get(&0)
            .and_then(|inner| inner.get(b"race".as_slice()).map(|r| r.value().clone()));
        assert_eq!(
            stored,
            Some(winner_value),
            "final KV state must match the winner's value"
        );
    }
}
