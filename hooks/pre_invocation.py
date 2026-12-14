#!/usr/bin/env python3
"""Pre-invocation hook: Injects turn-gated context reminders before model generation.

Compatible with Antigravity 2.x `PreInvocationHookResult` schema:
- Uses `{"systemMessage": {"systemMessage": ...}}` (non-deprecated)
- Gates turn notices on `invocationNum == 0` (no mid-turn tool-loop repetition)
- Deduplicates unchanged `task_state.md` content across consecutive turns (refreshes every 8 turns)
Fast execution (<15ms), non-blocking, strict UTF-8.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

# Robust core import resolution (supports both root and .agents layouts)
_here = Path(__file__).resolve().parent
for _candidate in [_here.parent, _here.parent.parent]:
    if (_candidate / "core").is_dir() and str(_candidate) not in sys.path:
        sys.path.insert(0, str(_candidate))

from core.policy import extract_hook_context

_REFRESH_TURN_INTERVAL = 8


def _configure_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _load_state(state_file: Path) -> dict:
    if not state_file.is_file():
        return {}
    try:
        data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state_file: Path, data: dict) -> None:
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(data), encoding="utf-8")
    except Exception:
        pass


def main() -> None:
    _configure_stdio()
    try:
        input_data = {} if sys.stdin.isatty() else json.load(sys.stdin)
    except Exception:
        input_data = {}

    try:
        # Gate turn reminders on invocationNum == 0 to avoid injecting after every tool call
        invocation_num = input_data.get("invocationNum", 0)
        if invocation_num != 0:
            json.dump({}, sys.stdout)
            return

        conv_id, root, _, _, _ = extract_hook_context(input_data)
        task_state_path = root / ".agents" / "memory" / "task_state.md"
        if not task_state_path.is_file():
            json.dump({}, sys.stdout)
            return

        content = task_state_path.read_text(encoding="utf-8", errors="replace").strip()
        stripped = re.sub(r"<!--.*?-->", "", content, flags=re.DOTALL).strip()
        if not stripped or len(stripped) < 50:
            json.dump({}, sys.stdout)
            return

        summary = content[:450]
        if len(content) > 450:
            summary += "\n\n[... truncated — read .agents/memory/task_state.md for complete record]"

        reminder = (
            "[Universal Frontier Harness] Active task state detected. "
            "Adhere to 6 Invariants and Ponytail YAGNI ladder.\n\n"
            f"{summary}"
        )

        # Deduplicate unchanged reminders to prevent context window bloat
        msg_hash = hashlib.sha256(reminder.encode("utf-8")).hexdigest()[:16]
        state_file = root / ".agents" / "sessions" / (conv_id or "default") / ".pre_invocation_state.json"
        prev = _load_state(state_file)
        skipped = int(prev.get("skipped_turns", 0))

        if prev.get("hash") == msg_hash and skipped < (_REFRESH_TURN_INTERVAL - 1):
            _save_state(state_file, {"hash": msg_hash, "skipped_turns": skipped + 1})
            json.dump({}, sys.stdout)
            return

        _save_state(state_file, {"hash": msg_hash, "skipped_turns": 0})
        result = {"injectSteps": [{"systemMessage": {"systemMessage": reminder}}]}
        json.dump(result, sys.stdout)
    except Exception:
        json.dump({}, sys.stdout)


if __name__ == "__main__":
    main()
