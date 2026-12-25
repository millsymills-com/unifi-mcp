"""Keep the required offline tests explicit, documented and merge blocking."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_COMMAND = "uv run --no-sync python -m tests.offline_transport"


def test_offline_job_requires_the_transport_observer():
    jobs = yaml.safe_load((_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    job = jobs["offline-transport"]
    step = next(step for step in job["steps"] if step.get("name") == "Run simulated transport and allowlist tests")
    assert step["run"] == _COMMAND
    for entry in (job, step):
        assert "if" not in entry
        assert "continue-on-error" not in entry
    gate = jobs["ci-pass"]
    assert "offline-transport" in gate["needs"]
    assert gate["if"] == "always()"
    assert '${{ needs.offline-transport.result }}" != "success"' in gate["steps"][0]["run"]


@pytest.mark.parametrize("surface", ["CLAUDE.md", "CONTRIBUTING.md"])
def test_offline_command_is_documented(surface):
    assert _COMMAND in (_ROOT / surface).read_text()


@pytest.fixture
def simulated_suite(tmp_path: Path) -> Path:
    tests = tmp_path / "tests"
    integration = tests / "integration"
    integration.mkdir(parents=True)
    (tests / "__init__.py").touch()
    (tests / "offline_transport.py").write_bytes((_ROOT / "tests/offline_transport.py").read_bytes())
    (integration / "test_live_decoy.py").write_text("raise AssertionError('Unexpected collection')")
    (integration / "test_device_allowlist.py").write_text("def test_allowlist(): pass")
    (integration / "test_stdio_transport.py").write_text(
        """import pytest

def test_stdio_handshake_no_apis_configured(): pass

class TestStdioModeFlip:
    def test_readonly_mode_hides_write_tools(self): pass
    def test_readwrite_mode_exposes_write_tools(self): pass

class TestStdioToolCallCancellation:
    def test_cancel_in_flight_tool_call_keeps_session_usable(self): pass

class TestStdioConcurrentToolCalls:
    def test_concurrent_calls_share_pool_without_corruption(self): pass

class TestStdioToolListStability:
    def test_tool_set_stable_across_session(self): pass
"""
    )
    return tmp_path


def _run_observer(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tests.offline_transport"],
        cwd=root,
        env={
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "HOME": str(root),
            "PATH": os.defpath,
        },
        check=False,
        timeout=15,
        capture_output=True,
        text=True,
    )


def test_offline_run_requires_every_transport_case(simulated_suite: Path):
    result = _run_observer(simulated_suite)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "7 passed" in result.stdout
    source = simulated_suite / "tests/integration/test_stdio_transport.py"
    source.write_text(source.read_text().replace("test_stdio_handshake_no_apis_configured", "test_unrelated"))
    result = _run_observer(simulated_suite)
    assert result.returncode == 1
    assert "7 passed" in result.stdout
    assert "test_stdio_handshake_no_apis_configured" in result.stderr


@pytest.mark.parametrize(
    ("replacement", "diagnostic"),
    [
        ("pytest.skip('synthetic')", "call (skipped)"),
        ("pytest.xfail('synthetic')", "call (xfail: skipped)"),
        ("pass", "call (xfail: passed)"),
    ],
)
def test_skip_and_expected_failure_cannot_replace_a_pass(simulated_suite: Path, replacement: str, diagnostic: str):
    source = simulated_suite / "tests/integration/test_stdio_transport.py"
    mark = "@pytest.mark.xfail\n" if replacement == "pass" else ""
    signature = "def test_stdio_handshake_no_apis_configured():"
    source.write_text(source.read_text().replace(f"{signature} pass", f"{mark}{signature} {replacement}"))
    result = _run_observer(simulated_suite)
    assert result.returncode == 1
    assert diagnostic in result.stderr


@pytest.mark.parametrize(
    ("mutation", "diagnostic"),
    [
        ("items.pop(0)", "test_stdio_handshake_no_apis_configured"),
        ("items.pop()", "test_allowlist"),
        ("items.append(items[0])", "incomplete or repeated"),
    ],
)
def test_deselection_or_duplicates_fail(simulated_suite: Path, mutation: str, diagnostic: str):
    (simulated_suite / "tests/conftest.py").write_text(f"def pytest_collection_modifyitems(items): {mutation}")
    result = _run_observer(simulated_suite)
    assert result.returncode == 1
    assert diagnostic in result.stderr


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        ("raise ImportError('synthetic collection failure')", pytest.ExitCode.INTERRUPTED),
        ("def test_failure(): assert False", pytest.ExitCode.TESTS_FAILED),
        ("def test_cancel(): raise KeyboardInterrupt", pytest.ExitCode.INTERRUPTED),
    ],
)
def test_runner_preserves_pytest_errors(simulated_suite: Path, failure: str, code: pytest.ExitCode):
    (simulated_suite / "tests/integration/test_stdio_transport.py").write_text(failure)
    result = _run_observer(simulated_suite)
    assert result.returncode == code, result.stdout + result.stderr
    assert "incomplete or repeated" not in result.stderr
