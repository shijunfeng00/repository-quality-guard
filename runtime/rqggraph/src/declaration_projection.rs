//! Only sorted declaration rows are reusable. Coverage, provider diagnostics
//! and semantic bindings always come from the current workspace.
use std::env;
use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use brokk_bifrost_analysis::analyzer::{IAnalyzer, ProjectFile};
use brokk_bifrost_core::gitblob;
use serde_json::Value;
use sha2::{Digest, Sha256};

use super::{
    AnalyzerConfig, BIFROST_COMMIT, CodeUnit, DECLARATIONS_SCHEMA, FactsAdapter, Range,
    SourceSnapshot, declaration_with_ranges, load_workspace_packs_config_at,
};

type Fact = (CodeUnit, Vec<Range>);
const MAX_BYTES: u64 = 8 * 1024 * 1024;

pub(super) fn digest(bytes: &[u8]) -> String {
    use std::fmt::Write as _;
    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        write!(&mut hex, "{byte:02x}").expect("writing to String cannot fail");
    }
    hex
}

pub(super) struct Cache<'a> {
    directory: PathBuf,
    snapshot: &'a SourceSnapshot,
    context: String,
}

impl<'a> Cache<'a> {
    pub(super) fn open(
        root: &Path,
        snapshot: &'a SourceSnapshot,
        python_only: bool,
    ) -> Option<Self> {
        if env::var_os("RQG_PRIVATE_AUDIT_IMAGE").is_some()
            || env::var("RQG_QUERY_CACHE").as_deref() == Ok("0")
            || !snapshot.coverage.listing_complete
        {
            return None;
        }
        let base = gitblob::cache_dir_path(root);
        if !base.exists() {
            let explicit = [gitblob::CACHE_DIR_ENV, gitblob::CACHE_ROOT_ENV]
                .iter()
                .any(|key| env::var_os(key).is_some_and(|v| !v.is_empty()));
            if !explicit || !base.is_absolute() || base.starts_with(root) {
                return None;
            }
            let parent = base.ancestors().find(|p| p.exists())?.canonicalize().ok()?;
            if parent.starts_with(root.canonicalize().ok()?) {
                return None;
            }
            fs::create_dir_all(&base).ok()?;
        }
        let base = base.canonicalize().ok()?;
        if base.starts_with(root.canonicalize().ok()?) {
            return None;
        }
        let directory = base.join("declaration-projections");
        fs::create_dir_all(&directory).ok()?;
        if directory.canonicalize().ok()? != directory {
            return None;
        }
        let packs = load_workspace_packs_config_at(root).ok()?;
        let config = AnalyzerConfig::default();
        let context = format!(
            "{DECLARATIONS_SCHEMA}/{BIFROST_COMMIT}/{}/{python_only}/{config:?}/{packs:?}",
            env!("CARGO_PKG_VERSION")
        );
        Some(Self {
            directory,
            snapshot,
            context,
        })
    }

    fn entry(&self, analyzer: &dyn IAnalyzer, file: &ProjectFile) -> Option<Entry> {
        let path = file.rel_path().to_str()?.replace('\\', "/");
        let files = &self.snapshot.files;
        let index = files.binary_search_by(|item| item.path.cmp(&path)).ok()?;
        let source = &files[index];
        if source.origin != "disk"
            || analyzer.indexed_blob_oid(file)?.to_string() != source.bifrost_blob_oid
        {
            return None;
        }
        self.local_entry(file)
    }

    pub(super) fn local_entry(&self, file: &ProjectFile) -> Option<Entry> {
        let path = file.rel_path().to_str()?.replace('\\', "/");
        let index = self
            .snapshot
            .files
            .binary_search_by(|item| item.path.cmp(&path))
            .ok()?;
        let source = &self.snapshot.files[index];
        let slot = serde_json::to_vec(&(&self.snapshot.root, path)).ok()?;
        let key =
            serde_json::to_vec(&(&self.context, file.language().config_label(), source)).ok()?;
        Some(Entry {
            path: self.directory.join(digest(&slot)),
            key: digest(&key),
        })
    }
}

pub(super) struct Entry {
    path: PathBuf,
    key: String,
}

impl Entry {
    fn load(&self, facts: &[Fact]) -> Option<Vec<Value>> {
        if !self.path.symlink_metadata().ok()?.is_file() {
            return None;
        }
        let mut bytes = Vec::new();
        fs::File::open(&self.path)
            .ok()?
            .take(MAX_BYTES + 1)
            .read_to_end(&mut bytes)
            .ok()?;
        if bytes.len() as u64 > MAX_BYTES || !bytes.starts_with(self.key.as_bytes()) {
            return None;
        }
        let rows: Vec<Value> = serde_json::from_slice(&bytes[self.key.len()..]).ok()?;
        (rows.len() == facts.len() && rows.iter().zip(facts).all(matches_fact)).then_some(rows)
    }

    fn publish(&self, rows: &[Value]) -> io::Result<()> {
        let payload = serde_json::to_vec(rows)?;
        if (self.key.len() + payload.len()) as u64 > MAX_BYTES {
            return Ok(());
        }
        let tmp = self
            .path
            .with_extension(format!("{}.tmp", std::process::id()));
        let mut out = fs::File::create_new(&tmp)?;
        let result = out
            .write_all(self.key.as_bytes())
            .and_then(|()| out.write_all(&payload));
        drop(out);
        let result = result.and_then(|()| fs::rename(&tmp, &self.path));
        if result.is_err() {
            let _ = fs::remove_file(tmp);
        }
        result
    }
}

// Cache bytes are never evidence. Check the full public shape, including
// redundant fields that a valid declaration ID alone cannot authenticate.
fn matches_fact((row, (unit, ranges)): (&Value, &Fact)) -> bool {
    let Some(spans) = row["source_ranges"].as_array() else {
        return false;
    };
    row.as_object().is_some_and(|obj| obj.len() == 11)
        && row["declaration_id"] == unit.declaration_id().to_string()
        && row["kind"] == unit.kind().identity_label()
        && row["name"] == unit.terminal_name()
        && row["qualified_name"] == unit.fq_name_str()
        && row["qualified_name_segments"]
            .as_array()
            .is_some_and(|items| items.iter().eq(unit.fq_segment_texts().iter()))
        && unit.signature().map_or_else(
            || row.get("signature") == Some(&Value::Null),
            |s| row["signature"] == s,
        )
        && row["language"] == unit.source().declaration_language().config_label()
        && row["source_path"] == unit.source().rel_path().to_string_lossy().as_ref()
        && row.get("source_range") == Some(spans.first().unwrap_or(&Value::Null))
        && spans.len() == ranges.len()
        && spans.iter().zip(ranges).all(|(span, range)| {
            span.as_object().is_some_and(|obj| obj.len() == 4)
                && span["start_byte"] == range.start_byte
                && span["end_byte"] == range.end_byte
                && span["start_line"] == range.start_line
                && span["end_line"] == range.end_line
        })
        && row["synthetic"] == unit.is_synthetic()
}

pub(super) fn rows(
    analyzer: &dyn IAnalyzer,
    file: &ProjectFile,
    cache: Option<&Cache<'_>>,
) -> (Vec<Value>, bool) {
    let adapter = FactsAdapter::new(analyzer);
    let entry = cache
        .and_then(|cache| cache.entry(analyzer, file))
        .filter(|_| adapter.parse_completeness(file).label() == "complete");
    let units = adapter.declarations(file);
    // Bifrost selects the summary by live blob, parse variant and generation.
    // Wrappers can change membership, so retain the delegate's inventory.
    let summary = entry
        .as_ref()
        .and_then(|_| analyzer.summary_file_projection(file))
        .filter(|view| view.declarations.iter().eq(units.iter()));
    let facts = units
        .into_iter()
        .map(|unit| {
            let mut ranges = summary
                .as_ref()
                .and_then(|view| view.ranges.get(&unit))
                .filter(|ranges| !ranges.is_empty())
                .cloned()
                .unwrap_or_else(|| analyzer.ranges_of(&unit));
            ranges.sort();
            ranges.dedup();
            (unit, ranges)
        })
        .collect::<Vec<_>>();
    project(facts, entry)
}

pub(super) fn project(mut facts: Vec<Fact>, entry: Option<Entry>) -> (Vec<Value>, bool) {
    facts.sort_by(|(left, a), (right, b)| {
        a.first()
            .cmp(&b.first())
            .then_with(|| {
                left.kind()
                    .identity_label()
                    .cmp(right.kind().identity_label())
            })
            .then_with(|| left.fq_name_str().cmp(right.fq_name_str()))
    });
    if let Some(rows) = entry.as_ref().and_then(|entry| entry.load(&facts)) {
        return (rows, true);
    }
    let rows = facts
        .iter()
        .map(|(unit, ranges)| declaration_with_ranges(unit, ranges))
        .collect::<Vec<_>>();
    if let Some(entry) = entry
        && let Err(error) = entry.publish(&rows)
        && env::var_os("RQG_GRAPH_PROFILE").is_some()
    {
        eprintln!("[RQG-PROFILE] declaration cache write failed: {error}");
    }
    (rows, false)
}
