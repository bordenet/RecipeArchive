#!/usr/bin/env bash
# Plan or promote reviewed Lambda packages. Builds belong in build-packages.sh.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
    --help|-h|--list|'') exec python3 "$SCRIPT_DIR/lambda-release.py" release "$@" ;;
esac
# Validate syntax before loading deployment configuration or making provider calls.
python3 "$SCRIPT_DIR/lambda-release.py" validate-args "$@"
source "$SCRIPT_DIR/../lib/common.sh"
init_script
source "$SCRIPT_DIR/../lib/deployment.sh"
deploy_load_config >&2
export AWS_ACCOUNT_ID AWS_REGION DEPLOY_ROLE_ARN DEPLOY_ENVIRONMENT
exec python3 "$SCRIPT_DIR/lambda-release.py" release "$@"
