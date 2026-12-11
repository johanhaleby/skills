#!/usr/bin/env bash
set -euo pipefail

source "$(dirname "$0")/lib/release.sh"

# Publishes before announcing, so a failed upload is never announced.
deploy() {
    publish_release "$1"
    echo "deployed $1"
}

deploy "$1"
