const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync('control-panel/static/styles.css', 'utf8');
const html = fs.readFileSync('control-panel/static/index.html', 'utf8');

// Focus suppression is restricted to the page-heading target used after a tab
// change; the global :focus-visible rule still owns control focus rings.
assert.match(css, /\.tab-panel>\.pagehead h1\[tabindex="-1"\]:focus\{outline:none\}/);
assert.match(css, /:focus-visible\{outline:3px solid var\(--focus\)/);
assert.doesNotMatch(css, /button[^}]*:focus[^}]*outline:none/);

// The wide header keeps its full product name for assistive technology while
// the narrow visual title can fit beside all connection actions.
assert.match(html, /<strong><span class="sr">VesselStack <\/span><span class="brand-product" aria-hidden="true">VesselStack <\/span>Control Panel/);
assert.match(css, /@media \(max-width:760px\)\{[\s\S]*\.brand-product\{display:none\}/);
assert.doesNotMatch(css, /@media \(max-width:370px\)/);

// The 430px header keeps status and both actions in one non-clipping row.
assert.match(css, /@media \(max-width:430px\)\{[\s\S]*\.topbar\{[^}]*gap:\.5rem/);
assert.match(css, /@media \(max-width:430px\)\{[\s\S]*\.conn\{[^}]*flex:0 0 auto/);
assert.match(css, /@media \(max-width:430px\)\{[\s\S]*\.conn\{[^}]*gap:\.5rem[^}]*white-space:nowrap/);
assert.match(css, /@media \(max-width:430px\)\{[\s\S]*#lock\{[^}]*white-space:nowrap/);

// Web visibility radios are scoped, stacked touch rows with a visible accent.
assert.match(css, /\[role="radiogroup"\]\[aria-labelledby="web-visibility-label"\]>.row\{display:grid;gap:0/);
assert.match(css, /\[role="radiogroup"\]\[aria-labelledby="web-visibility-label"\] \.optcheck\{[^}]*min-height:44px/);
assert.match(css, /\.optcheck input\{[^}]*margin:0;padding:0[^}]*accent-color:var\(--sea\)/);

// Settings chips retain a visible mobile fade cue and end padding for the
// final chip, so it remains reachable at the end of the scroll range.
assert.match(css, /\.jump\{[^}]*mask-image:linear-gradient\(to right,var\(--ink\) calc\(100% - 2rem\),transparent\)/);
assert.match(css, /\.jump\{[^}]*scroll-padding-inline-end:3rem/);
assert.match(css, /\.jump\{[^}]*padding-right:3rem/);

// Boat data layout keeps the reset action beside a capped source select on
// desktop, groups them on phone, and separates adjacent cards/actions.
assert.match(css, /\[aria-labelledby="owner-setup-routes"\]>\.row\{[^}]*grid-template-columns:auto minmax\(12rem,24rem\) auto/);
assert.match(css, /#owner-setup-integrations\{margin-top:1\.25rem\}/);
assert.match(css, /#owner-setup-measurement~\[data-tab-link="equipment"\]\{margin-top:\.5rem\}/);
assert.match(css, /@media \(max-width:760px\)\{[\s\S]*\[aria-labelledby="owner-setup-routes"\]>\.row\{grid-template-columns:minmax\(0,1fr\) auto/);
assert.match(html, /<section class="card" aria-labelledby="owner-setup-routes">[\s\S]*<select id="owner-setup-source">/);

// Equipment help keeps the Settings action native, and the token command is
// disclosed as a single readable block before the pinned section.
assert.match(html, /id="equipment-settings-help"[\s\S]*class="equipment-settings-help-link quiet"[^>]*data-tab-link="settings"/);
assert.match(html, /<span class="nowrap"><button[\s\S]*>Settings<\/button>\.<\/span>/);
assert.match(html, /If Signal K asks you to sign in, VesselStack needs permission to read it\./);
assert.match(html, /id="equipment-discover"[^>]*>Find readings<\/button>/);
assert.doesNotMatch(html, />Find configured feeds<\/button>/);
assert.match(html, /<details class="disc"><summary>On the boat computer<\/summary>[\s\S]*<code>sudo vesselstackctl signalk-token request<\/code>/);
assert.match(css, /\.equipment-pinned\{margin-top:1\.25rem\}/);
assert.match(css, /#equipment \.row \+ p\{margin-top:\.6rem\}/);
assert.match(css, /#equipment-settings-help \+ \.disc\{margin-top:\.6rem\}/);
assert.match(css, /\.nowrap\{white-space:nowrap\}/);

// Settings fields become two equal, shrink-safe columns only on wide screens.
assert.match(css, /@media \(min-width:900px\)\{\.settings \.fields\{grid-template-columns:repeat\(2,minmax\(0,1fr\)\)\}\}/);

// System card actions wrap instead of overflowing the card, and labels such as
// "Update version..." never break mid-label.
assert.match(css, /\.comp \.acts\{[^}]*display:flex;flex-wrap:wrap;gap:\.45rem/);
assert.match(css, /\.comp \.acts button:not\(\.more\)\{[^}]*flex:1 1 [0-9.]+rem;white-space:nowrap/);
assert.match(css, /\.comp \.more\{[^}]*flex:none/);

// Home "Finish setup" card: one card, hidden until the script shows it, above the latest reading, script loaded once.
assert.equal((html.match(/id="first-run"/g) || []).length, 1);
assert.match(html, /<section id="first-run" class="card first-run-card"[^>]*hidden>/);
assert.ok(html.indexOf('id="first-run"') < html.indexOf('id="home-measurement-title"'));
assert.equal((html.match(/<script src="\/first-run\.js"><\/script>/g) || []).length, 1);
assert.ok(html.indexOf('/owner-setup.js') < html.indexOf('/first-run.js'), 'first-run.js wraps loadOwnerSetup, so it loads after it');
assert.match(css, /\.first-run-steps\{[^}]*display:grid/);
assert.doesNotMatch(css.slice(css.indexOf('.first-run-card'), css.indexOf('.measurement-card{')), /#[0-9a-fA-F]{3,8}\b/, 'no raw colours in the new rules');
console.log('control panel layout regression checks passed');
