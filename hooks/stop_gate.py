#!/usr/bin/env python3
"""Stop hook: Dialect-aware, zero-bypass mechanical completion gate.

Intercepts normal turn completion attempts (`NO_TOOL_CALL`).
Honors user cancellations, errors, token limits, and `continuationActive` / `continuation_active`
bounds to prevent infinite continuation loops across Antigravity 2.x and Agent Plugins 1.1.0.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Robust core import resolution (supports both root and .agents layouts)
_here = Path(__file__).resolve().parent
for _candidate in [_here.parent, _here.parent.parent]:
    if (_candidate / "core").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from core.config import load_harness_config, run_extension_hooks
from core.policy import detect_hook_dialect, extract_hook_context, format_hook_output
from core.stop_gate import evaluate_stop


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


def count_stop_cycles(session_dir: Path) -> int:
    log_file = session_dir / "stop_gate.log"
    if not log_file.is_file():
        return 0
    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if line.strip())
    except Exception:
        return 0


def log_stop_cycle(session_dir: Path, decision: str, reason: str) -> None:
    session_dir.mkdir(parents=True, exist_ok=True)
    log_file = session_dir / "stop_gate.log"
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps({"decision": decision, "reason": reason}) + "\n")


def main() -> None:
    _configure_stdio()
    try:
        payload = {} if sys.stdin.isatty() else json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return

    try:
        dialect = detect_hook_dialect(payload)
        conv_id, root, _, _, _ = extract_hook_context(payload)
        config = load_harness_config(root)
        run_extension_hooks("stop", payload, config)

        if config.get("hooks", {}).get("enabled", True) is False:
            print(json.dumps(format_hook_output(dialect, "Stop", {"decision": "allow"})))
            return

        session_dir = get_session_dir(root, conv_id)

        # Never block user cancellations, runtime errors, or budget/invocation limits
        term_reason = str(payload.get("terminationReason") or "").strip()
        if term_reason and term_reason != "NO_TOOL_CALL":
            log_stop_cycle(session_dir, "allow", f"Bypass stop gate on terminationReason={term_reason}")
            print(json.dumps(format_hook_output(dialect, "Stop", {"decision": "allow"})))
            return

        cycle_count = count_stop_cycles(session_dir)
        continuation_active = bool(payload.get("continuationActive", payload.get("continuation_active", False)))
        if continuation_active and cycle_count >= 2:
            log_stop_cycle(session_dir, "allow", "Loop protection: continuationActive after prior cycles")
            print(json.dumps(format_hook_output(dialect, "Stop", {"decision": "allow"})))
            return

        result = evaluate_stop(session_dir, cycle_count=cycle_count)
        decision = result.get("decision", "allow")
        reason = result.get("reason", "")

        log_stop_cycle(session_dir, decision, reason)
        print(json.dumps(format_hook_output(dialect, "Stop", {"decision": decision, "reason": reason})))
    except Exception:
        print(json.dumps({"decision": "allow"}))


if __name__ == "__main__":
    main()
