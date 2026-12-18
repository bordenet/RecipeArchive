package browsercookies

import (
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/chromedp/cdproto/network"
	"github.com/chromedp/chromedp"
)

func TestCookieParametersPreserveAttributes(t *testing.T) {
	cookie := Cookie{Name: "session", Value: "fixture", Domain: "example.com", Path: "/recipes", Expires: 2000000000, HTTPOnly: true, Secure: true, SameSite: "Lax"}
	params := cookie.parameters()
	if params.Name != cookie.Name || params.Value != cookie.Value || params.Domain != cookie.Domain || params.Path != cookie.Path ||
		params.Expires.Float64() != cookie.Expires || !*params.HTTPOnly || !*params.Secure || params.SameSite != network.CookieSameSiteLax {
		t.Fatal("restored cookie lost its saved attributes")
	}
	cookie.Expires = -1
	if got := cookie.parameters().Expires; got != 0 {
		t.Fatal("session cookie must omit expiration")
	}
}

func TestSaveUsesPrivatePermissionsOnReplacement(t *testing.T) {
	path := filepath.Join(t.TempDir(), "cookies.json")
	if err := os.WriteFile(path, []byte("old"), 0644); err != nil {
		t.Fatal(err)
	}
	cookies := []Cookie{{Name: "auth", Value: "fixture", Domain: "example.com", Path: "/", HTTPOnly: true}}
	if err := Save(path, cookies); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if info.Mode().Perm() != 0600 {
		t.Errorf("cookie permissions = %o", info.Mode().Perm())
	}
	actual, err := Read(path)
	if err != nil || len(actual) != 1 || actual[0] != cookies[0] {
		t.Fatal("cookie round trip differed")
	}
}

func TestWashingtonPostHostMatching(t *testing.T) {
	for _, url := range []string{"https://washingtonpost.com/recipes/", "https://www.washingtonpost.com/recipes/", "https://WWW.WASHINGTONPOST.COM/recipes/"} {
		if !IsWashingtonPost(url) {
			t.Errorf("did not recognize %s", url)
		}
	}
	for _, url := range []string{"https://washingtonpost.com.evil.invalid/", "https://evil.invalid/washingtonpost.com", "https://washingtonpost.com@evil.invalid/", "invalid"} {
		if IsWashingtonPost(url) {
			t.Errorf("matched an unrelated host: %s", url)
		}
	}
}

func TestExpiredCookieDoesNotStartBrowserOrBecomeSession(t *testing.T) {
	for _, cookies := range [][]Cookie{nil, {{Name: "expired", Expires: float64(time.Now().Add(-time.Hour).Unix())}}} {
		if err := Restore(context.Background(), cookies); err == nil {
			t.Fatal("empty or expired cookie file was accepted")
		}
	}
}

func TestTypedCDPBrowserCookieRoundTrip(t *testing.T) {
	if os.Getenv("RECIPEARCHIVE_BROWSER_TEST") != "1" {
		t.Skip("set RECIPEARCHIVE_BROWSER_TEST=1 for the isolated Chrome fixture")
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/set" {
			http.SetCookie(w, &http.Cookie{Name: "fixture", Value: "restored", Path: "/", HttpOnly: true, Expires: time.Now().Add(time.Hour), SameSite: http.SameSiteLaxMode})
		}
		cookie, _ := r.Cookie("fixture")
		value := "missing"
		if cookie != nil {
			value = cookie.Value
		}
		_, _ = w.Write([]byte("<html><body>" + value + "</body></html>"))
	}))
	defer server.Close()

	newBrowser := func() (context.Context, context.CancelFunc) {
		alloc, cancelAlloc := chromedp.NewExecAllocator(context.Background(), chromedp.DefaultExecAllocatorOptions[:]...)
		ctx, cancel := chromedp.NewContext(alloc)
		limit, cancelLimit := context.WithTimeout(ctx, 30*time.Second)
		return limit, func() { cancelLimit(); cancel(); cancelAlloc() }
	}
	capture, closeCapture := newBrowser()
	defer closeCapture()
	if err := chromedp.Do(capture, chromedp.Navigate(server.URL+"/set"), chromedp.WaitVisible(chromedp.CSS("body"))); err != nil {
		t.Fatal(err)
	}
	cookies, err := Capture(capture, server.URL)
	if err != nil {
		t.Fatal(err)
	}
	if len(cookies) != 1 || cookies[0].Value != "restored" || !cookies[0].HTTPOnly || cookies[0].SameSite != "Lax" || cookies[0].Expires <= float64(time.Now().Unix()) {
		t.Fatal("cookie capture did not preserve browser attributes")
	}
	closeCapture()
	restore, closeRestore := newBrowser()
	defer closeRestore()
	if err := Restore(restore, cookies); err != nil {
		t.Fatal(err)
	}
	if err := chromedp.Do(restore, chromedp.Navigate(server.URL), chromedp.WaitVisible(chromedp.CSS("body"))); err != nil {
		t.Fatal(err)
	}
	value, err := chromedp.Run(restore, chromedp.Evaluate[string]("document.body.textContent"))
	if err != nil || value != "restored" {
		t.Fatalf("restored browser request = %q, %v", value, err)
	}
}
