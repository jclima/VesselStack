const assert = require('node:assert/strict');
const fs = require('node:fs');

const css = fs.readFileSync('control-panel/static/styles.css', 'utf8');
const html = fs.readFileSync('control-panel/static/index.html', 'utf8');
const appSource = fs.readFileSync('control-panel/static/app.js', 'utf8');

// Focus suppression is restricted to the page-heading target used after a tab
// change; the global :focus-visible rule still owns control focus rings.
assert.match(css, /\.tab-panel>\.pagehead h1\[tabindex="-1"\]:focus\{outline:none\}/);
assert.match(css, /:focus-visible\{outline:3px solid var\(--focus\)/);
assert.doesNotMatch(css, /button[^}]*:focus[^}]*outline:none/);

// The wide header keeps its full product name for assistive technology while
// the narrow visual title can fit beside all connection actions.
assert.match(html, /<strong><span class="sr">VesselStack <\/span><span class="brand-product" aria-hidden="true">VesselStack <\/span><span class="brand-context">Control Panel <\/span>/);
assert.match(css, /@media \(max-width:760px\)\{[\s\S]*\.brand-context\{display:none\}/);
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

// Settings use one scannable list of native disclosures rather than a second
// navigation rail or a crowded mobile chip row.
assert.match(html, /<form id="config-form" class="settings"/);
assert.match(css, /\.settings-topic-list\{display:grid;gap:0;background:var\(--panel\)/);
assert.match(css, /\.settings-task-group\{display:grid;gap:0\}/);
assert.match(css, /details\.sect,details\.settings-secondary\{background:var\(--panel\)/);
assert.match(css, /details\.sect>summary,details\.settings-secondary>summary\{[^}]*min-height:64px/);
assert.doesNotMatch(css, /\.jump\{[^}]*mask-image:/);

// Apps stay a compact divided list, with descriptions and actions readable on
// desktop and a full-width action row on narrow screens.
assert.match(css, /\.apps-grid\{display:grid;gap:0;background:var\(--panel\);border:1px solid var\(--line\)/);
assert.match(css, /\.app-card\{display:grid;grid-template-columns:minmax\(0,1fr\) auto/);
// The save bar is solid like the other bars: page text must not show through it.
assert.match(css, /\n\.savebar\{[^}]*background:var\(--panel\);/);
assert.doesNotMatch(css, /--topbar-bg/);
assert.match(css, /@media\(max-width:640px\)\{[\s\S]*\.app-card\{grid-template-columns:1fr/);
assert.match(appSource, /: group\("", \[\.\.\.attention/);
assert.match(appSource, /state\.apps\.view === "store" \? `<p class="app-category"/);
assert.match(appSource, /item\.id === "homeassistant" && item\.installed/);
assert.match(appSource, /Boat dashboard[\s\S]*choose your boat’s name in the sidebar/);

// Boat data layout keeps the reset action beside a capped source select on
// desktop, then gives the picker the full row and keeps reset left-aligned on
// narrow screens.
assert.match(css, /\[aria-labelledby="owner-setup-routes"\]>\.row\{[^}]*grid-template-columns:auto minmax\(12rem,24rem\) auto/);
assert.match(css, /#owner-setup-integrations\{margin-top:1\.25rem\}/);
assert.match(css, /#owner-setup-measurement~\[data-tab-link="equipment"\]\{margin-top:\.5rem\}/);
assert.match(css, /\.band-detail\{[^}]*flex-wrap:wrap/);
assert.match(css, /\.band \.v\{[^}]*overflow-wrap:anywhere/);
assert.doesNotMatch(css, /@media \(max-width:1000px\)\{[\s\S]*\.band \.v\{[^}]*white-space:nowrap/);
assert.match(css, /@media \(max-width:760px\)\{[\s\S]*\[aria-labelledby="owner-setup-routes"\]>\.row\{grid-template-columns:minmax\(0,1fr\);gap:\.35rem\}/);
assert.match(css, /@media \(max-width:760px\)\{[\s\S]*\[aria-labelledby="owner-setup-routes"\]>\.row>#owner-setup-clear\{justify-self:start\}/);
assert.match(html, /<section class="card" aria-labelledby="owner-setup-routes">[\s\S]*<select id="owner-setup-source">/);
assert.match(fs.readFileSync('control-panel/static/owner-setup.js', 'utf8'), /\$\("#owner-setup-clear"\)\.hidden = !route/);

// Equipment help keeps the Settings action native, and the token command is
// disclosed as a single readable block before the pinned section.
assert.match(html, /id="equipment-settings-help"[\s\S]*class="equipment-settings-help-link quiet"[^>]*data-tab-link="settings"/);
assert.match(html, /<span class="nowrap"><button[\s\S]*>Settings<\/button>\.<\/span>/);
assert.match(html, /If Signal K asks you to sign in, VesselStack needs permission to read it\./);
assert.match(html, /id="equipment-discover"[^>]*>Find readings<\/button>/);
assert.doesNotMatch(html, />Find configured feeds<\/button>/);
assert.match(html, /<details id="equipment-computer-help" class="disc"><summary>Help on the boat computer<\/summary>[\s\S]*<code>sudo vesselstackctl signalk-token request<\/code>/);
assert.match(html, /<details id="equipment-add-disclosure" class="card equipment-add-disclosure"/);
assert.match(html, /id="owner-setup-integrations"[^>]*>[\s\S]*<summary>[\s\S]*Add Home Assistant integrations/);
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
