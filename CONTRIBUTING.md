# Contributing to unifi-mcp

Thanks for your interest in improving `unifi-mcp`. This document covers the development workflow, coding standards, and how to get a change merged.

## Development Setup

```bash
git clone https://github.com/millsymills-com/unifi-mcp.git
cd unifi-mcp
uv sync --extra dev
uv run pre-commit install
```

Copy `.env.example` to `.env` and fill in the API keys for whichever UniFi surfaces you want to test against. An unset key disables that surface; the server still starts, it just doesn't register those tools.

## Workflow

1. Fork the repo, or create a branch in the main repo if you have commit access.
2. Make your changes, keeping commits focused and well-described.
3. Run the local gates (below). CI runs the same gates on push.
4. Open a PR against `main` with a short summary of what changed and why.

## Local Quality Gates

All checks must pass locally before you push:

```bash
uv lock --check
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/
uv run ty check src/ tests/
uv run pytest tests/unit/ tests/property/ -v
uv run pytest tests/integration/test_stdio_transport.py tests/integration/test_device_allowlist.py -v
```

`uv lock --check` is the one most easily missed: a dependency bump that edits
`pyproject.toml` without regenerating `uv.lock` passes every other gate here and
fails CI.

For security-sensitive changes also run:

```bash
uv run bandit -r src/unifi_mcp/ -c pyproject.toml
```

### Changed-line coverage advisory

From the repository root, pass an existing coverage.py XML report and the run
record captured by its producer. Set `base_ref` to the comparison base and
`tested_ref` to the exact commit or tree used by the test run.

```bash
python3 scripts/changed_coverage.py \
  --base "$base_ref" --tested-tree "$tested_ref" \
  --coverage coverage.xml --run-record coverage-run.json
```

The run record is JSON with `base_tree` and `tested_tree` (full Git tree IDs
from `git rev-parse <ref>^{tree}`), `test_exit_code` (an integer), and
`coverage_sha256` (the hex SHA-256 of the XML from that run). Use the tested
checkout and the actual comparison base when capturing the record. The reader
can check those IDs and the checksum because coverage.py XML carries no Git
provenance. It relies on the producer to record the run accurately.

The JSON summary reports changed lines under `src/unifi_mcp/` with zero hits,
executed branch lines with missed outcomes, and lines without a coverage
entry. If `branch_outcomes_reported` is zero, the XML supplies no branch
outcomes to assess. Coverage.py measures branches as transitions between
lines. The XML cannot show which Boolean operands were independently
exercised. A multiline edit can also change the behavior of a statement
whose reported line did not change. Lines without an XML entry are unassessed. An unavailable summary
includes the reason, and both summary statuses exit successfully so they can
be used for advisory reporting.

## Coding Standards

Follow these conventions when changing Python code:

- Use Python 3.13 or newer, strict `ty` type checks, and `ruff` for linting and formatting.
- Keep lines within 120 characters.
- Use the `logging` module instead of print statements (enforced by ruff T20).
- Clients use `httpx.AsyncClient` with `tenacity`-based retry. API
  responses flow through as `dict[str, Any]`; there is no Pydantic validation
  layer between clients and tools.
- Errors propagate as typed `UniFiError` subclasses; the tool layer maps them to `ToolError` via `handle_client_error`.

## Tool Naming and Registration

- Tool names follow `unifi_{api}_{verb}_{entity}` (e.g., `unifi_network_list_devices`, `unifi_protect_get_snapshot`). The `unifi_` prefix is mandatory: PROTO-002 requires every tool name to carry the server namespace, and `tests/unit/test_audit_inventory.py` fails any tool without it.
- Write tools must be tagged `tags={"write"}` and annotated `readOnlyHint=False`.
- Write tools must also check `config.writes_enabled` inside the function body (defense-in-depth).
- Destructive tools (delete, block, adopt, etc.) should also carry `destructiveHint: True`.

## Testing

- Unit tests use `pytest` + `pytest-asyncio` + `respx` for HTTP mocking.
- Unit/property tests refuse unmocked DNS lookups and TCP connections. Mock HTTP
  with `respx` or `httpx.MockTransport`, and explicitly select/mock every enabled
  backend in lifespan tests. Local TLS-handshake fixtures register only their
  test-owned `127.0.0.1` port through `allow_loopback_tcp`; no other address or
  port is permitted. This guard does not apply to integration tests or authorize
  live hardware operations.
- Integration tests live under `tests/integration/` and require live UniFi hardware. Mark them with `@pytest.mark.integration`.
- When adding a tool, add at least one happy-path test and one error-path test. Cover mode gating for any write tool.

## Commits and PRs

- Write commit messages in the Conventional Commits style (`feat:`, `fix:`, `docs:`, `deps:`, `chore:`, etc.).
- Keep PRs small where possible. Large refactors are easier to review when split into sequenced commits.
- Reference the relevant plan, issue, or requirement ID in the PR body when it applies.

## Releases

The package is installed from source (`uv sync`, or `uvx --from git+…`), not published to a package index. Releases are marked by tagging `v*` on `main` with a matching [CHANGELOG.md](CHANGELOG.md) entry. Maintainers own the tag step; contributors should not tag releases directly.

There is no automated release pipeline. Maintainers cut a release manually:

1. Pick the new version per [SemVer](https://semver.org/) (`MAJOR.MINOR.PATCH`).
2. Bump the version in both `pyproject.toml` (`version = "X.Y.Z"`) and `src/unifi_mcp/__init__.py` (`__version__ = "X.Y.Z"`). The two must match.
3. Promote the `## [Unreleased]` section in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD` and open a fresh empty `## [Unreleased]` above it.
4. Land steps 1–3 on `main` via PR.
5. Verify the gates pass on `main`, then build the wheel:
   ```bash
   uv build   # produces dist/unifi_mcp-X.Y.Z-py3-none-any.whl
   ```
6. Tag the release commit and push the tag:
   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

PyPI publishing is not wired up; the `dist/` wheel is a local artifact.

## Reporting Security Issues

Please do not open public issues for security-sensitive bugs. Email the maintainers directly (see repository metadata) so we can assess and patch before public disclosure.
