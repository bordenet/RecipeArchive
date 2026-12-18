package normalizersecrets

import (
	"context"
	"errors"
	"testing"
)

func TestConfiguredSecretTakesPrecedence(t *testing.T) {
	t.Setenv("AWS_LAMBDA_FUNCTION_NAME", "test-function")
	t.Setenv("OPENAI_API_KEY", "legacy-test-value")
	t.Setenv("OPENAI_SECRET_ARN", "test-secret-arn")
	key, err := loadOpenAIKey(context.Background(), func(_ context.Context, arn string) (string, error) {
		if arn != "test-secret-arn" {
			t.Fatalf("unexpected secret reference: %s", arn)
		}
		return "fresh-test-value", nil
	})
	if err != nil || key != "fresh-test-value" {
		t.Fatal("configured secret was not used")
	}
}

func TestLambdaRejectsMissingReferenceAndReadFailures(t *testing.T) {
	t.Setenv("AWS_LAMBDA_FUNCTION_NAME", "test-function")
	t.Setenv("OPENAI_API_KEY", "legacy-test-value")
	t.Setenv("OPENAI_SECRET_ARN", "")
	fetch := func(_ context.Context, _ string) (string, error) {
		return "", errors.New("denied")
	}
	if key, err := loadOpenAIKey(context.Background(), fetch); err == nil || key != "" {
		t.Fatal("Lambda accepted a missing provider secret")
	}
	t.Setenv("OPENAI_SECRET_ARN", "test-secret-arn")
	if key, err := loadOpenAIKey(context.Background(), fetch); err == nil || key != "" {
		t.Fatal("provider failure fell back to a raw environment value")
	}
	if key, err := loadOpenAIKey(context.Background(), func(context.Context, string) (string, error) {
		return "  ", nil
	}); err == nil || key != "" {
		t.Fatal("blank provider secret was accepted")
	}
}

func TestLocalDevelopmentCompatibility(t *testing.T) {
	t.Setenv("AWS_LAMBDA_FUNCTION_NAME", "")
	t.Setenv("OPENAI_SECRET_ARN", "")
	t.Setenv("OPENAI_API_KEY", "local-test-value")
	key, err := loadOpenAIKey(context.Background(), func(context.Context, string) (string, error) {
		t.Fatal("local development unexpectedly called Secrets Manager")
		return "", nil
	})
	if err != nil || key != "local-test-value" {
		t.Fatal("local development key was not used")
	}
}
