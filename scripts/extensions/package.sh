#!/usr/bin/env bash
# Package only local, generated extension files. Remote promotion is explicit.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/../web/deploy-release.py" --package-extensions "$@"
