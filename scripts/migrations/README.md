# Configuration migrations

`scripts/migrate.sh` upgrades the recorded configuration schema
(`config/installed-version`) to the release being installed. Any upgrade from
`0.0.1` or newer to a newer version is accepted; when only the version marker
changes, nothing needs to be added here.

When a release needs a real data/config change, add an executable script named
`<release>.sh` (for example `0.5.0.sh`). `migrate.sh` runs every script whose
version is newer than the installed version and not newer than the target, in
version order, passing the installer env file as the only argument. A script
must be idempotent and exit non-zero on failure (the version marker is then not
updated). Downgrades are refused; restore a backup instead.

The settings file is data, not shell code. A migration script receives its path
as `$1` and must read values with the strict parser,
`python3 -I common/env_file.py get "$1" KEY` (the parser lives in `common/` of
the same tree, next to `scripts/`), and must never `source` it.

`migrate.sh` accepts the 1.x version markers `1.0.0` through `1.4.1` (the renumbered
releases) only when the target is below `1.0.0`; a `1.5.0` or later marker is
refused as a downgrade. A version file that is empty or has CRLF line ends is
reported by file name.
