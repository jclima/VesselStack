#!/usr/bin/env bash
# Run the Python regression suite the way CI does: from the repository root, with a
# private (0700) temporary directory, Boat Chat state kept out of the source tree and
# no bytecode written. Extra arguments go to unittest, for example:
#   tests/run-python.sh -v
#   tests/run-python.sh -k test_env_file
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)

work=$(mktemp -d "${TMPDIR:-/tmp}/vesselstack-python-tests.XXXXXX")
chmod 0700 "$work"
cleanup() { rm -rf -- "$work"; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -m 0700 "$work/tmp" "$work/boat-chat-state"
export TMPDIR="$work/tmp"
export BOAT_CHAT_STATE_DIR="$work/boat-chat-state"
export PYTHONDONTWRITEBYTECODE=1

cd "$ROOT"
python3 -m unittest discover -s tests -p 'test_*.py' "$@"
