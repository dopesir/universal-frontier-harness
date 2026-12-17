#!/usr/bin/env python3
"""Pre-invocation / SessionStart hook: Dialect-aware, debounced context injection.

Handles `PreInvocation`, `SessionStart`, and `UserPromptSubmit` across Antigravity native
(`injectSteps` / `systemMessage`) and Agent Plugins 1.1.0 (`additional_context`), while
executing any user-configured extension helpers cleanly out-of-band.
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

from core.config import load_harness_config, run_extension_hooks
from core.policy import detect_hook_dialect, extract_hook_context, format_hook_output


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
        dialect = detect_hook_dialect(input_data)
        event_name = str(
            input_data.get("hookEventName")
            or input_data.get("hook_event_name")
            or "PreInvocation"
        )
        conv_id, root, _, _, _ = extract_hook_context(input_data)
        config = load_harness_config(root)

        # Execute user-local helper extensions cleanly without mutating core plugin code
        run_extension_hooks("pre_invocation", input_data, config)

        hooks_cfg = config.get("hooks", {})
        if hooks_cfg.get("enabled", True) is False:
            json.dump({}, sys.stdout)
            return

        # Gate PreInvocation notices on invocationNum == 0 to avoid mid-turn tool spam
        if event_name.lower() == "preinvocation" and input_data.get("invocationNum", 0) != 0:
            json.dump({}, sys.stdout)
            return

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

        refresh_interval = max(1, int(hooks_cfg.get("pre_invocation_refresh_turns", 8)))
        msg_hash = hashlib.sha256(reminder.encode("utf-8")).hexdigest()[:16]
        state_file = root / ".agents" / "sessions" / (conv_id or "default") / ".pre_invocation_state.json"
        prev = _load_state(state_file)
        skipped = int(prev.get("skipped_turns", 0))

        # Deduplicate unchanged reminders on subsequent PreInvocation turns
        if (
            event_name.lower() == "preinvocation"
            and prev.get("hash") == msg_hash
            and skipped < (refresh_interval - 1)
        ):
            _save_state(state_file, {"hash": msg_hash, "skipped_turns": skipped + 1})
            json.dump({}, sys.stdout)
            return

        _save_state(state_file, {"hash": msg_hash, "skipped_turns": 0})
        out = format_hook_output(dialect, event_name, {"message": reminder})
        json.dump(out, sys.stdout)
    except Exception:
        json.dump({}, sys.stdout)


if __name__ == "__main__":
    main()
