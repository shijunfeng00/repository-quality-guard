# Repository Quality Guard

Read `.agents/skills/repository-quality-guard/SKILL.md` before editing. Follow the project’s scope, accepted designs and test contracts.

1. Locate the existing owner and inspect relevant callers, callees and data sources. Record unresolved boundaries.
2. Confirm the baseline and expected behavior. Run the affected tests. Obtain approval before changing an existing test contract.
3. Audit the agreed scope, review the evidence and complete the report. Repeat tests and Audit after code changes.
4. Verify the same scope. Report ACCEPT, REVIEW_REQUIRED or REJECT with remaining obligations. Only ACCEPT is automatic approval.

On a fresh clone, check the managed pre-push hook. If missing, run `python .agents/skills/repository-quality-guard/scripts/git_hook_install.py .`. Never overwrite an unmanaged hook or bypass verification. Push only with authorization.
