#!/usr/bin/env bash
# Multi-tenant releases use the same reviewed Lambda release path.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
    --help|-h)
        printf '%s\n' 'Usage: multi-tenant.sh --invitation-only' \
            'Promotes the previously reviewed invitation-manager-s3 artifact.' \
            'Promote registration-handler using lambda.sh. Route changes require reviewed infrastructure.'
        ;;
    --invitation-only)
        [[ $# == 1 ]] || { echo 'Unexpected arguments' >&2; exit 1; }
        exec "$SCRIPT_DIR/lambda.sh" invitation-manager-s3
        ;;
    *)
        echo 'Select reviewed Lambda artifacts individually or use the guarded infrastructure workflow. See --help.' >&2
        exit 1
        ;;
esac
