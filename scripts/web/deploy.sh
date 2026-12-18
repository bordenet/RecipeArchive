#!/usr/bin/env bash
# Canonical entry point for local build, inspected promotion and rollback.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
    --help|-h|--build) ;;
    --inspect|--check|--deploy|--rollback|--restore-pointers)
        source "$SCRIPT_DIR/../lib/common.sh"
        source "$SCRIPT_DIR/../lib/deployment.sh"
        deploy_load_config
        deploy_require_target
        # The Python promoter validates the reviewed artifact before contacting AWS,
        # and revalidates the exact caller and provider target before mutation.
        ;;
esac
exec python3 "$SCRIPT_DIR/deploy-release.py" "$@"
