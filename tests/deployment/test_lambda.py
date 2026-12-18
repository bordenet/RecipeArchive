"""Credentialless regression tests for the actual Lambda build and release commands."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("lambda_release", ROOT / "scripts/aws/lambda-release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)
TARGET = {"account": "123456789012", "region": "us-west-2", "role": "arn:aws:iam::123456789012:role/deploy", "environment": "dev"}
ARN = "arn:aws:lambda:us-west-2:123456789012:function:exact-recipes"


def elf_bytes(content, machine=62):
    identifier = b"\x7fELF\x02\x01\x01" + bytes(9)
    # Synthetic ELF64 header; enough to exercise architecture and executable checks.
    return struct.pack("<16sHHIQQQIHHHHHH", identifier, 2, machine, 1,
                       0x400000, 64, 0, 0, 64, 56, 1, 64, 0, 0) + content


def zip_bytes(content, machine=62):
    buffer = io.BytesIO()
    entry = zipfile.ZipInfo("bootstrap")
    entry.create_system = 3
    entry.external_attr = (stat.S_IFREG | 0o755) << 16
    with zipfile.ZipFile(buffer, "w") as package:
        package.writestr(entry, elf_bytes(content, machine))
    return buffer.getvalue()


class Provider:
    def __init__(self, previous_digest, alias=False):
        self.latest = previous_digest
        self.revision = "old-revision"
        self.alias = alias
        self.alias_version = "3"
        self.alias_revision = "old-alias-revision"
        self.versions = {"3": previous_digest}
        self.calls = []
        self.writes = []
        self.deny = None
        self.ambiguous_update = False
        self.ambiguous_alias = False
        self.state = "Active"
        self.update_state = "Successful"
        self.architectures = ["x86_64"]
        self.wrong_arn = False
        self.weighted_alias = False
        self.environment_variables = {}
        self.version_environment_variables = {}

    def __call__(self, action, *argv, mutate=False):
        self.calls.append((action, argv))
        if mutate:
            self.writes.append((action, argv))
        if action == self.deny:
            raise release.ReleaseError("mock denial")

        def argument(name):
            return argv[argv.index(name) + 1]

        if action == "get-function-configuration":
            arn = argument("--function-name")
            qualifier = argument("--qualifier") if "--qualifier" in argv else None
            return {
                "FunctionArn": "other" if self.wrong_arn else arn + (":" + qualifier if qualifier else ""),
                "Architectures": self.architectures, "PackageType": "Zip", "State": self.state,
                "LastUpdateStatus": self.update_state, "RevisionId": self.revision,
                "CodeSha256": self.versions[qualifier] if qualifier else self.latest,
                "Environment": {"Variables": self.version_environment_variables.get(qualifier, self.environment_variables)},
            }
        if action == "get-function":
            return {"arn": ARN, "revision": self.revision, "code_sha256": self.latest,
                    "location": "https://example.s3.amazonaws.com/previous.zip?signature=secret"}
        if action == "update-function-code":
            if argument("--revision-id") != self.revision:
                raise release.ReleaseError("revision conflict")
            path = Path(argument("--zip-file").removeprefix("fileb://"))
            if "approved artifact.zip" != path.name:
                raise AssertionError("expected snapshotted argv-safe ZIP path")
            self.latest = release.code_sha256(release.sha256(path.read_bytes()))
            self.revision += "-updated"
            if self.ambiguous_update:
                raise release.ReleaseError("lost response")
            return {"RevisionId": self.revision}
        if action == "wait":
            if argv[0] != "function-updated-v2":
                raise AssertionError("wrong waiter")
            return None
        if action == "get-alias":
            if not self.alias:
                raise release.ReleaseError("missing alias")
            return {"AliasArn": ARN + ":live", "RevisionId": self.alias_revision,
                    "FunctionVersion": self.alias_version,
                    "RoutingConfig": {"AdditionalVersionWeights": {"2": 0.1} if self.weighted_alias else {}}}
        if action == "publish-version":
            if argument("--revision-id") != self.revision or argument("--code-sha256") != self.latest:
                raise AssertionError("missing published version preconditions")
            self.versions["4"] = self.latest
            return {"Version": "4"}
        if action == "update-alias":
            if argument("--revision-id") != self.alias_revision:
                raise release.ReleaseError("alias revision conflict")
            self.alias_version = argument("--function-version")
            self.alias_revision += "-updated"
            if self.ambiguous_alias:
                raise release.ReleaseError("lost alias response")
            return {"RevisionId": self.alias_revision}
        raise AssertionError("Unexpected operation: " + action)


class LambdaReleaseTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="lambda test ")
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        functions = self.tmp / "aws-backend/functions"
        dist = functions / "dist"
        dist.mkdir(parents=True)
        patches = mock.patch.multiple(release, ROOT=self.tmp, FUNCTIONS=functions, DIST=dist)
        patches.start()
        self.addCleanup(patches.stop)
        env = mock.patch.dict(os.environ, {
            "AWS_ACCOUNT_ID": TARGET["account"], "AWS_REGION": TARGET["region"],
            "DEPLOY_ROLE_ARN": TARGET["role"], "DEPLOY_ENVIRONMENT": TARGET["environment"],
            "LAMBDA_TARGETS_FILE": str(self.tmp / "targets.json"),
            "LAMBDA_RELEASE_MANIFEST": str(self.tmp / "reviewed.json"),
        }, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.previous_data = zip_bytes(b"previous release")
        self.previous_digest = release.sha256(self.previous_data)
        self.data = zip_bytes(b"candidate release")
        self.digest = release.sha256(self.data)
        self.build_manifest = {
            "schema": 1, "component": "recipes", "source_commit": "a" * 40,
            "architecture": "x86_64", "sha256": self.digest,
            "code_sha256": release.code_sha256(self.digest), "size": len(self.data), "go_version": "go1.25",
        }
        release.write_atomic(release.package_zip("recipes"), self.data)
        release.write_json(release.package_manifest("recipes"), self.build_manifest)
        release.write_atomic(release.retained_zip("recipes", self.previous_digest), self.previous_data)
        self.provider = Provider(release.code_sha256(self.previous_digest))
        provider_patch = mock.patch.object(release, "aws", side_effect=self.provider)
        self.provider_mock = provider_patch.start()
        self.addCleanup(provider_patch.stop)
        self.mapping = {"schema": 1, "target": TARGET, "functions": {"recipes": {"arn": ARN}}}

    def plan(self):
        release.write_json(Path(os.environ["LAMBDA_TARGETS_FILE"]), self.mapping)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            release.plan_release(["recipes"], TARGET)
        plan = json.loads(output.getvalue())
        release.write_json(Path(os.environ["LAMBDA_RELEASE_MANIFEST"]), plan)
        return plan

    def promote(self, check_only=False):
        with contextlib.redirect_stdout(io.StringIO()):
            release.release_components(["recipes"], TARGET, check_only=check_only)

    def receipt(self):
        paths = list((release.DIST / "receipts").glob("*.json"))
        self.assertEqual(len(paths), 1)
        os.environ["LAMBDA_RELEASE_RECEIPT"] = str(paths[0])
        return release.read_json(paths[0])

    def test_build_verify_rejects_stale_zip_and_metadata(self):
        release.verified_build("recipes")
        release.package_zip("recipes").write_bytes(self.previous_data)
        with self.assertRaisesRegex(release.ReleaseError, "digest mismatch"):
            release.verified_build("recipes")
        self.assertEqual(self.provider.writes, [])

    def test_bootstrap_must_be_single_executable_entry(self):
        malformed = io.BytesIO()
        with zipfile.ZipFile(malformed, "w") as archive:
            archive.writestr("../bootstrap", b"bad")
        with self.assertRaisesRegex(release.ReleaseError, "only the bootstrap"):
            release.validate_zip(malformed.getvalue())

    def test_reviewed_manifest_cannot_mask_arm64_bootstrap(self):
        data = zip_bytes(b"candidate ARM64 binary", machine=183)
        digest = release.sha256(data)
        manifest = {**self.build_manifest, "sha256": digest,
                    "code_sha256": release.code_sha256(digest), "size": len(data)}
        release.write_atomic(release.package_zip("recipes"), data)
        release.write_json(release.package_manifest("recipes"), manifest)
        with self.assertRaisesRegex(release.ReleaseError, "x86-64 ELF executable"):
            release.verified_build("recipes")
        self.assertEqual(self.provider.writes, [])

    def test_exact_target_mismatch_and_unknown_component(self):
        self.mapping["functions"]["recipes"]["arn"] = ARN.replace("123456789012", "123456789999")
        with self.assertRaisesRegex(release.ReleaseError, "exact unqualified"):
            self.plan()
        with self.assertRaisesRegex(release.ReleaseError, "Unknown Lambda component"):
            release.selected_components("recipe")
        self.assertEqual(self.provider.calls, [])

    def test_target_role_and_environment_manifest_mismatch(self):
        self.plan()
        with self.assertRaisesRegex(release.ReleaseError, "target does not match"):
            release.release_components(["recipes"], {**TARGET, "role": "other"})
        with self.assertRaisesRegex(release.ReleaseError, "target does not match"):
            release.release_components(["recipes"], {**TARGET, "environment": "prod"})
        self.assertEqual(self.provider.writes, [])

    def test_all_releases_reject_duplicate_and_missing_targets_before_write(self):
        plan = self.plan()
        plan["releases"]["backup"] = plan["releases"]["recipes"]
        release.write_json(Path(os.environ["LAMBDA_RELEASE_MANIFEST"]), plan)
        with self.assertRaisesRegex(release.ReleaseError, "Duplicate"):
            release.release_components(["recipes", "backup"], TARGET)
        with self.assertRaises(KeyError):
            release.release_components(["recipes", "health"], TARGET)
        self.assertEqual(self.provider.writes, [])

    def test_provider_denial_wrong_arn_and_architecture_fail_closed(self):
        self.provider.deny = "get-function-configuration"
        with self.assertRaisesRegex(release.ReleaseError, "denial"):
            self.plan()
        self.provider.deny = None
        self.provider.wrong_arn = True
        with self.assertRaisesRegex(release.ReleaseError, "ARN readback mismatch"):
            self.plan()
        self.provider.wrong_arn = False
        self.provider.architectures = ["arm64"]
        with self.assertRaisesRegex(release.ReleaseError, "architecture"):
            self.plan()
        self.assertEqual(self.provider.writes, [])

    def normalizer_plan(self, component, alias=False):
        manifest = {**self.build_manifest, "component": component}
        release.write_atomic(release.package_zip(component), self.data)
        release.write_json(release.package_manifest(component), manifest)
        release.write_atomic(release.retained_zip(component, self.previous_digest), self.previous_data)
        function = {"arn": ARN}
        if alias:
            function["alias"] = "live"
        mapping = {"schema": 1, "target": TARGET, "functions": {component: function}}
        release.write_json(Path(os.environ["LAMBDA_TARGETS_FILE"]), mapping)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            release.plan_release([component], TARGET)
        plan = json.loads(output.getvalue())
        release.write_json(Path(os.environ["LAMBDA_RELEASE_MANIFEST"]), plan)
        return plan, output.getvalue()

    def test_normalizer_requires_complete_operator_configured_secret_arn(self):
        for value in ("", "arn:aws:secretsmanager:us-west-2:000000000000:secret:openai-abcdef",
                      "arn:aws:secretsmanager:us-east-1:123456789012:secret:openai-abcdef",
                      "arn:aws:secretsmanager:us-west-2:123456789012:secret:openai"):
            for component in release.NORMALIZERS:
                with self.subTest(value=value, component=component), \
                     mock.patch.dict(os.environ, {"OPENAI_SECRET_ARN": value}):
                    with self.assertRaisesRegex(release.ReleaseError, "complete approved OPENAI_SECRET_ARN"):
                        self.normalizer_plan(component)
        self.assertEqual(self.provider.writes, [])

    def test_normalizer_requires_installed_secret_reference_and_no_raw_key(self):
        approved = "arn:aws:secretsmanager:us-west-2:123456789012:secret:openai-abcdef"
        with mock.patch.dict(os.environ, {"OPENAI_SECRET_ARN": approved}):
            for value in ({}, {"OPENAI_SECRET_ARN": approved + "x"},
                          {"OPENAI_SECRET_ARN": approved, "OPENAI_API_KEY": "raw-key-value"}):
                for component in release.NORMALIZERS:
                    self.provider.environment_variables = value
                    with self.subTest(component=component), self.assertRaises(release.ReleaseError) as failure:
                        self.normalizer_plan(component)
                    self.assertNotIn(approved, str(failure.exception))
                    self.assertNotIn("raw-key-value", str(failure.exception))
        self.assertEqual(self.provider.writes, [])

    def test_normalizer_reference_bound_to_plan_and_rechecked_before_promotion(self):
        approved = "arn:aws:secretsmanager:us-west-2:123456789012:secret:openai-abcdef"
        self.provider.environment_variables = {"OPENAI_SECRET_ARN": approved}
        with mock.patch.dict(os.environ, {"OPENAI_SECRET_ARN": approved}):
            for component in release.NORMALIZERS:
                plan, output = self.normalizer_plan(component)
                self.assertIn("openai_secret_arn_sha256", plan["releases"][component]["previous"])
                self.assertNotIn(approved, output)
                release.release_components([component], TARGET, check_only=True)
                self.provider.environment_variables = {"OPENAI_SECRET_ARN": approved + "x"}
                with self.assertRaisesRegex(release.ReleaseError, "secret reference"):
                    release.release_components([component], TARGET)
                self.provider.environment_variables = {"OPENAI_SECRET_ARN": approved}
        self.assertEqual(self.provider.writes, [])

    def test_normalizer_preflight_refuses_legacy_alias_versions(self):
        approved = "arn:aws:secretsmanager:us-west-2:123456789012:secret:openai-abcdef"
        self.provider.alias = True
        self.provider.environment_variables = {"OPENAI_SECRET_ARN": approved}
        with mock.patch.dict(os.environ, {"OPENAI_SECRET_ARN": approved}):
            self.provider.version_environment_variables["3"] = {"OPENAI_API_KEY": "old-raw-key"}
            with self.assertRaisesRegex(release.ReleaseError, "secret reference"):
                self.normalizer_plan("content-normalizer", alias=True)
            self.provider.version_environment_variables["3"] = self.provider.environment_variables
            self.normalizer_plan("content-normalizer", alias=True)
            self.provider.version_environment_variables["3"] = {"OPENAI_SECRET_ARN": approved, "OPENAI_API_KEY": "old-raw-key"}
            with self.assertRaisesRegex(release.ReleaseError, "raw key environment field"):
                release.release_components(["content-normalizer"], TARGET)
        self.assertEqual(self.provider.writes, [])

    def test_normalizer_rollback_refuses_legacy_published_version(self):
        approved = "arn:aws:secretsmanager:us-west-2:123456789012:secret:openai-abcdef"
        self.provider.alias = True
        self.provider.environment_variables = {"OPENAI_SECRET_ARN": approved}
        with mock.patch.dict(os.environ, {"OPENAI_SECRET_ARN": approved}):
            self.normalizer_plan("background-normalizer", alias=True)
            release.release_components(["background-normalizer"], TARGET)
            self.receipt()
            self.provider.version_environment_variables["3"] = {"OPENAI_API_KEY": "old-raw-key"}
            with self.assertRaisesRegex(release.ReleaseError, "secret reference"):
                release.rollback_component("background-normalizer", TARGET)
            self.assertEqual(self.provider.alias_version, "4")
            self.assertEqual([action for action, _ in self.provider.writes],
                             ["update-function-code", "publish-version", "update-alias"])

    def test_restored_lambdas_require_reviewed_cdk_configuration_before_code_change(self):
        for component, fields in release.REQUIRED_RUNTIME_FIELDS.items():
            with self.subTest(component=component):
                self.provider.environment_variables = {}
                with self.assertRaisesRegex(release.ReleaseError, "migrate with reviewed CDK first"):
                    self.normalizer_plan(component)
                self.provider.environment_variables = {field: "approved-" + field for field in fields}
                plan, output = self.normalizer_plan(component)
                self.assertIn("runtime_configuration_sha256", plan["releases"][component]["previous"])
                self.assertNotIn("approved-", output)
                self.provider.environment_variables[fields[0]] = "changed"
                with self.assertRaisesRegex(release.ReleaseError, "changed after release review"):
                    release.release_components([component], TARGET)
        self.assertEqual(self.provider.writes, [])

    def test_all_selection_requires_all_thirteen_source_backed_targets(self):
        self.assertEqual(len(release.selected_components("--all")), 13)
        for component in ("diagnostic-processor", "flutter-console-diagnostics", "registration-handler"):
            self.assertIn(component, release.selected_components("--all"))
            self.assertTrue((ROOT / "aws-backend/functions" / component / "main.go").is_file())
            self.assertTrue((ROOT / "aws-backend/functions" / component / "go.mod").is_file())
            ignored = subprocess.run(["git", "check-ignore", "--no-index", str(ROOT / "aws-backend/functions" / component / "main.go")], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(ignored.returncode, 1, ignored.stdout + ignored.stderr)
        self.assertIn("backup", release.selected_components("--all"))
        release.write_json(Path(os.environ["LAMBDA_TARGETS_FILE"]), self.mapping)
        with self.assertRaisesRegex(release.ReleaseError, "exactly the supported Lambda component targets"):
            release.plan_release(list(release.COMPONENTS), TARGET)
        plan = self.plan()
        with self.assertRaisesRegex(release.ReleaseError, "exactly the supported Lambda release records"):
            release.release_components(list(release.COMPONENTS), TARGET)
        self.assertEqual(self.provider.writes, [])

    def test_release_preview_checks_complete_state_without_writes(self):
        self.plan()
        self.promote(check_only=True)
        self.assertEqual(self.provider.writes, [])
        self.provider.revision = "unreviewed-revision"
        with self.assertRaisesRegex(release.ReleaseError, "changed after release review"):
            self.promote(check_only=True)

    def test_reviewed_artifact_drift_refused_before_write(self):
        self.plan()
        release.retained_zip("recipes", self.digest).write_bytes(self.previous_data)
        with self.assertRaisesRegex(release.ReleaseError, "digest mismatch"):
            self.promote()
        self.assertEqual(self.provider.writes, [])

    def test_no_previous_zip_blocks_unqualified_overwrite(self):
        release.retained_zip("recipes", self.previous_digest).unlink()
        with self.assertRaisesRegex(release.ReleaseError, "Retain the previous installed ZIP"):
            self.plan()
        self.assertEqual(self.provider.writes, [])

    def test_capture_previous_reads_exact_digest_without_provider_writes(self):
        archive = release.retained_zip("recipes", self.previous_digest)
        archive.unlink()
        release.write_json(Path(os.environ["LAMBDA_TARGETS_FILE"]), self.mapping)
        with mock.patch.object(release, "download_previous_zip", return_value=self.data):
            with self.assertRaisesRegex(release.ReleaseError, "digest mismatch"):
                release.capture_previous("recipes", TARGET)
        self.assertFalse(archive.exists())
        with mock.patch.object(release, "download_previous_zip", return_value=self.previous_data):
            release.capture_previous("recipes", TARGET)
        self.assertEqual(archive.read_bytes(), self.previous_data)
        self.assertEqual(self.provider.writes, [])
        self.plan()

    def test_capture_rejects_non_aws_and_insecure_urls_before_http(self):
        for url in ("http://example.s3.amazonaws.com/key", "https://example.com/key",
                    "https://user@example.s3.amazonaws.com/key"):
            with self.assertRaisesRegex(release.ReleaseError, "approved HTTPS"):
                release.download_previous_zip(url)

    def test_actual_entrypoint_denies_wrong_aws_identity(self):
        fake_bin = self.tmp / "fake-bin"
        fake_bin.mkdir()
        calls = self.tmp / "calls"
        aws_stub = fake_bin / "aws"
        aws_stub.write_text("#!/usr/bin/env python3\n" +
            "import json, os, sys\n" +
            "with open(os.environ['FAKE_CALLS'], 'a') as stream: stream.write(' '.join(sys.argv[1:]) + '\\n')\n" +
            "print(json.dumps({'Account':'000000000000','Arn':'arn:aws:sts::000000000000:assumed-role/deploy/session'}))\n")
        aws_stub.chmod(0o755)
        env = {"PATH": str(fake_bin) + os.pathsep + os.environ["PATH"], "FAKE_CALLS": str(calls),
               "AWS_ACCOUNT_ID": TARGET["account"], "AWS_REGION": TARGET["region"],
               "DEPLOY_ROLE_ARN": TARGET["role"], "DEPLOY_ENVIRONMENT": TARGET["environment"],
               "DEPLOY_CONFIG_FILE": str(self.tmp / "missing-config")}
        result = subprocess.run([str(ROOT / "scripts/aws/lambda.sh"), "recipes"], env=env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AWS account differs from approved target", result.stderr)
        self.assertEqual(len(calls.read_text().splitlines()), 1)
        self.assertIn("sts get-caller-identity", calls.read_text())
        self.assertNotIn("update-function-code", calls.read_text())

    def test_direct_deploy_verified_and_retained_for_rollback(self):
        self.plan()
        self.promote()
        receipt = self.receipt()
        self.assertEqual(receipt["installed"]["code_sha256"], release.code_sha256(self.digest))
        self.assertEqual([action for action, _ in self.provider.writes], ["update-function-code"])
        self.assertIn("--revision-id", self.provider.writes[0][1])
        self.assertTrue(any(action == "wait" for action, _ in self.provider.calls))
        release.rollback_component("recipes", TARGET)
        self.assertEqual(self.provider.latest, release.code_sha256(self.previous_digest))

    def test_ambiguous_write_reconciles_no_retry(self):
        self.plan()
        self.provider.ambiguous_update = True
        self.promote()
        self.assertEqual([action for action, _ in self.provider.writes], ["update-function-code"])
        self.receipt()

    def test_denied_update_cannot_report_success_or_retry(self):
        self.plan()
        self.provider.deny = "update-function-code"
        with self.assertRaisesRegex(release.ReleaseError, "digest does not match"):
            self.promote()
        self.assertEqual([action for action, _ in self.provider.writes], ["update-function-code"])
        self.assertFalse((release.DIST / "receipts").exists())

    def test_wait_denied_after_write_fails_closed_without_success_receipt(self):
        self.plan()
        self.provider.deny = "wait"
        with self.assertRaisesRegex(release.ReleaseError, "denial"):
            self.promote()
        self.assertFalse((release.DIST / "receipts").exists())

    def test_alias_promote_and_rollback_exact_versions(self):
        self.provider.alias = True
        self.mapping["functions"]["recipes"]["alias"] = "live"
        self.plan()
        self.provider.ambiguous_alias = True
        self.promote()
        receipt = self.receipt()
        self.assertEqual(receipt["installed_alias"]["version"], "4")
        self.assertEqual([action for action, _ in self.provider.writes],
                         ["update-function-code", "publish-version", "update-alias"])
        release.rollback_component("recipes", TARGET)
        self.assertEqual(self.provider.alias_version, "3")
        self.assertEqual(self.provider.writes[-1][0], "update-alias")

    def test_weighted_alias_rejected_before_write(self):
        self.provider.alias = True
        self.provider.weighted_alias = True
        self.mapping["functions"]["recipes"]["alias"] = "live"
        with self.assertRaisesRegex(release.ReleaseError, "Weighted aliases"):
            self.plan()
        self.assertEqual(self.provider.writes, [])

    def test_publish_failure_does_not_change_alias(self):
        self.provider.alias = True
        self.mapping["functions"]["recipes"]["alias"] = "live"
        self.plan()
        self.provider.deny = "publish-version"
        with self.assertRaisesRegex(release.ReleaseError, "denial"):
            self.promote()
        self.assertEqual(self.provider.alias_version, "3")
        self.assertEqual([action for action, _ in self.provider.writes], ["update-function-code", "publish-version"])
        self.assertFalse((release.DIST / "receipts").exists())

    def test_rollback_denies_concurrent_changes(self):
        self.plan()
        self.promote()
        self.receipt()
        self.provider.revision = "third-party-revision"
        with self.assertRaisesRegex(release.ReleaseError, "changed after release"):
            release.rollback_component("recipes", TARGET)
        self.assertEqual(len(self.provider.writes), 1)

    def test_go_build_uses_entire_clean_module_without_operator_credentials(self):
        backup = release.FUNCTIONS / "backup"
        backup.mkdir()
        (backup / "main.go").write_text("package main\nfunc main() { helper() }\n")
        (backup / "helper.go").write_text("package main\nfunc helper() {}\n")
        (backup / "go.mod").write_text("module backup\ngo 1.25\n")
        with mock.patch.object(release, "clean_source_commit", return_value="b" * 40), \
             mock.patch.object(release.subprocess, "check_output", return_value="go version go1.25.0 linux/amd64"), \
             mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "fake-secret", "SSH_AUTH_SOCK": "fake-socket"}), \
             mock.patch.object(release.subprocess, "run") as run:
            def builder(argv, **kwargs):
                self.assertEqual(argv[-1], ".")
                self.assertIn("-mod=readonly", argv)
                self.assertEqual(kwargs["cwd"], backup)
                self.assertNotIn("AWS_SECRET_ACCESS_KEY", kwargs["env"])
                self.assertNotIn("SSH_AUTH_SOCK", kwargs["env"])
                self.assertNotEqual(kwargs["env"]["HOME"], os.environ.get("HOME"))
                self.assertEqual(kwargs["env"]["GOARCH"], "amd64")
                Path(argv[argv.index("-o") + 1]).write_bytes(elf_bytes(b"compiled entire module"))
            run.side_effect = builder
            release.build_component("backup")
        manifest, data = release.verified_build("backup")
        self.assertEqual(data, release.retained_zip("backup", manifest["sha256"]).read_bytes())
        self.assertFalse((backup / "bootstrap").exists())
        release.build_cli(["--clean"])
        self.assertTrue(release.retained_zip("backup", manifest["sha256"]).is_file())

    def test_entrypoints_help_list_and_invalid_args_are_credentialless(self):
        for script in ("lambda.sh", "build-packages.sh", "multi-tenant.sh"):
            result = subprocess.run([str(ROOT / "scripts/aws" / script), "--help"],
                                    env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([str(ROOT / "scripts/aws/lambda.sh"), "--list"],
                                env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("backup", result.stdout.splitlines())
        self.assertNotIn("local-server", result.stdout.splitlines())
        result = subprocess.run([str(ROOT / "scripts/aws/lambda.sh"), "recipe"],
                                env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown Lambda component", result.stderr)
        result = subprocess.run([str(ROOT / "scripts/aws/multi-tenant.sh"), "dev"],
                                env={"PATH": os.environ["PATH"]}, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Select reviewed Lambda artifacts individually", result.stderr)


if __name__ == "__main__":
    unittest.main()
