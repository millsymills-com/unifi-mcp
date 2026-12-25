set -euo pipefail

unset UV_PROJECT UV_WORKING_DIR UV_NO_PROJECT
if [[ -L .venv || -L .venv/bin ]]; then
  echo "Replace the symlink with a local .venv and bin directory." >&2
  return 1
fi
if [[ -n ${UV_PROJECT_ENVIRONMENT+x} && ! $UV_PROJECT_ENVIRONMENT -ef .venv ]]; then
  echo "Unset UV_PROJECT_ENVIRONMENT or point it at the local .venv." >&2
  return 1
fi
if ! uv_root=$(uv workspace dir --offline --no-python-downloads) ||
  [[ $uv_root != /* || ! $uv_root -ef . ]]; then
  echo "Run from the project root outside a parent uv workspace." >&2
  return 1
fi
