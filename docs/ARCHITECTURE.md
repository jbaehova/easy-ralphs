# Architecture

## Runtime flow

```text
User prompt beginning with an explicit $ralph-* invocation
              │
              ▼
UserPromptSubmit
  - parse mode and duration
  - persist session state under PLUGIN_DATA
  - inject the binding task and mode contract
              │
              ▼
Codex model/tool pass
  ├── PreToolUse: deny supported local tools after a timed deadline
  └── PostToolUse: record finite audit receipts and detect deadline overrun
              │
              ▼
Stop
  ├── finite: evaluate evidence and convergence
  ├── infinite: always request another bounded pass
  └── timed: continue before the deadline, finish after it
              │
              └── decision:block creates another prompt in the same Codex turn
```

The Python runtime never starts another `codex exec` process. Stop continuation preserves the current conversation, workspace, permission mode, and Codex policy.

Installed plugin skills are namespaced by Codex as `easy-ralphs:ralph-*`. The hook parser accepts both namespaced tokens and the requested short `$ralph-*` forms.

Activation requires the first non-empty line to begin with a plain skill token or its serialized Codex skill-chip link, followed by the mode arguments and a same-line `--` delimiter. Tokens in prose, tables, inline code, or fenced examples do not activate Ralph. Send `ralph-stop` by itself to cancel an active loop.

## Hook responsibilities

| Hook | Responsibility |
|---|---|
| `UserPromptSubmit` | Detect explicit skill invocations, initialize mode/deadline state, process exact cancellation requests, and inject context. |
| `SessionStart` | Restore active state after startup, resume, clear, or compaction; reconcile interrupt tombstones; expire inactive timed runs. |
| `SessionEnd` | Persist an interrupt tombstone immediately and mark active state interrupted when the state lock is available. |
| `PreToolUse` | Deny supported local tool calls after a timed deadline. |
| `PostToolUse` | Record privacy-preserving evidence metadata and identify deadlines crossed by running tools. |
| `Stop` | Apply the mode-specific continuation or termination policy. |

## Same-turn Stop continuation

Codex executes repeated Stop continuations inside one logical turn. The first Stop input normally has `stop_hook_active=false`; later Stop inputs created by a blocking Stop decision have `stop_hook_active=true` and retain the same `turn_id`.

Ralph intentionally does not deduplicate those calls. Infinite and pre-deadline timed modes must block every valid Stop attempt. Finite mode uses each Stop attempt as the end of a distinct implementation or audit pass. `turn_id` and `stop_hook_active` are retained only as diagnostics in state.

## State storage and interruption

Codex supplies two plugin paths:

- `$PLUGIN_ROOT`: the installed plugin root, treated as read-only
- `$PLUGIN_DATA`: the writable state root for this installed plugin

The runtime stores:

```text
$PLUGIN_DATA/
├── sessions/<sha256(session_id)>.json
├── locks/<sha256(session_id)>.lock
├── interrupts/<sha256(session_id)>.interrupt
├── events.jsonl
└── events.jsonl.1
```

Session IDs never appear directly in filenames. State writes use a temporary file, `fsync`, and `os.replace`. Per-session lock files prevent lost updates.

`SessionEnd` has a maximum three-second hook window and may race with a long finite fingerprint. It therefore writes a reason-bearing interrupt tombstone without taking the session lock before attempting the normal state update. The standalone `ralph-stop` command uses the same mechanism with an `explicit-user-stop` reason. Every active entry point checks the tombstone: a later Stop or SessionStart reconciles session termination to `interrupted`, while an explicit stop reconciles to `cancelled`. A new explicit `$ralph-*` invocation clears any old tombstone and starts a new run.

The event log never stores task prompts, tool inputs, tool outputs, or transcripts. Tool evidence stores only sequence, category, tool name, timestamp, and a short response digest. Tool inputs are inspected transiently to distinguish recognized audit activity from unrelated calls. Codex documents `PostToolUse.tool_response` as model-facing output and does not guarantee a structured shell exit code, so the runtime does not pretend to judge test success from that unstable shape. Logging is best-effort and cannot cancel a continuation decision.

## Finite convergence gate

Finite mode is an eight-pass bounded state machine. The LLM is the semantic evaluator: tests and inspections provide evidence, while the model judges requirement coverage, actual outcomes, unresolved risk, and whether a material improvement remains. Successful completion uses exactly one marker of this form:

```text
<ralph-finite-status>{"outcome":"completed","requirements_met":true,"verification_passed":true,"no_material_improvements":true,"summary":"brief result","evidence":["specific check and outcome"]}</ralph-finite-status>
```

The runtime validates:

1. `outcome` is `completed`; legacy markers without `outcome` remain compatible.
2. All three convergence fields are booleans and are `true`.
3. `summary` is non-empty and at most 1,000 characters.
4. `evidence` contains between one and twenty non-empty descriptions, each at most 500 characters.
5. `PostToolUse` observed at least one recognized verification or inspection call. This is an audit receipt, not a runtime claim that the check passed.
6. A second convergence pass observes fresh audit activity.
7. The workspace fingerprint is unchanged between the two convergence candidates.

For shell calls, recognized audit activity includes test, lint, type-check, build, audit, diff-inspection, and search command families. Commands that visibly mask failure with `|| true`, unrelated commands such as `echo`, and mutation tools do not advance the audit sequence. The LLM must read the actual result and set `verification_passed` honestly; the runtime only proves that a relevant call occurred.

If the second audit changes the workspace, that new fingerprint becomes the first candidate of a new two-pass sequence. If the second marker arrives without fresh observed audit activity, Stop requests another audit rather than accepting a duplicated assertion.

The LLM may end with `outcome=blocked` when an external dependency or missing decision prevents progress, or `outcome=failed` for an irrecoverable failure under the task constraints. Both require the same bounded summary/evidence fields and at least one false convergence boolean. The runtime itself emits `outcome=exhausted` when pass eight ends without accepted convergence. `cancelled` remains controlled by the user. Non-success terminal outcomes are never reported as completed.

The resulting state machine is:

```text
work -> completion candidate -> fresh audit -> completed
  |              |                 |
  |              +-- change -------+
  +-- blocked / failed / exhausted / cancelled
```

This gate correlates model judgment with observed audit procedure; it does not claim to formally prove arbitrary software correctness.

## Bounded workspace fingerprint

In a Git repository, the fingerprint includes:

- `HEAD`
- porcelain status
- names of tracked files changed relative to `HEAD`
- names of untracked, non-ignored files
- bounded content and filesystem metadata for those files

Git stdout is spooled to a temporary file rather than buffered without limit. Each Git command has a three-second timeout and an 8 MiB output cap. File content is read in 1 MiB chunks with a shared 20 MiB budget. Symlink targets are hashed without following the link.

Outside Git, the runtime walks at most 20,000 files, skips common dependency/build/cache directories, and uses the same content budget. Total fingerprint work has a 20-second deadline so it remains below the 30-second Stop hook timeout. Reaching a bound adds an explicit cap marker to the digest; it does not silently claim an unlimited scan.

## Infinite improvement discipline

Infinite mode has no terminal completion state. After functional completion, passes rotate through:

- requirements coverage
- tests and edge cases
- regression risk
- security
- relevant performance
- simplification and duplicate removal
- maintainability and documentation accuracy

When evidence does not justify an edit, the correct outcome is a no-change audit. The skill and continuation prompt both prohibit feature invention and code churn merely to keep the loop active.

## Timed scheduling deadline

`ralph-timed` parses a required duration sequence within 180 characters after the skill token. The `--` delimiter separates the duration from the task. Supported units are seconds, minutes, hours, days, `초`, `분`, `시간`, and `일`. Compound sequences are summed. A missing, malformed, or non-positive duration does not activate Ralph.

The deadline is stored as an absolute UTC timestamp and checked at these boundaries:

1. `PreToolUse` denies a new supported local tool after expiry for the remainder of that turn. The state records `expired_turn_id`, so later normal user turns are unaffected.
2. `PostToolUse` marks the run expired if the deadline elapsed while a tool was running.
3. `Stop` ends the loop instead of scheduling another continuation.
4. `SessionStart` refuses to restore a timed run that expired while inactive.

Current Codex hooks do not observe hosted tools and cannot asynchronously interrupt model generation or a running tool. The enforceable contract is therefore a hard scheduling deadline at supported hook boundaries, not process-level preemption. Killing the shared Codex process is intentionally excluded.

Codex also does not currently expose a lifecycle hook for the UI's per-turn Interrupt action. Interrupting a turn stops immediate generation, while an explicit Ralph stop prompt or `SessionEnd` clears durable loop state.

## Failure policy

Runtime exceptions fail open and surface a `systemMessage`. This prevents damaged state from trapping a conversation indefinitely. PreToolUse and PostToolUse return only fields supported by their event contracts. SessionEnd output is advisory and empty.

Fail-open behavior is a safety escape hatch, not a correctness claim. The bounded fingerprint, atomic state writes, interrupt tombstones, non-fatal logging, tests, and hook trust review reduce the circumstances in which it is needed.

## Plugin packaging

The installable unit is `plugins/easy-ralphs/`. It contains the required `.codex-plugin/plugin.json`, a conventional `skills/` directory, and the conventional `hooks/hooks.json` file. The manifest names `./skills/`, while hooks use Codex's conventional-path discovery. This exact layout was validated and installed successfully with Codex CLI 0.146.0.

The repository root is a local marketplace because `.agents/plugins/marketplace.json` points to `./plugins/easy-ralphs`. Codex copies the plugin into its cache during installation and supplies `$PLUGIN_ROOT` and `$PLUGIN_DATA` to bundled hook commands.
