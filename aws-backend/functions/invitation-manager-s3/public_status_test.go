package main

import (
	"bytes"
	"context"
	"encoding/json"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	"io"
	"strings"
	"testing"
	"time"
)

func TestPublicInvitationStatus(t *testing.T) {
	token := strings.Repeat("a", 64)
	for _, test := range []struct {
		name, input, state string
		expiry             int64
		status, lookups    int
	}{
		{"valid", token, "pending", 200, 200, 1},
		{"invalid token", "bad", "pending", 200, 404, 0},
		{"expired", token, "pending", 99, 410, 1},
		{"registered", token, "used", 200, 409, 1},
		{"claim in progress", token, "registering", 200, 409, 1},
	} {
		t.Run(test.name, func(t *testing.T) {
			calls := 0
			resp, err := publicInvitationStatus(context.Background(), test.input, time.Unix(100, 0), func(context.Context, string) (*InvitationToken, error) {
				calls++
				return &InvitationToken{ID: "private-id", Token: token, Email: "invite@example.com", InvitedBy: "private-admin", Status: test.state, ExpiresAt: test.expiry}, nil
			})
			if err != nil || resp.StatusCode != test.status || calls != test.lookups {
				t.Fatal(resp, err, calls)
			}
			if test.status == 200 {
				var data map[string]any
				if json.Unmarshal([]byte(resp.Body), &data) != nil || data["valid"] != true || data["email"] != "invite@example.com" || len(data) != 4 {
					t.Fatal(resp.Body)
				}
				if resp.Headers["Cache-Control"] != "no-store" {
					t.Fatal(resp.Headers)
				}
			}
		})
	}
}

type recordStore struct {
	state     string
	deletes   int
	condition string
}

func (s *recordStore) GetObject(_ context.Context, _ *s3.GetObjectInput, _ ...func(*s3.Options)) (*s3.GetObjectOutput, error) {
	body, _ := json.Marshal(InvitationToken{ID: "id", Token: "token", Status: s.state})
	return &s3.GetObjectOutput{Body: io.NopCloser(bytes.NewReader(body)), ETag: aws.String("revision")}, nil
}
func (s *recordStore) DeleteObject(_ context.Context, in *s3.DeleteObjectInput, _ ...func(*s3.Options)) (*s3.DeleteObjectOutput, error) {
	s.deletes++
	s.condition = aws.ToString(in.IfMatch)
	return &s3.DeleteObjectOutput{}, nil
}
func TestRevocationCannotDeleteClaimedInvitation(t *testing.T) {
	expected := &InvitationToken{ID: "id", Token: "token", Status: "pending"}
	for _, state := range []string{"pending", "registering", "used"} {
		store := &recordStore{state: state}
		err := deleteInvitationRecord(context.Background(), store, aws.String("bucket"), expected)
		if state == "pending" {
			if err != nil || store.deletes != 1 || store.condition != "revision" {
				t.Fatal(err, store)
			}
		} else if err == nil || store.deletes != 0 {
			t.Fatal(state, err, store)
		}
	}
}
