#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
if [[ $# -lt 1 ]]; then
  echo "Usage: BUILD-RELEASE.sh --out NEW_DIRECTORY [--tag vVERSION]" >&2
  exit 2
fi
python -B "$ROOT/companion/source/scripts/build_source_release.py" "$@"
