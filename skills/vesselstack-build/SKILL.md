---
name: vesselstack-build
description: Build and inspect VesselStack release files from a clean tracked checkout without publishing or deploying them.
---

# VesselStack release build

Use this skill for `./scripts/deliver.py build`. It is a maintainer workflow,
not permission to publish a GitHub release or contact a Raspberry Pi.

## Gates

- If `scripts/deliver.py` is absent from the current checkout, run
  `git worktree list --porcelain` and locate the intended trusted checkout.
  Preserve unrelated work in progress; do not silently switch branches, copy
  files, or modify another worktree.
- Work from the repository checkout. Require a clean tracked tree and package
  `HEAD`; untracked files must never enter the package. Confirm `VERSION` is the
  intended release version before building.
- The helper must run `VESSELSTACK_BUILD_REQUIRE_CLEAN=true ./build-package.sh`.
  That script is the source of truth for the tracked-only archive and pinned
  installer. Do not hand-edit anything under `generated/` or upload its files.
- Verify the archive and installer with their adjacent `.sha256` files. Inspect
  the archive's `COMMIT` and `BUILD_INFO`, confirm the installer has exactly the
  release `DEFAULT_VERSION`, and verify required runtime, brand, and privacy
  gates before reporting success.

CI runs the same build checks. The tag workflow creates a **draft** release only;
its CI-built files are authoritative until a maintainer separately promotes the
release. A successful build does not authorize a tag push, publication, or
promotion. Tag creation/push requires explicit authorization and follows the
signed-tag handoff in `docs/DEVELOPMENT.md`; do not infer it from this build.

## Handoff

Report the tag/version, commit, four generated filenames and checksum results.
If any gate fails, preserve the checkout and generated evidence, explain the
failure, and stop. Do not sign, push, publish, SSH, or mutate a host.
