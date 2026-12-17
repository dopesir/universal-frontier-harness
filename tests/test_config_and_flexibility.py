"""TDD tests for layered harness configuration, multi-protocol hook stability, and safe upgrades."""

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


def _run_hook(hook_rel_path: str, payload: dict, cwd: Path | None = None, env: dict | None = None) -> dict:
    hook_path = ROOT / hook_rel_path
    proc_env = os.environ.copy()
    if env:
        proc_env.update(env)
    proc = subprocess.run(
        [sys.executable, str(hook_path)],
        cwd=str(cwd or ROOT),
        env=proc_env,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError(f"{hook_rel_path} exited {proc.returncode}: {proc.stderr}")
    return json.loads(proc.stdout.strip() or "{}")


class TestHarnessFlexibilityAndStability(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(tempfile.mkdtemp(prefix="ufh_flex_test_"))
        self.fake_home = Path(tempfile.mkdtemp(prefix="ufh_fake_home_"))
        self.env = {
            "UFH_GLOBAL_CONFIG": str(self.fake_home / "harness.json"),
        }

    def tearDown(self):
        shutil.rmtree(self.workspace, ignore_errors=True)
        shutil.rmtree(self.fake_home, ignore_errors=True)

    def test_layered_config_overrides_tools_and_validators(self):
        from core.config import load_harness_config
        from core.policy import classify_action

        # Global config adds a future IDE tool name & threshold
        (self.fake_home / "harness.json").write_text(
            json.dumps({
                "hooks": {"circuit_breaker_threshold": 4},
                "tools": {"extra_write_tools": ["future_refactor_tool"]},
                "validators": {"extra_commands": ["mix test"]},
            }),
            encoding="utf-8",
        )
        # Workspace config overrides threshold and adds extra read tool
        agents = self.workspace / ".agents"
        agents.mkdir()
        (agents / "harness.json").write_text(
            json.dumps({
                "hooks": {"circuit_breaker_threshold": 3},
                "tools": {"extra_read_tools": ["future_peek_tool"]},
            }),
            encoding="utf-8",
        )

        cfg = load_harness_config(self.workspace, global_config_path=self.fake_home / "harness.json")
        self.assertEqual(cfg["hooks"]["circuit_breaker_threshold"], 3)
        self.assertIn("future_refactor_tool", cfg["tools"]["extra_write_tools"])
        self.assertIn("future_peek_tool", cfg["tools"]["extra_read_tools"])
        self.assertIn("mix test", cfg["validators"]["extra_commands"])

        # classify_action honors config-defined tools seamlessly
        w = classify_action("future_refactor_tool", {"Path": "src/a.py"}, base_dir=self.workspace, config=cfg)
        self.assertEqual(w.kind, "write")
        r = classify_action("future_peek_tool", {"Path": "src/a.py"}, base_dir=self.workspace, config=cfg)
        self.assertEqual(r.kind, "read")

    def test_portable_vs_antigravity_post_tool_output_schema(self):
        bad_py = self.workspace / "broken.py"
        bad_py.write_text("def oops(\n    pass\n", encoding="utf-8")

        # Portable 1.1.0 / Claude Code snake_case envelope expects `additional_context`, NOT `overwriteResult`
        res_portable = _run_hook(
            "hooks/post_tool.py",
            {
                "hook_event_name": "PostToolUse",
                "session_id": "sess-port-1",
                "cwd": str(self.workspace),
                "tool_name": "Edit",
                "tool_input": {"file_path": str(bad_py)},
                "tool_result": "File edited.",
            },
            env=self.env,
        )
        self.assertIn("additional_context", res_portable)
        self.assertNotIn("overwriteResult", res_portable)
        self.assertIn("SYNTAX DEFECT", res_portable["additional_context"])

    def test_workspace_hooks_json_executes_directly_from_agents_cwd(self):
        proj = self.workspace / "demo_proj"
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

        # Antigravity guarantees hook cwd == directory containing hooks.json (<proj>/.agents)
        hooks_data = json.loads((proj / ".agents" / "hooks.json").read_text(encoding="utf-8"))
        cmd_str = hooks_data["universal-frontier-runtime"]["PreToolUse"][0]["hooks"][0]["command"]
        script_rel = cmd_str.split()[-1]
        hook_res = subprocess.run(
            [sys.executable, script_rel],
            cwd=str(proj / ".agents"),
            input=json.dumps({
                "hookEventName": "PreToolUse",
                "conversationId": "cwd-check",
                "workspacePaths": [str(proj)],
                "cwd": str(proj),
                "toolCall": {"name": "read_file", "args": {"Path": "README.md"}},
            }),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(hook_res.returncode, 0, f"Hook command failed from .agents/ cwd: {hook_res.stderr}")
        self.assertEqual(json.loads(hook_res.stdout).get("decision"), "allow")

    def test_init_harness_update_preserves_memory_and_custom_config(self):
        proj = self.workspace / "upgrade_proj"
        proj.mkdir()
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "init_harness.py"), str(proj)],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
        )

        # Simulate user customizations + stale core module + active memory
        mem_file = proj / ".agents" / "memory" / "task_state.md"
        mem_file.write_text("# Task State\n\nCustom user work in progress.\n", encoding="utf-8")
        custom_cfg = proj / ".agents" / "harness.json"
        custom_cfg.write_text('{"hooks": {"circuit_breaker_threshold": 5}}', encoding="utf-8")
        (proj / ".agents" / "core" / "policy.py").write_text("# stale v7.0 copy\n", encoding="utf-8")

        upd = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "init_harness.py"), str(proj), "--update"],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(upd.returncode, 0, upd.stderr)

        # Memory & harness.json untouched; stale core replaced cleanly
        self.assertIn("Custom user work in progress", mem_file.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(custom_cfg.read_text(encoding="utf-8"))["hooks"]["circuit_breaker_threshold"], 5)
        self.assertIn("extract_hook_context", (proj / ".agents" / "core" / "policy.py").read_text(encoding="utf-8"))

    def test_session_start_handled_cleanly_in_pre_invocation(self):
        mem_dir = self.workspace / ".agents" / "memory"
        mem_dir.mkdir(parents=True)
        (mem_dir / "task_state.md").write_text(
            "# Task State\n\nActive objective: Verify SessionStart across Antigravity and Agent Plugins 1.1.0.\n",
            encoding="utf-8",
        )

        out_agy = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hookEventName": "SessionStart",
                "conversationId": "ss-1",
                "workspacePaths": [str(self.workspace)],
            },
            env=self.env,
        )
        self.assertIn("injectSteps", out_agy)
        self.assertIn("systemMessage", out_agy["injectSteps"][0])

        out_port = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hook_event_name": "SessionStart",
                "session_id": "ss-2",
                "cwd": str(self.workspace),
            },
            env=self.env,
        )
        self.assertIn("additional_context", out_port)
        self.assertNotIn("injectSteps", out_port)

    def test_extensions_pre_invocation_executes_user_helper_script(self):
        mem_dir = self.workspace / ".agents" / "memory"
        mem_dir.mkdir(parents=True)
        (mem_dir / "task_state.md").write_text(
            "# Task State\n\nActive objective: Verify extension helper execution on PreInvocation.\n",
            encoding="utf-8",
        )
        helper_dir = self.fake_home / "my helper dir"
        helper_dir.mkdir(parents=True)
        marker_file = self.fake_home / "ext_marker.json"
        helper_script = helper_dir / "helper_hook.py"
        helper_script.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "payload = json.loads(sys.stdin.read() or '{}')\n"
            f"Path({str(marker_file)!r}).write_text(json.dumps({{'cid': payload.get('conversationId', '')}}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        (self.fake_home / "harness.json").write_text(
            json.dumps({
                "extensions": {
                    "pre_invocation": [
                        {
                            "command": f'{{python}} "{helper_script}"',
                            "timeout": 3,
                            "enabled": True,
                        }
                    ]
                }
            }),
            encoding="utf-8",
        )

        out = _run_hook(
            "hooks/pre_invocation.py",
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "conversationId": "ext-cid-99",
                "workspacePaths": [str(self.workspace)],
            },
            env=self.env,
        )
        self.assertIn("injectSteps", out)
        self.assertTrue(marker_file.is_file(), "User extension helper script in spaced path did not execute")
        recorded = json.loads(marker_file.read_text(encoding="utf-8"))
        self.assertEqual(recorded["cid"], "ext-cid-99")


if __name__ == "__main__":
    unittest.main()
