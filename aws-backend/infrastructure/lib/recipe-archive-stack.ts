import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as apigateway from "aws-cdk-lib/aws-apigateway";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as logs from "aws-cdk-lib/aws-logs";
import * as sns from "aws-cdk-lib/aws-sns";
import * as snsSubscriptions from "aws-cdk-lib/aws-sns-subscriptions";
import * as budgets from "aws-cdk-lib/aws-budgets";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as lambdaEventSources from "aws-cdk-lib/aws-lambda-event-sources";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as path from "path";
import * as fs from "fs";
import * as crypto from "crypto";
import { canonicalEnvironment } from "./environment";

export interface RecipeArchiveStackProps extends cdk.StackProps {
  environment: string;
  adminEmail: string;
  openAISecretArn: string;
  artifactDirectory: string;
}

export class RecipeArchiveStack extends cdk.Stack {
  public readonly userPool: cognito.UserPool;
  public readonly userPoolClient: cognito.UserPoolClient;
  public readonly storageBucket: s3.Bucket;
  public readonly tempBucket: s3.Bucket;
  public readonly failedParsingBucket: s3.Bucket;
  public readonly api: apigateway.RestApi;
  public readonly billingAlertTopic: sns.Topic;

  // Shared resources for singleton pattern
  private readonly lambdaRole: iam.Role;
  private readonly normalizerRole: iam.Role;
  private readonly openAISecretArn: string;
  private readonly artifactDirectory: string;
  private readonly recipeNormalizationQueue: sqs.Queue;
  private readonly stackEnvironment: string;
  private readonly adminEmail: string;

  // Singleton Lambda function instances
  private _healthFunction: lambda.Function | undefined;
  private _recipesFunction: lambda.Function | undefined;
  private _imageUploadFunction: lambda.Function | undefined;
  private _diagnosticsFunction: lambda.Function | undefined;
  private _flutterConsoleDiagnosticsFunction: lambda.Function | undefined;
  private _contentNormalizerFunction: lambda.Function | undefined;
  private _backgroundNormalizerFunction: lambda.Function | undefined;
  private _diagnosticProcessorFunction: lambda.Function | undefined;
  private _invitationManagerFunction: lambda.Function | undefined;
  private _registrationHandlerFunction: lambda.Function | undefined;
  private _analyticsFunction: lambda.Function | undefined;
  private _backupFunction: lambda.Function | undefined;
  private _diagnosticsMobileShareFunction: lambda.Function | undefined;

  constructor(scope: Construct, id: string, props: RecipeArchiveStackProps) {
    super(scope, id, props);

    const production = canonicalEnvironment(props.environment) === "prod";
    const secretPrefix = `arn:aws:secretsmanager:${this.region}:${this.account}:secret:`;
    // Explicit account and Region are required before synthesis. Secret resource IDs
    // must be complete ARNs in the selected account, not wildcards or raw values.
    if (!props.openAISecretArn.startsWith(secretPrefix) ||
        !/:[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}$/.test(props.openAISecretArn)) {
      throw new Error("OpenAI secret must be a complete ARN in the deployment account and Region");
    }
    this.openAISecretArn = props.openAISecretArn;
    this.artifactDirectory = props.artifactDirectory;

    // Store environment for singleton methods
    this.stackEnvironment = props.environment;
    this.adminEmail = props.adminEmail;

    // Cognito User Pool for Authentication
    this.userPool = new cognito.UserPool(this, "RecipeArchiveUserPool", {
      userPoolName: `recipeArchive-users-${props.environment}`,
      selfSignUpEnabled: true,
      signInAliases: {
        email: true,
      },
      autoVerify: {
        email: true,
      },
      standardAttributes: {
        email: {
          required: true,
          mutable: true,
        },
        givenName: {
          required: false,
          mutable: true,
        },
        familyName: {
          required: false,
          mutable: true,
        },
      },
      passwordPolicy: {
        minLength: 8,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: false,
      },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      removalPolicy:
        production
          ? cdk.RemovalPolicy.RETAIN
          : cdk.RemovalPolicy.DESTROY,
    });

    // Cognito User Pool Client
    this.userPoolClient = new cognito.UserPoolClient(
      this,
      "RecipeArchiveUserPoolClient",
      {
        userPool: this.userPool,
        userPoolClientName: `recipeArchive-client-${props.environment}`,
        generateSecret: false, // Public client for browser/mobile apps
        authFlows: {
          userPassword: true,
          userSrp: true,
          custom: false,
          adminUserPassword: false,
        },
        oAuth: {
          flows: {
            authorizationCodeGrant: true,
          },
          scopes: [
            cognito.OAuthScope.OPENID,
            cognito.OAuthScope.EMAIL,
            cognito.OAuthScope.PROFILE,
          ],
        },
        accessTokenValidity: cdk.Duration.hours(1),
        idTokenValidity: cdk.Duration.hours(1),
        refreshTokenValidity: cdk.Duration.days(30),
        enableTokenRevocation: true,
      }
    );

    // S3 Buckets with Environment-Specific Retention Policies

    // Primary Storage Bucket for Recipe Photos and Documents
    this.storageBucket = new s3.Bucket(this, "RecipeArchiveStorage", {
      bucketName: `recipearchive-storage-${props.environment}-${this.account}`,
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: new s3.BlockPublicAccess({
        blockPublicAcls: true,
        ignorePublicAcls: true,
        blockPublicPolicy: false, // Allow bucket policies
        restrictPublicBuckets: false, // Allow public read access via bucket policy
      }),
      versioned: production,
      lifecycleRules: [
        {
          id: "delete-incomplete-uploads",
          abortIncompleteMultipartUploadAfter: cdk.Duration.days(1),
        },
        // Environment-specific retention policies
        ...(production
          ? [
              {
                id: "transition-to-glacier",
                transitions: [
                  {
                    storageClass: s3.StorageClass.GLACIER,
                    transitionAfter: cdk.Duration.days(90), // Archive after 90 days
                  },
                  {
                    storageClass: s3.StorageClass.DEEP_ARCHIVE,
                    transitionAfter: cdk.Duration.days(365), // Deep archive after 1 year
                  },
                ],
              },
              {
                id: "archive-old-files",
                expiration: cdk.Duration.days(2555), // 7 years for production
              },
              {
                id: "archive-old-versions",
                noncurrentVersionExpiration: cdk.Duration.days(365),
                noncurrentVersionTransitions: [
                  {
                    storageClass: s3.StorageClass.GLACIER,
                    transitionAfter: cdk.Duration.days(30), // Old versions to Glacier after 30 days
                  },
                ],
              },
            ]
          : [
              {
                // STRICT 14-DAY RETENTION FOR PRE-PROD TESTING
                id: "delete-test-data",
                expiration: cdk.Duration.days(14),
                enabled: true,
              },
            ]),
      ],
      removalPolicy:
        production
          ? cdk.RemovalPolicy.RETAIN
          : cdk.RemovalPolicy.DESTROY,
    });

    // Add bucket policy to allow public read access to recipe images
    this.storageBucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "PublicReadGetObject",
        effect: iam.Effect.ALLOW,
        principals: [new iam.AnyPrincipal()],
        actions: ["s3:GetObject"],
        resources: [`${this.storageBucket.bucketArn}/recipe-images/*`],
      })
    );

    // Temporary/Processing Bucket with Ultra-Short Retention
    this.tempBucket = new s3.Bucket(this, "RecipeArchiveTemp", {
      bucketName: `recipearchive-temp-${props.environment}-${this.account}`,
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      versioned: false, // Never version temporary files
      lifecycleRules: [
        {
          id: "delete-temp-files",
          expiration: cdk.Duration.days(production ? 7 : 1),
          abortIncompleteMultipartUploadAfter: cdk.Duration.days(1), // Fixed: use days instead of hours
        },
      ],
      removalPolicy: cdk.RemovalPolicy.DESTROY, // Always destroy temp bucket
    });

    // Failed Parsing HTML Storage Bucket with Size and Time Limits
    this.failedParsingBucket = new s3.Bucket(
      this,
      "RecipeArchiveFailedParsing",
      {
        bucketName: `recipearchive-failed-parsing-${props.environment}-${this.account}`,
        encryption: s3.BucketEncryption.S3_MANAGED,
        blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
        versioned: false, // No versioning needed for failed parsing data
        lifecycleRules: [
          {
            id: "delete-failed-parsing-data",
            expiration: cdk.Duration.days(2), // Auto-purge after 48 hours
            abortIncompleteMultipartUploadAfter: cdk.Duration.days(1),
          },
        ],
        // Bucket notification to monitor size (will be handled by CloudWatch metrics)
        removalPolicy: cdk.RemovalPolicy.DESTROY, // Always safe to destroy failed parsing data
      }
    );

    // IAM Role for Lambda Functions (shared across all Lambda functions)
    this.lambdaRole = new iam.Role(this, "RecipeArchiveLambdaRole", {
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      managedPolicies: [
        iam.ManagedPolicy.fromAwsManagedPolicyName(
          "service-role/AWSLambdaBasicExecutionRole"
        ),
      ],
      inlinePolicies: {
        S3Access: new iam.PolicyDocument({
          statements: [
            new iam.PolicyStatement({
              effect: iam.Effect.ALLOW,
              actions: [
                "s3:GetObject",
                "s3:PutObject",
                "s3:DeleteObject",
                "s3:GetObjectUrl",
                "s3:PutObjectAcl", // For public image uploads
              ],
              resources: [
                `${this.storageBucket.bucketArn}/*`,
                `${this.tempBucket.bucketArn}/*`,
                `${this.failedParsingBucket.bucketArn}/*`,
              ],
            }),
            new iam.PolicyStatement({
              effect: iam.Effect.ALLOW,
              actions: ["s3:ListBucket"],
              resources: [
                this.storageBucket.bucketArn,
                this.tempBucket.bucketArn,
                this.failedParsingBucket.bucketArn,
              ],
            }),
            new iam.PolicyStatement({
              effect: iam.Effect.ALLOW,
              actions: [
                "sqs:SendMessage",
                "sqs:ReceiveMessage",
                "sqs:DeleteMessage",
                "sqs:GetQueueAttributes",
              ],
              resources: ["*"], // Will be restricted to specific queue in production
            }),
            new iam.PolicyStatement({
              effect: iam.Effect.ALLOW,
              actions: ["ses:SendEmail", "ses:SendRawEmail"],
              resources: ["*"], // SES permissions for invitation emails
            }),
            new iam.PolicyStatement({
              effect: iam.Effect.ALLOW,
              actions: [
                "cognito-idp:AdminCreateUser",
                "cognito-idp:AdminSetUserPassword",
                "cognito-idp:AdminUpdateUserAttributes",
                "cognito-idp:AdminGetUser",
              ],
              resources: [this.userPool.userPoolArn],
            }),
          ],
        }),
      },
    });

    const secret = secretsmanager.Secret.fromSecretCompleteArn(this, "OpenAISecret", this.openAISecretArn);
    this.normalizerRole = new iam.Role(this, "NormalizerSecretRole", {
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      managedPolicies: [iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AWSLambdaBasicExecutionRole")],
    });
    secret.grantRead(this.normalizerRole);
    this.storageBucket.grantReadWrite(this.normalizerRole);
    this.normalizerRole.addToPolicy(new iam.PolicyStatement({
      actions: ["cloudwatch:PutMetricData"],
      resources: ["*"],
      conditions: { StringEquals: { "cloudwatch:namespace": "RecipeArchive/Normalizer" } },
    }));

    // API Gateway with DDoS Protection
    this.api = new apigateway.RestApi(this, "RecipeArchiveAPI", {
      restApiName: `recipeArchive-api-${props.environment}`,
      description: "RecipeArchive Backend API",
      defaultCorsPreflightOptions: {
        allowOrigins: [
          "https://localhost:3000",
          "https://recipearchive.com",
          "chrome-extension://*",
          "safari-web-extension://*",
        ], // Restrict origins
        allowMethods: ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allowHeaders: [
          "Content-Type",
          "X-Amz-Date",
          "Authorization",
          "X-Api-Key",
        ],
        allowCredentials: true, // Important for authenticated requests
      },
      deployOptions: {
        stageName: "prod",
      },
    });

    // DDoS Protection: Usage Plan with Rate Limiting
    const usagePlan = new apigateway.UsagePlan(this, "RecipeArchiveUsagePlan", {
      name: `recipearchive-usage-plan-${props.environment}`,
      description: "Usage plan for DDoS protection",
      throttle: {
        rateLimit: 200, // requests per second per API key
        burstLimit: 400, // concurrent requests
      },
      quota: {
        limit: 10000, // requests per month per API key
        period: apigateway.Period.MONTH,
      },
    });

    usagePlan.addApiStage({
      stage: this.api.deploymentStage,
    });

    // Cognito Authorizer for API Gateway - DDoS Protection & Authentication
    const cognitoAuthorizer = new apigateway.CognitoUserPoolsAuthorizer(
      this,
      "CognitoAuthorizer",
      {
        cognitoUserPools: [this.userPool],
        authorizerName: "recipeArchive-cognito-authorizer",
        resultsCacheTtl: cdk.Duration.minutes(5), // Cache auth results to reduce load
      }
    );

    // Request Validator for DDoS Protection - Reject malformed requests early
    const requestValidator = new apigateway.RequestValidator(
      this,
      "RequestValidator",
      {
        restApi: this.api,
        requestValidatorName: "recipe-request-validator",
        validateRequestBody: true,
        validateRequestParameters: true,
      }
    );

    // SQS Queue for async recipe normalization (shared resource)
    this.recipeNormalizationQueue = new sqs.Queue(
      this,
      "RecipeNormalizationQueue",
      {
        queueName: `recipe-normalization-${props.environment}`,
        visibilityTimeout: cdk.Duration.seconds(60), // Allow 60 seconds for processing
        retentionPeriod: cdk.Duration.days(14), // Keep messages for 2 weeks
        deadLetterQueue: {
          queue: new sqs.Queue(this, "RecipeNormalizationDLQ", {
            queueName: `recipe-normalization-dlq-${props.environment}`,
            retentionPeriod: cdk.Duration.days(14),
          }),
          maxReceiveCount: 3, // Try 3 times before moving to DLQ
        },
      }
    );

    // Lambda Functions - now using singleton pattern







    // S3-Based Invitation System
    // Invitations stored as JSON files in existing S3 bucket




    // API Gateway Integration
    const healthIntegration = new apigateway.LambdaIntegration(this.getHealthFunction(), {
      requestTemplates: { "application/json": "{ \"statusCode\": \"200\" }" },
    });

    // API Resources
    const healthResource = this.api.root.addResource("health");
    healthResource.addMethod("GET", healthIntegration);

    const v1 = this.api.root.addResource("v1");

    // Diagnostics endpoint (public - no auth required for error reporting)
    const diagnosticsResource = this.api.root.addResource("diagnostics");
    const diagnosticsIntegration = new apigateway.LambdaIntegration(
      this.getDiagnosticsFunction()
    );
    diagnosticsResource.addMethod("POST", diagnosticsIntegration, {
      requestValidator: requestValidator,
    });

    // Flutter Console Diagnostics endpoint (public - no auth required)
    const flutterConsoleResource = this.api.root.addResource(
      "flutter-console-errors"
    );
    const flutterConsoleIntegration = new apigateway.LambdaIntegration(
      this.getFlutterConsoleDiagnosticsFunction()
    );
    flutterConsoleResource.addMethod("POST", flutterConsoleIntegration, {
      requestValidator: requestValidator,
    });

    // Report Error endpoint (public - no auth required, used by web extensions)
    const reportErrorResource = this.api.root.addResource("report-error");
    const reportErrorIntegration = new apigateway.LambdaIntegration(
      this.getDiagnosticsFunction()
    );
    reportErrorResource.addMethod("POST", reportErrorIntegration, {
      requestValidator: requestValidator,
    });

    // Content Normalizer endpoint (internal system calls - no auth required)
    const normalizerResource = v1.addResource("normalize");
    const normalizerIntegration = new apigateway.LambdaIntegration(
      this.getContentNormalizerFunction()
    );
    normalizerResource.addMethod("POST", normalizerIntegration, {
      // No authorizer - allow internal system calls from recipes function
      requestValidator: requestValidator,
    });

    // Diagnostic Processor endpoint (authenticated)
    const diagnosticProcessorResource = v1.addResource("diagnostic-summary");
    const diagnosticProcessorIntegration = new apigateway.LambdaIntegration(
      this.getDiagnosticProcessorFunction()
    );
    diagnosticProcessorResource.addMethod(
      "GET",
      diagnosticProcessorIntegration,
      {
        authorizer: cognitoAuthorizer,
        requestValidator: requestValidator,
      }
    );


    // Future recipe endpoints
     
    const recipesResource = v1.addResource("recipes");

    // Recipe CRUD operations with Authentication
    const recipesIntegration = new apigateway.LambdaIntegration(
      this.getRecipesFunction()
    );

    // List recipes: GET /recipes (requires authentication)
    recipesResource.addMethod("GET", recipesIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Create recipe: POST /recipes (requires authentication)
    recipesResource.addMethod("POST", recipesIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Single recipe operations: GET/PUT/DELETE /recipes/{id} (requires authentication)
    const recipeResource = recipesResource.addResource("{id}");
    recipeResource.addMethod("GET", recipesIntegration, {
      authorizer: cognitoAuthorizer,
    });
    recipeResource.addMethod("PUT", recipesIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });
    recipeResource.addMethod("DELETE", recipesIntegration, {
      authorizer: cognitoAuthorizer,
    });

    // Search endpoint: GET /recipes/search (requires authentication)
    const searchResource = recipesResource.addResource("search");
    searchResource.addMethod("GET", recipesIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Analytics endpoints: POST /v1/analytics/events, GET /v1/analytics/summary (requires authentication)
    const analyticsResource = v1.addResource("analytics");
    const analyticsIntegration = new apigateway.LambdaIntegration(
      this.getAnalyticsFunction()
    );

    // Submit analytics events: POST /v1/analytics/events
    const analyticsEventsResource = analyticsResource.addResource("events");
    analyticsEventsResource.addMethod("POST", analyticsIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Get analytics summary: GET /v1/analytics/summary
    const analyticsSummaryResource = analyticsResource.addResource("summary");
    analyticsSummaryResource.addMethod("GET", analyticsIntegration, {
      authorizer: cognitoAuthorizer,
    });

    // Image upload endpoint: POST /images/upload (requires authentication)
    const imagesResource = this.api.root.addResource("images");
    const uploadResource = imagesResource.addResource("upload");
    const imageUploadIntegration = new apigateway.LambdaIntegration(
      this.getImageUploadFunction()
    );
    uploadResource.addMethod("POST", imageUploadIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Admin Endpoints for Multi-Tenant Invitation Management
    const adminResource = this.api.root.addResource("admin");
    const adminInvitationsResource = adminResource.addResource("invitations");
    const invitationManagerIntegration = new apigateway.LambdaIntegration(
      this.getInvitationManagerFunction()
    );

    // List invitations: GET /admin/invitations (requires admin authentication)
    adminInvitationsResource.addMethod("GET", invitationManagerIntegration, {
      authorizer: cognitoAuthorizer,
    });

    // Create invitation: POST /admin/invitations (requires admin authentication)
    adminInvitationsResource.addMethod("POST", invitationManagerIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Revoke invitation: DELETE /admin/invitations/{token} (requires admin authentication)
    const adminInvitationTokenResource =
      adminInvitationsResource.addResource("{token}");
    adminInvitationTokenResource.addMethod(
      "DELETE",
      invitationManagerIntegration,
      {
        authorizer: cognitoAuthorizer,
      }
    );

    // Check invitation status: GET /admin/invitations/status/{token} (public, no auth required)
    const adminInvitationStatusResource =
      adminInvitationsResource.addResource("status");
    const adminInvitationStatusTokenResource =
      adminInvitationStatusResource.addResource("{token}");
    adminInvitationStatusTokenResource.addMethod(
      "GET",
      invitationManagerIntegration
    );

    // Backup endpoints: GET/POST /v1/backups (authenticated)
    const backupsResource = v1.addResource("backups");
    const backupIntegration = new apigateway.LambdaIntegration(
      this.getBackupFunction()
    );

    // List backups: GET /v1/backups
    backupsResource.addMethod("GET", backupIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Create backup: POST /v1/backups
    backupsResource.addMethod("POST", backupIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Restore from backup: POST /v1/backups/restore
    const backupRestoreResource = backupsResource.addResource("restore");
    backupRestoreResource.addMethod("POST", backupIntegration, {
      authorizer: cognitoAuthorizer,
      requestValidator: requestValidator,
    });

    // Mobile share diagnostics: POST /v1/diagnostics/mobile-share-failure (authenticated)
    // Used by iOS/Android share extensions to report capture failures
    const diagnosticsV1Resource = v1.addResource("diagnostics");
    const mobileShareFailureResource = diagnosticsV1Resource.addResource(
      "mobile-share-failure"
    );
    const diagnosticsMobileShareIntegration = new apigateway.LambdaIntegration(
      this.getDiagnosticsMobileShareFunction()
    );
    mobileShareFailureResource.addMethod(
      "POST",
      diagnosticsMobileShareIntegration,
      {
        authorizer: cognitoAuthorizer,
        requestValidator: requestValidator,
      }
    );

    // Auth Endpoints for Registration
    const authResource = this.api.root.addResource("auth");
    const authRegisterWithInvitationResource = authResource.addResource(
      "register-with-invitation"
    );
    const registrationHandlerIntegration = new apigateway.LambdaIntegration(
      this.getRegistrationHandlerFunction()
    );

    // Register with invitation: POST /auth/register-with-invitation (public, no auth required)
    authRegisterWithInvitationResource.addMethod(
      "POST",
      registrationHandlerIntegration,
      {
        requestValidator: requestValidator,
      }
    );

    // Add Gateway Responses to include CORS headers on API Gateway error responses
    this.api.addGatewayResponse("unauthorized", {
      type: apigateway.ResponseType.UNAUTHORIZED,
      responseHeaders: {
        "Access-Control-Allow-Origin": "'https://recipearchive.com'",
        "Access-Control-Allow-Credentials": "'true'",
        "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
      },
    });

    this.api.addGatewayResponse("access-denied", {
      type: apigateway.ResponseType.ACCESS_DENIED,
      responseHeaders: {
        "Access-Control-Allow-Origin": "'https://recipearchive.com'",
        "Access-Control-Allow-Credentials": "'true'",
        "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
      },
    });

    this.api.addGatewayResponse("default-4xx", {
      type: apigateway.ResponseType.DEFAULT_4XX,
      responseHeaders: {
        "Access-Control-Allow-Origin": "'https://recipearchive.com'",
        "Access-Control-Allow-Credentials": "'true'",
        "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
      },
    });

    this.api.addGatewayResponse("default-5xx", {
      type: apigateway.ResponseType.DEFAULT_5XX,
      responseHeaders: {
        "Access-Control-Allow-Origin": "'https://recipearchive.com'",
        "Access-Control-Allow-Credentials": "'true'",
        "Access-Control-Allow-Headers": "'Content-Type,Authorization'",
      },
    });

    // 🚨 COST MONITORING & BILLING ALERTS 🚨

    // SNS Topic for billing alerts
    this.billingAlertTopic = new sns.Topic(this, "BillingAlerts", {
      topicName: `recipearchive-billing-alerts-${props.environment}`,
      displayName: "RecipeArchive Billing Alerts",
    });

    // Email subscription for billing alerts
    this.billingAlertTopic.addSubscription(
      new snsSubscriptions.EmailSubscription(props.adminEmail)
    );

    // AWS Budget for conservative monthly cost monitoring ($20/month maximum)
    new budgets.CfnBudget(this, "MonthlyCostBudget", {
      budget: {
        budgetName: `RecipeArchive-MonthlyCostWatchdog-${props.environment}`,
        budgetType: "COST",
        timeUnit: "MONTHLY",
        budgetLimit: {
          amount: 20, // $20/month maximum budget
          unit: "USD",
        },
        costFilters: {
          // Only monitor this account's costs
        },
        timePeriod: {
          start: "1756080093", // August 24, 2025 in epoch seconds
          end: "2082762102", // December 31, 2035 in epoch seconds
        },
      },
      notificationsWithSubscribers: [
        {
          notification: {
            notificationType: "ACTUAL",
            comparisonOperator: "GREATER_THAN",
            threshold: 25, // Alert at 25% of budget ($5.00)
            thresholdType: "PERCENTAGE",
          },
          subscribers: [
            {
              subscriptionType: "SNS",
              address: this.billingAlertTopic.topicArn,
            },
          ],
        },
        {
          notification: {
            notificationType: "ACTUAL",
            comparisonOperator: "GREATER_THAN",
            threshold: 50, // Warning at 50% of budget ($10.00)
            thresholdType: "PERCENTAGE",
          },
          subscribers: [
            {
              subscriptionType: "SNS",
              address: this.billingAlertTopic.topicArn,
            },
          ],
        },
        {
          notification: {
            notificationType: "ACTUAL",
            comparisonOperator: "GREATER_THAN",
            threshold: 80, // Critical at 80% of budget ($16.00)
            thresholdType: "PERCENTAGE",
          },
          subscribers: [
            {
              subscriptionType: "SNS",
              address: this.billingAlertTopic.topicArn,
            },
          ],
        },
        {
          notification: {
            notificationType: "FORECASTED",
            comparisonOperator: "GREATER_THAN",
            threshold: 100, // Forecast alert if projected to exceed $20
            thresholdType: "PERCENTAGE",
          },
          subscribers: [
            {
              subscriptionType: "SNS",
              address: this.billingAlertTopic.topicArn,
            },
          ],
        },
      ],
    });

    // CloudWatch Alarm for unusual spending patterns
    const unusualSpendingAlarm = new cloudwatch.Alarm(
      this,
      "UnusualSpendingAlarm",
      {
        alarmName: `RecipeArchive-UnusualSpending-${props.environment}`,
        alarmDescription: "Alert when estimated monthly charges exceed $20",
        metric: new cloudwatch.Metric({
          namespace: "AWS/Billing",
          metricName: "EstimatedCharges",
          dimensionsMap: {
            Currency: "USD",
          },
          statistic: "Maximum",
          period: cdk.Duration.hours(12), // Check twice daily
        }),
        threshold: 20, // $20/month threshold
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }
    );

    // Connect the alarm to SNS topic
    unusualSpendingAlarm.addAlarmAction({
      bind: () => ({ alarmActionArn: this.billingAlertTopic.topicArn }),
    });

    // CloudWatch Alarm for Failed Parsing Bucket Size (4MB limit)
    const failedParsingBucketSizeAlarm = new cloudwatch.Alarm(
      this,
      "FailedParsingBucketSizeAlarm",
      {
        alarmName: `RecipeArchive-FailedParsingBucketSize-${props.environment}`,
        alarmDescription:
          "Alert when failed parsing bucket exceeds 4MB to prevent cost overruns",
        metric: new cloudwatch.Metric({
          namespace: "AWS/S3",
          metricName: "BucketSizeBytes",
          dimensionsMap: {
            BucketName: this.failedParsingBucket.bucketName,
            StorageType: "StandardStorage",
          },
          statistic: "Average",
          period: cdk.Duration.hours(6), // Check 4 times daily
        }),
        threshold: 4 * 1024 * 1024, // 4MB in bytes
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
      }
    );

    // Connect the bucket size alarm to SNS topic
    failedParsingBucketSizeAlarm.addAlarmAction({
      bind: () => ({ alarmActionArn: this.billingAlertTopic.topicArn }),
    });

    // Outputs
    new cdk.CfnOutput(this, "UserPoolId", {
      value: this.userPool.userPoolId,
      description: "Cognito User Pool ID",
    });

    new cdk.CfnOutput(this, "UserPoolClientId", {
      value: this.userPoolClient.userPoolClientId,
      description: "Cognito User Pool Client ID",
    });

    new cdk.CfnOutput(this, "StorageBucketName", {
      value: this.storageBucket.bucketName,
      description: "S3 Storage Bucket Name (Recipe Photos & Documents)",
    });

    new cdk.CfnOutput(this, "TempBucketName", {
      value: this.tempBucket.bucketName,
      description: "S3 Temporary Bucket Name (Processing & Uploads)",
    });

    new cdk.CfnOutput(this, "FailedParsingBucketName", {
      value: this.failedParsingBucket.bucketName,
      description:
        "S3 Failed Parsing Bucket Name (HTML from failed recipe extractions)",
    });

    new cdk.CfnOutput(this, "ApiGatewayUrl", {
      value: this.api.url,
      description: "API Gateway URL",
    });

    new cdk.CfnOutput(this, "BillingAlertTopicArn", {
      value: this.billingAlertTopic.topicArn,
      description: "SNS Topic ARN for Billing Alerts",
    });

    new cdk.CfnOutput(this, "Region", {
      value: this.region,
      description: "AWS Region",
    });

    new cdk.CfnOutput(this, "AdminEmail", {
      value: props.adminEmail,
      description: "Admin Email for Billing Alerts and Initial User Creation",
    });

    // Initialize background normalizer to ensure SQS event source is created
    this.getBackgroundNormalizerFunction();
  }

  // Singleton getters for Lambda functions
  private packageCode(component: string): lambda.Code {
    const archive = path.join(this.artifactDirectory, `${component}-package.zip`);
    const manifestPath = path.join(this.artifactDirectory, `${component}-package.json`);
    const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
    if (!fs.lstatSync(archive).isFile() || !fs.lstatSync(manifestPath).isFile()) {
      throw new Error(`Reviewed artifact must be a regular file: ${component}`);
    }
    const bytes = fs.readFileSync(archive);
    const digest = crypto.createHash("sha256").update(bytes).digest();
    if (manifest.schema !== 1 || manifest.component !== component || manifest.architecture !== "x86_64" ||
        !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(manifest.source_commit) || typeof manifest.go_version !== "string" || !manifest.go_version ||
        manifest.size !== bytes.length || manifest.sha256 !== digest.toString("hex") ||
        manifest.code_sha256 !== digest.toString("base64")) {
      throw new Error(`Reviewed artifact manifest mismatch: ${component}`);
    }
    return lambda.Code.fromAsset(archive);
  }

  public getHealthFunction(): lambda.Function {
    if (!this._healthFunction) {
      const logGroup = new logs.LogGroup(this, "HealthFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._healthFunction = new lambda.Function(this, "HealthFunction", {
        runtime: lambda.Runtime.PROVIDED_AL2023,
        handler: "bootstrap",
        code: this.packageCode("health"),
        timeout: cdk.Duration.seconds(10),
        memorySize: 128, // Minimal memory for Free Tier optimization
        reservedConcurrentExecutions: 2, // Low-frequency function
        logGroup: logGroup,
        environment: {
          ENVIRONMENT: this.stackEnvironment,
          REGION: this.region,
          S3_STORAGE_BUCKET: this.storageBucket.bucketName,
          S3_TEMP_BUCKET: this.tempBucket.bucketName,
          S3_FAILED_PARSING_BUCKET: this.failedParsingBucket.bucketName,
          COGNITO_USER_POOL_ID: this.userPool.userPoolId,
        },
        role: this.lambdaRole,
      });
    }
    return this._healthFunction;
  }

  public getRecipesFunction(): lambda.Function {
    if (!this._recipesFunction) {
      const logGroup = new logs.LogGroup(this, "RecipesFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._recipesFunction = new lambda.Function(this, "RecipesFunction", {
        runtime: lambda.Runtime.PROVIDED_AL2023,
        handler: "bootstrap",
        code: this.packageCode("recipes"),
        timeout: cdk.Duration.seconds(15),
        memorySize: 256, // More memory for CRUD operations
        reservedConcurrentExecutions: 10, // High-frequency function (CRUD + search)
        logGroup: logGroup,
        environment: {
          ENVIRONMENT: this.stackEnvironment,
          REGION: this.region,
          S3_STORAGE_BUCKET: this.storageBucket.bucketName,
          S3_TEMP_BUCKET: this.tempBucket.bucketName,
          S3_FAILED_PARSING_BUCKET: this.failedParsingBucket.bucketName,
          COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          // Avoid a cycle from Lambda through Stage/Deployment back to its API integration.
          API_GATEWAY_URL: `https://${this.api.restApiId}.execute-api.${this.region}.${this.urlSuffix}/prod/`,
          NORMALIZATION_QUEUE_URL: this.recipeNormalizationQueue.queueUrl,
        },
        role: this.lambdaRole,
      });
    }
    return this._recipesFunction;
  }

  public getDiagnosticsFunction(): lambda.Function {
    if (!this._diagnosticsFunction) {
      const logGroup = new logs.LogGroup(this, "DiagnosticsFunctionLogGroup", {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._diagnosticsFunction = new lambda.Function(
        this,
        "DiagnosticsFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("diagnostics"),
          timeout: cdk.Duration.seconds(15),
          memorySize: 128, // Optimized: low-frequency diagnostic operations
          reservedConcurrentExecutions: 5, // Medium-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_FAILED_PARSING_BUCKET: this.failedParsingBucket.bucketName,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._diagnosticsFunction;
  }

  public getImageUploadFunction(): lambda.Function {
    if (!this._imageUploadFunction) {
      const logGroup = new logs.LogGroup(this, "ImageUploadFunctionLogGroup", {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._imageUploadFunction = new lambda.Function(
        this,
        "ImageUploadFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("image-upload"),
          timeout: cdk.Duration.seconds(30), // More time for image processing
          memorySize: 128, // Optimized: usage shows ~33MB, reduced from 512MB
          reservedConcurrentExecutions: 5, // Medium-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_STORAGE_BUCKET: this.storageBucket.bucketName,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._imageUploadFunction;
  }

  public getFlutterConsoleDiagnosticsFunction(): lambda.Function {
    if (!this._flutterConsoleDiagnosticsFunction) {
      const logGroup = new logs.LogGroup(this, "FlutterConsoleDiagnosticsFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._flutterConsoleDiagnosticsFunction = new lambda.Function(
        this,
        "FlutterConsoleDiagnosticsFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("flutter-console-diagnostics"),
          timeout: cdk.Duration.seconds(15),
          memorySize: 128, // Optimized: low-frequency diagnostic uploads
          reservedConcurrentExecutions: 3, // Low-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_STORAGE_BUCKET: this.storageBucket.bucketName,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._flutterConsoleDiagnosticsFunction;
  }

  public getContentNormalizerFunction(): lambda.Function {
    if (!this._contentNormalizerFunction) {
      const logGroup = new logs.LogGroup(this, "ContentNormalizerFunctionLogGroup", {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._contentNormalizerFunction = new lambda.Function(
        this,
        "ContentNormalizerFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("content-normalizer"),
          timeout: cdk.Duration.seconds(30), // Longer timeout for OpenAI API calls
          memorySize: 128, // Optimized: usage shows ~33MB, reduced from 512MB
          reservedConcurrentExecutions: 5, // Medium-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
            OPENAI_SECRET_ARN: this.openAISecretArn,
          },
          role: this.normalizerRole,
        }
      );
    }
    return this._contentNormalizerFunction;
  }

  public getBackgroundNormalizerFunction(): lambda.Function {
    if (!this._backgroundNormalizerFunction) {
      const logGroup = new logs.LogGroup(this, "BackgroundNormalizerFunctionLogGroup", {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._backgroundNormalizerFunction = new lambda.Function(
        this,
        "BackgroundNormalizerFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("background-normalizer"),
          timeout: cdk.Duration.seconds(45), // Longer timeout for OpenAI processing
          memorySize: 128, // Optimized: usage shows ~33MB, reduced from 512MB
          reservedConcurrentExecutions: 5, // Background queue processing
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_STORAGE_BUCKET: this.storageBucket.bucketName,
            OPENAI_SECRET_ARN: this.openAISecretArn,
          },
          role: this.normalizerRole,
        }
      );
      // Connect SQS queue to background normalizer Lambda
      this._backgroundNormalizerFunction.addEventSource(
        new lambdaEventSources.SqsEventSource(this.recipeNormalizationQueue, {
          batchSize: 1, // Process one recipe at a time
          maxBatchingWindow: cdk.Duration.seconds(5),
        })
      );
    }
    return this._backgroundNormalizerFunction;
  }

  public getDiagnosticProcessorFunction(): lambda.Function {
    if (!this._diagnosticProcessorFunction) {
      const logGroup = new logs.LogGroup(this, "DiagnosticProcessorFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._diagnosticProcessorFunction = new lambda.Function(
        this,
        "DiagnosticProcessorFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("diagnostic-processor"),
          timeout: cdk.Duration.seconds(60), // Longer timeout for S3 analysis
          memorySize: 1024, // More memory for processing diagnostic data
          reservedConcurrentExecutions: 2, // Low-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_FAILED_PARSING_BUCKET: this.failedParsingBucket.bucketName,
            ADMIN_EMAIL: this.adminEmail,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._diagnosticProcessorFunction;
  }

  public getInvitationManagerFunction(): lambda.Function {
    if (!this._invitationManagerFunction) {
      const logGroup = new logs.LogGroup(this, "InvitationManagerFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._invitationManagerFunction = new lambda.Function(
        this,
        "InvitationManagerFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("invitation-manager-s3"),
          timeout: cdk.Duration.seconds(15),
          memorySize: 128, // Optimized: low-frequency admin operations
          reservedConcurrentExecutions: 3, // Low-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
            S3_RECIPE_STORAGE_BUCKET: this.storageBucket.bucketName,
            FRONTEND_BASE_URL: "https://recipearchive.com",
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._invitationManagerFunction;
  }

  public getRegistrationHandlerFunction(): lambda.Function {
    if (!this._registrationHandlerFunction) {
      const logGroup = new logs.LogGroup(this, "RegistrationHandlerFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._registrationHandlerFunction = new lambda.Function(
        this,
        "RegistrationHandlerFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("registration-handler"),
          timeout: cdk.Duration.seconds(15),
          memorySize: 128, // Optimized: low-frequency registration operations
          reservedConcurrentExecutions: 3, // Low-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
            S3_RECIPE_STORAGE_BUCKET: this.storageBucket.bucketName,
            COGNITO_CLIENT_ID: this.userPoolClient.userPoolClientId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._registrationHandlerFunction;
  }

  public getAnalyticsFunction(): lambda.Function {
    if (!this._analyticsFunction) {
      const logGroup = new logs.LogGroup(this, "AnalyticsFunctionLogGroup", {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._analyticsFunction = new lambda.Function(
        this,
        "RecipeAnalyticsAggregator",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("analytics-aggregator"),
          timeout: cdk.Duration.seconds(15),
          memorySize: 128, // Optimized: simple S3 read/write operations
          reservedConcurrentExecutions: 5, // Medium-frequency function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_STORAGE_BUCKET: this.storageBucket.bucketName,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._analyticsFunction;
  }

  public getBackupFunction(): lambda.Function {
    if (!this._backupFunction) {
      const logGroup = new logs.LogGroup(this, "BackupFunctionLogGroup", {
        retention: logs.RetentionDays.TWO_WEEKS,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._backupFunction = new lambda.Function(
        this,
        "BackupFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("backup"),
          timeout: cdk.Duration.seconds(60), // Backup operations may take time
          memorySize: 256, // Higher memory for ZIP compression
          reservedConcurrentExecutions: 3, // Low-frequency user-initiated function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_STORAGE_BUCKET: this.storageBucket.bucketName,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._backupFunction;
  }

  public getDiagnosticsMobileShareFunction(): lambda.Function {
    if (!this._diagnosticsMobileShareFunction) {
      const logGroup = new logs.LogGroup(this, "DiagnosticsMobileShareFunctionLogGroup", {
        retention: logs.RetentionDays.ONE_WEEK,
        removalPolicy: cdk.RemovalPolicy.DESTROY,
      });

      this._diagnosticsMobileShareFunction = new lambda.Function(
        this,
        "DiagnosticsMobileShareFunction",
        {
          runtime: lambda.Runtime.PROVIDED_AL2023,
          handler: "bootstrap",
          code: this.packageCode("diagnostics-mobile-share"),
          timeout: cdk.Duration.seconds(10),
          memorySize: 128, // Simple telemetry collection
          reservedConcurrentExecutions: 5, // Medium-frequency diagnostic function
          logGroup: logGroup,
          environment: {
            ENVIRONMENT: this.stackEnvironment,
            REGION: this.region,
            S3_STORAGE_BUCKET: this.storageBucket.bucketName,
            COGNITO_USER_POOL_ID: this.userPool.userPoolId,
          },
          role: this.lambdaRole,
        }
      );
    }
    return this._diagnosticsMobileShareFunction;
  }
}
