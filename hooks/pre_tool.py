#!/usr/bin/env python3
"""Pre-tool hook: Config-driven, dialect-aware deterministic action guard.

Enforces:
1. Read-before-write (cannot mutate existing file without prior inspection)
2. Scope fencing (cannot modify files outside allowed_write_scope)
3. Mode restrictions (read-only modes fail closed on mutation/execution)
4. Circuit breaker (halts repeated identical failing actions after configured threshold)
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

# Robust core import resolution (supports both root and .agents layouts)
_here = Path(__file__).resolve().parent
for _candidate in [_here.parent, _here.parent.parent]:
    if (_candidate / "core").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from core.config import load_harness_config, run_extension_hooks
from core.contract import load_contract
from core.policy import (
    action_fingerprint,
    classify_action,
    detect_hook_dialect,
    evaluate_action,
    extract_hook_context,
    format_hook_output,
    normalize_path,
)
from core.stop_gate import get_latest_mutation_time, load_failures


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


def load_reads(session_dir: Path, base_dir: Path | None = None) -> set[str]:
    reads_file = session_dir / "reads.jsonl"
    if not reads_file.is_file():
        return set()
    reads: set[str] = set()
    try:
        with open(reads_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        data = json.loads(line)
                        p = data.get("path", "")
                        if p:
                            reads.add(normalize_path(p, base_dir=base_dir))
                    except Exception:
                        pass
    except Exception:
        pass
    return reads


def record_read(session_dir: Path, path: str, base_dir: Path | None = None) -> None:
    norm = normalize_path(path, base_dir=base_dir)
    if norm in load_reads(session_dir, base_dir=base_dir):
        return
    session_dir.mkdir(parents=True, exist_ok=True)
    reads_file = session_dir / "reads.jsonl"
    with open(reads_file, "a", encoding="utf-8") as f:
        f.write(json.dumps({"path": norm}) + "\n")


def load_failed_fingerprints(session_dir: Path, threshold: int = 2) -> set[str]:
    """Returns command fingerprints that failed >= threshold times since the latest mutation."""
    failures = load_failures(session_dir)
    if not failures:
        return set()
    latest_mutation = get_latest_mutation_time(session_dir)
    counts: Counter[str] = Counter()
    for rec in failures:
        if rec.get("resolved") is True:
            continue
        fp = rec.get("fingerprint")
        if not fp:
            continue
        ts = rec.get("timestamp", "")
        if latest_mutation and ts and ts < latest_mutation:
            continue
        counts[fp] += 1
    return {fp for fp, cnt in counts.items() if cnt >= max(1, threshold)}


def main() -> None:
    _configure_stdio()
    strict_fail_closed = False
    dialect = "antigravity"
    try:
        payload = {} if sys.stdin.isatty() else json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return

    try:
        dialect = detect_hook_dialect(payload)
        conv_id, root, agent_cwd, tool_name, tool_args = extract_hook_context(payload)
        config = load_harness_config(root)
        run_extension_hooks("pre_tool", payload, config)

        hooks_cfg = config.get("hooks", {})
        if hooks_cfg.get("enabled", True) is False or not tool_name:
            print(json.dumps(format_hook_output(dialect, "PreToolUse", {"decision": "allow"})))
            return

        session_dir = get_session_dir(root, conv_id)
        try:
            contract = load_contract(session_dir) or load_contract(root / ".agents")
        except ValueError:
            contract = {}

        mode = contract.get("mode", "implement")
        allowed_scope = contract.get("allowed_write_scope", [])
        strict_blast = bool(hooks_cfg.get("strict_blast_radius", False))
        fail_mode = hooks_cfg.get("fail_mode", "auto")
        strict_fail_closed = (fail_mode == "closed") or (
            fail_mode == "auto" and bool(contract) and mode in ("strict-graph", "strict-blast-radius")
        )

        action = classify_action(tool_name, tool_args, base_dir=agent_cwd, config=config)

        # Track reads before evaluating downstream writes
        if action.kind == "read" and action.paths:
            for p in action.paths:
                record_read(session_dir, p, base_dir=agent_cwd)

        reads = load_reads(session_dir, base_dir=agent_cwd)
        threshold = int(hooks_cfg.get("circuit_breaker_threshold", 2))
        failed_fps = load_failed_fingerprints(session_dir, threshold=threshold)
        fingerprint = action_fingerprint(tool_name, tool_args)

        decision, reason = evaluate_action(
            action=action,
            mode=mode,
            allowed_scope=allowed_scope,
            reads=reads,
            failed_fingerprints=failed_fps,
            fingerprint=fingerprint,
            check_blast_radius=strict_blast,
            root_dir=root,
            enforce_read_before_write=bool(hooks_cfg.get("read_before_write", True)),
        )

        print(json.dumps(format_hook_output(dialect, "PreToolUse", {"decision": decision, "reason": reason})))
    except Exception as exc:
        if strict_fail_closed:
            print(json.dumps(format_hook_output(dialect, "PreToolUse", {"decision": "deny", "reason": f"Safety gate internal error: {exc}"})))
        else:
            print(json.dumps(format_hook_output(dialect, "PreToolUse", {"decision": "allow"})))


if __name__ == "__main__":
    main()
