# Flutter Web App Deployment

The canonical RecipeArchive web release path is described in the [AWS release workflow](deployment/release-workflow.md#build-and-release-the-web-application).

Use `scripts/web/deploy.sh --help` to build with an explicit public client configuration, inspect the target, verify the reviewed artifact, and promote or roll back its exact digest. The quick and simple wrappers use the same interface. Builds occur in an isolated environment. Immutable asset staging and conditional pointer activation preserve prior releases; provider and served-content readback are required for success.

For failure recovery, inspect the active pointers before reissuing any write. Use the retained previous release and its reviewed manifest digest with the current ETags. Avoid rebuilding old source as a substitute for the original release. See the [incident response runbook](runbooks/production-incident-response.md).
