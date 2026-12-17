"""Layered configuration resolver and non-blocking extension runner.

Resolution priority (later overrides earlier):
1. Built-in defaults
2. Plugin data dir config ($PLUGIN_DATA/harness.json)
3. Global user config (~/.gemini/config/harness.json or $UFH_GLOBAL_CONFIG)
4. Workspace config (<workspace>/.agents/harness.json)

Keeps user overrides, custom tools, custom test commands, and local helper scripts
completely decoupled from core harness Python files so plugin/repo updates never
conflict with or erase local customizations.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "hooks": {
        "enabled": True,
        "read_before_write": True,
        "circuit_breaker_threshold": 2,
        "pre_invocation_refresh_turns": 8,
        "strict_blast_radius": False,
        "fail_mode": "auto",  # auto | open | closed
    },
    "tools": {
        "extra_read_tools": [],
        "extra_write_tools": [],
        "extra_exec_tools": [],
        "extra_network_tools": [],
    },
    "validators": {
        "extra_commands": [],
        "ignore_commands": [],
    },
    "lint": {
        "extra_exempt_extensions": [],
    },
    "extensions": {
        "pre_invocation": [],
        "pre_tool": [],
        "post_tool": [],
        "stop": [],
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        elif isinstance(v, list) and isinstance(merged.get(k), list):
            merged[k] = list(merged[k]) + [x for x in v if x not in merged[k]]
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_harness_config(
    workspace_root: str | Path | None = None,
    *,
    global_config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Loads merged configuration across plugin data, global user config, and workspace."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)

    candidates: list[Path] = []
    plugin_data = os.environ.get("PLUGIN_DATA")
    if plugin_data:
        candidates.append(Path(plugin_data) / "harness.json")

    if global_config_path:
        candidates.append(Path(global_config_path))
    else:
        env_global = os.environ.get("UFH_GLOBAL_CONFIG")
        if env_global:
            candidates.append(Path(env_global))
        else:
            candidates.append(Path.home() / ".gemini" / "config" / "harness.json")

    if workspace_root:
        ws = Path(workspace_root)
        candidates.append(ws / ".agents" / "harness.json")
        candidates.append(ws / "harness.json")

    for path in candidates:
        layer = _read_json_file(path)
        if layer:
            cfg = _deep_merge(cfg, layer)

    return cfg


def run_extension_hooks(
    event_key: str,
    payload: dict[str, Any],
    config: dict[str, Any] | None = None,
) -> None:
    """Executes user-configured out-of-band helper hooks safely (best-effort, fast)."""
    if not config:
        return
    entries = (config.get("extensions") or {}).get(event_key) or []
    if not isinstance(entries, list):
        return

    raw_payload = json.dumps(payload)
    for entry in entries:
        if isinstance(entry, str):
            cmd = entry
            timeout_s = 2
            background = False
            cwd = None
        elif isinstance(entry, dict):
            if entry.get("enabled", True) is False:
                continue
            cmd = str(entry.get("command") or "").strip()
            timeout_s = int(entry.get("timeout", 2))
            background = bool(entry.get("background", False))
            cwd = entry.get("cwd")
        else:
            continue

        if not cmd:
            continue

        # Substitute `{python}` so config remains cross-platform across py/python/python3
        resolved_cmd = cmd.replace("{python}", f'"{sys.executable}"')
        try:
            if background:
                flags = 0x08000000 | 0x00000008 if os.name == "nt" else 0
                subprocess.Popen(
                    resolved_cmd,
                    shell=True,
                    cwd=cwd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                    close_fds=True if os.name != "nt" else False,
                )
            else:
                subprocess.run(
                    resolved_cmd,
                    shell=True,
                    cwd=cwd,
                    input=raw_payload,
                    capture_output=True,
                    text=True,
                    timeout=max(1, min(timeout_s, 10)),
                )
        except Exception:
            pass
