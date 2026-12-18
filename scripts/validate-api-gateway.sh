#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
    -h|--help) exec "$SCRIPT_DIR/manage-api-routes.sh" --help ;;
    '') exec "$SCRIPT_DIR/manage-api-routes.sh" validate ;;
    *) echo 'Configure exact API_GATEWAY_ID and API_STAGE. Route changes require a reviewed CDK plan.' >&2; exit 1 ;;
esac
