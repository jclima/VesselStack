---
name: vesselstack-deploy
description: Verify and, only when explicitly requested, deliver a published stable VesselStack release to an existing older Pi.
---

# VesselStack release verification and deployment

Use this skill for `./scripts/deliver.py verify vX.Y.Z` and
`./scripts/deliver.py deploy vX.Y.Z HOST [--apply]`. Treat verification as
read-only. A deploy preview is also read-only; `--apply` is the explicit host
mutation boundary.

If the current checkout predates `scripts/deliver.py`, run `git worktree list
--porcelain` and locate the intended trusted checkout. Preserve unrelated work
in progress; do not silently copy files, switch branches, or modify another
worktree.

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
- `--apply` is allowed only after the user explicitly requests it. It uses one
  strict, non-interactive SSH batch (`BatchMode=yes`, host-key checking kept),
  requires `sudo -n`, and targets an already-installed older VesselStack Pi.
  The helper itself runs `sudo vesselstackctl update RELEASE_DIR`; this performs
  preflight and a verified pre-update backup. Services pause while the update
  installs files and containers. Do not repeat the update manually.
- Let the helper verify the installed version marker and run
  `sudo vesselstackctl doctor --wait 180`. Report its final version/health
  evidence, with hostnames, tokens and telemetry redacted. Do not run a second
  update or doctor command manually.
  Never use a password prompt, broad shell interpolation, or an unbounded SSH
  command.

If update or doctor fails, stop and preserve the host. Follow
`docs/UPDATING.md` rollback guidance and the named verified backup; do not retry
blindly or downgrade. This workflow does not perform fresh installs. For a new
boat computer, use `docs/GETTING_STARTED.md` and `docs/INSTALLATION.md` and
review the safety warning there first. No live action is implied by a plan,
preview, build, or verification result.
