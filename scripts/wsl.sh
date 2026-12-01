#!/usr/bin/env bash
# Run from WSL. The Windows wrapper is scripts/wsl.ps1.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
project_root="$PWD"
export PATH="$HOME/.local/bin:$PATH"
project_id=$(printf '%s' "$project_root" | sha256sum)
project_id="${project_id:0:16}"
runtime_root="${XDG_CACHE_HOME:-$HOME/.cache}/trialoom/$project_id"
export UV_PROJECT_ENVIRONMENT="$runtime_root/venv"
export UV_CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/uv"
export UV_LINK_MODE=copy
export PYDANTIC_AI_NO_BANNER=1
python="$UV_PROJECT_ENVIRONMENT/bin/python"
action="${1:-serve}"
if (($#)); then shift; fi

if [[ "$action" == setup ]]; then
  command -v uv >/dev/null || { printf 'Install uv in WSL first.\n' >&2; exit 2; }
  exec uv sync --locked --python 3.12 --extra agent --extra dsh "$@"
fi
if [[ ! -x "$python" ]]; then
  printf 'Run bash scripts/wsl.sh setup first.\n' >&2
  exit 2
fi

require_value() {
  local name="$1" secret="${2:-false}"
  if [[ -z "${!name:-}" ]]; then
    if [[ ! -t 0 ]]; then
      printf 'Set %s in the WSL process environment.\n' "$name" >&2
      exit 2
    fi
    if [[ "$secret" == true ]]; then
      read -r -s -p "$name: " "$name"
      printf '\n' >&2
    else
      read -r -p "$name: " "$name"
    fi
  fi
  if [[ -z "${!name:-}" ]]; then
    printf '%s cannot be empty.\n' "$name" >&2
    exit 2
  fi
  export "$name"
}

case "$action" in
  serve)
    serve_options=()
    if [[ -z "${TRIALOOM_USER_TOKEN:-}" && -z "${TRIALOOM_ADMIN_USER:-}" ]]; then
      serve_options=(--local)
      for argument in "$@"; do
        case "$argument" in
          --users|--users=*|--admin|--admin=*|--host|--host=*|--local) serve_options=(); break ;;
        esac
      done
    fi
    exec "$python" -m trialoom serve --port 7324 --root runs/wsl/remote "${serve_options[@]}" "$@"
    ;;
  check|dsh)
    export TRIALOOM_URL="${TRIALOOM_URL:-http://127.0.0.1:7324}"
    has_config=false
    for argument in "$@"; do
      case "$argument" in --config|--config=*) has_config=true ;; esac
    done
    if [[ "$has_config" == false ]]; then
      require_value TRIALOOM_SUITE_ID
      require_value TRIALOOM_AGENT_TOKEN true
    fi
    if [[ "$action" == check ]]; then
      exec "$python" -m trialoom connect-check --mcp "$@"
    fi
    require_value TRIALOOM_MODEL_BASE_URL
    require_value TRIALOOM_MODEL
    require_value TRIALOOM_MODEL_API_KEY true
    # The DSH process only needs suite credentials, never the owner's login token.
    unset TRIALOOM_USER_TOKEN
    exec "$python" examples/dsh_agent.py --output runs/wsl/dsh "$@"
    ;;
  test) exec "$python" -m pytest "$@" ;;
  doctor)
    "$python" -c 'import sys, importlib.metadata as m; print("Python:", sys.version.split()[0]); print("Interpreter:", sys.executable); print("DSH:", m.version("deepseek-harness-sdk")); print("MCP:", m.version("mcp")); print("Model adapter:", m.version("pydantic-ai-slim"))'
    ;;
  cli) exec "$python" -m trialoom "$@" ;;
  *) printf 'Usage: bash scripts/wsl.sh {setup|serve|check|dsh|test|doctor|cli} [arguments]\n' >&2; exit 2 ;;
esac
