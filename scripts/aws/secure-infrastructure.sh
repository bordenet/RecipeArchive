#!/usr/bin/env bash
# Use the single reviewed infrastructure release path.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$SCRIPT_DIR/deploy-infrastructure.sh" "$@"
