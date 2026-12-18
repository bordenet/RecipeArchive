# RecipeArchive AWS release workflow

Use separate build and promotion steps. Lambda and web releases operate on reviewed artifacts and exact targets. CloudFormation changes have a separate reviewed change-set path.

## Configure the target

Use an AWS CLI profile with short-lived assumed-role credentials. Store only nonsecret target details in a local `.env` or export them in the operator shell. The release commands validate the provider account and assumed role. They ignore AWS keys stored in `.env`.

```sh
export AWS_PROFILE=recipearchive-deploy
export AWS_ACCOUNT_ID=123456789012
export AWS_REGION=us-west-2
export DEPLOY_ROLE_ARN=arn:aws:iam::123456789012:role/RecipeArchiveDeploy
export DEPLOY_ENVIRONMENT=dev
```

Replace the example identifiers with reviewed resource identities. Select `prod` or `dev` explicitly. For infrastructure set `DEPLOY_STACK_NAME`, `ADMIN_EMAIL`, and the full `OPENAI_SECRET_ARN` for an already provisioned Secrets Manager secret. Normalizers read the secret at runtime. The provider secret value must be the raw API key.

For existing stacks, inspect actual bucket lifecycle, versioning, backups and recovery. `DEPLOY_RESOURCE_ENVIRONMENT` can preserve a historical physical label such as `production`. The `prod` policy is selected independently of the physical label. Investigate any data-resource removal or replacement before applying the plan.

## Build and release Lambda code

Build from a clean reviewed Git revision. The Lambda Makefile delegates build, clean and infrastructure preview to these guarded commands and retains rollback artifacts. Artifacts go to `aws-backend/functions/dist` with manifests and content-addressed copies. The builder compiles the whole Go package for the Lambda architecture in a credentialless subprocess. The `--all` selection builds and verifies all 13 tracked function modules. The restored console collector, diagnostic summary and invitation registration handlers were reconstructed from the tracked API and storage contracts and the inspected original deployment packages. The old packages contained only stripped Go executables. The old registration binary referenced DynamoDB invitation/profile stores, while the deployed stack had no such tables and the tracked invitation manager uses S3. The replacement shares the invitation manager's S3 schema, and the global diagnostic summary requires the configured verified administrator. Capture and retain the installed packages and qualify the new handlers in a nonproduction environment before promoting them. Prepare the reviewed CDK change first: the direct Lambda release guard refuses missing required storage, Cognito or administrator configuration and binds their digest to the review. A registration in `registering` status after an uncertain provider call requires reconciliation of the canonical invitation record and the Cognito account before proceeding. The record retains the attempted username and, when returned by Cognito, the created user sub. Never automatically release an uncertain claim or reset an existing user password.

```sh
./scripts/aws/build-packages.sh --list
./scripts/aws/build-packages.sh recipes
./scripts/aws/build-packages.sh --verify recipes
```

Create a reviewed local target map containing the selected exact function ARNs. Example for one component:

```json
{
  "schema": 1,
  "target": {
    "account": "123456789012",
    "region": "us-west-2",
    "role": "arn:aws:iam::123456789012:role/RecipeArchiveDeploy",
    "environment": "dev"
  },
  "functions": {
    "recipes": {"arn": "arn:aws:lambda:us-west-2:123456789012:function:reviewed-recipes-function"}
  }
}
```

Include `alias` only if the application already routes to the named Lambda alias and it is an approved promotion target. The direct path updates unpublished code, so it requires the retained prior reviewed ZIP. Capture the installed original package before the first direct update if necessary.

```sh
export LAMBDA_TARGETS_FILE=/private/path/lambda-targets.json
./scripts/aws/lambda.sh --capture-previous recipes
./scripts/aws/lambda.sh --plan recipes > /private/path/lambda-release.json
# Review the exact target, artifact, current revision, and recovery target.
export LAMBDA_RELEASE_MANIFEST=/private/path/lambda-release.json
./scripts/aws/lambda.sh --check recipes
./scripts/aws/lambda.sh recipes
```

For the initial normalizer secret migration, coordinate code and configuration through the reviewed CDK change set. Direct normalizer updates need the provider-managed secret reference and access already installed.

Use `--all` in the plan, check and release commands only when every supported component is selected. The target map must match the supported components. Release receipts are retained in `dist/receipts`. For rollback, set `LAMBDA_RELEASE_RECEIPT` to the matching approved receipt and run `./scripts/aws/lambda.sh --rollback recipes`. An alias or direct update uses the previous reviewed version or previous ZIP respectively. A failed or uncertain response requires installed-state reconciliation before retry.

## Prepare and apply infrastructure

The checked-in CDK app consumes verified Lambda ZIP artifacts. Some historical CDK resources have no corresponding tracked buildable function source in this repository. Preserve their existing resource identities and supply only reviewed compatible artifacts. Stop if any required artifact is missing. Do not construct substitute functions or drop data resources to complete synthesis.

```sh
./scripts/aws/deploy-infrastructure.sh --prepare
# Record the resulting assembly SHA-256 in DEPLOY_ASSEMBLY_SHA256.
./scripts/aws/deploy-infrastructure.sh --diff
./scripts/aws/deploy-infrastructure.sh --plan reviewed-change-name
# Review the actual change set, then supply its exact ARN to apply.
./scripts/aws/deploy-infrastructure.sh --apply 'arn:aws:cloudformation:us-west-2:123456789012:changeSet/reviewed-change-name/EXACT-ID'
./scripts/aws/deploy-infrastructure.sh --verify
```

`--prepare` installs the pinned CDK dependencies with lifecycle scripts disabled, then builds and synthesizes without AWS credentials. `--diff` is read-only against the configured stack. A plan stages a change set without executing it. Inspect the complete plan and existing storage configuration. Existing stack changes require `DEPLOY_STORAGE_BACKUP_REVIEWED` set to the exact change-set ARN after actually verifying backup and recovery evidence. Existing legacy route repair commands refuse mutation. Move API, authorization, CORS and admin endpoint changes into reviewed infrastructure definitions.

## Build and release the web application

Build from the selected committed revision using a separate public dotenv file with literal `KEY=value` lines. Include these target and client fields with their reviewed values:

- `AWS_ACCOUNT_ID`, `AWS_REGION`, `DEPLOY_ROLE_ARN`, `DEPLOY_ENVIRONMENT`
- `S3_WEB_APP_BUCKET`, `S3_RECIPE_STORAGE_BUCKET`, `CLOUDFRONT_DISTRIBUTION_ID`, `CLOUDFRONT_URL`
- `API_BASE_URL`, `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `WEB_APP_URL`

Never copy a private dotenv or credential file into the Flutter build. `CLOUDFRONT_URL` and `WEB_APP_URL` identify the same HTTPS origin. The build emits a release directory, content manifest and SHA-256. Browser extensions are packaged locally alongside the web assets.

Select the Flutter 3.50.0 / Dart 3.14.0 SDK declared in [`recipe_archive/toolchain.json`](../../recipe_archive/toolchain.json), using the [official Flutter SDK archive](https://docs.flutter.dev/install/archive). Put that SDK's `bin` directory first on the build PATH. On macOS, a shallow clone of the official `3.50.0` Git tag and `flutter --version` can stage the same Flutter and Dart versions without downloading the full mobile SDK archive. The release builder checks both versions from the archived source before installing dependencies. Standalone extension packaging does not require Flutter.

```sh
./scripts/web/deploy.sh --build --client-config /private/path/public-client.env --output /private/path/web-release
./scripts/web/deploy.sh --inspect
# Use reviewed ETags from inspection when either existing pointer is present.
./scripts/web/deploy.sh --check /private/path/web-release --sha256 REVIEWED_SHA256 \
    --previous-etag REVIEWED_ROOT_ETAG --previous-extensions-etag REVIEWED_EXTENSIONS_ETAG
./scripts/web/deploy.sh --deploy /private/path/web-release --sha256 REVIEWED_SHA256 \
    --previous-etag REVIEWED_ROOT_ETAG --previous-extensions-etag REVIEWED_EXTENSIONS_ETAG
```

Configure the same target fields in the operator shell or local deployment config before `--inspect`, `--check` and `--deploy`. The promoter stages immutable assets before switching entry-point pointers. It retains older assets, checks conditional pointer updates, waits for CloudFront invalidation, and verifies the served release. If one pointer changed before another failed, reconcile both from `--inspect` before retrying. Roll back using `--rollback` with the retained previous release directory, its reviewed SHA-256 and the current pointer ETags. Quick and simple deployment scripts delegate to this same interface.

For a legacy web root, first establish browser migration and rollback proof. The promoter holds while a legacy `flutter_service_worker.js` is present. Once that worker has been safely retired and existing clients independently checked, the direct web path can be used with `--legacy-reviewed`. Legacy pointer bytes are archived under `release-history`. The guarded `--restore-pointers` operation uses reviewed `--root-sha256`, `--extensions-sha256` and both current ETags. Confirm both historical objects and their referenced assets before restoration.

## Combined application release and acceptance

An aggregate release can combine already-reviewed web and Lambda artifacts. For backend changes, obtain and review the deployed API route receipt first:

```sh
export API_GATEWAY_ID=abc123
export API_STAGE=dev
./scripts/manage-api-routes.sh show > /private/path/api-routes.json
export API_ROUTE_MANIFEST=/private/path/api-routes.json
./scripts/manage-api-routes.sh validate
```

The receipt binds exact stage deployment ID and canonical exported route/integration and authorizer digests. Review the intended deployed API separately. A receipt from an unintended deployment cannot serve as acceptance. After promotion the aggregate release rechecks the receipt and exercises a private read-only path via `API_SMOKE_PATH` and a short-lived `API_SMOKE_TOKEN` set in the operator process. Anonymous access must return 401 or 403 and authenticated access must return 2xx. Use a real authorized test identity and a suitable GET route. Keep the token out of `.env`, build artifacts and logs.

Use `./scripts/aws/all.sh --backend-only` or `--function recipes`, and `--frontend-only` with the required web release arguments. Run `--dry-run` to verify the reviewed artifacts and targets without changing them. For a full application release, pass `--web-release`, `--web-sha256`, and the applicable `--web-previous-etag` and `--web-previous-extensions-etag` values. Infrastructure has its own command and review. A failed intermediate effect stops the remaining operations and reports that reconciliation is required.

## Local regression tests

```sh
bash tools/test-deployment-scripts.sh
npm --prefix aws-backend/infrastructure run build
npm --prefix aws-backend/infrastructure test
```

Install pinned CDK test dependencies separately using `npm ci --ignore-scripts` in `aws-backend/infrastructure`. The deployment regression suite exercises credentialless fake-provider failures and entry points. It does not qualify a live target or replace application tests. Use an authorized disposable deployment and recovery exercise before a real production promotion.
