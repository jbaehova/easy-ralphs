from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
RUNTIME_PATH = ROOT / "plugins" / "easy-ralphs" / "scripts" / "ralph_runtime.py"
SPEC = importlib.util.spec_from_file_location("ralph_runtime", RUNTIME_PATH)
assert SPEC and SPEC.loader
runtime = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = runtime
SPEC.loader.exec_module(runtime)


class RuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = runtime.StateStore(self.root / "data")
        self.session_id = "session-test-1"
        self.cwd = self.root / "workspace"
        self.cwd.mkdir()

    def event(self, **extra):
        value = {
            "session_id": self.session_id,
            "cwd": str(self.cwd),
            "hook_event_name": "test",
            "turn_id": "turn-1",
        }
        value.update(extra)
        return value

    def activate(self, prompt: str):
        result = runtime.handle_user_prompt(self.event(prompt=prompt), self.store)
        self.assertIn("hookSpecificOutput", result)
        state = self.store.load(self.session_id)
        self.assertIsNotNone(state)
        return state

    @staticmethod
    def marker(summary: str = "tests and review passed", outcome: str = "completed") -> str:
        booleans = (
            '"requirements_met":true,"verification_passed":true,'
            '"no_material_improvements":true'
            if outcome == "completed"
            else '"requirements_met":false,"verification_passed":false,'
            '"no_material_improvements":false'
        )
        return (
            f'<ralph-finite-status>{{"outcome":"{outcome}",{booleans},'
            f'"summary":"{summary}","evidence":["python tests: passed"]'
            "}</ralph-finite-status>"
        )

    def record_verification(self, turn_id: str = "turn-1"):
        return runtime.handle_post_tool(
            self.event(
                turn_id=turn_id,
                tool_name="Bash",
                tool_input={"command": "python3 -m unittest"},
                tool_response="Ran 42 tests in 2.0s\n\nOK",
            ),
            self.store,
        )

    def test_duration_parser_supports_compound_english_and_korean(self):
        english = "$ralph-timed 1h 30m -- improve tests"
        match = runtime.TRIGGER_RE.search(english)
        self.assertIsNotNone(match)
        self.assertEqual(runtime.parse_duration_seconds(english, match.end()), 5400)

        korean = "$ralph-timed 2시간 15분 -- 테스트 개선"
        match = runtime.TRIGGER_RE.search(korean)
        self.assertIsNotNone(match)
        self.assertEqual(runtime.parse_duration_seconds(korean, match.end()), 8100)

    def test_timed_without_duration_does_not_activate(self):
        result = runtime.handle_user_prompt(
            self.event(prompt="$ralph-timed -- improve this repository"), self.store
        )
        self.assertEqual(result, {})
        self.assertIsNone(self.store.load(self.session_id))

    def test_namespaced_plugin_skill_token_activates(self):
        state = self.activate(
            "\n\n$easy-ralphs:ralph-finite -- to verify the installed plugin"
        )
        self.assertEqual(state["mode"], "finite")
        self.assertEqual(state["task"], "to verify the installed plugin")

    def test_serialized_skill_chip_activates_at_prompt_start(self):
        state = self.activate(
            "[$easy-ralphs:ralph-timed](/installed/skills/ralph-timed/SKILL.md) "
            "30m -- work, verify, and improve this task."
        )
        self.assertEqual(state["mode"], "timed")
        self.assertEqual(state["task"], "work, verify, and improve this task.")

    def test_documentation_examples_do_not_activate(self):
        prompt = """Document these commands:

```text
$ralph-finite -- finish this task
$ralph-infinite -- keep reviewing
$ralph-timed 30m -- work for a while
```
"""
        result = runtime.handle_user_prompt(self.event(prompt=prompt), self.store)
        self.assertEqual(result, {})
        self.assertIsNone(self.store.load(self.session_id))

    def test_fenced_command_at_prompt_start_does_not_activate(self):
        prompt = """```text
$ralph-finite -- this is only an example
```"""
        result = runtime.handle_user_prompt(self.event(prompt=prompt), self.store)
        self.assertEqual(result, {})
        self.assertIsNone(self.store.load(self.session_id))

    def test_inline_skill_mentions_do_not_activate(self):
        prompts = (
            "Explain $ralph-finite -- without running it.",
            "$ralph-finite is a skill -- document it.",
            "$ralph-timed time: 30m -- document this invalid syntax.",
            "$ralph-infinite",
        )
        for index, prompt in enumerate(prompts):
            session_id = f"mention-{index}"
            result = runtime.handle_user_prompt(
                self.event(session_id=session_id, prompt=prompt), self.store
            )
            self.assertEqual(result, {})
            self.assertIsNone(self.store.load(session_id))

    def test_infinite_continues_repeatedly_inside_same_turn(self):
        self.activate("$ralph-infinite -- improve this repository")
        first = runtime.handle_stop(
            self.event(stop_hook_active=False, last_assistant_message="Everything is complete."),
            self.store,
        )
        self.assertEqual(first["decision"], "block")

        same_turn_continuation = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message="No change needed."),
            self.store,
        )
        self.assertEqual(same_turn_continuation["decision"], "block")
        self.assertEqual(self.store.load(self.session_id)["iteration"], 2)

    def test_explicit_stop_cancels_active_loop(self):
        self.activate("$ralph-infinite -- improve this repository")
        result = runtime.handle_user_prompt(
            self.event(prompt="ralph-stop"), self.store
        )
        self.assertIn("cancelled", json.dumps(result))
        self.assertEqual(self.store.load(self.session_id)["status"], "cancelled")
        self.assertEqual(
            runtime.handle_stop(self.event(last_assistant_message="done"), self.store), {}
        )

    def test_natural_language_does_not_cancel_active_loop(self):
        self.activate("$ralph-infinite -- improve this repository")
        result = runtime.handle_user_prompt(
            self.event(prompt="Ralph 중지해줘"), self.store
        )
        self.assertIn("ACTIVE", json.dumps(result))
        self.assertEqual(self.store.load(self.session_id)["status"], "active")

    def test_explicit_stop_tombstone_survives_lock_contention(self):
        self.activate("$ralph-finite -- improve this repository")
        entered = threading.Event()

        def hold_lock():
            with self.store.lock(self.session_id):
                entered.set()
                time.sleep(0.8)

        worker = threading.Thread(target=hold_lock)
        worker.start()
        entered.wait(timeout=1)
        result = runtime.handle_user_prompt(
            self.event(prompt="ralph-stop"), self.store
        )
        self.assertIn("recorded durably", json.dumps(result))
        self.assertEqual(
            self.store.interrupt_reason(self.session_id), "explicit-user-stop"
        )
        worker.join(timeout=2)

        self.assertEqual(runtime.handle_stop(self.event(), self.store), {})
        state = self.store.load(self.session_id)
        self.assertEqual(state["status"], "cancelled")
        self.assertEqual(state["end_reason"], "explicit-user-stop")

    def test_stop_without_active_loop_is_noop_and_never_activates(self):
        for index, prompt in enumerate(
            (
                "ralph-stop",
                "$ralph-finite --stop",
                "$ralph-infinite --stop",
                "$ralph-timed --stop",
            )
        ):
            session_id = f"inactive-{index}"
            result = runtime.handle_user_prompt(
                self.event(session_id=session_id, prompt=prompt), self.store
            )
            self.assertIn("No active Ralph", json.dumps(result))
            self.assertIsNone(self.store.load(session_id))
            self.assertFalse(self.store.is_interrupted(session_id))

    def test_timed_expiry_stops_and_denies_new_tools(self):
        state = self.activate("$ralph-timed 10s -- improve this repository")
        state["deadline_at"] = runtime.isoformat(
            runtime.utc_now() - dt.timedelta(seconds=1)
        )
        self.store.save(state)

        denied = runtime.handle_pre_tool(
            self.event(tool_name="Bash", tool_input={"command": "echo x"}), self.store
        )
        decision = denied["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertEqual(self.store.load(self.session_id)["status"], "expired")

        denied_again = runtime.handle_pre_tool(
            self.event(tool_name="Bash", tool_input={"command": "echo y"}), self.store
        )
        self.assertEqual(
            denied_again["hookSpecificOutput"]["permissionDecision"], "deny"
        )

        later_turn = runtime.handle_pre_tool(
            self.event(
                turn_id="turn-2",
                tool_name="Bash",
                tool_input={"command": "git status"},
            ),
            self.store,
        )
        self.assertEqual(later_turn, {})

    def test_timed_expiry_at_stop_does_not_continue(self):
        state = self.activate("$ralph-timed 10s -- improve this repository")
        state["deadline_at"] = runtime.isoformat(
            runtime.utc_now() - dt.timedelta(seconds=1)
        )
        self.store.save(state)
        result = runtime.handle_stop(
            self.event(last_assistant_message="pass complete"), self.store
        )
        self.assertNotIn("decision", result)
        self.assertEqual(self.store.load(self.session_id)["status"], "expired")

    def test_timed_continues_repeatedly_in_same_turn_before_deadline(self):
        self.activate("$ralph-timed 10m -- improve this repository")
        first = runtime.handle_stop(
            self.event(stop_hook_active=False, last_assistant_message="pass one"), self.store
        )
        second = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message="pass two"), self.store
        )
        self.assertEqual(first["decision"], "block")
        self.assertEqual(second["decision"], "block")
        self.assertEqual(self.store.load(self.session_id)["iteration"], 2)

    def test_timed_expiry_after_running_tool_marks_state_expired(self):
        state = self.activate("$ralph-timed 10s -- improve this repository")
        state["deadline_at"] = runtime.isoformat(
            runtime.utc_now() - dt.timedelta(seconds=1)
        )
        self.store.save(state)
        result = runtime.handle_post_tool(
            self.event(tool_name="Bash", tool_response={"exit_code": 0}), self.store
        )
        self.assertIn("deadline elapsed", json.dumps(result))
        self.assertEqual(self.store.load(self.session_id)["status"], "expired")

    def test_finite_requires_two_unchanged_convergence_passes(self):
        self.activate("$ralph-finite -- finish and verify this repository")
        self.record_verification()
        marker = self.marker()
        first = runtime.handle_stop(
            self.event(stop_hook_active=False, last_assistant_message=marker), self.store
        )
        self.assertEqual(first["decision"], "block")
        self.assertEqual(self.store.load(self.session_id)["status"], "verifying")

        self.record_verification()
        second = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message=marker), self.store
        )
        self.assertNotIn("decision", second)
        self.assertEqual(self.store.load(self.session_id)["status"], "completed")

    def test_finite_requires_observed_and_fresh_verification_evidence(self):
        self.activate("$ralph-finite -- finish and verify this repository")
        marker = self.marker()
        without_evidence = runtime.handle_stop(
            self.event(last_assistant_message=marker), self.store
        )
        self.assertEqual(without_evidence["decision"], "block")
        self.assertIn("at least one relevant verification", without_evidence["reason"])

        self.record_verification()
        candidate = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message=marker), self.store
        )
        self.assertEqual(candidate["decision"], "block")
        stale = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message=marker), self.store
        )
        self.assertEqual(stale["decision"], "block")
        self.assertIn("fresh independent audit", stale["reason"])

    def test_relevant_bash_is_an_audit_receipt_even_without_structured_exit_code(self):
        self.activate("$ralph-finite -- finish and verify this repository")
        runtime.handle_post_tool(
            self.event(
                tool_name="Bash",
                tool_input={"command": "python3 -m unittest"},
                tool_response="FAILED (failures=1)",
            ),
            self.store,
        )
        runtime.handle_post_tool(
            self.event(
                tool_name="Bash",
                tool_input={"command": "echo looks-good"},
                tool_response={"exit_code": 0, "output": "looks-good"},
            ),
            self.store,
        )
        state = self.store.load(self.session_id)
        self.assertEqual(state["audit_seq"], 1)
        self.assertEqual(state["recent_evidence"][-1]["kind"], "observation")

    def test_masked_or_unrelated_bash_does_not_create_audit_receipt(self):
        self.activate("$ralph-finite -- finish and verify this repository")
        for command in ("pytest || true", "echo looks-good"):
            runtime.handle_post_tool(
                self.event(
                    tool_name="Bash",
                    tool_input={"command": command},
                    tool_response="looks good",
                ),
                self.store,
            )
        self.assertEqual(self.store.load(self.session_id)["audit_seq"], 0)

    def test_verification_command_classification_rejects_masked_failures(self):
        self.assertTrue(runtime.command_is_verification("python3 -m unittest"))
        self.assertTrue(runtime.command_is_verification("git diff --check"))
        self.assertTrue(runtime.command_is_verification("npm run typecheck"))
        self.assertFalse(runtime.command_is_verification("echo pytest"))
        self.assertFalse(runtime.command_is_verification("pytest || true"))
        self.assertEqual(runtime.response_exit_code("Process exited with code 0"), 0)
        self.assertIsNone(runtime.response_exit_code("HTTP status: 200"))
        self.assertIsNone(runtime.response_exit_code({"exit_code": False}))
        self.assertIsNone(runtime.response_exit_code({"exit_code": 0.5}))

    def test_finite_workspace_change_resets_convergence_candidate(self):
        self.activate("$ralph-finite -- finish and verify this repository")
        self.record_verification()
        marker = self.marker("verified")
        first = runtime.handle_stop(
            self.event(last_assistant_message=marker), self.store
        )
        self.assertEqual(first["decision"], "block")

        (self.cwd / "changed.txt").write_text("new evidence\n", encoding="utf-8")
        self.record_verification()
        second = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message=marker), self.store
        )
        self.assertEqual(second["decision"], "block")
        self.assertEqual(self.store.load(self.session_id)["convergence_streak"], 1)

        self.record_verification()
        third = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message=marker), self.store
        )
        self.assertNotIn("decision", third)
        self.assertEqual(self.store.load(self.session_id)["status"], "completed")

    def test_finite_false_or_malformed_marker_cannot_finish(self):
        self.activate("$ralph-finite -- finish and verify this repository")
        false_marker = (
            '<ralph-finite-status>{"requirements_met":true,'
            '"verification_passed":false,"no_material_improvements":true}'
            "</ralph-finite-status>"
        )
        result = runtime.handle_stop(
            self.event(last_assistant_message=false_marker), self.store
        )
        self.assertEqual(result["decision"], "block")
        self.assertEqual(self.store.load(self.session_id)["status"], "active")

        all_true_but_missing_evidence = (
            '<ralph-finite-status>{"requirements_met":true,'
            '"verification_passed":true,"no_material_improvements":true,'
            '"summary":"claimed"}</ralph-finite-status>'
        )
        converged, _ = runtime.finite_marker(all_true_but_missing_evidence)
        self.assertFalse(converged)

    def test_finite_blocked_and_failed_are_distinct_terminal_outcomes(self):
        for outcome in ("blocked", "failed"):
            session_id = f"terminal-{outcome}"
            runtime.handle_user_prompt(
                self.event(
                    session_id=session_id,
                    prompt="$ralph-finite -- finish this repository",
                ),
                self.store,
            )
            result = runtime.handle_stop(
                self.event(
                    session_id=session_id,
                    last_assistant_message=self.marker(
                        f"terminal {outcome}", outcome=outcome
                    ),
                ),
                self.store,
            )
            self.assertNotIn("decision", result)
            state = self.store.load(session_id)
            self.assertEqual(state["status"], outcome)
            self.assertEqual(state["outcome"], outcome)

    def test_finite_exhausts_at_fixed_pass_budget_without_claiming_completion(self):
        self.activate("$ralph-finite -- finish this repository")
        for _ in range(runtime.MAX_FINITE_PASSES - 1):
            result = runtime.handle_stop(
                self.event(last_assistant_message="Still working."), self.store
            )
            self.assertEqual(result["decision"], "block")

        final = runtime.handle_stop(
            self.event(last_assistant_message="Still working."), self.store
        )
        self.assertNotIn("decision", final)
        state = self.store.load(self.session_id)
        self.assertEqual(state["status"], "exhausted")
        self.assertEqual(state["outcome"], "exhausted")
        self.assertNotIn("final_marker", state)

    def test_finite_can_complete_on_last_available_pass(self):
        state = self.activate("$ralph-finite -- finish this repository")
        state["iteration"] = runtime.MAX_FINITE_PASSES - 2
        self.store.save(state)

        self.record_verification()
        candidate = runtime.handle_stop(
            self.event(last_assistant_message=self.marker()), self.store
        )
        self.assertEqual(candidate["decision"], "block")

        self.record_verification()
        completed = runtime.handle_stop(
            self.event(stop_hook_active=True, last_assistant_message=self.marker()),
            self.store,
        )
        self.assertNotIn("decision", completed)
        state = self.store.load(self.session_id)
        self.assertEqual(state["iteration"], runtime.MAX_FINITE_PASSES)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["outcome"], "completed")

    def test_session_end_interrupts_loop(self):
        self.activate("$ralph-infinite -- improve this repository")
        runtime.handle_session_end(self.event(), self.store)
        self.assertEqual(self.store.load(self.session_id)["status"], "interrupted")

    def test_session_end_tombstone_survives_lock_contention(self):
        self.activate("$ralph-infinite -- improve this repository")
        entered = threading.Event()

        def hold_lock():
            with self.store.lock(self.session_id):
                entered.set()
                time.sleep(0.8)

        worker = threading.Thread(target=hold_lock)
        worker.start()
        entered.wait(timeout=1)
        runtime.handle_session_end(self.event(), self.store)
        worker.join(timeout=2)

        self.assertTrue(self.store.is_interrupted(self.session_id))
        self.assertEqual(runtime.handle_stop(self.event(), self.store), {})
        self.assertEqual(self.store.load(self.session_id)["status"], "interrupted")

        restarted = runtime.handle_user_prompt(
            self.event(prompt="$ralph-infinite -- start a new deliberate run"), self.store
        )
        self.assertIn("ACTIVE", json.dumps(restarted))
        self.assertFalse(self.store.is_interrupted(self.session_id))
        self.assertEqual(self.store.load(self.session_id)["status"], "active")

    def test_full_stored_task_is_reinjected_without_four_kib_truncation(self):
        task = "x" * 8_000
        state = self.activate(f"$ralph-infinite -- {task}")
        context = runtime.mode_context(state)
        self.assertIn(task, context)

    def test_workspace_fingerprint_never_uses_unbounded_read_bytes(self):
        (self.cwd / "large.bin").write_bytes(b"x" * (2 * 1024 * 1024))
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
            fingerprint = runtime.workspace_fingerprint(self.cwd)
        self.assertEqual(len(fingerprint), 64)

    def test_command_hook_protocol_emits_one_json_object(self):
        env = os.environ.copy()
        env["EASY_RALPHS_DATA"] = str(self.root / "cli-data")
        event = self.event(prompt="$ralph-infinite -- inspect the code")
        result = subprocess.run(
            [sys.executable, str(RUNTIME_PATH), "user-prompt-submit"],
            input=json.dumps(event),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0])
        self.assertEqual(
            payload["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit"
        )

    def test_command_hook_finite_converges_with_model_facing_bash_output(self):
        data_root = self.root / "cli-finite-data"
        env = os.environ.copy()
        env["EASY_RALPHS_DATA"] = str(data_root)

        def call(handler: str, **extra):
            event = self.event(**extra)
            result = subprocess.run(
                [sys.executable, str(RUNTIME_PATH), handler],
                input=json.dumps(event),
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        call(
            "user-prompt-submit",
            prompt="$ralph-finite -- finish and verify this repository",
        )
        call(
            "post-tool-use",
            tool_name="Bash",
            tool_input={"command": "npm test"},
            tool_response="42 tests passed",
        )
        first = call("stop", last_assistant_message=self.marker())
        self.assertEqual(first["decision"], "block")

        call(
            "post-tool-use",
            tool_name="Bash",
            tool_input={"command": "git diff --check"},
            tool_response="No output",
        )
        second = call(
            "stop",
            stop_hook_active=True,
            last_assistant_message=self.marker("fresh audit passed"),
        )
        self.assertNotIn("decision", second)

        state = runtime.StateStore(data_root).load(self.session_id)
        self.assertIsNotNone(state)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["audit_seq"], 2)


if __name__ == "__main__":
    unittest.main()
