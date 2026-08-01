# Easy Ralphs

Easy Ralphs is a Codex plugin that provides three persistent, hook-driven work loops:

- `$ralph-finite` implements, verifies, reviews, and improves a task until two independently evidenced convergence passes succeed.
- `$ralph-infinite` continues bounded feedback and improvement passes until the user explicitly cancels Ralph or ends the session.
- `$ralph-timed` continues until a specified wall-clock scheduling deadline. If no valid duration is supplied, it deterministically uses infinite mode.

The plugin does not run `codex exec` in a shell loop. It stays inside the current Codex conversation and uses native `UserPromptSubmit`, `SessionStart`, `SessionEnd`, `PreToolUse`, `PostToolUse`, and `Stop` hooks backed by a dependency-free Python state machine.

## Requirements

- A current Codex CLI or app release with plugin-bundled lifecycle hooks and Stop continuation support
- Python 3.10 or newer (`python3` on macOS/Linux; `python` in the Windows hook commands)
- A Git repository for the strongest finite-mode workspace change detection

This repository is developed and packaging-tested against Codex CLI `0.146.0`.

## Install from a local clone

Run these commands from the repository root:

```bash
codex plugin marketplace add "$(pwd)"
codex plugin add easy-ralphs@easy-ralphs
```

Restart Codex and open a new conversation. Open `/hooks`, review the plugin hook definitions, and trust them. Codex can display the skills before the hooks are trusted, but the runtime cannot enforce continuation until the hooks are approved.

After the repository is published on GitHub, another user can install it with:

```bash
codex plugin marketplace add OWNER/easy-ralphs
codex plugin add easy-ralphs@easy-ralphs
```

Creating this repository did not install or copy anything into the author's `~/.codex` or `~/.agents`. Installation commands affect only the environment of the person who runs them.

## Usage

Codex namespaces skills contributed by an installed plugin. Skill selectors therefore expose the canonical names `$easy-ralphs:ralph-finite`, `$easy-ralphs:ralph-infinite`, and `$easy-ralphs:ralph-timed`. The runtime deliberately accepts both those canonical names and the shorter forms shown below, so the requested `$ralph-*` interface works even when entered as plain prompt text.

### Finite

```text
$ralph-finite -- Fix the login bug, add regression coverage, and complete a final review.
```

Finite mode stops only after all of the following hold:

1. Codex emits a valid structured convergence marker with a non-empty summary and concrete evidence.
2. The runtime has observed a successful, recognized verification or inspection tool call. Failed commands, unrelated shell calls, and visibly masked exit failures do not count.
3. A second audit occurs in the same Codex turn after fresh observed evidence.
4. The bounded workspace fingerprint is unchanged across those two convergence audits.

### Infinite

```text
$ralph-infinite -- Keep reviewing and improving the current API implementation.
```

Completing the original implementation does not stop infinite mode. Later passes rotate through missing requirements, tests and edge cases, regression risk, security, relevant performance, simplification, and maintainability. A no-change audit is valid; speculative features and code churn are not.

### Timed

```text
$ralph-timed 45m -- Find weak test coverage and improve it.
$ralph-timed 1h 30m -- Measure and safely improve the bottleneck.
$ralph-timed 2시간 -- Implement and verify the migration.
```

The unambiguous syntax is:

```text
$ralph-timed <duration> -- <task>
```

Supported units include seconds, minutes, hours, days, and their Korean equivalents (`초`, `분`, `시간`, `일`). Compound durations such as `1h 30m` and `1시간 30분` are supported. If no positive duration is found near the skill invocation, the runtime records the request as timed but executes infinite-mode behavior.

Timed mode enforces a hard scheduling deadline at the boundaries Codex exposes:

- `PreToolUse` denies new supported local tool calls for the remainder of the turn in which expiry is detected.
- `PostToolUse` detects a deadline crossed by an already-running tool.
- `Stop` refuses to schedule another continuation after expiry.

The expired Ralph run does not block tools in a later normal user turn.

Codex does not expose hosted tools such as WebSearch to `PreToolUse`, and hooks cannot preempt model generation or a tool that is already running. The timed skill therefore instructs Codex not to start hosted or long-running work near the deadline. This plugin does not kill the Codex process because doing so can corrupt or strand the conversation.

## Stop or cancel a loop

Use one of these exact skill commands in the active conversation:

```text
$ralph-finite --stop
$ralph-infinite --stop
$ralph-timed --stop
```

The runtime also recognizes concise explicit requests such as `stop Ralph`, `cancel Ralph`, `Ralph 중지`, and `Ralph 종료`. A stop command issued with no active loop is a no-op and never starts a new loop.

Explicit stop requests and `SessionEnd` write a reason-bearing interrupt tombstone before trying to acquire the session-state lock. A concurrent Stop audit therefore observes cancellation even when finite fingerprinting temporarily holds the lock.

The Codex **Interrupt** control stops the currently running turn, but Codex does not currently expose a turn-interrupt hook that this plugin can use to clear durable state. After pressing Interrupt, send one of the explicit stop commands above before starting unrelated work in the same conversation. Ending the conversation triggers the durable `SessionEnd` path automatically.

## Repository and installation layout

```text
easy-ralphs/
├── .agents/plugins/marketplace.json
├── plugins/easy-ralphs/
│   ├── .codex-plugin/plugin.json
│   ├── assets/ralph.svg
│   ├── hooks/hooks.json
│   ├── scripts/ralph_runtime.py
│   └── skills/
│       ├── ralph-finite/
│       ├── ralph-infinite/
│       └── ralph-timed/
├── docs/ARCHITECTURE.md
└── tests/
```

The manifest intentionally omits an explicit `hooks` property because Codex automatically discovers the conventional `hooks/hooks.json` path. This exact layout was validated and installed successfully with Codex CLI 0.146.0. The three skills are declared through `"skills": "./skills/"`.

The square `assets/ralph.svg` is a native vector asset used for the plugin composer icon, light logo, and dark logo.

With the recommended marketplace install, Codex copies the entire plugin into its plugin cache. Runtime state is written under the writable `$PLUGIN_DATA` directory supplied by Codex:

```text
$PLUGIN_DATA/
├── sessions/
├── locks/
├── interrupts/
├── events.jsonl
└── events.jsonl.1
```

Do not copy only the three `SKILL.md` files into a skills directory. That would expose the instructions but omit the Stop hook and Python enforcement runtime.

## Manual personal-marketplace layout

If you do not want to register this repository as a marketplace, copy the complete plugin directory:

```bash
mkdir -p ~/.codex/plugins
cp -R plugins/easy-ralphs ~/.codex/plugins/easy-ralphs
```

Then merge this entry into the existing `plugins[]` array in `~/.agents/plugins/marketplace.json` without overwriting other entries:

```json
{
  "name": "easy-ralphs",
  "source": {
    "source": "local",
    "path": "./.codex/plugins/easy-ralphs"
  },
  "policy": {
    "installation": "AVAILABLE",
    "authentication": "ON_INSTALL"
  },
  "category": "Productivity"
}
```

Marketplace paths are resolved relative to the marketplace root, not relative to the `.agents/plugins` directory. Prefer the CLI marketplace installation when possible because it avoids manual JSON merging.

## Safety and enforcement boundaries

- Ralph never bypasses Codex sandboxing, approvals, hook trust, managed policy, rate limits, or network restrictions.
- Hook failures are fail-open so a corrupt state file cannot trap Codex in an unescapable loop. Audit-log failures are isolated from loop decisions.
- Finite convergence is stronger than a model-only assertion, but no general-purpose program can mathematically prove that arbitrary software is perfect.
- Fingerprints bound Git metadata to 8 MiB per command, Git commands to 3 seconds each, workspace content hashing to 20 MiB, file enumeration to 20,000 files, and total fingerprint work to 20 seconds.
- In very large workspaces, content outside those deterministic bounds is represented by path and filesystem metadata. Git repositories provide the strongest results.

## Validate

No third-party Python packages are required.

```bash
python3 -m unittest discover -s tests -v
```

Plugin authors should additionally run the current Codex plugin and skill validators. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the hook contracts and state transitions.

## Remove

```bash
codex plugin remove easy-ralphs@easy-ralphs
codex plugin marketplace remove easy-ralphs
```

Restart Codex after removal so new conversations no longer load the plugin skills or hooks.
