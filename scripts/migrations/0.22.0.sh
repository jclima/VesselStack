#!/bin/bash
# 0.22.0: record the sign-in mode on a boat that has none. Easy sign-in is the default for everyone;
# a boat with Secure app access stays strict. A mode that is already recorded is never changed.
# install.sh also runs this step itself, so it applies before VERSION reaches 0.22.0.
#
# Usage: 0.22.0.sh ENV_FILE

set -euo pipefail

ENV_FILE=${1:?Usage: 0.22.0.sh ENV_FILE}
TREE=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
setting() { python3 -I "$TREE/common/env_file.py" get "$ENV_FILE" "$1"; }

mode=$(setting VESSELSTACK_ACCESS_MODE)
[ -z "$mode" ] || exit 0
secure=$(setting SECURE_APP_ACCESS)
if [ "$secure" = true ]; then
    python3 -I -B "$TREE/scripts/lib/access_env.py" "$ENV_FILE" strict
    echo "Sign-in mode: strict (Secure app access is on). The Control Panel address is unchanged."
    exit 0
fi

# The owner's existing Control Panel passphrase also opens Boat Chat. Only its hash is copied, by the
# sign-in helper (which writes Boat Chat's store as the service user). A failure here does not stop the
# update: the installer repeats this copy.
root=$(setting VESSELSTACK_ROOT)
data=$(setting VESSELSTACK_DATA)
if [ -n "$root" ] && [ -n "$data" ] && [ -f "$root/common/vesselstack_authctl.py" ]; then
    env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE=easy \
        python3 -I -B "$root/common/vesselstack_authctl.py" passphrase sync boat </dev/null \
        || echo "WARNING: Boat Chat did not get the boat code. Run: sudo vesselstackctl access easy" >&2
fi
if ! python3 -I -B "$TREE/scripts/lib/access_env.py" "$ENV_FILE" easy --lan; then
    # The boat is not easy, so Boat Chat must not keep the copy made above.
    if [ -n "$root" ] && [ -n "$data" ] && [ -f "$root/common/vesselstack_authctl.py" ]; then
        env VESSELSTACK_ROOT="$root" VESSELSTACK_DATA="$data" VESSELSTACK_ACCESS_MODE=strict \
            python3 -I -B "$root/common/vesselstack_authctl.py" passphrase sync boat </dev/null || true
    fi
    exit 1
fi
# Said here, at the moment of change: an update that fails later must not leave the owner uninformed.
echo "Sign-in mode: easy. The Control Panel is on the boat network over plain HTTP unless you had set a specific"
echo "address. To go back to the stricter sign-in: sudo vesselstackctl access strict"
