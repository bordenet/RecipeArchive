#!/usr/bin/env bash
# Build and retain reviewed Lambda packages. This entry point never calls AWS.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 "$SCRIPT_DIR/lambda-release.py" build "$@"
