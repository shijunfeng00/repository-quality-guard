//! Limit independent call targets in one frozen native Graph workspace.
use std::cell::RefCell;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;

use brokk_bifrost_analysis::analyzer::i_analyzer::{IAnalyzer, ReadAttribution, capture_query_reads, read_attribution_records_reads};
use brokk_bifrost_flow::value_flow::ValueFlowCache;
use brokk_bifrost_python_analysis::analyzer::python::native_request::FrozenCallTargets;
use serde_json::Value;

thread_local! {
    static CACHE: RefCell<Option<ValueFlowCache>> = const { RefCell::new(None) };
}

pub(super) fn enabled() -> bool {
    crate::dependency_frontier_enabled()
}

pub(super) fn empty_cache() -> ValueFlowCache {
    ValueFlowCache::new(8 * 1024 * 1024)
}

pub(super) fn new_cache() -> RefCell<ValueFlowCache> {
    RefCell::new(empty_cache())
}

fn active_cache() -> Option<ValueFlowCache> {
    CACHE.with(|slot| slot.borrow().clone())
}

pub(super) fn query_cache() -> ValueFlowCache {
    active_cache().map_or_else(ValueFlowCache::default, |cache| cache.with_fresh_stats())
}

struct CacheGuard(Option<ValueFlowCache>);

impl Drop for CacheGuard {
    fn drop(&mut self) {
        CACHE.with(|slot| slot.replace(self.0.take()));
    }
}

fn enter_cache<T>(cache: Option<ValueFlowCache>, query: impl FnOnce() -> T) -> T {
    let _guard = CacheGuard(CACHE.with(|slot| slot.replace(cache)));
    query()
}

pub(super) fn with_cache<T>(cache: Option<&RefCell<ValueFlowCache>>, query: impl FnOnce() -> T) -> T {
    enter_cache(cache.map(|cache| cache.borrow().clone()), query)
}

pub(super) fn profile_cache(cache: &ValueFlowCache) {
    if enabled() && std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
        let metrics = cache.stats();
        eprintln!(
            "[RQG-PROFILE] native_flow snapshots={}/{} dispatch={}/{} bindings={}/{}",
            metrics.snapshot_hits, metrics.snapshot_misses, metrics.dispatch_hits,
            metrics.dispatch_misses, metrics.binding_hits, metrics.binding_misses,
        );
    }
}

pub(super) fn active_memo() -> Option<FrozenCallTargets> {
    active_cache()?;
    FrozenCallTargets::active()
}

pub(super) fn variable_enabled() -> bool {
    std::env::var_os("RQG_EXPERIMENT_VARIABLE_FIRST").as_deref()
        != Some(std::ffi::OsStr::new("0"))
}

fn physical_cpu_count() -> Option<usize> {
    let cores = std::fs::read_dir("/sys/devices/system/cpu").ok()?
        .filter_map(Result::ok)
        .filter(|entry| entry.file_name().to_str().is_some_and(|name| {
            name.strip_prefix("cpu").is_some_and(|id| !id.is_empty()
                && id.bytes().all(|byte| byte.is_ascii_digit()))
        }))
        .filter_map(|entry| std::fs::read_to_string(entry.path().join("topology/thread_siblings_list")).ok())
        .collect::<std::collections::BTreeSet<_>>();
    (!cores.is_empty()).then_some(cores.len())
}

pub(super) fn worker_count(length: usize) -> usize {
    let cpu = std::thread::available_parallelism().map_or(1, usize::from);
    let configured = std::env::var("RQG_EXPERIMENT_FRONTIER_WORKERS")
        .ok().and_then(|value| value.parse::<usize>().ok()).filter(|&count| count > 0);
    let limit = if variable_enabled() {
        configured.unwrap_or_else(|| physical_cpu_count().unwrap_or(cpu))
    } else {
        configured.unwrap_or(4).min(4)
    };
    let memory = std::fs::read_to_string("/proc/meminfo").ok().and_then(|text| {
        text.lines().find_map(|line| {
            line.strip_prefix("MemAvailable:")?.split_whitespace().next()?.parse::<usize>().ok()
        })
    }).map_or(2, |kib| (kib / (1024 * 1024)).max(1));
    limit.min(cpu).min(memory).min(length)
}

pub(super) fn map(
    length: usize,
    analyzer: &dyn IAnalyzer,
    memo: FrozenCallTargets,
    replay_only: bool,
    work: impl Fn(usize) -> Result<Value, String> + Sync,
) -> Option<Vec<Result<Value, String>>> {
    let workers = worker_count(length);
    if workers < 2
        || analyzer.active_query_cancellation().is_some()
        || read_attribution_records_reads(|| analyzer.read_ledger_attached())
        || (replay_only && (analyzer.active_semantic_model_snapshot().is_some()
            || analyzer.semantic_model_overlay().is_some()))
    {
        return None;
    }
    let attribution = ReadAttribution::for_request();
    let cache = active_cache();
    let next = AtomicUsize::new(0);
    let started = Instant::now();
    let collected = std::thread::scope(|scope| {
        let mut threads = Vec::with_capacity(workers);
        for _ in 0..workers {
            let task = || {
                // A sibling can transiently open its own ledger. Native
                // verification must never broadcast reads into that ledger.
                let _attribution = attribution.install();
                let mut rows = Vec::new();
                loop {
                    let index = next.fetch_add(1, Ordering::Relaxed);
                    if index >= length {
                        return rows;
                    }
                    let start = Instant::now();
                    let answer = catch_unwind(AssertUnwindSafe(|| {
                        enter_cache(cache.clone(), || memo.enter(|| {
                            // Verification must run outside a read ledger. Dirty
                            // workspaces never publish new partition receipts.
                            if replay_only { work(index) } else { capture_query_reads(analyzer, || work(index)).0 }
                        }))
                    }));
                    if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
                        eprintln!("[RQG-PROFILE] task={index} offset={} duration={}", start.duration_since(started).as_millis(), start.elapsed().as_millis());
                    }
                    rows.push((index, answer));
                }
            };
            threads.push(scope.spawn(task));
        }
        threads.into_iter().flat_map(|task| task.join().unwrap_or_default()).collect::<Vec<_>>()
    });
    let mut ordered = collected;
    ordered.sort_unstable_by_key(|(index, _)| *index);
    let complete = ordered.len() == length
        && crate::provider_panic_diagnostics().is_empty()
        && ordered.iter().all(|(_, row)| row.as_ref().ok().and_then(|row| row.as_ref().ok())
            .is_some_and(|row| {
                let termination = &row["provider_run"]["termination"];
                (matches!(termination["status"].as_str(), Some("complete" | "partial"))
                    || (replay_only && row["direction"] == "incoming"
                        && row["status"] == "partial" && row["query"]["targets_cancelled"] == 0
                        && termination["status"] == "budget_exhausted"
                        && termination["reason"] == "call_relation_limit"))
                    && row["native_semantics"]["query_stopped"] != true
            }));
    if std::env::var_os("RQG_GRAPH_PROFILE").is_some() {
        eprintln!(
            "[RQG-PROFILE] dependency_frontier tasks={length} workers={workers} ended={} ns={}",
            if complete { "parallel" } else { "serial_retry" }, started.elapsed().as_nanos(),
        );
    }
    if !complete {
        memo.clear();
        // A provider panic remains observable in the existing failure channel.
        // Serial retries never erase it or claim successful coverage.
        return None;
    }
    ordered.into_iter().map(|(_, row)| row.ok()).collect()
}
