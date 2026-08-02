---
name: ralph-timed
description: Run a deadline-aware Codex feedback and improvement loop for a required duration written near the $ralph-timed invocation, then stop scheduling new passes and deny new tool calls for the remainder of the expiring turn. Use for prompts such as "$ralph-timed 45m -- fix and harden auth" or "$ralph-timed 2시간 -- 테스트 개선". An invocation without a valid duration does not activate Ralph.
---

# Ralph Timed

Treat the runtime-injected Ralph task and UTC deadline as binding. Prefer the unambiguous syntax `$ralph-timed <duration> -- <task>`.

Accepted duration examples include `30s`, `45m`, `1h 30m`, `2d`, `30분`, and `2시간`. If no valid positive duration appears before `--`, do not perform the task or emulate a loop; state that Ralph was not activated and show the valid syntax.

## Each pass

1. Check the remaining runtime budget from the injected context.
2. Finish unresolved requirements before optional quality work.
3. Choose a bounded action likely to finish before the deadline.
4. Verify changes and inspect the result.
5. After functional completion, rotate through adversarial review, tests, regression risk, security, relevant performance, simplification, and maintainability.

Do not invent features, broaden scope, or churn code to consume time. A no-change evidence pass is valid. Do not begin a long operation when the remaining budget is clearly insufficient.

The Python runtime stops continuation at the scheduling deadline and denies new supported local tool calls for the remainder of the expiring turn. A later normal user turn is not blocked. Do not start hosted tools near or after the deadline: Codex does not expose hosted tools to `PreToolUse`. The runtime cannot preempt model generation, a hosted tool, or a local tool that was already running when the deadline arrived.

To cancel before the deadline, send `ralph-stop` as a standalone user message.
