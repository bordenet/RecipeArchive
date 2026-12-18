package main

import "fmt"

// Deployment acceptance uses the same exact-target, read-only checks as release commands.
func validateDeploymentInfrastructure(projectRoot string) bool {
	fmt.Println("\n=== DEPLOYMENT INFRASTRUCTURE ===")
	checks := []struct {
		name    string
		command string
		arg     string
	}{
		{"CloudFormation assembly and installed resources", "scripts/aws/deploy-infrastructure.sh", "--verify"},
		{"API Gateway deployed integrations and authorization", "scripts/manage-api-routes.sh", "validate"},
		{"Web distribution, bucket ownership and release pointers", "scripts/web/deploy.sh", "--inspect"},
	}
	passed := true
	for _, check := range checks {
		if _, err := runCommand(projectRoot, "bash", check.command, check.arg); err != nil {
			fmt.Printf("  ✗ %s (readback failed)\n", check.name)
			passed = false
		} else {
			fmt.Printf("  ✓ %s\n", check.name)
		}
	}
	return passed
}
