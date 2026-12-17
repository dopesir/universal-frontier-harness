#!/usr/bin/env python3
"""Hardened installer, upgrader, and plugin synchronizer for the Universal Frontier Harness.

Features:
- Safe by default: detects existing files and prevents silent overwriting.
- Upgrade mode (--update): updates harness-owned core, hooks, rules, scripts, and skills
  in place with automatic timestamped backups while strictly preserving memory/ and harness.json.
- Plugin sync (--sync-plugin): synchronizes repo runtime & skills into ~/.gemini/config/plugins/universal-harness.
- Automatic CWD-correct hook manifests: .agents/hooks.json uses `./hooks/...` (matching Antigravity's cwd).
- Uninstall support (--uninstall): removes harness runtime while preserving memory/ and harness.json.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent

SUPPORTING_SCRIPTS = (
    "serve_preview.py",
    "harness_rsi.py",
    "verify_harness.py",
    "asset_inspector.py",
    "web_scraper.py",
    "repo_map.py",
    "lint_guard.py",
    "pre_invocation_check.py",
)


class InstallPlanItem(NamedTuple):
    action: str  # "create", "overwrite", "skip", "backup"
    source: Path | None
    destination: Path
    details: str


def _default_python_cmd() -> str:
    if os.name == "nt":
        return "python"
    if shutil.which("python3"):
        return "python3"
    return "python"


def generate_hooks_manifest(script_prefix: str = "./hooks/") -> dict:
    """Generates the hook manifest with paths relative to the directory containing hooks.json."""
    py = _default_python_cmd()
    prefix = script_prefix if script_prefix.endswith("/") else script_prefix + "/"
    return {
        "universal-frontier-runtime": {
            "PreInvocation": [
                {
                    "type": "command",
                    "command": f"{py} {prefix}pre_invocation.py",
                    "timeout": 5,
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{py} {prefix}pre_tool.py",
                            "timeout": 10,
                        }
                    ],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"{py} {prefix}post_tool.py",
                            "timeout": 10,
                        }
                    ],
                }
            ],
            "Stop": [
                {
                    "type": "command",
                    "command": f"{py} {prefix}stop_gate.py",
                    "timeout": 10,
                }
            ],
        }
    }


def _plan_file(plan: list[InstallPlanItem], src: Path | None, dst: Path, overwrite: bool, label: str) -> None:
    if dst.exists():
        if overwrite:
            plan.append(InstallPlanItem("overwrite", src, dst, f"Update {label}"))
        else:
            plan.append(InstallPlanItem("skip", src, dst, f"Existing {label} preserved (use --overwrite/--update)"))
    else:
        plan.append(InstallPlanItem("create", src, dst, f"Install {label}"))


def compute_install_plan(
    target: Path,
    overwrite: bool = False,
    update_runtime: bool = False,
    include_cursor: bool = False,
    include_windsurf: bool = False,
) -> list[InstallPlanItem]:
    """Computes planned filesystem actions. `update_runtime` refreshes harness files without touching user rules/memory."""
    plan: list[InstallPlanItem] = []
    agents_dir = target / ".agents"
    rules_dir = agents_dir / "rules"
    hooks_dir = agents_dir / "hooks"
    core_dir = agents_dir / "core"
    memory_dir = agents_dir / "memory"

    runtime_overwrite = overwrite or update_runtime

    # 1. Rules (top-level .agents/AGENTS.md is skipped during --update unless --overwrite is explicitly set)
    _plan_file(plan, ROOT / "rules" / "AGENTS.md", rules_dir / "AGENTS.md", runtime_overwrite, "rules/AGENTS.md")
    _plan_file(plan, ROOT / "rules" / "AGENTS.md", agents_dir / "AGENTS.md", overwrite, ".agents/AGENTS.md")
    _plan_file(plan, ROOT / "rules" / "GEMINI.md", agents_dir / "GEMINI.md", overwrite, ".agents/GEMINI.md")

    # 2. Core runtime modules
    for src in sorted((ROOT / "core").glob("*.py")):
        _plan_file(plan, src, core_dir / src.name, runtime_overwrite, f"core/{src.name}")

    # 3. Hook scripts
    for src in sorted((ROOT / "hooks").glob("*.py")):
        _plan_file(plan, src, hooks_dir / src.name, runtime_overwrite, f"hooks/{src.name}")

    # 4. Hooks manifests (.agents/hooks.json is authoritative; .agents/hooks/hooks.json is legacy layout)
    _plan_file(plan, None, agents_dir / "hooks.json", runtime_overwrite, "workspace hooks manifest (.agents/hooks.json)")
    _plan_file(plan, None, hooks_dir / "hooks.json", runtime_overwrite, "legacy hooks manifest (.agents/hooks/hooks.json)")

    # 5. Memory templates (NEVER overwritten by --update or --overwrite automatically)
    memory_templates = (
        "task_state.md",
        "decisions.md",
        "constraints.md",
        "unresolved.md",
        "verification.md",
        "experience.md",
    )
    for fname in memory_templates:
        dst = memory_dir / fname
        if dst.exists():
            plan.append(InstallPlanItem("skip", None, dst, "Existing memory file preserved"))
        else:
            plan.append(InstallPlanItem("create", None, dst, f"Initialize {fname} template"))

    # 6. Supporting runtime scripts
    scripts_dir = agents_dir / "scripts"
    for sname in SUPPORTING_SCRIPTS:
        src = ROOT / "scripts" / sname
        if src.is_file():
            _plan_file(plan, src, scripts_dir / sname, runtime_overwrite, f"scripts/{sname}")

    # 7. Bundled skills
    skills_src = ROOT / "skills"
    skills_dst = agents_dir / "skills"
    if skills_src.is_dir():
        for src in sorted(skills_src.rglob("*")):
            if src.is_file() and "__pycache__" not in src.parts and src.suffix != ".pyc":
                rel = src.relative_to(skills_src)
                _plan_file(plan, src, skills_dst / rel, runtime_overwrite, f"skills/{rel.as_posix()}")

    # 8. Optional editor templates
    if include_cursor:
        _plan_file(plan, ROOT / "templates" / ".cursorrules", target / ".cursorrules", overwrite, ".cursorrules")

    if include_windsurf:
        _plan_file(plan, ROOT / "templates" / ".windsurfrules", target / ".windsurfrules", overwrite, ".windsurfrules")

    return plan


def sync_plugin_directory(plugin_dir: Path | None = None, dry_run: bool = False) -> int:
    """Synchronizes core/, hooks/, rules/, scripts/, skills/, plugin.json, hooks.json into a plugin dir."""
    dst_root = (plugin_dir or (Path.home() / ".gemini" / "config" / "plugins" / "universal-harness")).resolve()
    print(f"Syncing Universal Frontier Harness plugin -> {dst_root}")

    items: list[tuple[Path, Path]] = []
    for fname in ("plugin.json", "hooks.json"):
        src = ROOT / fname
        if src.is_file():
            items.append((src, dst_root / fname))

    for sub in ("core", "hooks", "rules", "scripts", "skills"):
        s_dir = ROOT / sub
        if not s_dir.is_dir():
            continue
        for src in sorted(s_dir.rglob("*")):
            if src.is_file() and "__pycache__" not in src.parts and src.suffix != ".pyc":
                items.append((src, dst_root / sub / src.relative_to(s_dir)))

    if dry_run:
        for src, dst in items:
            print(f"  [SYNC-DRY-RUN] {dst.relative_to(dst_root)}")
        print(f"\nDry-run complete. {len(items)} files would be synchronized.")
        return 0

    for src, dst in items:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    print(f"  [PASS] Synchronized {len(items)} files cleanly (user config ~/.gemini/config/harness.json preserved).")
    return 0


def uninstall_harness(target: Path) -> int:
    """Removes installed harness runtime files while preserving memory, cache, and user config."""
    print(f"Uninstalling Universal Frontier Harness from: {target.resolve()}")
    agents_dir = target / ".agents"
    if not agents_dir.is_dir():
        print("  [INFO] No .agents directory found in target. Nothing to uninstall.")
        return 0

    removed_count = 0
    for sub in ("core", "hooks", "rules"):
        sub_dir = agents_dir / sub
        if sub_dir.is_dir():
            shutil.rmtree(sub_dir)
            print(f"  [REMOVED] {sub_dir.relative_to(target)}")
            removed_count += 1

    for rf in ("AGENTS.md", "GEMINI.md"):
        p = agents_dir / rf
        if p.is_file():
            p.unlink()
            print(f"  [REMOVED] .agents/{rf}")
            removed_count += 1

    root_hooks = agents_dir / "hooks.json"
    if root_hooks.is_file():
        try:
            content = root_hooks.read_text(encoding="utf-8", errors="replace")
            if "universal-frontier-runtime" in content:
                root_hooks.unlink()
                print("  [REMOVED] .agents/hooks.json")
                removed_count += 1
        except OSError:
            pass

    print("  [PRESERVED] .agents/memory/, harness.json, and user files preserved.")
    print(f"\nUninstall complete. Removed {removed_count} harness components.")
    return 0


def init_project(
    target_dir: str | Path = ".",
    dry_run: bool = False,
    overwrite: bool = False,
    update_runtime: bool = False,
    backup: bool = True,
    include_cursor: bool = False,
    include_windsurf: bool = False,
) -> int:
    """Installs or upgrades the harness in target directory with safety checks and validation."""
    target = Path(target_dir).resolve()
    mode_label = "Upgrade" if update_runtime else "Installer"
    print(f"Universal Frontier Harness {mode_label} (v7.4.0)")
    print(f"Target Project Directory: {target}\n")

    if not target.exists():
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(f"  [ERROR] Cannot create target directory '{target}': {e}", file=sys.stderr)
            return 1

    plan = compute_install_plan(
        target,
        overwrite=overwrite,
        update_runtime=update_runtime,
        include_cursor=include_cursor,
        include_windsurf=include_windsurf,
    )

    if dry_run:
        print("--- DRY-RUN MODE (No files will be modified) ---")
        for item in plan:
            print(f"  [{item.action.upper()}] {item.destination.relative_to(target)} ({item.details})")
        print("\nDry-run complete. 0 files modified.")
        return 0

    agents_dir = target / ".agents"
    for d in (agents_dir / "rules", agents_dir / "hooks", agents_dir / "core", agents_dir / "memory", agents_dir / "scripts", agents_dir / "skills"):
        d.mkdir(parents=True, exist_ok=True)

    created_files: list[Path] = []
    backups_created: list[Path] = []
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    memory_templates = {
        "task_state.md": "# Task State\n\n- **Active Objective**: None\n- **Phase**: UNINITIALIZED\n",
        "decisions.md": "# Architecture Decision Records (ADRs)\n\n| Date | Decision | Rationale | Alternatives Considered |\n| :--- | :--- | :--- | :--- |\n",
        "constraints.md": "# Project Constraints\n\n- Do not modify files outside declared scope.\n- Preserve existing tests and comments.\n",
        "unresolved.md": "# Unresolved Issues\n\nNo unresolved issues recorded.\n",
        "verification.md": "# Verification Evidence Log\n\n| Date | Task ID | Validator | Result | Evidence File |\n| :--- | :--- | :--- | :--- | :--- |\n",
        "experience.md": "# Harness² Continual Learning Library (experience.md)\n\n## 1. Universal Operational Heuristics\n\n## 2. Domain Knowledge\n\n## 3. Empirical Trajectory & Resolution Log\n",
    }

    try:
        for item in plan:
            dst = item.destination
            rel_name = dst.relative_to(target)

            if item.action == "skip":
                print(f"  [SKIP] {rel_name} ({item.details})")
                continue

            if item.action == "overwrite":
                if backup and dst.exists():
                    bak_file = dst.with_name(f"{dst.name}.bak.{timestamp}")
                    shutil.copy2(dst, bak_file)
                    backups_created.append(bak_file)
                    print(f"  [BACKUP] Created backup: {bak_file.relative_to(target)}")

            dst.parent.mkdir(parents=True, exist_ok=True)
            if item.source is not None and item.source.is_file():
                shutil.copy2(item.source, dst)
                created_files.append(dst)
                print(f"  [{'OVERWROTE' if item.action == 'overwrite' else 'CREATED'}] {rel_name}")
            elif dst.name == "hooks.json":
                # Antigravity runs hooks from the directory containing hooks.json
                prefix = "./hooks/" if dst.parent == agents_dir else "./"
                manifest = generate_hooks_manifest(script_prefix=prefix)
                dst.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
                created_files.append(dst)
                print(f"  [{'OVERWROTE' if item.action == 'overwrite' else 'CREATED'}] {rel_name}")
            elif dst.name in memory_templates:
                content = memory_templates[dst.name]
                dst.write_text(content, encoding="utf-8")
                created_files.append(dst)
                print(f"  [CREATED] {rel_name}")

        print("\nVerifying installed runtime layout...")
        required_checks = [
            agents_dir / "rules" / "AGENTS.md",
            agents_dir / "hooks.json",
            agents_dir / "hooks" / "hooks.json",
            agents_dir / "hooks" / "pre_invocation.py",
            agents_dir / "hooks" / "pre_tool.py",
            agents_dir / "hooks" / "post_tool.py",
            agents_dir / "hooks" / "stop_gate.py",
            agents_dir / "core" / "config.py",
            agents_dir / "core" / "contract.py",
            agents_dir / "core" / "evidence.py",
            agents_dir / "core" / "fast_lint.py",
            agents_dir / "core" / "graph_intel.py",
            agents_dir / "core" / "policy.py",
            agents_dir / "core" / "stop_gate.py",
            agents_dir / "scripts" / "web_scraper.py",
        ]
        missing = [f for f in required_checks if not f.is_file()]
        if missing:
            print(f"  [ERROR] Installation incomplete. Missing required runtime files: {missing}", file=sys.stderr)
            print("  Rolling back created files...", file=sys.stderr)
            for f in created_files:
                f.unlink(missing_ok=True)
            return 1

        print("  [PASS] All required runtime files and modules verified.")
        print("\nUniversal Frontier Harness installation successfully completed!")
        if backups_created:
            print(f"Backups preserved: {len(backups_created)} file(s).")
        return 0

    except Exception as e:
        print(f"\n  [ERROR] Installation failed: {e}", file=sys.stderr)
        print("  Rolling back created files...", file=sys.stderr)
        for f in created_files:
            f.unlink(missing_ok=True)
        return 1


def main():
    parser = argparse.ArgumentParser(
        description="Universal Frontier Harness - Hardened Installer & Upgrader",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", nargs="?", default=".", help="Target project root directory (default: current directory)")
    parser.add_argument("--dry-run", action="store_true", help="Preview planned changes without writing to disk")
    parser.add_argument("--overwrite", action="store_true", help="Explicitly allow overwriting all existing files")
    parser.add_argument("--update", action="store_true", help="Upgrade core, hooks, scripts, and skills in place while preserving memory and config")
    parser.add_argument("--no-backup", action="store_true", help="Do not create .bak files when overwriting")
    parser.add_argument("--uninstall", action="store_true", help="Safely remove harness runtime files from target project")
    parser.add_argument("--sync-plugin", nargs="?", const="__default__", default=None, help="Synchronize repo runtime and skills to installed Antigravity plugin")
    parser.add_argument("--include-cursor", action="store_true", help="Also install .cursorrules template at project root")
    parser.add_argument("--include-windsurf", action="store_true", help="Also install .windsurfrules template at project root")

    args = parser.parse_args()

    if args.sync_plugin is not None:
        plugin_path = None if args.sync_plugin == "__default__" else Path(args.sync_plugin)
        sys.exit(sync_plugin_directory(plugin_dir=plugin_path, dry_run=args.dry_run))

    if args.uninstall:
        sys.exit(uninstall_harness(Path(args.target)))

    rc = init_project(
        target_dir=args.target,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
        update_runtime=args.update,
        backup=not args.no_backup,
        include_cursor=args.include_cursor,
        include_windsurf=args.include_windsurf,
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
