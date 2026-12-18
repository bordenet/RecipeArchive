# AWS CDK infrastructure deployment

The supported operator entry point is `scripts/aws/deploy-infrastructure.sh` from the repository root. It prepares a credentialless cloud assembly, previews it against a single AWS target, creates a reviewable change set, applies that exact change set and verifies the outcome. A routine Lambda release has a separate entry point.

## Configuration

Set the following literal deployment settings in the operator environment or the selected deployment config file. Values here are illustrative.

```sh
export AWS_ACCOUNT_ID=123456789012
export AWS_REGION=us-west-2
export DEPLOY_ROLE_ARN=arn:aws:iam::123456789012:role/RecipeArchiveDeploy
export DEPLOY_ENVIRONMENT=prod
export DEPLOY_STACK_NAME=RecipeArchiveStack
export DEPLOY_RESOURCE_ENVIRONMENT=production
export OPENAI_SECRET_ARN=arn:aws:secretsmanager:us-west-2:123456789012:secret:recipearchive/openai-Abc123
export ADMIN_EMAIL=admin@example.com
```

Deployment policy accepts `prod` and `dev`. The default production physical resource label remains `production`, preserving the historical bucket and other resource names. An existing stack with a different historical valid label can explicitly select `prod`, `dev`, or `development` as appropriate. Verify the physical stack name and the actual AWS resources before choosing a label. A mismatched or unknown label is rejected. The template never embeds an OpenAI key. Provision the referenced Secrets Manager secret as a raw key string through the separately authorized secret management path. The normalizers use their dedicated runtime role to read it, with the default provider-managed encryption key. A customer-managed KMS key needs its own reviewed decrypt grant.

## Prepare a release without operator credentials

Use Node.js 20 or newer, npm, the Go toolchain and the standard local CLI dependencies. The checked-in lockfile pins the CDK library, compatible CLI and TypeScript compiler. Compile output goes in `build/`. The application entry point `app.ts` is tracked.

1. Build the needed Go packages with `./scripts/aws/build-packages.sh`. Review the manifest and ZIP for each component. The infrastructure stack references 13 packages. All 13 functions have tracked Go source, including reconstructed implementations of `flutter-console-diagnostics`, `registration-handler`, and `diagnostic-processor`. Build and verify all 13 packages before preparing the complete infrastructure. Capture the original deployed code and qualify the reconstructed handlers in a nonproduction environment before the first promotion. The entry point refuses missing or changed packages rather than silently deploying or removing those resources. Resolve any deliberate retirement through a separately reviewed infrastructure change.
2. Run `./scripts/aws/deploy-infrastructure.sh --prepare`. It checks each package, installs locked dependencies and synthesizes the exact target offline using an isolated HOME and sanitized environment. It prints an assembly SHA-256 digest.
3. Inspect the resulting template and manifests under `aws-backend/infrastructure/cdk.out/`. Record the digest from preparation and export `DEPLOY_ASSEMBLY_SHA256` with that exact value for the following operations. Preserve the reviewed directory as a release artifact. A changed file or target invalidates the digest verification.

## Preview and apply

Use temporary credentials for the approved deployment role and keep them separate from build dependencies. The entry point checks the actual account and role against the configured values before provider reads or writes.

```sh
./scripts/aws/deploy-infrastructure.sh --diff
./scripts/aws/deploy-infrastructure.sh --plan REVIEWED_CHANGE_SET_NAME
```

The first command previews the prepared cloud assembly without creating a change set. The second stages assets and creates a named CloudFormation change set without executing it. Review its exact ARN, full change list and template independently. The actual CloudFormation deployment role and bootstrap roles must be approved and scoped to the configured account. Bootstrapping can create privileged IAM and storage resources, and should run only for the separately approved target with `--bootstrap`.

For an existing stack, inspect the current data buckets' versioning, lifecycle, available backup and recoverability. In particular, older generated production configurations may have selected a development lifecycle policy. An authorized operator must independently review the data-policy transition. If recovery evidence is satisfactory, set `DEPLOY_STORAGE_BACKUP_REVIEWED` to the exact reviewed change-set ARN. The script will read the existing storage controls again before execution.

Apply the change set only after that review:

```sh
./scripts/aws/deploy-infrastructure.sh --apply EXACT_REVIEWED_CHANGE_SET_ARN
./scripts/aws/deploy-infrastructure.sh --verify
```

For the first migration from a raw OpenAI environment value, review the normalizer configuration and code as one coordinated change. CloudFormation can update function configuration and code separately, so qualify the migration in a disposable target and plan an appropriate maintenance or alias-based cutover before live use. The previous normalizer artifact may rely on the old environment contract and must be recovered with compatible configuration from its reviewed assembly.

The apply command verifies that the ARN, stack, status and template match the approved assembly, refuses resource removals, replacements or nested stack changes, and executes only the selected change set. An intentional destructive change requires separate review and an authorized controlled operation. On an uncertain execution response or failed waiter, inspect CloudFormation state before attempting another write.

The verification command requires the expected stack resources, installed template, Lambda configuration, architecture-specific staged code digest, reserved concurrency, log retention, and storage versioning and lifecycle to match the reviewed state. A denied, missing or conflicting result fails verification. Run the relevant application acceptance checks separately before considering the release accepted. Keep the prior known-good cloud assembly for recovery. No raw secrets or temporary credentials belong in release receipts or source control.

## Local regression tests

After installing pinned CDK dependencies in a credentialless environment, run `npm run build` and `npm test` from this infrastructure directory. The tests synthesize production and development templates and exercise the actual pinned CLI with synthetic artifacts. From the repository root, `python3 tests/deployment/test_infrastructure.py` exercises the deployment command with provider mocks and no live AWS calls.
