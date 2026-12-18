#!/usr/bin/env bash
# Multi-tenant releases use the same reviewed Lambda release path.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
    --help|-h)
        printf '%s\n' 'Usage: multi-tenant.sh --invitation-only' \
            'Promotes the previously reviewed invitation-manager-s3 artifact.' \
            'Registration-handler source is missing; full multi-tenant and route changes require reviewed infrastructure.'
        ;;
    --invitation-only)
        [[ $# == 1 ]] || { echo 'Unexpected arguments' >&2; exit 1; }
        exec "$SCRIPT_DIR/lambda.sh" invitation-manager-s3
        ;;
    *)
        echo 'Full multi-tenant deployment is unavailable because registration-handler source is missing. See --help.' >&2
        exit 1
        ;;
esac
