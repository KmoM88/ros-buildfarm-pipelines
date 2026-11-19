#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

ensure_host_dirs() {
  mkdir -p artifacts/secrets/data_bags artifacts/metrics && chmod 700 artifacts/secrets
}

cmd="${1:-}"
if [[ -z "${cmd}" || "${cmd}" == "-h" || "${cmd}" == "--help" ]]; then
  echo "Usage: scripts/lab.sh <up|down|build|ps|lab-ctl|farm-storage|chaos-runner|metrics-report|prod-baseline> [args...]"
  exit 0
fi
shift

case "${cmd}" in
  up) ensure_host_dirs; exec docker compose -f docker/compose.yaml up -d "$@" ;;
  build) ensure_host_dirs; exec docker compose -f docker/compose.yaml build "$@" ;;
  down | ps) exec docker compose -f docker/compose.yaml "${cmd}" "$@" ;;
  lab-ctl | farm-storage | chaos-runner | metrics-report | prod-baseline)
    ensure_host_dirs
    docker compose -f docker/compose.yaml up -d
    exec docker exec -w /workspace rosbf-tools "/opt/venv/bin/${cmd}" "$@"
    ;;
  *) echo "Unknown command: ${cmd}" >&2; exit 2 ;;
esac
