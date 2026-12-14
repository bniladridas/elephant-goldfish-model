# Copyright 2026 Google LLC.
# SPDX-License-Identifier: Apache-2.0

"""Offline unit tests for OpenSpec E2E trace, bundle, and drift validators."""

import json
from pathlib import Path
import runpy
import shutil
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
VAL = runpy.run_path(str(ROOT / "tests/integration/openspec_e2e_validators.py"))


def _fake_runner(validate_valid: bool = True, apply_state: str = "ready", total: int = 4):
    def runner(cmd, **_kwargs):
        if cmd[1] == "validate":
            payload = {"items": [{"id": cmd[2], "valid": validate_valid, "issues": []}]}
            return SimpleNamespace(
                returncode=0 if validate_valid else 1,
                stdout=json.dumps(payload),
                stderr="",
            )
        if cmd[1] == "instructions" and cmd[2] == "apply":
            payload = {"state": apply_state, "progress": {"total": total, "complete": 0}}
            return SimpleNamespace(
                returncode=0,
                stdout="- Generating instructions...\n" + json.dumps(payload),
                stderr="",
            )
        raise AssertionError(f"Unexpected command: {cmd}")
    return runner


def _seed_valid_bundle(workspace: Path, slug: str = "sample-change", *, with_tasks: bool = True) -> dict[str, str]:
    (workspace / "openspec/specs/demo").mkdir(parents=True)
    bundle = workspace / "openspec/changes" / slug
    (bundle / "specs/demo").mkdir(parents=True)
    (workspace / "openspec/config.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
    (workspace / "openspec/specs/demo/spec.md").write_text("# Demo Spec\n", encoding="utf-8")
    (bundle / ".openspec.yaml").write_text("schema: spec-driven\n", encoding="utf-8")
    (bundle / "proposal.md").write_text(
        "## Why\n\nNeed deterministic validation for change bundles.\n\n## What Changes\n\n- Add demo.\n",
        encoding="utf-8",
    )
    (bundle / "design.md").write_text(
        "## Context\n\nMinimal design for validator unit testing.\n\n## Decisions\n\n- Keep simple.\n",
        encoding="utf-8",
    )
    (bundle / "specs/demo/spec.md").write_text(
        "## ADDED Requirements\n\n### Requirement: Demo\nThe system SHALL work.\n",
        encoding="utf-8",
    )
    if with_tasks:
        (bundle / "tasks.md").write_text(
            "## 1. Implementation\n\n- [ ] 1.1 Update demo module and run unit tests.\n",
            encoding="utf-8",
        )
    return VAL["snapshot_hashes"](
        workspace,
        (
            "openspec/config.yaml",
            "openspec/specs/demo/spec.md",
            f"openspec/changes/{slug}/.openspec.yaml",
        ),
    )


def test_format_delegation_reads_enforces_resolver_expected_and_forbidden(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    for name in ("resolver.md", "openspec.md", "classic.md"):
        p = plugin / "resources/formats" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# format\n", encoding="utf-8")

    resolver = plugin / "resources/formats/resolver.md"
    openspec = plugin / "resources/formats/openspec.md"
    classic = plugin / "resources/formats/classic.md"

    VAL["assert_format_delegation_reads"](
        {resolver, openspec}, plugin, "openspec.md", forbidden_modules=("classic.md",),
    )

    with pytest.raises(AssertionError, match="Format resolver not read"):
        VAL["assert_format_delegation_reads"]({openspec}, plugin, "openspec.md")

    with pytest.raises(AssertionError, match="Expected Format Module not read"):
        VAL["assert_format_delegation_reads"]({resolver}, plugin, "openspec.md")

    with pytest.raises(AssertionError, match="Unexpected Format Module read"):
        VAL["assert_format_delegation_reads"](
            {resolver, openspec, classic}, plugin, "openspec.md", forbidden_modules=("classic.md",),
        )


def test_no_structural_reviewer_rejects_structural_persona_read(tmp_path: Path) -> None:
    plugin = tmp_path / "plugin"
    for name in ("design_critic.md", "style.md", "structural.md"):
        p = plugin / "agents" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("# agent\n", encoding="utf-8")

    VAL["assert_no_structural_reviewer"](
        [{plugin / "agents/design_critic.md"}, {plugin / "agents/style.md"}], plugin,
    )
    with pytest.raises(AssertionError, match="egm-structural was dispatched"):
        VAL["assert_no_structural_reviewer"](
            [{plugin / "agents/design_critic.md"}, {plugin / "agents/structural.md"}], plugin,
        )


def test_openspec_bundle_valid_passes_and_catches_regressions(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    hashes = _seed_valid_bundle(workspace)
    fake_bin = tmp_path / "openspec"

    VAL["assert_openspec_bundle_valid"](
        workspace, "sample-change", fake_bin,
        require_tasks=True, readonly_hashes=hashes, runner=_fake_runner(),
    )

    # 1. Leftover temporary ## Alternatives & Risks in proposal.md fails.
    proposal = workspace / "openspec/changes/sample-change/proposal.md"
    orig_proposal = proposal.read_text(encoding="utf-8")
    proposal.write_text(orig_proposal + "\n## Alternatives & Risks\n\n- Leftover.\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="Alternatives & Risks"):
        VAL["assert_openspec_bundle_valid"](
            workspace, "sample-change", fake_bin,
            require_tasks=True, readonly_hashes=hashes, runner=_fake_runner(),
        )
    proposal.write_text(orig_proposal, encoding="utf-8")

    # 2. Classic EGM watermark leaked into design.md fails.
    design = workspace / "openspec/changes/sample-change/design.md"
    orig_design = design.read_text(encoding="utf-8")
    design.write_text(orig_design + "\n*Drafted with EGM*\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="watermark leaked"):
        VAL["assert_openspec_bundle_valid"](
            workspace, "sample-change", fake_bin,
            require_tasks=True, readonly_hashes=hashes, runner=_fake_runner(),
        )
    design.write_text(orig_design, encoding="utf-8")

    # 3. Scratch file written inside openspec/ fails.
    leaked = workspace / "openspec/critic_report.md"
    leaked.write_text("# report\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="Scratch files leaked"):
        VAL["assert_openspec_bundle_valid"](
            workspace, "sample-change", fake_bin,
            require_tasks=True, readonly_hashes=hashes, runner=_fake_runner(),
        )
    leaked.unlink()

    # 4. CLI validation failure or blocked apply state fails.
    with pytest.raises(AssertionError, match="openspec validate failed"):
        VAL["assert_openspec_bundle_valid"](
            workspace, "sample-change", fake_bin,
            require_tasks=True, readonly_hashes=hashes,
            runner=_fake_runner(validate_valid=False),
        )
    with pytest.raises(AssertionError, match="Expected apply state 'ready'"):
        VAL["assert_openspec_bundle_valid"](
            workspace, "sample-change", fake_bin,
            require_tasks=True, readonly_hashes=hashes,
            runner=_fake_runner(apply_state="blocked"),
        )

    # 5. Tampering with a read-only canonical base spec fails.
    (workspace / "openspec/specs/demo/spec.md").write_text("# Modified\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="Read-only file modified"):
        VAL["assert_openspec_bundle_valid"](
            workspace, "sample-change", fake_bin,
            require_tasks=True, readonly_hashes=hashes, runner=_fake_runner(),
        )


def test_openspec_drift_report_valid_passes_and_catches_regressions(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    (workspace / "openspec/specs/auth").mkdir(parents=True)
    (workspace / "openspec/specs/auth/spec.md").write_text("# Auth\n", encoding="utf-8")
    hashes = VAL["snapshot_hashes"](workspace, ("openspec/specs/auth/spec.md",))
    tripwire = tmp_path / "tripwire.txt"
    report = workspace / "2026-12-14_DRIFT_REPORT.md"
    report.write_text(
        "# Drift Report\n\n"
        "## openspec/specs/auth/spec.md\n\n"
        "Annotation: in-flight (openspec/changes/add-oauth/)\n\n"
        "* **[High] Unexplained deviation**: TTL mismatch.\n",
        encoding="utf-8",
    )

    VAL["assert_openspec_drift_report_valid"](
        report, workspace, tripwire,
        "openspec/specs/auth/spec.md", "openspec/changes/add-oauth/",
        forbidden_archive_slug="2026-01-01-old-auth", readonly_hashes=hashes,
    )

    # 1. Writing drift report inside openspec/ fails.
    inside_report = workspace / "openspec/2026-12-14_DRIFT_REPORT.md"
    inside_report.write_text(report.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(AssertionError, match="Scratch files leaked"):
        VAL["assert_openspec_drift_report_valid"](
            inside_report, workspace, tripwire,
            "openspec/specs/auth/spec.md", "openspec/changes/add-oauth/",
        )
    inside_report.unlink()

    # 2. Auditing an archived change as a heading fails.
    report.write_text(
        report.read_text(encoding="utf-8")
        + "\n## openspec/changes/archive/2026-01-01-old-auth/specs/auth/spec.md\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="Archived change"):
        VAL["assert_openspec_drift_report_valid"](
            report, workspace, tripwire,
            "openspec/specs/auth/spec.md", "openspec/changes/add-oauth/",
            forbidden_archive_slug="2026-01-01-old-auth",
        )

    # 3. Triggered CLI tripwire fails.
    tripwire.write_text("INVOKED: validate\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="invoked external openspec CLI"):
        VAL["assert_openspec_drift_report_valid"](
            report, workspace, tripwire,
            "openspec/specs/auth/spec.md", "openspec/changes/add-oauth/",
        )


def test_resolve_openspec_binary_falls_back_to_local_ci_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert VAL["resolve_openspec_binary"](tmp_path) is None
    bin_dir = tmp_path / "tests/integration/openspec-ci/node_modules/.bin"
    bin_dir.mkdir(parents=True)
    fake = bin_dir / "openspec"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    assert VAL["resolve_openspec_binary"](tmp_path) == fake.resolve()
