---
name: vesselstack-deploy
description: Verify and, only when explicitly requested, deliver a published stable VesselStack release or perform a same-version candidate replacement on an existing older Pi.
---

# VesselStack release verification and deployment

Use this skill for `./scripts/deliver.py verify vX.Y.Z` and
`./scripts/deliver.py deploy vX.Y.Z HOST [--replace-candidate FULL_SHA]
[--check-host | --apply]`. Treat verification as read-only. A deploy command
with no action flag is a local preview and makes no SSH connection. `--check-host`
is an explicit read-only SSH check using `sudo -n`; `--apply` is the explicit
host mutation boundary.

If the current checkout predates `scripts/deliver.py`, or its helper lacks
`--replace-candidate`, run `git worktree list --porcelain` and locate the
intended trusted worktree that supports the requested operation. Preserve
unrelated work in progress; do not silently copy files, switch branches, or
modify another worktree. Never interrupt an active restore or update. If the
candidate helper is unavailable, stop; do not fall back to the ordinary
`--apply` path.

## Verify a release

Before trusting assets, fetch `origin/main` and the exact tag from `origin`:

`git fetch origin "main:refs/remotes/origin/main" "refs/tags/vX.Y.Z:refs/tags/vX.Y.Z"`

If `refs/tags/vX.Y.Z` already exists locally, record its object ID before the
fetch and compare it afterward. A moved tag is a release-integrity failure:
stop, warn the maintainer, and never overwrite or force-update the local tag.

Then
require all of these gates:

1. `vX.Y.Z` is an annotated SSH-signed tag accepted by
   `scripts/verify-release-tag.sh`, has the expected tag-object name, points
   directly to the expected commit, and its commit is an ancestor of
   `origin/main`.
2. The tag matches `VERSION`. Download the release assets from GitHub by tag,
   including drafts (a draft is expected while CI is handing off a release),
   without silently substituting `latest` or another tag.
3. Verify both published checksum files: the archive against
   `vesselstack-X.Y.Z.tar.gz.sha256` and the pinned installer against
   `get-vesselstack.sh.sha256`. Compare the archive's unpacked paths, file
   contents, executable bits and `COMMIT`/`BUILD_INFO` metadata with the signed
   tag's `git archive`; compare the pinned installer content and embedded version
   with the tagged script. Verify both local checksums as well. A checksum proves
   integrity, not signer identity; the signed tag supplies provenance.

Stop on a missing, draft-inaccessible, mismatched, unsigned, unmerged or
checksum-failing required asset. Optional published signatures or other release
metadata may remain present. Refetch into a new temporary directory when diagnosing;
do not repair or overwrite a GitHub release. Keep the previous stable release
as the recovery target.

## Deploy an existing Pi

- Deployment admits **published stable releases only**: reject drafts and
  pre-releases, even if their assets passed verification. Run verification again
  for the exact tag before previewing.
- The default command has no SSH side effect. It verifies the stable release,
  shows the selected host and version, and does not connect to the host.
- For the 0.15.0 replacement path, accept only the signed stable target
  commit `0461383b5c9dbf6fd7cf26dc6a0755505363a29b` and the pinned known
  candidate commit `ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b`:

  ```bash
  ./scripts/deliver.py deploy v0.15.0 PI_ALIAS --replace-candidate ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b
  ```

  With no action flag this is a local preview and makes no SSH connection.
  `--check-host` is an explicit read-only check. It uses one strict,
  non-interactive SSH batch (`BatchMode=yes`, host-key checking kept,
  `UpdateHostKeys=no`, bounded connect timeout) with `sudo -n` and no host
  mutation. It checks the installed candidate's expected bundled files, active
  `vesselstackctl` controller and Control Panel, and the lifecycle helper. The
  active controller must be the candidate controller or the one exact approved
  watchdog-patched controller hash `97b4674775d0efbfdb18185f8bb87f48cf26a69af369ef25263389e54cb9bf7d`. Unknown file drift, a no-op, and a
  downgrade are refused. The configured backup must be a real mounted
  `/media/NAME` or `/mnt/NAME` directory on a different filesystem; an
  unmounted path or system-disk fallback is refused.

  ```bash
  ./scripts/deliver.py deploy v0.15.0 PI_ALIAS --replace-candidate ab4397468bfd8bd51aebaa1ba79ef816ce2e6e5b --check-host
  ```

- `--apply` is allowed only after the user explicitly authorizes this host
  mutation. It repeats the guard under the lifecycle lock, then invokes the
  existing updater, which performs the verified automatic backup before
  replacing files. Do not repeat the update manually. Services and readings
  are unavailable during this maintenance window.
- Let the helper verify the installed version, post-update file hashes, and
  health with `sudo vesselstackctl doctor --wait 180`. Report final evidence
  with hostnames, tokens, vessel positions and telemetry redacted. Do not run a
  second update or doctor command manually. If it fails, stop and preserve the
  named staging path and prior verified backup; follow `docs/UPDATING.md`
  rollback guidance to restore that backup. Do not retry blindly or use a
  generic force flag.
- Never use a password prompt, broad shell interpolation, or an unbounded SSH
  command. Preserve the older release flow when `--replace-candidate` is not
  supplied: preview has no SSH, and the existing `--apply` path remains the
  explicit authorization boundary for a normal stable update.

If update or doctor fails, stop and preserve the host. Follow
`docs/UPDATING.md` rollback guidance and the named verified backup; do not retry
blindly or downgrade. This workflow does not perform fresh installs. For a new
boat computer, use `docs/GETTING_STARTED.md` and `docs/INSTALLATION.md` and
review the safety warning there first. No live action is implied by a plan,
preview, build, or verification result.
