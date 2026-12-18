package main

import (
	"fmt"

	"github.com/spf13/cobra"
)

var deployAwsCmd = &cobra.Command{
	Use:   "aws [environment]",
	Short: "Use the reviewed AWS infrastructure release workflow",
	Args:  cobra.MaximumNArgs(1),
	RunE: func(cmd *cobra.Command, args []string) error {
		return fmt.Errorf("Use scripts/aws/deploy-infrastructure.sh --help or npm run deploy -- --help; infrastructure requires an exact reviewed change set")
	},
}
