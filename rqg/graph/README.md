# RQG Graph CLI

## Shared model activation and provider identity

All Graph workspace entrypoints activate the selected **installed** Python semantic packs through the same Bifrost owner before answering. No pack installation, toolchain execution, or model generation is performed. The existing catalog owner opens its catalog in `ReadWrite` mode to maintain activation state and leases; this is not a read-only catalog operation. A workspace without a catalog retains open external evidence. If a catalog or selection disappears after publishing Python proof, the old native publication is invalidated and the query is rejected. Invalid configuration or failed activation also evicts the session workspace. A successful GenericModel/declaration-only publication remains usable without a Python runtime provider. Sessions compare the analyzer configuration and normalized packs configuration before reusing a workspace, and revalidate installed model/runtime inputs on every request.

`ProviderRun.semantic_model_sha256` is an additive optional field derived from the actual native active-model-set identity and the stable Python runtime publication evidence digest. It participates in `ProviderRun.sha256`; it does not replace `runtime_digest`, whose meaning remains an actual runtime artifact digest. Older records may omit the field. Python consumers preserve and validate it without computing a second model identity. A session refuses to mix changed model contexts, just as it refuses changed source snapshots; restart the session after changing an activated model or runtime context.

The persistent Audit fingerprint revalidates this native identity before reusing a report when an explicit packs document, native cache override, or default catalog location is present. Default catalog presence follows the primary repository/shared-worktree location published by Bifrost; Python only uses it as a conservative probe before querying the native owner. It does not compute catalog or runtime identities. Failed revalidation refuses the old cached result. Projects with no such native model input avoid an additional Graph process.

This activation receipt proves neither Task scheduling nor coroutine completion. Async helper rules separately consume exact deferred-result construction/await/argument/return observations, and require a native scheduling receipt before applying an independent Task boundary.

`native_semantics.procedures[].deferred_task_activations` is an additive projection of Bifrost Flow's query-local receipt composer. It joins a resolver-authenticated CPython stdlib selection, an applicable activated `TaskSpawn` summary, the existing exact formal-argument binding, and an exhaustive async-construction dispatch through native local alias witnesses. It does not recognize API names or run a scheduler. Each receipt is conditional on `IF_EXACT_SCHEDULER_CALL_RETURNS_NORMALLY` and explicitly retains the reviewed model premise `ACTIVATED_REVIEWED_DEFAULT_EVENT_LOOP`. The initial domain accepts only the TaskSpawn payload formal; any additional written formal, including an explicit loop, remains open. Body entry, completion, cancellation and exclusion of arbitrary runtime modification remain `UNKNOWN`. An empty `witnessed_instances_only` inventory never proves that no task exists. The receipt retains the exact source/scope, model content/manifest/configuration and provider model digest. QG001, QG013 and QG168 consume that same receipt to recognize an independent Task boundary; direct await, construction and ordinary argument delivery keep their existing helper classification.

## Native evidence projection (additive; build and acceptance pending)

`calls` retains `binding_evidence` and `proof_authority` per call, plus `target_coverage` and `return_sources` with source snapshot checks. Existing proof/diagnostics remain independent from return coverage. `flow-state --include-semantic` opts into existing Bifrost binding events/relations/axes and semantic procedure identities (including lexical parents), dispatch, call binding ports, captures, execution events, gaps, and a bounded diagnostic IR. It uses existing native APIs and one bounded semantic budget for candidate queries per file. The default query does not perform those additional oracle queries. Structured rows preserve original outcome and coverage; diagnostic IR is not a machine proof. The Python `query_graph(..., include_semantic=True)` consumer exposes the same scoped evidence; neither a materialized file nor a legacy call record establishes global completeness.

`rqg-graph` exposes the language-neutral Bifrost facts consumed by RQG. The CLI writes one JSON document to stdout and progress to stderr.


The installer reconstructs Bifrost from its pinned upstream commit in a temporary workspace. See [UPSTREAM.md](UPSTREAM.md) for inputs and manual builds. The installed runtime uses the compiled `rqg-graph` executable.

## Declarations

```bash
rqg-graph declarations --repo /path/to/source --format json
rqg-graph declarations --repo /path/to/source --pretty
```

The document schema is `rqg.graph.declarations.v1`. It includes the pinned Bifrost version and commit, workspace coverage counts, per-file status, declaration facts, and file-enumeration omissions. Each declaration retains the native declaration ID, kind, name, qualified-name string and segments, signature, language, relative source path, primary source range, all available source ranges, and synthetic status.

## References

Use the declaration ID and relative source path returned by `declarations` for an exact target:

```bash
rqg-graph references --repo /path/to/source \
  --target-id 'decl:v1:...' --file src/module.py \
  --max-files 1000 --max-usages 1000 --format json
```

An exact qualified-name selector is also supported; it can return multiple overloads:

```bash
rqg-graph references --repo /path/to/source --target-fqn 'package.module.function'
```

The document schema is `rqg.graph.references.v1`. It preserves target identities, proven and unproven hits, usage kind, known and undecided reference-kind facets, source byte offsets and line, enclosing declaration identity, candidate-file coverage, truncation state, diagnostics, and a `ProviderRun` containing Bifrost identity, store mode, query scope, budget, termination, and digest. `--target-id` requires `--file` so exact identity resolution remains bounded to the declaration's source file; the CLI does not scan the entire workspace to rediscover an ID.

`proof_authority` distinguishes native proof from legacy evidence. `unproven_hits` and `unproven_total` remain separate from proven hits; the total may exceed the retained sample. Budget exhaustion, incomplete provider results, graph failures, unsupported files, partial parses, and project-enumeration omissions remain explicit in status and diagnostics. Panics from Bifrost worker threads are captured in `provider_panics`, downgrade workspace status to `partial`, and set `ProviderRun.termination` to `partial`; one concise diagnostic is written to stderr. Set `RQG_GRAPH_BACKTRACE=1` to also emit the Rust backtrace.

## Imports

```bash
rqg-graph imports --repo /path/to/source --format json
rqg-graph imports --repo /path/to/source --file src/module.py --pretty
```

The document schema is `rqg.graph.imports.v1`. Structured rows preserve Bifrost import path kind and segments, original statement, alias, wildcard/global flags, source anchor, binder range, and source SHA256. Workspace-file targets are emitted only when the native import provider returns them. A missing workspace target is `not_resolved_to_workspace` with `classification=unknown`: the generic Bifrost import API does not prove whether the dependency is external or unresolved. Provider target-resolution gaps remain `unsupported`. When structured import facts are unavailable, the CLI retains Bifrost raw import statements with an explicitly partial result rather than parsing the language independently. Each document includes `SourceSnapshot` and `ProviderRun` identity.

## Exports

```bash
rqg-graph exports --repo /path/to/source --format json
rqg-graph exports --repo /path/to/source --file src/index.ts --pretty
```

The document schema is `rqg.graph.exports.v1`. It consumes `FactsAdapter::exports` and Bifrost materialization rows directly. Each export retains its content identity, optional native source-fact node, exact source range, export form, exported name, optional native target declaration, and optional source-backed local binding evidence (including Python `__all__`). Export facts are not inferred from imports. Completeness is reported for the `exports` materialization axis per file; unsupported axes and dynamic export surfaces remain explicit. Each document includes `SourceSnapshot` and `ProviderRun` identity.

## Calls

Query call relations in either direction from an exact Bifrost declaration:

```bash
rqg-graph calls --repo /path/to/source \
  --direction outgoing --target-fqn 'package.module.caller' --max-sites 1000
rqg-graph calls --repo /path/to/source \
  --direction incoming --target-id 'decl:v1:...' --file src/module.py \
  --max-files 1000 --max-sites 1000 --pretty
```

The document schema is `rqg.graph.calls.v1`. Each callsite retains the caller and callee declaration records, native declaration IDs, call and callee ranges, call syntax kind, proof tier, receiver range, argument/formal bindings, and source-file SHA256. External terminal sites and Bifrost diagnostics remain separate. `proof=proven` records the provider's call-relation proof tier; it is not an `EXACT` dispatch label. Unproven candidates remain unproven. `proof_authority` distinguishes native from legacy evidence, and incoming `caller_inventory` is reported independently as complete, incomplete, or unknown. An unknown/incomplete caller inventory, budget exhaustion, provider diagnostic/panic, unsupported file, partial parse, or file-enumeration omission makes the query partial. Every document includes `SourceSnapshot` and `ProviderRun` identity.

`--target-id` requires `--file`; `--target-fqn` may resolve multiple overload declarations. `--direction outgoing` queries callees of the selected caller and uses a one-file caller scope; `--direction incoming` queries callers of the selected callee and accepts `--max-files`. `--max-sites` bounds retained call relation sites/candidates.

## Inheritance and method families

Query direct type ancestry/descendancy or a member's override/implementation family:

```bash
rqg-graph inheritance --repo /path/to/source \
  --direction ancestors --target-fqn 'package.Child' --pretty
rqg-graph inheritance --repo /path/to/source \
  --direction descendants --target-id 'decl:v1:...' --file src/Base.java
rqg-graph inheritance --repo /path/to/source \
  --direction member-family --target-fqn 'package.Child.run' --format json
```

The document schema is `rqg.graph.inheritance.v1`. `ancestors` and `descendants` call Bifrost's native type-hierarchy provider and retain definite declaration edges, ambiguous candidate groups, and open reasons separately. `member-family` calls Bifrost's native member-family provider and retains the measured language capability, `proven`/`no_family`/`incomplete`/`unsupported` outcome, ancestor and descendant completeness, typed `overrides`/`implements`/inverse edges, owning type, hierarchy depth, structural uniqueness, unread ancestors, and family roots. A language without a provider is explicitly `unsupported`; it is not reported as an empty complete family. Every result retains native declaration identities/source ranges plus `SourceSnapshot` and `ProviderRun`.

`--target-id` requires `--file`; `--target-fqn` can resolve multiple overload declarations. Type hierarchy and member-family relations are separate query directions and are never inferred from one another.

## Flow state: object identity and property paths

```bash
rqg-graph flow-state --repo /path/to/source --file src/model.py --format json
```

The document schema is `rqg.graph.flow_state.v1`. It projects Bifrost-native property establish/kill/read events, allocation-rooted local alias closures, property reaching/dominance relations, and source-anchored `property_path_proofs`. Each proof is a native relation certificate (not a reconstructed concrete node-by-node trace) joining its source and target event IDs to exact point IDs, source ranges, and per-file SHA256 values from the same `SourceSnapshot`.

`reaching` means a store can reach a read along a represented CFG path; it is not an all-path guarantee. `dominates` means the source event's CFG point dominates the read point; it does not by itself prove the stored value survives. `claim_level=must_dominate` is emitted only when the native dominance relation is exact and its property-dominance axis is complete. An exact relation with an open axis is labelled `exact_open_coverage` and scoped to the retained CFG; `may` rows remain candidates. The CLI does not infer object identity from source variable spelling or presentation `base_value_id`: property identity comes from Bifrost's structured property location. Unsupported, dynamic, exceptional, cancelled, or otherwise incomplete regions remain `partial`/`unknown` with blocking reasons.

## Coverage and source coordinates

Workspace and per-file status values are:

- `complete`: every listed file was analyzed with complete parse coverage.
- `partial`: the command's required fact axis is incomplete, an import target remains UNKNOWN, an export axis is unsupported/dynamic, a file is unsupported, a provider fails, or file enumeration reports omissions.
- `unsupported`: the file has no registered Bifrost analyzer or the command's native facts are unavailable for that file.

References results also become `partial` when workspace coverage has unsupported/partial files or omissions, even if the reference engine itself completed its bounded query. Imports and exports report their own native fact and per-axis completeness; neither treats an unsupported or unknown result as an empty successful answer.

Source ranges are emitted unchanged from Bifrost. Byte offsets are half-open; line and byte coordinate conventions remain those of the native Bifrost range or usage hit and are not normalized by RQG.
