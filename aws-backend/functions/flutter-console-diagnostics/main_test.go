package main

import (
	"context"
	"encoding/base64"
	"errors"
	"io"
	"strings"
	"testing"
	"time"

	"github.com/aws/aws-lambda-go/events"
	"github.com/aws/aws-sdk-go-v2/service/s3"
)

type fakeStore struct {
	keys, bodies []string
	fail         bool
}

func (f *fakeStore) PutObject(_ context.Context, in *s3.PutObjectInput, _ ...func(*s3.Options)) (*s3.PutObjectOutput, error) {
	if f.fail {
		return nil, errors.New("storage failed")
	}
	contents, err := io.ReadAll(in.Body)
	if err != nil {
		return nil, err
	}
	f.keys = append(f.keys, *in.Key)
	f.bodies = append(f.bodies, string(contents))
	return &s3.PutObjectOutput{}, nil
}

func TestCollector(t *testing.T) {
	for _, tc := range []struct {
		name, body    string
		encoded, fail bool
		status, count int
	}{
		{"single", `{"error":"test","platform":"flutter_web"}`, false, false, 200, 1},
		{"batch", `{"errors":[{"error":"one"},{"message":"two"}]}`, false, false, 200, 2},
		{"base64", base64.StdEncoding.EncodeToString([]byte(`{"message":"encoded"}`)), true, false, 200, 1},
		{"invalid batch", `{"errors":[{"message":"ok"},null]}`, false, false, 400, 0},
		{"empty batch", `{"errors":[]}`, false, false, 400, 0},
		{"invalid encoding", "%%%", true, false, 400, 0},
		{"oversized", strings.Repeat("x", maxBody+1), false, false, 413, 0},
		{"storage failure", `{"message":"test"}`, false, true, 503, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			store := &fakeStore{fail: tc.fail}
			c := collector{store, "test", func() time.Time { return time.Unix(0, 0) }}
			response, err := c.handle(context.Background(), events.APIGatewayProxyRequest{HTTPMethod: "POST", Body: tc.body, IsBase64Encoded: tc.encoded})
			if err != nil || response.StatusCode != tc.status || len(store.keys) != tc.count {
				t.Fatalf("response=%+v writes=%d err=%v", response, len(store.keys), err)
			}
			for _, key := range store.keys {
				if !strings.HasPrefix(key, "flutter-console-errors/1970/01/01/") {
					t.Fatal(key)
				}
			}
			if len(store.keys) == 2 && store.keys[0] == store.keys[1] {
				t.Fatal("duplicate object key")
			}
		})
	}
}

func TestLegacyErrorMessageRemainsReadableByHarvester(t *testing.T) {
	storage := &fakeStore{}
	c := collector{storage, "bucket", func() time.Time { return time.Unix(0, 0) }}
	response, _ := c.handle(context.Background(), events.APIGatewayProxyRequest{HTTPMethod: "POST", Body: `{"errorMessage":"console error","errorType":"flutter"}`})
	if response.StatusCode != 200 || len(storage.bodies) != 1 || !strings.Contains(storage.bodies[0], `"error":"console error"`) || !strings.Contains(storage.bodies[0], `"errorId":`) || !strings.Contains(response.Body, `"errorId":`) {
		t.Fatal(response, storage.bodies)
	}
}
