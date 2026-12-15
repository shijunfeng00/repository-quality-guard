use std::collections::HashMap;

use brokk_bifrost_analysis::analyzer::IAnalyzer;
use brokk_bifrost_tools::searchtools::{
    SearchSymbolsParams, SearchSymbolsResult, UsageGraphNode, UsageGraphParams, UsageGraphResult,
    search_symbols, usage_graph,
};

#[derive(Debug, Clone)]
pub struct ApiCatalogResult {
    pub search: SearchSymbolsResult,
    pub usage_graph: UsageGraphResult,
    pub markdown: String,
}

/// Reuses Bifrost's native symbol search and usage graph; the Markdown is only
/// a documentation rendering of those results, not a second index.
pub fn build_api_catalog(
    analyzer: &dyn IAnalyzer,
    search_params: SearchSymbolsParams,
    usage_graph_params: UsageGraphParams,
) -> ApiCatalogResult {
    let search = search_symbols(analyzer, search_params);
    let usage_graph = usage_graph(analyzer, usage_graph_params);
    let markdown = render_api_catalog(&search, &usage_graph);
    ApiCatalogResult {
        search,
        usage_graph,
        markdown,
    }
}

fn markdown_cell(value: &str) -> String {
    value
        .replace('|', "\\|")
        .replace('\r', " ")
        .replace('\n', " ")
}

/// Generates a traceable API document from native Bifrost results.
///
/// Search hits are joined to usage-graph nodes by Bifrost DeclarationId, never
/// by symbol name. Search results that are not graph nodes remain in the
/// catalog and are labelled as such.
pub fn render_api_catalog(search: &SearchSymbolsResult, graph: &UsageGraphResult) -> String {
    let search_complete = !search.truncated
        && search.invalid_patterns.is_empty()
        && search.too_many_matches.is_none();
    let graph_complete = graph.complete
        && graph.withheld_references_complete
        && graph.incomplete_reasons.is_empty()
        && graph.truncated_symbols.is_empty()
        && graph.file_notes.is_empty();

    let mut nodes_by_id: HashMap<String, Vec<&UsageGraphNode>> = HashMap::new();
    for node in &graph.nodes {
        nodes_by_id
            .entry(node.id.to_string())
            .or_default()
            .push(node);
    }

    let mut outgoing: HashMap<String, (usize, usize)> = graph
        .nodes
        .iter()
        .map(|node| (node.id.to_string(), (0, 0)))
        .collect();
    let mut incoming = outgoing.clone();
    for edge in &graph.edges {
        let from = outgoing
            .get_mut(&edge.from_id.to_string())
            .expect("Bifrost usage-graph edge source must be a graph node");
        from.0 += 1;
        from.1 += if edge.proven { 1 } else { 0 };
        let to = incoming
            .get_mut(&edge.to_id.to_string())
            .expect("Bifrost usage-graph edge target must be a graph node");
        to.0 += 1;
        to.1 += if edge.proven { 1 } else { 0 };
    }

    let mut markdown = String::from("# API Catalog\n\n");
    markdown.push_str(&format!(
        "- Search: {}\n- Usage graph: {}\n",
        if search_complete {
            "complete"
        } else {
            "truncated"
        },
        if graph_complete {
            "complete"
        } else {
            "incomplete"
        },
    ));
    markdown.push_str(&format!(
        "- Search files: {}\n- Search model symbols: {}\n- Graph nodes: {}\n- Graph edges: {}\n- Withheld references: {}\n",
        search.total_files,
        search.total_model_symbols,
        graph.nodes.len(),
        graph.edges.len(),
        graph.withheld_references.len(),
    ));
    markdown.push_str(&format!(
        "- Patterns: {}\n",
        markdown_cell(&search.patterns.join(", "))
    ));
    if let Some(subset) = &search.session_subset {
        markdown.push_str(&format!("- Search scope: {subset:?}\n"));
    }
    if let Some(subset) = &graph.session_subset {
        markdown.push_str(&format!("- Graph scope: {subset:?}\n"));
    }
    if !search.invalid_patterns.is_empty() {
        markdown.push_str(&format!(
            "- Invalid search patterns: {}\n",
            markdown_cell(&search.invalid_patterns.join(", "))
        ));
    }
    if let Some(too_many) = &search.too_many_matches {
        markdown.push_str(&format!(
            "- Search candidate cap: {} candidates exceeded cap {}\n",
            too_many.total_candidates, too_many.cap
        ));
    }
    if let Some(note) = &search.note {
        markdown.push_str(&format!("- Search note: {}\n", markdown_cell(note)));
    }
    if !graph.incomplete_reasons.is_empty() {
        markdown.push_str(&format!(
            "- Graph incomplete reasons: {}\n",
            markdown_cell(&format!("{:?}", graph.incomplete_reasons))
        ));
    }
    if !graph.truncated_symbols.is_empty() {
        markdown.push_str(&format!(
            "- Truncated graph symbols: {}\n",
            graph.truncated_symbols.len()
        ));
    }
    if !graph.file_notes.is_empty() {
        markdown.push_str(&format!("- Graph file notes: {}\n", graph.file_notes.len()));
    }
    if !graph.scope_obligations.is_empty() {
        markdown.push_str(&format!(
            "- Graph scope obligations: {}\n",
            markdown_cell(&format!("{:?}", graph.scope_obligations))
        ));
    }

    markdown.push_str(
        "\n| Kind | Symbol | Signature | Bifrost DeclarationId | Source | Name range (bytes) | Usage graph |\n|---|---|---|---|---|---|---|\n",
    );

    for file in &search.files {
        for (kind, hits) in [
            ("class", &file.classes),
            ("function", &file.functions),
            ("field", &file.fields),
            ("module", &file.modules),
            ("macro", &file.macros),
        ] {
            for hit in hits {
                let id = &hit.declaration_id;
                let graph_status = match nodes_by_id.get(id) {
                    None => "not-in-usage-graph".to_owned(),
                    Some(nodes) if nodes.len() != 1 => {
                        format!("ambiguous-id-matches={}", nodes.len())
                    }
                    Some(nodes) => {
                        let node = nodes[0];
                        let path_status = if node.path == file.path {
                            ""
                        } else {
                            "; identity-path-mismatch"
                        };
                        let out = *outgoing
                            .get(id)
                            .expect("matched Bifrost graph node has outgoing counter");
                        let incoming = *incoming
                            .get(id)
                            .expect("matched Bifrost graph node has incoming counter");
                        format!(
                            "{}@{}; outgoing={}/{} proven; incoming={}/{} proven{}",
                            node.kind,
                            node.start_line,
                            out.0,
                            out.1,
                            incoming.0,
                            incoming.1,
                            path_status,
                        )
                    }
                };
                markdown.push_str(&format!(
                    "| {} | {} | {} | `{}` | {}:{} | {}-{} | {} |\n",
                    kind,
                    markdown_cell(&hit.symbol),
                    markdown_cell(&hit.signature),
                    id,
                    markdown_cell(&file.path),
                    hit.line,
                    hit.range.start_byte,
                    hit.range.end_byte,
                    markdown_cell(&graph_status),
                ));
            }
        }
    }

    markdown
}
