package normalizersecrets

import (
	"context"
	"errors"
	"os"
	"strings"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/secretsmanager"
)

// OpenAIKey reads the current provider-managed value using the Lambda execution role.
// The secret contains the raw OpenAI key. Local development can use an environment value.
func OpenAIKey(ctx context.Context) (string, error) {
	return loadOpenAIKey(ctx, func(ctx context.Context, arn string) (string, error) {
		cfg, err := config.LoadDefaultConfig(ctx)
		if err != nil {
			return "", err
		}
		result, err := secretsmanager.NewFromConfig(cfg).GetSecretValue(ctx, &secretsmanager.GetSecretValueInput{
			SecretId: aws.String(arn),
		})
		if err != nil {
			return "", err
		}
		return aws.ToString(result.SecretString), nil
	})
}

func loadOpenAIKey(ctx context.Context, fetch func(context.Context, string) (string, error)) (string, error) {
	arn := os.Getenv("OPENAI_SECRET_ARN")
	if arn == "" {
		if os.Getenv("AWS_LAMBDA_FUNCTION_NAME") == "" {
			if key := strings.TrimSpace(os.Getenv("OPENAI_API_KEY")); key != "" {
				return key, nil
			}
		}
		return "", errors.New("OpenAI secret reference missing")
	}
	value, err := fetch(ctx, arn)
	if err != nil || strings.TrimSpace(value) == "" {
		// Never return provider responses or secret values in errors or logs.
		return "", errors.New("could not read OpenAI secret")
	}
	return strings.TrimSpace(value), nil
}
