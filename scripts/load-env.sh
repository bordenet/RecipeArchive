#!/usr/bin/env bash
# Legacy local configuration loader. Release commands use deployment.sh instead.
if ! declare -F load_env_file >/dev/null; then
    source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib/common.sh"
fi
load_env_file "$(get_repo_root)/.env"
