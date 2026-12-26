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

## Architecture

Request path: `server.create_server` → `tools.register_all_tools` → per-API `register_*_tools(mcp)` → tool function → `get_server_context(ctx).clients[<api>]` → `clients/*.py` (`BaseUniFiClient` subclass) → UniFi controller.

- **Registration is two-phase.** `register_all_tools` (`src/unifi_mcp/tools/__init__.py`) registers tools at build time for APIs whose key is configured and that match `UNIFI_TOOLS` (`ToolProfile`: `all`/`network`/`network_integration`/`protect`/`site_manager`), then disables the `{"write"}` tag unless `UNIFI_MODE=readwrite`. At startup, `_configured_lifespan` (`src/unifi_mcp/server.py`) builds each client, calls `validate_connection()`, and disables the tag of any API that fails, so the served list reflects what is actually reachable (#87).
- **`ServerContext`** (`server.py`) is the lifespan context: `config` plus an `APIClients` TypedDict keyed `network`, `network_integration`, `protect`, `site_manager`. A key is absent when its API is disabled or failed validation.
- **Two Network surfaces, one namespace.** `clients/network.py` (legacy `/proxy/network/api/...`, tools in `tools/network/`, tag `network`) and `clients/network_integration.py` (official `/proxy/network/integration/v1/`, tools in `tools/network_integration/`, tag `network_integration`) both emit `unifi_network_*` tools. If legacy fails but NI is up, `_hide_unavailable_backend` hides legacy tools by name rather than by tag so the shared names stay usable.
- **Every tool is wrapped in `@tool_handler()`** (`tools/_common.py`), stacked under `@mcp.tool(...)`. It routes all exceptions through `handle_client_error` (`tools/_error_adapter.py`) to `ToolError`, and with `write=True` enforces the runtime `writes_enabled` check:
  ```python
  @mcp.tool(tags={"write", "network_integration"}, annotations={"readOnlyHint": False, "destructiveHint": False})
  @tool_handler(write=True)
  async def unifi_network_create_acl_rule(ctx: Context, *, ...) -> dict[str, Any]: ...
  ```
- **Write-tool safety rules** (`tools/_common.py`, `CONTEXT.md`):
  - `destructiveHint: True` if and only if the tool takes a `confirm` bool that must be `True`. `tests/unit/tools/test_confirm_gate.py` enforces this (ADR-0001, `docs/adr/0001-destructive-write-tool-conventions.md`).
  - Structured writes expose explicit named kwargs mapped through `build_named_arg_body`. That mapping is the write allowlist.
  - `reject_dangerous_keys` blocks auth, callback, and escalation fields.
  - `redact_secrets` (`_redaction.py`) scrubs responses.
- **Adding or removing a tool** requires updating the counts in `src/unifi_mcp/_inventory.py` and the README tool inventory. `tests/unit/test_tool_inventory.py` fails otherwise.
- Config is a pydantic-settings `UniFiConfig` (`config.py`) read from `UNIFI_*` env vars (see `.env.example`). It also enforces TLS posture: `verify_ssl` or `*_CERT_FINGERPRINT` pinning for non-private hosts.

## Gotchas

- **Protect host must be set on split deployments (#107)**: If Protect runs on a separate UCK/NVR from the gateway, `UNIFI_PROTECT_HOST` must be set explicitly. The default inherits `UNIFI_NETWORK_HOST`, `validate_connection` fails at startup, and every Protect tool deregisters with a single WARN line.
- **API keys are service-scoped (#131)**: A Network-scoped key returns 401 on `/proxy/protect/...`. `UNIFI_NETWORK_API` and `UNIFI_PROTECT_API` must be issued under their respective services in UniFi OS.
- **No Pydantic validation layer between clients and tools**: An earlier `src/unifi_mcp/models/` layer was abandoned; clients pass raw `dict[str, Any]` straight to tools. Don't reintroduce one without a clear motivating constraint.

## CI/CD

- **CI**: Runs on push to main and PRs. Five jobs feed the `CI Pass` gate: lint (`uv lock --check` + ruff), typecheck (ty), test (pytest over `tests/unit/` and `tests/property/`), offline-transport (simulated stdio and allowlist tests, selected by explicit file paths), and dependency audit (pip-audit), all on Python 3.13
- **Security** (`security.yml`): Bandit runs on pushes to main, PRs, and the Monday cron; dependency review is PR-only; this workflow's own pip-audit is cron/manual only. The pip-audit that blocks PRs is CI's `audit` job, not this one
- **Dependabot**: Weekly updates for Python deps and GitHub Actions
- **Release**: No automated release pipeline yet — `uv build` produces a wheel locally; PyPI publishing is not wired up

## Agent skills

### Issue tracker

GitHub issues at `millsymills-com/unifi-mcp` via `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default canonical roles (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`) plus `bug`/`enhancement` category labels. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` + `docs/adr/` at repo root. See `docs/agents/domain.md`.
