# Contributing to unifi-mcp

Thanks for your interest in improving `unifi-mcp`. This document covers the development workflow, coding standards, and how to get a change merged.

## Development Setup

```bash
git clone https://github.com/millsymills-com/unifi-mcp.git
cd unifi-mcp
uv sync --locked --extra dev
uv run --no-sync pre-commit install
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
uv sync --locked --extra dev
uv run --no-sync ruff check src/ tests/
uv run --no-sync ruff format --check src/ tests/
uv run --no-sync ty check src/ tests/
uv run --no-sync pytest tests/unit/ tests/property/ -v
uv run --no-sync python -m tests.offline_transport
```

Check the committed lock before installing dependencies. Each CI and security job
that installs development tools uses locked sync and runs tools only after setup
succeeds. If you change dependencies, run `uv lock` and review both files together.

The offline runner selects only `test_stdio_transport.py` and `test_device_allowlist.py`.
It requires this checkout's console script, all six simulated cases and every collected
allowlist case. Run it without arguments and with `PYTEST_ADDOPTS` unset.

For security-sensitive changes also run:

```bash
uv run --no-sync bandit -r src/unifi_mcp/ -c pyproject.toml
```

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
- Live integration tests under `tests/integration/` require UniFi hardware. Mark them with `@pytest.mark.integration`.
- When adding a tool, add at least one happy-path test and one error-path test. Cover mode gating for any write tool.

## Commits and PRs

- Write commit messages in the Conventional Commits style (`feat:`, `fix:`, `docs:`, `deps:`, `chore:`, etc.).
- Keep PRs small where possible. Large refactors are easier to review when split into sequenced commits.
- Reference the relevant plan, issue, or requirement ID in the PR body when it applies.

## Releases

The package is installed from source (`uv sync`, or `uvx --from git+…`), not published to a package index. Releases are marked by tagging `v*` on `main` with a matching [CHANGELOG.md](CHANGELOG.md) entry. Maintainers own the tag step; contributors should not tag releases directly.

There is no automated release pipeline. Maintainers cut a release manually:

1. Pick the new version per [SemVer](https://semver.org/) (`MAJOR.MINOR.PATCH`).
2. Set the same version in `pyproject.toml` (`version = "X.Y.Z"`) and
   `src/unifi_mcp/__init__.py` (`__version__ = "X.Y.Z"`). Refresh the lock from the
   release checkout and review the editable package version in `uv.lock`.

   ```bash
   set -euo pipefail
   unset UV_PROJECT UV_WORKING_DIR UV_NO_PROJECT
   if [[ -L .venv || -L .venv/bin ]]; then
     echo "Replace the symlink with a local .venv and bin directory." >&2
     exit 1
   fi
   if [[ -n ${UV_PROJECT_ENVIRONMENT+x} && ! $UV_PROJECT_ENVIRONMENT -ef .venv ]]; then
     echo "Unset UV_PROJECT_ENVIRONMENT or point it at this checkout's .venv." >&2
     exit 1
   fi
   uv lock
   ```

3. Promote the `## [Unreleased]` section in `CHANGELOG.md` to `## [X.Y.Z] - YYYY-MM-DD` and open a fresh empty `## [Unreleased]` above it.
4. Land steps 1–3 on `main` via PR.
5. Verify the gates pass on the release commit on `main`. From a clean checkout of that
   commit, build in a new directory and inspect the wheel itself. Stop before tagging
   if any command fails or the reported version differs from the intended tag.

   ```bash
   set -euo pipefail
   unset UV_PROJECT UV_WORKING_DIR UV_NO_PROJECT
   if [[ -L .venv || -L .venv/bin ]]; then
     echo "Replace the symlink with a local .venv and bin directory." >&2
     exit 1
   fi
   if [[ -n ${UV_PROJECT_ENVIRONMENT+x} && ! $UV_PROJECT_ENVIRONMENT -ef .venv ]]; then
     echo "Unset UV_PROJECT_ENVIRONMENT or point it at this checkout's .venv." >&2
     exit 1
   fi
   uv lock --check
   uv run --no-sync python -m pytest -q tests/unit/test_version.py
   mkdir -p dist
   output=$(mktemp -d dist/release.XXXXXXXX)
   uv build --wheel --out-dir "$output"
   uv run --no-sync python - "$output" <<'PY'
   import re
   import sys
   import tomllib
   from email import policy
   from email.parser import BytesParser
   from pathlib import Path
   from zipfile import ZipFile

   project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
   version = project["version"]
   if project["name"] != "unifi-mcp" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
       raise SystemExit("Expected unifi-mcp with an X.Y.Z release version")
   wheels = list(Path(sys.argv[1]).glob("*.whl"))
   if len(wheels) != 1 or wheels[0].is_symlink() or not wheels[0].is_file():
       raise SystemExit(f"Expected one newly built wheel, found {wheels}")
   with ZipFile(wheels[0]) as wheel:
       paths = [p for p in wheel.namelist() if p.endswith(".dist-info/METADATA")]
       if paths != [f"unifi_mcp-{version}.dist-info/METADATA"]:
           raise SystemExit(f"Unexpected distribution metadata paths: {paths}")
       metadata = BytesParser(policy=policy.default).parsebytes(wheel.read(paths[0]))
   names = metadata.get_all("Name", [])
   versions = metadata.get_all("Version", [])
   normalized = [re.sub(r"[-_.]+", "-", name).lower() for name in names]
   if metadata.defects or normalized != [project["name"]]:
       raise SystemExit(f"Invalid metadata or distribution name: {names}")
   if versions != [version]:
       raise SystemExit(f"Expected one Version matching {version}, found {versions}")
   print(f"Verified {wheels[0]} for {names[0]} {version}")
   PY
   ```

6. Tag the release commit and push the tag:
   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

PyPI publishing is not wired up; the `dist/` wheel is a local artifact.

## Reporting Security Issues

Please do not open public issues for security-sensitive bugs. Email the maintainers directly (see repository metadata) so we can assess and patch before public disclosure.
