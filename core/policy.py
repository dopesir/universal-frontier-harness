"""Deterministic policy engine, host dialect negotiation, and action guard.

Evaluates proposed tool actions against:
1. Mode restrictions (read-only modes block write/execute)
2. Read-before-write invariant (cannot modify an existing file without reading it first)
3. Scope fencing (cannot modify files outside allowed_write_scope)
4. Circuit breaker (halts repeated execution of identical failing actions)
5. Strict blast-radius protection (optional / policy mode)
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

READ_ONLY_MODES = frozenset({"plan-only", "review-only", "recon", "audit"})

_READ_TOOLS = frozenset({
    "view_file",
    "read_file",
    "view_file_outline",
    "view_code_item",
    "read_resource",
    "get_scene_info",
    "get_object_info",
    "list_dir",
    "find_by_name",
    "grep_search",
    "read",
    "view",
})

_WRITE_TOOLS = frozenset({
    "write_to_file",
    "write_file",
    "replace_file_content",
    "multi_replace_file_content",
    "edit_file",
    "create_file",
    "delete_file",
    "patch_file",
    "apply_patch",
    "apply_diff",
    "str_replace_editor",
    "str_replace",
    "move_file",
    "rename_file",
    "save_file",
    "edit",
    "multiedit",
    "write",
    "notebookedit",
})

_EXEC_TOOLS = frozenset({
    "run_command",
    "execute_command",
    "run_in_terminal",
    "bash",
    "powershell",
    "terminal",
    "shell",
})

_NET_TOOLS = frozenset({
    "search_web",
    "read_url_content",
    "web_search",
    "fetch_url",
    "websearch",
    "webfetch",
})

_PATH_KEYS_LOWER = (
    "path",
    "absolutepath",
    "targetfile",
    "file_path",
    "filepath",
    "target_file",
    "notebook_path",
    "source_path",
    "old_path",
    "file",
    "uri",
)

_PATH_LIST_KEYS_LOWER = ("paths", "files", "targets", "file_paths")


@dataclass
class Action:
    kind: str  # read, write, execute, network, unknown
    tool: str
    paths: list[str] = field(default_factory=list)
    command: str = ""
    argv: list[str] = field(default_factory=list)


def detect_hook_dialect(payload: dict[str, Any]) -> str:
    """Detects 'portable' (Agent Plugins 1.1.0 / Claude Code snake_case) vs 'antigravity'."""
    if not isinstance(payload, dict):
        return "antigravity"
    if any(k in payload for k in ("hook_event_name", "session_id", "tool_name", "tool_input", "continuation_active")):
        return "portable"
    return "antigravity"


def format_hook_output(dialect: str, event_name: str, data: dict[str, Any]) -> dict[str, Any]:
    """Produces schema-strict output matching the active host protocol (no unknown keys)."""
    event = event_name.lower()
    if event == "pretooluse":
        out: dict[str, Any] = {"decision": data.get("decision", "allow")}
        if out["decision"] != "allow" and data.get("reason"):
            out["reason"] = str(data["reason"])
        return out

    if event == "stop":
        decision = data.get("decision", "allow")
        if dialect == "portable" and decision != "continue":
            return {}
        out = {"decision": decision}
        if decision == "continue" and data.get("reason"):
            out["reason"] = str(data["reason"])
        return out

    if event == "posttooluse":
        text = str(data.get("message") or "").strip()
        if not text:
            return {}
        if dialect == "portable":
            return {"additional_context": text}
        if data.get("can_overwrite_result"):
            base_res = str(data.get("original_result") or "")
            combined = f"{base_res}\n\n{text}".strip() if base_res else text
            return {"overwriteResult": combined}
        return {}

    if event in ("preinvocation", "sessionstart", "userpromptsubmit", "postinvocation"):
        text = str(data.get("message") or "").strip()
        if not text:
            return {}
        if dialect == "portable":
            return {"additional_context": text}
        return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}

    return {}


def _strip_file_uri(raw: str) -> str:
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        path_str = unquote(parsed.path)
        if os.name == "nt" and len(path_str) >= 3 and path_str[0] == "/" and path_str[2] == ":":
            path_str = path_str[1:]
        return path_str
    return raw


def normalize_path(raw_path: str | Path, base_dir: str | Path | None = None) -> str:
    """Normalizes a path cleanly across Windows drive casing, URIs, and relative cwd."""
    text = _strip_file_uri(str(raw_path).strip())
    p = Path(text)
    if not p.is_absolute() and base_dir:
        p = Path(base_dir) / p
    try:
        resolved = str(p.resolve())
    except OSError:
        resolved = str(p)
    return os.path.normcase(resolved)


def extract_hook_context(payload: dict[str, Any]) -> tuple[str, Path, Path, str, dict[str, Any]]:
    """Normalizes hook payloads across Antigravity native, Agent Plugins 1.1.0, and Claude Code.

    Returns:
        (conversation_id, workspace_root, agent_cwd, tool_name, tool_args)
    """
    conv_id = (
        payload.get("rootConversationId")
        or payload.get("conversationId")
        or payload.get("session_id")
        or "default"
    )
    raw_ws = payload.get("workspacePaths") or []
    raw_cwd = payload.get("cwd") or ""

    ws_str = _strip_file_uri(str(raw_ws[0])) if raw_ws else _strip_file_uri(str(raw_cwd))
    root = Path(ws_str) if ws_str else Path.cwd()
    cwd_str = _strip_file_uri(str(raw_cwd)) if raw_cwd else ""
    agent_cwd = Path(cwd_str) if cwd_str else root

    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(
        tool_call.get("name")
        or payload.get("tool_name")
        or payload.get("name")
        or ""
    )
    tool_args = (
        tool_call.get("args")
        if isinstance(tool_call.get("args"), dict)
        else payload.get("tool_input")
        if isinstance(payload.get("tool_input"), dict)
        else payload.get("input")
        if isinstance(payload.get("input"), dict)
        else {}
    )
    return str(conv_id), root, agent_cwd, tool_name, tool_args


def _extract_paths(args: dict[str, Any], base_dir: str | Path | None = None) -> list[str]:
    if not isinstance(args, dict):
        return []
    args_by_lower = {str(k).lower(): v for k, v in args.items()}
    raw_paths: list[str] = []

    for key in _PATH_KEYS_LOWER:
        val = args_by_lower.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = val.strip()
            if "://" in cleaned and not cleaned.startswith("file://"):
                continue
            raw_paths.append(cleaned)
            break

    if not raw_paths:
        for list_key in _PATH_LIST_KEYS_LOWER:
            vals = args_by_lower.get(list_key)
            if isinstance(vals, list):
                for item in vals:
                    if isinstance(item, str) and item.strip():
                        raw_paths.append(item.strip())

    resolved: list[str] = []
    for raw in raw_paths:
        text = _strip_file_uri(raw)
        p = Path(text)
        if not p.is_absolute() and base_dir:
            resolved.append(str(Path(base_dir) / p))
        else:
            resolved.append(text)
    return resolved


def action_fingerprint(tool: str, args: dict | str) -> str:
    """Computes a deterministic hash for a tool call to detect repetition."""
    raw = json.dumps({"tool": tool, "args": args}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def classify_action(
    tool: str,
    args: dict[str, Any] | None = None,
    base_dir: str | Path | None = None,
    config: dict[str, Any] | None = None,
) -> Action:
    """Normalizes host tool calls into a unified Action model (with config extensions)."""
    args = args or {}
    tool_lower = tool.lower()
    tools_cfg = (config or {}).get("tools") or {}

    extra_reads = {str(x).lower() for x in (tools_cfg.get("extra_read_tools") or [])}
    extra_writes = {str(x).lower() for x in (tools_cfg.get("extra_write_tools") or [])}
    extra_execs = {str(x).lower() for x in (tools_cfg.get("extra_exec_tools") or [])}
    extra_nets = {str(x).lower() for x in (tools_cfg.get("extra_network_tools") or [])}

    if (
        tool_lower in _READ_TOOLS
        or tool_lower in extra_reads
        or (tool_lower.startswith(("read_", "view_", "inspect_")) and tool_lower.endswith(("_file", "_files")))
    ):
        return Action(kind="read", tool=tool, paths=_extract_paths(args, base_dir=base_dir))

    if (
        tool_lower in _WRITE_TOOLS
        or tool_lower in extra_writes
        or (
            tool_lower.startswith(("write_", "edit_", "replace_", "multi_replace_", "create_", "patch_", "update_", "delete_", "remove_"))
            and tool_lower.endswith(("_file", "_files"))
        )
    ):
        return Action(kind="write", tool=tool, paths=_extract_paths(args, base_dir=base_dir))

    if tool_lower in _EXEC_TOOLS or tool_lower in extra_execs:
        args_by_lower = {str(k).lower(): v for k, v in args.items()}
        cmd = str(args_by_lower.get("commandline") or args_by_lower.get("command") or "")
        argv: list[str] = []
        try:
            argv = shlex.split(cmd, posix=(os.name != "nt"))
        except Exception:
            argv = cmd.split()
        return Action(kind="execute", tool=tool, command=cmd, argv=argv)

    if tool_lower in _NET_TOOLS or tool_lower in extra_nets:
        return Action(kind="network", tool=tool)

    return Action(kind="unknown", tool=tool)


def evaluate_action(
    action: Action,
    mode: str = "implement",
    allowed_scope: list[str] | None = None,
    reads: set[str] | None = None,
    failed_fingerprints: set[str] | None = None,
    fingerprint: str = "",
    check_blast_radius: bool = False,
    root_dir: str | Path | None = None,
    enforce_read_before_write: bool = True,
) -> tuple[str, str]:
    """Evaluates an action against deterministic safety invariants."""
    reads = reads or set()
    failed_fingerprints = failed_fingerprints or set()
    allowed_scope = allowed_scope or []

    # 1. Mode restriction check
    if mode in READ_ONLY_MODES:
        if action.kind in ("write", "execute", "network"):
            return "deny", f"Mode '{mode}' is read-only; {action.kind} actions are prohibited."

    # 2. Circuit breaker check
    if fingerprint and fingerprint in failed_fingerprints:
        return "deny", f"Circuit breaker: tool call fingerprint '{fingerprint}' previously failed. Repetition is blocked."

    # 3. Read-before-write invariant check
    if enforce_read_before_write and action.kind == "write" and action.paths:
        normalized_reads = {normalize_path(r, base_dir=root_dir) for r in reads if r}
        for raw_target in action.paths:
            target = Path(_strip_file_uri(raw_target))
            if not target.is_absolute() and root_dir:
                target = Path(root_dir) / target
            if target.is_file():
                norm_target = normalize_path(target)
                if norm_target not in normalized_reads:
                    return (
                        "deny",
                        f"Read-before-write violation: file '{target.name}' exists but has not been inspected in this session. Read it first.",
                    )

    # 4. Scope fencing check
    if action.kind == "write" and allowed_scope and action.paths:
        normalized_patterns = [normalize_path(p, base_dir=root_dir) for p in allowed_scope]
        for raw_target in action.paths:
            norm_target = normalize_path(raw_target, base_dir=root_dir)
            matched = any(
                norm_target == pat or norm_target.startswith(pat + os.sep)
                for pat in normalized_patterns
            )
            if not matched:
                scope_str = ", ".join(allowed_scope)
                return "deny", f"Scope fencing violation: target '{raw_target}' is outside allowed write scope: [{scope_str}]."

    # 5. Strict blast-radius check (when mode requires or check_blast_radius requested)
    if action.kind == "write" and action.paths and (mode in ("strict-graph", "strict-blast-radius") or check_blast_radius):
        try:
            from core.graph_intel import check_blast_radius_safety
            is_safe, advisory = check_blast_radius_safety(action.paths[0], inspected_paths=reads, root_dir=root_dir)
            if not is_safe and advisory:
                return "deny", f"Blast radius gate violation: {advisory}"
        except Exception:
            pass

    return "allow", "Action conforms to active policy."
