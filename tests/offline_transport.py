"""Run only the simulated transport and allowlist checks, requiring complete results."""

import logging
import os
import sys
from collections import defaultdict

import pytest

_LOG = logging.getLogger(__name__)
_TRANSPORT = "tests/integration/test_stdio_transport.py"
_ALLOWLIST = "tests/integration/test_device_allowlist.py"
_REQUIRED = {
    f"{_TRANSPORT}::test_stdio_handshake_no_apis_configured",
    f"{_TRANSPORT}::TestStdioModeFlip::test_readonly_mode_hides_write_tools",
    f"{_TRANSPORT}::TestStdioModeFlip::test_readwrite_mode_exposes_write_tools",
    f"{_TRANSPORT}::TestStdioToolCallCancellation::test_cancel_in_flight_tool_call_keeps_session_usable",
    f"{_TRANSPORT}::TestStdioConcurrentToolCalls::test_concurrent_calls_share_pool_without_corruption",
    f"{_TRANSPORT}::TestStdioToolListStability::test_tool_set_stable_across_session",
}


class _Results:
    def __init__(self) -> None:
        self.allowlist: set[str] = set()
        self.phases: defaultdict[str, list[str]] = defaultdict(list)

    def pytest_itemcollected(self, item: pytest.Item) -> None:
        if item.nodeid.startswith(f"{_ALLOWLIST}::"):
            self.allowlist.add(item.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        phase = report.when or "missing phase"
        if hasattr(report, "wasxfail"):
            phase = f"{phase} (xfail: {report.outcome})"
        elif not report.passed:
            phase = f"{phase} ({report.outcome})"
        self.phases[report.nodeid].append(phase)

    def complete(self) -> bool:
        expected = _REQUIRED | self.allowlist
        errors = [
            f"{name} incomplete or repeated: {self.phases[name]}"
            for name in sorted(expected)
            if self.phases[name] != ["setup", "call", "teardown"]
        ]
        if not self.allowlist:
            errors.append("No allowlist cases collected")
        errors.extend(f"Unexpected case: {name}" for name in sorted(self.phases.keys() - expected))
        for message in errors:
            _LOG.error("%s", message)
        return not errors


def _main() -> int:
    if sys.argv[1:] or os.environ.get("PYTEST_ADDOPTS"):
        _LOG.error("Run tests.offline_transport without arguments or PYTEST_ADDOPTS")
        return pytest.ExitCode.USAGE_ERROR
    results = _Results()
    status = pytest.main([_TRANSPORT, _ALLOWLIST, "-v"], plugins=[results])
    if status != pytest.ExitCode.OK:
        return status
    return pytest.ExitCode.OK if results.complete() else pytest.ExitCode.TESTS_FAILED


if __name__ == "__main__":
    raise SystemExit(_main())
