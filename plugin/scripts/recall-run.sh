#!/usr/bin/env bash
# Resolve a Python interpreter that can import `recall`, then run an entry point.
#
# The plugin can be installed anywhere, so nothing here assumes a particular
# environment. Candidates are tried in order and the first one that can actually
# import the package wins -- checking the import rather than the interpreter's
# existence avoids exec'ing a Python that will fail a second later.
set -euo pipefail

mode="${1:-}"
shift || true

plugin_root="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
repo_root="$(cd "$plugin_root/.." && pwd)"

case "$mode" in
  mcp)  module="recall.mcp_server" ;;
  hook) module="recall.hooks" ;;
  cli)  module="recall.cli" ;;
  *)
    echo "usage: recall-run.sh {mcp|hook|cli} [args...]" >&2
    exit 64
    ;;
esac

can_import() {
  [ -x "$1" ] && "$1" -c 'import recall' >/dev/null 2>&1
}

# 1. Explicit override, for environments the search below cannot guess.
if [ -n "${RECALL_PYTHON:-}" ] && can_import "$RECALL_PYTHON"; then
  exec "$RECALL_PYTHON" -m "$module" "$@"
fi

# 2. A virtualenv alongside the plugin or its parent checkout.
for candidate in "$repo_root/.venv/bin/python" "$plugin_root/.venv/bin/python"; do
  if can_import "$candidate"; then
    exec "$candidate" -m "$module" "$@"
  fi
done

# 3. Whatever is on PATH.
if command -v python3 >/dev/null 2>&1 && python3 -c 'import recall' >/dev/null 2>&1; then
  exec python3 -m "$module" "$@"
fi

# 4. Let uv build the environment on demand.
if command -v uv >/dev/null 2>&1 && [ -f "$repo_root/pyproject.toml" ]; then
  exec uv run --quiet --project "$repo_root" python -m "$module" "$@"
fi

echo "recall: found no Python environment that can import 'recall'." >&2
echo "  install it:  uv pip install -e $repo_root" >&2
echo "  or set RECALL_PYTHON to an interpreter that already has it." >&2
exit 70
