#!/usr/bin/env python3
"""Post-tool hook: Deterministic validation and evidence ledger recorder.

Compatible with Antigravity 2.x (strict protojson `result` / `error` / `overwriteResult`),
Agent Plugins 1.1.0, and Claude Code tool envelopes:
1. Runs sub-15ms fast AST/syntax linter on mutated files and surfaces alerts via `overwriteResult`
2. Appends passing validator outputs to evidence.jsonl (strictly filtering non-test/failed/background runs)
3. Logs failures and action fingerprints to failures.jsonl and resolves defects upon clean repair
4. Records mutation timestamps to enforce evidence freshness and reset TDD command latches
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Robust core import resolution (supports both root and .agents layouts)
_here = Path(__file__).resolve().parent
for _candidate in [_here.parent, _here.parent.parent]:
    if (_candidate / "core").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from core.evidence import append_evidence
from core.fast_lint import lint_file
from core.policy import action_fingerprint, classify_action, extract_hook_context, normalize_path
from core.stop_gate import mark_failures_resolved

_VALIDATOR_PATTERNS = (
    re.compile(r"(?:^|\s|/)(?:pytest|py\.test|unittest|vitest|jest|mocha|playwright|eslint|ruff|flake8|mypy|pyright|tsc)(?:\s|$)"),
    re.compile(r"\bnpm\s+(?:test|t|run\s+(?:test|lint|typecheck|check))\b"),
    re.compile(r"\b(?:npx|pnpm|yarn|bun)\s+(?:test|tsc|jest|vitest|eslint|playwright)\b"),
    re.compile(r"\b(?:python3?|py)\s+-m\s+(?:unittest|pytest|core\.fast_lint|compileall)\b"),
    re.compile(r"\b(?:cargo\s+test|go\s+test|gradlew(?:\.bat)?\s+.*(?:test|lint|check))\b"),
    re.compile(r"(?:^|\s|/)(?:verify_harness\.py|lint_guard\.py|eval[/\\]runner\.py)(?:\s|$)"),
    re.compile(r"\bnode\s+--test\b"),
)

_EXIT_CODE_RE = re.compile(r"Command exited with code\s+(-?\d+)")


def _configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def get_session_dir(root: Path, conversation_id: str = "") -> Path:
    base = root / ".agents" / "sessions"
    return base / (conversation_id or "default")


def is_validator_command(command: str) -> bool:
    """Returns True only when at least one segment invokes an actual test, typecheck, or lint runner."""
    if not command or not command.strip():
        return False
    segments = re.split(r"\s*(?:;|&&|\|\|)\s*", command.lower())
    for seg in segments:
        s = seg.strip().lstrip("\"'")
        if not s:
            continue
        if s.startswith(("git ", "copy-item", "move-item", "remove-item", "echo ")):
            continue
        if "python -c" in s and "-m unittest" not in s and "-m pytest" not in s:
            continue
        if any(pat.search(s) for pat in _VALIDATOR_PATTERNS):
            return True
    return False


def parse_execution_outcome(payload: dict, res_str: str, err_str: str) -> tuple[bool, bool, int]:
    """Determines (is_background, failed, exit_code) across Antigravity 2.x and legacy hosts."""
    if "Tool is running as a background task" in res_str:
        return True, False, 0

    explicit_exit = payload.get("exitCode")
    if explicit_exit is not None:
        exit_code = int(explicit_exit)
        failed = (exit_code != 0) or ("FAIL (" in res_str)
        return False, failed, exit_code

    if err_str:
        m = _EXIT_CODE_RE.search(res_str)
        exit_code = int(m.group(1)) if m else 1
        return False, True, (exit_code if exit_code != 0 else 1)

    m = _EXIT_CODE_RE.search(res_str)
    if m:
        exit_code = int(m.group(1))
        failed = (exit_code != 0) or ("FAIL (" in res_str) or ("Traceback (most recent call last)" in res_str)
        return False, failed, exit_code

    if "FAIL (" in res_str or "FAILED (" in res_str or "Traceback (most recent call last)" in res_str:
        return False, True, 1

    return False, False, 0


def record_mutation(session_dir: Path, file_path: str, base_dir: Path | None = None) -> str:
    session_dir.mkdir(parents=True, exist_ok=True)
    norm = normalize_path(file_path, base_dir=base_dir)
    mutations_file = session_dir / "mutations.jsonl"
    with open(mutations_file, "a", encoding="utf-8") as f:
        f.write(
            json.dumps({
                "path": norm,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            + "\n"
        )
    return norm


def record_failure(
    session_dir: Path,
    fingerprint: str,
    tool: str,
    error: str,
    *,
    file_path: str = "",
    command: str = "",
) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    failures_file = session_dir / "failures.jsonl"
    rec = {
        "fingerprint": fingerprint,
        "tool": tool,
        "error": error[:300],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "resolved": False,
    }
    if file_path:
        rec["file_path"] = file_path
    if command:
        rec["command"] = command
    with open(failures_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def main() -> None:
    _configure_stdio()
    try:
        if sys.stdin.isatty():
            payload = {}
        else:
            payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({}))
        return

    try:
        conv_id, root, agent_cwd, tool_name, tool_args = extract_hook_context(payload)
        if not tool_name:
            print(json.dumps({}))
            return

        session_dir = get_session_dir(root, conv_id)
        action = classify_action(tool_name, tool_args, base_dir=agent_cwd)
        fingerprint = action_fingerprint(tool_name, tool_args)

        has_result_field = "result" in payload and payload.get("result") is not None
        res_str = str(payload.get("result") or payload.get("toolOutput") or payload.get("tool_result") or "")
        err_str = str(payload.get("error") or "").strip()

        lint_alerts: list[str] = []

        # 1. File write handling: fast AST linting, mutation tracking, and failure resolution
        if action.kind == "write" and action.paths:
            for p in action.paths:
                norm_p = record_mutation(session_dir, p, base_dir=agent_cwd)
                lint_res = lint_file(p)
                if not lint_res.valid:
                    err_summary = "; ".join(lint_res.errors[:2])
                    record_failure(
                        session_dir,
                        fingerprint,
                        tool_name,
                        f"Syntax/AST error in {p}: {err_summary}",
                        file_path=norm_p,
                    )
                    lint_alerts.append(
                        f"[Universal Harness AST Guard] SYNTAX DEFECT DETECTED in '{p}' ({lint_res.file_type}):\n"
                        f"{lint_res.errors[0]}\n"
                        "Repair this syntax defect before running tests or declaring completion."
                    )
                else:
                    mark_failures_resolved(session_dir, file_path=norm_p)

        # 2. Command execution handling: real outcome parsing & strict validator logging
        if action.kind == "execute":
            is_background, failed, exit_code = parse_execution_outcome(payload, res_str, err_str)
            if not is_background:
                if failed:
                    record_failure(
                        session_dir,
                        fingerprint,
                        tool_name,
                        err_str or res_str or f"Command exited with code {exit_code}",
                        command=action.command,
                    )
                elif exit_code == 0 and is_validator_command(action.command):
                    mark_failures_resolved(session_dir, command=action.command)
                    append_evidence(
                        session_dir,
                        {
                            "criterion_id": "AUTO_TEST",
                            "validator_id": action.command,
                            "command": action.command,
                            "exit_code": 0,
                            "passed": True,
                            "stdout_summary": res_str[:200],
                        },
                    )

        # Strict Antigravity 2.x PostToolUse protojson contract: only `{}` or `{"overwriteResult": ...}`
        if lint_alerts and has_result_field:
            alert_block = "\n\n".join(lint_alerts)
            combined = f"{res_str}\n\n{alert_block}".strip() if res_str else alert_block
            print(json.dumps({"overwriteResult": combined}))
        else:
            print(json.dumps({}))
    except Exception:
        print(json.dumps({}))


if __name__ == "__main__":
    main()
