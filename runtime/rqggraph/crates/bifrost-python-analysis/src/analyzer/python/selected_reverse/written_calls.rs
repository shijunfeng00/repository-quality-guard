//! 从现有类型化逆向账本投影调用域，不改变完整引用查询的语义。

use std::collections::BTreeMap;

use brokk_bifrost_analysis::analyzer::resolution::{ResolutionCompletion, SelectedSemanticLocator};
use brokk_bifrost_analysis::analyzer::semantic::ContentIdentity;
use brokk_bifrost_analysis::analyzer::store::resolution_operation::python_reverse::PythonNativeReverseResult;
use brokk_bifrost_analysis::analyzer::store::resolution_operation::reverse::{
    ReverseEvidenceOrigin, ReverseSubject,
};
use brokk_bifrost_analysis::analyzer::store::{Result, StoreError};
use brokk_bifrost_analysis::analyzer::structural::occurrence_rows::{
    OccurrenceDerivationOptions, occurrences_for_file_with_options_and_roles,
};
use brokk_bifrost_analysis::analyzer::structural::occurrences::{OccurrenceClass, OccurrenceRole};
use brokk_bifrost_analysis::analyzer::structural::reference_edges::SelectedReferenceFileProjection;
use brokk_bifrost_analysis::analyzer::{CodeUnit, IAnalyzer, ProjectFile, Range};
use brokk_bifrost_core::cancellation::CancellationToken;
use brokk_bifrost_core::hash::HashSet;

use super::PythonAnalyzer;

pub(super) struct WrittenCallDomain {
    pub(super) complete: bool,
    pub(super) non_invocations: HashSet<SelectedSemanticLocator>,
    pub(super) binding_sites: Vec<(ProjectFile, Range)>,
}

/// 仅排除已有语法事实确证的 ImportAlias；不排除环境、路由或目标义务。
pub(super) fn project_domains(
    python: &PythonAnalyzer,
    result: &PythonNativeReverseResult,
    cancellation: &CancellationToken,
) -> Result<BTreeMap<CodeUnit, WrittenCallDomain>> {
    let mut domains = BTreeMap::new();
    for target in &result.targets {
        let mut domain = WrittenCallDomain {
            complete: false,
            non_invocations: HashSet::default(),
            binding_sites: Vec::new(),
        };
        let mut files = BTreeMap::<_, Vec<_>>::new();
        for site in &target.sites {
            files.entry(site.path.as_str()).or_default().push(site);
        }
        for (path, sites) in files {
            let file = ProjectFile::new(python.inner.project().root(), path);
            let projection = SelectedReferenceFileProjection::new(python, python, &file, |source| {
                python.inner.source_matches_selected_native_content(&file, source)
            })?;
            let occurrences = occurrences_for_file_with_options_and_roles(
                python,
                &file,
                OccurrenceDerivationOptions::IDENTITY_ONLY,
                Some(&[OccurrenceRole::ImportAlias]),
                cancellation,
            ).map_err(|_| StoreError::new("Python 调用域的源码角色查询已取消"))?;
            if !occurrences.completeness.covers(OccurrenceRole::ImportAlias) {
                continue;
            }
            let content = ContentIdentity::hash_bytes(projection.source.as_bytes());
            let aliases = occurrences.rows.iter().filter(|row| {
                row.role == OccurrenceRole::ImportAlias
                    && row.class == OccurrenceClass::NonReference
                    && row.content_identity == content
            }).map(|row| ((row.range.start_byte, row.range.end_byte), row.range))
                .collect::<BTreeMap<_, _>>();
            for site in sites {
                if let Some(range) = aliases.get(&(site.start, site.end)) {
                    domain.non_invocations.insert(site.locator().clone());
                    domain.binding_sites.push((file.clone(), *range));
                }
            }
        }
        // 原归约器保留已 discharge 的义务身份。此处只声明较窄的消费域，
        // 不删字符串诊断，也不修改原账本或独立 Context/Target 的完整性。
        let evidence = target.reference_evidence();
        let mut stopped = || cancellation.is_cancelled() || cancellation.soft_deadline_passed();
        let binding_and_enumeration_complete = [&evidence.binding, &evidence.enumeration]
            .into_iter().all(|axis| {
                axis.completion_for_with_poll(
                    |obligation| !matches!(
                        (obligation.subject(), obligation.origin),
                        (ReverseSubject::Site(locator, _), ReverseEvidenceOrigin::Binding)
                            if domain.non_invocations.contains(locator)
                    ),
                    &mut stopped,
                ) == Some(ResolutionCompletion::Complete)
            });
        domain.complete = target.source_domain_enumerated()
            && binding_and_enumeration_complete
            && evidence.metadata.completion_with_poll(&mut stopped)
                == Some(ResolutionCompletion::Complete);
        domains.insert(target.target.clone(), domain);
    }
    Ok(domains)
}
