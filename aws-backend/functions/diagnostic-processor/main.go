package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path"
	"sort"
	"strings"
	"time"

	"github.com/aws/aws-lambda-go/events"
	"github.com/aws/aws-lambda-go/lambda"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/s3"
)

const maxObjects = 500
const maxSuggestions = 20
const recentLimit = 50

type diagnosticStore interface {
	ListObjectsV2(context.Context, *s3.ListObjectsV2Input, ...func(*s3.Options)) (*s3.ListObjectsV2Output, error)
	HeadObject(context.Context, *s3.HeadObjectInput, ...func(*s3.Options)) (*s3.HeadObjectOutput, error)
}

type failure struct {
	URL          string    `json:"url"`
	Domain       string    `json:"domain"`
	ErrorType    string    `json:"errorType"`
	ErrorMessage string    `json:"errorMessage"`
	Timestamp    time.Time `json:"timestamp"`
	UserAgent    string    `json:"userAgent"`
	S3Path       string    `json:"s3Path"`
}

type pattern struct {
	Pattern     string `json:"pattern"`
	Count       int    `json:"count"`
	Description string `json:"description"`
	Severity    string `json:"severity"`
}

type suggestion struct {
	Domain     string   `json:"domain"`
	Priority   string   `json:"priority"`
	Issue      string   `json:"issue"`
	Suggestion string   `json:"suggestion"`
	Examples   []string `json:"examples"`
	Confidence float64  `json:"confidence"`
}

type summary struct {
	TotalFailures     int            `json:"totalFailures"`
	FailuresByDomain  map[string]int `json:"failuresByDomain"`
	FailuresByType    map[string]int `json:"failuresByType"`
	CommonPatterns    []pattern      `json:"commonPatterns"`
	RecentFailures    []failure      `json:"recentFailures"`
	ParserSuggestions []suggestion   `json:"parserSuggestions"`
	LastAnalyzed      time.Time      `json:"lastAnalyzed"`
}

func respond(status int, data any) events.APIGatewayProxyResponse {
	body, _ := json.Marshal(data)
	return events.APIGatewayProxyResponse{StatusCode: status, Body: string(body), Headers: map[string]string{
		"Content-Type": "application/json", "Access-Control-Allow-Origin": "https://recipearchive.com", "Cache-Control": "no-store",
	}}
}

// The API Gateway Cognito authorizer supplies the verified claims. Diagnostic
// objects can include cross-tenant URLs and errors, so access is limited to the
// configured administrator. A raw Authorization header is never trusted here.
func authorized(request events.APIGatewayProxyRequest, admin string) bool {
	claims, ok := request.RequestContext.Authorizer["claims"].(map[string]interface{})
	if !ok || admin == "" {
		return false
	}
	email, _ := claims["email"].(string)
	verified := false
	switch value := claims["email_verified"].(type) {
	case string:
		verified = value == "true"
	case bool:
		verified = value
	}
	return verified && strings.EqualFold(email, admin)
}

func publicURL(raw string) (string, string) {
	parsed, err := url.Parse(raw)
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Hostname() == "" {
		return "", "unknown"
	}
	parsed.User = nil
	parsed.RawQuery = ""
	parsed.ForceQuery = false
	parsed.Fragment = ""
	parsed.RawFragment = ""
	return parsed.String(), strings.ToLower(parsed.Hostname())
}

func limitText(value string, size int) string {
	if len(value) > size {
		return value[:size]
	}
	return value
}

// Existing diagnostics writes failed HTML snapshots under this prefix. Use
// their metadata; older objects without metadata still contribute a failure
// count and their timestamp, with a domain inferred only from a valid key.
func parseFailure(key string, metadata map[string]string, modified time.Time) failure {
	cleanURL, domain := publicURL(metadata["url"])
	stamp, err := time.Parse(time.RFC3339Nano, metadata["timestamp"])
	if err != nil {
		stamp = modified
	}
	filename := path.Base(key)
	const stampLayout = "2006-01-02_15-04-05"
	if len(filename) > len(stampLayout)+1 {
		if oldStamp, err := time.Parse(stampLayout, filename[:len(stampLayout)]); err == nil {
			if metadata["timestamp"] == "" && modified.IsZero() {
				stamp = oldStamp
			}
			if domain == "unknown" {
				candidate := strings.SplitN(filename[len(stampLayout)+1:], "_", 2)[0]
				base := strings.TrimSuffix(candidate, ".html")
				if strings.Contains(base, ".") && !strings.ContainsAny(base, "/:@?&") {
					_, domain = publicURL("https://" + base)
				}
			}
		}
	}
	kind := limitText(metadata["error-type"], 128)
	if kind == "" {
		kind = "unknown"
	}
	return failure{limitText(cleanURL, 2048), limitText(domain, 253), kind, limitText(metadata["error-message"], 2048), stamp.UTC(), limitText(metadata["user-agent"], 512), key}
}

func analyze(ctx context.Context, store diagnosticStore, bucket string, now time.Time) (summary, error) {
	result := summary{FailuresByDomain: map[string]int{}, FailuresByType: map[string]int{}, CommonPatterns: []pattern{}, RecentFailures: []failure{}, ParserSuggestions: []suggestion{}, LastAnalyzed: now.UTC()}
	paginator := s3.NewListObjectsV2Paginator(store, &s3.ListObjectsV2Input{Bucket: aws.String(bucket), Prefix: aws.String("failed-parsing/")})
	for paginator.HasMorePages() {
		page, err := paginator.NextPage(ctx)
		if err != nil {
			return summary{}, err
		}
		for _, object := range page.Contents {
			key := aws.ToString(object.Key)
			if !strings.HasSuffix(key, ".html") || !strings.HasPrefix(key, "failed-parsing/") {
				continue
			}
			if result.TotalFailures >= maxObjects {
				return summary{}, fmt.Errorf("diagnostic object limit exceeded")
			}
			details, err := store.HeadObject(ctx, &s3.HeadObjectInput{Bucket: aws.String(bucket), Key: aws.String(key)})
			if err != nil {
				return summary{}, err
			}
			record := parseFailure(key, details.Metadata, aws.ToTime(object.LastModified))
			if record.Timestamp.IsZero() {
				record.Timestamp = now.UTC()
			}
			result.TotalFailures++
			result.FailuresByDomain[record.Domain]++
			result.FailuresByType[record.ErrorType]++
			result.RecentFailures = append(result.RecentFailures, record)
			sort.Slice(result.RecentFailures, func(i, j int) bool {
				left, right := result.RecentFailures[i], result.RecentFailures[j]
				if left.Timestamp.Equal(right.Timestamp) {
					return left.S3Path < right.S3Path
				}
				return left.Timestamp.After(right.Timestamp)
			})
			if len(result.RecentFailures) > recentLimit {
				result.RecentFailures = result.RecentFailures[:recentLimit]
			}
		}
	}
	for kind, count := range result.FailuresByType {
		if count > 1 {
			result.CommonPatterns = append(result.CommonPatterns, pattern{kind, count, "Repeated diagnostic error type", "medium"})
		}
	}
	sort.Slice(result.CommonPatterns, func(i, j int) bool {
		left, right := result.CommonPatterns[i], result.CommonPatterns[j]
		if left.Count == right.Count {
			return left.Pattern < right.Pattern
		}
		return left.Count > right.Count
	})
	for domain, count := range result.FailuresByDomain {
		if domain == "unknown" || count < 2 {
			continue
		}
		examples := []string{}
		for _, record := range result.RecentFailures {
			if record.Domain == domain && record.URL != "" && len(examples) < 3 {
				examples = append(examples, record.URL)
			}
		}
		result.ParserSuggestions = append(result.ParserSuggestions, suggestion{domain, "medium", fmt.Sprintf("%d failed parsing snapshots", count), "Review this domain's parser against the recorded failures", examples, float64(count) / float64(result.TotalFailures)})
	}
	sort.Slice(result.ParserSuggestions, func(i, j int) bool {
		left, right := result.ParserSuggestions[i], result.ParserSuggestions[j]
		if left.Confidence == right.Confidence {
			return left.Domain < right.Domain
		}
		return left.Confidence > right.Confidence
	})
	if len(result.ParserSuggestions) > maxSuggestions {
		result.ParserSuggestions = result.ParserSuggestions[:maxSuggestions]
	}
	return result, nil
}

func handle(ctx context.Context, request events.APIGatewayProxyRequest, store diagnosticStore, bucket, admin string, now time.Time) (events.APIGatewayProxyResponse, error) {
	if request.HTTPMethod != http.MethodGet {
		return respond(http.StatusMethodNotAllowed, map[string]string{"error": "GET required"}), nil
	}
	if !authorized(request, admin) {
		return respond(http.StatusForbidden, map[string]string{"error": "Administrator access required"}), nil
	}
	if store == nil || bucket == "" {
		return respond(http.StatusServiceUnavailable, map[string]string{"error": "Diagnostic storage unavailable"}), nil
	}
	result, err := analyze(ctx, store, bucket, now)
	if err != nil {
		return respond(http.StatusServiceUnavailable, map[string]string{"error": "Diagnostic summary unavailable"}), nil
	}
	return respond(http.StatusOK, result), nil
}

func main() {
	lambda.Start(func(ctx context.Context, request events.APIGatewayProxyRequest) (events.APIGatewayProxyResponse, error) {
		admin := os.Getenv("ADMIN_EMAIL")
		if !authorized(request, admin) {
			return respond(http.StatusForbidden, map[string]string{"error": "Administrator access required"}), nil
		}
		cfg, err := config.LoadDefaultConfig(ctx)
		if err != nil {
			return respond(http.StatusServiceUnavailable, map[string]string{"error": "Diagnostic storage unavailable"}), nil
		}
		return handle(ctx, request, s3.NewFromConfig(cfg), os.Getenv("S3_FAILED_PARSING_BUCKET"), admin, time.Now())
	})
}
