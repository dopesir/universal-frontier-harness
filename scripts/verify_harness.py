#!/usr/bin/env python3
"""Universal Engineering Harness V2 - Health & Integrity Verification Script.

Validates:
1. Workspace entry point (.agents/AGENTS.md)
2. Core behavioral rules (13 rules in .agents/plugins/universal-harness/rules/AGENTS.md)
3. All 5 required skills with valid YAML frontmatter
4. All 5 persistent memory files in .agents/memory/
5. Plugin configuration (plugin.json, hooks.json)
6. Supporting scripts functionality (pre_invocation_check.py)

Usage:
    python verify_harness.py
Exit code 0 on all checks PASS, 1 on any FAIL.
"""

import json
import os
import re
import sys


def check_file_exists(path, description):
    if os.path.isfile(path):
        print(f"  [PASS] {description}: {os.path.basename(path)}")
        return True
    else:
        print(f"  [FAIL] {description} MISSING: {path}")
        return False


def check_skill(skill_dir, skill_name):
    skill_file = os.path.join(skill_dir, "SKILL.md")
    if not os.path.isfile(skill_file):
        print(f"  [FAIL] Skill '{skill_name}' missing SKILL.md")
        return False

    try:
        with open(skill_file, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception as e:
        print(f"  [FAIL] Skill '{skill_name}' could not be read: {e}")
        return False

    # Check for frontmatter
    fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.DOTALL)
    if not fm_match:
        print(f"  [FAIL] Skill '{skill_name}' missing valid YAML frontmatter")
        return False

    fm = fm_match.group(1)
    if f"name: {skill_name}" not in fm and f'name: "{skill_name}"' not in fm:
        print(f"  [FAIL] Skill '{skill_name}' frontmatter name mismatch")
        return False

    print(f"  [PASS] Skill '{skill_name}' verified")
    return True


def verify_plugin(plugin_dir, is_global=False):
    label = "Global Plugin" if is_global else "Workspace Plugin"
    print(f"\n--- Checking {label} ({plugin_dir}) ---")
    passed = True

    # Core rules (v7.1.0: 5 Sections & 6 Invariants)
    print("\n  Core Behavioral Rules:")
    rules_file = os.path.join(plugin_dir, "rules", "AGENTS.md")
    if check_file_exists(rules_file, f"{label} rules AGENTS.md"):
        with open(rules_file, "r", encoding="utf-8-sig") as f:
            rules_content = f.read()

        sections = [
            "The 6 Non-Negotiable Invariants",
            "The Finite State Machine",
            "The Ponytail YAGNI Ladder",
            "Web & UI Deliverables Protocol",
            "Skills & Progressive Disclosure",
        ]
        for idx, sec in enumerate(sections, 1):
            if sec in rules_content or f"## {idx}." in rules_content:
                print(f"    [PASS] Section {idx}: {sec}")
            else:
                print(f"    [FAIL] Section {idx} missing: {sec}")
                passed = False

        invariants = [
            "Reconnaissance Before Mutation",
            "Reproduce Before Repair",
            "Surgical Diff Principle",
            "Evidence-First Completion",
            "Circuit Breakers",
            "Caller & Invariant Preservation",
        ]
        for inv in invariants:
            if inv in rules_content:
                print(f"    [PASS] Invariant: {inv}")
            else:
                print(f"    [FAIL] Invariant missing: {inv}")
                passed = False
    else:
        passed = False

    # Skills catalog (11 skills)
    print("\n  Skills Catalog:")
    skills_dir = os.path.join(plugin_dir, "skills")
    required_skills = [
        "adversarial-review",
        "ast-repo-mapper",
        "cold-verification",
        "deep-web-research",
        "deterministic-lint-guard",
        "engineering-recon",
        "intent-grounding-and-architecture",
        "karpathy-engineering-principles",
        "multimodal-asset-engineering",
        "project-memory",
        "repro-first-debugging",
        "subagent-patterns"
    ]
    for s in required_skills:
        s_dir = os.path.join(skills_dir, s)
        if not check_skill(s_dir, s):
            passed = False

    # Plugin configuration & hooks
    print("\n  Plugin Configuration & Hooks:")
    plugin_json = os.path.join(plugin_dir, "plugin.json")
    hooks_json = os.path.join(plugin_dir, "hooks.json")
    if check_file_exists(plugin_json, "plugin.json"):
        try:
            with open(plugin_json, "r", encoding="utf-8-sig") as f:
                pj = json.load(f)
            print("    [PASS] plugin.json is valid JSON")
            pname = pj.get("name", "")
            if pname and not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", pname):
                print(f"    [FAIL] plugin.json name '{pname}' is not valid kebab-case")
                passed = False
        except Exception as e:
            print(f"    [FAIL] plugin.json invalid: {e}")
            passed = False
    else:
        passed = False

    if check_file_exists(hooks_json, "hooks.json"):
        try:
            with open(hooks_json, "r", encoding="utf-8-sig") as f:
                hj = json.load(f)
            print("    [PASS] hooks.json is valid JSON")
            if not isinstance(hj, dict) or not hj:
                print("    [FAIL] hooks.json is empty or non-object")
                passed = False
        except Exception as e:
            print(f"    [FAIL] hooks.json invalid: {e}")
            passed = False
    else:
        passed = False

    # Core runtime modules & lifecycle hooks
    print("\n  Core Engine & Lifecycle Hooks:")
    core_dir = os.path.join(plugin_dir, "core")
    hooks_dir = os.path.join(plugin_dir, "hooks")
    for mod_name in ("config.py", "contract.py", "evidence.py", "fast_lint.py", "graph_intel.py", "policy.py", "state_machine.py", "stop_gate.py"):
        if not check_file_exists(os.path.join(core_dir, mod_name), f"core/{mod_name}"):
            passed = False
    for hook_name in ("pre_invocation.py", "pre_tool.py", "post_tool.py", "stop_gate.py"):
        if not check_file_exists(os.path.join(hooks_dir, hook_name), f"hooks/{hook_name}"):
            passed = False

    # Live Antigravity 2.x hook contract smoke tests
    if os.path.isfile(os.path.join(hooks_dir, "pre_tool.py")) and os.path.isfile(os.path.join(hooks_dir, "post_tool.py")):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory(prefix="ufh_smoke_") as tmp:
            sample = os.path.join(tmp, "sample.py")
            with open(sample, "w", encoding="utf-8") as sf:
                sf.write("x = 1\n")

            def _run_smoke(script_name, payload):
                return subprocess.run(
                    [sys.executable, os.path.join(hooks_dir, script_name)],
                    cwd=plugin_dir,
                    input=json.dumps(payload),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )

            p1 = _run_smoke("pre_tool.py", {
                "hookEventName": "PreToolUse",
                "conversationId": "smoke-test",
                "workspacePaths": [tmp],
                "cwd": tmp,
                "toolCall": {"name": "edit_file", "args": {"Path": sample}},
            })
            d1 = json.loads(p1.stdout or "{}") if p1.returncode == 0 else {}
            if p1.returncode == 0 and d1.get("decision") == "deny":
                print("    [PASS] Antigravity 2.x PreToolUse Read-Before-Write guard active")
            else:
                print(f"    [FAIL] PreToolUse Read-Before-Write smoke failed: rc={p1.returncode} out={p1.stdout!r}")
                passed = False

            p2 = _run_smoke("post_tool.py", {
                "hookEventName": "PostToolUse",
                "conversationId": "smoke-test",
                "workspacePaths": [tmp],
                "cwd": tmp,
                "toolCall": {"name": "run_command", "args": {"CommandLine": "python -m unittest discover tests"}},
                "result": "Command exited with code 1.\nFAILED",
                "error": "exit status 1",
            })
            d2 = json.loads(p2.stdout or "{}") if p2.returncode == 0 else {"invalid": True}
            ev_path = os.path.join(tmp, ".agents", "sessions", "smoke-test", "evidence.jsonl")
            if p2.returncode == 0 and set(d2.keys()) <= {"overwriteResult"} and not os.path.exists(ev_path):
                print("    [PASS] Antigravity 2.x PostToolUse strict protojson & failure gate active")
            else:
                print(f"    [FAIL] PostToolUse smoke failed: rc={p2.returncode} out={p2.stdout!r}")
                passed = False

            p3 = _run_smoke("post_tool.py", {
                "hook_event_name": "PostToolUse",
                "session_id": "smoke-portable",
                "cwd": tmp,
                "tool_name": "Edit",
                "tool_input": {"file_path": sample},
            })
            if p3.returncode == 0:
                print("    [PASS] Portable 1.1.0 / Claude Code envelope negotiation active")
            else:
                print(f"    [FAIL] Portable PostToolUse smoke failed: rc={p3.returncode}")
                passed = False

    # Supporting scripts
    print("\n  Supporting Scripts:")
    for script_name in ["pre_invocation_check.py", "repo_map.py", "lint_guard.py", "serve_preview.py", "harness_rsi.py", "asset_inspector.py", "web_scraper.py"]:
        script_path = os.path.join(plugin_dir, "scripts", script_name)
        if not check_file_exists(script_path, script_name):
            passed = False

    return passed


def main():
    if "--version" in sys.argv:
        print("Universal Frontier Harness v7.4.0")
        sys.exit(0)

    print("=== Universal Frontier Harness v7.4.0 Health & Integrity Check ===")
    
    check_mode = "all" if "--all" in sys.argv else ("global" if "--global" in sys.argv else "auto")
    global_plugin_dir = os.path.expanduser(r"~\.gemini\config\plugins\universal-harness")
    
    # Parse explicit workspace override if provided
    workspace_override = None
    for idx, arg in enumerate(sys.argv):
        if arg == "--workspace" and idx + 1 < len(sys.argv):
            workspace_override = sys.argv[idx + 1]
            break
        elif arg.startswith("--workspace="):
            workspace_override = arg.split("=", 1)[1]
            break

    all_passed = True

    # 1. Check Workspace if requested/present
    if check_mode in ("auto", "all", "workspace"):
        workspace_found = False
        if workspace_override:
            candidate = os.path.abspath(workspace_override)
            if os.path.isfile(os.path.join(candidate, ".agents", "AGENTS.md")) or \
               os.path.isdir(os.path.join(candidate, ".agents", "plugins", "universal-harness")):
                workspace_found = True
            elif os.path.isdir(candidate) and os.path.basename(candidate) == ".agents":
                candidate = os.path.dirname(candidate)
                workspace_found = True
        else:
            candidate = os.path.abspath(os.getcwd())
            while True:
                if os.path.isfile(os.path.join(candidate, ".agents", "AGENTS.md")) or \
                   os.path.isdir(os.path.join(candidate, ".agents", "plugins", "universal-harness")):
                    workspace_found = True
                    break
                parent = os.path.dirname(candidate)
                if parent == candidate:
                    break
                candidate = parent

        if workspace_found:
            workspace_root = candidate
            agents_dir = os.path.join(workspace_root, ".agents")
            plugin_dir = os.path.join(agents_dir, "plugins", "universal-harness")

            print("\n1. Workspace Entry Point:")
            entry_point = os.path.join(agents_dir, "AGENTS.md")
            if not check_file_exists(entry_point, "Workspace entry AGENTS.md"):
                all_passed = False

            if not verify_plugin(plugin_dir, is_global=False):
                all_passed = False

            print("\n  Persistent Memory:")
            memory_dir = os.path.join(agents_dir, "memory")
            required_mem_files = [
                "task_state.md",
                "decisions.md",
                "constraints.md",
                "unresolved.md",
                "verification.md"
            ]
            for mf in required_mem_files:
                mf_path = os.path.join(memory_dir, mf)
                if not check_file_exists(mf_path, f"Memory file '{mf}'"):
                    all_passed = False
        elif check_mode == "workspace":
            print("ERROR: Could not locate active .agents harness in specified workspace.")
            sys.exit(1)
        elif check_mode == "all":
            print("\n[INFO] No active workspace harness detected in current path. Evaluating global installation.")

    # 2. Check Global Plugin
    if check_mode in ("auto", "all", "global"):
        if os.path.isdir(global_plugin_dir):
            if not verify_plugin(global_plugin_dir, is_global=True):
                all_passed = False
        else:
            if check_mode in ("all", "global"):
                print(f"\n[FAIL] Global plugin not found at: {global_plugin_dir}")
                all_passed = False

    print("\n=======================================================")
    if all_passed:
        print("RESULT: ALL HARNESS CHECKS PASSED. SYSTEM IS HEALTHY.")
        print("=======================================================")
        sys.exit(0)
    else:
        print("RESULT: ONE OR MORE CHECKS FAILED.")
        print("=======================================================")
        sys.exit(1)


if __name__ == "__main__":
    main()
