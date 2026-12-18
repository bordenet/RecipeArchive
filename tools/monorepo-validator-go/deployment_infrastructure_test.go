package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestDeploymentInfrastructureRequiresEveryReadback(t *testing.T) {
	root := t.TempDir()
	scripts := []string{"scripts/aws/deploy-infrastructure.sh", "scripts/manage-api-routes.sh", "scripts/web/deploy.sh"}
	for _, script := range scripts {
		path := filepath.Join(root, script)
		if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte("#!/bin/bash\nexit 0\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	if !validateDeploymentInfrastructure(root) {
		t.Fatal("complete provider fixture failed")
	}
	for _, script := range scripts {
		path := filepath.Join(root, script)
		if err := os.WriteFile(path, []byte("#!/bin/bash\nexit 253\n"), 0600); err != nil {
			t.Fatal(err)
		}
		if validateDeploymentInfrastructure(root) {
			t.Fatalf("readback failure in %s reported success", script)
		}
		if err := os.WriteFile(path, []byte("#!/bin/bash\nexit 0\n"), 0600); err != nil {
			t.Fatal(err)
		}
	}
}
