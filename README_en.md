# Repository Quality Guard

[![Version](https://img.shields.io/github/v/tag/shijunfeng00/repository-quality-guard?label=version&sort=semver)](https://github.com/shijunfeng00/repository-quality-guard/tags)
[![Agent Skill](https://img.shields.io/badge/Agent-Skill-7654b6)](SKILL.md)
[![QG Rules](https://img.shields.io/badge/QG-Rules-167469)](references/RULES.md)
[![License](https://img.shields.io/badge/License-Apache--2.0-274e70)](LICENSE)

[简体中文](README.md) · [Agent guide](SKILL.md) · [Development guide](references/DEVELOP_GUIDE.md) · [Audit rules](references/RULES.md)

**Don’t let unrelated changes hide in thousands of lines of `git diff`.**

RQG uses executable rules to guide **how a coding agent develops and delivers a change**. The agent first studies the project and looks for existing implementations. It must disclose what changed, explain why, test real behavior and provide evidence that reviewers can check again later.

After a knowledge base upgrade, search raises `KeyError: chunk_id`. An agent adds a guard.

```python
chunk_id = hit.get("chunk_id")
if not chunk_id:
    continue
```

**The error disappears. So do the results.** If an upstream change leaves a required field out of every hit, users see “no matches” while the endpoint still returns HTTP 200.

Repository Quality Guard (RQG) is a cross-language code quality audit skill for coding agents. It combines API search, static call graphs, behavior tests and Git diff review to uncover fixes that hide failures.

| Common pitfall | What the agent should check |
| --- | --- |
| Guessing upstream behavior | Trace the field from the writer through the query projection to the reader. Where did it disappear? Who guarantees its presence? |
| Excessive defensive checks | Where is external input validated? Which checks still serve a purpose after that boundary? |
| Silent fallbacks | Can callers distinguish malformed results from a genuine empty search? Which test catches a dropped batch? |
| Redundant code | Does a shared parser already exist? Could another compatibility branch give different answers for the same input? |
| Tests tied to implementation details | A search refactor switches to batch parsing. The results, their order and error behavior stay the same. Why does deleting one private helper break the tests? |

**RQG also audits the tests.** A test that reads the search function’s source and looks for `_parse_hit` can pass even when every result disappears. The [rqgtest protocol](references/TEST.md) calls for independent expectations. Given known matches, check the IDs and order actually returned. RQG can flag some tests that judge correctness by inspecting source code and comparators that ignore the actual output.

## Install

Run this at the project root and select a project-level installation.

```sh
npx skills add shijunfeng00/repository-quality-guard
```

You can also ask your agent directly.

> Install RQG in this project, initialize the call graph and enable and verify the Git push gate. Preserve any existing push hook and tell me about it.

`skills add` only copies the skill. The agent follows [SKILL.md](SKILL.md) to deploy it and check the gate. The installer downloads missing dependencies. The first Graph build can take tens of minutes.

### Install from a Git clone

Run these commands from the RQG checkout on Linux or WSL2.

```sh
python3 scripts/quality_guard.py install
python3 scripts/quality_guard.py graph stats --repo /path/to/project
```

Complete installation before running Graph, API, or Audit. Installation prepares the Tree-sitter grammars and other missing dependencies. Use `rqg install` when the command is already on PATH. New builds default to Release with Fat LTO. Use `--build_type=thin-lto` or `--build_type=debug` for a faster install. Rerun the installer after updating the checkout to reuse Graph when the native inputs still match. `rqg-bootstrap --github <deployment-dir>` follows HEAD on the remote default branch. Use `--tag vX.Y.Z` to pin a release.

## Commands

Run these from the target project. Use `rqg COMMAND --help` for options.

| Command | Purpose |
| --- | --- |
| `rqg install` | Prepare dependencies and Graph. Rerun after updating the checkout. |
| `rqg api search order` | Find reusable APIs. Use `rqg api build` to export the index. |
| `rqg graph stats` | View graph statistics. Use `show` for callers and callees, `path` for call paths, `variable` for value origins and `contract` for contracts. |
| `rqg test --list` | List tests. Use `--file` to select a test file. |
| `rqg audit --diff-base BASE` | Audit the change and generate its report. |
| `rqg rule QG195` | Look up a rule and its remediation guidance. |
| `rqg verify --diff-base BASE` | Verify the source and report against the same scope. |

## Severity and gate decisions

`critical`, `error`, `warning` and `info` describe finding severity. A Profile can change the effective level. The report retains the original level, policy source and baseline relationship. Rule evidence or the Profile's BLOCKER policy can establish an absolute block. Severity alone does not determine the final decision.

Audit produces a static result and a report for review. Verify determines the final ACCEPT, REVIEW_REQUIRED or REJECT result, with exit codes 0, 5 and 1. Report contract errors return 3. Execution and argument errors return 2. The managed push hook permits REVIEW_REQUIRED with a notice and blocks other failures.

JSON distinguishes PENDING, INVALID, PASS, REVIEW_REQUIRED and REJECT in `review`, and PENDING_COMPLETION, INVALID and VALID in `report_status`. `final` is null until the final decision is reached.

Execution and analysis coverage are recorded separately. A compiler failure, budget interruption or unmeasured coverage cannot establish zero violations. Use `rqg audit --json-output audit.json` or `rqg verify --json-output verify.json` to inspect decision reasons, Profile source, coverage and review status. Use the same scope and Profile for both commands. On scan failure or interruption, use the exit code and terminal diagnostics. Batch JSON preserves each target's execution status.

## Customize a QG Profile

Copy the [example Profile](profiles/qg-example-profile/README.md). Use your project's `profile.json` to set rule levels, enable or disable rules, set path policy and define commit conventions. Use a trusted `extension.py` for project-specific checks.

```sh
rqg audit --staged --profile ./quality/profile
rqg verify --staged --profile ./quality/profile
```

Use the same Profile for Audit and Verify. To select it at deployment, pass the directory to `runtime/deploy.py --profile`.

## From request to review

Try giving your agent this task.

> Use RQG to investigate missing search results. Preserve existing tests and check valid hits, genuine empty results and hits missing a required field.

![Search for reusable APIs and trace impact with Graph before editing, recheck callers and test while developing, then audit and verify. If rejected, correct the implementation or evidence and verify again.](assets/workflow-en.svg)

**Before editing**, you specify when a missing field is valid. The agent uses `rqg api search` to find existing parsers , `rqg graph show` to inspect callers and callees, and `rqg graph variable` to trace the field origin, checking external or dynamic behavior against source, samples and runtime tests.

**During development**, if the query projection dropped a required field, the agent fixes the projection, checks result counts and IDs against known hits, then rechecks other callers with Graph and tests them. If the contract allows omissions, the agent follows the agreed behavior for those cases.

## One shared report for reviewers, agents and RQG

- **RQG** creates `代码质量审计报告.md` during Audit with changes against the Git baseline, source fingerprints and open review items. Verify reads the same report to check the source, evidence and outstanding items.
- **The coding agent** fills in the rationale, reuse decisions and affected callers, with source locations, test commands and observed results.
- **The human reviewer** checks scope, weighs remaining risks and decides whether to accept compatibility changes.

For the search bug above, the report should show where `chunk_id` disappeared, why the agent changed the projection and which test proves valid results are preserved.

## REJECT blocks a Git push

With the managed `pre-push` hook enabled, local commits still work. On `git push`, the hook checks tracked changes and the index, requires the current HEAD and checks commit authors against project policy. It reruns Verify against the push baseline and reads `代码质量审计报告.md` at the project root.

| Verify result | Push | Next step |
| --- | --- | --- |
| **ACCEPT** | Allowed | Deliver the change, test results and report. |
| **REVIEW_REQUIRED** | Allowed with a notice | A reviewer decides on risk and compatibility. Push permission does not approve a merge. |
| **REJECT** | **Blocked** | Fix the code, retest and audit again. If only evidence is missing and sources are unchanged, complete the report. Verify again. |
| Missing or stale report, validation error | **Blocked** | Check the report, baseline and environment before retrying. |

**Editing a sealed rule file or `SKILL.md` invalidates its recorded digest.** The integrity gate reports `QG990` and blocks the push. Local hooks rely on a trusted environment. For team-wide enforcement, require independent CI checks on protected branches.

## Language support

Python · JavaScript · TypeScript · Java · Go · Rust · C · C++ · CSS · HTML
