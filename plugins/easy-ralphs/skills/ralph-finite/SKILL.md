---
name: ralph-finite
description: Run a persistent, evidence-gated Codex work loop that implements the user's task, verifies it, performs adversarial review and justified improvements, and stops only after two consecutive convergence passes. Use when the user invokes $ralph-finite or asks Codex to keep working until a task is completely implemented, tested, reviewed, and no material improvement remains.
---

# Ralph Finite

Treat the runtime-injected Ralph task as binding. Work autonomously in bounded passes until the native Stop hook accepts convergence.

## Each pass

1. Re-read the request, repository instructions, current diff, and prior evidence.
2. Select the highest-value unresolved requirement, defect, or verification gap.
3. Make the smallest justified change. Do not expand scope or invent features.
4. Run the strongest relevant tests, lint, build, type checks, or direct inspection available.
5. Review for regressions, edge cases, security, needless complexity, and maintainability.

After implementation is functionally complete, continue with adversarial review and improvement passes. A no-change pass is correct when evidence shows that no edit is justified.

## Convergence contract

Emit the following marker exactly once and only when every boolean is honestly true. Cite concrete checks in `evidence`; the runtime also requires an observed, successful, recognized verification or inspection tool call in each convergence pass. Failed commands, unrelated shell calls, and masked exit failures do not count:

```text
<ralph-finite-status>{"requirements_met":true,"verification_passed":true,"no_material_improvements":true,"summary":"brief result","evidence":["specific check and outcome"]}</ralph-finite-status>
```

The runtime requires the same workspace fingerprint to pass two consecutive convergence audits and requires fresh observed audit evidence between them. If the final audit changes files or exposes uncertainty, re-run verification and establish convergence again.

Do not claim convergence because tests alone pass when they do not cover the whole request. Do not stop merely because an implementation pass finished; the Stop hook owns termination.

To cancel deliberately, invoke `$ralph-finite --stop` or explicitly ask to stop Ralph.
