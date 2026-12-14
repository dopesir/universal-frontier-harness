"""Regression tests for Antigravity 2.x, Agent Plugins 1.1.0, and multi-host hook contracts."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.contract import Contract, Criterion, save_contract
from core.fast_lint import lint_file
from core.policy import classify_action


def _run_hook(hook_rel_path: str, payload: dict, cwd: Path | None = None) -> dict:
    hook_path = ROOT / hook_rel_path
    proc = subprocess.run(
        [sys.executable, str(hook_path)],
        cwd=str(cwd or ROOT),
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError(f"{hook_rel_path} exited {proc.returncode}: {proc.stderr}")
    try:
        return json.loads(proc.stdout.strip() or "{}")
    except json.JSONDecodeError as e:
        raise AssertionError(f"{hook_rel_path} emitted invalid JSON: {proc.stdout!r}") from e


class TestAntigravityHookContracts(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(tempfile.mkdtemp(prefix="ufh_agy_test_"))
        self.conv_id = "conv-agy-test-001"
        self.session_dir = self.workspace / ".agents" / "sessions" / self.conv_id

    def tearDown(self):
        shutil.rmtree(self.workspace, ignore_errors=True)

    def test_classify_action_antigravity_v2_and_multi_host_tools(self):
        # Antigravity 2.x uppercase Path parameter
        r = classify_action("read_file", {"Path": "src/app.py", "StartLine": 1}, base_dir=self.workspace)
        self.assertEqual(r.kind, "read")
        self.assertTrue(r.paths and r.paths[0].endswith("app.py"))

        w = classify_action("write_file", {"Path": "src/new.py", "Content": "x=1"}, base_dir=self.workspace)
        self.assertEqual(w.kind, "write")
        self.assertTrue(w.paths and w.paths[0].endswith("new.py"))

        e = classify_action("edit_file", {"Path": "src/app.py", "Edits": [{"Target": "a", "Replacement": "b"}]}, base_dir=self.workspace)
        self.assertEqual(e.kind, "write")
        self.assertTrue(e.paths and e.paths[0].endswith("app.py"))

        # Future semantic tool rename fallback
        f = classify_action("patch_file", {"Path": "src/app.py"}, base_dir=self.workspace)
        self.assertEqual(f.kind, "write")
        self.assertTrue(f.paths and f.paths[0].endswith("app.py"))

        # Claude Code snake_case args
        cc = classify_action("Edit", {"file_path": "src/app.py"}, base_dir=self.workspace)
        self.assertEqual(cc.kind, "write")
        self.assertTrue(cc.paths and cc.paths[0].endswith("app.py"))

    def test_pre_tool_enforces_read_before_write_on_antigravity_v2(self):
        target_file = self.workspace / "app.py"
        target_file.write_text("x = 1\n", encoding="utf-8")

        # 1. Blind edit_file before read_file -> MUST deny
        res_deny = _run_hook(
            "hooks/pre_tool.py",
            {
                "hookEventName": "PreToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {
                    "id": "tc_1",
                    "name": "edit_file",
                    "args": {"Path": str(target_file), "Target": "x = 1", "Replacement": "x = 2"},
                },
            },
        )
        self.assertEqual(res_deny.get("decision"), "deny")
        self.assertIn("Read-before-write", res_deny.get("reason", ""))

        # 2. Read via read_file using relative path against cwd
        res_read = _run_hook(
            "hooks/pre_tool.py",
            {
                "hookEventName": "PreToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {
                    "id": "tc_2",
                    "name": "read_file",
                    "args": {"Path": "app.py"},
                },
            },
        )
        self.assertEqual(res_read.get("decision"), "allow")
        self.assertTrue((self.session_dir / "reads.jsonl").is_file())

        # 3. Now edit_file with absolute (even differently-cased on Windows) path -> MUST allow
        alt_path = str(target_file)
        if os.name == "nt" and len(alt_path) >= 2 and alt_path[1] == ":":
            alt_path = alt_path[0].swapcase() + alt_path[1:]
        res_allow = _run_hook(
            "hooks/pre_tool.py",
            {
                "hookEventName": "PreToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {
                    "id": "tc_3",
                    "name": "edit_file",
                    "args": {"Path": alt_path, "Target": "x = 1", "Replacement": "x = 2"},
                },
            },
        )
        self.assertEqual(res_allow.get("decision"), "allow")

    def test_post_tool_rejects_failed_or_non_test_commands_and_uses_strict_protojson(self):
        # 1. Failing command in Antigravity 2.x uses `error` + `result`, NO `exitCode`
        res_fail = _run_hook(
            "hooks/post_tool.py",
            {
                "hookEventName": "PostToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_4", "name": "run_command", "args": {"CommandLine": "python -m unittest discover tests"}},
                "result": "Command exited with code 1.\n\nFAILED (failures=2)\n",
                "error": "exit status 1",
            },
        )
        self.assertEqual(res_fail, {})
        ev_file = self.session_dir / "evidence.jsonl"
        self.assertFalse(ev_file.is_file(), "Failing test must NOT be recorded in evidence.jsonl")

        # 2. Non-test command mentioning 'check' or 'lint_guard' must NOT create AUTO_TEST evidence
        _run_hook(
            "hooks/post_tool.py",
            {
                "hookEventName": "PostToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_5", "name": "run_command", "args": {"CommandLine": "git add scripts/lint_guard.py"}},
                "result": "Command exited with code 0.",
                "error": "",
            },
        )
        self.assertFalse(ev_file.is_file(), "Non-test command must NOT create AUTO_TEST evidence")

        # 3. Background task still running must NOT create passing evidence
        _run_hook(
            "hooks/post_tool.py",
            {
                "hookEventName": "PostToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_6", "name": "run_command", "args": {"CommandLine": "python -m unittest discover tests"}},
                "result": "Tool is running as a background task with task id: task-1",
                "error": "",
            },
        )
        self.assertFalse(ev_file.is_file(), "Running background task must NOT create passing evidence")

        # 4. Syntax error in edited .py uses `overwriteResult` (NEVER invalid `injectSteps`) and records mutation
        bad_py = self.workspace / "broken.py"
        bad_py.write_text("def broken(\n    pass\n", encoding="utf-8")
        res_lint = _run_hook(
            "hooks/post_tool.py",
            {
                "hookEventName": "PostToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_7", "name": "edit_file", "args": {"Path": str(bad_py)}},
                "result": "Edited broken.py.",
                "error": "",
            },
        )
        self.assertNotIn("injectSteps", res_lint)
        self.assertIn("overwriteResult", res_lint)
        self.assertIn("SYNTAX DEFECT", res_lint["overwriteResult"])
        self.assertTrue((self.session_dir / "mutations.jsonl").is_file())

        # 5. Fixing broken.py resolves its prior write syntax defect and TDD allows re-running the test suite!
        bad_py.write_text("def fixed():\n    return 1\n", encoding="utf-8")
        res_fixed = _run_hook(
            "hooks/post_tool.py",
            {
                "hookEventName": "PostToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_8", "name": "edit_file", "args": {"Path": str(bad_py)}},
                "result": "Edited broken.py.",
                "error": "",
            },
        )
        self.assertEqual(res_fixed, {})

        # PreToolUse must NOT deadlock re-running `python -m unittest discover tests` after editing code!
        res_rerun = _run_hook(
            "hooks/pre_tool.py",
            {
                "hookEventName": "PreToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_9", "name": "run_command", "args": {"CommandLine": "python -m unittest discover tests"}},
            },
        )
        self.assertEqual(res_rerun.get("decision"), "allow")

        # 6. Genuine passing test command records AUTO_TEST evidence
        _run_hook(
            "hooks/post_tool.py",
            {
                "hookEventName": "PostToolUse",
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
                "cwd": str(self.workspace),
                "toolCall": {"id": "tc_10", "name": "run_command", "args": {"CommandLine": "python -m unittest discover tests"}},
                "result": "Command exited with code 0.\nRan 52 tests\nOK",
                "error": "",
            },
        )
        self.assertTrue(ev_file.is_file())

    def test_pre_invocation_uses_system_message_and_debounces(self):
        mem_dir = self.workspace / ".agents" / "memory"
        mem_dir.mkdir(parents=True)
        task_state = mem_dir / "task_state.md"
        task_state.write_text("# Task State\n\nActive objective: Verify Antigravity 2.x compatibility thoroughly across all hooks.\n", encoding="utf-8")

        # invocationNum == 0 -> injects official systemMessage object (not deprecated ephemeralMessage)
        out0 = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        steps = out0.get("injectSteps", [])
        self.assertEqual(len(steps), 1)
        self.assertIn("systemMessage", steps[0])
        self.assertIsInstance(steps[0]["systemMessage"], dict)
        self.assertIn("systemMessage", steps[0]["systemMessage"])
        self.assertNotIn("ephemeralMessage", steps[0])

        # invocationNum == 1 (same turn after tool call) -> debounced to {}
        out1 = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 1,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(out1, {})

        # invocationNum == 0 on next turn with unchanged task_state.md -> deduplicated to {}
        out2 = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(out2, {})

        # When task_state.md changes -> re-injects cleanly
        task_state.write_text("# Task State\n\nActive objective: New phase started — fix stop gate and post tool hooks cleanly.\n", encoding="utf-8")
        out3 = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(len(out3.get("injectSteps", [])), 1)

    def test_stop_gate_respects_termination_reason_and_continuation(self):
        save_contract(
            self.session_dir,
            Contract(
                task_id="T-STOP",
                description="Stop test",
                acceptance_criteria=[Criterion(id="AC1", statement="Tests pass")],
            ),
        )

        # User cancel must NEVER be blocked
        out_cancel = _run_hook(
            "hooks/stop_gate.py",
            {
                "hookEventName": "Stop",
                "executionNum": 0,
                "terminationReason": "USER_CANCELED",
                "fullyIdle": True,
                "continuationActive": False,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(out_cancel.get("decision"), "allow")

        # Token budget exceeded must NEVER be blocked
        out_budget = _run_hook(
            "hooks/stop_gate.py",
            {
                "hookEventName": "Stop",
                "executionNum": 0,
                "terminationReason": "MAX_TOKEN_BUDGET_EXCEEDED",
                "fullyIdle": True,
                "continuationActive": False,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(out_budget.get("decision"), "allow")

        # Normal NO_TOOL_CALL with missing evidence -> blocks cleanly
        out_block = _run_hook(
            "hooks/stop_gate.py",
            {
                "hookEventName": "Stop",
                "executionNum": 0,
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
                "continuationActive": False,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(out_block.get("decision"), "continue")

        # Loop protection: continuationActive=True after cycle_count >= 2 allows stop cleanly
        _run_hook(
            "hooks/stop_gate.py",
            {
                "hookEventName": "Stop",
                "executionNum": 1,
                "terminationReason": "NO_TOOL_CALL",
                "continuationActive": True,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        out_loop = _run_hook(
            "hooks/stop_gate.py",
            {
                "hookEventName": "Stop",
                "executionNum": 2,
                "terminationReason": "NO_TOOL_CALL",
                "continuationActive": True,
                "conversationId": self.conv_id,
                "workspacePaths": [str(self.workspace)],
            },
        )
        self.assertEqual(out_loop.get("decision"), "allow")

    def test_portable_snake_case_payload_and_validator_filter(self):
        # Portable 1.1.0 / Claude Code envelope (`tool_name`, `tool_input`, `session_id`, `cwd`)
        target_file = self.workspace / "portable.py"
        target_file.write_text("a = 1\n", encoding="utf-8")

        deny = _run_hook(
            "hooks/pre_tool.py",
            {
                "hook_event_name": "PreToolUse",
                "session_id": "portable-sess",
                "cwd": str(self.workspace),
                "tool_name": "Edit",
                "tool_input": {"file_path": "portable.py"},
            },
        )
        self.assertEqual(deny.get("decision"), "deny")

        # git commit mentioning pytest must not log evidence
        _run_hook(
            "hooks/post_tool.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "portable-sess",
                "cwd": str(self.workspace),
                "tool_name": "Bash",
                "tool_input": {"command": "git commit -m 'fix pytest hook'"},
                "result": "Command exited with code 0.",
                "error": "",
            },
        )
        ev_file = self.workspace / ".agents" / "sessions" / "portable-sess" / "evidence.jsonl"
        self.assertFalse(ev_file.is_file())

    def test_fast_lint_exempts_yaml_and_shell_comments(self):
        yml = self.workspace / "config.yaml"
        yml.write_text("# Don't delete this key\nname: test\n", encoding="utf-8")
        res_yml = lint_file(yml)
        self.assertTrue(res_yml.valid, f"YAML false-positive: {res_yml.errors}")

        sh = self.workspace / "run.sh"
        sh.write_text("#!/bin/bash\n# It's fine\necho hello\n", encoding="utf-8")
        res_sh = lint_file(sh)
        self.assertTrue(res_sh.valid, f"Shell false-positive: {res_sh.errors}")

    def test_init_harness_places_workspace_hooks_json_at_agents_root(self):
        proj = self.workspace / "sample_proj"
        proj.mkdir()
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "init_harness.py"), str(proj)],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((proj / ".agents" / "hooks.json").is_file())


if __name__ == "__main__":
    unittest.main()
