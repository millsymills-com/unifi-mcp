# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Production-grade Python MCP server for UniFi Site Manager, Network, and Protect APIs. Distributed as the `unifi-mcp` package (not yet on PyPI — install from source via `uv sync`). Uses FastMCP framework with declarative read/write mode separation and graceful per-API degradation.

## Commands

```bash
# Install (development)
uv sync --extra dev

# Lockfile in sync with pyproject.toml (merge-blocking in CI)
uv lock --check

# Lint
uv run ruff check src/ tests/
uv run ruff format --check src/ tests/

# Type check
uv run ty check src/ tests/

# Test (unit + property — main CI test job)
uv run pytest tests/unit/ tests/property/ -v

# Offline transport + allowlist (separate CI job)
uv run pytest tests/integration/test_stdio_transport.py tests/integration/test_device_allowlist.py -v

# Single file / single test (pytest addopts include -x and --strict-markers; asyncio_mode=auto)
uv run pytest tests/unit/tools/test_confirm_gate.py -v
uv run pytest "tests/unit/test_server.py::TestCreateServer::test_explicit_config_controls_startup_and_runtime_policy" -v

# Test with coverage
uv run pytest tests/unit/ tests/property/ --cov=unifi_mcp --cov-report=term-missing -m "not integration"

# Integration tests (requires live UniFi hardware)
uv run pytest tests/integration/ -v -m integration

# Security scan
uv run bandit -r src/unifi_mcp/ -c pyproject.toml

# Pre-commit hooks
uv run pre-commit run --all-files

# Build package
uv build

# Run the server (after `uv sync`)
uv run unifi-mcp                       # readonly mode (default, safe)
UNIFI_MODE=readwrite uv run unifi-mcp  # exposes write tools
```

## Live Integration Tests — Hardware Safety

**NEVER** run `uv run pytest tests/integration/` as a single invocation when `LIVE_TEST_WRITES=1` and `LIVE_TEST_DESTRUCTIVE=1` are set. Cumulative config-state churn across the full destructive sweep has bricked production hardware: on 2026-05-21 it corrupted a UCG Ultra on-disk and required a factory reset (#271). Partial-create pins (#257, #258, etc.) compound under sustained load and the controller cannot self-recover.

Required pattern: one TestClass per pytest invocation, with a controller health check between classes, and ~30s cooldown to let the controller settle.

```bash
uv run pytest tests/integration/test_all_tools_live.py::TestWriteRoundtrips -v -m integration
# verify controller responsive before continuing, e.g.:
curl -skf -o /dev/null -w '%{http_code}\n' "https://${UNIFI_NETWORK_HOST}/proxy/network/integration/v1/sites"
sleep 30
uv run pytest tests/integration/test_all_tools_live.py::TestDestructive -v -m integration
```

If the health check fails or any class hangs, stop the sweep and triage before continuing. See #271 for incident details.

Protect **write** tests target only devices the operator approves via `LIVE_TEST_DEVICE_MACS` (comma-separated MACs, any separator/case) and `pytest.skip` when the allowlist is empty or no live camera matches — never `cameras[0]`. Full allowlist + capture/restore + run-protocol rules: `docs/agents/live-test-safety.md`.

## Inventory and implementation pointers

Use the [README tool inventory](README.md#tool-inventory) for namespace and
Network-origin counts. The inventory is checked against live registration and
`src/unifi_mcp/_inventory.py` by `tests/unit/test_tool_inventory.py`.
Network Integration tools share `unifi_network_*` names with legacy Network
tools; their `{"network_integration"}` tag also drives graceful degradation.
When only the legacy backend fails, `_hide_unavailable_backend`
(`src/unifi_mcp/server.py`) hides its tools by name, not by tag, so the shared
names stay served.

- Registration is two-phase: `register_all_tools` (`src/unifi_mcp/tools/__init__.py`) registers by configured key and
  `UNIFI_TOOLS` profile, then hides `{"write"}` unless `UNIFI_MODE=readwrite`; `_configured_lifespan` (`server.py`) then
  hides the tag of any API whose `validate_connection()` fails (#87).
- Every tool stacks `@mcp.tool(...)` over `@tool_handler()` (`src/unifi_mcp/tools/_common.py`), which funnels errors to
  `ToolError` and, with `write=True`, re-checks `writes_enabled` at call time.
- `destructiveHint: True` iff the tool takes a `confirm` bool that must be `True` (ADR-0001), enforced by
  `tests/unit/tools/test_confirm_gate.py`.

## Conventions

- **Python >=3.13**, strict `ty` type checks, ruff for lint+format
- **Line length**: 120 characters
- **Tool naming**: `unifi_{api}_{verb}_{entity}` (e.g., `unifi_network_list_devices`, `unifi_protect_get_snapshot`). Every tool starts with `unifi_` per PROTO-002.
- **Write tools**: Tagged with `{"write"}`, annotated with `readOnlyHint=False`. Disabled in readonly mode via `mcp.disable(tags={"write"})`
- **Defense-in-depth**: Write tools also check `config.writes_enabled` at runtime
- **Clients**: Use `httpx.AsyncClient` with `tenacity` retry (3 attempts, exponential backoff). API responses flow through as `dict[str, Any]` — there is no Pydantic validation layer between clients and tools.
- **Error mapping**: API errors -> typed exceptions -> `ToolError` with agent-readable messages
- **Tests**: Use `respx` for HTTP mocking, `pytest-asyncio` for async tests
- **No print statements**: Use `logging` module (enforced by ruff T20 rule)

## Gotchas

- **Protect host must be set on split deployments (#107)**: If Protect runs on a separate UCK/NVR from the gateway, `UNIFI_PROTECT_HOST` must be set explicitly. The default inherits `UNIFI_NETWORK_HOST`, `validate_connection` fails at startup, and every Protect tool deregisters with a single WARN line.
- **API keys are service-scoped (#131)**: A Network-scoped key returns 401 on `/proxy/protect/...`. `UNIFI_NETWORK_API` and `UNIFI_PROTECT_API` must be issued under their respective services in UniFi OS.
- **No Pydantic validation layer between clients and tools**: An earlier `src/unifi_mcp/models/` layer was abandoned; clients pass raw `dict[str, Any]` straight to tools. Don't reintroduce one without a clear motivating constraint.

## CI/CD

- **CI**: Runs on push to main and PRs. Five jobs feed the `CI Pass` gate: lint (`uv lock --check` + ruff), typecheck (ty), test (pytest over `tests/unit/` and `tests/property/`), offline-transport (simulated stdio and allowlist tests, selected by explicit file paths), and dependency audit (pip-audit), all on Python 3.13
- **Security** (`security.yml`): Bandit runs on pushes to main, PRs, and the Monday cron; dependency review is PR-only; this workflow's own pip-audit is cron/manual only. The pip-audit that blocks PRs is CI's `audit` job, not this one
- **Renovate** (`renovate.json`): Monday batches for Python deps and GitHub Actions, each release at least 7 days old. The weekly uv.lock refresh is not age-checked, so it waits for approval on the dependency dashboard
- **Release**: No automated release pipeline yet — `uv build` produces a wheel locally; PyPI publishing is not wired up

## Agent skills

### Issue tracker

GitHub issues at `millsymills-com/unifi-mcp` via `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default canonical roles (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`) plus `bug`/`enhancement` category labels. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` + `docs/adr/` at repo root. See `docs/agents/domain.md`.
