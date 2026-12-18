#!/usr/bin/env python3
"""Build, verify and promote Lambda artifacts through a reviewed release record."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[2]
FUNCTIONS = ROOT / "aws-backend/functions"
DIST = FUNCTIONS / "dist"
COMPONENTS = (
    "analytics-aggregator", "background-normalizer", "backup", "content-normalizer",
    "diagnostic-processor", "diagnostics-mobile-share", "diagnostics", "flutter-console-diagnostics",
    "health", "image-upload", "invitation-manager-s3", "recipes", "registration-handler",
)
MAX_ZIP_SIZE = 50 * 1024 * 1024
MAX_UNCOMPRESSED = 250 * 1024 * 1024
ARCHITECTURE = "x86_64"
NORMALIZERS = ("content-normalizer", "background-normalizer")
REQUIRED_RUNTIME_FIELDS = {
    "diagnostic-processor": ("ADMIN_EMAIL", "S3_FAILED_PARSING_BUCKET"),
    "flutter-console-diagnostics": ("S3_STORAGE_BUCKET",),
    "invitation-manager-s3": ("S3_RECIPE_STORAGE_BUCKET", "COGNITO_USER_POOL_ID"),
    "registration-handler": ("S3_RECIPE_STORAGE_BUCKET", "COGNITO_USER_POOL_ID"),
}


class ReleaseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def code_sha256(digest):
    return base64.b64encode(bytes.fromhex(digest)).decode("ascii")


def digest_hex(value):
    try:
        decoded = base64.b64decode(value, validate=True)
        require(len(decoded) == 32 and value == base64.b64encode(decoded).decode("ascii"),
                "Invalid Lambda code digest")
    except (TypeError, ValueError) as error:
        raise ReleaseError("Invalid Lambda code digest") from error
    return decoded.hex()


def read_json(path):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "Duplicate JSON manifest key")
            result[key] = value
        return result

    with path.open(encoding="utf-8") as stream:
        return json.load(stream, object_pairs_hook=unique_keys)


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json(path, record):
    write_atomic(path, (json.dumps(record, indent=2, sort_keys=True) + "\n").encode())


def package_zip(component):
    return DIST / f"{component}-package.zip"


def package_manifest(component):
    return DIST / f"{component}-package.json"


def retained_zip(component, digest):
    return DIST / "releases" / component / f"{digest}.zip"


def validate_zip(data):
    require(len(data) <= MAX_ZIP_SIZE, "ZIP exceeds Lambda direct-upload limit")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            entries = package.infolist()
            require(len(entries) == 1 and entries[0].filename == "bootstrap",
                    "Lambda ZIP must contain only the bootstrap file")
            entry = entries[0]
            mode = entry.external_attr >> 16
            require(stat.S_ISREG(mode) and mode & 0o100, "Lambda bootstrap must be an executable file")
            require(64 <= entry.file_size <= MAX_UNCOMPRESSED, "Invalid Lambda bootstrap size")
            with package.open(entry) as bootstrap:
                header = bootstrap.read(64)
            require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01",
                    "Lambda bootstrap must be a 64-bit little-endian ELF executable")
            elf_type, machine, version = struct.unpack_from("<HHI", header, 16)
            entrypoint = struct.unpack_from("<Q", header, 24)[0]
            header_size = struct.unpack_from("<H", header, 52)[0]
            # ET_EXEC and ET_DYN cover regular and position-independent Go executables.
            require(elf_type in (2, 3) and machine == 62 and version == 1 and
                    entrypoint != 0 and header_size == 64,
                    "Lambda bootstrap must be an x86-64 ELF executable")
            require(package.testzip() is None, "Corrupt Lambda ZIP")
    except (zipfile.BadZipFile, RuntimeError) as error:
        raise ReleaseError("Invalid Lambda ZIP") from error


def artifact_bytes(path, digest):
    require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None, "Invalid artifact digest")
    require(path.stat().st_size <= MAX_ZIP_SIZE, "ZIP exceeds Lambda direct-upload limit")
    data = path.read_bytes()
    require(sha256(data) == digest, "Artifact ZIP digest mismatch: " + path.name)
    validate_zip(data)
    return data


def verified_build(component):
    require(component in COMPONENTS, "Unknown Lambda component: " + component)
    manifest = read_json(package_manifest(component))
    require(manifest.get("schema") == 1 and manifest.get("component") == component,
            "Invalid build manifest for " + component)
    require(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", manifest.get("source_commit", "")) is not None,
            "Missing build source commit")
    require(manifest.get("architecture") == ARCHITECTURE, "Unsupported build architecture")
    require(manifest.get("code_sha256") == code_sha256(manifest["sha256"]), "Manifest digest mismatch")
    data = artifact_bytes(package_zip(component), manifest["sha256"])
    require(len(data) == manifest.get("size"), "Manifest size mismatch")
    return manifest, data


def clean_source_commit():
    commit = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    changed = subprocess.check_output([
        "git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=all", "--",
        "aws-backend/functions",
    ], text=True)
    require(not changed, "Lambda source tree must be clean before building")
    return commit


def build_component(component):
    commit = clean_source_commit()
    DIST.mkdir(parents=True, exist_ok=True)
    require((FUNCTIONS / component / "go.mod").is_file(), "Missing Go module: " + component)
    with tempfile.TemporaryDirectory(dir=DIST) as temporary:
        scratch = Path(temporary)
        isolated_home = scratch / "home"
        isolated_home.mkdir()
        # Do not inherit credentials, Go flags, Git settings, proxy credentials,
        # SSH agents, or the operator's ~/.aws and ~/.config directories.
        env = {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": str(isolated_home),
            "TMPDIR": str(scratch), "GOENV": "off", "GOTOOLCHAIN": "local",
            "GOOS": "linux", "GOARCH": "amd64", "CGO_ENABLED": "0",
            "GOCACHE": str(DIST / ".go-cache"), "GOMODCACHE": str(DIST / ".go-mod-cache"),
            "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
            "AWS_EC2_METADATA_DISABLED": "true",
        }
        version = subprocess.check_output(["go", "version"], env=env, text=True, timeout=30).strip()
        bootstrap = scratch / "bootstrap"
        subprocess.run([
            "go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false", "-o", str(bootstrap), ".",
        ], cwd=FUNCTIONS / component, env=env, check=True, timeout=600)
        require(clean_source_commit() == commit, "Lambda source commit changed during build")
        # Fixed timestamp and permissions make ZIP packaging reproducible for identical bytes.
        entry = zipfile.ZipInfo("bootstrap", (1980, 1, 1, 0, 0, 0))
        entry.create_system = 3
        entry.external_attr = (stat.S_IFREG | 0o755) << 16
        entry.compress_type = zipfile.ZIP_DEFLATED
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as package:
            package.writestr(entry, bootstrap.read_bytes())
        data = buffer.getvalue()
        validate_zip(data)
        digest = sha256(data)
        manifest = {
            "schema": 1, "component": component, "source_commit": commit,
            "architecture": ARCHITECTURE, "sha256": digest, "code_sha256": code_sha256(digest),
            "size": len(data), "go_version": version,
        }
        archive = retained_zip(component, digest)
        if archive.exists():
            artifact_bytes(archive, digest)
        else:
            write_atomic(archive, data)
        write_atomic(package_zip(component), data)
        write_json(package_manifest(component), manifest)
        print(f"Built {component}: {digest}")


def selected_components(selector, allowed=COMPONENTS):
    if selector == "--all":
        return list(COMPONENTS)
    require(selector in allowed, "Unknown Lambda component: " + selector)
    return [selector]


def build_cli(args):
    if args in (["--help"], ["-h"]):
        print("Usage: build-packages.sh [--all|COMPONENT|--list|--verify COMPONENT|--clean]")
        print("Builds reviewed ZIPs without AWS credentials. --clean retains content-addressed release ZIPs.")
        return
    if args == ["--list"]:
        print("\n".join(COMPONENTS))
        return
    if args == ["--clean"]:
        for component in COMPONENTS:
            package_zip(component).unlink(missing_ok=True)
            package_manifest(component).unlink(missing_ok=True)
        return
    if len(args) == 2 and args[0] == "--verify":
        for component in selected_components(args[1], COMPONENTS):
            manifest, _ = verified_build(component)
            print(f"Verified {component}: {manifest['sha256']}")
        return
    require(len(args) <= 1, "Invalid build arguments; see --help")
    for component in selected_components(args[0] if args else "--all"):
        build_component(component)


def deployment_target():
    return {"account": os.environ["AWS_ACCOUNT_ID"], "region": os.environ["AWS_REGION"],
            "role": os.environ["DEPLOY_ROLE_ARN"], "environment": os.environ["DEPLOY_ENVIRONMENT"]}


def assert_arn(arn, target):
    pattern = rf"arn:aws(?:-cn|-us-gov)?:lambda:{re.escape(target['region'])}:{target['account']}:function:[A-Za-z0-9_-]+"
    require(isinstance(arn, str) and re.fullmatch(pattern, arn) is not None,
            "Expected an exact unqualified Lambda ARN in the approved account and Region")


def aws(action, *arguments, mutate=False):
    env = os.environ.copy()
    env["AWS_IGNORE_CONFIGURED_ENDPOINT_URLS"] = "true"
    # The CLI must not retry writes blindly. Reconciliation uses provider readback.
    if mutate:
        env["AWS_MAX_ATTEMPTS"] = "1"
    command = ["aws", "lambda", action, *arguments, "--region", os.environ["AWS_REGION"],
               "--output", "json", "--no-cli-pager", "--cli-connect-timeout", "15", "--cli-read-timeout", "60"]
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=600)
    require(result.returncode == 0, f"AWS {action} failed (exit {result.returncode}); inspect provider state")
    if action == "wait":
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ReleaseError(f"Invalid AWS {action} response") from error


def approved_openai_secret(target):
    arn = os.environ.get("OPENAI_SECRET_ARN", "")
    pattern = (rf"arn:aws:secretsmanager:{re.escape(target['region'])}:{target['account']}:"
               r"secret:[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}")
    require(re.fullmatch(pattern, arn) is not None,
            "Set the complete approved OPENAI_SECRET_ARN for the deployment account and Region")
    return arn


def function_config(arn, qualifier=None, *, component=None, target=None):
    secret_arn = approved_openai_secret(target) if component in NORMALIZERS else None
    args = ["--function-name", arn]
    expected = arn
    if qualifier:
        args += ["--qualifier", qualifier]
        expected += ":" + qualifier
    config = aws("get-function-configuration", *args)
    require(config.get("FunctionArn") == expected, "Lambda ARN readback mismatch")
    require(config.get("Architectures") == [ARCHITECTURE] and config.get("PackageType") == "Zip",
            "Lambda architecture or package type mismatch")
    require(config.get("State") == "Active" and config.get("LastUpdateStatus") == "Successful",
            "Lambda update/state is not successfully complete")
    require(bool(config.get("RevisionId")), "Missing Lambda revision ID")
    digest_hex(config.get("CodeSha256"))
    record = {"revision": config["RevisionId"], "code_sha256": config["CodeSha256"]}
    if secret_arn is not None:
        variables = config.get("Environment", {}).get("Variables", {})
        require(variables.get("OPENAI_SECRET_ARN") == secret_arn,
                "Normalizer secret reference is missing or differs from the approved configuration; migrate with reviewed CDK first")
        require("OPENAI_API_KEY" not in variables,
                "Normalizer still contains a raw key environment field; migrate with reviewed CDK first")
        # Bind the release review to the secret reference without emitting it or
        # any runtime environment values in the release manifest or receipt.
        record["openai_secret_arn_sha256"] = sha256(secret_arn.encode())
    if component in REQUIRED_RUNTIME_FIELDS:
        variables = config.get("Environment", {}).get("Variables", {})
        fields = REQUIRED_RUNTIME_FIELDS[component]
        require(all(isinstance(variables.get(key), str) and variables[key].strip() for key in fields),
                "Required Lambda runtime configuration is missing; migrate with reviewed CDK first: " + component)
        configuration = {key: variables[key] for key in fields}
        record["runtime_configuration_sha256"] = sha256(json.dumps(configuration, sort_keys=True).encode())
    return record


def alias_config(arn, alias):
    require(isinstance(alias, str) and re.fullmatch(r"[A-Za-z0-9_-]+", alias) and not alias.isdigit(),
            "Invalid Lambda alias")
    config = aws("get-alias", "--function-name", arn, "--name", alias)
    require(config.get("AliasArn") == f"{arn}:{alias}" and config.get("RevisionId"), "Alias readback mismatch")
    require(not config.get("RoutingConfig", {}).get("AdditionalVersionWeights"),
            "Weighted aliases require a separately reviewed traffic migration")
    require(re.fullmatch(r"[1-9][0-9]*", config.get("FunctionVersion", "")) is not None,
            "Alias must target a published Lambda version")
    return {"name": alias, "revision": config["RevisionId"], "version": config["FunctionVersion"]}


def reviewed_targets(target):
    mapping = read_json(Path(os.environ["LAMBDA_TARGETS_FILE"]))
    require(mapping.get("target") == target, "Target map does not match the approved deployment identity")
    require(mapping.get("schema") == 1, "Unsupported target map schema")
    return mapping["functions"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def download_previous_zip(url):
    # The GetFunction URL is a short-lived bearer credential. Never log it,
    # allow a redirect, or send it through a local proxy.
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    require(parsed.scheme == "https" and parsed.username is None and parsed.password is None and
            parsed.port in (None, 443) and host.endswith(".amazonaws.com"),
            "Lambda did not return an approved HTTPS download location")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(url, timeout=60) as stream:
            return stream.read(MAX_ZIP_SIZE + 1)
    except (OSError, urllib.error.URLError) as error:
        raise ReleaseError("Previous Lambda ZIP download failed") from error


def capture_previous(component, target):
    requested = reviewed_targets(target)[component]
    arn = requested["arn"]
    assert_arn(arn, target)
    previous = function_config(arn)
    # Filter the response at the CLI so unrelated function configuration and
    # secrets never enter the release record. Location is used only in memory.
    response = aws("get-function", "--function-name", arn, "--query",
                   "{arn:Configuration.FunctionArn,revision:Configuration.RevisionId,code_sha256:Configuration.CodeSha256,location:Code.Location}")
    require(response.get("arn") == arn and response.get("revision") == previous["revision"] and
            response.get("code_sha256") == previous["code_sha256"],
            "Lambda changed while obtaining the previous package")
    data = download_previous_zip(response["location"])
    validate_zip(data)
    digest = sha256(data)
    require(code_sha256(digest) == previous["code_sha256"], "Downloaded previous Lambda ZIP digest mismatch")
    require(function_config(arn) == previous, "Lambda changed during rollback artifact capture")
    path = retained_zip(component, digest)
    write_atomic(path, data)
    print(f"Retained previous Lambda ZIP: {path}")


def plan_release(components, target):
    mapping = reviewed_targets(target)
    if set(components) == set(COMPONENTS):
        require(set(mapping) == set(COMPONENTS), "--all requires exactly the supported Lambda component targets")
    plan = {"schema": 1, "target": target, "releases": {}}
    seen = set()
    for component in components:
        requested = mapping.get(component, {})
        arn = requested.get("arn")
        assert_arn(arn, target)
        require(arn not in seen, "Duplicate Lambda target ARN")
        seen.add(arn)
        manifest, data = verified_build(component)
        # Retain even a manually supplied verified canonical package under its digest.
        archive = retained_zip(component, manifest["sha256"])
        if archive.exists():
            artifact_bytes(archive, manifest["sha256"])
        else:
            write_atomic(archive, data)
        previous = function_config(arn, component=component, target=target)
        record = {"arn": arn, "artifact": manifest, "previous": previous}
        if "alias" in requested:
            alias = alias_config(arn, requested["alias"])
            previous_version = function_config(arn, alias["version"], component=component, target=target)
            alias["code_sha256"] = previous_version["code_sha256"]
            if component in NORMALIZERS:
                alias["openai_secret_arn_sha256"] = previous_version["openai_secret_arn_sha256"]
            if component in REQUIRED_RUNTIME_FIELDS:
                alias["runtime_configuration_sha256"] = previous_version["runtime_configuration_sha256"]
            record["alias"] = alias
        if "alias" not in record and previous["code_sha256"] != manifest["code_sha256"]:
            # Existing direct-$LATEST integrations have no atomic alias switch.
            # Require recoverable previous bytes before authorizing that overwrite.
            previous_digest = digest_hex(previous["code_sha256"])
            previous_zip = retained_zip(component, previous_digest)
            require(previous_zip.exists(), f"Retain the previous installed ZIP with --capture-previous {component}: {previous_zip.name}")
            artifact_bytes(previous_zip, previous_digest)
        plan["releases"][component] = record
    print(json.dumps(plan, indent=2, sort_keys=True))


def reconcile_code(arn, desired, revision, data, component, target):
    with tempfile.TemporaryDirectory(prefix="recipe-lambda-") as temporary:
        archive = Path(temporary) / "approved artifact.zip"
        archive.write_bytes(data)
        try:
            aws("update-function-code", "--function-name", arn, "--zip-file", f"fileb://{archive}",
                "--revision-id", revision, mutate=True)
        except (ReleaseError, subprocess.TimeoutExpired):
            # A timeout or transport failure can mean AWS accepted the request.
            # Never resend the same write. Only verified final state counts.
            print("Lambda update response failed; reconciling without another write", file=sys.stderr)
    aws("wait", "function-updated-v2", "--function-name", arn)
    installed = function_config(arn, component=component, target=target)
    require(installed["code_sha256"] == desired, "Installed Lambda digest does not match approved ZIP")
    return installed


def promote_alias(arn, alias, version):
    try:
        aws("update-alias", "--function-name", arn, "--name", alias["name"],
            "--function-version", version, "--revision-id", alias["revision"], mutate=True)
    except (ReleaseError, subprocess.TimeoutExpired):
        print("Alias update response failed; reconciling without another write", file=sys.stderr)
    result = alias_config(arn, alias["name"])
    require(result["version"] == version, "Alias promotion could not be verified")
    return result


def verify_previous_alias(arn, alias, component, target):
    previous_version = function_config(arn, alias["version"], component=component, target=target)
    require(previous_version["code_sha256"] == alias["code_sha256"], "Previous alias version digest mismatch")
    if component in NORMALIZERS:
        require(previous_version["openai_secret_arn_sha256"] == alias.get("openai_secret_arn_sha256"),
                "Previous alias version secret reference differs from reviewed rollback")
    if component in REQUIRED_RUNTIME_FIELDS:
        require(previous_version["runtime_configuration_sha256"] == alias.get("runtime_configuration_sha256"),
                "Previous alias runtime configuration differs from reviewed rollback")


def preflight_release(component, record, target):
    arn = record["arn"]
    assert_arn(arn, target)
    artifact = record["artifact"]
    require(artifact.get("schema") == 1 and artifact.get("component") == component and
            artifact.get("architecture") == ARCHITECTURE, "Invalid reviewed artifact manifest")
    digest = artifact["sha256"]
    data = artifact_bytes(retained_zip(component, digest), digest)
    require(artifact["code_sha256"] == code_sha256(digest) and artifact["size"] == len(data),
            "Reviewed artifact metadata mismatch")
    previous = record["previous"]
    require(function_config(arn, component=component, target=target) == previous,
            "Lambda revision, digest or runtime configuration changed after release review (including normalizer secret reference)")
    if "alias" in record:
        alias = record["alias"]
        expected = {key: alias[key] for key in ("name", "revision", "version")}
        require(alias_config(arn, alias["name"]) == expected, "Lambda alias changed after release review")
        verify_previous_alias(arn, alias, component, target)
    elif previous["code_sha256"] != artifact["code_sha256"]:
        previous_digest = digest_hex(previous["code_sha256"])
        artifact_bytes(retained_zip(component, previous_digest), previous_digest)
    return data


def release_components(components, target, check_only=False):
    plan = read_json(Path(os.environ["LAMBDA_RELEASE_MANIFEST"]))
    require(plan.get("schema") == 1 and plan.get("target") == target,
            "Release manifest target does not match approved deployment identity")
    if set(components) == set(COMPONENTS):
        require(set(plan["releases"]) == set(COMPONENTS), "--all requires exactly the supported Lambda release records")
    prepared = {}
    seen = set()
    # Preflight the complete selection before making any changes.
    for component in components:
        record = plan["releases"][component]
        require(record["arn"] not in seen, "Duplicate Lambda target ARN")
        seen.add(record["arn"])
        prepared[component] = preflight_release(component, record, target)
    if check_only:
        print("Verified reviewed Lambda release selection; no changes sent")
        return
    for component, data in prepared.items():
        record = plan["releases"][component]
        # Recheck immediately before this component's write in a multi-function release.
        preflight_release(component, record, target)
        arn = record["arn"]
        desired = record["artifact"]["code_sha256"]
        installed = record["previous"]
        if installed["code_sha256"] != desired:
            installed = reconcile_code(arn, desired, installed["revision"], data, component, target)
        receipt = {"schema": 1, "target": target, "component": component, **record, "installed": installed}
        if "alias" in record:
            alias = record["alias"]
            if alias["code_sha256"] == desired:
                receipt["installed_alias"] = {key: alias[key] for key in ("name", "revision", "version")}
            else:
                # A lost publish response stops here; do not guess which version to promote.
                version = aws("publish-version", "--function-name", arn, "--code-sha256", desired,
                              "--revision-id", installed["revision"], mutate=True).get("Version", "")
                require(re.fullmatch(r"[1-9][0-9]*", version) is not None, "Missing published version")
                require(function_config(arn, version, component=component, target=target)["code_sha256"] == desired,
                        "Published Lambda version digest mismatch")
                receipt["installed_alias"] = promote_alias(arn, alias, version)
        previous_revision = sha256(record["previous"]["revision"].encode())[:16]
        receipt_path = DIST / "receipts" / f"{component}-{record['artifact']['sha256']}-{previous_revision}.json"
        write_json(receipt_path, receipt)
        print(f"Verified deployment of {component}; receipt: {receipt_path}")


def rollback_component(component, target):
    receipt = read_json(Path(os.environ["LAMBDA_RELEASE_RECEIPT"]))
    require(receipt.get("schema") == 1 and receipt.get("target") == target and receipt.get("component") == component,
            "Rollback receipt does not match the approved component and identity")
    arn = receipt["arn"]
    assert_arn(arn, target)
    if "installed_alias" in receipt:
        installed_alias = receipt["installed_alias"]
        require(alias_config(arn, installed_alias["name"]) == installed_alias, "Alias changed after release")
        previous = receipt["alias"]
        require(previous["name"] == installed_alias["name"], "Rollback alias mismatch")
        verify_previous_alias(arn, previous, component, target)
        promote_alias(arn, installed_alias, previous["version"])
    else:
        require(function_config(arn, component=component, target=target) == receipt["installed"],
                "Lambda revision or digest changed after release")
        digest = digest_hex(receipt["previous"]["code_sha256"])
        data = artifact_bytes(retained_zip(component, digest), digest)
        if receipt["installed"]["code_sha256"] != code_sha256(digest):
            reconcile_code(arn, code_sha256(digest), receipt["installed"]["revision"], data, component, target)
    print(f"Verified rollback of {component}")


def parse_release_args(args):
    if len(args) == 1 and args[0] in ("--help", "-h", "--list"):
        return args[0], []
    if args == ["--dry-run"]:
        return "--plan", list(COMPONENTS)
    if len(args) == 2 and args[0] in ("--plan", "--check", "--rollback", "--dry-run", "--capture-previous"):
        components = selected_components(args[1])
        require(args[0] not in ("--rollback", "--capture-previous") or len(components) == 1,
                "Rollback or capture requires a single component")
        return "--plan" if args[0] == "--dry-run" else args[0], components
    if len(args) == 1:
        return "promote", selected_components(args[0])
    raise ReleaseError("Invalid Lambda arguments; see --help")


def assert_deployment_identity():
    subprocess.run([
        "bash", "-c",
        'set -euo pipefail; source "$1/common.sh"; source "$1/deployment.sh"; deploy_require_target; deploy_assert_identity',
        "lambda-identity", str(ROOT / "scripts/lib"),
    ], check=True, stdout=sys.stderr, timeout=90)


def release_cli(args):
    action, components = parse_release_args(args)
    if action in ("--help", "-h"):
        print("Usage: lambda.sh [--list|--plan COMPONENT|--plan --all|--check COMPONENT|--check --all|COMPONENT|--all|--rollback COMPONENT|--capture-previous COMPONENT]")
        print("Plan using LAMBDA_TARGETS_FILE, promote using LAMBDA_RELEASE_MANIFEST, roll back using LAMBDA_RELEASE_RECEIPT.")
        return
    if action == "--list":
        print("\n".join(COMPONENTS))
        return
    assert_deployment_identity()
    target = deployment_target()
    if action == "--plan":
        plan_release(components, target)
    elif action == "--rollback":
        rollback_component(components[0], target)
    elif action == "--capture-previous":
        capture_previous(components[0], target)
    else:
        release_components(components, target, check_only=action == "--check")


def main():
    try:
        mode, *args = sys.argv[1:]
        if mode == "build":
            build_cli(args)
        elif mode == "validate-args":
            parse_release_args(args)
        elif mode == "release":
            release_cli(args)
        else:
            raise ReleaseError("Unknown CLI mode")
        return 0
    except (ReleaseError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        # Provider stderr/JSON may contain credentials or signed URLs. Only our
        # own diagnostic is displayed. Remaining failures are identified by type.
        message = str(error) if isinstance(error, ReleaseError) else f"{type(error).__name__}: inspect local inputs/provider state"
        print(f"Lambda operation failed: {message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
