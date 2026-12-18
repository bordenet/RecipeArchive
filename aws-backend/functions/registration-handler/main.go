package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/mail"
	"os"
	"strings"
	"time"

	"github.com/aws/aws-lambda-go/events"
	"github.com/aws/aws-lambda-go/lambda"
	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/cognitoidentityprovider"
	cognito "github.com/aws/aws-sdk-go-v2/service/cognitoidentityprovider/types"
	"github.com/aws/aws-sdk-go-v2/service/s3"
	s3types "github.com/aws/aws-sdk-go-v2/service/s3/types"
	"github.com/aws/smithy-go"
	"github.com/google/uuid"
)

const maxRequestBytes = 16 * 1024
const maxRecordBytes = 1024 * 1024
const maxInvitations = 1000

type objectStore interface {
	GetObject(context.Context, *s3.GetObjectInput, ...func(*s3.Options)) (*s3.GetObjectOutput, error)
	PutObject(context.Context, *s3.PutObjectInput, ...func(*s3.Options)) (*s3.PutObjectOutput, error)
}
type userPool interface {
	AdminCreateUser(context.Context, *cognitoidentityprovider.AdminCreateUserInput, ...func(*cognitoidentityprovider.Options)) (*cognitoidentityprovider.AdminCreateUserOutput, error)
	AdminSetUserPassword(context.Context, *cognitoidentityprovider.AdminSetUserPasswordInput, ...func(*cognitoidentityprovider.Options)) (*cognitoidentityprovider.AdminSetUserPasswordOutput, error)
}
type registrationRequest struct {
	Token    string `json:"token"`
	Email    string `json:"email"`
	Password string `json:"password"`
	Username string `json:"username"`
}
type invitation struct {
	ID        string `json:"id"`
	Email     string `json:"email"`
	Token     string `json:"token"`
	Status    string `json:"status"`
	ExpiresAt int64  `json:"expiresAt"`
}
type storedInvitation struct {
	invitation
	key  string
	etag string
	body []byte
}
type registrar struct {
	storage      objectStore
	cognito      userPool
	bucket, pool string
	now          func() time.Time
}

var errInvalidInvitation = errors.New("invalid invitation")

func respond(status int, data any) events.APIGatewayProxyResponse {
	body, _ := json.Marshal(data)
	return events.APIGatewayProxyResponse{StatusCode: status, Body: string(body), Headers: map[string]string{
		"Content-Type": "application/json", "Access-Control-Allow-Origin": "https://recipearchive.com", "Access-Control-Allow-Methods": "POST, OPTIONS", "Access-Control-Allow-Headers": "Content-Type", "Cache-Control": "no-store",
	}}
}
func failure(status int, code, message string) events.APIGatewayProxyResponse {
	return respond(status, map[string]any{"error": map[string]string{"code": code, "message": message}})
}
func validRequest(req registrationRequest) bool {
	decoded, err := hex.DecodeString(req.Token)
	if err != nil || len(decoded) != 32 {
		return false
	}
	email, err := mail.ParseAddress(req.Email)
	if err != nil || email.Address != req.Email || len(req.Email) > 254 {
		return false
	}
	if len(req.Password) < 8 || len(req.Password) > 256 || len(req.Username) > 128 || strings.ContainsAny(req.Username, "@\r\n\t ") {
		return false
	}
	return true
}
func (r registrar) read(ctx context.Context, key string) ([]byte, string, error) {
	result, err := r.storage.GetObject(ctx, &s3.GetObjectInput{Bucket: aws.String(r.bucket), Key: aws.String(key)})
	if err != nil {
		return nil, "", err
	}
	defer result.Body.Close()
	body, err := io.ReadAll(io.LimitReader(result.Body, maxRecordBytes+1))
	if err != nil || len(body) > maxRecordBytes {
		return nil, "", fmt.Errorf("invalid invitation record")
	}
	return body, aws.ToString(result.ETag), nil
}
func (r registrar) find(ctx context.Context, req registrationRequest) (storedInvitation, error) {
	// Use the same token index that the existing invitation-manager-s3 writes.
	raw, _, err := r.read(ctx, "invitations/tokens/index.json")
	if err != nil {
		var missing *s3types.NoSuchKey
		if errors.As(err, &missing) {
			return storedInvitation{}, errInvalidInvitation
		}
		return storedInvitation{}, err
	}
	var index struct {
		Active []string `json:"active"`
	}
	if err := json.Unmarshal(raw, &index); err != nil || len(index.Active) > maxInvitations {
		return storedInvitation{}, fmt.Errorf("invalid invitation index")
	}
	for _, id := range index.Active {
		if _, err := uuid.Parse(id); err != nil {
			return storedInvitation{}, fmt.Errorf("invalid invitation ID")
		}
		key := "invitations/tokens/" + id + ".json"
		raw, etag, err := r.read(ctx, key)
		if err != nil {
			var missing *s3types.NoSuchKey
			if errors.As(err, &missing) {
				continue
			}
			return storedInvitation{}, err
		}
		var inv invitation
		if err := json.Unmarshal(raw, &inv); err != nil || inv.ID != id || etag == "" {
			return storedInvitation{}, fmt.Errorf("invalid invitation record")
		}
		if subtle.ConstantTimeCompare([]byte(inv.Token), []byte(req.Token)) != 1 {
			continue
		}
		if !strings.EqualFold(inv.Email, req.Email) || inv.Status != "pending" || inv.ExpiresAt <= r.now().Unix() {
			return storedInvitation{}, errInvalidInvitation
		}
		return storedInvitation{inv, key, etag, raw}, nil
	}
	return storedInvitation{}, errInvalidInvitation
}
func (r registrar) replace(ctx context.Context, key, etag string, body []byte) (string, error) {
	if etag == "" {
		return "", fmt.Errorf("missing conditional object version")
	}
	out, err := r.storage.PutObject(ctx, &s3.PutObjectInput{Bucket: aws.String(r.bucket), Key: aws.String(key), Body: bytes.NewReader(body), ContentType: aws.String("application/json"), IfMatch: aws.String(etag)})
	if err != nil {
		return "", err
	}
	if aws.ToString(out.ETag) == "" {
		return "", fmt.Errorf("missing updated invitation version")
	}
	return *out.ETag, nil
}
func isConflict(err error) bool {
	var api smithy.APIError
	return errors.As(err, &api) && (api.ErrorCode() == "PreconditionFailed" || api.ErrorCode() == "ConditionalRequestConflict" || api.ErrorCode() == "NoSuchKey")
}
func (r registrar) handle(ctx context.Context, request events.APIGatewayProxyRequest) (events.APIGatewayProxyResponse, error) {
	if request.HTTPMethod == http.MethodOptions {
		return respond(http.StatusOK, map[string]string{"message": "OK"}), nil
	}
	if request.HTTPMethod != http.MethodPost {
		return failure(http.StatusMethodNotAllowed, "METHOD_NOT_ALLOWED", "POST required"), nil
	}
	if len(request.Body) > base64.StdEncoding.EncodedLen(maxRequestBytes) {
		return failure(http.StatusRequestEntityTooLarge, "INVALID_REQUEST", "Registration body is too large"), nil
	}
	body := []byte(request.Body)
	if request.IsBase64Encoded {
		var err error
		body, err = base64.StdEncoding.DecodeString(request.Body)
		if err != nil {
			return failure(http.StatusBadRequest, "INVALID_REQUEST", "Invalid request encoding"), nil
		}
	}
	var req registrationRequest
	if len(body) > maxRequestBytes || json.Unmarshal(body, &req) != nil || !validRequest(req) {
		return failure(http.StatusBadRequest, "INVALID_REQUEST", "Invalid registration fields"), nil
	}
	if r.storage == nil || r.cognito == nil || r.bucket == "" || r.pool == "" {
		return failure(http.StatusServiceUnavailable, "UNAVAILABLE", "Registration temporarily unavailable"), nil
	}
	record, err := r.find(ctx, req)
	if errors.Is(err, errInvalidInvitation) {
		return failure(http.StatusUnauthorized, "INVALID_INVITATION", "Invalid or expired invitation"), nil
	}
	if err != nil {
		return failure(http.StatusServiceUnavailable, "UNAVAILABLE", "Registration temporarily unavailable"), nil
	}
	username := req.Username
	if username == "" {
		username = "invite-" + record.ID
	}
	// Preserve unknown fields in the canonical invitation. The conditional claim
	// prevents a competing request from using the same invitation while we call Cognito.
	var payload map[string]any
	if err := json.Unmarshal(record.body, &payload); err != nil {
		return failure(http.StatusServiceUnavailable, "UNAVAILABLE", "Registration temporarily unavailable"), nil
	}
	payload["status"] = "registering"
	payload["registrationUsername"] = username
	payload["registrationStartedAt"] = r.now().Unix()
	claimed, _ := json.Marshal(payload)
	etag, err := r.replace(ctx, record.key, record.etag, claimed)
	if isConflict(err) {
		return failure(http.StatusUnauthorized, "INVALID_INVITATION", "Invitation is no longer available"), nil
	}
	if err != nil {
		return failure(http.StatusServiceUnavailable, "UNAVAILABLE", "Registration temporarily unavailable"), nil
	}
	created, err := r.cognito.AdminCreateUser(ctx, &cognitoidentityprovider.AdminCreateUserInput{
		UserPoolId: aws.String(r.pool), Username: aws.String(username), TemporaryPassword: aws.String(req.Password),
		MessageAction: cognito.MessageActionTypeSuppress, ForceAliasCreation: false,
		UserAttributes: []cognito.AttributeType{{Name: aws.String("email"), Value: aws.String(record.Email)}, {Name: aws.String("email_verified"), Value: aws.String("true")}},
	}, func(options *cognitoidentityprovider.Options) { options.Retryer = aws.NopRetryer{} })
	if err != nil {
		// AdminCreateUser uses a single attempt. These explicit rejections
		// guarantee there was no newly created user. Release
		// the invitation claim only with its current ETag. Uncertain provider
		// failures remain claimed for operator reconciliation.
		var exists *cognito.UsernameExistsException
		var alias *cognito.AliasExistsException
		var invalid *cognito.InvalidPasswordException
		if errors.As(err, &exists) || errors.As(err, &alias) || errors.As(err, &invalid) {
			if _, restoreErr := r.replace(ctx, record.key, etag, record.body); restoreErr != nil {
				return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
			}
			if invalid != nil {
				return failure(http.StatusBadRequest, "INVALID_PASSWORD", "Password does not meet the account policy"), nil
			}
			return failure(http.StatusConflict, "USER_EXISTS", "A user with that email or username already exists"), nil
		}
		return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
	}
	// Never set a password on an existing user or on a different username
	// returned by a provider. Save the new identity's sub for recovery first.
	if created.User == nil || aws.ToString(created.User.Username) != username {
		return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
	}
	var sub string
	for _, attribute := range created.User.Attributes {
		if aws.ToString(attribute.Name) == "sub" {
			sub = aws.ToString(attribute.Value)
		}
	}
	if sub == "" {
		return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
	}
	payload["registrationUserSub"] = sub
	claimed, _ = json.Marshal(payload)
	etag, err = r.replace(ctx, record.key, etag, claimed)
	if err != nil {
		return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
	}
	_, err = r.cognito.AdminSetUserPassword(ctx, &cognitoidentityprovider.AdminSetUserPasswordInput{UserPoolId: aws.String(r.pool), Username: aws.String(username), Password: aws.String(req.Password), Permanent: true})
	if err != nil {
		return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
	}
	payload["status"] = "used"
	payload["usedAt"] = r.now().Unix()
	delete(payload, "registrationStartedAt")
	delete(payload, "registrationUsername")
	delete(payload, "registrationUserSub")
	used, _ := json.Marshal(payload)
	if _, err = r.replace(ctx, record.key, etag, used); err != nil {
		return failure(http.StatusServiceUnavailable, "RECONCILIATION_REQUIRED", "Registration requires reconciliation"), nil
	}
	return respond(http.StatusCreated, map[string]string{"message": "Registration successful"}), nil
}
func main() {
	lambda.Start(func(ctx context.Context, req events.APIGatewayProxyRequest) (events.APIGatewayProxyResponse, error) {
		cfg, err := config.LoadDefaultConfig(ctx)
		if err != nil {
			return failure(http.StatusServiceUnavailable, "UNAVAILABLE", "Registration temporarily unavailable"), nil
		}
		return (registrar{s3.NewFromConfig(cfg), cognitoidentityprovider.NewFromConfig(cfg), os.Getenv("S3_RECIPE_STORAGE_BUCKET"), os.Getenv("COGNITO_USER_POOL_ID"), time.Now}).handle(ctx, req)
	})
}
