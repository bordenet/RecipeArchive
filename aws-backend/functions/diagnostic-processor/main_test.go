package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/aws/aws-lambda-go/events"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"github.com/aws/aws-sdk-go-v2/service/s3/types"
)

type fakeStore struct {
	lists, reads int
	fail         bool
	listError    bool
	objects      []types.Object
}

func (f *fakeStore) ListObjectsV2(_ context.Context, in *s3.ListObjectsV2Input, _ ...func(*s3.Options)) (*s3.ListObjectsV2Output, error) {
	f.lists++
	if f.listError {
		return nil, errors.New("list failed")
	}
	if f.objects != nil {
		return &s3.ListObjectsV2Output{Contents: f.objects}, nil
	}
	key := "failed-parsing/one.html"
	if in.ContinuationToken != nil {
		key = "failed-parsing/two.html"
	}
	out := &s3.ListObjectsV2Output{Contents: []types.Object{{Key: aws.String(key), LastModified: aws.Time(time.Unix(int64(f.lists), 0))}}}
	if f.lists == 1 {
		out.IsTruncated = aws.Bool(true)
		out.NextContinuationToken = aws.String("page2")
	}
	return out, nil
}
func (f *fakeStore) HeadObject(_ context.Context, in *s3.HeadObjectInput, _ ...func(*s3.Options)) (*s3.HeadObjectOutput, error) {
	f.reads++
	if f.fail {
		return nil, errors.New("failed")
	}
	return &s3.HeadObjectOutput{Metadata: map[string]string{"url": "https://example.org/recipe?secret=hidden", "error-type": "parser", "error-message": "test"}}, nil
}

func TestHistoricKeyFallback(t *testing.T) {
	record := parseFailure("failed-parsing/2025-01-01_17-22-34_example.org_recipe_12345678.html", nil, time.Time{})
	if record.Domain != "example.org" || record.URL != "" || record.Timestamp.Format(time.RFC3339) != "2025-01-01T17:22:34Z" {
		t.Fatal(record)
	}
}

func TestSummary(t *testing.T) {
	req := events.APIGatewayProxyRequest{HTTPMethod: "GET", RequestContext: events.APIGatewayProxyRequestContext{Authorizer: map[string]interface{}{"claims": map[string]interface{}{"email": "admin@example.org", "email_verified": "true"}}}}
	store := &fakeStore{}
	response, err := handle(context.Background(), req, store, "bucket", "admin@example.org", time.Unix(8, 0))
	var got summary
	if err != nil || response.StatusCode != 200 || json.Unmarshal([]byte(response.Body), &got) != nil {
		t.Fatalf("response=%+v err=%v", response, err)
	}
	if got.TotalFailures != 2 || got.FailuresByDomain["example.org"] != 2 || got.FailuresByType["parser"] != 2 || len(got.CommonPatterns) != 1 || len(got.ParserSuggestions) != 1 || len(got.RecentFailures) != 2 || store.lists != 2 {
		t.Fatalf("summary=%+v store=%+v", got, store)
	}
	if got.RecentFailures[0].URL != "https://example.org/recipe" || got.RecentFailures[0].S3Path != "failed-parsing/two.html" {
		t.Fatal(got.RecentFailures)
	}
	store = &fakeStore{fail: true}
	response, _ = handle(context.Background(), req, store, "bucket", "admin@example.org", time.Now())
	if response.StatusCode != 503 {
		t.Fatal(response)
	}
	req.RequestContext.Authorizer = nil
	store = &fakeStore{}
	response, _ = handle(context.Background(), req, store, "bucket", "admin@example.org", time.Now())
	if response.StatusCode != 403 || store.lists != 0 {
		t.Fatal(response, store)
	}
}

func TestInvalidClaimsAndMissingConfiguration(t *testing.T) {
	now := time.Now()
	req := events.APIGatewayProxyRequest{HTTPMethod: "GET", RequestContext: events.APIGatewayProxyRequestContext{Authorizer: map[string]interface{}{"claims": map[string]interface{}{"email": "admin@example.org", "email_verified": []string{"true"}}}}}
	store := &fakeStore{}
	response, _ := handle(context.Background(), req, store, "bucket", "admin@example.org", now)
	if response.StatusCode != 403 || store.lists != 0 {
		t.Fatal(response, store)
	}
	req.RequestContext.Authorizer["claims"].(map[string]interface{})["email_verified"] = true
	response, _ = handle(context.Background(), req, store, "", "admin@example.org", now)
	if response.StatusCode != 503 || store.lists != 0 {
		t.Fatal(response, store)
	}
	req.HTTPMethod = "POST"
	response, _ = handle(context.Background(), req, store, "bucket", "admin@example.org", now)
	if response.StatusCode != 405 || store.lists != 0 {
		t.Fatal(response, store)
	}
}

func TestIncompleteListingAndBoundedSummary(t *testing.T) {
	now := time.Unix(100, 0)
	if _, err := analyze(context.Background(), &fakeStore{listError: true}, "bucket", now); err == nil {
		t.Fatal("list failure hidden")
	}
	objects := []types.Object{{Key: aws.String("failed-parsing/not-html.json")}}
	for i := 0; i < recentLimit+1; i++ {
		objects = append(objects, types.Object{Key: aws.String(fmt.Sprintf("failed-parsing/%03d.html", i))})
	}
	result, err := analyze(context.Background(), &fakeStore{objects: objects}, "bucket", now)
	if err != nil || result.TotalFailures != recentLimit+1 || len(result.RecentFailures) != recentLimit {
		t.Fatal(result, err)
	}
	for i := recentLimit + 1; i <= maxObjects; i++ {
		objects = append(objects, types.Object{Key: aws.String(fmt.Sprintf("failed-parsing/%03d.html", i))})
	}
	if _, err = analyze(context.Background(), &fakeStore{objects: objects}, "bucket", now); err == nil {
		t.Fatal("partial summary reported as complete")
	}
}
