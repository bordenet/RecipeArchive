#!/usr/bin/env bash
# Coordinate reviewed application releases. Infrastructure is a separate CDK plan.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../lib/common.sh"
init_script
source "$SCRIPT_DIR/../lib/deployment.sh"

usage() {
    cat <<'EOF'
Usage: all.sh [--frontend-only | --backend-only | --function COMPONENT] [--dry-run]
              [--web-release DIR --web-sha256 SHA256 [--web-previous-etag ETAG]
               [--web-previous-extensions-etag ETAG]]
Requires a reviewed Lambda release manifest for backend operations and a reviewed web release for frontend operations.
--dry-run checks the supplied artifacts and targets without uploading or changing traffic.
Infrastructure changes use deploy-infrastructure.sh with a separately reviewed change set.
EOF
}
backend=true
frontend=true
dry_run=false
scope=''
component='--all'
web_release=''
web_sha=''
web_etag=()
while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --help|-h) usage; exit 0 ;;
        --dry-run) dry_run=true; shift ;;
        --frontend-only|--backend-only|--function)
            [[ -z "$scope" ]] || die 'Select only one component scope'
            scope="$1"
            if [[ "$1" == --frontend-only ]]; then backend=false
            else
                frontend=false
                if [[ "$1" == --function ]]; then
                    [[ "$#" -ge 2 && "$2" =~ ^[a-z0-9][-a-z0-9]*$ ]] || die 'Specify a component name'
                    component="$2"; shift
                fi
            fi
            shift ;;
        --web-release|--web-sha256|--web-previous-etag|--web-previous-extensions-etag)
            [[ "$#" -ge 2 && -n "$2" ]] || die "Missing value for $1"
            case "$1" in
                --web-release) web_release="$2" ;;
                --web-sha256) web_sha="$2" ;;
                --web-previous-etag) web_etag+=(--previous-etag "$2") ;;
                --web-previous-extensions-etag) web_etag+=(--previous-extensions-etag "$2") ;;
            esac
            shift 2 ;;
        *) die "Unknown argument: $1" ;;
    esac
done
deploy_load_config
deploy_require_target
if $backend; then
    require_file "${LAMBDA_RELEASE_MANIFEST:-}" 'Supply reviewed LAMBDA_RELEASE_MANIFEST'
    require_file "${API_ROUTE_MANIFEST:-}" 'Supply reviewed API_ROUTE_MANIFEST'
    if ! $dry_run; then
        [[ "${API_SMOKE_PATH:-}" =~ ^/[a-zA-Z0-9/_-]+$ && -n "${API_SMOKE_TOKEN:-}" ]] || \
            die 'Provide API_SMOKE_PATH and a short-lived API_SMOKE_TOKEN for read-only acceptance'
        export API_SMOKE_PATH API_SMOKE_TOKEN
    fi
fi
if $frontend; then
    require_directory "$web_release" 'Supply --web-release DIR'
    [[ "$web_sha" =~ ^[0-9a-f]{64}$ ]] || die 'Supply --web-sha256 SHA256'
fi
deploy_assert_identity
if $backend; then
    "$SCRIPT_DIR/lambda.sh" --check "$component"
    "$SCRIPT_DIR/../manage-api-routes.sh" validate
fi
if $frontend; then
    "$SCRIPT_DIR/../web/deploy.sh" --check "$web_release" --sha256 "$web_sha" ${web_etag[@]+"${web_etag[@]}"}
fi
if $dry_run; then
    log_success 'Read-only release preflight passed'
    exit 0
fi
# Each child repeats preflight immediately before accepting its provider effects.
if $backend; then
    if ! "$SCRIPT_DIR/lambda.sh" "$component"; then
        die 'Backend release failed or is partially applied. Reconcile installed versions before retry.'
    fi
    if ! "$SCRIPT_DIR/../manage-api-routes.sh" validate; then
        die 'Backend code may be installed but API acceptance failed. Reconcile before continuing.'
    fi
    if ! python3 "$SCRIPT_DIR/../check-api-smoke.py"; then
        die 'Backend code may be installed but authenticated or anonymous acceptance failed.'
    fi
fi
if $frontend; then
    if ! "$SCRIPT_DIR/../web/deploy.sh" --deploy "$web_release" --sha256 "$web_sha" ${web_etag[@]+"${web_etag[@]}"}; then
        die 'Web release failed or has unresolved effects. Reconcile active release before retry.'
    fi
fi
log_success 'Requested application release completed with provider readback'
