# RecipeArchive Command Reference

## Essential Commands

| Task | Command |
| --- | --- |
| Validate All | `./validate-monorepo.sh --all` |
| Validate Quick | `./validate-monorepo.sh --p1` |
| Validate Medium | `./validate-monorepo.sh --med` |
| Validate Mobile | `./validate-monorepo.sh --mobile` |
| Prepare Infrastructure (CDK) | `./scripts/aws/deploy-infrastructure.sh --prepare` |
| Deploy Reviewed AWS + Web Components | `./scripts/aws/all.sh --help` |
| Deploy Lambda Functions | `./scripts/aws/lambda.sh --all` |
| Build/Reconcile/Deploy Reviewed Web App | `./scripts/web/deploy.sh --help` |
| Build Extensions | `npm run build:extensions` |
| Package Extensions | `./scripts/extensions/package.sh` |
| Security Scan | `npm run security:scan` |

## Essential Tools

| Task | Command |
| --- | --- |
| Content Analysis | `cd tools/content-ops && ./content-ops` |
| Recipe ID Lookup | `cd tools/content-ops && ./content-ops -include-recipe-id "RECIPE TITLE"` |
| Recipe Tracing | `cd tools/recipe-tracer && ./recipe-tracer -recipe RECIPE_ID` |
| S3 Cleanup (Preview) | `cd tools/s3-cleanup && ./s3-cleanup` |
| S3 Cleanup (Execute) | `cd tools/s3-cleanup && ./s3-cleanup --dry-run=false` |
| Diagnostics Global Report | `cd tools/get-diagnostics && ./get-diagnostics` |
| Diagnostic Harvest | `cd tools/get-diagnostics && ./get-diagnostics -all -since 7d` |
| Extension Diagnostics | `cd tools/get-diagnostics && ./get-diagnostics -extensions -since 24h` |
| Lambda Diagnostics | `cd tools/get-diagnostics && ./get-diagnostics -lambdas -since 1h` |

## iOS Development Commands

| Task | Command |
| --- | --- |
| iOS Build (Dev + Run) | `./scripts/ios/build.sh --dev --run` |
| iOS Build (Production) | `./scripts/ios/build.sh --prod --device --release --version X.Y.Z` |
| iOS Build (Clean) | `./scripts/ios/build.sh --dev --clean --run` |
| iOS Build Help | `./scripts/ios/build.sh --help` |
| iOS Setup | `./scripts/ios/setup.sh` |
| iOS Simulator | `./scripts/ios/simulator.sh` |
| iOS Xcode | `./scripts/ios/xcode.sh` |
| iOS Run | `./scripts/ios/run.sh` |
| iOS Help | `./scripts/ios/help.sh` |
| iOS Clean | `./scripts/ios/clean.sh` |

## Android Development Commands

| Task | Command |
| --- | --- |
| Android Build (Dev + Run) | `./scripts/android/build.sh --dev --run` |
| Android Build (Production APK) | `./scripts/android/build.sh --prod --device --release --version X.Y.Z` |
| Android Build (Production AAB) | `./scripts/android/build.sh --prod --device --release --version X.Y.Z --appbundle` |
| Android Build (Clean) | `./scripts/android/build.sh --dev --clean --run` |
| Android Build Help | `./scripts/android/build.sh --help` |
| Android Setup | `./scripts/android/setup.sh` |
| Android Emulator | `./scripts/android/emulator.sh` |
| Android Run | `./scripts/android/run.sh` |
| Android Help | `./scripts/android/help.sh` |
| Android Clean | `./scripts/android/clean.sh` |

## AWS Infrastructure and Application Releases

Follow the [AWS release workflow](docs/deployment/release-workflow.md) to configure exact targets and reviewed manifests.

| Task | Command |
| --- | --- |
| Prepare CDK assembly without AWS credentials | `./scripts/aws/deploy-infrastructure.sh --prepare` |
| Preview exact prepared assembly | `./scripts/aws/deploy-infrastructure.sh --diff` |
| Prepare named change set | `./scripts/aws/deploy-infrastructure.sh --plan NAME` |
| Apply reviewed change set | `./scripts/aws/deploy-infrastructure.sh --apply ARN` |
| Verify installed infrastructure | `./scripts/aws/deploy-infrastructure.sh --verify` |
| Build, plan and promote Lambda code | `./scripts/aws/build-packages.sh --help` and `./scripts/aws/lambda.sh --help` |
| Build, check, deploy and roll back web | `./scripts/web/deploy.sh --help` |
| Aggregate reviewed application releases | `./scripts/aws/all.sh --help` |
| Local deployment regressions | `npm run test:deployment` |
| Read deployed API route receipt | `./scripts/manage-api-routes.sh show` |
| Verify the reviewed route receipt | `./scripts/manage-api-routes.sh validate` |

## Monitoring & CloudWatch

| Task | Command |
| --- | --- |
| Deploy Monitoring & Alarms | `./scripts/aws/deploy-infrastructure.sh` (includes monitoring) |
| View CloudWatch Dashboard | Navigate to CloudWatch console → Dashboards → RecipeArchive-Production |
| Check Lambda Logs | `aws logs tail /aws/lambda/<function-name> --follow` |
| Test Alarm Triggers | See monitoring implementation plan for test procedures |

## Testing Commands

| Task | Command |
| --- | --- |
| Run All E2E Parser Tests | `npm run test:e2e` |
| Run Single Site Test | `npm run test:e2e -- -t "food52"` |
| Run Unit Tests | `npm run test:unit` |
| Run Integration Tests | `npm run test:integration` |
| Run Parser Tests | `npm run test:parsers` |
| Run Extension Tests | `npm run test:extensions` |
| Run Test Coverage | `npm run test:coverage` |

## Other Useful Scripts

| Task | Command |
| --- | --- |
| Analyze Flutter Errors | `./tools/analyze-flutter-errors.sh` |
| Recipe Report | `./tools/recipe-report.sh` |
| System Health Check | `./scripts/diagnose-health.sh` |
| Health Check (Web Only) | `./scripts/diagnose-health.sh --web` |
| Health Check (Backend Only) | `./scripts/diagnose-health.sh --backend` |
