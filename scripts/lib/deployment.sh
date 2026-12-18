#!/usr/bin/env bash
# Shared target configuration and identity preflight for AWS release commands.
# Source after common.sh. A deployment profile obtains credentials separately.
export AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true

deploy_load_config() {
    local file="${DEPLOY_CONFIG_FILE:-$(get_repo_root)/.env}"
    local line key value
    if [[ -f "$file" ]]; then
        while IFS= read -r line || [[ -n "$line" ]]; do
            line="${line%$'\r'}"
            [[ "$line" =~ ^[[:space:]]*([A-Z][A-Z0-9_]*)=(.*)$ ]] || continue
            key="${BASH_REMATCH[1]}"
            value="${BASH_REMATCH[2]}"
            case "$key" in
                AWS_ACCOUNT_ID|AWS_REGION|DEPLOY_ROLE_ARN|DEPLOY_ENVIRONMENT|DEPLOY_STACK_NAME|DEPLOY_RESOURCE_ENVIRONMENT|DEPLOY_ASSEMBLY_SHA256|OPENAI_SECRET_ARN|ADMIN_EMAIL|LAMBDA_TARGETS_FILE|LAMBDA_RELEASE_MANIFEST|LAMBDA_RELEASE_RECEIPT|API_GATEWAY_ID|API_STAGE|API_ROUTE_MANIFEST|API_SMOKE_PATH|S3_WEB_APP_BUCKET|CLOUDFRONT_DISTRIBUTION_ID|CLOUDFRONT_URL|S3_RECIPE_STORAGE_BUCKET|EXTENSIONS_BUCKET|WEB_RELEASE_BUCKET|WEB_EXTENSIONS_BUCKET)
                    if [[ -z "${!key+x}" ]]; then
                        if [[ "$value" == \"*\" || "$value" == \'*\' ]]; then
                            value="${value:1:${#value}-2}"
                        fi
                        # Literal values only; no shell evaluation, interpolation or credential loading.
                        [[ "$value" != *'$('* && "$value" != *'`'* ]] || die "Invalid literal deployment configuration for $key"
                        export "$key=$value"
                    fi
                    ;;
            esac
        done < "$file"
    fi
}

deploy_require_target() {
    [[ "${AWS_ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]] || die "Set exact AWS_ACCOUNT_ID"
    [[ "${AWS_REGION:-}" =~ ^[a-z]{2}(-[a-z]+)+-[0-9]+$ ]] || die "Set exact AWS_REGION"
    [[ "${DEPLOY_ENVIRONMENT:-}" == prod || "${DEPLOY_ENVIRONMENT:-}" == dev ]] || die "DEPLOY_ENVIRONMENT must be prod or dev"
    local role="${DEPLOY_ROLE_ARN:-}"
    if [[ "$role" =~ ^arn:aws:iam::${AWS_ACCOUNT_ID}:role/[-a-zA-Z0-9_+=,.@/]+$ ]]; then
        [[ "${role##*/}" != '' ]] || die "Invalid DEPLOY_ROLE_ARN"
    elif [[ ! "$role" =~ ^arn:aws:sts::${AWS_ACCOUNT_ID}:assumed-role/[-a-zA-Z0-9_+=,.@]+/[-a-zA-Z0-9_+=,.@]+$ ]]; then
        die "DEPLOY_ROLE_ARN must identify an exact IAM or STS assumed role in AWS_ACCOUNT_ID"
    fi
    export AWS_ACCOUNT_ID AWS_REGION DEPLOY_ROLE_ARN DEPLOY_ENVIRONMENT
}

deploy_aws() {
    AWS_PAGER='' python3 -c '
import subprocess, sys
try:
    sys.exit(subprocess.run(sys.argv[1:], timeout=600).returncode)
except subprocess.TimeoutExpired:
    print("AWS command timed out; reconcile provider state before retry", file=sys.stderr)
    sys.exit(124)
' aws --region "$AWS_REGION" "$@"
}

deploy_assert_identity() {
    deploy_require_target
    require_command aws
    require_command jq
    local identity account arn expected_role
    identity="$(deploy_aws sts get-caller-identity --output json)" || die "AWS caller identity could not be verified"
    account="$(jq -er '.Account' <<< "$identity")" || die "AWS caller identity missing account"
    arn="$(jq -er '.Arn' <<< "$identity")" || die "AWS caller identity missing ARN"
    [[ "$account" == "$AWS_ACCOUNT_ID" ]] || die "AWS account differs from approved target"
    if [[ "$DEPLOY_ROLE_ARN" == arn:aws:iam::* ]]; then
        expected_role="${DEPLOY_ROLE_ARN##*/}"
        [[ "$arn" =~ ^arn:aws:sts::${AWS_ACCOUNT_ID}:assumed-role/[^/]+/[^/]+$ && "${arn%/*}" == "arn:aws:sts::${AWS_ACCOUNT_ID}:assumed-role/${expected_role}" ]] || die "AWS role differs from approved target"
    else
        [[ "$arn" == "$DEPLOY_ROLE_ARN" ]] || die "AWS session differs from approved target"
    fi
}

# Build in a clean process environment. A temporary HOME prevents fallback to local AWS profiles.
deploy_credentialless() (
    local build_home
    build_home="$(mktemp -d)"
    trap 'rm -rf -- "$build_home"' EXIT
    env -i PATH="$PATH" HOME="$build_home" AWS_EC2_METADATA_DISABLED=true "$@"
)
