const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");
const { spawnSync } = require("node:child_process");
const cdk = require("aws-cdk-lib");
const { Template } = require("aws-cdk-lib/assertions");
const { RecipeArchiveStack } = require("../build/lib/recipe-archive-stack");
const { physicalEnvironment } = require("../build/lib/environment");

const components = [
  "analytics-aggregator", "background-normalizer", "backup", "content-normalizer",
  "diagnostics-mobile-share", "diagnostics", "health", "image-upload", "invitation-manager-s3",
  "recipes", "flutter-console-diagnostics", "diagnostic-processor", "registration-handler",
];
const account = "123456789012";
const region = "us-west-2";
const secretArn = `arn:aws:secretsmanager:${region}:${account}:secret:recipearchive/openai-test-Abc123`;

function fixtureAssets(directory) {
  for (const component of components) {
    const bytes = Buffer.from(`fixture:${component}`);
    const digest = crypto.createHash("sha256").update(bytes).digest();
    fs.writeFileSync(path.join(directory, `${component}-package.zip`), bytes);
    fs.writeFileSync(path.join(directory, `${component}-package.json`), JSON.stringify({
      schema: 1, component, architecture: "x86_64", source_commit: "a".repeat(40),
      go_version: "go1.25", size: bytes.length, sha256: digest.toString("hex"),
      code_sha256: digest.toString("base64"),
    }));
  }
}

function synthesized(environment, corrupt = false) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "recipearchive-assets-"));
  try {
    fixtureAssets(directory);
    if (corrupt) fs.writeFileSync(path.join(directory, "health-package.zip"), "altered");
    const app = new cdk.App({ outdir: path.join(directory, "assembly") });
    const stack = new RecipeArchiveStack(app, "RecipeArchiveStack", {
      environment,
      adminEmail: "admin@example.com",
      env: { account, region },
      openAISecretArn: secretArn,
      artifactDirectory: directory,
    });
    return Template.fromStack(stack).toJSON();
  } finally {
    fs.rmSync(directory, { force: true, recursive: true });
  }
}

function storage(template) {
  return Object.values(template.Resources).find((resource) =>
    resource.Type === "AWS::S3::Bucket" && resource.Properties.BucketName.startsWith("recipearchive-storage-"));
}

test("production alias preserves historical bucket names and retention policy", () => {
  const template = synthesized("production");
  const bucket = storage(template);
  assert.equal(bucket.Properties.BucketName, `recipearchive-storage-production-${account}`);
  assert.equal(bucket.DeletionPolicy, "Retain");
  assert.equal(bucket.UpdateReplacePolicy, "Retain");
  assert.equal(bucket.Properties.VersioningConfiguration.Status, "Enabled");
  assert.equal(bucket.Properties.LifecycleConfiguration.Rules.some((rule) => rule.ExpirationInDays === 14), false);
  assert.equal(bucket.Properties.LifecycleConfiguration.Rules.some((rule) => rule.ExpirationInDays === 2555), true);
  const prod = storage(synthesized("prod"));
  assert.equal(prod.Properties.BucketName, `recipearchive-storage-prod-${account}`);
  assert.equal(prod.DeletionPolicy, "Retain");
  assert.equal(physicalEnvironment("prod"), "production");
  assert.equal(physicalEnvironment("prod", "prod"), "prod");
  assert.throws(() => physicalEnvironment("prod", "dev"));
});

test("development lifecycle expires test data and rejects unknown environment", () => {
  const bucket = storage(synthesized("dev"));
  assert.equal(bucket.Properties.BucketName, `recipearchive-storage-dev-${account}`);
  assert.equal(bucket.DeletionPolicy, "Delete");
  assert.equal(bucket.Properties.VersioningConfiguration, undefined);
  assert.equal(bucket.Properties.LifecycleConfiguration.Rules.some((rule) => rule.ExpirationInDays === 14), true);
  assert.throws(() => synthesized("typo"), /environment/i);
});

test("normalizer templates only store the secret reference and scoped runtime permission", () => {
  const template = synthesized("production");
  const text = JSON.stringify(template);
  assert.equal(text.includes("OPENAI_API_KEY"), false);
  const lambdas = Object.values(template.Resources).filter((r) => r.Type === "AWS::Lambda::Function");
  const normalizers = lambdas.filter((r) => r.Properties.Environment?.Variables?.OPENAI_SECRET_ARN);
  assert.equal(normalizers.length, 2);
  assert.ok(normalizers.every((r) => r.Properties.Environment.Variables.OPENAI_SECRET_ARN === secretArn));
  assert.ok(normalizers.every((r) => r.Properties.Role["Fn::GetAtt"][0].startsWith("NormalizerSecretRole")));
  assert.equal(lambdas.length, 13);
  assert.ok(text.includes("secretsmanager:GetSecretValue"));
  assert.ok(text.includes(secretArn));
});


test("synthesis rejects changed or unreviewed ZIP bytes", () => {
  assert.throws(() => synthesized("production", true), /artifact manifest mismatch: health/);
});

test("tracked app and pinned CDK CLI synthesize the actual cloud assembly", () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "recipearchive-cli-"));
  try {
    fixtureAssets(directory);
    const output = path.join(directory, "assembly");
    const result = spawnSync(path.resolve("node_modules/.bin/cdk"),
      ["synth", "RecipeArchiveStack", "--no-lookups", "--output", output, "--quiet"], {
        env: { HOME: directory, PATH: process.env.PATH, AWS_EC2_METADATA_DISABLED: "true",
          AWS_ACCOUNT_ID: account, AWS_REGION: region, DEPLOY_ENVIRONMENT: "prod",
          DEPLOY_STACK_NAME: "FixtureExistingStack", OPENAI_SECRET_ARN: secretArn,
          ADMIN_EMAIL: "admin@example.com", CDK_ARTIFACT_DIR: directory,
        }, encoding: "utf8", timeout: 60000,
      });
    assert.equal(result.status, 0, result.stdout + result.stderr);
    const manifest = JSON.parse(fs.readFileSync(path.join(output, "manifest.json"), "utf8"));
    assert.equal(manifest.artifacts.RecipeArchiveStack.properties.stackName, "FixtureExistingStack");
    assert.equal(manifest.artifacts.RecipeArchiveStack.environment, `aws://${account}/${region}`);
  } finally {
    fs.rmSync(directory, { force: true, recursive: true });
  }
});

test("restored diagnostic and registration functions receive the required configuration", () => {
  const template = synthesized("prod");
  function environment(logicalPrefix) {
    const match = Object.entries(template.Resources).find(([key, resource]) =>
      key.startsWith(logicalPrefix) && resource.Type === "AWS::Lambda::Function");
    assert.ok(match, logicalPrefix);
    return match[1].Properties.Environment.Variables;
  }
  assert.ok(environment("FlutterConsoleDiagnosticsFunction").S3_STORAGE_BUCKET);
  assert.equal(environment("DiagnosticProcessorFunction").ADMIN_EMAIL, "admin@example.com");
  assert.ok(environment("DiagnosticProcessorFunction").S3_FAILED_PARSING_BUCKET);
  assert.deepEqual(environment("RegistrationHandlerFunction").S3_RECIPE_STORAGE_BUCKET,
    environment("InvitationManagerFunction").S3_RECIPE_STORAGE_BUCKET);
  assert.ok(environment("RegistrationHandlerFunction").COGNITO_USER_POOL_ID);
});
