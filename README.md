# Easy Ralphs

## Quick Start

1. Install the plugin:

   ```bash
   codex plugin marketplace add jbaehova/easy-ralphs
   codex plugin add easy-ralphs@easy-ralphs
   ```

2. Restart Codex and open a new chat. Run `/hooks`, review the Easy Ralphs hooks, and trust them.

## What You Get

- `$ralph-finite` — Completes, verifies, reviews, and improves a task until it reaches evidence-backed convergence.
- `$ralph-infinite` — Continues bounded feedback and improvement passes until you explicitly stop it.
- `$ralph-timed` — Runs for the duration specified in your prompt; without a valid duration, it falls back to infinite mode.

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the hook lifecycle, state machine, convergence rules, and timing behavior.
