#!/usr/bin/env bash
# Read and verify a deployed stage. Infrastructure changes belong in reviewed CDK plans.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/lib/common.sh"
init_script
source "$SCRIPT_DIR/lib/deployment.sh"

case "${1:---help}" in
    -h|--help)
        echo 'Usage: manage-api-routes.sh show | validate'
        echo 'show prints a read-only snapshot receipt. validate compares with API_ROUTE_MANIFEST.'
        exit 0
        ;;
    show|validate) mode="$1" ;;
    *) die 'API route mutation was retired. Use a reviewed CDK infrastructure change.' ;;
esac
[[ "$#" -eq 1 ]] || die 'Expected exactly one operation'
deploy_load_config
deploy_require_target
[[ "${API_GATEWAY_ID:-}" =~ ^[a-z0-9]+$ ]] || die 'Set exact API_GATEWAY_ID'
[[ "${API_STAGE:-}" =~ ^[a-zA-Z0-9_-]+$ ]] || die 'Set exact API_STAGE'
if [[ "$mode" == validate ]]; then
    require_file "${API_ROUTE_MANIFEST:-}" 'Review and supply API_ROUTE_MANIFEST'
    jq -e --arg account "$AWS_ACCOUNT_ID" --arg region "$AWS_REGION" --arg environment "$DEPLOY_ENVIRONMENT" \
        --arg apiId "$API_GATEWAY_ID" --arg stage "$API_STAGE" '
        .account == $account and .region == $region and .environment == $environment and
        .apiId == $apiId and .stage == $stage and (.deploymentId | type == "string" and length > 0) and
        (.integrationsSha256 | type == "string" and test("^[0-9a-f]{64}$")) and
        (.authorizersSha256 | type == "string" and test("^[0-9a-f]{64}$"))' "$API_ROUTE_MANIFEST" >/dev/null \
        || die 'API route manifest is invalid or belongs to another target'
fi
deploy_assert_identity
api="$(deploy_aws apigateway get-rest-api --rest-api-id "$API_GATEWAY_ID" --output json)"
jq -e --arg id "$API_GATEWAY_ID" '.id == $id' <<< "$api" >/dev/null || die 'API response differs from approved target'
read_stage() {
    local stage
    stage="$(deploy_aws apigateway get-stage --rest-api-id "$API_GATEWAY_ID" --stage-name "$API_STAGE" --output json)" || return 1
    jq -er --arg stage "$API_STAGE" 'select(.stageName == $stage and ((.canarySettings.percentTraffic // 0) == 0)) | .deploymentId | select(type == "string" and length > 0)' <<< "$stage"
}
initial="$(read_stage)" || die 'Deployed stage missing, denied, or has canary traffic'
if [[ "$mode" == validate ]]; then
    jq -e --arg id "$initial" '.deploymentId == $id' "$API_ROUTE_MANIFEST" >/dev/null || die 'Stage deployment differs from the reviewed manifest'
fi
work_dir="$(mktemp -d)"
trap 'rm -rf -- "$work_dir"' EXIT
for extension in integrations authorizers; do
    deploy_aws apigateway get-export --rest-api-id "$API_GATEWAY_ID" --stage-name "$API_STAGE" \
        --export-type swagger --parameters "extensions=$extension" --accepts application/json "$work_dir/$extension.json" >/dev/null
    jq -e 'type == "object" and (.paths | type == "object" and length > 0)' "$work_dir/$extension.json" >/dev/null \
        || die 'Deployed API export missing paths'
    jq -S -c '.' "$work_dir/$extension.json" > "$work_dir/$extension.canonical"
done
final="$(read_stage)" || die 'Could not reconcile deployed stage after exports'
[[ "$initial" == "$final" ]] || die 'Stage changed while reading exports'
integrations="$(shasum -a 256 "$work_dir/integrations.canonical" | cut -d' ' -f1)"
authorizers="$(shasum -a 256 "$work_dir/authorizers.canonical" | cut -d' ' -f1)"
receipt="$(jq -n --arg account "$AWS_ACCOUNT_ID" --arg region "$AWS_REGION" \
    --arg environment "$DEPLOY_ENVIRONMENT" --arg apiId "$API_GATEWAY_ID" --arg stage "$API_STAGE" \
    --arg deploymentId "$initial" --arg integrationsSha256 "$integrations" --arg authorizersSha256 "$authorizers" \
    '$ARGS.named')"
if [[ "$mode" == validate ]]; then
    jq -e --argjson receipt "$receipt" '. == $receipt' "$API_ROUTE_MANIFEST" >/dev/null || die 'Deployed routes, integrations or authorization differ from reviewed manifest'
    log_success 'Deployed API routes, integrations and authorizers verified'
else
    printf '%s\n' "$receipt"
fi
