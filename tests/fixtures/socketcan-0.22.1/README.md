# SocketCAN files from VesselStack 0.22.1

Copies of what 0.22.1 installs, used by `tests/test_can_lifecycle.py` to check that this release keeps an
existing Signal K server's CAN interface up when an older release's code runs: the controller of a restored
0.22.1 backup, or 0.22.1 running the backup of the update to this release.

- `vesselstack-socketcan.service.in`: the 0.22.1 unit template, unchanged. 0.22.1 renders it with
  `@CAN_LINK_ARGS@` set to ` type can bitrate 250000 restart-ms 100`.
- `stop_stack.sh`: the 0.22.1 `stop_stack` function from `scripts/vesselstackctl`, unchanged except for a ShellCheck shell directive above the function. It stops
  `vesselstack-socketcan.service` in every Signal K mode.

They are test data only and are never installed.
