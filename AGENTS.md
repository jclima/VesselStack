# Repository Instructions

## README synchronization is mandatory

Every repository change must update `README.md` in the same commit or pull
request. This includes code, configuration, dependencies, workflows, scripts,
templates, tests, packaging, security behavior, and other documentation.

Update relevant installation steps, fields, commands, versions, operational
impact, limitations, verification, and rollback guidance. Do not merge a change
when its README update is missing or inaccurate.

Never commit credentials, tokens, vessel positions, MMSIs, call signs, device
identifiers, telemetry databases, logs, backups, generated runtime env files,
or release artifacts.

## Brand

Read `brand/README.md` before any interface, documentation, icon or screenshot
work. It holds the palette, the typography, the family lines and the writing
rules.

- Use the existing CSS variables. Do not add raw colour values or new typefaces.
- Use the files in `brand/` as supplied. Never draw, trace or generate a logo.
- Light-theme Control Panel, setup wizard and Boat Chat action, link and focus
  tokens use `#005c78`; preserve the existing dark palette. Identity marks keep
  their supplied `#006d89` artwork.
- Any Boat Chat answer shows the readings it used and when they were taken.
- Example data is fictional and says so.
