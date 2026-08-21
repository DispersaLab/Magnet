#![cfg(feature = "wasm-profiling")]

use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::Result;
use wasmtime::component::Component;
use wasmtime::{AsContext, CallHook, Engine, GuestProfiler, Store, UpdateDeadline};

use super::{HostData, WasmAffinityStrategy};

impl wasmtime::ResourceLimiter for HostData {
    fn memory_growing(
        &mut self,
        _current: usize,
        desired: usize,
        _maximum: Option<usize>,
    ) -> Result<bool, wasmtime::Error> {
        self.mem_bytes = desired;
        Ok(true)
    }
    fn table_growing(
        &mut self,
        _current: usize,
        _desired: usize,
        _maximum: Option<usize>,
    ) -> Result<bool, wasmtime::Error> {
        Ok(true)
    }
}

/// Wires up guest CPU sampling for one pool slot: resource limiter, an
/// optional `GuestProfiler` (when `WASM_PROFILE_OUTPUT_DIR` is set), and its
/// epoch-deadline/call hooks. Returns the profiler handle for `WasmInner`.
pub(super) fn attach(
    store: &mut Store<HostData>,
    engine: &Engine,
    component: &Component,
    epoch_deadline: u64,
) -> Result<Arc<Mutex<Option<GuestProfiler>>>> {
    store.limiter(|data| data as &mut dyn wasmtime::ResourceLimiter);

    let profiler_arc: Arc<Mutex<Option<GuestProfiler>>> =
        if std::env::var_os("WASM_PROFILE_OUTPUT_DIR").is_some() {
            let p = GuestProfiler::new_component(
                engine,
                "affinity-plugin",
                Duration::from_millis(1),
                component.clone(),
                std::iter::empty::<(String, wasmtime::Module)>(),
            )?;
            Arc::new(Mutex::new(Some(p)))
        } else {
            Arc::new(Mutex::new(None))
        };

    let profiler_for_epoch = Arc::clone(&profiler_arc);
    let epoch_deadline_ms = epoch_deadline;
    let timeout = Duration::from_millis(epoch_deadline);
    store.epoch_deadline_callback(move |ctx| {
        {
            let mut guard = profiler_for_epoch.lock().unwrap();
            if let Some(p) = guard.as_mut() {
                p.sample(ctx.as_context(), Duration::from_millis(1));
            }
        }
        if epoch_deadline_ms > 0 {
            if let Some(start) = ctx.data().call_start {
                if start.elapsed() >= timeout {
                    return Err(wasmtime::Error::msg("WASM execution timeout"));
                }
            }
        }
        Ok(UpdateDeadline::Continue(1))
    });

    let profiler_for_hook = Arc::clone(&profiler_arc);
    store.call_hook(move |ctx, kind: CallHook| {
        let mut guard = profiler_for_hook.lock().unwrap();
        if let Some(p) = guard.as_mut() {
            p.call_hook(ctx.as_context(), kind);
        }
        Ok(())
    });

    Ok(profiler_arc)
}

fn write_profile(path: &Path, profiler: GuestProfiler) {
    match std::fs::File::create(path) {
        Ok(file) => {
            if let Err(e) = profiler.finish(file) {
                log::error!("GuestProfiler finish error for {}: {e}", path.display());
            } else {
                log::info!("WASM profile written: {}", path.display());
            }
        }
        Err(e) => log::error!("Cannot create profile file {}: {e}", path.display()),
    }
}

impl WasmAffinityStrategy {
    pub async fn finalize_profiles(&self) {
        let Some(ref dir) = self.profiler_output_dir else {
            return;
        };
        for (i, slot) in self.pool.iter().enumerate() {
            let inner = slot.lock().await;
            let Ok(mut guard) = inner.profiler.lock() else {
                continue;
            };
            let Some(profiler) = guard.take() else {
                continue;
            };
            write_profile(&dir.join(format!("wasm-profile-slot-{i}.json")), profiler);
        }
    }
}

impl Drop for WasmAffinityStrategy {
    fn drop(&mut self) {
        let Some(ref dir) = self.profiler_output_dir else {
            return;
        };
        for (i, slot) in self.pool.iter().enumerate() {
            let Ok(inner) = slot.try_lock() else { continue };
            let Ok(mut guard) = inner.profiler.lock() else {
                continue;
            };
            let Some(profiler) = guard.take() else {
                continue;
            };
            write_profile(&dir.join(format!("wasm-profile-slot-{i}.json")), profiler);
        }
    }
}
