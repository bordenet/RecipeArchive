# AWS Development Environment Setup Guide

## AWS access and tooling

Use a separate AWS development target wherever practical. Configure the AWS CLI v2 with temporary credentials for a scoped operator role. Confirm the intended account, Region, assumed-role ARN, and exact infrastructure and application targets before a deployment. Keep credentials out of local build environments and version control.

Use the AWS account's approved budget alerts and review actual request limits, Lambda concurrency, storage lifecycle and log retention in the relevant infrastructure change set. Existing resource protection and backup recovery should be verified before changing a previously deployed stack.

## Provision and release

Follow the [AWS release workflow](../deployment/release-workflow.md) for the exact commands and required target fields. Bootstrap the selected AWS account and Region only if needed and authorized. Prepare the CDK assembly using reviewed Lambda packages and pinned dependencies, inspect and review the named change set, and apply its exact ARN. After a successful apply, read back the Cognito, API Gateway, S3 and CloudFront identifiers and supply the reviewed public configuration to the application build.

Store the runtime OpenAI key in Secrets Manager. Authorize the normalizer execution role to read the specific secret reference. Live Lambda code and configuration need a coordinated migration for an existing deployment.

Build browser extensions and the Flutter web application in a clean credentialless environment. Promote the reviewed artifact digest using the guarded web and Lambda commands. The operator does not need to create S3 buckets or repair routing as part of a routine application release.

## Verify

Run local deployment regression tests with `npm run test:deployment`. Verify the installed stack and intended API route receipt, the active served web release, and representative authenticated and denied application requests in your authorized development account. Preserve the tested artifact and recovery target for rollback.
