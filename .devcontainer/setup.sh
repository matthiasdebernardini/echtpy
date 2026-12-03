#!/usr/bin/env bash
# Sets up a codespace: the pinned tools from mise.toml (uv, the Relate and DuckDB command
# lines), then echtpy itself into .venv, which devcontainer.json puts on PATH.
set -euo pipefail
curl -fsSL https://mise.run | sh
export PATH="$HOME/.local/bin:$PATH"
mise trust
mise install
mise exec -- uv sync
echo 'Ready. Try: echtpy demo'
