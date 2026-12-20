//! The API catalog needs source declarations, not a call graph. Parse source-local
//! languages with the same Bifrost adapters; keep contextual languages on the
//! workspace path. Nothing here publishes semantic facts to the analyzer store.
use super::{
    AnalyzerConfig, Project, RetentionBudget, SESSION_VERIFIED_SNAPSHOT, SourceSnapshot, Value,
    WorkspaceAnalyzer, declaration_projection, has_object_database, provider_panic_diagnostics,
};
use brokk_bifrost_analysis::analyzer::store::WorkspaceConfigurationInput;
use brokk_bifrost_analysis::analyzer::tree_sitter_analyzer::{LanguageAdapter, TreeSitterAnalyzer};
use brokk_bifrost_analysis::analyzer::{EmptyAnalyzer, Language, ProjectFile};
use brokk_bifrost_js_ts_analysis::analyzer::{
    javascript::JavascriptAdapter, typescript::TypescriptAdapter,
};
use brokk_bifrost_python_analysis::analyzer::python::PythonAdapter;
use brokk_bifrost_rust_analysis::analyzer::rust::adapter::RustAdapter;
use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicUsize, Ordering},
};
use std::{cell::RefCell, env, error::Error};

pub(super) type Catalog = BTreeMap<PathBuf, (Vec<Value>, bool)>;

fn source_local(lang: Language) -> bool {
    matches!(
        lang,
        Language::Python | Language::Rust | Language::TypeScript | Language::JavaScript
    )
}

// Rust names depend on the selected manifests and target roots. The raw
// filesystem Project can see ignored targets. Give the adapter precisely the
// configuration captured by Bifrost and the selected Rust file inventory.
struct RustSelection {
    project: Arc<dyn Project>,
    targets: BTreeSet<PathBuf>,
    manifests: BTreeMap<PathBuf, Box<[u8]>>,
}

impl RustSelection {
    fn capture(project: &Arc<dyn Project>, adapter: &RustAdapter) -> io::Result<Self> {
        let inputs =
            TreeSitterAnalyzer::workspace_configuration_inputs(project.as_ref(), adapter, None)?;
        let manifests = inputs
            .into_iter()
            .filter(|input| input.file_present)
            .map(|input| (PathBuf::from(input.relative_path), input.source_bytes))
            .collect();
        let targets = project
            .analyzable_files(Language::Rust)?
            .into_iter()
            .map(|file| file.rel_path().to_owned())
            .collect();
        Ok(Self {
            project: Arc::clone(project),
            targets,
            manifests,
        })
    }
}

impl Project for RustSelection {
    fn selected_configuration_lists_path(&self, path: &Path) -> bool {
        self.targets.contains(path) || self.manifests.contains_key(path)
    }
    fn selected_configuration_bytes(&self, path: &Path) -> io::Result<Option<Vec<u8>>> {
        Ok(self.manifests.get(path).map(|bytes| bytes.to_vec()))
    }
    fn root(&self) -> &Path {
        self.project.root()
    }
    fn analyzer_languages(&self) -> BTreeSet<Language> {
        self.project.analyzer_languages()
    }
    fn all_files(&self) -> io::Result<BTreeSet<ProjectFile>> {
        self.project.all_files()
    }
    fn analyzable_files(&self, language: Language) -> io::Result<BTreeSet<ProjectFile>> {
        self.project.analyzable_files(language)
    }
    fn file_by_rel_path(&self, path: &Path) -> Option<ProjectFile> {
        self.project.file_by_rel_path(path)
    }
}

fn extract<A: LanguageAdapter>(
    adapter: &A,
    file: &ProjectFile,
    source: String,
    cache: Option<&declaration_projection::Cache<'_>>,
) -> Option<(Vec<Value>, bool)> {
    let mut parser = TreeSitterAnalyzer::<A>::build_parser(adapter.parser_language());
    let mut state =
        TreeSitterAnalyzer::<A>::analyze_source(&mut parser, adapter, file, source)?.state;
    if state.completeness.label() != "complete" {
        return None;
    }
    let units = state
        .declarations
        .into_iter()
        .filter(|u| !u.is_file_scope())
        .collect::<BTreeSet<_>>();
    let facts = units
        .into_iter()
        .map(|unit| {
            let mut ranges = state.ranges.remove(&unit).unwrap_or_default();
            ranges.sort();
            ranges.dedup();
            (unit, ranges)
        })
        .collect();
    Some(declaration_projection::project(
        facts,
        cache.and_then(|c| c.local_entry(file)),
    ))
}

fn collect(
    project: &Arc<dyn Project>,
    files: &[&ProjectFile],
    snapshot: &SourceSnapshot,
    cache: Option<&declaration_projection::Cache<'_>>,
) -> Option<(Catalog, BTreeSet<Language>)> {
    let mut work = Vec::new();
    let mut remaining = BTreeSet::new();
    for &file in files {
        if !source_local(file.language()) {
            if file.language() != Language::None {
                remaining.insert(file.language());
            }
            continue;
        }
        let path = file.rel_path().to_str()?.replace('\\', "/");
        let idx = snapshot
            .files
            .binary_search_by(|s| s.path.cmp(&path))
            .ok()?;
        let src = &snapshot.files[idx];
        if src.origin != "disk" {
            return None;
        }
        work.push((file, src));
    }
    if work.is_empty() {
        return None;
    }
    work.sort_unstable_by_key(|(_, s)| std::cmp::Reverse(s.size_bytes));
    let next = AtomicUsize::new(0);
    let py = PythonAdapter::default().for_project(Arc::clone(project))?;
    let rust = RustAdapter::ownerless();
    let rust = if work
        .iter()
        .any(|(file, _)| file.language() == Language::Rust)
    {
        let selected = RustSelection::capture(project, &rust).ok()?;
        rust.for_project(Arc::new(selected))?
    } else {
        rust
    };
    let width = AnalyzerConfig::default()
        .parallelism()
        .max(1)
        .min(std::thread::available_parallelism().map_or(1, usize::from))
        .min(work.len());
    let catalog = std::thread::scope(|scope| {
        let handles = (0..width)
            .map(|_| {
                scope.spawn(|| {
                    let mut batch = Vec::new();
                    while let Some(&(file, src)) = work.get(next.fetch_add(1, Ordering::Relaxed)) {
                        let source = project.read_source(file).ok()?;
                        if declaration_projection::digest(source.as_bytes()) != src.sha256 {
                            return None;
                        }
                        let result = match file.language() {
                            Language::Python => extract(&py, file, source, cache),
                            Language::Rust => extract(&rust, file, source, cache),
                            Language::TypeScript => {
                                extract(&TypescriptAdapter, file, source, cache)
                            }
                            Language::JavaScript => {
                                extract(&JavascriptAdapter, file, source, cache)
                            }
                            _ => unreachable!(),
                        }?;
                        batch.push((file.rel_path().to_path_buf(), result));
                    }
                    Some(batch)
                })
            })
            .collect::<Vec<_>>();
        let mut all = Catalog::new();
        let mut complete = true;
        for handle in handles {
            // Join every worker. The installed panic observer retains the diagnostic.
            match handle.join() {
                Ok(Some(batch)) => all.extend(batch),
                _ => complete = false,
            }
        }
        complete.then_some(all)
    })?;
    Some((catalog, remaining))
}

type Partition = (Catalog, Arc<WorkspaceAnalyzer>);

struct VerifiedPartition {
    source: String,
    config: AnalyzerConfig,
    metadata: Metadata,
    partition: Partition,
}

thread_local! {
    static PREVIOUS: RefCell<Option<VerifiedPartition>> = const {RefCell::new(None)};
}

// Native adapters can consult ignored metadata (e.g. an ancestor Cargo.toml).
// The session already verifies enumerated source bytes. Bind its additional
// configuration read set separately, including additions and removals.
type Metadata = BTreeMap<PathBuf, Option<String>>;
fn extra_metadata(project: &dyn Project, files: &[&ProjectFile]) -> io::Result<Metadata> {
    let listed = project.all_files_shared()?;
    let languages = files
        .iter()
        .map(|file| file.language())
        .filter(|lang| *lang != Language::None)
        .collect::<BTreeSet<_>>();
    let mut extra = BTreeSet::new();
    for lang in languages {
        let mut inputs = listed
            .iter()
            .filter(|f| WorkspaceConfigurationInput::is_native_input(lang, f.rel_path()))
            .cloned()
            .collect();
        WorkspaceConfigurationInput::include_native_metadata_paths(
            project,
            &listed,
            lang,
            &mut inputs,
        )?;
        extra.extend(inputs.difference(&listed).cloned());
    }
    extra
        .into_iter()
        .map(|file| {
            let hash = match project.read_file_snapshot(&file) {
                Ok(snapshot) => Some(declaration_projection::digest(snapshot.bytes())),
                Err(e) if e.kind() == io::ErrorKind::NotFound => None,
                Err(e) => return Err(e),
            };
            Ok((file.rel_path().to_owned(), hash))
        })
        .collect()
}

// The API reader asks twice, before and after reading source bytes. The session
// verifies the live snapshot before each command. Reuse only its immutable inputs,
// then reconstruct file coverage, provider identity and diagnostics normally.
pub(super) fn partition(
    project: &Arc<dyn Project>,
    files: &[&ProjectFile],
    snapshot: &Arc<SourceSnapshot>,
    cache: Option<&declaration_projection::Cache<'_>>,
) -> Result<Option<Partition>, Box<dyn Error>> {
    let config = AnalyzerConfig::default();
    let reusable = env::var("RQG_QUERY_CACHE").as_deref() != Ok("0")
        && SESSION_VERIFIED_SNAPSHOT.with(|s| {
            s.borrow()
                .as_ref()
                .is_some_and(|live| Arc::ptr_eq(live, snapshot))
        });
    let metadata = extra_metadata(project.as_ref(), files)?;
    if reusable
        && let Some(mut previous) = PREVIOUS.with(|slot| slot.take())
        && previous.source == snapshot.sha256
        && previous.config == config
    {
        if previous.metadata != metadata {
            return Err("catalog configuration changed: restart the Graph session".into());
        }
        for (_, hit) in previous.partition.0.values_mut() {
            *hit = true;
        }
        return Ok(Some(previous.partition));
    }
    let Some((local, languages)) = collect(project, files, snapshot, cache) else {
        return Ok(None);
    };
    let budget = RetentionBudget::new(config.retention_budget_bytes());
    // A zero-length Bifrost language filter requests *all* adapters.
    let workspace = if languages.is_empty() {
        WorkspaceAnalyzer::Empty(EmptyAnalyzer::new(Arc::clone(project)))
    } else if has_object_database(project.root()) {
        WorkspaceAnalyzer::build_persisted_for_languages_with_budget(
            Arc::clone(project),
            config.clone(),
            &languages,
            &budget,
        )?
    } else {
        WorkspaceAnalyzer::build_ephemeral_for_languages_footgun_with_budget(
            Arc::clone(project),
            config.clone(),
            &languages,
            &budget,
        )?
    };
    if metadata != extra_metadata(project.as_ref(), files)? {
        return Err("catalog configuration changed during declaration extraction".into());
    }
    let partition = (local, Arc::new(workspace));
    if reusable && provider_panic_diagnostics().is_empty() {
        PREVIOUS.with(|slot| {
            slot.replace(Some(VerifiedPartition {
                source: snapshot.sha256.clone(),
                config,
                metadata,
                partition: partition.clone(),
            }))
        });
    }
    Ok(Some(partition))
}
