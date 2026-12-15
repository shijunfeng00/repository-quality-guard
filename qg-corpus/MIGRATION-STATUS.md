# TG01 — Test Migration Status

> Historical r21 migration record below. It is not the current execution status. The canonical integration is `develop/v0.22.7`; see root `HANDOFF.md` and `maintainer/development/DAG-CHECKLIST.md`. As of 2026-12-08, the latest TG01 source is integrated, the official rqgtest 0.3.2 runtime is available, and the active Corpus has 141 projects / 175 source files after adding 14 QG210 regressions. The current Python language Case passes all 103 projects. Prior nine-language acceptance and the still-unexecuted C++/new Graph boundaries are recorded in HANDOFF; old environment statements below must not block current work or substitute for node acceptance.

Current source baseline: `032d3f81957a2f7b61f902c8569bb2662fd5a3cf` (`wip/tg01-qg-corpus-migration`, r21 bundle).

## Acceptance boundary

TG01 completes the **test migration and ownership cleanup**. It does not require every QG behavior assertion to pass against the current production implementation. A migrated Case may expose a genuine production defect; that is recorded as an expected behavioral mismatch and repaired in a later, separately tracked production-fix workflow. A test execution/protocol failure, invalid Oracle, missing source, or missing owner is not an expected QG mismatch and does block migration acceptance.

The following are distinct outcomes:

- **Migration complete**: the source, independent Oracle, language/owner, public entrypoint, and RQGTest Case are in place and executable.
- **Behavior PASS**: production Finding behavior matches the independent Oracle.
- **Behavior mismatch**: the test ran correctly but production behavior differs from the Oracle; keep the test and record the defect for later repair.
- **Execution blocked / invalid**: the test did not provide a trustworthy observation; this is not a behavior mismatch and is not migration-complete.

Do not modify RQGTest 0.3.2 unless a reproducible defect in its own contract is first presented for approval. Do not alter Oracles to match current scanner output. Do not bypass QG990; apply the release seal once at final migration release.

## r21 baseline facts

- 10 language-level `TestCase` classes exist in `tests/test_qg_corpus.py`.
- 10 language manifests contain 127 projects: C 2, C++ 2, CSS 2, Go 2, HTML 2, Java 2, JavaScript 10, Python 89, Rust 2, TypeScript 14.
- All 127 manifest projects have a source tree and an `expected.json`; the initial static check found no duplicate IDs, missing paths, orphan project directories, invalid JSON, or overlapping `present`/`absent` rule lists.
- The 127 projects currently contain 161 source files.
- `rqg/graph/tests/` currently contains Graph-owned Rust tests; RQGTest remains an external dependency.

## Source identity hardening completed on this work branch

Every project record in all 10 manifests now carries a `source_sha256` map keyed by corpus-relative source path. `test_support.qg_corpus_support` verifies that the declared file set exactly matches the source tree and checks every SHA-256 before materializing a project for Audit. This binds each independent Oracle to fixed source bytes without using the QG990 release seal.

Static verification performed after this change:

- 127/127 projects and 161/161 source files matched their manifest hashes.
- `python -m compileall -q scripts runtime/src test_support tests`: PASS.
- `git diff --check`: PASS.

No QG behavior scan has been claimed as PASS in this work session.

## Recovered legacy inventory and unresolved ownership

The r21 history contains commit `4a7edc8` deleting all 152 legacy `tests/test_*.py` files. The pre-deletion ownership inventory was recovered from commit `8310537e7ccd1ee25ab2f058e8b493eff0c817f9` and preserved as `legacy-test-disposition.json`.

Initial inventory: 152 test files, 388 TestCase classes, 98 JSON case files, 1,600 JSON records, 817 QG-candidate records (673 with embedded source; 144 without), and 16 Graph-native test files.

The 152-file ownership plan contained these actions. The original `GRAPH_BOUNDARY` bucket is only a boundary signal, not a final repository owner; it must be reclassified using the locked ARCH ownership (Graph CLI protocol vs Bifrost algorithms vs RQG public integration):

| Prior disposition | Files | r21 destination evidence |
|---|---:|---|
| Reclassify legacy Graph-boundary tests | 53 | Historical `GRAPH_BOUNDARY` label does not distinguish Graph CLI, Bifrost semantic algorithms, and RQG public integration; no blanket transfer is claimed |
| Keep public QG/workflow contracts | 37 | Not present in the current RQG test tree; disposition requires explicit retain/migrate/delete decision |
| Split mixed Graph/QG contracts | 20 | Not verified as fully split and delivered to both owners |
| Migrate source/Oracle or delete internal assertions | 10 | Must map retained behavior to active Corpus or record a reasoned retirement |
| Migrate to Python QG Corpus | 9 | Must map each legacy class to active projects/Oracle or document retirement |
| Rewrite as public Profile contracts | 4 | Not present in current test tree |
| Rewrite as public Report contracts | 3 | Not present in current test tree |
| Remaining owner decisions / transfers / workflow / toolchain / multi-language items | 16 | Must be closed individually in the ledger |

The action counts sum to 152. `legacy-test-disposition.json` retains the original per-file target/action and marks every item as destination-unverified. A deleted source test is not itself evidence that its behavior was migrated or intentionally retired.

## Current blockers and non-blockers

- **Not a blocker for migration authoring**: production QG rules that fail to match their Oracle. Preserve those tests and record the mismatch for later production repair.
- **Final release-only**: QG990 release seal. Do not update or bypass it during migration authoring.
- **Current execution environment limitation**: the r21 Bundle does not include the locked RQGTest wheel; this container has no `rqgtest` installation and cannot reach PyPI/GitHub to restore it. This prevents an actual RQGTest run here, but does not invalidate static source/manifest verification. The locked wheel identity remains in `runtime/dependencies.lock.json`.
- **Migration blockers**: unresolved legacy ownership/destination, missing public contracts that are still in scope, missing or unbound source/Oracle, or a Case that cannot be executed by the designated owner runner.

## Next migration work

1. Reclassify the 53 legacy Graph-boundary files by actual imports and observable contract. Graph CLI protocol tests belong to `rqg/graph/tests/`; Bifrost semantic/analysis tests belong to `rqg-bifrost`; RQG public integration remains in RQG only if it asserts final public behavior. Retire superseded internal implementation tests with an explicit rationale. Do not blanket-transfer all 53 to Graph CLI.
2. Close the 20 mixed contracts by separating final QG Finding assertions from Graph edge/evidence assertions and verifying both destinations.
3. Map the 9 Python QG migration files, 10 source/Oracle migration files, and the multi-language contract to active Corpus projects; add only missing behavior cases, not internal-helper tests.
4. Decide each public Report/Profile/Workflow/Toolchain/Release contract according to the user's scope: retain as a public contract in its owning suite, or explicitly retire if it is not a QG behavior requirement. Do not rebuild a broad RQG internal unit-test suite.
5. Reconcile the historical JSON candidate inventory against the 127 active projects. Preserve TP/TN/UNKNOWN distinctions; do not promote unresolved or unsupported cases to TN.
6. Once all in-scope migration and ownership rows are closed, install/restore the exact locked RQGTest 0.3.2 wheel, run the designated owner suites, then perform the single final QG990/Audit/Verify/release-seal pass.

TG01 is **not yet 100%**. The current active Corpus structure is in place, but the legacy ownership ledger and destination verification are not closed. This is a migration-status statement, not a claim that production QG behavior must already pass.
