"""Credentialless regression tests for deployment entry points and API checks."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = '123456789012'
ROLE = f'arn:aws:iam::{ACCOUNT}:role/RecipeDeploy'
API = {'swagger': '2.0', 'paths': {'/recipes': {'get': {'security': [{'auth': []}], 'x-amazon-apigateway-integration': {'type': 'aws_proxy'}}}}}


def semantic_digest(value):
    result = subprocess.run(['jq', '-S', '-c', '.'], input=json.dumps(value), text=True,
                            check=True, capture_output=True)
    return hashlib.sha256(result.stdout.encode()).hexdigest()


class DeploymentEntrypoints(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.log = self.directory / 'calls'
        self.manifest = self.directory / 'routes.json'
        self.env = {
            'PATH': f'{self.directory}:/usr/bin:/bin:/opt/homebrew/bin',
            'HOME': str(self.directory), 'AWS_ACCOUNT_ID': ACCOUNT, 'AWS_REGION': 'us-west-2',
            'DEPLOY_ROLE_ARN': ROLE, 'DEPLOY_ENVIRONMENT': 'dev', 'API_GATEWAY_ID': 'abc123',
            'API_STAGE': 'dev', 'API_ROUTE_MANIFEST': str(self.manifest), 'MOCK_LOG': str(self.log),
            'MOCK_API': json.dumps(API), 'MOCK_ACCOUNT': ACCOUNT,
        }
        fake = self.directory / 'aws'
        fake.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['MOCK_LOG'], 'a') as f: f.write(json.dumps(args) + '\\n')
if 'get-caller-identity' in args:
    account = os.environ['MOCK_ACCOUNT']
    print(json.dumps({'Account': account, 'Arn': 'arn:aws:sts::'+account+':assumed-role/'+os.getenv('MOCK_ROLE','RecipeDeploy')+'/run'}))
elif 'get-rest-api' in args:
    print(json.dumps({'id':'abc123'}))
elif 'get-stage' in args:
    if os.getenv('MOCK_DENY'): sys.exit(253)
    print(json.dumps({'stageName':'dev', 'deploymentId':'release1'}))
elif 'get-export' in args:
    Path(args[-1]).write_text(os.environ['MOCK_API'])
    print('{}')
else:
    sys.exit(90)
''')
        fake.chmod(0o755)
        self.manifest.write_text(json.dumps({
            'account': ACCOUNT, 'region': 'us-west-2', 'environment': 'dev',
            'apiId': 'abc123', 'stage': 'dev', 'deploymentId': 'release1',
            'integrationsSha256': semantic_digest(API), 'authorizersSha256': semantic_digest(API),
        }))

    def run_script(self, path, *args, env=None):
        return subprocess.run(['bash', str(ROOT / path), *args], cwd=ROOT,
                              env=self.env if env is None else env, capture_output=True, text=True, timeout=15)

    def test_npm_deployment_entrypoint_uses_reviewed_workflow(self):
        env = {'PATH': self.env['PATH'], 'HOME': self.env['HOME']}
        result = subprocess.run(['npm', '--silent', 'run', 'deploy', '--', '--help'],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('--apply ARN', result.stdout)
        self.assertFalse(self.log.exists())

    def test_legacy_makefile_routes_build_clean_and_preview_through_canonical_scripts(self):
        fixture = self.directory / 'make-repo'
        functions = fixture / 'aws-backend/functions'
        functions.mkdir(parents=True)
        scripts = fixture / 'scripts/aws'
        scripts.mkdir(parents=True)
        shutil.copy(ROOT / 'aws-backend/functions/Makefile', functions / 'Makefile')
        log = fixture / 'commands'
        for name in ['build-packages.sh', 'deploy-infrastructure.sh']:
            child = scripts / name
            child.write_text('#!/bin/bash\n' + f'printf "%s:%s\\n" "{name}" "$*" >> "$MAKE_TEST_LOG"\n')
            child.chmod(0o755)
        archived = functions / 'dist/releases/retained.zip'
        archived.parent.mkdir(parents=True)
        archived.write_text('retained fixture')
        result = subprocess.run(['make', 'build', 'package', 'clean', 'deploy'], cwd=functions,
                                env={**self.env, 'MAKE_TEST_LOG': str(log)}, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.read_text().splitlines(), ['build-packages.sh:--all', 'build-packages.sh:--clean', 'deploy-infrastructure.sh:--diff'])
        self.assertTrue(archived.exists())

    def test_all_help_without_environment_does_not_touch_provider(self):
        result = self.run_script('scripts/aws/all.sh', '--help', env={'PATH': self.env['PATH'], 'HOME': self.env['HOME']})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())

    def test_unplanned_aggregate_deploy_refuses_before_aws(self):
        result = self.run_script('scripts/aws/all.sh', '--backend-only')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_exact_identity_mismatch_stops_before_api_reads(self):
        self.env['MOCK_ACCOUNT'] = '234567890123'
        result = self.run_script('scripts/manage-api-routes.sh', 'validate')
        self.assertNotEqual(result.returncode, 0)
        calls = self.log.read_text()
        self.assertIn('get-caller-identity', calls)
        self.assertNotIn('get-stage', calls)

    def test_wrong_role_stops_before_api_reads(self):
        self.env['MOCK_ROLE'] = 'WrongRole'
        result = self.run_script('scripts/manage-api-routes.sh', 'validate')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('get-stage', self.log.read_text())

    def test_api_validation_requires_exact_deployed_routes_and_auth(self):
        result = self.run_script('scripts/manage-api-routes.sh', 'validate')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn('get-export', calls)
        self.assertNotIn('put-integration', calls)
        self.env['MOCK_API'] = json.dumps({'swagger': '2.0', 'paths': {}})
        result = self.run_script('scripts/manage-api-routes.sh', 'validate')
        self.assertNotEqual(result.returncode, 0)

    def test_denied_api_read_is_failure(self):
        self.env['MOCK_DENY'] = '1'
        result = self.run_script('scripts/manage-api-routes.sh', 'validate')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('verified', result.stdout.lower())

    def test_legacy_mutators_refuse_before_aws(self):
        for script, args in [('scripts/manage-api-routes.sh', ['fix']),
                             ('scripts/validate-api-gateway.sh', ['--fix']),
                             ('scripts/aws/admin-endpoints.sh', [])]:
            with self.subTest(script=script):
                result = self.run_script(script, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.log.exists())

    def test_config_does_not_import_credentials_or_execute_a_value(self):
        conf = self.directory / 'deploy.env'
        conf.write_text('AWS_REGION=us-east-1\nAWS_ACCESS_KEY_ID=synthetic\n'
                        'DEPLOY_STACK_NAME="Stack with spaces"\n')
        env = {**self.env, 'DEPLOY_CONFIG_FILE': str(conf)}
        result = subprocess.run(['bash', '-c', 'source scripts/lib/common.sh; source scripts/lib/deployment.sh; '
                                  'deploy_load_config; printf "%s\n%s\n%s\n" "$AWS_REGION" "$DEPLOY_STACK_NAME" "${AWS_ACCESS_KEY_ID-unset}"'],
                                cwd=ROOT, env=env, capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), ['us-west-2', 'Stack with spaces', 'unset'])
        conf.write_text('DEPLOY_STACK_NAME=$(touch should-never-be-created)\n')
        result = subprocess.run(['bash', '-c', 'source scripts/lib/common.sh; source scripts/lib/deployment.sh; deploy_load_config'],
                                cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((ROOT / 'should-never-be-created').exists())

    def test_smoke_accepts_only_denied_and_authorized_read(self):
        spec = importlib.util.spec_from_file_location('smoke', ROOT / 'scripts/check-api-smoke.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for anonymous, authenticated, should_pass in [(401, 200, True), (403, 204, True),
                                                       (200, 200, False), (401, 403, False), (401, 302, False)]:
            with self.subTest(anonymous=anonymous, authenticated=authenticated):
                def fetch(url, token=None):
                    return anonymous if token is None else authenticated
                if should_pass:
                    module.verify('https://example.invalid/path', 'fixture', fetch)
                else:
                    with self.assertRaises(RuntimeError):
                        module.verify('https://example.invalid/path', 'fixture', fetch)

    def test_aggregate_preflights_both_components_and_holds_after_failure(self):
        repo = self.directory / 'repo'
        (repo / '.git').mkdir(parents=True)
        for folder in ['scripts/aws', 'scripts/web', 'scripts/lib']:
            (repo / folder).mkdir(parents=True)
        for name in ['scripts/aws/all.sh', 'scripts/lib/common.sh', 'scripts/lib/deployment.sh']:
            shutil.copy(ROOT / name, repo / name)
        child_log = self.directory / 'children'
        for name in ['scripts/aws/lambda.sh', 'scripts/web/deploy.sh', 'scripts/manage-api-routes.sh']:
            script = repo / name
            script.write_text('#!/bin/bash\n' +
                              f'printf "%s:%s\\n" "{name}" "$*" >> "$CHILD_LOG"\n' +
                              'if [[ "$1" == --all && "${FAIL_LAMBDA:-}" == 1 ]]; then exit 1; fi\n')
            script.chmod(0o755)
        (repo / 'scripts/check-api-smoke.py').write_text('print("mock smoke accepted")\n')
        release = self.directory / 'web'
        release.mkdir()
        env = {**self.env, 'CHILD_LOG': str(child_log), 'LAMBDA_RELEASE_MANIFEST': str(self.manifest),
               'API_SMOKE_PATH': '/recipes', 'API_SMOKE_TOKEN': 'fixture', 'FAIL_LAMBDA': '1'}
        args = ['bash', str(repo / 'scripts/aws/all.sh'), '--web-release', str(release), '--web-sha256', 'a' * 64]
        result = subprocess.run(args + ['--dry-run'], cwd=repo, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        observed = child_log.read_text().splitlines()
        self.assertEqual(len(observed), 3)
        self.assertEqual(observed[0], 'scripts/aws/lambda.sh:--check --all')
        self.assertIn('scripts/web/deploy.sh:--check', observed[-1])
        child_log.unlink()
        result = subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('scripts/web/deploy.sh:--deploy', child_log.read_text())
        self.assertIn('reconcile', result.stderr.lower())


if __name__ == '__main__':
    unittest.main()
