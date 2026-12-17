# Changelog

All notable changes to the Universal Frontier Harness are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [7.4.0] - 2026-12-17

### Added
- **Update-Resilient Layered Configuration (`core/config.py`)**:
  - Added layered JSON configuration (`$PLUGIN_DATA/harness.json` -> `~/.gemini/config/harness.json` -> `<workspace>/.agents/harness.json`) supporting `extra_*_tools`, `validators.extra_commands` / `ignore_commands`, `lint.extra_exempt_extensions`, configurable `circuit_breaker_threshold` / `fail_mode`, and safe out-of-band `extensions` hooks so plugin/repo updates never conflict with machine-local customizations.
- **Intensive Web Research & Multi-Engine Scraper (`scripts/web_scraper.py`, `skills/deep-web-research`)**:
  - Zero-dependency core extractor with automatic upgrade tiers: `httpx` (HTTP/2) / `urllib` -> headless Playwright Chromium for JS SPAs (`--render` or auto-detection) -> native Markdown mirror negotiation (`--prefer-md`) -> PDF parsing (`pymupdf`/`pypdf`) -> optional `trafilatura`.
  - Link-density & semantic DOM boilerplate pruner, GFM Markdown table & code-fence compiler, JSON-LD/OpenGraph/headings extraction, and pure-Python Okapi BM25 `fit_markdown` relevance ranking (`--query`).
  - `discover` (`robots.txt`, `/llms.txt`, `/llms-full.txt`, recursive `.xml`/`.xml.gz` sitemaps, Atom/RSS) and polite `robots.txt`-compliant concurrent `crawl` with SHA-256 content deduplication, dossier export (`manifest.json`, `dossier.md`, `pages/`), thread-safe SQLite ETag cache, `Content-Type`/meta charset decoding, resilient Playwright browser discovery across `ms-playwright` revision updates, and fail-closed CAPTCHA/auth detection.
- **Zero-Drift Upgrader & Plugin Synchronizer (`scripts/init_harness.py`)**:
  - Added `--update` (upgrades harness runtime, rules, scripts, and skills in place while strictly preserving `memory/` and `harness.json`) and `--sync-plugin` for one-command synchronization to Antigravity plugins.

### Fixed
- **Workspace Hook CWD Resolution (`scripts/init_harness.py`)**:
  - Fixed generated `.agents/hooks.json` command paths to `./hooks/...` (matching Antigravity's `cwd` = directory containing `hooks.json`) and `.agents/hooks/hooks.json` to `./...`.
- **Multi-Protocol Dialect Negotiation (`core/policy.py`, `hooks/*.py`)**:
  - Added `detect_hook_dialect()` and `format_hook_output()` so `PreInvocation`, `SessionStart`, `PreToolUse`, `PostToolUse`, and `Stop` automatically emit valid payloads for both Antigravity native (`injectSteps`/`overwriteResult`) and Agent Plugins 1.1.0 / Claude Code (`additional_context`), plus broader tool aliases (`apply_patch`, `str_replace_editor`, `move_file`, `run_in_terminal`, etc.).
- **Audit Tool Discovery (`scripts/harness_rsi.py`)**:
  - Fixed context-bloat audit to auto-discover workspace `.agents/`, repo root, and global plugin skills without failing when `.agents/` is absent.

---

## [7.3.0] - 2026-12-14

### Fixed
- **Antigravity 2.x / v2.38+–v2.40+ Lifecycle Hook Compatibility (`core/policy.py`, `hooks/*.py`)**:
  - Updated `classify_action()` and path extraction to support Antigravity 2.x tool names and `Path` arguments (`read_file`, `write_file`, `edit_file`), relative path resolution against payload `cwd`, Windows drive-letter normalization (`os.path.normcase`), `file://` URI stripping, and Claude Code / Agent Plugins 1.1.0 `snake_case` tool envelopes (`tool_name` / `tool_input` / `session_id`).
  - Rebuilt `hooks/post_tool.py` for strict `protojson` `PostToolUse` compliance (`{}` or `{"overwriteResult": ...}`), accurately reading `error` and `result` exit footers (`Command exited with code N`), blocking background/non-test commands from generating false-pass `AUTO_TEST` entries, and resolving syntax/command failures after clean repairs.
  - Updated `hooks/pre_tool.py` circuit breaker to reset command failure latches upon subsequent code mutations so TDD red-green loops never deadlock.
  - Updated `hooks/pre_invocation.py` to emit non-deprecated `{"systemMessage": {"systemMessage": ...}}` steps, gate turn notices on `invocationNum == 0`, and hash-deduplicate unchanged `task_state.md` reminders across consecutive turns.
  - Updated `hooks/stop_gate.py` to honor `terminationReason` (`USER_CANCELED`, `ERROR`, `MAX_TOKEN_BUDGET_EXCEEDED`, etc.) and `continuationActive` bounds.
- **Linter False-Positive Prevention (`core/fast_lint.py`)**:
  - Exempted `.yaml`, `.yml`, `.toml`, `.sh`, `.ps1`, `.bat`, `.ini`, `.cfg`, `.env`, `.jsonl`, `.csv` from JS/C delimiter checks so `#` comments and prose apostrophes do not trigger syntax errors.
- **Workspace Hook Discovery (`scripts/init_harness.py`)**:
  - Installs workspace hooks at `.agents/hooks.json` (Antigravity's workspace discovery path) alongside `.agents/hooks/hooks.json`.
- **Verifier & Plugin Sync (`scripts/verify_harness.py`, `plugin.json`, `skills/live-preview`)**:
  - Expanded `verify_harness.py` to validate `core/`, `hooks/`, `plugin.json`, and run live Antigravity 2.x subprocess smoke tests.
  - Upgraded `plugin.json` to Antigravity v1 plugin schema (`$schema`, `displayName`, `suggestedPrompts`, `v7.3.0`) and synced `skills/live-preview/scripts/serve_preview.py`.

---

## [7.2.0] - 2026-11-24

### Added
- **Karpathy Senior-SWE Principles (`skills/karpathy-engineering-principles`)**:
  - Distilled and formalized Andrej Karpathy's 4 core guidelines: Think Before Coding, Simplicity First (Ponytail YAGNI Ladder), Surgical Changes (Zero Drive-By Mutations), and Goal-Driven Execution.
- **Multimodal Asset Engineering & Decompilation (`skills/multimodal-asset-engineering`, `scripts/asset_inspector.py`)**:
  - Headless asset inspection and decompilation across 6 modalities (3D meshes, 2D rasters, SVG vectors, typography fonts, audio, motion rigs).
  - Codified **`SLOP-12` (The LLM Asset Decompilation Law)**: Prohibits ungrounded procedural 3D sculpting or raster guessing; mandates decompiling binary assets into structured AST/JSON/code via headless toolkits (`glTF-Transform`, `gltfjsx`, `vtracer`, `fonttools`, `svgo`, `ffmpeg`).
- **Plugin Synchronization**:
  - Integrated live runtime plugin definitions into repository: `hooks.json`, `plugin.json`, `scripts/lint_guard.py`, `scripts/pre_invocation_check.py`, `scripts/repo_map.py`.
  - Added synchronized skills: `deterministic-lint-guard`, `intent-grounding-and-architecture`, `project-memory`, and `subagent-patterns`.

### Changed
- **Windows UTF-8 Stream Handling (`scripts/serve_preview.py`)**:
  - Reconfigured standard output stream to explicit UTF-8 on Windows environments to eliminate console encoding crashes.

---

## [7.1.1] - 2026-10-20

### Added
- **Harness² Recursive Self-Improvement Engine (`scripts/harness_rsi.py`)**:
  - Implements recursive harness adaptation inspired by Google Cloud AI Research's Harness² framework.
  - Automated context bloat auditing (`--audit`) enforcing a strict $\le 25\text{k}$ token ceiling to eliminate prompt degradation.
  - Trajectory and empirical continual learning recorder (`--log`) targeting `experience.md`.
- **Spatial Multi-Viewport Workbench (`scripts/serve_preview.py`)**:
  - Background HTTP preview daemon hosting a multi-viewport testing suite at `/__spatial__`.
  - Concurrent live rendering across Desktop ($1440\text{px}$), Tablet ($768\text{px}$), and Mobile ($390\text{px}$) viewports.
- **`SLOP-11` Zero-Remote Asset Sandboxing**:
  - Codified into Section 4 of operational kernel rules.
  - Prohibits ungrounded external CDN dependencies; mandates local sandboxing in `assets/`.
- **Awwwards Creative Engineering Laws**:
  - Added formal constraints: Single Motion Verb easing (`cubic-bezier(0.16, 1, 0.3, 1)`), extreme typographic scale contrast ratio ($\ge 7.0$), and negative space void ratio ($35\% - 65\%$).

### Changed
- **Delimiter Linting Resilience (`core/fast_lint.py`)**:
  - Exempted markup and documentation formats (`.md`, `.txt`, `.rst`, `.html`, `.svg`, `.xml`) from delimiter checks to prevent false syntax flags.

---

## [7.1.0] - 2026-10-17

### Added
- **Graph-Aware Intelligence Engine (`core.graph_intel`)**:
  - **Native AST Dependency Extraction**: Real-time dependency graph mapping and caller resolution built entirely on Python standard library `ast` with zero external dependencies.
  - **Graphify Consumer Adapter**: Automatically detects and ingests Graphify output (`graphify-out/graph.json` or `.graphify/graph.json`) when present to augment metrics with multi-language nodes and Louvain communities.
  - **Zero Setup Required**: Explicitly decoupled — users and autonomous agents do **NOT** need to install, configure, or initialize Graphify; the native engine functions out of the box.
  - **Blast-Radius Protection**: Computes risk levels (`NONE`, `LOW`, `MEDIUM`, `HIGH`) and surfaces surgical advisories when an agent attempts to mutate high-blast-radius files (5+ dependents) without inspecting callers.
  - **Strict Blast Radius Mode**: Added `strict-blast-radius` contract mode allowing projects to hard-block uninspected high-blast-radius modifications.
  - **Interactive CLI Diagnostics**: Added `python -m core.graph_intel status`, `blast-radius <file>`, and `dependents <file>` commands (<0.3ms cached latency).
- **Symbol Map Blast Radius Annotations (`skills/ast-repo-mapper`)**:
  - Added `--with-blast-radius` flag to `repo_map.py` to annotate file headers with risk levels and dependent counts directly in the structural symbol tree.
- **Unit Test Coverage**:
  - Added 6 new unit tests in `tests/test_graph_intel.py`, expanding the test suite to 50 automated tests.

---

## [7.0.1] - 2026-10-17

### Added
- **Hardened Project Installer (`scripts/init_harness.py`)**:
  - Added `--dry-run` flag to preview planned operations without modifying files.
  - Added safe-by-default file preservation: existing rules and hooks are skipped unless explicitly authorized.
  - Added automated timestamped backups (`.bak.<timestamp>`) when `--overwrite` is specified.
  - Added `--uninstall` flag to cleanly remove runtime files while strictly preserving `.agents/memory/` and user data.
  - Full runtime distribution: now installs `.agents/rules/`, `.agents/core/` (all 7 core modules), and `.agents/hooks/` (all 4 hook scripts + manifest).
  - Cross-platform support for paths containing spaces.
- **Fail-Closed Contract Enforcement**:
  - `core.contract.load_contract` now raises `ValueError` if a physical contract file is corrupted.
  - `core.stop_gate.evaluate_stop` catches corrupted contracts and fails closed (`decision: "continue"`).
- **Strict Evidence Validation**:
  - `core.evidence.owned_validator_pass` now enforces exact integer `exit_code == 0`, exact boolean `passed is True`, non-empty `command` string, and matches `task_id` against the active contract.
  - Rejects string exit codes, contradictory outputs, and evidence from mismatched tasks.
- **Honest Language Validation Levels**:
  - `core.fast_lint.LintResult` now reports explicit `validation_level`: `"ast_parse"` (Python), `"full_json_parse"` (JSON), and `"delimiter_balance"` (JS/TS).
- **Expanded Test Suite**:
  - Added 28 new tests across `tests/test_installation.py` (9 tests), `tests/test_enforcement_and_evidence.py` (10 tests), and `tests/test_language_validation.py` (9 tests), bringing total test inventory to 44 passing tests.
- **Documentation Suite**:
  - Added `docs/INSTALLATION.md`, `docs/ARCHITECTURE.md`, `docs/COMPATIBILITY.md`, `docs/TROUBLESHOOTING.md`, `SECURITY.md`, and `BENCHMARK_PROTOCOL.md`.

### Fixed
- Fixed CI badge URL in `README.md` to point to `dopesir/universal-frontier-harness`.
- Fixed packaging console scripts in `pyproject.toml` by removing hyphenated import references.
- Fixed hanging on TTY `sys.stdin` in hook scripts (`pre_tool.py`, `post_tool.py`, `stop_gate.py`).
- Fixed hardcoded test count in `scripts/verify_harness.py`.

---

## [7.0.0] - 2026-10-15

### Added
- Initial public release of Universal Frontier Engineering Harness.
- Pure Python standard library implementation with zero external runtime dependencies.
- Sub-15ms fast AST syntax linter and delimiter scanner (`core.fast_lint`).
- Deterministic action policy engine with read-before-write, scope fencing, and circuit breaker (`core.policy`).
- Cryptographic timestamped append-only evidence ledger (`core.evidence`).
- Finite state machine (FSM) enforcing 6 lifecycle stages (`core.state_machine`).
- Mechanical stop gate for turn completion (`core.stop_gate`).
- Multi-agent orchestration roles: Coordinator, Researcher, Implementer, Hostile Verifier.
- Cross-platform CI matrix covering Ubuntu, Windows, and macOS on Python 3.10, 3.11, and 3.12.
