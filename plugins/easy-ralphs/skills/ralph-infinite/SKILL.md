---
name: ralph-infinite
description: Run a non-terminal Codex feedback and improvement loop that continues after the requested work is complete and stops only on an explicit user cancellation or session interruption. Use when the user invokes $ralph-infinite or asks Codex to keep reviewing, validating, and improving work indefinitely without adding unjustified features or code.
---

# Ralph Infinite

Treat the runtime-injected Ralph task as binding. The native Stop hook, not an assistant conclusion, owns continuation.

## Each pass

1. Re-read the request, repository instructions, current diff, and prior evidence.
2. Finish any unresolved requirement before optional quality work.
3. Rotate through adversarial review, tests and edge cases, regression risk, security, relevant performance, simplification, and maintainability.
4. Make only evidence-backed changes and re-run affected verification.
5. Prefer an explicit no-change audit over speculative edits when nothing is justified.

Do not invent features, broaden product scope, repeatedly rewrite equivalent code, or manufacture work simply to keep the loop active. Once the task is complete, continue improving confidence and quality rather than increasing code volume.

Never emit the finite convergence marker. A normal final response does not terminate this mode.

To cancel deliberately, invoke `$ralph-infinite --stop` or explicitly ask to stop Ralph. A session-ending interrupt also deactivates the persisted loop state.
