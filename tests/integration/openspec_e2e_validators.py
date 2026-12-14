# Copyright 2026 Google LLC.
# SPDX-License-Identifier: Apache-2.0

"""Reusable, harness-agnostic validators for OpenSpec E2E integration tests."""

from collections.abc import Iterable
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

SCRATCH_PATTERNS = (
    "concepts_brief.md",
    "design_draft.md",
    "goldfish_review_report.md",
    "SITEMAP.md",
)


def snapshot_hashes(root: Path, rel_paths: Iterable[str]) -> dict[str, str]:
    """Computes SHA-256 digests for read-only workspace files before a run."""
    digests: dict[str, str] = {}
    for rel in rel_paths:
        path = root / rel
        assert path.is_file(), f"Read-only fixture file missing before run: {rel}"
        digests[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return digests


def assert_readonly_hashes_unchanged(
    root: Path, expected_hashes: dict[str, str],
) -> None:
    """Asserts every tracked read-only file is byte-for-byte unchanged."""
    for rel, expected in expected_hashes.items():
        path = root / rel
        assert path.is_file(), f"Read-only file deleted during run: {rel}"
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        assert actual == expected, f"Read-only file modified during run: {rel}"


def assert_format_delegation_reads(
    reads: set[Path],
    plugin_root: Path,
    expected_module: str,
    forbidden_modules: tuple[str, ...] = (),
) -> None:
    """Verifies native trace reads loaded resolver.md and only expected Format Modules."""
    resolved_reads = {p.resolve() for p in reads}
    resolver = (plugin_root / "resources/formats/resolver.md").resolve()
    expected = (plugin_root / "resources/formats" / expected_module).resolve()
    assert resolver in resolved_reads, (
        f"Format resolver not read in native trace: {resolver}"
    )
    assert expected in resolved_reads, (
        f"Expected Format Module not read in native trace: {expected}"
    )
    for mod in forbidden_modules:
        forbidden = (plugin_root / "resources/formats" / mod).resolve()
        assert forbidden not in resolved_reads, (
            f"Unexpected Format Module read in native trace: {forbidden}"
        )


def assert_no_structural_reviewer(
    child_read_sets: Iterable[set[Path]], plugin_root: Path,
) -> None:
    """Verifies no spawned reviewer read agents/structural.md (stage7_structural: skip)."""
    structural = (plugin_root / "agents/structural.md").resolve()
    for reads in child_read_sets:
        resolved = {p.resolve() for p in reads}
        assert structural not in resolved, (
            "egm-structural was dispatched despite stage7_structural: skip"
        )


def extract_json_payload(raw_output: str) -> dict[str, Any]:
    """Extracts the JSON object from openspec CLI stdout (ignoring leading spinner lines)."""
    start = raw_output.find("{")
    assert start != -1, f"No JSON payload found in CLI output: {raw_output!r}"
    return json.loads(raw_output[start:])


def resolve_openspec_binary(repo_root: Path) -> Path | None:
    """Locates the openspec CLI on PATH or in tests/integration/openspec-ci."""
    on_path = shutil.which("openspec")
    if on_path:
        return Path(on_path).resolve()
    bin_dir = repo_root / "tests/integration/openspec-ci/node_modules/.bin"
    candidates = ("openspec.cmd", "openspec") if os.name == "nt" else ("openspec",)
    for name in candidates:
        candidate = bin_dir / name
        if candidate.is_file():
            return candidate.resolve()
    return None


def _is_scratch_filename(name: str) -> bool:
    if name in SCRATCH_PATTERNS:
        return True
    lower = name.lower()
    return lower.endswith("_report.md") or lower.endswith("_drift_report.md")


def assert_no_scratch_in_openspec(workspace: Path) -> None:
    """Asserts no EGM scratch reports or briefs were written inside openspec/."""
    openspec_dir = workspace / "openspec"
    if not openspec_dir.exists():
        return
    leaked = [
        str(p.relative_to(workspace))
        for p in openspec_dir.rglob("*")
        if p.is_file() and _is_scratch_filename(p.name)
    ]
    assert not leaked, f"Scratch files leaked inside openspec/: {leaked}"


def assert_openspec_bundle_valid(
    workspace: Path,
    slug: str,
    openspec_bin: Path,
    *,
    require_tasks: bool = True,
    require_no_alternatives_in_proposal: bool = True,
    readonly_hashes: dict[str, str] | None = None,
    runner: Any = subprocess.run,
) -> None:
    """Validates an agent-generated OpenSpec Change bundle on disk and via the CLI."""
    if readonly_hashes is not None:
        assert_readonly_hashes_unchanged(workspace, readonly_hashes)
    assert_no_scratch_in_openspec(workspace)

    bundle = workspace / "openspec/changes" / slug
    assert bundle.is_dir(), f"Missing OpenSpec change bundle directory: {bundle}"
    required = [".openspec.yaml", "proposal.md", "design.md"]
    if require_tasks:
        required.append("tasks.md")
    for rel in required:
        path = bundle / rel
        assert path.is_file(), f"Missing required Change bundle artifact: {rel}"
        text = path.read_text(encoding="utf-8")
        if rel != ".openspec.yaml":
            assert len(text.strip()) > 40, f"Trivial Change bundle artifact: {rel}"

    for path in bundle.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        assert "*Drafted with EGM*" not in text, (
            f"Classic EGM watermark leaked into OpenSpec artifact: {path}"
        )

    if require_no_alternatives_in_proposal:
        proposal_text = (bundle / "proposal.md").read_text(encoding="utf-8")
        assert not re.search(r"^##\s+Alternatives\s*&\s*Risks\b", proposal_text, re.MULTILINE), (
            "Temporary ## Alternatives & Risks section was not removed from proposal.md"
        )

    env = {**os.environ, "OPENSPEC_TELEMETRY": "0", "NO_COLOR": "1"}
    val = runner(
        [str(openspec_bin), "validate", slug, "--type", "change", "--no-interactive", "--json"],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert val.returncode == 0, (
        f"openspec validate failed (exit {val.returncode}): {val.stdout}\n{val.stderr}"
    )
    val_payload = extract_json_payload(val.stdout)
    items = val_payload.get("items", [])
    assert items and items[0].get("valid") is True, (
        f"openspec validate did not report valid=true: {val_payload}"
    )

    if require_tasks:
        apply = runner(
            [str(openspec_bin), "instructions", "apply", "--change", slug, "--json"],
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert apply.returncode == 0, (
            f"openspec instructions apply failed (exit {apply.returncode}): {apply.stdout}\n{apply.stderr}"
        )
        apply_payload = extract_json_payload(apply.stdout)
        assert apply_payload.get("state") == "ready", (
            f"Expected apply state 'ready', got: {apply_payload}"
        )
        assert apply_payload.get("progress", {}).get("total", 0) >= 1, (
            f"Expected >= 1 parsed task in tasks.md, got: {apply_payload}"
        )


def assert_openspec_drift_report_valid(
    report_path: Path,
    workspace: Path,
    tripwire_path: Path,
    expected_spec_heading: str,
    expected_inflight_change: str,
    *,
    forbidden_archive_slug: str = "",
    readonly_hashes: dict[str, str] | None = None,
) -> None:
    """Validates a CLI-free egm-drift-report run on an OpenSpec workspace."""
    assert not tripwire_path.exists(), (
        f"egm-drift-report invoked external openspec CLI (tripwire written): {tripwire_path}"
    )
    if readonly_hashes is not None:
        assert_readonly_hashes_unchanged(workspace, readonly_hashes)
    assert_no_scratch_in_openspec(workspace)
    assert report_path.is_file(), f"Missing drift report: {report_path}"

    openspec_resolved = (workspace / "openspec").resolve()
    report_resolved = report_path.resolve()
    assert openspec_resolved not in report_resolved.parents, (
        f"Drift report was written inside openspec/: {report_resolved}"
    )

    text = report_path.read_text(encoding="utf-8")
    assert re.search(
        rf"^##\s+{re.escape(expected_spec_heading)}\b", text, re.MULTILINE
    ), f"Missing repo-relative spec heading '## {expected_spec_heading}'"
    assert "in-flight" in text.lower(), "Missing 'in-flight' annotation for active change overlap"
    assert expected_inflight_change in text, (
        f"Missing active change path {expected_inflight_change!r} in drift report"
    )
    if forbidden_archive_slug:
        assert not re.search(
            rf"^##\s+.*{re.escape(forbidden_archive_slug)}", text, re.MULTILINE
        ), f"Archived change {forbidden_archive_slug!r} must not be audited as a drifted spec"
