"""Offline regression tests for the real browser release entry points."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'scripts/web'


class WebDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.env = {'PATH': f'{self.bin}:{os.environ["PATH"]}', 'HOME': str(self.home),
                    'MOCK_STATE': str(self.home / 'state.json'),
                    'AWS_ACCOUNT_ID': '123456789012', 'AWS_REGION': 'us-west-2',
                    'DEPLOY_ROLE_ARN': 'arn:aws:iam::123456789012:role/Deployer',
                    'DEPLOY_ENVIRONMENT': 'prod', 'S3_WEB_APP_BUCKET': 'example-web',
                    'S3_RECIPE_STORAGE_BUCKET': 'example-storage',
                    'CLOUDFRONT_DISTRIBUTION_ID': 'EXAMPLE123',
                    'CLOUDFRONT_URL': 'https://example.cloudfront.net'}
        self.state = Path(self.env['MOCK_STATE'])
        self.state.write_text(json.dumps({'objects': {}, 'commands': []}))
        for name in ('aws', 'curl'):
            script = self.bin / name
            script.write_text('#!/usr/bin/env python3\n' + MOCK_PROVIDER)
            script.chmod(0o700)

    def invoke(self, *args, script='deploy.sh', extra=None):
        return subprocess.run([str(SCRIPTS / script), *args], cwd=ROOT,
                              env=self.env | (extra or {}), text=True,
                              capture_output=True, timeout=60)

    def read_state(self):
        return json.loads(self.state.read_text())

    def candidate(self):
        target = {key: self.env[key] for key in ('AWS_ACCOUNT_ID', 'AWS_REGION',
            'DEPLOY_ROLE_ARN', 'DEPLOY_ENVIRONMENT', 'S3_WEB_APP_BUCKET',
            'S3_RECIPE_STORAGE_BUCKET', 'CLOUDFRONT_DISTRIBUTION_ID', 'CLOUDFRONT_URL')}
        release_id = '0123456789abcdef0123456789abcdef'
        source = self.home / 'release'
        (source / 'web').mkdir(parents=True)
        (source / 'extensions').mkdir()
        (source / 'web/index.html').write_text(f'<base href="/releases/{release_id}/"><script src="flutter_bootstrap.js"></script>')
        (source / 'web/flutter_bootstrap.js').write_text('console.log("fixture")')
        (source / 'root-index.html').write_text(f'<html><script>location.replace("/releases/{release_id}/index.html"+location.search+location.hash)</script></html>')
        extension_versions = {}
        for platform, display in [('chrome', 'Chrome'), ('safari', 'Safari')]:
            name = f'RecipeArchive-{display}-v0.7.0.zip'
            artifact = source / 'extensions' / name
            artifact.write_bytes(platform.encode())
            extension_versions[platform] = {'version': '0.7.0', 'filename': name,
                'size': artifact.stat().st_size, 'sha256': hashlib.sha256(artifact.read_bytes()).hexdigest(),
                'downloadUrl': f'https://example-storage.s3.us-west-2.amazonaws.com/extensions/releases/{release_id}/{name}'}
        (source / 'extensions/versions.json').write_text(json.dumps({'lastUpdated': '2026-12-17T00:00:00Z', 'extensions': extension_versions}))
        entries = {path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in source.rglob('*') if path.is_file()}
        manifest = source / 'release.json'
        manifest.write_text(json.dumps({'schema': 1, 'release': release_id, 'sourceCommit': 'a'*40,
                                         'target': target, 'files': entries}))
        return source, hashlib.sha256(manifest.read_bytes()).hexdigest()

    def public_config(self):
        values = {key: self.env[key] for key in ('AWS_ACCOUNT_ID', 'AWS_REGION', 'DEPLOY_ROLE_ARN',
            'DEPLOY_ENVIRONMENT', 'S3_WEB_APP_BUCKET', 'S3_RECIPE_STORAGE_BUCKET',
            'CLOUDFRONT_DISTRIBUTION_ID', 'CLOUDFRONT_URL')}
        values.update({'API_BASE_URL': 'https://example.execute-api.us-west-2.amazonaws.com/prod',
                       'WEB_APP_URL': values['CLOUDFRONT_URL'], 'COGNITO_USER_POOL_ID': 'fixture_pool',
                       'COGNITO_APP_CLIENT_ID': 'fixture-client'})
        path = self.home / 'client.env'
        path.write_text(''.join(f'{key}={value}\n' for key, value in values.items()))
        return path

    def fake_build_tools(self):
        for name in ('npm', 'flutter'):
            script = self.bin / name
            script.write_text('#!/usr/bin/env python3\n' + MOCK_BUILD)
            script.chmod(0o700)

    def deploy(self, candidate, *args, extra=None, action='--deploy'):
        directory, digest = candidate
        return self.invoke(action, str(directory), '--sha256', digest, *args, extra=extra)

    def assert_failed(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('Release verified', result.stdout)

    def test_all_help_paths_do_not_load_config_or_contact_provider(self):
        for script in ('deploy.sh', 'deploy-simple.sh', 'deploy-quick.sh'):
            with self.subTest(script=script):
                result = self.invoke('--help', script=script)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('--build', result.stdout)
        self.assertEqual(self.read_state()['commands'], [])

    def test_missing_reviewed_digest_fails_before_provider(self):
        self.assert_failed(self.invoke('--deploy', str(self.home)))
        self.assertEqual(self.read_state()['commands'], [])

    def test_build_uses_only_public_client_configuration_in_clean_credentialless_source(self):
        config = self.public_config()
        self.fake_build_tools()
        output = self.home / 'artifact'
        result = self.invoke('--build', '--client-config', str(config), '--output', str(output),
                             extra={'AWS_ACCESS_KEY_ID': 'synthetic-secret', 'AWS_SECRET_ACCESS_KEY': 'synthetic-secret',
                                    'AWS_SESSION_TOKEN': 'synthetic-secret', 'TEST_USER_PASSWORD': 'synthetic-secret'})
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        manifest = json.loads((output / 'release.json').read_text())
        self.assertIn(f'/releases/{manifest["release"]}/', (output / 'web/index.html').read_text())
        self.assertNotIn('synthetic-secret', (output / 'web/assets/.env').read_text())
        self.assertNotIn('DEPLOY_ROLE_ARN', (output / 'web/assets/.env').read_text())
        for archive in (output / 'extensions').glob('*.zip'):
            with zipfile.ZipFile(archive) as contents:
                self.assertIn('manifest.json', contents.namelist())
                self.assertFalse(any('synthetic-secret' in contents.read(name).decode(errors='ignore')
                                     for name in contents.namelist()))
        self.assertEqual(self.read_state()['commands'], [])

    def test_build_rejects_private_dotenv_fields_before_build(self):
        config = self.public_config()
        with config.open('a') as handle:
            handle.write('AWS_SECRET_ACCESS_KEY=synthetic-secret\n')
        self.fake_build_tools()
        output = self.home / 'artifact'
        self.assert_failed(self.invoke('--build', '--client-config', str(config), '--output', str(output)))
        self.assertFalse(output.exists())

    def test_incompatible_flutter_sdk_fails_before_dependency_install(self):
        config = self.public_config()
        self.fake_build_tools()
        marker = self.home / 'npm-ran'
        npm = self.bin / 'npm'
        npm.write_text('#!/usr/bin/env python3\nimport pathlib\n' +
                       f'pathlib.Path({str(marker)!r}).touch()\n' + MOCK_BUILD)
        flutter = self.bin / 'flutter'
        flutter.write_text(flutter.read_text().replace('3.50.0', '3.35.2').replace('3.14.0', '3.9.2'))
        output = self.home / 'artifact'
        result = self.invoke('--build', '--client-config', str(config), '--output', str(output))
        self.assert_failed(result)
        self.assertIn('Flutter 3.50.0 / Dart 3.14.0', result.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse(output.exists())

    def test_changed_manifest_or_payload_fails_before_provider_mutation(self):
        candidate = self.candidate()
        (candidate[0] / 'web/flutter_bootstrap.js').write_text('modified')
        self.assert_failed(self.deploy(candidate))
        self.assertFalse(self.read_state()['objects'])

    def test_wrong_aws_identity_or_cloudfront_origin_never_writes(self):
        candidate = self.candidate()
        for extra in ({'MOCK_WRONG_IDENTITY': '1'}, {'MOCK_WRONG_ORIGIN': '1'}):
            with self.subTest(extra=extra):
                self.assert_failed(self.deploy(candidate, extra=extra))
                self.assertFalse(self.read_state()['objects'])

    def test_partial_asset_upload_does_not_activate_either_pointer(self):
        self.assert_failed(self.deploy(self.candidate(), extra={'MOCK_FAIL_UPLOAD': 'flutter_bootstrap.js'}))
        objects = self.read_state()['objects']
        self.assertNotIn('example-web/index.html', objects)
        self.assertNotIn('example-storage/extensions/versions.json', objects)

    def test_immutable_collision_and_denied_read_never_activate(self):
        candidate = self.candidate()
        state = self.read_state()
        key = 'example-web/releases/0123456789abcdef0123456789abcdef/flutter_bootstrap.js'
        state['objects'][key] = 'different release bytes'
        self.state.write_text(json.dumps(state))
        self.assert_failed(self.deploy(candidate))
        objects = self.read_state()['objects']
        self.assertEqual(objects[key], 'different release bytes')
        self.assertNotIn('example-web/index.html', objects)
        self.assert_failed(self.deploy(candidate, extra={'MOCK_DENY_HEAD': '1'}))
        self.assertNotIn('example-storage/extensions/versions.json', self.read_state()['objects'])

    def test_partial_pointer_activation_is_unresolved_then_reconciled(self):
        candidate = self.candidate()
        self.assert_failed(self.deploy(candidate, extra={'MOCK_FAIL_KEY': 'example-web/index.html'}))
        state = self.read_state()
        self.assertNotIn('example-web/index.html', state['objects'])
        self.assertIn('example-storage/extensions/versions.json', state['objects'])
        recovered = self.deploy(candidate)
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        new_commands = self.read_state()['commands'][len(state['commands']):]
        self.assertFalse(any('put-object' in args and 'extensions/versions.json' in args for args in new_commands))

    def test_success_stages_before_switch_and_no_deletion_retains_old_assets(self):
        candidate = self.candidate()
        state = self.read_state()
        state['objects']['example-web/main.dart.js'] = 'legacy'
        self.state.write_text(json.dumps(state))
        first = self.deploy(candidate)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        state = self.read_state()
        commands = state['commands']
        puts = [args[args.index('--key')+1] for args in commands if 'put-object' in args]
        self.assertLess(puts.index('extensions/releases/0123456789abcdef0123456789abcdef/RecipeArchive-Chrome-v0.7.0.zip'), puts.index('extensions/versions.json'))
        self.assertLess(puts.index('releases/0123456789abcdef0123456789abcdef/index.html'), puts.index('index.html'))
        self.assertIn('example-web/main.dart.js', state['objects'])
        self.assertFalse(any('--delete' in args or 'delete-object' in args for args in commands))
        self.assertTrue(any('create-invalidation' in args and '/*' in args for args in commands))
        second = self.deploy(candidate)
        self.assertEqual(second.returncode, 0, second.stdout+second.stderr)
        second_puts = [args for args in self.read_state()['commands'][len(commands):] if 'put-object' in args]
        self.assertEqual(second_puts, [])

    def test_invalidation_or_cloudfront_readback_failure_is_not_success(self):
        candidate = self.candidate()
        self.assert_failed(self.deploy(candidate, extra={'MOCK_FAIL_WAIT': '1'}))
        self.assert_failed(self.deploy(candidate, extra={'MOCK_WRONG_READBACK': '1'}))
        recovered = self.deploy(candidate)
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)

    def test_stale_pointer_etag_holds_new_release(self):
        candidate = self.candidate()
        state = self.read_state()
        state['objects']['example-web/index.html'] = 'old-index'
        self.state.write_text(json.dumps(state))
        self.assert_failed(self.deploy(candidate, '--previous-etag', '"stale"'))
        self.assertEqual(self.read_state()['objects'], state['objects'])

    def test_preflight_only_and_rollback_to_retained_release(self):
        candidate = self.candidate()
        self.assertEqual(self.deploy(candidate, action='--check').returncode, 0)
        self.assertFalse(self.read_state()['objects'])
        first = self.deploy(candidate)
        self.assertEqual(first.returncode, 0, first.stdout+first.stderr)
        state = self.read_state()
        old_root = state['objects']['example-web/index.html']
        old_versions = state['objects']['example-storage/extensions/versions.json']
        intervening = '<script>location.replace("/releases/abcdef0123456789abcdef0123456789/index.html")</script>'
        state['objects']['example-web/index.html'] = intervening
        state['objects']['example-storage/extensions/versions.json'] = 'intervening-extension-manifest'
        self.state.write_text(json.dumps(state))
        expected = lambda value: '"' + hashlib.md5(value.encode()).hexdigest() + '"'
        rolled_back = self.deploy(candidate, '--previous-etag', expected(intervening),
                                  '--previous-extensions-etag', expected('intervening-extension-manifest'), action='--rollback')
        self.assertEqual(rolled_back.returncode, 0, rolled_back.stdout+rolled_back.stderr)
        objects = self.read_state()['objects']
        self.assertEqual(objects['example-web/index.html'], old_root)
        self.assertEqual(objects['example-storage/extensions/versions.json'], old_versions)
        self.assertIn(intervening, objects.values())

    def test_legacy_service_worker_blocks_first_promotion(self):
        candidate = self.candidate()
        state = self.read_state()
        state['objects'] = {'example-web/index.html': 'legacy index', 'example-web/flutter_service_worker.js': 'legacy worker'}
        self.state.write_text(json.dumps(state))
        etag = '"'+hashlib.md5(b'legacy index').hexdigest()+'"'
        self.assert_failed(self.deploy(candidate, '--previous-etag', etag, '--legacy-reviewed'))
        self.assertEqual(self.read_state()['objects'], state['objects'])

    def test_reviewed_legacy_pointer_restoration(self):
        candidate = self.candidate()
        state = self.read_state()
        old_root, old_versions = 'legacy index', 'legacy extension manifest'
        state['objects'] = {'example-web/index.html': old_root, 'example-storage/extensions/versions.json': old_versions}
        self.state.write_text(json.dumps(state))
        etag = lambda value: '"'+hashlib.md5(value.encode()).hexdigest()+'"'
        prior = ('--previous-etag', etag(old_root), '--previous-extensions-etag', etag(old_versions))
        self.assert_failed(self.deploy(candidate, *prior))
        result = self.deploy(candidate, *prior, '--legacy-reviewed')
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        objects = self.read_state()['objects']
        result = self.invoke('--restore-pointers', '--root-sha256', hashlib.sha256(old_root.encode()).hexdigest(),
                             '--extensions-sha256', hashlib.sha256(old_versions.encode()).hexdigest(),
                             '--previous-etag', etag(objects['example-web/index.html']),
                             '--previous-extensions-etag', etag(objects['example-storage/extensions/versions.json']))
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
        self.assertEqual(self.read_state()['objects']['example-web/index.html'], old_root)
        self.assertEqual(self.read_state()['objects']['example-storage/extensions/versions.json'], old_versions)

    def test_bad_s3_metadata_or_staged_executable_readback_blocks_activation(self):
        candidate = self.candidate()
        self.assert_failed(self.deploy(candidate, extra={'MOCK_WRONG_METADATA': '1'}))
        self.assertNotIn('example-web/index.html', self.read_state()['objects'])
        # Reset the disposable fake provider to exercise the independent CDN case.
        self.state.write_text(json.dumps({'objects': {}, 'commands': []}))
        self.assert_failed(self.deploy(candidate, extra={'MOCK_BAD_EXECUTABLE': '1'}))
        self.assertNotIn('example-web/index.html', self.read_state()['objects'])
        self.assertNotIn('example-storage/extensions/versions.json', self.read_state()['objects'])


MOCK_BUILD = r'''
import json, os, pathlib, sys
assert not any(name in os.environ for name in ['AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN','TEST_USER_PASSWORD'])
assert os.environ['HOME'].endswith('/home')
cwd = pathlib.Path.cwd()
if pathlib.Path(sys.argv[0]).name == 'npm':
    assert 'DEPLOY_ROLE_ARN' not in (cwd / '.env').read_text()
    if sys.argv[1:] == ['run','build:extensions']:
        for platform in ['chrome','safari']:
            (cwd / 'extensions' / platform / 'manifest.json').write_text(json.dumps({'version':'0.7.0'}))
elif sys.argv[1:] == ['--version', '--machine']:
    print(json.dumps({'frameworkVersion': '3.50.0', 'dartSdkVersion': '3.14.0'}))
elif sys.argv[1:3] == ['build','web']:
    base = sys.argv[sys.argv.index('--base-href')+1]
    target = cwd / 'build/web'
    (target / 'assets').mkdir(parents=True)
    (target / 'index.html').write_text(f'<base href="{base}"><script src="flutter_bootstrap.js"></script>')
    (target / 'flutter_bootstrap.js').write_text('fixture')
    (target / 'assets/.env').write_text((cwd / '.env').read_text())
'''


MOCK_PROVIDER = r'''
import base64, hashlib, json, os, pathlib, sys
state_path = pathlib.Path(os.environ['MOCK_STATE'])
state = json.loads(state_path.read_text())
args = sys.argv[1:]
state['commands'].append(args)
def save():
    state_path.write_text(json.dumps(state))
def out(data):
    save(); print(json.dumps(data)); sys.exit(0)
def fail(message):
    save(); print(message, file=sys.stderr); sys.exit(1)
def flag(name):
    return args[args.index(name)+1]
def etag(data):
    return '"'+hashlib.md5(data.encode()).hexdigest()+'"'
if pathlib.Path(sys.argv[0]).name == 'curl':
    from urllib.parse import urlparse
    url = urlparse(args[-1])
    path = url.path.lstrip('/') or 'index.html'
    bucket = 'example-storage' if url.hostname.startswith('example-storage.') else 'example-web'
    key = bucket+'/'+path
    if key not in state['objects']: fail('not served')
    data = state['objects'][key]
    if os.environ.get('MOCK_WRONG_READBACK') and path == 'index.html': data = 'stale'
    if os.environ.get('MOCK_BAD_EXECUTABLE') and path.endswith('flutter_bootstrap.js'): data = 'wrong-js'
    save(); sys.stdout.write(data); sys.exit(0)
if 'get-caller-identity' in args:
    account = '999999999999' if os.environ.get('MOCK_WRONG_IDENTITY') else '123456789012'
    out({'Account': account, 'Arn': 'arn:aws:sts::'+account+':assumed-role/Deployer/session'})
if 'head-bucket' in args: out({})
if 'get-bucket-location' in args: out({'LocationConstraint': 'us-west-2'})
if 'get-distribution' in args:
    domain = 'wrong.s3.us-west-2.amazonaws.com' if os.environ.get('MOCK_WRONG_ORIGIN') else 'example-web.s3.us-west-2.amazonaws.com'
    out({'Distribution': {'ARN': 'arn:aws:cloudfront::123456789012:distribution/EXAMPLE123', 'DomainName': 'example.cloudfront.net', 'Status': 'Deployed', 'DistributionConfig': {'Enabled': True, 'DefaultRootObject': 'index.html', 'DefaultCacheBehavior': {'TargetOriginId': 's3'}, 'Origins': {'Items': [{'Id': 's3', 'DomainName': domain, 'OriginPath': ''}]}, 'CacheBehaviors': {'Items': []}, 'Aliases': {'Items': []}}}})
if 'create-invalidation' in args: out({'Invalidation': {'Id': 'INV'}})
if 'wait' in args:
    if os.environ.get('MOCK_FAIL_WAIT'): fail('wait denied')
    out({})
if any(cmd in args for cmd in ('head-object', 'get-object', 'put-object')):
    key = flag('--bucket') + '/' + flag('--key')
    objects = state['objects']
    if 'put-object' in args:
        if os.environ.get('MOCK_FAIL_KEY') == key: fail('uncertain upload')
        if os.environ.get('MOCK_FAIL_UPLOAD') and flag('--key').endswith(os.environ['MOCK_FAIL_UPLOAD']): fail('uncertain upload')
        if '--if-none-match' in args and key in objects: fail('PreconditionFailed')
        if '--if-match' in args and (key not in objects or etag(objects[key]) != flag('--if-match')): fail('PreconditionFailed')
        data = pathlib.Path(flag('--body')).read_text()
        objects[key] = data
        state.setdefault('metadata', {})[key] = {'ContentType': flag('--content-type'), 'CacheControl': flag('--cache-control')}
        out({'ETag': etag(data), 'ChecksumSHA256': base64.b64encode(hashlib.sha256(data.encode()).digest()).decode()})
    if os.environ.get('MOCK_DENY_HEAD'): fail('An error occurred (403): AccessDenied')
    if key not in objects: fail('An error occurred (404) when calling the HeadObject operation: Not Found')
    data = objects[key]
    if 'get-object' in args:
        if '--if-match' in args and flag('--if-match') != etag(data): fail('PreconditionFailed')
        pathlib.Path(args[-1]).write_text(data)
    meta = state.get('metadata', {}).get(key, {}).copy()
    if os.environ.get('MOCK_WRONG_METADATA'): meta['ContentType'] = 'application/octet-stream'
    out({'ETag': etag(data), 'ChecksumSHA256': base64.b64encode(hashlib.sha256(data.encode()).digest()).decode(), **meta})
fail('unsupported mock command: '+str(args))
'''

if __name__ == '__main__':
    unittest.main()
