#!/usr/bin/env python3
"""Read coverage.py XML for changed UniFi MCP lines in two local Git trees."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

PACKAGE = "src/unifi_mcp"
PACKAGE_PARTS = ("src", "unifi_mcp")
REGULAR_FILE_MODES = {b"100644", b"100755"}
HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
CONDITION = re.compile(r"\d+% \((\d+)/(\d+)\)")


def _git(*args: str) -> bytes:
    result = subprocess.run(  # noqa: S603 -- Git receives an argv, with refs resolved before diffing.
        ["git", "--no-replace-objects", *args],  # noqa: S607 -- Use the caller's Git installation.
        check=False,
        capture_output=True,
        # Git applies this legacy variable after --unified, overriding the patch context.
        env={key: value for key, value in os.environ.items() if key != "GIT_DIFF_OPTS"},
    )
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed: {os.fsdecode(result.stderr).strip()}")
    return result.stdout


def _tree(ref: str) -> str:
    return _git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{tree}}").decode().strip()


def _changes(base: str, tree: str) -> dict[str, set[int]]:
    # Raw records keep rename destinations and filenames separate from patch quoting.
    raw = _git("diff", "--raw", "-z", "--no-abbrev", "--no-color", "--no-relative", "-M", "-l0", base, tree, "--")
    records = iter(raw.removesuffix(b"\0").split(b"\0")) if raw else iter(())
    changes = {}
    for record in records:
        old_mode, mode, old_blob, new_blob, status = record[1:].split()
        path = os.fsdecode(next(records))
        if status.startswith(b"R"):
            path = os.fsdecode(next(records))
        if mode in REGULAR_FILE_MODES and path.startswith(f"{PACKAGE}/"):
            old = old_blob.decode() if old_mode in REGULAR_FILE_MODES else None
            if lines := _new_lines(old, new_blob.decode()):
                changes[path] = lines
    return changes


def _new_lines(old_blob: str | None, new_blob: str) -> set[int]:
    if old_blob == new_blob:
        return set()
    if old_blob is None:
        content = _git("cat-file", "blob", new_blob)
        line_count = content.count(b"\n") + bool(content and not content.endswith(b"\n"))
        return set(range(1, line_count + 1))
    patch = _git(
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--text",
        "--no-indent-heuristic",
        "--diff-algorithm=myers",
        "--unified=0",
        "--inter-hunk-context=0",
        "--output-indicator-new=+",
        "--output-indicator-old=-",
        "--output-indicator-context= ",
        old_blob,
        new_blob,
    )
    lines = set()
    number = None
    for line in patch.split(b"\n"):
        if match := HUNK.match(line):
            number = int(match[1])
        elif number is not None and line.startswith((b"+", b" ")):
            if line.startswith(b"+"):
                lines.add(number)
            number += 1
    return lines


def _verified_xml(xml_path: Path, run_path: Path, base: str, tree: str) -> str:
    run = json.loads(run_path.read_text(encoding="utf-8"))
    if not isinstance(run, dict) or type(run.get("test_exit_code")) is not int:
        raise ValueError("Run record must contain an integer test_exit_code.")
    if run["test_exit_code"] != 0:
        raise ValueError(f"Test invocation exited with status {run['test_exit_code']}.")
    if run.get("base_tree") != base or run.get("tested_tree") != tree:
        raise ValueError("Run record does not match the compared base and tested tree.")
    data = xml_path.read_bytes()
    if run.get("coverage_sha256") != hashlib.sha256(data).hexdigest():
        raise ValueError("Coverage XML does not match the run record checksum.")
    xml = data.decode("utf-8-sig")
    if "<!DOCTYPE" in xml:
        raise ValueError("Coverage XML must be a coverage.py report without a DTD.")
    return xml


def _package_path(filename: str, sources: list[str]) -> str | None:
    path = PurePosixPath(filename)
    if ".." in path.parts:
        raise ValueError(f"Coverage filename contains a parent component: {filename!r}")
    if path.parts[:2] == PACKAGE_PARTS:
        return path.as_posix()
    if not path.is_absolute() and any(PurePosixPath(root).parts[-2:] == PACKAGE_PARTS for root in sources):
        return f"{PACKAGE}/{path}"
    return None


def _line_coverage(line: ElementTree.Element) -> tuple[str | None, int]:
    hits = int(line.attrib["hits"])
    if hits < 0:
        raise ValueError("Coverage hit count cannot be negative.")
    branch = line.get("branch", "false")
    if branch not in {"true", "false"}:
        raise ValueError("Coverage XML has an invalid branch attribute.")
    status = "uncovered_statement" if hits == 0 else None
    if branch == "false":
        return status, 0

    match = CONDITION.fullmatch(line.attrib["condition-coverage"])
    if match is None:
        raise ValueError("Coverage XML has invalid condition-coverage counts.")
    taken, total = int(match[1]), int(match[2])
    if taken > total or total < 2:
        raise ValueError("Coverage XML has invalid condition-coverage counts.")
    if hits and taken < total:
        status = "partial_branch"
    return status, total


def _file_coverage(node: ElementTree.Element) -> tuple[dict[int, str | None], int]:
    if node.find("lines") is None:
        raise ValueError("Coverage class is missing its lines element.")
    coverage = {}
    branches = 0
    for line in node.findall("lines/line"):
        number = int(line.attrib["number"])
        if number < 1 or number in coverage:
            raise ValueError(f"Coverage XML has an invalid or duplicate line number: {number}.")
        coverage[number], branch_count = _line_coverage(line)
        branches += branch_count
    return coverage, branches


def _coverage(xml: str) -> tuple[dict[str, dict[int, str | None]], int]:
    root = ElementTree.fromstring(xml)  # noqa: S314 -- _verified_xml rejects DTDs before parsing.
    if root.tag != "coverage" or root.find("packages") is None:
        raise ValueError("Expected a coverage.py Cobertura XML report.")
    sources = [source.text for source in root.findall("sources/source") if source.text]
    coverage = {}
    total_lines = total_branches = 0
    for node in root.findall("packages/package/classes/class"):
        lines, branches = _file_coverage(node)
        total_lines += len(lines)
        total_branches += branches
        filename = _package_path(node.attrib["filename"], sources)
        if filename is None:
            continue
        if filename in coverage:
            raise ValueError(f"Coverage XML has duplicate entries for {filename!r}.")
        coverage[filename] = lines
    if (total_lines, total_branches) != (int(root.attrib["lines-valid"]), int(root.attrib["branches-valid"])):
        raise ValueError("Coverage XML totals do not match its line and branch entries.")
    return coverage, total_branches


def _findings(base: str, tree: str, coverage: dict[str, dict[int, str | None]]) -> list[dict[str, str | int]]:
    findings = []
    for path, lines in sorted(_changes(base, tree).items()):
        file_coverage = coverage.get(path, {})
        findings.extend(
            {"path": path, "line": number, "status": status}
            for number in sorted(lines)
            if (status := file_coverage.get(number, "unassessed"))
        )
    return findings


def main() -> None:
    """Print a JSON advisory for the supplied base, tested tree, and coverage run."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Base ref or tree used in the comparison")
    parser.add_argument("--tested-tree", required=True, help="Ref or tree used by the test run")
    parser.add_argument("--coverage", required=True, type=Path, help="Existing coverage.py XML")
    parser.add_argument(
        "--run-record",
        required=True,
        type=Path,
        help="JSON with base_tree, tested_tree, test_exit_code, and coverage_sha256",
    )
    args = parser.parse_args()
    report: dict[str, object] = {"base_tree": args.base, "tested_tree": args.tested_tree}
    try:
        base = _tree(args.base)
        tree = _tree(args.tested_tree)
        report.update(base_tree=base, tested_tree=tree)
        coverage, branches = _coverage(_verified_xml(args.coverage, args.run_record, base, tree))
        report.update(
            status="available",
            branch_outcomes_reported=branches,
            findings=_findings(base, tree, coverage),
        )
    except (KeyError, ElementTree.ParseError) as error:
        report.update(status="unavailable", reason=f"Invalid coverage XML: {error}")
    except (OSError, ValueError) as error:
        report.update(status="unavailable", reason=str(error))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
