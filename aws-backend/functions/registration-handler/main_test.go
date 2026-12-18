package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"testing"
	"time"

	"github.com/aws/aws-lambda-go/events"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/cognitoidentityprovider"
	cognito "github.com/aws/aws-sdk-go-v2/service/cognitoidentityprovider/types"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	s3types "github.com/aws/aws-sdk-go-v2/service/s3/types"
	"github.com/aws/smithy-go"
)

const id = "1098a027-ef42-43b7-b10b-cc625c78d65a"

var token = strings.Repeat("a", 64)

type fakeStore struct {
	body            string
	version, writes int
	conflict        bool
	indexBody       string
	indexError      error
	noETag          bool
}

func (f *fakeStore) GetObject(_ context.Context, in *s3.GetObjectInput, _ ...func(*s3.Options)) (*s3.GetObjectOutput, error) {
	if *in.Key == "invitations/tokens/index.json" {
		if f.indexError != nil {
			return nil, f.indexError
		}
		if f.indexBody != "" {
			return &s3.GetObjectOutput{Body: io.NopCloser(strings.NewReader(f.indexBody))}, nil
		}
		return &s3.GetObjectOutput{Body: io.NopCloser(strings.NewReader(`{"active":["` + id + `"]}`))}, nil
	}
	if f.noETag {
		return &s3.GetObjectOutput{Body: io.NopCloser(strings.NewReader(f.body))}, nil
	}
	return &s3.GetObjectOutput{Body: io.NopCloser(strings.NewReader(f.body)), ETag: aws.String(fmt.Sprint(f.version))}, nil
}
func (f *fakeStore) PutObject(_ context.Context, in *s3.PutObjectInput, _ ...func(*s3.Options)) (*s3.PutObjectOutput, error) {
	if f.conflict || aws.ToString(in.IfMatch) != fmt.Sprint(f.version) {
		return nil, &smithy.GenericAPIError{Code: "PreconditionFailed"}
	}
	data, err := io.ReadAll(in.Body)
	if err != nil {
		return nil, err
	}
	f.body = string(data)
	f.version++
	f.writes++
	return &s3.PutObjectOutput{ETag: aws.String(fmt.Sprint(f.version))}, nil
}
func (f *fakeStore) status() string {
	var v invitation
	_ = json.Unmarshal([]byte(f.body), &v)
	return v.Status
}

type fakePool struct {
	creates, sets     int
	createErr, setErr error
	createdUser       *cognito.UserType
}

func (p *fakePool) AdminCreateUser(_ context.Context, in *cognitoidentityprovider.AdminCreateUserInput, opts ...func(*cognitoidentityprovider.Options)) (*cognitoidentityprovider.AdminCreateUserOutput, error) {
	p.creates++
	config := cognitoidentityprovider.Options{}
	for _, opt := range opts {
		opt(&config)
	}
	if config.Retryer == nil || config.Retryer.MaxAttempts() != 1 {
		return nil, errors.New("creation retries not disabled")
	}
	if in.ForceAliasCreation || in.MessageAction != cognito.MessageActionTypeSuppress {
		return nil, errors.New("unsafe creation")
	}
	if p.createErr != nil {
		return nil, p.createErr
	}
	if p.createdUser != nil {
		return &cognitoidentityprovider.AdminCreateUserOutput{User: p.createdUser}, nil
	}
	return &cognitoidentityprovider.AdminCreateUserOutput{User: &cognito.UserType{Username: in.Username, Attributes: []cognito.AttributeType{{Name: aws.String("sub"), Value: aws.String("new-sub")}}}}, nil
}
func (p *fakePool) AdminSetUserPassword(_ context.Context, in *cognitoidentityprovider.AdminSetUserPasswordInput, _ ...func(*cognitoidentityprovider.Options)) (*cognitoidentityprovider.AdminSetUserPasswordOutput, error) {
	p.sets++
	if !in.Permanent {
		return nil, errors.New("not permanent")
	}
	return &cognitoidentityprovider.AdminSetUserPasswordOutput{}, p.setErr
}
func TestRegistration(t *testing.T) {
	for _, tc := range []struct {
		name, invitationState, email, expectedState string
		expires                                     int64
		conflict                                    bool
		createErr, setErr                           error
		status, creates, sets                       int
	}{
		{"valid", "pending", "a@example.org", "used", 100, false, nil, nil, 201, 1, 1},
		{"wrong email", "pending", "b@example.org", "pending", 100, false, nil, nil, 401, 0, 0},
		{"expired", "pending", "a@example.org", "pending", 1, false, nil, nil, 401, 0, 0},
		{"used", "used", "a@example.org", "used", 100, false, nil, nil, 401, 0, 0},
		{"competing claim", "pending", "a@example.org", "pending", 100, true, nil, nil, 401, 0, 0},
		{"duplicate user", "pending", "a@example.org", "pending", 100, false, &cognito.UsernameExistsException{}, nil, 409, 1, 0},
		{"duplicate alias", "pending", "a@example.org", "pending", 100, false, &cognito.AliasExistsException{}, nil, 409, 1, 0},
		{"invalid password", "pending", "a@example.org", "pending", 100, false, &cognito.InvalidPasswordException{}, nil, 400, 1, 0},
		{"uncertain creation", "pending", "a@example.org", "registering", 100, false, errors.New("timeout"), nil, 503, 1, 0},
		{"password failure", "pending", "a@example.org", "registering", 100, false, nil, errors.New("timeout"), 503, 1, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			store := &fakeStore{body: fmt.Sprintf(`{"id":%q,"token":%q,"email":"a@example.org","status":%q,"expiresAt":%d,"metadata":{"preserve":"yes"}}`, id, token, tc.invitationState, tc.expires), version: 1, conflict: tc.conflict}
			pool := &fakePool{createErr: tc.createErr, setErr: tc.setErr}
			r := registrar{store, pool, "bucket", "pool", func() time.Time { return time.Unix(5, 0) }}
			reqBody, _ := json.Marshal(registrationRequest{Token: token, Email: tc.email, Password: "TestPass1"})
			req := events.APIGatewayProxyRequest{HTTPMethod: "POST", Body: string(reqBody)}
			response, err := r.handle(context.Background(), req)
			if err != nil || response.StatusCode != tc.status || store.status() != tc.expectedState || pool.creates != tc.creates || pool.sets != tc.sets {
				t.Fatalf("response=%+v err=%v state=%s creates=%d sets=%d", response, err, store.status(), pool.creates, pool.sets)
			}
			if !strings.Contains(store.body, `"preserve":"yes"`) || strings.Contains(store.body, "TestPass1") {
				t.Fatal("invitation metadata or secret handling failed")
			}
			if tc.expectedState == "registering" || tc.expectedState == "used" {
				again, _ := r.handle(context.Background(), req)
				if again.StatusCode != 401 || pool.creates != tc.creates || pool.sets != tc.sets {
					t.Fatal("replay permitted", again)
				}
			}
		})
	}
}

func TestRegistrationRejectsInvalidRequestsWithoutProviderCalls(t *testing.T) {
	r := registrar{now: time.Now}
	valid, _ := json.Marshal(registrationRequest{Token: token, Email: "a@example.org", Password: "TestPass1"})
	for _, tc := range []struct {
		method, body string
		encoded      bool
		status       int
	}{
		{"OPTIONS", "", false, 200},
		{"GET", "", false, 405},
		{"POST", "%%%", true, 400},
		{"POST", `{"token":"short","email":"a@example.org","password":"TestPass1"}`, false, 400},
		{"POST", `not-json`, false, 400},
		{"POST", strings.Repeat("x", base64.StdEncoding.EncodedLen(maxRequestBytes)+1), false, 413},
		{"POST", base64.StdEncoding.EncodeToString(valid), true, 503},
		{"POST", string(valid), false, 503},
	} {
		response, err := r.handle(context.Background(), events.APIGatewayProxyRequest{HTTPMethod: tc.method, Body: tc.body, IsBase64Encoded: tc.encoded})
		if err != nil || response.StatusCode != tc.status {
			t.Fatalf("method=%s expected=%d response=%+v err=%v", tc.method, tc.status, response, err)
		}
	}
}

func TestRegistrationFailsClosedOnCorruptOrUnavailableInvitationState(t *testing.T) {
	valid := fmt.Sprintf(`{"id":%q,"token":%q,"email":"a@example.org","status":"pending","expiresAt":100}`, id, token)
	for _, tc := range []struct {
		name   string
		store  fakeStore
		status int
	}{
		{"missing index", fakeStore{indexError: &s3types.NoSuchKey{}}, 401},
		{"index read denied", fakeStore{indexError: errors.New("denied")}, 503},
		{"malformed index", fakeStore{indexBody: "bad-json"}, 503},
		{"invalid index entry", fakeStore{indexBody: `{"active":["../unsafe"]}`}, 503},
		{"corrupt record", fakeStore{body: "bad-json"}, 503},
		{"missing ETag", fakeStore{body: valid, noETag: true}, 503},
	} {
		t.Run(tc.name, func(t *testing.T) {
			pool := &fakePool{}
			r := registrar{&tc.store, pool, "bucket", "pool", func() time.Time { return time.Unix(5, 0) }}
			body, _ := json.Marshal(registrationRequest{Token: token, Email: "a@example.org", Password: "TestPass1"})
			resp, _ := r.handle(context.Background(), events.APIGatewayProxyRequest{HTTPMethod: "POST", Body: string(body)})
			if resp.StatusCode != tc.status || pool.creates != 0 || tc.store.writes != 0 {
				t.Fatal(resp, pool, &tc.store)
			}
		})
	}
}

func TestRegistrationNeverResetsUnexpectedUser(t *testing.T) {
	for _, user := range []*cognito.UserType{{Username: aws.String("different")}, {Username: aws.String("invite-" + id)}} {
		store := &fakeStore{body: fmt.Sprintf(`{"id":%q,"token":%q,"email":"a@example.org","status":"pending","expiresAt":100}`, id, token), version: 1}
		pool := &fakePool{createdUser: user}
		r := registrar{store, pool, "bucket", "pool", func() time.Time { return time.Unix(5, 0) }}
		body, _ := json.Marshal(registrationRequest{Token: token, Email: "a@example.org", Password: "TestPass1"})
		resp, _ := r.handle(context.Background(), events.APIGatewayProxyRequest{HTTPMethod: "POST", Body: string(body)})
		if resp.StatusCode != 503 || pool.creates != 1 || pool.sets != 0 || store.status() != "registering" {
			t.Fatal(resp, pool, store)
		}
	}
}
