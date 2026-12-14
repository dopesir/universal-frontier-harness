"""Anthropic Claude Code and OpenCode universal adapters."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.policy import Action, classify_action, extract_hook_context


class ClaudeCodeAdapter:
    """Adapts Claude Code CLI hooks and tool formats."""

    @staticmethod
    def parse_tool_payload(payload: dict[str, Any]) -> tuple[Action, str, Path]:
        conv_id, root, agent_cwd, tool_name, tool_args = extract_hook_context(payload)
        if conv_id == "default" and not (payload.get("conversationId") or payload.get("session_id")):
            conv_id = "claude-session"
        action = classify_action(tool_name, tool_args, base_dir=agent_cwd)
        return action, conv_id, root


class GenericAgentAdapter:
    """Fallback adapter for generic JSON-RPC agent environments."""

    @staticmethod
    def parse_tool_payload(payload: dict[str, Any]) -> tuple[Action, str, Path]:
        conv_id, root, agent_cwd, tool_name, tool_args = extract_hook_context(payload)
        action = classify_action(tool_name or "unknown", tool_args, base_dir=agent_cwd)
        return action, (conv_id if conv_id != "default" else "generic"), root
