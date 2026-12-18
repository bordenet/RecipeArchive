#!/usr/bin/env bash
# The admin endpoint mutator is retired. Route changes belong in CDK.
case "${1:-}" in
    -h|--help) echo 'Admin endpoints are managed by the reviewed CDK infrastructure deployment.'; exit 0 ;;
    *) echo 'Admin endpoint mutation retired. Use deploy-infrastructure.sh to prepare and apply a reviewed plan.' >&2; exit 1 ;;
esac
