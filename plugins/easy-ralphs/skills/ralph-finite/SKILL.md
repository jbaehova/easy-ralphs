---
name: ralph-finite
description: Run a bounded, evidence-gated Codex work loop that implements the user's task, verifies it, performs adversarial review, and ends as completed, blocked, failed, exhausted, or cancelled. Use when the user invokes $ralph-finite or asks Codex to keep working until a task is implemented, tested, reviewed, and either converges or reaches a finite terminal outcome.
---

# Ralph Finite

Treat the runtime-injected Ralph task and pass budget as binding. Work autonomously until the native Stop hook accepts convergence or ends the run with a distinct non-success outcome.

## Each pass

1. Re-read the request, repository instructions, current diff, and prior evidence.
2. Select the highest-value unresolved requirement, defect, or verification gap.
3. Make the smallest justified change. Do not expand scope or invent features.
4. Run the strongest relevant tests, lint, build, type checks, or direct inspection available.
5. Review for regressions, edge cases, security, needless complexity, and maintainability.

After implementation is functionally complete, continue with adversarial review and improvement passes. A no-change pass is correct when evidence shows that no edit is justified.

## Evaluation contract

You are the semantic evaluator. Tests, builds, lint, type checks, searches, and inspections are evidence; they do not decide whether the whole task is complete. Judge the original requirements, the actual tool outcomes, unresolved risks, and whether another material improvement is justified.

Emit the following marker exactly once and only when every boolean is honestly true. Cite concrete tool outcomes in `evidence`. The runtime requires a fresh recognized audit tool receipt in each convergence pass, but it deliberately does not infer success from Codex's model-facing tool-response shape:

```text
<ralph-finite-status>{"outcome":"completed","requirements_met":true,"verification_passed":true,"no_material_improvements":true,"summary":"brief result","evidence":["specific check and outcome"]}</ralph-finite-status>
```

The runtime requires the same workspace fingerprint to pass two consecutive convergence audits and fresh observed audit activity between them. If the final audit changes files or exposes uncertainty, re-run verification and establish convergence again.

If an external dependency or missing user decision makes progress impossible, stop honestly with `blocked` and at least one false boolean:

```text
<ralph-finite-status>{"outcome":"blocked","requirements_met":false,"verification_passed":false,"no_material_improvements":false,"summary":"what blocks completion","evidence":["specific blocker or failed check"]}</ralph-finite-status>
```

Use `failed` with the same shape only for an irrecoverable failure under the task's constraints. A normal failing test is work to fix, not a terminal failure. Do not emit any marker while useful in-scope progress remains.

The runtime ends an unconverged run as `exhausted` when the injected pass budget is consumed. Never describe `blocked`, `failed`, or `exhausted` as completed.

Do not claim convergence because tests alone pass when they do not cover the whole request. Do not stop merely because an implementation pass finished; the Stop hook owns termination.

To cancel deliberately, send `ralph-stop` as a standalone user message.
