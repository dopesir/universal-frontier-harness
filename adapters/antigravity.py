"""Google Antigravity host envelope and hook bridge."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.policy import Action, classify_action, extract_hook_context


class AntigravityAdapter:
    """Adapts Antigravity tool payloads and hook contracts."""

    @staticmethod
    def parse_tool_payload(payload: dict[str, Any]) -> tuple[Action, str, Path]:
        conv_id, root, agent_cwd, tool_name, tool_args = extract_hook_context(payload)
        action = classify_action(tool_name, tool_args, base_dir=agent_cwd)
        return action, conv_id, root
