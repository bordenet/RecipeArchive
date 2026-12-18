#!/usr/bin/env python3
"""Build and promote a reviewed, immutable web and extension release."""
import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit
import uuid
import zipfile


ROOT = Path(__file__).resolve().parents[2]
TARGET_KEYS = ('AWS_ACCOUNT_ID', 'AWS_REGION', 'DEPLOY_ROLE_ARN', 'DEPLOY_ENVIRONMENT',
               'S3_WEB_APP_BUCKET', 'S3_RECIPE_STORAGE_BUCKET',
               'CLOUDFRONT_DISTRIBUTION_ID', 'CLOUDFRONT_URL')
CLIENT_KEYS = ('AWS_REGION', 'API_BASE_URL', 'COGNITO_USER_POOL_ID',
               'COGNITO_APP_CLIENT_ID', 'WEB_APP_URL', 'S3_RECIPE_STORAGE_BUCKET')
MANIFEST = 'release.json'
IMMUTABLE_CACHE = 'public, max-age=31536000, immutable'
POINTER_CACHE = 'no-cache, no-store, must-revalidate'


class ReleaseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checksum(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode('ascii')


def content_type_for(key):
    explicit = {'.js': 'text/javascript', '.mjs': 'text/javascript', '.wasm': 'application/wasm',
                '.json': 'application/json', '.html': 'text/html'}
    return explicit.get(Path(key).suffix, mimetypes.guess_type(key)[0] or 'application/octet-stream')


def json_bytes(value):
    return (json.dumps(value, indent=2, sort_keys=True) + '\n').encode()


def https_url(value, root=False):
    parsed = urlsplit(value)
    return (parsed.scheme == 'https' and parsed.hostname and not parsed.username and
            not parsed.password and not parsed.query and not parsed.fragment and
            (not root or parsed.path in ('', '/')) and
            re.fullmatch(r'https://[A-Za-z0-9.-]+(?:/[A-Za-z0-9_./-]*)?', value))


def validate_target(values):
    target = {key: values.get(key, '') for key in TARGET_KEYS}
    require(all(target.values()), 'Configure all deployment target fields: ' + ', '.join(TARGET_KEYS))
    account, region, role, environment, web, storage, distribution, url = target.values()
    require(re.fullmatch(r'\d{12}', account), 'Invalid AWS account ID')
    require(re.fullmatch(r'[a-z]{2}(?:-gov)?-[a-z]+-\d+', region), 'Invalid AWS region')
    role_prefix = f'arn:aws:iam::{account}:role/'
    sts_prefix = f'arn:aws:sts::{account}:assumed-role/'
    require(role.startswith((role_prefix, sts_prefix)), 'Expected role must belong to the selected account')
    require(re.fullmatch(r'[A-Za-z0-9+=,.@_/-]+', role.split(':', 5)[-1]), 'Invalid deployment role')
    require(environment in ('prod', 'dev'), 'DEPLOY_ENVIRONMENT must be prod or dev')
    require(all(re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', v) for v in (web, storage)),
            'Invalid S3 bucket name')
    require(re.fullmatch(r'[A-Z0-9]+', distribution), 'Invalid CloudFront distribution ID')
    require(https_url(url, root=True), 'CLOUDFRONT_URL must be an HTTPS origin')
    target['CLOUDFRONT_URL'] = url.rstrip('/')
    return target


def read_client_config(path):
    config = {}
    allowed = set(TARGET_KEYS) | set(CLIENT_KEYS)
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        require(sep and key in allowed and key not in config,
                'Client config contains an unapproved or duplicate field')
        require(bool(re.fullmatch(r'[A-Za-z0-9_./:@+=,-]+', value)), 'Invalid public client configuration value')
        config[key] = value
    target = validate_target(config)
    require(all(config.get(key) for key in CLIENT_KEYS), 'Client config is missing a public application field')
    require(https_url(config['API_BASE_URL']) and https_url(config['WEB_APP_URL'], root=True), 'Invalid public URL')
    require(config['WEB_APP_URL'].rstrip('/') == target['CLOUDFRONT_URL'],
            'WEB_APP_URL does not match the reviewed CloudFront URL')
    return target, {key: config[key] for key in CLIENT_KEYS}


def files_at(directory):
    result = {}
    for path in directory.rglob('*'):
        require(not path.is_symlink(), f'Release contains a symlink: {path.name}')
        if path.is_file():
            relative = path.relative_to(directory).as_posix()
            require(re.fullmatch(r'[A-Za-z0-9_./ %+,@()\-]+', relative), f'Unsupported release path: {relative}')
            result[relative] = digest(path.read_bytes())
    return result


def package_extensions(source, destination, config, release_id):
    destination.mkdir(parents=True, exist_ok=False)
    versions = {}
    for platform, display in (('chrome', 'Chrome'), ('safari', 'Safari')):
        extension_dir = source / 'extensions' / platform
        version = json.loads((extension_dir / 'manifest.json').read_text())['version']
        require(re.fullmatch(r'\d+\.\d+\.\d+', version), 'Extension version must be semantic')
        name = f'RecipeArchive-{display}-v{version}.zip'
        archive_path = destination / name
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(extension_dir.rglob('*')):
                relative = path.relative_to(extension_dir)
                if (any(part.startswith('.') or part in ('node_modules', '__tests__', 'test', 'tests', 'dist')
                        for part in relative.parts) or not path.is_file()):
                    continue
                require(not path.is_symlink(), 'Extension contains a symlink')
                if path.name != 'manifest.json' and (path.suffix not in ('.js', '.css', '.html', '.png', '.svg', '.woff', '.woff2')
                        or 'test' in path.stem.lower() or 'template' in path.stem.lower()
                        or path.name.endswith('.config.js')):
                    continue
                info = zipfile.ZipInfo(relative.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, path.read_bytes())
        data = archive_path.read_bytes()
        bucket, region = config['S3_RECIPE_STORAGE_BUCKET'], config['AWS_REGION']
        versions[platform] = {'version': version, 'filename': name, 'size': len(data), 'sha256': digest(data),
                              'downloadUrl': f'https://{bucket}.s3.{region}.amazonaws.com/extensions/releases/{release_id}/{name}'}
    (destination / 'versions.json').write_bytes(json_bytes({'lastUpdated': datetime.now(timezone.utc).isoformat(),
                                                           'extensions': versions}))


def verify_flutter_toolchain(source, build_env):
    pinned = json.loads((source / 'recipe_archive/toolchain.json').read_text())
    expected = f'Flutter {pinned["flutter"]} / Dart {pinned["dart"]}'
    result = subprocess.run(['flutter', '--version', '--machine'], cwd=source / 'recipe_archive',
                            env=build_env, capture_output=True, text=True, timeout=60)
    require(result.returncode == 0, f'Could not read the pinned build toolchain. Require {expected}.')
    try:
        installed = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ReleaseError(f'Flutter version output unavailable. Require {expected}.') from error
    actual = f'Flutter {installed.get("frameworkVersion")} / Dart {installed.get("dartSdkVersion")}'
    require(actual == expected, f'Build requires {expected}; found {actual}. Select the pinned SDK before building.')
    print(f'Verified build toolchain: {expected}')


@contextmanager
def build_source(client, *, needs_flutter=False):
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    with tempfile.TemporaryDirectory(prefix='recipearchive-web-build-') as temp:
        work = Path(temp)
        source = work / 'source'
        source.mkdir()
        archive_file = work / 'source.tar'
        # The source is exactly the selected Git revision, and excludes ignored credentials,
        # local generated files and stale build output from the operator's checkout.
        with archive_file.open('wb') as archive:
            subprocess.run(['git', 'archive', commit], cwd=ROOT, stdout=archive, check=True, timeout=600)
        with tarfile.open(archive_file) as archive:
            # A legacy testing-only cache link points to a host path. The build
            # does not use it and must never follow it out of the source tree.
            members = [member for member in archive if member.name != 'tools/testdata/cache']
            archive.extractall(source, members=members, filter='data')
        build_home = work / 'home'
        build_home.mkdir()
        build_env = {'PATH': os.environ['PATH'], 'HOME': str(build_home), 'TMPDIR': str(work),
                     'LANG': 'C', 'CI': 'true', 'AWS_EC2_METADATA_DISABLED': 'true', 'HUSKY': '0'}
        if needs_flutter:
            verify_flutter_toolchain(source, build_env)
        # Flutter embeds its .env asset, and the extension builder substitutes dotenv values
        # into client JS. Only the explicitly allowlisted public configuration travels there.
        public_env = ''.join(f'{key}={value}\n' for key, value in client.items())
        (source / '.env').write_text(public_env)
        (source / 'recipe_archive/.env').write_text(public_env)
        subprocess.run(['npm', 'ci', '--ignore-scripts'], cwd=source, env=build_env, check=True, timeout=600)
        subprocess.run(['npm', 'run', 'build:extensions'], cwd=source, env=build_env, check=True, timeout=600)
        yield work, source, build_env, commit


def build_release(config_file, output):
    target, client = read_client_config(config_file)
    release_id = uuid.uuid4().hex
    output = output or ROOT / 'dist/web-releases' / release_id
    require(not output.exists(), 'Release output already exists')
    with build_source(client, needs_flutter=True) as (work, source, build_env, commit):
        app = source / 'recipe_archive'
        subprocess.run(['flutter', 'pub', 'get', '--enforce-lockfile'], cwd=app, env=build_env, check=True, timeout=600)
        subprocess.run(['flutter', 'build', 'web', '--release', '--no-pub', '--no-tree-shake-icons',
                        '--no-wasm-dry-run', '--pwa-strategy=none', '--base-href', f'/releases/{release_id}/'],
                       cwd=app, env=build_env, check=True, timeout=600)
        artifact = work / 'artifact'
        artifact.mkdir()
        shutil.copytree(app / 'build/web', artifact / 'web')
        index = artifact / 'web/index.html'
        require(f'/releases/{release_id}/' in index.read_text(), 'Flutter output uses the wrong base path')
        # The only mutable web object is the root HTML. Old loaded pages retain their own
        # release base, and OAuth callback query/fragment survive navigation to the release.
        (artifact / 'root-index.html').write_text(
            '<!doctype html><html><head><meta charset="utf-8"></head><body>'
            f'<script>location.replace("/releases/{release_id}/index.html"+location.search+location.hash)</script>'
            f'<noscript><a href="/releases/{release_id}/index.html">Open RecipeArchive</a></noscript></body></html>\n')
        package_extensions(source, artifact / 'extensions', client, release_id)
        (artifact / MANIFEST).write_bytes(json_bytes({'schema': 1, 'release': release_id, 'sourceCommit': commit,
                                                     'target': target, 'files': files_at(artifact)}))
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(artifact, output)
    print(f'Release directory: {output}')
    print(f'Reviewed manifest SHA-256 candidate: {digest((output / MANIFEST).read_bytes())}')


def read_release(directory, reviewed_sha, actual_target):
    require(bool(re.fullmatch(r'[a-f0-9]{64}', reviewed_sha)), 'Provide an exact reviewed SHA-256')
    require(directory.is_dir() and not directory.is_symlink(), 'Release directory is missing or is a symlink')
    data = (directory / MANIFEST).read_bytes()
    require(digest(data) == reviewed_sha, 'Release manifest SHA-256 differs from the reviewed digest')
    manifest = json.loads(data)
    release_id = manifest['release']
    require(manifest['schema'] == 1 and re.fullmatch(r'[0-9a-f]{32}', release_id) and
            re.fullmatch(r'[0-9a-f]{40}', manifest['sourceCommit']), 'Invalid release manifest')
    require(manifest['target'] == actual_target, 'Release target differs from operator configuration')
    actual_files = files_at(directory)
    actual_files.pop(MANIFEST)
    require(actual_files == manifest['files'], 'Release contains changed, missing or unexpected files')
    release_path = f'/releases/{release_id}/'
    index = directory / 'web/index.html'
    root = directory / 'root-index.html'
    require(index.is_file() and f'<base href="{release_path}"' in index.read_text(), 'Web release base path mismatch')
    require(root.is_file() and release_path in root.read_text(), 'Root pointer release mismatch')
    require((directory / 'web/flutter_bootstrap.js').is_file(), 'Missing Flutter bootstrap artifact')
    versions = json.loads((directory / 'extensions/versions.json').read_text())
    require(set(versions['extensions']) == {'chrome', 'safari'}, 'Extension manifest must contain Chrome and Safari')
    expected_extension_files = {'versions.json'}
    for platform, display in (('chrome', 'Chrome'), ('safari', 'Safari')):
        entry = versions['extensions'][platform]
        require(re.fullmatch(r'\d+\.\d+\.\d+', entry['version']), 'Invalid extension version')
        filename = f'RecipeArchive-{display}-v{entry["version"]}.zip'
        url = (f'https://{actual_target["S3_RECIPE_STORAGE_BUCKET"]}.s3.{actual_target["AWS_REGION"]}.amazonaws.com'
               f'/extensions/releases/{release_id}/{filename}')
        require(entry['filename'] == filename and entry['downloadUrl'] == url, 'Extension manifest points outside release')
        payload = (directory / 'extensions' / filename).read_bytes()
        require(len(payload) == entry['size'] and digest(payload) == entry['sha256'], 'Extension payload mismatch')
        expected_extension_files.add(filename)
    require({p.removeprefix('extensions/') for p in actual_files if p.startswith('extensions/')} == expected_extension_files,
            'Unexpected extension release files')
    require(all(p.startswith(('web/', 'extensions/')) or p == 'root-index.html' for p in actual_files),
            'Unexpected release file role')
    return manifest, data


class AwsRelease:
    def __init__(self, target):
        self.target = target
        self.account = target['AWS_ACCOUNT_ID']
        self.region = target['AWS_REGION']
        self.web = target['S3_WEB_APP_BUCKET']
        self.storage = target['S3_RECIPE_STORAGE_BUCKET']
        self.distribution = target['CLOUDFRONT_DISTRIBUTION_ID']
        self.url = target['CLOUDFRONT_URL']

    def aws(self, *args, allow_missing=False, reconcile=False):
        invocation = ['aws', '--region', self.region, '--output', 'json', '--no-cli-pager', *args]
        # Never retry a write blindly. The caller reconciles provider state on an
        # uncertain response, including when the first conditional write succeeded.
        env = os.environ | {'AWS_MAX_ATTEMPTS': '1', 'AWS_IGNORE_CONFIGURED_ENDPOINT_URLS': 'true'}
        result = subprocess.run(invocation, env=env, capture_output=True, text=True, timeout=600)
        if result.returncode:
            if allow_missing and re.search(r'\((?:404|NoSuchKey|NotFound)\)', result.stderr):
                return None
            if reconcile:
                return None
            raise ReleaseError(f'AWS {args[0]} {args[1]} failed; provider state is unresolved')
        return json.loads(result.stdout or '{}')

    def verify_target(self):
        identity = self.aws('sts', 'get-caller-identity')
        role = self.target['DEPLOY_ROLE_ARN']
        caller = identity.get('Arn', '')
        if ':iam::' in role:
            name = role.rsplit('/', 1)[-1]
            expected = f'arn:aws:sts::{self.account}:assumed-role/{name}/'
            matching_role = caller.startswith(expected) and len(caller) > len(expected)
        else:
            matching_role = caller == role
        require(identity.get('Account') == self.account and matching_role, 'AWS caller does not match reviewed account and role')
        for bucket in set((self.web, self.storage)):
            self.aws('s3api', 'head-bucket', '--bucket', bucket, '--expected-bucket-owner', self.account)
            location = self.aws('s3api', 'get-bucket-location', '--bucket', bucket, '--expected-bucket-owner', self.account)
            require((location.get('LocationConstraint') or 'us-east-1') == self.region, 'S3 bucket region mismatch')
        distribution = self.aws('cloudfront', 'get-distribution', '--id', self.distribution)['Distribution']
        require(distribution['ARN'] == f'arn:aws:cloudfront::{self.account}:distribution/{self.distribution}',
                'CloudFront distribution belongs to another target')
        config = distribution['DistributionConfig']
        require(distribution['Status'] == 'Deployed' and config['Enabled'] and config['DefaultRootObject'] == 'index.html',
                'CloudFront distribution is not ready for index promotion')
        hosts = [distribution['DomainName'], *config.get('Aliases', {}).get('Items', [])]
        require(urlsplit(self.url).hostname in hosts, 'CloudFront URL is not an endpoint of the selected distribution')
        origin_id = config['DefaultCacheBehavior']['TargetOriginId']
        origins = [origin for origin in config['Origins']['Items'] if origin['Id'] == origin_id]
        require(len(origins) == 1, 'CloudFront default origin is ambiguous')
        origin = origins[0]
        domains = (f'{self.web}.s3.amazonaws.com', f'{self.web}.s3.{self.region}.amazonaws.com',
                   f'{self.web}.s3-{self.region}.amazonaws.com', f'{self.web}.s3-website-{self.region}.amazonaws.com',
                   f'{self.web}.s3-website.{self.region}.amazonaws.com')
        require(origin['DomainName'] in domains and not origin.get('OriginPath'), 'CloudFront origin differs from the reviewed S3 bucket root')
        require(all(behavior['TargetOriginId'] == origin_id for behavior in config.get('CacheBehaviors', {}).get('Items', [])),
                'CloudFront cache behavior can route release objects to another origin')
        for behavior in (config['DefaultCacheBehavior'], *config.get('CacheBehaviors', {}).get('Items', [])):
            for association in ('FunctionAssociations', 'LambdaFunctionAssociations'):
                require(not behavior.get(association, {}).get('Items'), 'CloudFront behavior has an unreviewed edge function')

    def head(self, bucket, key):
        return self.aws('s3api', 'head-object', '--bucket', bucket, '--key', key,
                        '--expected-bucket-owner', self.account, '--checksum-mode', 'ENABLED', allow_missing=True)

    def read_object(self, bucket, key, head):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'object'
            self.aws('s3api', 'get-object', '--bucket', bucket, '--key', key,
                     '--expected-bucket-owner', self.account, '--if-match', head['ETag'], str(path))
            return path.read_bytes()

    def matches(self, bucket, key, existing, data, cache=None):
        if existing is None:
            return False
        if cache and (existing.get('CacheControl') != cache or existing.get('ContentType') != content_type_for(key)):
            return False
        if existing.get('ChecksumSHA256'):
            return existing['ChecksumSHA256'] == checksum(data)
        return self.read_object(bucket, key, existing) == data

    def object_write(self, bucket, key, data, expected, cache):
        content_type = content_type_for(key)
        with tempfile.TemporaryDirectory() as temp:
            body = Path(temp) / 'body'
            body.write_bytes(data)
            condition = ('--if-match', expected) if expected else ('--if-none-match', '*')
            try:
                self.aws('s3api', 'put-object', '--bucket', bucket, '--key', key, '--body', str(body),
                         '--expected-bucket-owner', self.account, '--checksum-sha256', checksum(data),
                         '--content-type', content_type, '--cache-control', cache, *condition, reconcile=True)
            except subprocess.TimeoutExpired:
                pass
        current = self.head(bucket, key)
        require(self.matches(bucket, key, current, data, cache), f'Write or metadata readback failed for {key}; release is unresolved')
        return current['ETag']

    def immutable(self, bucket, key, data):
        existing = self.head(bucket, key)
        if existing is not None:
            require(self.matches(bucket, key, existing, data, IMMUTABLE_CACHE), f'Immutable release object or metadata differs: {key}')
            return
        self.object_write(bucket, key, data, None, IMMUTABLE_CACHE)

    def pointer_plan(self, bucket, key, content, approved_etag):
        current = self.head(bucket, key)
        if self.matches(bucket, key, current, content, POINTER_CACHE):
            return None
        observed = current['ETag'] if current else 'absent'
        require(approved_etag == observed or (approved_etag is None and current is None),
                f'{key} changed or was not reviewed. --inspect shows its current ETag')
        return current, content

    def activate(self, bucket, key, plan):
        if plan is None:
            return
        current, data = plan
        if current:
            previous = self.read_object(bucket, key, current)
            history = f'release-history/{digest(previous)}/{key}'
            self.immutable(bucket, history, previous)
            print(f'Previous pointer retained: s3://{bucket}/{history}')
        self.object_write(bucket, key, data, current['ETag'] if current else None, POINTER_CACHE)

    def served_url(self, url, expected):
        nonce = uuid.uuid4().hex
        reply = subprocess.run(['curl', '--disable', '--proto', '=https', '--fail', '--silent', '--show-error', '--max-time', '30',
                                f'{url}?recipearchive-release-check={nonce}'],
                               capture_output=True, timeout=35)
        require(reply.returncode == 0 and reply.stdout == expected,
                f'Public endpoint did not serve the expected release bytes: {url}')

    def served(self, path, expected):
        self.served_url(f'{self.url}/{path}', expected)

    def invalidate(self):
        # A single wildcard invalidation covers default-root and all query-string
        # variants, including distributions that forward query strings in cache keys.
        response = self.aws('cloudfront', 'create-invalidation', '--distribution-id', self.distribution,
                            '--paths', '/*')
        invalidation = response['Invalidation']['Id']
        require(invalidation, 'No CloudFront invalidation receipt')
        self.aws('cloudfront', 'wait', 'invalidation-completed', '--distribution-id', self.distribution,
                 '--id', invalidation)
        return invalidation

    def inspect(self):
        self.verify_target()
        for bucket, key, option in ((self.web, 'index.html', '--previous-etag'),
                                    (self.storage, 'extensions/versions.json', '--previous-extensions-etag')):
            existing = self.head(bucket, key)
            value = existing['ETag'] if existing else 'absent'
            print(f'{option} {shlex.quote(value)}')

    def check_legacy(self, web_plan, reviewed):
        if web_plan is None:
            return False
        current = self.read_object(self.web, 'index.html', web_plan[0]) if web_plan[0] else b''
        if re.search(rb'location\.replace\("/releases/[0-9a-f]{32}/index\.html"', current):
            return False
        # Root-scoped Flutter service workers can continue serving stale legacy
        # files and intercept the new entry point. Their decommissioning needs a
        # separate browser-observed migration on the actual distribution.
        require(self.head(self.web, 'flutter_service_worker.js') is None,
                'Legacy root Flutter service worker exists; first promotion held for reviewed browser migration')
        if web_plan[0] is None:
            return False
        require(reviewed, 'Existing root is legacy HTML; qualify legacy-client migration and rollback before --legacy-reviewed')
        return True

    def promote(self, directory, manifest, manifest_bytes, previous_web, previous_extensions, check_only, legacy_reviewed):
        self.verify_target()
        release_id = manifest['release']
        # Check every local file again before uploading it so concurrently changed
        # bytes cannot be promoted under the previously reviewed manifest.
        def released_bytes(relative):
            data = (directory / relative).read_bytes()
            require(digest(data) == manifest['files'][relative], f'Changed release file: {relative}')
            return data
        root = released_bytes('root-index.html')
        versions = released_bytes('extensions/versions.json')
        web_plan = self.pointer_plan(self.web, 'index.html', root, previous_web)
        ext_plan = self.pointer_plan(self.storage, 'extensions/versions.json', versions, previous_extensions)
        legacy = self.check_legacy(web_plan, legacy_reviewed)
        if legacy:
            require(ext_plan is None or ext_plan[0] is not None,
                    'Legacy extension pointer absent; separately qualify recovery of legacy state before first promotion')
        if check_only:
            print(f'Reviewed release {release_id} and target verified. No writes performed.')
            return
        prefix = f'releases/{release_id}'
        ext_prefix = f'extensions/releases/{release_id}'
        for relative in sorted(manifest['files']):
            data = released_bytes(relative)
            if relative.startswith('web/'):
                self.immutable(self.web, f'{prefix}/{relative[4:]}', data)
            elif relative.startswith('extensions/'):
                self.immutable(self.storage, f'{ext_prefix}/{relative[11:]}', data)
        self.immutable(self.web, f'{prefix}/root-index.html', root)
        self.immutable(self.web, f'{prefix}/release.json', manifest_bytes)
        # Verify the staged entry point through the actual CDN before switching.
        staged = released_bytes('web/index.html')
        self.served(f'{prefix}/index.html', staged)
        executables = [relative for relative in sorted(manifest['files'])
                       if relative.startswith('web/') and Path(relative).suffix in ('.js', '.mjs', '.wasm')]
        for relative in executables:
            self.served(f'{prefix}/{relative[4:]}', released_bytes(relative))
        extension_origin = f'https://{self.storage}.s3.{self.region}.amazonaws.com'
        for relative in sorted(manifest['files']):
            if relative.startswith('extensions/'):
                self.served_url(f'{extension_origin}/{ext_prefix}/{relative[11:]}', released_bytes(relative))
        self.verify_target()
        # Conditional pointer writes prevent an unseen concurrent deployment from
        # overwriting an already reviewed prior version. Independent web/extension
        # writes are recoverable and reported as unresolved if only one succeeds.
        if legacy and ext_plan is None:
            # Migration has a reviewed legacy root but an already identical extension
            # pointer. Preserve that prior pointer too for paired restoration.
            history = f'release-history/{digest(versions)}/extensions/versions.json'
            self.immutable(self.storage, history, versions)
            print(f'Previous pointer retained: s3://{self.storage}/{history}')
        self.activate(self.storage, 'extensions/versions.json', ext_plan)
        self.activate(self.web, 'index.html', web_plan)
        invalidation = self.invalidate()
        self.served('index.html', root)
        self.served('', root)
        self.served(f'{prefix}/index.html', staged)
        for relative in executables:
            self.served(f'{prefix}/{relative[4:]}', released_bytes(relative))
        self.served_url(f'{extension_origin}/extensions/versions.json', versions)
        require(self.matches(self.storage, 'extensions/versions.json', self.head(self.storage, 'extensions/versions.json'), versions, POINTER_CACHE),
                'Extension pointer changed after promotion')
        require(self.matches(self.web, 'index.html', self.head(self.web, 'index.html'), root, POINTER_CACHE),
                'Root pointer changed after promotion')
        print(f'Release verified: {release_id} ({manifest["sourceCommit"]}), CloudFront invalidation {invalidation}')

    def restore_pointers(self, root_sha, extensions_sha, previous_web, previous_extensions):
        """Restore exactly reviewed archived pointers, including a legacy root."""
        self.verify_target()
        require(previous_web and previous_extensions, 'Review both current pointer ETags using --inspect')
        pointers = ((self.web, 'index.html', root_sha, previous_web),
                    (self.storage, 'extensions/versions.json', extensions_sha, previous_extensions))
        plans = {}
        for bucket, key, approved_sha, expected in pointers:
            require(approved_sha and re.fullmatch(r'[a-f0-9]{64}', approved_sha), 'Provide both reviewed archived pointer SHA-256 values')
            archive = f'release-history/{approved_sha}/{key}'
            head = self.head(bucket, archive)
            require(head, f'Archived rollback pointer missing: {key}')
            payload = self.read_object(bucket, archive, head)
            require(digest(payload) == approved_sha and self.matches(bucket, archive, head, payload, IMMUTABLE_CACHE),
                    f'Archived rollback pointer or metadata changed: {key}')
            plans[key] = (payload, self.pointer_plan(bucket, key, payload, expected))
        self.activate(self.storage, 'extensions/versions.json', plans['extensions/versions.json'][1])
        self.activate(self.web, 'index.html', plans['index.html'][1])
        invalidation = self.invalidate()
        self.served('index.html', plans['index.html'][0])
        self.served('', plans['index.html'][0])
        url = f'https://{self.storage}.s3.{self.region}.amazonaws.com/extensions/versions.json'
        self.served_url(url, plans['extensions/versions.json'][0])
        for bucket, key, _, _ in pointers:
            require(self.matches(bucket, key, self.head(bucket, key), plans[key][0], POINTER_CACHE),
                    f'Restored pointer readback changed: {key}')
        print(f'Pointer restoration verified; CloudFront invalidation {invalidation}')


def main():
    parser = argparse.ArgumentParser(description='Build, inspect, promote or roll back an exact web release. Build is credentialless.')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--build', action='store_true', help='build a clean committed Git revision locally')
    mode.add_argument('--package-extensions', action='store_true', help='package generated extension files locally only')
    mode.add_argument('--inspect', action='store_true', help='read current deployment pointer ETags')
    mode.add_argument('--restore-pointers', action='store_true', help='conditionally restore reviewed archived pointers')
    for argument in ('--check', '--deploy', '--rollback'):
        mode.add_argument(argument, metavar='RELEASE_DIR', type=Path)
    parser.add_argument('--client-config', type=Path, help='explicit nonsecret target and public client configuration')
    parser.add_argument('--output', type=Path, help='new local output directory')
    parser.add_argument('--sha256', help='reviewed release.json digest')
    parser.add_argument('--previous-etag', help='reviewed root index ETag, or absent')
    parser.add_argument('--previous-extensions-etag', help='reviewed extension versions ETag, or absent')
    parser.add_argument('--legacy-reviewed', action='store_true', help='legacy migration qualified separately with observed browser and rollback proof')
    parser.add_argument('--root-sha256', help='reviewed SHA-256 of archived root pointer for restoration')
    parser.add_argument('--extensions-sha256', help='reviewed SHA-256 of archived extension pointer for restoration')
    args = parser.parse_args()
    try:
        if args.build or args.package_extensions:
            require(args.client_config, 'Build requires an explicit --client-config with public fields only')
            if args.build:
                build_release(args.client_config, args.output)
            else:
                _, client = read_client_config(args.client_config)
                release_id = uuid.uuid4().hex
                output = args.output or ROOT / 'dist/extensions' / release_id
                require(not output.exists(), 'Extension output already exists')
                with build_source(client) as (work, source, _, _):
                    package_extensions(source, work / 'extensions', client, release_id)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(work / 'extensions', output)
                print(f'Local extension packages: {output}')
            return 0
        target = validate_target(os.environ)
        provider = AwsRelease(target)
        if args.inspect:
            provider.inspect()
        elif args.restore_pointers:
            provider.restore_pointers(args.root_sha256, args.extensions_sha256, args.previous_etag, args.previous_extensions_etag)
        else:
            require(args.sha256, 'Provide --sha256 for the reviewed artifact')
            directory = args.deploy or args.rollback or args.check
            manifest, manifest_bytes = read_release(directory, args.sha256, target)
            provider.promote(directory, manifest, manifest_bytes, args.previous_etag, args.previous_extensions_etag,
                             bool(args.check), args.legacy_reviewed)
        return 0
    except (ReleaseError, OSError, KeyError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
        # CalledProcessError can embed command arguments from build tools. Preserve
        # failure details without reprinting environment values or secret-bearing output.
        message = str(exc) if isinstance(exc, ReleaseError) else type(exc).__name__
        print(f'Release stopped: {message}. Inspect provider state before retry or recovery.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
