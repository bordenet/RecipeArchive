# Getting Started with RecipeArchive

## Set up development

Clone the repository and install dependencies in a credentialless development environment. Create local configuration from `.env.example` for development. Keep AWS release credentials in an approved short-lived profile and runtime OpenAI credentials in AWS Secrets Manager.

```sh
git clone https://github.com/bordenet/RecipeArchive
cd RecipeArchive
npm ci
cp .env.example .env
npm run test:deployment
```

## Prepare AWS infrastructure and application releases

Follow the [AWS release workflow](../deployment/release-workflow.md) to configure account, Region, role, environment and resource identities. Build reviewed Lambda packages, prepare and inspect a CDK change set, and apply the exact approved change set. Review live data retention and backups before changes to existing infrastructure. Set public Cognito, API, and web identifiers from verified provider outputs.

Use the authorized Cognito administrator to create the initial user through the provider's approved account setup flow. Use a clean reviewed web build and promote its digest. Exercise the authenticated and denied read-only routes, installed revision and browser journey before accepting the deployment.

## Next Steps

### Browser Extensions
- [Install Chrome Extension](../../extensions/chrome/README.md)
- [Supported Recipe Sites](../../README.md#supported-sites)

### Mobile Development (Optional)
- [iOS Setup Guide](../../scripts/ios/README.md)
- [Android Setup Guide](../../scripts/android/README.md)
- Build native apps: `./scripts/ios/build.sh --help`

### Development Workflow
- [Command Reference](../../COMMANDS.md) - Quick lookup for all commands
- [CONTRIBUTING.md](../../CONTRIBUTING.md) - Contribution workflow and development conventions
- [API Documentation](../api/api-specification.md) - Backend API reference

## Common Issues

### AWS Deployment Fails
**Error:** `Unable to resolve AWS account/region`

**Solution:**
```bash
aws configure
# Enter your AWS access key, secret key, and region (us-west-2)
```

### Extension Not Working
**Error:** Extension shows "Authentication failed"

**Solution:**
```bash
# Reconfigure extensions with your AWS resources
./scripts/setup-new-adopter-environment.sh
```

### Web App Build Fails
**Error:** `Flutter not found`

**Solution:**
```bash
# Install all development dependencies
./scripts/setup-macos.sh
```

## Architecture Overview

```
┌─────────────────┐
│ Browser         │
│ Extension       │──┐
└─────────────────┘  │
                     │
┌─────────────────┐  │    ┌──────────────────┐
│ Flutter Web/    │  │    │ AWS Lambda       │
│ Mobile Apps     │──┼───→│ (Go Functions)   │
└─────────────────┘  │    └──────────────────┘
                     │             │
┌─────────────────┐  │             ↓
│ iOS/Android     │  │    ┌──────────────────┐
│ Native Share    │──┘    │ S3 Buckets       │
└─────────────────┘       │ - Recipes        │
                          │ - Images         │
                          │ - Temp Storage   │
                          └──────────────────┘
                                   │
                                   ↓
                          ┌──────────────────┐
                          │ OpenAI API       │
                          │ (Normalization)  │
                          └──────────────────┘
```

## Cost Estimates

**AWS Free Tier (First 12 Months):**
- Lambda: 1M requests/month free
- S3: 5GB storage free
- CloudFront: 50GB data transfer free
- Cognito: 50,000 MAU free

**Beyond Free Tier (Typical Personal Use):**
- ~$3-5/month for 100 recipes, 50 monthly captures
- OpenAI: ~$1-2/month (recipe normalization)

**Total: ~$4-7/month for active personal use**

## Security Notes

- `.env` file contains secrets - NEVER commit to git
- AWS credentials should use IAM user with least-privilege policy
- Cognito user pool is private (invitation-based by default)
- S3 buckets use server-side encryption (AES-256)
- CloudFront forces HTTPS for web app
- Browser extensions only send recipe URLs to your AWS account

## Getting Help

- **Command not found?** Check [COMMANDS.md](../../COMMANDS.md)
- **Build issues?** Run `./validate-monorepo.sh --all`
- **AWS problems?** See [AWS Setup Guide](./aws-setup.md)
- **Questions?** Open an issue on GitHub

---

**Next:** [Development Workflow →](../../CONTRIBUTING.md) | [Command Reference →](../../COMMANDS.md)
