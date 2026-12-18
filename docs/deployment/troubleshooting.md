# Deployment Troubleshooting Guide

Use the [AWS release workflow](release-workflow.md) for the supported commands. A denied, missing or ambiguous provider response is an unresolved deployment state. Check what AWS actually installed before repeating a write.

| Symptom | Recovery |
| --- | --- |
| Target or identity mismatch | Confirm the selected AWS CLI profile, exact account, Region, role, resource ARN and reviewed release manifest. Correct the configuration before retrying. |
| Missing S3 bucket or distribution | Inspect the intended owner and target. Resolve provisioning through a reviewed infrastructure change. The web release refuses to create or replace resources automatically. |
| Build fails or artifact does not match | Reproduce from the approved clean source in a credentialless build. Review dependencies, configuration, digest and supported architecture. |
| Lambda update or waiter fails | Read the installed function digest, revision and update status. Resolve the prior response and use the retained reviewed release for recovery. |
| API Gateway or CORS check fails | Compare the deployed API export and review the infrastructure change. Avoid imperative route repair and unreviewed stage changes. |
| Web assets fail to upload | Check the staged immutable objects and exact release manifest. Inspect root and extension pointers before retrying or rolling back. |
| CloudFront continues serving another release | Check the invalidation outcome and served revision, including query-string variants and previously installed browser service workers. Hold migration while a legacy service worker could retain the old release. |
| Browser extension download fails | Verify the approved narrow public extension access and CORS, manifest URLs and ZIP digest. Keep private recipe storage protected. |
| Missing normalizer secret | Check exact provider-managed secret reference and execution-role authority through reviewed infrastructure. Exercise a real authorized invocation before promotion. |

Use `scripts/aws/deploy-infrastructure.sh --verify`, `scripts/manage-api-routes.sh validate` and `scripts/web/deploy.sh --inspect` for read-only provider acceptance. The [incident response runbook](../runbooks/production-incident-response.md) covers operational recovery.
