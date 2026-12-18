import * as cdk from "aws-cdk-lib";
import * as path from "path";
import { physicalEnvironment } from "./lib/environment";
import { RecipeArchiveStack } from "./lib/recipe-archive-stack";

function required(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(`Missing ${name}`);
  }
  return value;
}

const environment = physicalEnvironment(required("DEPLOY_ENVIRONMENT"), process.env.DEPLOY_RESOURCE_ENVIRONMENT || undefined);
const account = required("AWS_ACCOUNT_ID");
const region = required("AWS_REGION");
const stackName = required("DEPLOY_STACK_NAME");
if (!/^\d{12}$/.test(account) || !/^[a-z]{2}(-[a-z]+)+-\d+$/.test(region) || !/^[A-Za-z][A-Za-z0-9-]{0,127}$/.test(stackName)) {
  throw new Error("Invalid AWS deployment target");
}

const app = new cdk.App();
new RecipeArchiveStack(app, "RecipeArchiveStack", {
  stackName,
  environment,
  adminEmail: required("ADMIN_EMAIL"),
  openAISecretArn: required("OPENAI_SECRET_ARN"),
  artifactDirectory: path.resolve(process.env.CDK_ARTIFACT_DIR ?? "../functions/dist"),
  env: { account, region },
  description: "RecipeArchive infrastructure stack",
});
app.synth();
