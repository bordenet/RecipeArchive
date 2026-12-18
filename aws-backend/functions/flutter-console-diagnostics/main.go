package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"os"
	"time"

	"github.com/aws/aws-lambda-go/events"
	"github.com/aws/aws-lambda-go/lambda"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"github.com/google/uuid"
)

const maxBody = 256 * 1024
const maxReports = 100

type objectWriter interface {
	PutObject(context.Context, *s3.PutObjectInput, ...func(*s3.Options)) (*s3.PutObjectOutput, error)
}

type collector struct {
	storage objectWriter
	bucket  string
	now     func() time.Time
}

func respond(status int, body any) events.APIGatewayProxyResponse {
	data, _ := json.Marshal(body)
	return events.APIGatewayProxyResponse{StatusCode: status, Body: string(data), Headers: map[string]string{
		"Content-Type":                 "application/json",
		"Access-Control-Allow-Origin":  "https://recipearchive.com",
		"Access-Control-Allow-Methods": "POST, OPTIONS",
		"Access-Control-Allow-Headers": "Content-Type",
	}}
}

func (c collector) handle(ctx context.Context, request events.APIGatewayProxyRequest) (events.APIGatewayProxyResponse, error) {
	if request.HTTPMethod == http.MethodOptions {
		return respond(http.StatusOK, map[string]string{"message": "OK"}), nil
	}
	if request.HTTPMethod != http.MethodPost {
		return respond(http.StatusMethodNotAllowed, map[string]string{"error": "POST required"}), nil
	}
	if len(request.Body) > base64.StdEncoding.EncodedLen(maxBody) {
		return respond(http.StatusRequestEntityTooLarge, map[string]string{"error": "Report exceeds size limit"}), nil
	}
	body := []byte(request.Body)
	if request.IsBase64Encoded {
		var err error
		body, err = base64.StdEncoding.DecodeString(request.Body)
		if err != nil {
			return respond(http.StatusBadRequest, map[string]string{"error": "Invalid request encoding"}), nil
		}
	}
	if len(body) > maxBody {
		return respond(http.StatusRequestEntityTooLarge, map[string]string{"error": "Report exceeds size limit"}), nil
	}
	var envelope map[string]json.RawMessage
	if err := json.Unmarshal(body, &envelope); err != nil || envelope == nil {
		return respond(http.StatusBadRequest, map[string]string{"error": "Expected a JSON report"}), nil
	}
	reports := []json.RawMessage{body}
	if batch, ok := envelope["errors"]; ok {
		if err := json.Unmarshal(batch, &reports); err != nil {
			return respond(http.StatusBadRequest, map[string]string{"error": "Invalid errors array"}), nil
		}
	}
	if len(reports) == 0 || len(reports) > maxReports {
		return respond(http.StatusBadRequest, map[string]string{"error": "Invalid report count"}), nil
	}
	// Validate the complete batch before writing any objects. Preserve the original
	// report fields for the existing tools/get-diagnostics harvester.
	records := make([]map[string]json.RawMessage, 0, len(reports))
	for _, report := range reports {
		var record map[string]json.RawMessage
		if err := json.Unmarshal(report, &record); err != nil || len(record) == 0 {
			return respond(http.StatusBadRequest, map[string]string{"error": "Invalid report record"}), nil
		}
		// The historic console payload uses errorMessage; the tracked harvester
		// reads error or message. Preserve both representations.
		if message, ok := record["errorMessage"]; ok && record["error"] == nil && record["message"] == nil {
			record["error"] = message
		}
		records = append(records, record)
	}
	if c.bucket == "" || c.storage == nil {
		return respond(http.StatusServiceUnavailable, map[string]string{"error": "Diagnostic storage unavailable"}), nil
	}
	now := c.now().UTC()
	ids := make([]string, 0, len(records))
	for index, record := range records {
		id := uuid.NewString()
		key := "flutter-console-errors/" + now.Format("2006/01/02/") + id + ".json"
		record["errorId"], _ = json.Marshal(id)
		if record["timestamp"] == nil {
			record["timestamp"], _ = json.Marshal(now.Format(time.RFC3339))
		}
		report, _ := json.Marshal(record)
		_, err := c.storage.PutObject(ctx, &s3.PutObjectInput{
			Bucket: aws.String(c.bucket), Key: aws.String(key), Body: bytes.NewReader(report),
			ContentType: aws.String("application/json"), IfNoneMatch: aws.String("*"),
		})
		if err != nil {
			return respond(http.StatusServiceUnavailable, map[string]any{"error": "Diagnostic storage failed", "errorsProcessed": index}), nil
		}
		ids = append(ids, id)
	}
	response := map[string]any{"message": "Diagnostic data received successfully", "errorsProcessed": len(reports), "timestamp": now.Format(time.RFC3339), "errorIds": ids}
	if len(ids) == 1 {
		response["errorId"] = ids[0]
	}
	return respond(http.StatusOK, response), nil
}

func main() {
	lambda.Start(func(ctx context.Context, request events.APIGatewayProxyRequest) (events.APIGatewayProxyResponse, error) {
		cfg, err := config.LoadDefaultConfig(ctx)
		if err != nil {
			return respond(http.StatusServiceUnavailable, map[string]string{"error": "Diagnostic storage unavailable"}), nil
		}
		return (collector{s3.NewFromConfig(cfg), os.Getenv("S3_STORAGE_BUCKET"), time.Now}).handle(ctx, request)
	})
}
