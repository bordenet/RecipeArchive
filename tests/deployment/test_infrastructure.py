"""Offline, command-boundary regression tests for the infrastructure entry point."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "123456789012"
REGION = "us-west-2"
STACK = "RecipeArchiveStack"
STACK_ARN = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{STACK}/fixture"
CHANGE_SET = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:changeSet/reviewed/a1b2-c3d4"
BUCKET = "recipearchive-storage-production-123456789012"
SECRET_ARN = f"arn:aws:secretsmanager:{REGION}:{ACCOUNT}:secret:openai-Abc123"
ASSET_KEY = "a" * 64 + ".zip"
ASSET_BYTES = b"reviewed mock ZIP"
CODE_DIGEST = base64.b64encode(hashlib.sha256(ASSET_BYTES).digest()).decode()
TEMPLATE = {"Resources": {
    "PrimaryBucket": {"Type": "AWS::S3::Bucket", "Properties": {"BucketName": BUCKET}},
    "Diagnostics": {"Type": "AWS::Lambda::Function", "Properties": {
        "MemorySize": 128, "ReservedConcurrentExecutions": 5, "Code": {"S3Key": ASSET_KEY}, "Environment": {"Variables": {"OPENAI_SECRET_ARN": SECRET_ARN}},
    }},
    "LogGroup": {"Type": "AWS::Logs::LogGroup", "Properties": {"RetentionInDays": 14}},
}}
MOCK_AWS = '''
import json, os, pathlib, sys
root = pathlib.Path(__file__).resolve().parent.parent
cfg = json.loads((root / "config.json").read_text())
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] != ["--region", cfg["region"]]: sys.exit(21)
service, operation = args[2:4]
key = service + "/" + operation
if cfg.get("deny") == key: sys.exit(253)
replies = cfg["replies"]
if key not in replies: sys.exit(22)
print(json.dumps(replies[key]))
'''


def write_executable(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    path.chmod(0o755)


class InfrastructureDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / ".git").mkdir()
        for relative in ("scripts/lib/common.sh", "scripts/lib/deployment.sh", "scripts/aws/deploy-infrastructure.sh"):
            dest = self.root / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, dest)
        self.infra = self.root / "aws-backend/infrastructure"
        self.assembly = self.infra / "cdk.out"
        self.assembly.mkdir(parents=True)
        self.template = self.assembly / "RecipeArchiveStack.template.json"
        self.template.write_text(json.dumps(TEMPLATE))
        (self.assembly / f"asset.{ASSET_KEY}").write_bytes(ASSET_BYTES)
        (self.assembly / "manifest.json").write_text(json.dumps({"artifacts": {"RecipeArchiveStack": {
            "environment": f"aws://{ACCOUNT}/{REGION}", "properties": {"stackName": STACK},
        }}}))
        self.digest = hashlib.sha256()
        for file in sorted(self.assembly.iterdir()):
            self.digest.update(file.name.encode() + b"\0")
            self.digest.update(hashlib.sha256(file.read_bytes()).digest())
        self.bin = self.root / "bin"
        write_executable(self.bin / "aws", f"#!{sys.executable}\n" + MOCK_AWS)
        write_executable(self.infra / "node_modules/.bin/cdk", "#!/bin/sh\nexit 0\n")
        write_executable(self.root / "scripts/aws/build-packages.sh", "#!/bin/sh\nexit 0\n")
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.root),
                    "AWS_ACCOUNT_ID": ACCOUNT, "AWS_REGION": REGION, "DEPLOY_ENVIRONMENT": "prod",
                    "DEPLOY_ROLE_ARN": f"arn:aws:iam::{ACCOUNT}:role/RecipeDeploy", "DEPLOY_STACK_NAME": STACK,
                    "OPENAI_SECRET_ARN": SECRET_ARN,
                    "ADMIN_EMAIL": "admin@example.com", "DEPLOY_ASSEMBLY_SHA256": self.digest.hexdigest()}
        self.replies = {
            "sts/get-caller-identity": {"Account": ACCOUNT,
                "Arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/RecipeDeploy/session"},
            "cloudformation/describe-stacks": {"Stacks": [{"StackName": STACK, "StackId": STACK_ARN,
                "StackStatus": "UPDATE_COMPLETE"}]},
            "cloudformation/get-template": {"TemplateBody": TEMPLATE},
            "cloudformation/list-stack-resources": {"StackResourceSummaries": [
                {"LogicalResourceId": "PrimaryBucket", "ResourceType": "AWS::S3::Bucket",
                 "PhysicalResourceId": BUCKET, "ResourceStatus": "CREATE_COMPLETE"},
                {"LogicalResourceId": "Diagnostics", "ResourceType": "AWS::Lambda::Function",
                 "PhysicalResourceId": "exact-function", "ResourceStatus": "UPDATE_COMPLETE"},
                {"LogicalResourceId": "LogGroup", "ResourceType": "AWS::Logs::LogGroup",
                 "PhysicalResourceId": "exact-log", "ResourceStatus": "CREATE_COMPLETE"},
            ]},
            "lambda/get-function-configuration": {"FunctionArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:exact-function",
                "State": "Active", "LastUpdateStatus": "Successful", "MemorySize": 128, "CodeSha256": CODE_DIGEST, "Architectures": ["x86_64"], "Environment": {"Variables": {"OPENAI_SECRET_ARN": SECRET_ARN}}},
            "lambda/get-function-concurrency": {"ReservedConcurrentExecutions": 5},
            "logs/describe-log-groups": {"logGroups": [{"logGroupName": "exact-log", "retentionInDays": 14}]},
            "s3api/get-bucket-versioning": {"Status": "Enabled"},
            "s3api/get-bucket-lifecycle-configuration": {"Rules": [
                {"ID": "archive-old-files", "Status": "Enabled", "Expiration": {"Days": 2555}},
                {"ID": "archive-old-versions", "Status": "Enabled", "NoncurrentVersionExpiration": {"NoncurrentDays": 365}, "NoncurrentVersionTransitions": [{"StorageClass": "GLACIER", "NoncurrentDays": 30}]},
                {"ID": "delete-incomplete-uploads", "Status": "Enabled", "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}},
                {"ID": "transition-to-glacier", "Status": "Enabled", "Transitions": [
                    {"Days": 90, "StorageClass": "GLACIER"}, {"Days": 365, "StorageClass": "DEEP_ARCHIVE"},]},
            ]},
            "cloudformation/execute-change-set": {},
            "cloudformation/wait": {},
            "cloudformation/describe-change-set": {"ChangeSetId": CHANGE_SET, "StackName": STACK,
                "StackId": STACK_ARN, "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE",
                "Changes": [{"Type": "Resource", "ResourceChange": {"Action": "Modify", "Replacement": "False",
                    "ResourceType": "AWS::S3::Bucket"}}]},
        }

    def invoke(self, *args, denied=None):
        (self.root / "config.json").write_text(json.dumps({"region": REGION, "replies": self.replies, "deny": denied}))
        return subprocess.run([str(self.root / "scripts/aws/deploy-infrastructure.sh"), *args],
                              env=self.env, text=True, capture_output=True, cwd=self.root, timeout=20)

    def calls(self):
        log = self.root / "calls.jsonl"
        return [json.loads(line)[2:4] for line in log.read_text().splitlines()] if log.exists() else []

    def assert_failed(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Deployment verification passed", result.stdout)

    def test_help_is_offline(self):
        self.env.clear()
        self.env["PATH"] = os.environ["PATH"]
        result = self.invoke("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [])

    def test_wrong_account_denies_before_resource_reads(self):
        self.replies["sts/get-caller-identity"]["Account"] = "999999999999"
        self.assert_failed(self.invoke("--apply", CHANGE_SET))
        self.assertEqual(self.calls(), [["sts", "get-caller-identity"]])

    def test_wrong_role_denies_before_resource_reads(self):
        self.replies["sts/get-caller-identity"]["Arn"] = f"arn:aws:sts::{ACCOUNT}:assumed-role/OtherRole/session"
        self.assert_failed(self.invoke("--apply", CHANGE_SET))
        self.assertEqual(self.calls(), [["sts", "get-caller-identity"]])

    def test_unknown_environment_and_wrong_secret_fail_without_aws(self):
        self.env["DEPLOY_ENVIRONMENT"] = "production-typo"
        self.assert_failed(self.invoke("--verify"))
        self.assertEqual(self.calls(), [])
        self.env["DEPLOY_ENVIRONMENT"] = "prod"
        self.env["OPENAI_SECRET_ARN"] = "raw-secret-value"
        self.assert_failed(self.invoke("--verify"))
        self.assertEqual(self.calls(), [])

    def test_changed_assembly_refuses_before_stack_read(self):
        self.template.write_text("{}")
        self.assert_failed(self.invoke("--apply", CHANGE_SET))
        self.assertEqual(self.calls(), [["sts", "get-caller-identity"]])

    def test_destructive_change_set_is_not_executed(self):
        self.replies["cloudformation/describe-change-set"]["Changes"][0]["ResourceChange"]["Replacement"] = "True"
        self.assert_failed(self.invoke("--apply", CHANGE_SET))
        self.assertNotIn(["cloudformation", "execute-change-set"], self.calls())

    def test_apply_requires_backup_review_before_existing_stack_write(self):
        self.assert_failed(self.invoke("--apply", CHANGE_SET))
        self.assertNotIn(["cloudformation", "execute-change-set"], self.calls())

    def test_apply_executes_reviewed_change_set_once_and_verifies(self):
        self.env["DEPLOY_STORAGE_BACKUP_REVIEWED"] = CHANGE_SET
        result = self.invoke("--apply", CHANGE_SET)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls().count(["cloudformation", "execute-change-set"]), 1)
        self.assertIn("Deployment verification passed", result.stdout)

    def test_failed_plan_response_does_not_report_success(self):
        self.replies["cloudformation/describe-change-set"]["Status"] = "FAILED"
        self.assert_failed(self.invoke("--plan", "reviewed"))
        self.assertNotIn(["cloudformation", "execute-change-set"], self.calls())

    def test_denied_lookup_fails_verification(self):
        self.assert_failed(self.invoke("--verify", denied="cloudformation/list-stack-resources"))

    def test_missing_resource_fails_verification(self):
        self.replies["cloudformation/list-stack-resources"]["StackResourceSummaries"].pop()
        self.assert_failed(self.invoke("--verify"))

    def test_configuration_mismatch_fails_verification(self):
        self.replies["lambda/get-function-configuration"]["MemorySize"] = 256
        self.assert_failed(self.invoke("--verify"))

    def test_runtime_secret_mismatch_fails_verification(self):
        self.replies["lambda/get-function-configuration"]["Environment"]["Variables"]["OPENAI_API_KEY"] = "synthetic"
        self.assert_failed(self.invoke("--verify"))

    def test_code_digest_mismatch_fails_verification(self):
        self.replies["lambda/get-function-configuration"]["CodeSha256"] = "foreign"
        self.assert_failed(self.invoke("--verify"))

    def test_architecture_mismatch_fails_verification(self):
        self.replies["lambda/get-function-configuration"]["Architectures"] = ["arm64"]
        self.assert_failed(self.invoke("--verify"))

    def test_log_retention_mismatch_fails_verification(self):
        self.replies["logs/describe-log-groups"]["logGroups"][0]["retentionInDays"] = 7
        self.assert_failed(self.invoke("--verify"))

    def test_retention_mismatch_fails_verification(self):
        self.replies["s3api/get-bucket-versioning"]["Status"] = "Suspended"
        self.assert_failed(self.invoke("--verify"))

    def test_exact_target_and_provider_evidence_pass(self):
        result = self.invoke("--verify")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Deployment verification passed", result.stdout)
        self.assertIn(["lambda", "get-function-concurrency"], self.calls())
        self.assertIn(["s3api", "get-bucket-lifecycle-configuration"], self.calls())

    def test_prepare_requires_reviewed_zips_before_dependencies(self):
        write_executable(self.root / "scripts/aws/build-packages.sh", "#!/bin/sh\nexit 1\n")
        self.assert_failed(self.invoke("--prepare"))
        self.assertEqual(self.calls(), [])

    def test_prepare_install_and_synthesis_do_not_inherit_credentials(self):
        guard = "#!/bin/sh\n[ -z \"${AWS_ACCESS_KEY_ID-}${AWS_SECRET_ACCESS_KEY-}${AWS_PROFILE-}${OPENAI_API_KEY-}\" ] || exit 19\n"
        write_executable(self.root / "scripts/aws/build-packages.sh", guard + "exit 0\n")
        write_executable(self.bin / "npm", guard + 'case "$1" in ci|run) exit 0;; *) exit 20;; esac\n')
        write_executable(self.infra / "node_modules/.bin/cdk", guard + 'test "$AWS_EC2_METADATA_DISABLED" = true\n')
        self.env.update({"AWS_ACCESS_KEY_ID": "synthetic", "AWS_SECRET_ACCESS_KEY": "synthetic",
                         "AWS_PROFILE": "synthetic", "OPENAI_API_KEY": "synthetic"})
        result = self.invoke("--prepare")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("DEPLOY_ASSEMBLY_SHA256=", result.stdout)
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
