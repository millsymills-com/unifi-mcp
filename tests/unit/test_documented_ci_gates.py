"""Keep current contributor commands aligned with CI (#513).

Compare the tool, operation, and scopes. CI-only output/coverage options and uv
runner options are deliberately excluded; historical plans are not current docs.
"""

from __future__ import annotations

import logging
import re
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = ".github/workflows/ci.yml"
# The README and PR template omit the lock check. Ruff hooks receive staged files,
# so their different scope is checked separately.
_SURFACES = {
    "CLAUDE.md": ("lock", "lint", "format", "ty", "pytest"),
    "CONTRIBUTING.md": ("lock", "lint", "format", "ty", "pytest"),
    "README.md": ("lint", "format", "ty", "pytest"),
    ".pre-commit-config.yaml": ("ty",),
    ".github/PULL_REQUEST_TEMPLATE.md": ("ty", "pytest"),
}
_STEPS = {
    "lock": ("lint", "Verify lockfile in sync"),
    "lint": ("lint", "Ruff lint"),
    "format": ("lint", "Ruff format check"),
    "ty": ("typecheck", "ty check"),
    "pytest": ("test", "Run tests"),
}


def _command(root: Path, gate: str) -> tuple[str, int]:
    """Read the command and its source line from the actual workflow."""
    source = (root / _WORKFLOW).read_text(encoding="utf-8")
    workflow = yaml.safe_load(source)
    job, name = _STEPS[gate]
    step = next(step for step in workflow["jobs"][job]["steps"] if step.get("name") == name)
    tokens = shlex.split(step["run"])
    if gate != "lock":
        assert tokens[:3] == ["uv", "run", "--no-sync"], step["run"]
        tokens = tokens[3:]
    # Workflow renderer output is irrelevant to contributor command equivalence.
    tokens = [token for token in tokens if not token.startswith("--output-format=")]
    if gate == "pytest":
        # Compare the test scopes, excluding CI's coverage and verbosity options.
        end = next((i for i, token in enumerate(tokens) if token.startswith("-")), len(tokens))
        tokens = tokens[:end]
        assert tokens[:1] == ["pytest"]
        assert len(tokens) > 1, f"Missing pytest scope: {step['run']}"
    command = " ".join(tokens)
    first_line = " ".join(shlex.split(step["run"])[:4])
    line = next(i for i, text in enumerate(source.splitlines(), 1) if first_line in text)
    return command, line


def _assert_surface(root: Path, surface: str, gate: str) -> None:
    command, line = _command(root, gate)
    text = (root / surface).read_text(encoding="utf-8")
    # Compare complete command scopes, so narrowing CI to src/ alone cannot
    # accidentally match the prefix of a stale documented src/ tests/ command.
    candidates = []
    prefix = " ".join(command.split()[:2])
    for fragment in re.split(r"[`\n]", text):
        match = re.search(rf"\b{re.escape(prefix)}(?:\s|$)", fragment)
        if match is None:
            continue
        tokens = shlex.split(fragment[match.start() :])
        if gate == "pytest":
            end = next((i for i, token in enumerate(tokens) if token.startswith("-")), len(tokens))
            tokens = tokens[:end]
        candidates.append(" ".join(tokens))
    assert command in candidates, f"{surface}: missing {command!r} from {_WORKFLOW}:{line}"


@pytest.mark.parametrize(("surface", "gate"), [(s, g) for s, gates in _SURFACES.items() for g in gates])
def test_documented_gate_matches_ci(surface: str, gate: str) -> None:
    _assert_surface(_REPO_ROOT, surface, gate)


@pytest.mark.parametrize("surface", list(_SURFACES))
@pytest.mark.parametrize("scope", ["src/ tests/ scripts/", "src/"])
def test_ci_scope_change_requires_doc_update(tmp_path: Path, surface: str, scope: str) -> None:
    """A workflow-only scope mutation must fail against every ty surface."""
    workflow = tmp_path / _WORKFLOW
    workflow.parent.mkdir(parents=True)
    source = (_REPO_ROOT / _WORKFLOW).read_text(encoding="utf-8")
    changed = source.replace("ty check src/ tests/", f"ty check {scope}")
    assert changed != source
    workflow.write_text(changed)
    doc = tmp_path / surface
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text((_REPO_ROOT / surface).read_text(encoding="utf-8"))
    with pytest.raises(AssertionError, match=surface.replace(".", r"\.")):
        _assert_surface(tmp_path, surface, "ty")


def test_pytest_requires_explicit_scope(tmp_path: Path) -> None:
    workflow = tmp_path / _WORKFLOW
    workflow.parent.mkdir(parents=True)
    source = (_REPO_ROOT / _WORKFLOW).read_text(encoding="utf-8")
    changed = source.replace("pytest tests/unit/ tests/property/", "pytest")
    assert changed != source
    workflow.write_text(changed)
    with pytest.raises(AssertionError, match="Missing pytest scope"):
        _command(tmp_path, "pytest")


@pytest.mark.parametrize(
    ("workflow", "job"),
    [
        ("ci", "lint"),
        ("ci", "typecheck"),
        ("ci", "test"),
        ("ci", "offline-transport"),
        ("ci", "audit"),
        ("security", "bandit"),
        ("security", "pip-audit"),
    ],
)
def test_jobs_check_committed_lock_before_running_tools(workflow: str, job: str) -> None:
    path = _REPO_ROOT / ".github/workflows" / f"{workflow}.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    commands = [step for step in steps if "run" in step]
    assert commands.pop(0)["run"] in ("uv python install 3.13", "uv python install ${{ matrix.python-version }}")
    if job == "lint":
        check = commands.pop(0)
        assert check["name"] == "Verify lockfile in sync"
        assert check["run"] == "uv lock --check"
        assert "if" not in check
        assert "continue-on-error" not in check

    install = commands.pop(0)
    assert install["run"] == "uv sync --locked --extra dev"
    assert "if" not in install
    assert "continue-on-error" not in install
    assert commands
    for step in commands:
        assert shlex.split(step["run"])[:3] == ["uv", "run", "--no-sync"]
        assert "\n" not in step["run"].strip()
        if job == "bandit" and step["name"] == "Display results":
            assert install["id"] == "install"
            assert step["if"] == "always() && steps.install.outcome == 'success'"
        else:
            assert "if" not in step
    if job == "bandit":
        assert [step["name"] for step in commands] == ["Run Bandit", "Display results"]


def _ruff_commands() -> dict[str, list[str]]:
    config = yaml.safe_load((_REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
    assert not config.keys() & {"files", "exclude"}
    hooks = [(repo, hook) for repo in config["repos"] for hook in repo["hooks"] if hook["id"].startswith("ruff")]
    assert [hook["id"] for _, hook in hooks] == ["ruff-check", "ruff-format"]
    runners = {}
    for repo, hook in hooks:
        assert repo["repo"] == "local"
        assert "rev" not in repo
        operation = hook["id"].removeprefix("ruff-")
        assert hook["language"] == "system"
        assert hook["types_or"] == ["python", "pyi", "jupyter"]
        assert hook["require_serial"] is True
        assert hook.get("args", []) == (["--fix"] if operation == "check" else [])
        assert not hook.keys() & {"types", "files", "exclude", "exclude_types", "stages"}
        assert hook.get("pass_filenames", True) is True
        assert not hook.get("always_run", False)
        runner = "uv run --offline --locked --extra dev .venv/bin/ruff"
        script = (
            "set -euo pipefail; "
            "source ./scripts/_uv_checkout.sh; "
            "if [[ ! -f .venv/bin/ruff || ! -x .venv/bin/ruff || -L .venv/bin/ruff ]]; then "
            'echo "Missing .venv/bin/ruff executable. Provision the locked dev extra." >&2; exit 1; fi; '
            "uv lock --check --offline; "
            f'exec {runner} {operation} --force-exclude "$@"'
        )
        assert shlex.split(hook["entry"]) == ["bash", "-c", script, "--"]
        runners[hook["id"]] = shlex.split(runner)

    workflow = yaml.safe_load((_REPO_ROOT / _WORKFLOW).read_text(encoding="utf-8"))
    steps = workflow["jobs"]["lint"]["steps"]
    for gate, operation in (("lint", ["check", "--output-format=github"]), ("format", ["format", "--check"])):
        _, name = _STEPS[gate]
        (command,) = (shlex.split(step["run"]) for step in steps if step.get("name") == name)
        assert command == ["uv", "run", "--no-sync", "ruff", *operation, "src/", "tests/"]
        runners[name] = command[:4]
    return runners


def test_ruff_commands_use_locked_dev_version(tmp_path: Path) -> None:
    runners = _ruff_commands()
    packages = tomllib.loads((_REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    (project,) = (p for p in packages if p["source"] == {"editable": "."})
    assert {"name": "ruff"} in project.get("optional-dependencies", {}).get("dev", [])
    (version,) = (p["version"] for p in packages if p["name"] == "ruff")
    uv = shutil.which("uv")
    assert uv, "Install uv to check the project Ruff commands"
    # An empty PATH prevents a global Ruff from satisfying a missing local executable.
    env = {
        "HOME": str(tmp_path),
        "PATH": str(tmp_path),
        "UV_OFFLINE": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "UV_NO_SYNC": "1",
    }

    def probe(arguments: list[str]) -> str:
        result = subprocess.run(  # noqa: S603 - fixed uv arguments or exact matches checked above, no shell
            [uv, *arguments],
            check=True,
            cwd=_REPO_ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            timeout=30,
        )
        return result.stdout.strip()

    workspace = Path(probe(["workspace", "dir", "--offline", "--no-python-downloads"]))
    assert workspace.is_absolute()
    assert workspace.samefile(_REPO_ROOT), f"Expected the checkout's own uv workspace, found {workspace}"
    # Check the lock and installed dependencies independently before probing without repairs.
    probe(["sync", "--check", "--locked", "--extra", "dev", "--no-install-project", "--inexact"])
    for label, command in runners.items():
        observed = probe([*command[1:], "--version"])
        report = f"{label} ({shlex.join(command)}): expected ruff {version}, observed {observed}"
        assert observed == f"ruff {version}", report
        logging.getLogger(__name__).info("%s matched", report)


@pytest.mark.parametrize(
    ("enrolled", "relative"),
    [(False, None), (True, None), (False, "."), (False, "../child")],
)
def test_uv_checkout_requires_its_own_workspace(tmp_path: Path, enrolled: bool, relative: str | None) -> None:
    root = tmp_path / "child"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "fixture"\nversion = "1.0"\n')
    if enrolled:
        (tmp_path / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["child"]\n')
    bash = shutil.which("bash")
    uv = shutil.which("uv")
    assert bash
    assert uv
    if relative is not None:
        stub = tmp_path / "uv"
        stub.write_text(f"#!/bin/bash\nset -euo pipefail\necho {shlex.quote(relative)}\n")
        stub.chmod(0o700)
        uv = str(stub)
    guard = _REPO_ROOT / "scripts/_uv_checkout.sh"
    result = subprocess.run(  # noqa: S603 - only the repository guard runs, fixture metadata is not executable
        [bash, "-c", 'set -euo pipefail; source "$1"', "--", str(guard)],
        cwd=root,
        env={"HOME": str(tmp_path), "PATH": str(Path(uv).parent)},
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    if enrolled or relative is not None:
        assert result.returncode == 1
        assert "outside a parent uv workspace" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
    for directory in (root, tmp_path):
        assert not (directory / "uv.lock").exists()
        assert not (directory / ".venv").exists()
