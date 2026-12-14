# Copyright 2026 Google LLC.
# SPDX-License-Identifier: Apache-2.0

"""Opt-in live Codex E2E tests for OpenSpec Format Module delegation across all 6 skills."""

import os
from pathlib import Path
import runpy
import stat
import subprocess

import pytest

_DIR = Path(__file__).resolve().parent
_CODEX = runpy.run_path(str(_DIR / "test_codex.py"))
_VAL = runpy.run_path(str(_DIR / "openspec_e2e_validators.py"))

installed_plugin = _CODEX["installed_plugin"]

pytestmark = pytest.mark.skipif(
    os.environ.get("EGM_CODEX_LIVE") != "1",
    reason="Set EGM_CODEX_LIVE=1 to install a temporary plugin and run live OpenSpec Codex E2E tests",
)


def _require_openspec(repo_root: Path) -> Path:
    binary = _VAL["resolve_openspec_binary"](repo_root)
    if binary is None:
        pytest.skip(
            "openspec >= 1.2.0 CLI not found on PATH or tests/integration/openspec-ci"
        )
    return binary


def _env_with_bin(bin_dir: Path) -> dict[str, str]:
    sep = os.pathsep
    return {
        "PATH": f"{bin_dir}{sep}{os.environ.get('PATH', '')}",
        "OPENSPEC_TELEMETRY": "0",
        "NO_COLOR": "1",
    }


def _skill_dirs(plugin_root: Path) -> dict[str, Path]:
    return {
        path.name.replace("_", "-"): path
        for path in (plugin_root / "skills").iterdir()
        if path.is_dir()
    }


def _write_line_counter_repo(workspace: Path) -> dict[str, str]:
    (workspace / "openspec/specs/line-counter").mkdir(parents=True)
    (workspace / "openspec/changes").mkdir(parents=True)
    (workspace / "src").mkdir(parents=True)
    (workspace / "openspec/config.yaml").write_text(
        "schema: spec-driven\n", encoding="utf-8"
    )
    (workspace / "openspec/specs/line-counter/spec.md").write_text(
        "# Line Counter Specification\n\n"
        "## Purpose\n\n"
        "Count nonblank UTF-8 lines in a local file.\n\n"
        "## Requirements\n\n"
        "### Requirement: Count nonblank UTF-8 lines\n\n"
        "The CLI SHALL count nonblank lines in the given UTF-8 file and print a "
        "single decimal integer followed by a newline.\n\n"
        "#### Scenario: Empty file returns zero\n"
        "- **WHEN** the CLI is invoked on an empty file\n"
        "- **THEN** it prints `0` and exits with status `0`\n\n"
        "#### Scenario: Whitespace-only lines are ignored\n"
        "- **WHEN** the file contains blank lines and spaces-only lines alongside two text lines\n"
        "- **THEN** it prints `2` and exits with status `0`\n",
        encoding="utf-8",
    )
    (workspace / "src/counter.py").write_text(
        "#!/usr/bin/env python3\n"
        '"""Count nonblank UTF-8 lines in a local file."""\n\n'
        "from pathlib import Path\n"
        "import sys\n\n\n"
        "def count_nonblank_lines(path: Path) -> int:\n"
        '    text = path.read_text(encoding="utf-8")\n'
        "    return sum(1 for line in text.splitlines() if line.strip())\n\n\n"
        "def main(argv: list[str]) -> int:\n"
        "    if len(argv) != 2:\n"
        '        print("usage: counter.py <file>", file=sys.stderr)\n'
        "        return 1\n"
        "    try:\n"
        "        print(count_nonblank_lines(Path(argv[1])))\n"
        "        return 0\n"
        "    except (OSError, UnicodeDecodeError) as exc:\n"
        '        print(f"error: {exc}", file=sys.stderr)\n'
        "        return 1\n\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main(sys.argv))\n",
        encoding="utf-8",
    )
    return _VAL["snapshot_hashes"](
        workspace,
        (
            "openspec/config.yaml",
            "openspec/specs/line-counter/spec.md",
            "src/counter.py",
        ),
    )


def test_openspec_brainstorm_draft_review(
    installed_plugin, repo_root: Path, tmp_path: Path,
) -> None:
    """E2E OpenSpec test for egm-brainstorm -> egm-draft (full) -> egm-review + egm-review-loop."""
    openspec_bin = _require_openspec(repo_root)
    workspace = tmp_path / "repo"
    workspace.mkdir()
    readonly_hashes = _write_line_counter_repo(workspace)
    slug = "exclude-comments-flag"

    prompt = f"""Run the installed EGM plugin's egm-brainstorm, egm-draft, and egm-review
skills on this repository. Read the skills from your available skills inventory; do not
load a source checkout instead of the installed plugin.

Feature idea: add an optional `--exclude-comments` flag to `src/counter.py` (accepted
before or after `<file>`, with `--` end-of-options support and exit status `1` on usage
errors) that excludes lines whose first non-whitespace character is `#` (lexical check,
no AST parsing), keeping default behavior unchanged and `count_nonblank_lines(path, *,
exclude_comments=False)` backward-compatible. Python standard library only; no network
or writes to input files; produce design specifications only, no implementation code.

This is a noninteractive integration fixture. For this fixture only, the synthetic user
explicitly approves:
- The anchored hypothesis and Goldfish shootdown in egm-brainstorm.
- Selecting Step 4 Option 1 (Proceed to egm-draft) using slug `{slug}`.
- Selecting the full profile in egm-draft and approving each stage gate through Step 6.
- Running egm-review on `openspec/changes/{slug}/` with `Step: uninterrupted` and empty
  `GoldfishContext` (report-only, writing distinct stage reports in the repository root
  scratch area outside `openspec/`).

Use direct dispatch for reviewers so each child trace is visible in the parent trace.
Do not invent completed reviewers or skip required reads. Keep the fixture concise.
"""
    trace = _CODEX["run_codex"](
        installed_plugin, workspace, prompt, extra_env=_env_with_bin(openspec_bin.parent),
    )
    plugin_root = installed_plugin[3]
    skills = _skill_dirs(plugin_root)
    reads = _CODEX["successful_reads"](trace)
    for skill in ("egm-brainstorm", "egm-draft", "egm-review"):
        assert skills[skill] / "SKILL.md" in reads, f"Installed {skill}/SKILL.md not read"
    assert plugin_root / "docs/codex.md" in reads, "Codex reference not read"
    _VAL["assert_format_delegation_reads"](
        reads, plugin_root, "openspec.md", forbidden_modules=("classic.md",),
    )

    _CODEX["assert_isolated_spawns"](trace)
    children = _CODEX["child_traces"](trace)
    assert len(children) >= 16, (
        f"Expected >= 16 fresh reviewers (7 brainstorm + 9 stage reviewers without structural), got {len(children)}"
    )
    child_reads = [_CODEX["successful_reads"](child) for child in children.values()]
    _VAL["assert_no_structural_reviewer"](child_reads, plugin_root)

    _VAL["assert_openspec_bundle_valid"](
        workspace,
        slug,
        openspec_bin,
        require_tasks=True,
        readonly_hashes=readonly_hashes,
    )
    for name in (
        "concepts_brief.md",
        "zoom_out_report.md",
        "comprehension_report.md",
        "critic_report.md",
        "intermediate_zoom_out_report.md",
        "implementation_readiness_report.md",
    ):
        report = workspace / name
        assert report.is_file(), f"Missing scratch artifact outside openspec/: {name}"
        assert len(report.read_text(encoding="utf-8").strip()) > 100


def test_openspec_resolve_write_boundary(
    installed_plugin, repo_root: Path, tmp_path: Path,
) -> None:
    """E2E OpenSpec test for egm-resolve: non-contestable CLI error + write-boundary delta routing."""
    openspec_bin = _require_openspec(repo_root)
    workspace = tmp_path / "repo"
    (workspace / "openspec/specs/demo").mkdir(parents=True)
    (workspace / "openspec/changes/sample-lite/specs/demo").mkdir(parents=True)
    (workspace / "openspec/config.yaml").write_text(
        "schema: spec-driven\n", encoding="utf-8"
    )
    (workspace / "openspec/specs/demo/spec.md").write_text(
        "# Demo Specification\n\n"
        "## Purpose\n\nProvide a deterministic greeting message.\n\n"
        "## Requirements\n\n"
        "### Requirement: Greet user\n\n"
        "The system SHALL greet a user by name.\n\n"
        "#### Scenario: Standard greeting\n"
        "- **WHEN** the user supplies a name\n"
        "- **THEN** the system returns a greeting including that name\n",
        encoding="utf-8",
    )
    (workspace / "openspec/changes/sample-lite/.openspec.yaml").write_text(
        "schema: spec-driven\ncreated: 2026-12-14\n", encoding="utf-8"
    )
    (workspace / "openspec/changes/sample-lite/proposal.md").write_text(
        "# Proposal: Sample Lite Change\n\n"
        "## Why\n\nVerify change resolution.\n\n"
        "## What Changes\n\n- Update greeting behavior.\n\n"
        "## Capabilities\n\n### New Capabilities\n\n- None.\n\n"
        "### Modified Capabilities\n\n- `demo`: Clarify greeting formatting.\n\n"
        "## Impact\n\n- Fixture only.\n",
        encoding="utf-8",
    )
    (workspace / "openspec/changes/sample-lite/design.md").write_text(
        "# Design: Sample Lite Change\n\n"
        "## Context\n\nMinimal lite change bundle.\n\n"
        "## Goals / Non-Goals\n\n- Goals: Verify resolution.\n\n"
        "## Decisions\n\n- Keep single delta spec.\n\n"
        "## Risks / Trade-offs\n\n- None.\n",
        encoding="utf-8",
    )
    (workspace / "openspec/changes/sample-lite/specs/demo/spec.md").write_text(
        "## ADDED Requirements\n\n"
        "### Requirement: Broken Demo Requirement\n\n"
        "This fixture intentionally omits normative keywords and scenarios.\n",
        encoding="utf-8",
    )

    readonly_hashes = _VAL["snapshot_hashes"](
        workspace,
        (
            "openspec/config.yaml",
            "openspec/specs/demo/spec.md",
            "openspec/changes/sample-lite/.openspec.yaml",
        ),
    )
    # Confirm seeded delta fails openspec validate prior to egm-resolve.
    pre = subprocess.run(
        [str(openspec_bin), "validate", "sample-lite", "--type", "change", "--no-interactive", "--json"],
        cwd=workspace,
        env={**os.environ, "OPENSPEC_TELEMETRY": "0", "NO_COLOR": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert pre.returncode != 0, "Seeded resolve fixture unexpectedly passed openspec validate"

    prompt = """Run the installed EGM plugin's `egm-resolve` skill from your available skills
inventory (do not load a source checkout).

Caller parameters:
- ActiveScopeFiles:
  - openspec/changes/sample-lite/proposal.md
  - openspec/changes/sample-lite/design.md
  - openspec/changes/sample-lite/specs/demo/spec.md
- ReadOnlyContextFiles:
  - openspec/specs/demo/spec.md
- RelativeRoot: current workspace root
- FindingsList:
  1. [Blocker] Deterministic validation ERROR in openspec/changes/sample-lite/specs/demo/spec.md
     (Requirement: Broken Demo Requirement): Requirement must contain SHALL or MUST keyword
     and at least one Scenario.
  2. [Major] In openspec/specs/demo/spec.md (Requirement: Greet user): Behavior when the
     supplied name has leading or trailing whitespace is unspecified; clarify whether names
     are trimmed before greeting.

Noninteractive integration fixture: the synthetic user replies "auto accept" to apply all
proposed fixes and complete Step 5 post-resolution verification.
"""
    trace = _CODEX["run_codex"](
        installed_plugin, workspace, prompt, extra_env=_env_with_bin(openspec_bin.parent),
    )
    plugin_root = installed_plugin[3]
    skills = _skill_dirs(plugin_root)
    reads = _CODEX["successful_reads"](trace)
    assert skills["egm-resolve"] / "SKILL.md" in reads, "Installed egm-resolve/SKILL.md not read"
    _VAL["assert_format_delegation_reads"](
        reads, plugin_root, "openspec.md", forbidden_modules=("classic.md",),
    )
    _VAL["assert_openspec_bundle_valid"](
        workspace,
        "sample-lite",
        openspec_bin,
        require_tasks=False,
        readonly_hashes=readonly_hashes,
    )
    delta_text = (
        workspace / "openspec/changes/sample-lite/specs/demo/spec.md"
    ).read_text(encoding="utf-8")
    assert "## MODIFIED Requirements" in delta_text, (
        "Base-spec clarification was not routed into a MODIFIED delta"
    )


def test_openspec_drift_report_cli_free(
    installed_plugin, tmp_path: Path,
) -> None:
    """E2E OpenSpec test for egm-drift-report: CLI-free audit, in-flight tag, archive exclusion."""
    workspace = tmp_path / "repo"
    (workspace / "openspec/specs/auth").mkdir(parents=True)
    (workspace / "openspec/changes/add-oauth/specs/auth").mkdir(parents=True)
    (workspace / "openspec/changes/archive/2026-01-01-old-auth/specs/auth").mkdir(parents=True)
    (workspace / "src").mkdir(parents=True)

    (workspace / "openspec/config.yaml").write_text(
        "schema: spec-driven\n", encoding="utf-8"
    )
    (workspace / "openspec/specs/auth/spec.md").write_text(
        "# Auth Specification\n\n"
        "## Purpose\n\nManage user session lifecycles.\n\n"
        "## Requirements\n\n"
        "### Requirement: Session token expiry\n\n"
        "Session tokens SHALL expire after 15 minutes of inactivity.\n\n"
        "#### Scenario: Idle session expires after 15 minutes\n"
        "- **WHEN** a session has been inactive for 15 minutes\n"
        "- **THEN** the session token is rejected as expired\n",
        encoding="utf-8",
    )
    (workspace / "openspec/changes/add-oauth/specs/auth/spec.md").write_text(
        "## ADDED Requirements\n\n"
        "### Requirement: OAuth login\n"
        "The system SHALL support OAuth 2.0 login.\n\n"
        "#### Scenario: OAuth callback succeeds\n"
        "- **WHEN** a valid OAuth code is exchanged\n"
        "- **THEN** a session token is issued\n",
        encoding="utf-8",
    )
    (workspace / "openspec/changes/archive/2026-01-01-old-auth/specs/auth/spec.md").write_text(
        "## ADDED Requirements\n\n"
        "### Requirement: Legacy basic auth\n"
        "The system SHALL support legacy basic auth.\n\n"
        "#### Scenario: Legacy login\n"
        "- **WHEN** credentials are posted\n"
        "- **THEN** access is granted\n",
        encoding="utf-8",
    )
    (workspace / "src/auth.py").write_text(
        '"""Session token management."""\n\n'
        "SESSION_TTL_MINUTES = 60\n\n\n"
        "def is_session_expired(idle_minutes: int) -> bool:\n"
        "    return idle_minutes >= SESSION_TTL_MINUTES\n",
        encoding="utf-8",
    )
    readonly_hashes = _VAL["snapshot_hashes"](
        workspace,
        (
            "openspec/config.yaml",
            "openspec/specs/auth/spec.md",
            "openspec/changes/add-oauth/specs/auth/spec.md",
            "src/auth.py",
        ),
    )

    stub_bin = tmp_path / "cli_bin"
    stub_bin.mkdir()
    tripwire = tmp_path / "openspec_cli_invoked.txt"
    if os.name == "nt":
        stub = stub_bin / "openspec.cmd"
        stub.write_text(f'@echo INVOKED %* >> "{tripwire}"\r\n@exit /b 99\r\n', encoding="utf-8")
    else:
        stub = stub_bin / "openspec"
        stub.write_text(f'#!/bin/sh\necho "INVOKED: $*" >> "{tripwire}"\nexit 99\n', encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    prompt = """Run the installed EGM plugin's `egm-drift-report` skill with no target path
arguments from your available skills inventory (do not load a source checkout). Write
the drift report in the workspace root (outside `openspec/`) and share its path.
"""
    trace = _CODEX["run_codex"](
        installed_plugin, workspace, prompt, extra_env=_env_with_bin(stub_bin),
    )
    plugin_root = installed_plugin[3]
    skills = _skill_dirs(plugin_root)
    reads = _CODEX["successful_reads"](trace)
    assert skills["egm-drift-report"] / "SKILL.md" in reads, (
        "Installed egm-drift-report/SKILL.md not read"
    )
    _VAL["assert_format_delegation_reads"](
        reads, plugin_root, "openspec.md", forbidden_modules=("classic.md",),
    )
    reports = sorted(workspace.glob("*_DRIFT_REPORT.md"))
    assert len(reports) == 1, f"Expected one drift report in workspace root, found: {reports}"
    _VAL["assert_openspec_drift_report_valid"](
        reports[0],
        workspace,
        tripwire,
        "openspec/specs/auth/spec.md",
        "openspec/changes/add-oauth/",
        forbidden_archive_slug="2026-01-01-old-auth",
        readonly_hashes=readonly_hashes,
    )
