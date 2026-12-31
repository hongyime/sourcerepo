#!/usr/bin/env bash
set -euo pipefail

# Compatibility entry point. The old all-repos force-sync is retired: this
# delegates to the strictly opt-in Wave 0 sync (owned-strict repos only,
# dry-run by default, never touches settings or secrets).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/repo-sync.py" "$@"
