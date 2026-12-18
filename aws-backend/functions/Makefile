# Compatibility entry points for the canonical, reviewed Lambda release workflow.
.PHONY: build clean deps deploy test health-local package dev prod

build:
	../../scripts/aws/build-packages.sh --all

# Retain content-addressed release ZIPs and receipts for recovery.
clean:
	../../scripts/aws/build-packages.sh --clean

deps:
	go mod download
	go mod verify

test:
	go test ./...

health-local:
	cd health && go run .

package: build

dev: build

prod: test build

# Preview only. Plan and apply are explicit operations in the infrastructure command.
deploy:
	../../scripts/aws/deploy-infrastructure.sh --diff
