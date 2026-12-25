"""Exercise the coverage reader against synthetic Git trees and coverage reports."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "changed_coverage.py"
PACKAGE = "src/unifi_mcp"
XML = """<coverage lines-valid="5" branches-valid="4">
  <sources><source>/archive/src/unifi_mcp/another checkout/src/unifi_mcp</source></sources>
  <packages><package><classes>
    <class filename="new name.py"><lines>
      <line number="2" hits="0"/>
      <line number="5" hits="1" branch="true" condition-coverage="50% (1/2)" missing-branches="exit"/>
      <line number="6" hits="1" branch="true" condition-coverage="100% (2/2)"/>
      <line number="7" hits="1"/>
      <line number="10" hits="0"/>
    </lines></class>
  </classes></package></packages>
</coverage>"""


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", "-c", "commit.gpgsign=false", *args],  # noqa: S607
        cwd=repo,
        capture_output=True,
        check=True,
        text=True,
    )
    return result.stdout.strip()


def _commit(repo: Path) -> str:
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "Synthetic fixture")
    return _git(repo, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def comparison(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.name", "Coverage Fixture")
    _git(repo, "config", "user.email", "fixture@example.invalid")
    source = repo / PACKAGE
    source.mkdir(parents=True)
    old_file = source / "old name.py"
    old_file.write_text(
        "def result():\n"
        '    value = ("before"\n'
        '             "before")\n'
        "    other = 1\n"
        "    if old:\n"
        "        if old:\n"
        "            other = 3\n"
        "    return value, other\n"
        "\n"
        "# This unchanged line has no hits.\n" + "# unchanged text retained for rename detection\n" * 8,
        encoding="utf-8",
    )
    (source / "deleted.py").write_text("deleted = True\n", encoding="utf-8")
    (source / "shorter.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    base = _commit(repo)
    renamed = source / "new name.py"
    renamed.write_text(
        old_file.read_text(encoding="utf-8")
        .replace("before", "after")
        .replace("if old", "if new")
        .replace("other = 3", "other = 4"),
        encoding="utf-8",
    )
    old_file.unlink()
    (source / "deleted.py").unlink()
    (source / "shorter.py").write_text("a = 1\nc = 3\n", encoding="utf-8")
    (repo / "notes.md").write_text("Docs change\n", encoding="utf-8")
    return repo, base, _commit(repo)


def _report(comparison: tuple[Path, str, str], xml: str | None = XML, **run_fields: object) -> dict:
    repo, base, tree = comparison
    coverage = repo.parent / "coverage.xml"
    run = repo.parent / "coverage-run.json"
    content = xml.encode() if xml is not None else b""
    if xml is not None:
        coverage.write_bytes(content)
    metadata = {
        "base_tree": base,
        "tested_tree": tree,
        "test_exit_code": 0,
        "coverage_sha256": hashlib.sha256(content).hexdigest(),
    }
    run.write_text(json.dumps(metadata | run_fields), encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [
            sys.executable,
            str(SCRIPT),
            "--base",
            base,
            "--tested-tree",
            tree,
            "--coverage",
            str(coverage),
            "--run-record",
            str(run),
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize("filename", ["new name.py", "src/unifi_mcp/new name.py"])
def test_reports_changed_lines_at_rename_destination(comparison, filename: str) -> None:
    _, base, tree = comparison
    xml = XML.replace('filename="new name.py"', f'filename="{filename}"')
    assert _report(comparison, xml) == {
        "base_tree": base,
        "tested_tree": tree,
        "status": "available",
        "branch_outcomes_reported": 4,
        "findings": [
            {"path": f"{PACKAGE}/new name.py", "line": 2, "status": "uncovered_statement"},
            {"path": f"{PACKAGE}/new name.py", "line": 3, "status": "unassessed"},
            {"path": f"{PACKAGE}/new name.py", "line": 5, "status": "partial_branch"},
        ],
    }


def test_diff_context_does_not_include_unchanged_lines(comparison, monkeypatch) -> None:
    repo, _, _ = comparison
    _git(repo, "config", "diff.suppressBlankEmpty", "true")
    monkeypatch.setenv("GIT_DIFF_OPTS", "--unified=3")
    report = _report(comparison)
    assert report["status"] == "available"
    assert [(row["line"], row["status"]) for row in report["findings"]] == [
        (2, "uncovered_statement"),
        (3, "unassessed"),
        (5, "partial_branch"),
    ]


def test_line_only_report_exposes_absent_branch_data(comparison) -> None:
    xml = """<coverage lines-valid="2" branches-valid="0">
      <packages><package><classes>
        <class filename="src/unifi_mcp/new name.py"><lines>
          <line number="2" hits="0"/><line number="5" hits="1"/>
        </lines></class>
      </classes></package></packages>
    </coverage>"""
    report = _report(comparison, xml)
    assert report["status"] == "available"
    assert report["branch_outcomes_reported"] == 0
    assert [row["status"] for row in report["findings"]] == [
        "uncovered_statement",
        "unassessed",
        "unassessed",
        "unassessed",
    ]


def test_docs_and_deletions_have_no_findings(comparison) -> None:
    repo, _, base = comparison
    (repo / "notes.md").write_text("Edited docs\n", encoding="utf-8")
    (repo / PACKAGE / "new name.py").unlink()
    (repo / PACKAGE / "shorter.py").write_text("a = 1\n", encoding="utf-8")
    report = _report((repo, base, _commit(repo)))
    assert report["status"] == "available"
    assert report["findings"] == []


def test_added_lines_include_last_line_without_newline(comparison) -> None:
    repo, _, base = comparison
    path = f"{PACKAGE}/added.py"
    (repo / path).write_bytes(b"a = 1\nb = 2")
    report = _report((repo, base, _commit(repo)))
    assert report["status"] == "available"
    assert report["findings"] == [
        {"path": path, "line": 1, "status": "unassessed"},
        {"path": path, "line": 2, "status": "unassessed"},
    ]


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"base_tree": "stale"}, "compared base"),
        ({"tested_tree": "stale"}, "tested tree"),
        ({"coverage_sha256": "stale"}, "checksum"),
        ({"test_exit_code": 1}, "exited with status 1"),
        ({"test_exit_code": False}, "integer test_exit_code"),
    ],
)
def test_unavailable_with_wrong_run_record(comparison, fields: dict, reason: str) -> None:
    report = _report(comparison, **fields)
    assert report["status"] == "unavailable"
    assert reason in report["reason"]
    assert "findings" not in report


@pytest.mark.parametrize(
    "xml",
    [None, "<coverage>", "<report/>", XML.replace("(1/2)", "(3/2)"), "<!DOCTYPE coverage>" + XML],
)
def test_unavailable_with_missing_or_bad_xml(comparison, xml: str | None) -> None:
    report = _report(comparison, xml)
    assert report["status"] == "unavailable"
    assert report["reason"]
    assert "findings" not in report
