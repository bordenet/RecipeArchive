#!/usr/bin/env bash
# Prepare, review, apply and verify one exact RecipeArchive CloudFormation stack.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../lib/common.sh"
init_script
source "$SCRIPT_DIR/../lib/deployment.sh"

readonly INFRA_DIR="$SCRIPT_DIR/../../aws-backend/infrastructure"
readonly ASSEMBLY="$INFRA_DIR/cdk.out"
readonly STACK_ID="RecipeArchiveStack"
readonly TEMPLATE="$ASSEMBLY/$STACK_ID.template.json"
readonly CDK="$INFRA_DIR/node_modules/.bin/cdk"
readonly ASSET_COMPONENTS=(analytics-aggregator background-normalizer backup content-normalizer diagnostics-mobile-share diagnostics health image-upload invitation-manager-s3 recipes flutter-console-diagnostics diagnostic-processor registration-handler)

print_usage() {
    cat <<'USAGE'
Usage: deploy-infrastructure.sh [--prepare | --diff | --dry-run | --plan NAME | --apply ARN | --verify | --bootstrap]
  --prepare      Build pinned CDK application and synthesize verified Lambda ZIPs offline.
  --diff         Preview prepared assembly against the selected stack (default).
  --dry-run      Alias for --diff; no cloud writes.
  --plan NAME    Prepare a CloudFormation change set without executing it.
  --apply ARN    Apply the exact reviewed change-set ARN and verify the installed stack.
  --verify       Read back and verify the prepared assembly against the installed stack.
  --bootstrap    Bootstrap only the configured AWS account and Region.
Requires AWS_ACCOUNT_ID, AWS_REGION, DEPLOY_ROLE_ARN, DEPLOY_ENVIRONMENT, DEPLOY_STACK_NAME,
OPENAI_SECRET_ARN and ADMIN_EMAIL. Use DEPLOY_RESOURCE_ENVIRONMENT for a different
historical physical resource label. After --prepare set DEPLOY_ASSEMBLY_SHA256 to
its printed digest before diff, plan, apply or verification. Review live bucket
configuration and backups before applying a change to existing data resources.
USAGE
}

mode="${1:---diff}"
case "$mode" in
    --help|-h) print_usage; exit 0 ;;
    --plan|--apply) [[ "$#" == 2 ]] || die "$mode requires one argument" ;;
    --prepare|--diff|--dry-run|--verify|--bootstrap) [[ "$#" -le 1 ]] || die "Unexpected arguments" ;;
    *) print_usage; die "Unknown option: $mode" ;;
esac

deploy_load_config
deploy_require_target
: "${DEPLOY_STACK_NAME:?Set the exact CloudFormation stack name}"
: "${OPENAI_SECRET_ARN:?Set the complete OpenAI provider secret ARN}"
: "${ADMIN_EMAIL:?Set the actual administrator email}"
[[ "$DEPLOY_STACK_NAME" =~ ^[A-Za-z][A-Za-z0-9-]{0,127}$ ]] || die "Invalid stack name"
[[ "$OPENAI_SECRET_ARN" == "arn:aws:secretsmanager:${AWS_REGION}:${AWS_ACCOUNT_ID}:secret:"* && "$OPENAI_SECRET_ARN" =~ -[A-Za-z0-9]{6}$ && "$OPENAI_SECRET_ARN" != *\** ]] || die "Secret reference does not match configured account and Region"
case "$DEPLOY_ENVIRONMENT:${DEPLOY_RESOURCE_ENVIRONMENT:-}" in
    prod:|prod:production|prod:prod|dev:|dev:dev|dev:development) ;;
    *) die "Physical resource label conflicts with the deployment environment" ;;
esac
export DEPLOY_STACK_NAME DEPLOY_RESOURCE_ENVIRONMENT OPENAI_SECRET_ARN ADMIN_EMAIL

assembly_digest() {
    python3 - "$ASSEMBLY" <<'PY'
import hashlib, pathlib, sys
root = pathlib.Path(sys.argv[1])
if not root.is_dir():
    raise SystemExit("Prepared CDK assembly not found")
digest = hashlib.sha256()
for file in sorted(root.rglob('*')):
    if file.is_symlink():
        raise SystemExit(f"Unexpected symlink in prepared assembly: {file}")
    if file.is_file():
        digest.update(file.relative_to(root).as_posix().encode())
        digest.update(b'\0')
        digest.update(hashlib.sha256(file.read_bytes()).digest())
print(digest.hexdigest())
PY
}

prepare_assembly() (
    # This mode intentionally performs no AWS identity calls. Build processes cannot
    # inherit operator tokens, profiles, npm settings or the operator's HOME.
    local component build_home digest
    build_home=$(mktemp -d)
    trap 'rm -rf "$build_home"' EXIT
    for component in "${ASSET_COMPONENTS[@]}"; do
        env -i PATH="$PATH" HOME="$build_home" AWS_EC2_METADATA_DISABLED=true \
            "$SCRIPT_DIR/build-packages.sh" --verify "$component" || die "Missing or invalid reviewed artifact: $component"
    done
    (
        cd "$INFRA_DIR"
        env -i PATH="$PATH" HOME="$build_home" timeout 600 npm ci --ignore-scripts --no-audit --no-fund
        env -i PATH="$PATH" HOME="$build_home" timeout 600 npm run build
        env -i PATH="$PATH" HOME="$build_home" AWS_EC2_METADATA_DISABLED=true \
            AWS_ACCOUNT_ID="$AWS_ACCOUNT_ID" AWS_REGION="$AWS_REGION" DEPLOY_ENVIRONMENT="$DEPLOY_ENVIRONMENT" \
            DEPLOY_RESOURCE_ENVIRONMENT="${DEPLOY_RESOURCE_ENVIRONMENT:-}" DEPLOY_STACK_NAME="$DEPLOY_STACK_NAME" \
            OPENAI_SECRET_ARN="$OPENAI_SECRET_ARN" ADMIN_EMAIL="$ADMIN_EMAIL" \
            timeout 600 "$CDK" synth "$STACK_ID" --no-lookups --output "$ASSEMBLY" --quiet
    ) || die "Offline assembly preparation failed"
    digest=$(assembly_digest) || die "Could not fingerprint prepared assembly"
    printf 'DEPLOY_ASSEMBLY_SHA256=%s\n' "$digest"
    log_success "Prepared the selected stack offline; review digest and assembly before planning"
)

verify_assembly() {
    [[ -f "$TEMPLATE" && -f "$ASSEMBLY/manifest.json" ]] || die "Run --prepare without cloud credentials first"
    [[ "$(assembly_digest)" == "${DEPLOY_ASSEMBLY_SHA256:?Set the reviewed assembly digest}" ]] || die "Prepared assembly digest mismatch"
    jq -e --arg id "$STACK_ID" --arg stack "$DEPLOY_STACK_NAME" --arg target "aws://${AWS_ACCOUNT_ID}/${AWS_REGION}" \
        '(.artifacts[$id].properties.stackName // $id) == $stack and .artifacts[$id].environment == $target' "$ASSEMBLY/manifest.json" >/dev/null || die "Prepared assembly target mismatch"
}

verify_deployment() {
    local stack resources template expected row logical physical memory concurrency config live_concurrency asset_key code_digest retention live_logs secret_reference
    stack=$(deploy_aws cloudformation describe-stacks --stack-name "$DEPLOY_STACK_NAME" --output json) || die "Cannot read deployed stack"
    jq -e --arg name "$DEPLOY_STACK_NAME" --arg prefix "arn:aws:cloudformation:${AWS_REGION}:${AWS_ACCOUNT_ID}:stack/${DEPLOY_STACK_NAME}/" \
        '.Stacks | length == 1 and .[0].StackName == $name and (.[0].StackId | startswith($prefix)) and (.[0].StackStatus | IN("CREATE_COMPLETE", "UPDATE_COMPLETE", "IMPORT_COMPLETE"))' <<<"$stack" >/dev/null || die "Stack outcome is unknown or unsuccessful"
    template=$(deploy_aws cloudformation get-template --stack-name "$DEPLOY_STACK_NAME" --template-stage Original --output json) || die "Cannot read installed template"
    expected=$(jq -cS . "$TEMPLATE")
    [[ "$(jq -cS '.TemplateBody | if type == "string" then fromjson else . end' <<<"$template")" == "$expected" ]] || die "Installed stack template differs from reviewed template"
    resources=$(deploy_aws cloudformation list-stack-resources --stack-name "$DEPLOY_STACK_NAME" --output json) || die "Cannot inspect stack resources"
    jq -e --argjson expected "$expected" '
        .StackResourceSummaries as $actual | all($expected.Resources | to_entries[];
          . as $resource | [$actual[] | select(.LogicalResourceId == $resource.key and .ResourceType == $resource.value.Type and (.PhysicalResourceId | type == "string" and length > 0) and (.ResourceStatus | IN("CREATE_COMPLETE", "UPDATE_COMPLETE", "IMPORT_COMPLETE")))] | length == 1)
    ' <<<"$resources" >/dev/null || die "Missing, ambiguous or unsuccessful stack resources"
    while IFS= read -r row; do
        logical=$(jq -r '.key' <<<"$row")
        memory=$(jq -r '.value.Properties.MemorySize // 128' <<<"$row")
        concurrency=$(jq -r '.value.Properties.ReservedConcurrentExecutions // empty' <<<"$row")
        physical=$(jq -er --arg logical "$logical" '.StackResourceSummaries[] | select(.LogicalResourceId == $logical) | .PhysicalResourceId' <<<"$resources")
        asset_key=$(jq -er '.value.Properties.Code.S3Key' <<<"$row") || die "Missing staged code reference for $logical"
        [[ "$asset_key" =~ ^[a-f0-9]{64}\.zip$ && -f "$ASSEMBLY/asset.$asset_key" ]] || die "Missing staged code bytes for $logical"
        code_digest=$(python3 - "$ASSEMBLY/asset.$asset_key" <<'PYCODE'
import base64, hashlib, pathlib, sys
print(base64.b64encode(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).digest()).decode())
PYCODE
        ) || die "Cannot hash staged code bytes for $logical"
        config=$(deploy_aws lambda get-function-configuration --function-name "$physical" --output json) || die "Cannot verify Lambda $logical"
        jq -e --argjson memory "$memory" --arg digest "$code_digest" --arg arn "arn:aws:lambda:${AWS_REGION}:${AWS_ACCOUNT_ID}:function:${physical}" \
            '.FunctionArn == $arn and .MemorySize == $memory and .CodeSha256 == $digest and .Architectures == ["x86_64"] and .State == "Active" and .LastUpdateStatus == "Successful"' <<<"$config" >/dev/null || die "Lambda configuration mismatch: $logical"
        secret_reference=$(jq -r '.value.Properties.Environment.Variables.OPENAI_SECRET_ARN // empty' <<<"$row")
        if [[ -n "$secret_reference" ]]; then
            jq -e --arg arn "$secret_reference" '.Environment.Variables | .OPENAI_SECRET_ARN == $arn and (has("OPENAI_API_KEY") | not)' <<<"$config" >/dev/null || die "Normalizer secret configuration mismatch: $logical"
        fi
        if [[ -n "$concurrency" ]]; then
            live_concurrency=$(deploy_aws lambda get-function-concurrency --function-name "$physical" --output json) || die "Cannot verify reserved concurrency for $logical"
            jq -e --argjson concurrency "$concurrency" '.ReservedConcurrentExecutions == $concurrency' <<<"$live_concurrency" >/dev/null || die "Lambda concurrency mismatch: $logical"
        fi
    done < <(jq -c '.Resources | to_entries[] | select(.value.Type == "AWS::Lambda::Function")' "$TEMPLATE")
    while IFS= read -r row; do
        logical=$(jq -r '.key' <<<"$row")
        retention=$(jq -er '.value.Properties.RetentionInDays' <<<"$row") || die "Missing log retention for $logical"
        physical=$(jq -er --arg logical "$logical" '.StackResourceSummaries[] | select(.LogicalResourceId == $logical) | .PhysicalResourceId' <<<"$resources")
        live_logs=$(deploy_aws logs describe-log-groups --log-group-name-prefix "$physical" --output json) || die "Cannot verify log retention for $logical"
        jq -e --arg physical "$physical" --argjson retention "$retention" '[.logGroups[] | select(.logGroupName == $physical)] | length == 1 and .[0].retentionInDays == $retention' <<<"$live_logs" >/dev/null || die "Log retention mismatch: $logical"
    done < <(jq -c '.Resources | to_entries[] | select(.value.Type == "AWS::Logs::LogGroup")' "$TEMPLATE")
    verify_storage_policy
    log_success "Deployment verification passed for all expected resources and mandatory configuration checks"
}

storage_bucket_name() {
    jq -er '.Resources | [.[] | select(.Type == "AWS::S3::Bucket" and (.Properties.BucketName|startswith("recipearchive-storage-"))) | .Properties.BucketName] | if length == 1 then .[0] else error("Expected exactly one storage bucket") end' "$TEMPLATE"
}

read_storage_policy() {
    local bucket="$1"
    versioning=$(deploy_aws s3api get-bucket-versioning --bucket "$bucket" --expected-bucket-owner "$AWS_ACCOUNT_ID" --output json) || die "Storage versioning read failed"
    lifecycle=$(deploy_aws s3api get-bucket-lifecycle-configuration --bucket "$bucket" --expected-bucket-owner "$AWS_ACCOUNT_ID" --output json) || die "Storage lifecycle read failed"
    jq -e 'type == "object"' <<<"$versioning" >/dev/null || die "Storage versioning readback was invalid"
    jq -e '.Rules | type == "array"' <<<"$lifecycle" >/dev/null || die "Storage lifecycle readback was invalid"
}

verify_storage_policy() {
    local bucket versioning lifecycle rule_keys
    bucket=$(storage_bucket_name) || die "Missing exact storage bucket in template"
    read_storage_policy "$bucket"
    rule_keys=$(jq -cS '[.Rules[].ID] | sort' <<<"$lifecycle")
    if [[ "$DEPLOY_ENVIRONMENT" == prod ]]; then
        jq -e '.Status == "Enabled"' <<<"$versioning" >/dev/null || die "Production storage versioning is not enabled"
        [[ "$rule_keys" == '["archive-old-files","archive-old-versions","delete-incomplete-uploads","transition-to-glacier"]' ]] || die "Unexpected production storage lifecycle controls"
        jq -e 'all(.Rules[]; .Status == "Enabled") and any(.Rules[]; .ID == "archive-old-files" and .Expiration.Days == 2555) and any(.Rules[]; .ID == "archive-old-versions" and .NoncurrentVersionExpiration.NoncurrentDays == 365 and ([.NoncurrentVersionTransitions[] | [.StorageClass,.NoncurrentDays]] | sort) == [["GLACIER",30]]) and any(.Rules[]; .ID == "delete-incomplete-uploads" and .AbortIncompleteMultipartUpload.DaysAfterInitiation == 1) and any(.Rules[]; .ID == "transition-to-glacier" and ([.Transitions[]|[.StorageClass,.Days]]|sort) == [["DEEP_ARCHIVE",365],["GLACIER",90]])' <<<"$lifecycle" >/dev/null || die "Production retention configuration differs from policy"
    else
        jq -e '.Status != "Enabled"' <<<"$versioning" >/dev/null || die "Development versioning differs from policy"
        [[ "$rule_keys" == '["delete-incomplete-uploads","delete-test-data"]' ]] || die "Unexpected development storage lifecycle controls"
        jq -e 'all(.Rules[]; .Status == "Enabled") and any(.Rules[]; .ID == "delete-test-data" and .Expiration.Days == 14) and any(.Rules[]; .ID == "delete-incomplete-uploads" and .AbortIncompleteMultipartUpload.DaysAfterInitiation == 1)' <<<"$lifecycle" >/dev/null || die "Development lifecycle differs from policy"
    fi
}

apply_change_set() {
    local arn="$1" plan template stack_id current bucket versioning lifecycle status
    [[ "$arn" =~ ^arn:aws:cloudformation:${AWS_REGION}:${AWS_ACCOUNT_ID}:changeSet/[A-Za-z0-9-]+/[a-f0-9-]+$ ]] || die "Change-set ARN does not match account and Region"
    plan=$(deploy_aws cloudformation describe-change-set --change-set-name "$arn" --stack-name "$DEPLOY_STACK_NAME" --output json) || die "Cannot read change set"
    jq -e --arg arn "$arn" --arg name "$DEPLOY_STACK_NAME" --arg prefix "arn:aws:cloudformation:${AWS_REGION}:${AWS_ACCOUNT_ID}:stack/${DEPLOY_STACK_NAME}/" '
        .ChangeSetId == $arn and .StackName == $name and (.StackId | startswith($prefix)) and .Status == "CREATE_COMPLETE" and .ExecutionStatus == "AVAILABLE" and
        (.Changes | length > 0) and all(.Changes[]; .Type == "Resource" and (.ResourceChange.Action | IN("Add", "Modify")) and (.ResourceChange.Replacement // "False" | . == "False"))
        and all(.Changes[]; .ResourceChange.ResourceType != "AWS::CloudFormation::Stack")
    ' <<<"$plan" >/dev/null || die "Change set is stale, ambiguous or contains deletion/replacement; stop for independent review"
    template=$(deploy_aws cloudformation get-template --stack-name "$DEPLOY_STACK_NAME" --change-set-name "$arn" --template-stage Original --output json) || die "Cannot read reviewed change set template"
    [[ "$(jq -cS '.TemplateBody | if type == "string" then fromjson else . end' <<<"$template")" == "$(jq -cS . "$TEMPLATE")" ]] || die "Change set does not match prepared assembly"
    stack_id=$(jq -er '.StackId' <<<"$plan")
    current=$(deploy_aws cloudformation describe-stacks --stack-name "$stack_id" --output json) || die "Cannot inventory existing stack"
    status=$(jq -er '.Stacks | if length == 1 then .[0].StackStatus else error("ambiguous") end' <<<"$current")
    if [[ "$status" != REVIEW_IN_PROGRESS ]]; then
        [[ "$status" == CREATE_COMPLETE || "$status" == UPDATE_COMPLETE || "$status" == UPDATE_ROLLBACK_COMPLETE || "$status" == IMPORT_COMPLETE ]] || die "Existing stack is not in a stable state"
        bucket=$(storage_bucket_name) || die "Missing exact storage bucket in prepared template"
        read_storage_policy "$bucket"
        log_info "Existing storage versioning: $(jq -r '.Status // "Unversioned"' <<<"$versioning")"
        log_info "Existing storage lifecycle rules: $(jq -r '.Rules | map(.ID) | join(", ")' <<<"$lifecycle")"
        log_info "Review backup evidence before execution"
        [[ "${DEPLOY_STORAGE_BACKUP_REVIEWED:-}" == "$arn" ]] || die "Set DEPLOY_STORAGE_BACKUP_REVIEWED to the exact change-set ARN after verifying backups and recovery"
    fi
    deploy_assert_identity
    AWS_MAX_ATTEMPTS=1 deploy_aws cloudformation execute-change-set --change-set-name "$arn" --stack-name "$DEPLOY_STACK_NAME" || die "Change-set execution failed or is uncertain; reconcile provider state before retry"
    if [[ "$status" == REVIEW_IN_PROGRESS ]]; then
        deploy_aws cloudformation wait stack-create-complete --stack-name "$DEPLOY_STACK_NAME" || die "Stack creation did not complete; inspect provider state"
    else
        deploy_aws cloudformation wait stack-update-complete --stack-name "$DEPLOY_STACK_NAME" || die "Stack update did not complete; inspect provider state"
    fi
    log_info "AWS reports stack completion; mandatory readback must still pass before accepting the deployment"
    verify_deployment
}

if [[ "$mode" == --prepare ]]; then
    prepare_assembly
    exit 0
fi

deploy_assert_identity
if [[ "$mode" != --apply && "$mode" != --verify ]]; then
    [[ -x "$CDK" ]] || die "Pinned CDK CLI is missing; run --prepare without operator credentials"
fi
if [[ "$mode" != --bootstrap ]]; then verify_assembly; fi
cd "$INFRA_DIR"
case "$mode" in
    --diff|--dry-run) timeout 600 "$CDK" diff "$STACK_ID" --app "$ASSEMBLY" --no-change-set ;;
    --plan)
        [[ "$2" =~ ^[A-Za-z][A-Za-z0-9-]{0,127}$ ]] || die "Invalid change-set name"
        timeout 600 "$CDK" deploy "$STACK_ID" --app "$ASSEMBLY" --method prepare-change-set --change-set-name "$2" --require-approval any-change
        plan=$(deploy_aws cloudformation describe-change-set --stack-name "$DEPLOY_STACK_NAME" --change-set-name "$2" --query '{ChangeSetId:ChangeSetId,Status:Status,ExecutionStatus:ExecutionStatus,Changes:Changes}' --output json) || die "Cannot read staged change set"
        jq . <<<"$plan"
        jq -e '.Status == "CREATE_COMPLETE" and .ExecutionStatus == "AVAILABLE" and (.Changes|length > 0)' <<<"$plan" >/dev/null || die "No executable change set was verified; inspect provider state"
        ;;
    --apply) apply_change_set "$2" ;;
    --verify) verify_deployment ;;
    --bootstrap) timeout 600 "$CDK" bootstrap "aws://${AWS_ACCOUNT_ID}/${AWS_REGION}" ;;
esac
