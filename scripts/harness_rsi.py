#!/usr/bin/env python3
"""Harness² Recursive Self-Improvement (RSI) Engine.

Enforces:
1. Context Bloat Audit: Prohibits unpruned prompt expansion (>25k estimated token ceiling).
2. Trajectory Auditing: Tracks candidate harness mutations and empirical exit codes.
3. Continual Learning Log: Maintains .agents/memory/experience.md without regression.

Discovers workspace `.agents/`, harness repo root (`rules/`, `skills/`), and global plugin dir automatically.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import sys


def get_harness_stats(search_roots: list[Path]) -> dict:
    """Calculates size and character footprint across active harness rules, memory, and skills."""
    rule_files: set[Path] = set()
    memory_files: set[Path] = set()
    skill_files: set[Path] = set()

    for root in search_roots:
        agents = root / ".agents" if (root / ".agents").is_dir() else (root if root.name == ".agents" else None)
        if agents and agents.is_dir():
            for rf in (agents / "rules" / "AGENTS.md", agents / "AGENTS.md", agents / "GEMINI.md"):
                if rf.is_file():
                    rule_files.add(rf.resolve())
            mem_dir = agents / "memory"
            if mem_dir.is_dir():
                for mf in mem_dir.glob("*.md"):
                    memory_files.add(mf.resolve())
            for sk_root in (agents / "skills", agents / "plugins" / "universal-harness" / "skills"):
                if sk_root.is_dir():
                    for f in sk_root.rglob("*"):
                        if f.is_file() and f.suffix in (".md", ".py") and "__pycache__" not in f.parts:
                            skill_files.add(f.resolve())

        # Also support auditing directly inside a harness repo or plugin root
        for direct_rule in (root / "rules" / "AGENTS.md", root / "rules" / "GEMINI.md"):
            if direct_rule.is_file():
                rule_files.add(direct_rule.resolve())
        direct_skills = root / "skills"
        if direct_skills.is_dir():
            for f in direct_skills.rglob("*"):
                if f.is_file() and f.suffix in (".md", ".py") and "__pycache__" not in f.parts:
                    skill_files.add(f.resolve())

    stats: dict[str, dict[str, int]] = {}
    total_chars = 0
    for cat, paths in (("rules", rule_files), ("memory", memory_files), ("skills", skill_files)):
        cat_chars = 0
        valid_files = 0
        for p in paths:
            try:
                cat_chars += len(p.read_text(encoding="utf-8-sig", errors="replace"))
                valid_files += 1
            except Exception:
                pass
        stats[cat] = {"files": valid_files, "chars": cat_chars}
        total_chars += cat_chars

    stats["total"] = {"chars": total_chars, "est_tokens": int(total_chars / 4)}
    return stats


def audit_bloat(search_roots: list[Path]) -> bool:
    print("=== Harness² Recursive Self-Improvement (RSI) Audit ===")
    stats = get_harness_stats(search_roots)
    print(f"  Rules:   {stats['rules']['files']} files, {stats['rules']['chars']} chars")
    print(f"  Memory:  {stats['memory']['files']} files, {stats['memory']['chars']} chars")
    print(f"  Skills:  {stats['skills']['files']} files, {stats['skills']['chars']} chars")
    print(f"  Total Est. Token Footprint: ~{stats['total']['est_tokens']} tokens")

    # Separate always-on rules budget check (Antigravity 20k token budget)
    rules_tokens = int(stats["rules"]["chars"] / 4)
    if rules_tokens > 20000:
        print(f"  [WARNING] Always-on rules (~{rules_tokens} tokens) exceed 20,000-token rules budget.")
        return False

    MAX_RECOMMENDED_TOKENS = 40000
    if stats["total"]["est_tokens"] > MAX_RECOMMENDED_TOKENS:
        print(f"  [WARNING] Total footprint exceeds threshold ({MAX_RECOMMENDED_TOKENS} tokens). Prune stale memory/rules.")
        return False

    print("  [PASS] Harness context footprint is lean and well within bounds.")
    return True


def log_experience(agents_dir: Path, summary: str, component: str, status: str) -> None:
    mem_dir = agents_dir / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    exp_file = mem_dir / "experience.md"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"\n### Entry [{timestamp}] - Component: `{component}` | Status: `{status.upper()}`\n- **Learning**: {summary}\n"
    with open(exp_file, "a", encoding="utf-8") as f:
        f.write(entry)
    print(f"  [PASS] Successfully appended learning to {exp_file}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Harness² Recursive Self-Improvement Engine")
    parser.add_argument("--audit", action="store_true", help="Audit harness footprint and bloat")
    parser.add_argument("--log", type=str, help="Log empirical resolution to experience.md")
    parser.add_argument("--component", type=str, default="general", help="Harness component modified")
    parser.add_argument("--status", type=str, default="verified", help="Verification status")
    parser.add_argument("--target", type=str, default=".", help="Workspace or harness directory to inspect")

    args = parser.parse_args()
    target = Path(args.target).resolve()
    global_plugin = Path.home() / ".gemini" / "config" / "plugins" / "universal-harness"

    roots = [target]
    if global_plugin.is_dir() and global_plugin.resolve() != target:
        roots.append(global_plugin)

    agents_dir = target / ".agents"
    if args.log:
        if not agents_dir.is_dir():
            print(f"Error: .agents directory not found in {target}", file=sys.stderr)
            sys.exit(1)
        log_experience(agents_dir, args.log, args.component, args.status)

    if args.audit or not args.log:
        ok = audit_bloat(roots)
        if not ok:
            sys.exit(1)


if __name__ == "__main__":
    main()
