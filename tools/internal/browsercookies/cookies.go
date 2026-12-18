// Package browsercookies preserves the existing JSON format for locally saved browser authentication.
package browsercookies

import (
	"context"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/chromedp/cdproto/cdp"
	"github.com/chromedp/cdproto/network"
	"github.com/chromedp/chromedp"
)

type Cookie struct {
	Name     string  `json:"name"`
	Value    string  `json:"value"`
	Domain   string  `json:"domain"`
	Path     string  `json:"path"`
	Expires  float64 `json:"expires,omitempty"`
	HTTPOnly bool    `json:"httpOnly"`
	Secure   bool    `json:"secure"`
	SameSite string  `json:"sameSite,omitempty"`
}

func Path(projectRoot string) string {
	return filepath.Join(projectRoot, "config", "wapost-subscription-cookies.json")
}

func (cookie Cookie) parameters() network.SetCookieParams {
	params := network.SetCookieParams{
		Name: cookie.Name, Value: cookie.Value, Domain: cookie.Domain, Path: cookie.Path,
		HTTPOnly: &cookie.HTTPOnly, Secure: &cookie.Secure,
		SameSite: network.CookieSameSite(cookie.SameSite),
	}
	if cookie.Expires > 0 {
		params.Expires = cdp.TimeSinceEpoch(cookie.Expires)
	}
	return params
}

// IsWashingtonPost matches the actual HTTP(S) host, rather than text in a URL.
func IsWashingtonPost(raw string) bool {
	parsed, err := url.Parse(raw)
	if err != nil || (parsed.Scheme != "https" && parsed.Scheme != "http") {
		return false
	}
	host := strings.TrimSuffix(strings.ToLower(parsed.Hostname()), ".")
	return host == "washingtonpost.com" || strings.HasSuffix(host, ".washingtonpost.com")
}

func Read(path string) ([]Cookie, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read cookies: %w", err)
	}
	var cookies []Cookie
	if err := json.Unmarshal(data, &cookies); err != nil {
		return nil, fmt.Errorf("invalid cookie file format")
	}
	return cookies, nil
}

// Save atomically replaces even a previously world-readable cookie file with a private file.
func Save(path string, cookies []Cookie) error {
	file, err := os.CreateTemp(filepath.Dir(path), ".cookies-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	encoder := json.NewEncoder(file)
	encoder.SetIndent("", "  ")
	if err := encoder.Encode(cookies); err != nil {
		file.Close()
		return err
	}
	if err := file.Close(); err != nil {
		return err
	}
	return os.Rename(file.Name(), path)
}

// Capture returns cookies relevant to the explicit page URL.
func Capture(ctx context.Context, pageURL string) ([]Cookie, error) {
	return chromedp.Run(ctx, func(ctx context.Context, target *chromedp.Target) ([]Cookie, error) {
		result, err := cdp.Call(ctx, target, network.GetCookies, network.GetCookiesParams{URLs: []string{pageURL}})
		if err != nil {
			return nil, fmt.Errorf("browser cookie capture failed")
		}
		cookies := make([]Cookie, 0, len(result.Cookies))
		for _, cookie := range result.Cookies {
			cookies = append(cookies, Cookie{Name: cookie.Name, Value: cookie.Value,
				Domain: cookie.Domain, Path: cookie.Path, Expires: cookie.Expires,
				HTTPOnly: cookie.HTTPOnly, Secure: cookie.Secure, SameSite: cookie.SameSite.String()})
		}
		return cookies, nil
	})
}

// Restore maintains scope, security attributes and expiration. Expired cookies cannot become session cookies.
func Restore(ctx context.Context, cookies []Cookie) error {
	valid := make([]Cookie, 0, len(cookies))
	now := float64(time.Now().Unix())
	for _, cookie := range cookies {
		if cookie.Expires <= 0 || cookie.Expires > now {
			valid = append(valid, cookie)
		}
	}
	if len(valid) == 0 {
		return fmt.Errorf("no unexpired browser cookies available")
	}
	return chromedp.Do(ctx, chromedp.Func(func(ctx context.Context, target *chromedp.Target) error {
		for i, cookie := range valid {
			if _, err := cdp.Call(ctx, target, network.SetCookie, cookie.parameters()); err != nil {
				// A protocol error can contain the cookie value; never pass it to logs.
				return fmt.Errorf("browser cookie restore failed at index %d", i)
			}
		}
		return nil
	}))
}
