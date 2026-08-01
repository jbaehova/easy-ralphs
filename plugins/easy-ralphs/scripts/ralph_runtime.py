#!/usr/bin/env python3
"""Native Codex hook runtime for the Easy Ralphs plugin.

The runtime is intentionally dependency-free. Codex invokes it as a command
hook, passes one JSON object on stdin, and reads one JSON object from stdout.
All mutable state lives under PLUGIN_DATA, never inside the installed plugin.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator


SCHEMA_VERSION = 3
PLUGIN_NAME = "easy-ralphs"
ACTIVE_STATUSES = {"active", "verifying"}
TRIGGER_RE = re.compile(
    r"\$(?:easy-ralphs:)?ralph-(finite|infinite|timed)\b", re.IGNORECASE
)
EXPLICIT_STOP_RE = re.compile(
    r"^\s*(?:"
    r"\$(?:easy-ralphs:)?ralph-(?:finite|infinite|timed)\s+--stop"
    r"|(?:please\s+)?(?:stop|cancel)\s+ralph"
    r"|ralph\s+(?:stop|cancel)"
    r"|ralph\s*(?:을|를)?\s*(?:중지|종료)(?:해|해줘|해주세요)?"
    r"|(?:중지|종료)(?:해|해줘|해주세요)?\s*ralph"
    r")\s*[.!?]?\s*$",
    re.IGNORECASE,
)
FINITE_MARKER_RE = re.compile(
    r"<ralph-finite-status>\s*(\{.*?\})\s*</ralph-finite-status>",
    re.IGNORECASE | re.DOTALL,
)
DURATION_TOKEN_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>seconds?|secs?|sec|s|minutes?|mins?|min|m|hours?|hrs?|hr|h|days?|day|d|초|분|시간|일)"
    r"(?![A-Za-z가-힣])",
    re.IGNORECASE,
)
UNIT_SECONDS = {
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    "초": 1,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    "분": 60,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    "시간": 3600,
    "d": 86400,
    "day": 86400,
    "days": 86400,
    "일": 86400,
}
MAX_TASK_CHARS = 12_000
MAX_CONTEXT_TASK_CHARS = MAX_TASK_CHARS
MAX_FINGERPRINT_CONTENT_BYTES = 20 * 1024 * 1024
MAX_GIT_OUTPUT_BYTES = 8 * 1024 * 1024
GIT_COMMAND_TIMEOUT_SECONDS = 3
FINGERPRINT_DEADLINE_SECONDS = 20
MAX_FINGERPRINT_FILES = 20_000
MAX_EVIDENCE_ITEMS = 20
NON_EVIDENCE_TOOLS = {
    "create_goal",
    "request_user_input",
    "update_goal",
    "update_plan",
}
VERIFICATION_COMMANDS = {
    "biome",
    "ctest",
    "eslint",
    "jest",
    "mocha",
    "mypy",
    "pylint",
    "pyright",
    "py.test",
    "pytest",
    "rspec",
    "ruff",
    "shellcheck",
    "tsc",
    "vitest",
}
VERIFICATION_TARGETS = {
    "audit",
    "build",
    "check",
    "ci",
    "inspect",
    "lint",
    "test",
    "tests",
    "typecheck",
    "verify",
}
READ_TOOL_TOKENS = {
    "fetch",
    "find",
    "get",
    "inspect",
    "list",
    "open",
    "query",
    "read",
    "screenshot",
    "search",
    "view",
}
CHANGE_TOOL_TOKENS = {
    "apply",
    "create",
    "delete",
    "edit",
    "remove",
    "send",
    "update",
    "write",
}
FINGERPRINT_SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".next",
    ".cache",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
    "venv",
}


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def isoformat(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def emit(payload: dict[str, Any]) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write("\n")


def read_event() -> dict[str, Any]:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"invalid hook JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("hook input must be a JSON object")
    return payload


def data_root() -> Path:
    explicit = os.environ.get("PLUGIN_DATA") or os.environ.get("EASY_RALPHS_DATA")
    if explicit:
        return Path(explicit).expanduser().resolve()
    state_home = os.environ.get("XDG_STATE_HOME")
    if state_home:
        return (Path(state_home) / PLUGIN_NAME).resolve()
    return (Path.home() / ".local" / "state" / PLUGIN_NAME).resolve()


class StateStore:
    def __init__(self, root: Path):
        self.root = root
        self.sessions = root / "sessions"
        self.locks = root / "locks"
        self.interrupts = root / "interrupts"
        self.events = root / "events.jsonl"

    @staticmethod
    def key(session_id: str) -> str:
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def state_path(self, session_id: str) -> Path:
        return self.sessions / f"{self.key(session_id)}.json"

    def interrupt_path(self, session_id: str) -> Path:
        return self.interrupts / f"{self.key(session_id)}.interrupt"

    def mark_interrupted(self, session_id: str, reason: str = "session-end") -> None:
        """Persist cancellation without waiting for the state lock."""
        self.interrupts.mkdir(parents=True, exist_ok=True)
        path = self.interrupt_path(session_id)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(self.interrupts)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    {"at": isoformat(utc_now()), "reason": reason},
                    handle,
                    separators=(",", ":"),
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

    def clear_interrupt(self, session_id: str) -> None:
        self.interrupt_path(session_id).unlink(missing_ok=True)

    def is_interrupted(self, session_id: str) -> bool:
        return self.interrupt_path(session_id).exists()

    def interrupt_reason(self, session_id: str) -> str | None:
        path = self.interrupt_path(session_id)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, OSError):
            # Legacy or damaged tombstones still fail safely as session stops.
            return "session-end"
        if isinstance(value, dict) and value.get("reason") == "explicit-user-stop":
            return "explicit-user-stop"
        return "session-end"

    @contextlib.contextmanager
    def lock(self, session_id: str, timeout: float = 2.0) -> Iterator[None]:
        self.locks.mkdir(parents=True, exist_ok=True)
        lock_path = self.locks / f"{self.key(session_id)}.lock"
        deadline = time.monotonic() + timeout
        fd: int | None = None
        while fd is None:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, f"{os.getpid()} {time.time()}\n".encode("ascii"))
            except FileExistsError:
                try:
                    if time.time() - lock_path.stat().st_mtime > 30:
                        lock_path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"timed out waiting for state lock: {lock_path}")
                time.sleep(0.025)
        try:
            yield
        finally:
            os.close(fd)
            lock_path.unlink(missing_ok=True)

    def load(self, session_id: str) -> dict[str, Any] | None:
        path = self.state_path(session_id)
        try:
            with path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, OSError):
            return None
        return value if isinstance(value, dict) else None

    def save(self, state: dict[str, Any]) -> None:
        self.sessions.mkdir(parents=True, exist_ok=True)
        session_id = str(state["session_id"])
        path = self.state_path(session_id)
        state["updated_at"] = isoformat(utc_now())
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(self.sessions)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        finally:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass

    def log(self, event: str, state: dict[str, Any], **details: Any) -> None:
        # Audit logging must never disable a Stop decision. Concurrent sessions
        # may race during rotation, so logging is deliberately best-effort.
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if self.events.exists() and self.events.stat().st_size > 1_000_000:
                rotated = self.root / "events.jsonl.1"
                rotated.unlink(missing_ok=True)
                os.replace(self.events, rotated)
            row = {
                "at": isoformat(utc_now()),
                "event": event,
                "session_key": self.key(str(state.get("session_id", "")))[:16],
                "mode": state.get("mode"),
                "status": state.get("status"),
                **details,
            }
            encoded = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            with self.events.open("a", encoding="utf-8") as handle:
                handle.write(encoded)
        except (OSError, TypeError, ValueError):
            return


def session_id_from(event: dict[str, Any]) -> str | None:
    raw = event.get("session_id")
    if raw is None:
        return None
    value = str(raw).strip()
    return value or None


def parse_duration_seconds(prompt: str, trigger_end: int) -> int | None:
    # Duration belongs near the skill invocation. A `--` delimiter makes the
    # boundary explicit; without it, inspect only a short prefix.
    suffix = prompt[trigger_end : trigger_end + 180]
    prefix = suffix.split("--", 1)[0] if "--" in suffix else suffix
    matches = list(DURATION_TOKEN_RE.finditer(prefix))
    if not matches:
        return None

    first = matches[0]
    selected = [first]
    last_end = first.end()
    for match in matches[1:]:
        between = prefix[last_end : match.start()]
        if len(between) > 12 or re.search(r"[.;:\n]", between):
            break
        selected.append(match)
        last_end = match.end()

    total = 0.0
    for match in selected:
        unit = match.group("unit").lower()
        total += float(match.group("value")) * UNIT_SECONDS[unit]
    seconds = int(total)
    return seconds if seconds > 0 else None


def task_from_prompt(prompt: str, match: re.Match[str], duration_seconds: int | None) -> str:
    before = prompt[: match.start()].strip()
    if re.fullmatch(r"(?:please\s+)?use", before, flags=re.IGNORECASE):
        before = ""
    after = prompt[match.end() :].strip()
    if duration_seconds is not None:
        if "--" in after[:180]:
            _, after = after.split("--", 1)
            after = after.strip()
        else:
            duration_match = DURATION_TOKEN_RE.search(after[:180])
            if duration_match:
                after = (after[: duration_match.start()] + after[duration_match.end() :]).strip()
                while True:
                    chained = DURATION_TOKEN_RE.match(after)
                    if not chained:
                        break
                    after = after[chained.end() :].strip()
                after = re.sub(r"^(?:for|동안|간)\b\s*", "", after, flags=re.IGNORECASE)
                after = re.sub(r"^to\b\s*", "", after, flags=re.IGNORECASE)
    after = re.sub(r"^--\s*", "", after)
    after = re.sub(r"^to\b\s*", "", after, flags=re.IGNORECASE)
    task = "\n".join(part for part in (before, after) if part).strip()
    return (task or "Continue the user's active task.")[:MAX_TASK_CHARS]


def mode_context(state: dict[str, Any], resumed: bool = False) -> str:
    mode = state["mode"]
    task = str(state.get("task", ""))[:MAX_CONTEXT_TASK_CHARS]
    timing = ""
    if mode == "timed":
        timing = (
            f"\nHard scheduling deadline (UTC): {state.get('deadline_at')}. "
            "Do not start any local or hosted tool call after that instant. Codex hooks cannot preempt "
            "a model response, hosted tool, or local tool that was already running at the deadline."
        )
    fallback = ""
    if state.get("requested_mode") == "timed" and mode == "infinite":
        fallback = "\nNo valid duration was supplied, so timed mode has deterministically fallen back to infinite mode."
    resume_note = " Restored after session start/compaction." if resumed else ""
    return (
        f"Ralph runtime is ACTIVE in {mode} mode.{resume_note}{timing}{fallback}\n"
        f"Binding task:\n{task}\n\n"
        "Work in evidence-backed passes: inspect current state, make only justified changes, run relevant verification, "
        "review the result, and improve defects or maintainability issues without inventing features or expanding scope. "
        "A normal assistant conclusion does not control the loop; the native Stop hook owns continuation. "
        "To stop deliberately, invoke the active Ralph skill with --stop or ask to stop/cancel Ralph explicitly."
    )


def remaining_seconds(state: dict[str, Any], now: dt.datetime | None = None) -> int | None:
    deadline_raw = state.get("deadline_at")
    if not deadline_raw:
        return None
    current = now or utc_now()
    return max(0, int((parse_iso(str(deadline_raw)) - current).total_seconds()))


def expired(state: dict[str, Any], now: dt.datetime | None = None) -> bool:
    remaining = remaining_seconds(state, now)
    return remaining is not None and remaining <= 0


def finite_marker(message: Any) -> tuple[bool, dict[str, Any] | None]:
    if not isinstance(message, str):
        return False, None
    matches = list(FINITE_MARKER_RE.finditer(message))
    if len(matches) != 1:
        return False, None
    try:
        payload = json.loads(matches[0].group(1))
    except json.JSONDecodeError:
        return False, None
    if not isinstance(payload, dict):
        return False, None
    boolean_fields = ("requirements_met", "verification_passed", "no_material_improvements")
    if any(type(payload.get(key)) is not bool for key in boolean_fields):
        return False, payload
    summary = payload.get("summary")
    evidence = payload.get("evidence")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 1_000:
        return False, payload
    if (
        not isinstance(evidence, list)
        or not 1 <= len(evidence) <= 20
        or any(not isinstance(item, str) or not item.strip() or len(item) > 500 for item in evidence)
    ):
        return False, payload
    converged = all(payload[key] for key in boolean_fields)
    return converged, payload


def run_git(cwd: Path, *args: str) -> bytes | None:
    """Run bounded Git metadata commands without buffering unbounded stdout."""
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                ["git", "-C", str(cwd), *args],
                stdout=output,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            )
            if result.returncode != 0 or output.tell() > MAX_GIT_OUTPUT_BYTES:
                return None
            output.seek(0)
            return output.read(MAX_GIT_OUTPUT_BYTES + 1)
    except (OSError, subprocess.TimeoutExpired):
        return None


def workspace_path(cwd: Path, raw_path: bytes) -> tuple[Path, str] | None:
    path_text = raw_path.decode("utf-8", errors="surrogateescape")
    relative = Path(path_text)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    return cwd / relative, relative.as_posix()


def hash_workspace_file(path: Path, label: str, digest: Any, budget: int) -> int:
    """Hash one file using bounded memory and a shared deterministic byte budget."""
    digest.update(label.encode("utf-8", errors="surrogateescape"))
    try:
        if path.is_symlink():
            digest.update(b"<symlink>")
            digest.update(os.readlink(path).encode("utf-8", errors="surrogateescape"))
            return budget
        stat = path.stat()
        digest.update(f"{stat.st_mode}:{stat.st_size}:{stat.st_mtime_ns}".encode("ascii"))
        if not path.is_file() or budget <= 0:
            return budget
        with path.open("rb") as handle:
            while budget > 0:
                chunk = handle.read(min(1024 * 1024, budget))
                if not chunk:
                    break
                digest.update(chunk)
                budget -= len(chunk)
        if stat.st_size > MAX_FINGERPRINT_CONTENT_BYTES:
            digest.update(b"<content-budget-applied>")
    except OSError:
        digest.update(b"<missing-or-unreadable>")
    return budget


def workspace_fingerprint(cwd_value: Any) -> str:
    deadline = time.monotonic() + FINGERPRINT_DEADLINE_SECONDS
    cwd = Path(str(cwd_value or ".")).resolve()
    head = run_git(cwd, "rev-parse", "HEAD")
    status = run_git(cwd, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    changed = run_git(cwd, "diff", "--name-only", "-z", "HEAD", "--")
    untracked = run_git(cwd, "ls-files", "--others", "--exclude-standard", "-z")
    if head is None or status is None or changed is None or untracked is None:
        return generic_workspace_fingerprint(cwd, deadline)

    digest = hashlib.sha256()
    digest.update(head)
    digest.update(status)
    budget = MAX_FINGERPRINT_CONTENT_BYTES
    paths = sorted(set(filter(None, changed.split(b"\0") + untracked.split(b"\0"))))
    if len(paths) > MAX_FINGERPRINT_FILES:
        paths = paths[:MAX_FINGERPRINT_FILES]
        digest.update(b"<file-count-cap>")
    for raw_path in paths:
        if time.monotonic() >= deadline:
            digest.update(b"<time-cap>")
            break
        resolved = workspace_path(cwd, raw_path)
        if resolved is None:
            digest.update(b"<unsafe-path>")
            digest.update(raw_path)
            continue
        path, label = resolved
        budget = hash_workspace_file(path, label, digest, budget)
    return digest.hexdigest()


def generic_workspace_fingerprint(cwd: Path, deadline: float | None = None) -> str:
    """Return a bounded fingerprint for standalone/non-Git workspaces."""
    digest = hashlib.sha256()
    content_budget = MAX_FINGERPRINT_CONTENT_BYTES
    file_count = 0
    try:
        for root_text, dir_names, file_names in os.walk(cwd):
            dir_names[:] = sorted(
                name for name in dir_names if name not in FINGERPRINT_SKIP_DIRS
            )
            root = Path(root_text)
            for file_name in sorted(file_names):
                if deadline is not None and time.monotonic() >= deadline:
                    digest.update(b"<time-cap>")
                    return digest.hexdigest()
                file_count += 1
                if file_count > MAX_FINGERPRINT_FILES:
                    digest.update(b"<file-count-cap>")
                    return digest.hexdigest()
                path = root / file_name
                try:
                    relative = path.relative_to(cwd).as_posix()
                    content_budget = hash_workspace_file(path, relative, digest, content_budget)
                except OSError:
                    digest.update(b"<unreadable>")
    except OSError:
        digest.update(b"<unwalkable>")
    return digest.hexdigest()


def continuation_reason(state: dict[str, Any], purpose: str) -> str:
    task = str(state.get("task", ""))[:MAX_CONTEXT_TASK_CHARS]
    mode = state["mode"]
    iteration = state.get("iteration", 0)
    remaining = remaining_seconds(state)
    time_line = f" Remaining wall-clock budget: about {remaining}s." if remaining is not None else ""
    marker = ""
    if mode == "finite":
        marker = (
            "\nOnly after all requirements are met, verification passes, no material improvement remains, and the runtime has observed "
            "fresh audit tool evidence, end with exactly one marker: "
            '<ralph-finite-status>{"requirements_met":true,"verification_passed":true,'
            '"no_material_improvements":true,"summary":"brief result",'
            '"evidence":["specific check and outcome"]}</ralph-finite-status>. '
            "Otherwise do not emit that marker."
        )
    return (
        f"RALPH CONTINUATION — mode={mode}, completed passes={iteration}.{time_line}\n"
        f"Purpose of this pass: {purpose}\n"
        f"Binding task:\n{task}\n\n"
        "Re-read the actual workspace and prior evidence. Choose the highest-value justified next action. "
        "After implementation is complete, rotate through adversarial review, tests and edge cases, regression risk, "
        "security, performance where relevant, simplification, and maintainability. Do not add features or churn code "
        "merely to stay busy; when no edit is justified, gather stronger evidence and report a no-change pass."
        f"{marker}"
    )


def output_context(event_name: str, text: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": text,
        }
    }


def apply_interrupt(
    state: dict[str, Any], store: StateStore, reason: str | None = None
) -> None:
    resolved_reason = reason or store.interrupt_reason(str(state["session_id"])) or "session-end"
    explicitly_cancelled = resolved_reason == "explicit-user-stop"
    state["status"] = "cancelled" if explicitly_cancelled else "interrupted"
    state["ended_at"] = isoformat(utc_now())
    state["end_reason"] = resolved_reason
    store.save(state)
    store.log("cancel" if explicitly_cancelled else "session-end", state, reason=resolved_reason)


def response_exit_code(value: Any, depth: int = 0) -> int | None:
    if depth > 4:
        return None
    if isinstance(value, dict):
        for key in ("exit_code", "exitCode", "return_code", "returncode"):
            if key in value:
                raw_code = value[key]
                if isinstance(raw_code, bool):
                    return None
                if isinstance(raw_code, int):
                    return raw_code
                if isinstance(raw_code, str) and re.fullmatch(r"-?\d+", raw_code.strip()):
                    return int(raw_code)
                return None
        for child in list(value.values())[:20]:
            found = response_exit_code(child, depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(value, list):
        for child in value[:20]:
            found = response_exit_code(child, depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(value, str):
        match = re.search(
            r"exit(?:ed)?(?:[_ ]code)?\s*(?:with\s+code\s*)?[:=]?\s*(-?\d+)",
            value,
            re.IGNORECASE,
        )
        if match:
            return int(match.group(1))
    return None


def tool_response_succeeded(value: Any) -> bool:
    if value is None:
        return False
    exit_code = response_exit_code(value)
    if exit_code is not None:
        return exit_code == 0
    if isinstance(value, dict):
        if value.get("isError") is True or value.get("is_error") is True:
            return False
        if value.get("success") is False or value.get("ok") is False:
            return False
        status = str(value.get("status") or "").lower()
        if status in {"error", "failed", "failure"}:
            return False
        if value.get("error") and not value.get("content") and not value.get("output"):
            return False
        return True
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return False
        if re.search(r"^(?:error|failed|failure)\b", stripped, re.IGNORECASE):
            return False
        return True
    return True


def bash_command(event_input: Any) -> str:
    if not isinstance(event_input, dict):
        return ""
    value = event_input.get("command", event_input.get("cmd", ""))
    if isinstance(value, list):
        return " ".join(str(part) for part in value)
    return str(value or "")


def command_is_verification(command: str) -> bool:
    if not command.strip():
        return False
    # Do not accept commands that visibly mask a verifier's exit status.
    if re.search(r"\|\||(?:^|[;\n])\s*(?:true|exit\s+0)\b|\bset\s+\+e\b", command):
        return False
    if "|" in command and not re.search(r"\bpipefail\b", command):
        return False

    for segment in re.split(r"&&|[;\n]", command):
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            continue
        while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]):
            tokens.pop(0)
        if not tokens:
            continue

        executable = Path(tokens[0]).name.lower()
        args = [part.lower() for part in tokens[1:]]
        if executable in {"env", "command", "sudo"} and args:
            executable, args = Path(args[0]).name, args[1:]
        if executable in {"uv", "poetry", "pipenv", "bundle"} and args[:1] in (["run"], ["exec"]):
            if len(args) >= 2:
                executable, args = Path(args[1]).name, args[2:]
        if executable in {"npx"} and args:
            executable, args = Path(args[0]).name, args[1:]

        if executable in VERIFICATION_COMMANDS:
            return True
        if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", executable):
            if len(args) >= 2 and args[0] == "-m" and args[1] in {
                "compileall",
                "mypy",
                "pylint",
                "pytest",
                "ruff",
                "unittest",
            }:
                return True
            if args and re.search(
                r"(?:^|[-_.])(audit|check|inspect|lint|test|verify)(?:[-_.]|$)",
                Path(args[0]).name,
            ):
                return True
        if executable in {"npm", "pnpm", "yarn", "bun"} and any(
            target in VERIFICATION_TARGETS for target in args
        ):
            return True
        if executable == "cargo" and args[:1] and args[0] in {
            "build",
            "check",
            "clippy",
            "test",
        }:
            return True
        if executable == "go" and args[:1] and args[0] in {"build", "test", "vet"}:
            return True
        if executable in {"dotnet", "gradle", "gradlew", "make", "mvn", "mvnw", "swift"} and any(
            target in VERIFICATION_TARGETS or target in {"verify", "check", "test"}
            for target in args
        ):
            return True
        if executable == "cmake" and "--build" in args:
            return True
        if executable == "xcodebuild":
            return True
        if executable == "git" and args[:1] and args[0] in {"diff", "show", "status"}:
            return True
        if executable in {"grep", "rg"}:
            return True
        if re.search(
            r"(?:^|[-_.])(audit|check|inspect|lint|test|verify)(?:[-_.]|$)",
            executable,
        ):
            return True
    return False


def evidence_kind(tool_name: Any, tool_input: Any = None, tool_response: Any = None) -> str | None:
    name = str(tool_name or "").strip()
    lowered = name.lower()
    if not name or lowered in NON_EVIDENCE_TOOLS:
        return None
    if lowered == "apply_patch" or lowered in {"edit", "write"}:
        return "change"
    if lowered == "bash":
        exit_code = response_exit_code(tool_response)
        if exit_code == 0 and command_is_verification(bash_command(tool_input)):
            return "verification"
        return "observation"
    name_tokens = set(filter(None, re.split(r"[^a-z0-9]+", lowered)))
    if name_tokens & CHANGE_TOOL_TOKENS:
        return "change"
    if name_tokens & READ_TOOL_TOKENS and tool_response_succeeded(tool_response):
        return "verification"
    return "observation"


def response_digest(value: Any) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    except (TypeError, ValueError):
        encoded = repr(value).encode("utf-8", errors="replace")
    return hashlib.sha256(encoded).hexdigest()[:16]


def handle_user_prompt(event: dict[str, Any], store: StateStore) -> dict[str, Any]:
    session_id = session_id_from(event)
    prompt = str(event.get("prompt") or "")
    if not session_id:
        return {}
    if EXPLICIT_STOP_RE.fullmatch(prompt):
        # Record cancellation before waiting for state. A finite Stop hook may
        # hold the lock while fingerprinting, but it will observe this durable
        # tombstone before scheduling another continuation.
        store.mark_interrupted(session_id, reason="explicit-user-stop")
        try:
            with store.lock(session_id, timeout=0.5):
                state = store.load(session_id)
                if state and state.get("status") in ACTIVE_STATUSES:
                    apply_interrupt(state, store, reason="explicit-user-stop")
                    message = "Ralph runtime has been cancelled. Do not request another automatic continuation."
                elif state and state.get("end_reason") == "explicit-user-stop":
                    message = "Ralph runtime has been cancelled. Do not request another automatic continuation."
                else:
                    message = "No active Ralph runtime exists, so the stop request is a no-op. Do not activate a loop."
                store.clear_interrupt(session_id)
        except TimeoutError:
            message = (
                "Ralph cancellation has been recorded durably. Do not request another automatic continuation."
            )
        return output_context("UserPromptSubmit", message)

    with store.lock(session_id):
        state = store.load(session_id)
        trigger = TRIGGER_RE.search(prompt)
        if not trigger:
            if (
                state
                and state.get("status") in ACTIVE_STATUSES
                and not store.is_interrupted(session_id)
            ):
                return output_context("UserPromptSubmit", mode_context(state))
            return {}

        store.clear_interrupt(session_id)
        requested_mode = trigger.group(1).lower()
        duration = parse_duration_seconds(prompt, trigger.end()) if requested_mode == "timed" else None
        actual_mode = "infinite" if requested_mode == "timed" and duration is None else requested_mode
        now = utc_now()
        state = {
            "schema_version": SCHEMA_VERSION,
            "session_id": session_id,
            "cwd": str(event.get("cwd") or ""),
            "requested_mode": requested_mode,
            "mode": actual_mode,
            "status": "active",
            "task": task_from_prompt(prompt, trigger, duration),
            "started_at": isoformat(now),
            "updated_at": isoformat(now),
            "deadline_at": isoformat(now + dt.timedelta(seconds=duration)) if duration else None,
            "duration_seconds": duration,
            "expired_turn_id": None,
            "iteration": 0,
            "convergence_streak": 0,
            "candidate_fingerprint": None,
            "candidate_verification_seq": None,
            "evidence_seq": 0,
            "verification_seq": 0,
            "recent_evidence": [],
        }
        store.save(state)
        store.log("activate", state, requested_mode=requested_mode, duration_seconds=duration)
        return output_context("UserPromptSubmit", mode_context(state))


def handle_session_start(event: dict[str, Any], store: StateStore) -> dict[str, Any]:
    session_id = session_id_from(event)
    if not session_id:
        return {}
    state = store.load(session_id)
    if store.is_interrupted(session_id):
        if state and state.get("status") in ACTIVE_STATUSES:
            try:
                with store.lock(session_id, timeout=1.0):
                    current = store.load(session_id) or state
                    apply_interrupt(current, store)
            except TimeoutError:
                pass
        return {}
    if not state or state.get("status") not in ACTIVE_STATUSES:
        return {}
    if state.get("mode") == "timed" and expired(state):
        with store.lock(session_id):
            current = store.load(session_id) or state
            if current.get("status") not in ACTIVE_STATUSES or not expired(current):
                return {}
            current["status"] = "expired"
            current["ended_at"] = isoformat(utc_now())
            current["end_reason"] = "deadline"
            current["expired_turn_id"] = None
            store.save(current)
            store.log("expire-on-session-start", current)
        return output_context(
            "SessionStart", "The previous timed Ralph run expired while inactive and must not resume."
        )
    return output_context("SessionStart", mode_context(state, resumed=True))


def handle_session_end(event: dict[str, Any], store: StateStore) -> dict[str, Any]:
    session_id = session_id_from(event)
    if not session_id:
        return {}
    # The tombstone is the durable interrupt signal. It is written before
    # waiting for the per-session state lock so a concurrent Stop audit cannot
    # erase the user's termination intent.
    store.mark_interrupted(session_id, reason="session-end")
    try:
        with store.lock(session_id, timeout=0.5):
            state = store.load(session_id)
            if state and state.get("status") in ACTIVE_STATUSES:
                apply_interrupt(state, store)
    except TimeoutError:
        # The tombstone remains authoritative and will be reconciled by the
        # next hook that observes this session.
        return {}
    return {}


def handle_pre_tool(event: dict[str, Any], store: StateStore) -> dict[str, Any]:
    session_id = session_id_from(event)
    if not session_id:
        return {}
    if store.is_interrupted(session_id):
        return {}
    state = store.load(session_id)
    if not state or state.get("mode") != "timed":
        return {}
    turn_id = str(event.get("turn_id") or "") or None
    already_expired = (
        state.get("status") == "expired"
        and turn_id is not None
        and state.get("expired_turn_id") == turn_id
    )
    newly_expired = state.get("status") in ACTIVE_STATUSES and expired(state)
    if not already_expired and not newly_expired:
        return {}
    if newly_expired:
        with store.lock(session_id):
            current = store.load(session_id) or state
            if current.get("status") == "expired":
                if not turn_id or current.get("expired_turn_id") != turn_id:
                    return {}
            elif current.get("status") not in ACTIVE_STATUSES or not expired(current):
                return {}
            current["status"] = "expired"
            current["ended_at"] = isoformat(utc_now())
            current["end_reason"] = "deadline-before-tool"
            current["expired_turn_id"] = turn_id
            store.save(current)
            store.log("deny-tool-after-deadline", current, tool=event.get("tool_name"))
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "The ralph-timed deadline has elapsed. Do not run more tools or modify the workspace; finalize now."
            ),
        }
    }


def handle_post_tool(event: dict[str, Any], store: StateStore) -> dict[str, Any]:
    session_id = session_id_from(event)
    if not session_id or store.is_interrupted(session_id):
        return {}
    with store.lock(session_id):
        state = store.load(session_id)
        if not state or state.get("status") not in ACTIVE_STATUSES:
            return {}
        if state.get("mode") == "timed" and expired(state):
            state["status"] = "expired"
            state["ended_at"] = isoformat(utc_now())
            state["end_reason"] = "deadline-after-tool"
            state["expired_turn_id"] = str(event.get("turn_id") or "") or None
            store.save(state)
            store.log("expire-after-tool", state, tool=event.get("tool_name"))
            return output_context(
                "PostToolUse",
                "The Ralph timed deadline elapsed while the tool was running. Do not start another tool or continuation; finalize now.",
            )

        kind = evidence_kind(
            event.get("tool_name"), event.get("tool_input"), event.get("tool_response")
        )
        if kind is None:
            return {}
        state["evidence_seq"] = int(state.get("evidence_seq", 0)) + 1
        if kind == "verification":
            state["verification_seq"] = int(state.get("verification_seq", 0)) + 1
        recent = list(state.get("recent_evidence") or [])
        recent.append(
            {
                "seq": state["evidence_seq"],
                "kind": kind,
                "tool": str(event.get("tool_name") or ""),
                "at": isoformat(utc_now()),
                "response_digest": response_digest(event.get("tool_response")),
            }
        )
        state["recent_evidence"] = recent[-MAX_EVIDENCE_ITEMS:]
        store.save(state)
        store.log("tool-evidence", state, tool=event.get("tool_name"), kind=kind)
    return {}


def handle_stop(event: dict[str, Any], store: StateStore) -> dict[str, Any]:
    session_id = session_id_from(event)
    if not session_id:
        return {}
    with store.lock(session_id):
        state = store.load(session_id)
        if not state or state.get("status") not in ACTIVE_STATUSES:
            return {}
        if store.is_interrupted(session_id):
            apply_interrupt(state, store)
            return {}

        # Stop continuations intentionally happen repeatedly inside one Codex
        # turn. `stop_hook_active=true` is information for hooks that want to
        # avoid a loop; Ralph modes deliberately continue according to policy.
        state["iteration"] = int(state.get("iteration", 0)) + 1
        state["last_stop_turn_id"] = str(event.get("turn_id") or "") or None
        state["last_stop_hook_active"] = bool(event.get("stop_hook_active"))

        if state.get("mode") == "timed" and expired(state):
            state["status"] = "expired"
            state["ended_at"] = isoformat(utc_now())
            state["end_reason"] = "deadline-at-stop"
            state["expired_turn_id"] = str(event.get("turn_id") or "") or None
            store.save(state)
            store.log("expire-at-stop", state)
            return {"systemMessage": "Ralph timed deadline reached; automatic continuation ended."}

        if state.get("mode") == "finite":
            converged, marker = finite_marker(event.get("last_assistant_message"))
            if converged:
                verification_seq = int(state.get("verification_seq", 0))
                if verification_seq <= 0:
                    state["convergence_streak"] = 0
                    state["candidate_fingerprint"] = None
                    state["candidate_verification_seq"] = None
                    state["status"] = "active"
                    store.save(state)
                    store.log("continue-finite-no-evidence", state)
                    return {
                        "decision": "block",
                        "reason": continuation_reason(
                            state,
                            "Run at least one relevant verification or inspection tool and use its actual outcome as convergence evidence.",
                        ),
                    }
                fingerprint = workspace_fingerprint(state.get("cwd"))
                if store.is_interrupted(session_id):
                    apply_interrupt(state, store)
                    return {}
                previous = state.get("candidate_fingerprint")
                streak = int(state.get("convergence_streak", 0))
                if previous == fingerprint and streak >= 1:
                    candidate_verification_seq = int(
                        state.get("candidate_verification_seq") or 0
                    )
                    if verification_seq <= candidate_verification_seq:
                        store.save(state)
                        store.log("continue-finite-stale-evidence", state)
                        return {
                            "decision": "block",
                            "reason": continuation_reason(
                                state,
                                "Perform a fresh independent audit with at least one new verification or inspection tool call. "
                                "The previous evidence cannot satisfy both convergence passes.",
                            ),
                        }
                    state["convergence_streak"] = streak + 1
                    state["status"] = "completed"
                    state["ended_at"] = isoformat(utc_now())
                    state["end_reason"] = "two-pass-convergence"
                    state["final_marker"] = marker
                    store.save(state)
                    store.log("complete", state, fingerprint=fingerprint)
                    return {
                        "systemMessage": "Ralph finite completed after two consecutive evidence-backed convergence passes."
                    }
                state["convergence_streak"] = 1
                state["candidate_fingerprint"] = fingerprint
                state["candidate_verification_seq"] = verification_seq
                state["status"] = "verifying"
                state["last_marker"] = marker
                store.save(state)
                store.log("candidate-convergence", state, fingerprint=fingerprint)
                return {
                    "decision": "block",
                    "reason": continuation_reason(
                        state,
                        "Run a fresh final audit against the original task. Re-run relevant verification and inspect the diff. "
                        "Do not change anything unless the audit finds a material issue; unchanged, independently reconfirmed evidence is valid.",
                    ),
                }

            state["convergence_streak"] = 0
            state["candidate_fingerprint"] = None
            state["candidate_verification_seq"] = None
            state["status"] = "active"
            store.save(state)
            store.log("continue-finite", state, marker_valid=bool(marker))
            return {
                "decision": "block",
                "reason": continuation_reason(
                    state,
                    "Continue implementation or perform the next verification/improvement pass; convergence has not been proven.",
                ),
            }

        # Infinite mode, and timed mode before its deadline, are deliberately
        # non-terminal regardless of the assistant's conclusion.
        store.save(state)
        store.log("continue", state)
        purpose = (
            "Perform the next bounded quality pass and keep improving until the user explicitly cancels Ralph."
            if state.get("mode") == "infinite"
            else "Perform the next bounded quality pass without starting work that cannot reasonably finish before the deadline."
        )
        return {"decision": "block", "reason": continuation_reason(state, purpose)}


HANDLERS = {
    "user-prompt-submit": handle_user_prompt,
    "session-start": handle_session_start,
    "session-end": handle_session_end,
    "pre-tool-use": handle_pre_tool,
    "post-tool-use": handle_post_tool,
    "stop": handle_stop,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Easy Ralphs Codex hook runtime")
    parser.add_argument("handler", choices=sorted(HANDLERS))
    args = parser.parse_args(argv)
    try:
        event = read_event()
        result = HANDLERS[args.handler](event, StateStore(data_root()))
        emit(result)
        return 0
    except Exception as exc:  # Hooks must fail open rather than strand Codex.
        if args.handler == "session-end":
            emit({})
        elif args.handler in {"pre-tool-use", "post-tool-use"}:
            emit({"systemMessage": f"Ralph runtime hook failed open: {type(exc).__name__}: {exc}"})
        else:
            emit(
                {
                    "systemMessage": f"Ralph runtime hook failed open: {type(exc).__name__}: {exc}",
                    "continue": True,
                }
            )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
