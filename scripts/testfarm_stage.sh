#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${REPO_ROOT}"

VENV_DIR="${REPO_ROOT}/.venv"
if [[ ! -x "${VENV_DIR}/bin/testfarm-stage" ]]; then
  python3 -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/pip" install --quiet --upgrade pip
  "${VENV_DIR}/bin/pip" install --quiet -e "${REPO_ROOT}/tools[dev]"
fi

mkdir -p "${REPO_ROOT}/artifacts/testfarm"
export PYTHONUNBUFFERED=1
exec "${VENV_DIR}/bin/testfarm-stage" "$@"
