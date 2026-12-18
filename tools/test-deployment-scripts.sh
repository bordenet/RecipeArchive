#!/usr/bin/env bash
# Exercise actual deployment entry points and provider failure paths without AWS credentials.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PYTHONDONTWRITEBYTECODE=1
for script in scripts/aws/all.sh scripts/aws/deploy-infrastructure.sh scripts/aws/build-packages.sh scripts/aws/lambda.sh \
    scripts/web/deploy.sh scripts/web/deploy-quick.sh scripts/web/deploy-simple.sh scripts/manage-api-routes.sh; do
    bash -n "$script"
    "$script" --help >/dev/null
done
python3 -m unittest discover -s tests/deployment -p 'test_*.py' -v
