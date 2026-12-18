package main

import (
	"strings"
	"testing"
)

func TestLegacyDeploymentCommandRequiresReviewedWorkflow(t *testing.T) {
	for _, args := range [][]string{nil, {"dev"}, {"staging"}, {"prod"}} {
		if err := deployAwsCmd.RunE(deployAwsCmd, args); err == nil || !strings.Contains(err.Error(), "reviewed change set") {
			t.Fatalf("legacy deployment command allowed unreviewed operation: %v", args)
		}
	}
}
