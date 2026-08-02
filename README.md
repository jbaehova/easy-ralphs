# Easy Ralphs

## QUICK START

1. Install the plugin:

   ```bash
   codex plugin marketplace add jbaehova/easy-ralphs
   codex plugin add easy-ralphs@easy-ralphs
   ```

2. Restart Codex and open a new chat. Run `/hooks`, review the Easy Ralphs hooks, and trust them.

## WHAT YOU GET

#### $ralph-finite
```
$ralph-finite -- <task>
$ralph-finite -- Fix the login bug, add regression tests, and verify the full test suite.
```
- Uses the LLM as the semantic evaluator, requires fresh observed audit activity, and completes after two consecutive unchanged convergence checks.
- Uses an eight-pass budget and ends distinctly as `completed`, `blocked`, `failed`, `exhausted`, or `cancelled`.

#### $ralph-infinite
```
$ralph-infinite -- <task>
$ralph-infinite -- Continuously audit this codebase for regressions and security issues.
```
- Keeps reviewing and improving until explicitly stopped.

#### $ralph-timed
```
$ralph-timed <duration> -- <task>
$ralph-timed 30m -- Build a playable HTML game, test it, and improve it until time expires.
```
- Works until a deadline.
- The duration must precede `--`. A missing or invalid duration does not activate Ralph.

#### break
```
ralph-stop
```
- Cancels the active Ralph loop. Send by itself in a new message.

## IF YOU'RE INTERESTED ..

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the hook lifecycle, state machine, convergence rules, and timing behavior.
