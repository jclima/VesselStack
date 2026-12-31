const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const appSource = fs.readFileSync('control-panel/static/app.js', 'utf8');
const html = fs.readFileSync('control-panel/static/index.html', 'utf8');
const css = fs.readFileSync('control-panel/static/styles.css', 'utf8');
const source = appSource + '\nthis.__ui = { api, loginError, refreshAuthStatus, signalAdminUrl, renderVesselTwin, sectionFields, updateProviderFields, syncWebVisibility, applyConfiguration, saveConfiguration, readingValue, normalizePairingCode, takePairFragment, redeemPairing, renderPairing, renderAddress, passphraseLogin, deviceLabel, freshAi, signedIn, renderSignIn, savePassphrase, revokeDevices, state, normalizeToken, isConfigDirty, dirtyKeys, currentSettings, lock, setBusy, renderComponents, checkReleases, startOperation, portPreflight, renderOperation, operationSucceeded, refreshStatus, renderReleases, runComponent, runAction, installRelease, discardEdits, toast, fieldMarkup, hydrateHelpSpan, hydrateHelp, optionLabel, updateConfigStatus, renderUpdates, requireReauth, CONFIRMS, describeOperation, askBackupChoice, confirmWithBackup, backupOptions, setNotice, showFieldErrors, renderConfiguration, jumpToConfiguration, selectTab, loadEquipment, discoverEquipment, saveEquipmentDraft, pinEquipment, firmwareChip, readinessItems, previewModel, newDraft, draftDirty, draftProblems, titleProblem, addCheck, addRowToDraft, removeItem, removePage, addPage, moveWithin, savePayload, draftShow, geometryFor, otaTargetProblem, serialProblem, uploadRequest, isNewOtaTarget, parseStages, applyBlock, defaultOtaTarget, defaultMethod, deployPanel, saveDraft, startEditing, stopEditing, applyToScreen, runDisplayAction, onDisplaysInput, openApplyDialog, renderHistory, loadHistory, restoreBackup, formatStamp, pageEditor, saveBar, rowAddControls, entryById, displaysDirty, layoutChoices, previewSvg, themeVars, itemInfo, liveRowsByPath, liveValue, rowBadges, rowValueText, filterCatalogRows, groupCatalogRows, loadDisplays, renderDisplays, renderDataBrowser, displayCard, resetDisplays, onDisplaysClick, h, sv, loadBoatStatus, headlineView, renderHeadline, renderServiceLine, retryNow, renderHome, refreshHome, scheduleHomePoll, homePoll, renderApps, renderAppDetail, appLaunchUrl, formatAppUptime, runAppAction, openBoatChat, openSecureApp, dimensionFromMetres, dimensionToMetres, updateDimensionFields, loadBackups, renderBackups, backupAction, retentionShortens, refreshChoiceField, onChoiceChange, exposedAddresses, mergePendingOptions, refetchPendingOptions, pendingOptionKeys, selectTab, rebuildChoiceField, protectAiProviderFields, syncBindChoice, formatWhen, backupRunLabel, scheduleNote, renderSecureAccess, secureAccessOperation, loadOwnAi, leaveOwnAi, resetOwnAi, ownAdd, ownSwitch, ownRevoke, ownCopy, loadAgentChanges, renderAgentChanges, resetAgentChanges, leaveAgentChanges };';
const sourceWithContainers = source.replace('leaveAgentChanges };', 'leaveAgentChanges, containerCard, renderContainers, loadContainers, containerEvents };');
const nodes = new Map();

// A promise that never settles would end the run early with status 0, so require reaching the end.
let finished = false;
process.on('exit', (code) => { if (!finished && !code) { console.error('UI checks stopped before the end'); process.exitCode = 1; } });
const documentListeners = {};
// A small element tree, enough to build and read back the Displays tab without a browser.
class FakeEl {
  constructor(tag, ns) { this.tagName = tag; this.namespaceURI = ns || null; this.nodeType = 1; this.attrs = {}; this.children = []; this.styleVars = {}; this.listeners = {}; this._text = ''; }
  get dataset() { const out = {}; Object.entries(this.attrs).forEach(([key, value]) => { if (key.startsWith('data-')) out[key.slice(5).replace(/-(\w)/g, (_m, ch) => ch.toUpperCase())] = value; }); return out; }
  get style() { return { setProperty: (name, value) => { this.styleVars[name] = value; } }; }
  get textContent() { return this._text + this.children.map((child) => child.textContent).join(''); }
  set textContent(value) { this._text = String(value); this.children = []; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  append(...items) { items.forEach((item) => this.children.push(item)); }
  appendChild(item) { this.children.push(item); return item; }
  // Like the DOM: anything that is not a node becomes text, so a stray null reads "null".
  replaceChildren(...items) { this.children = items.map((item) => (item && item.nodeType ? item : new FakeText(item))); }
  replaceWith() {}
  closest() { return null; }
  find(predicate, out = []) { if (predicate(this)) out.push(this); this.children.forEach((child) => child.find && child.find(predicate, out)); return out; }
}
class FakeText { constructor(text) { this.nodeType = 3; this.data = String(text); } get textContent() { return this.data; } }
const allText = (element) => element.textContent;
const serviceText = () => node('#service-line').children.map((part) => part.textContent).join('|');
const makeNode = () => ({
  value: '', checked: false, disabled: false, textContent: '', hidden: false, className: '', innerHTML: '', dataset: {}, open: false,
  classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
  attrs: {}, addEventListener() {}, setAttribute(key, value) { this.attrs[key] = value; }, removeAttribute(key) { delete this.attrs[key]; }, closest: () => null, focus() {}, scrollIntoView() {},
  querySelector() { return null; }, querySelectorAll() { return []; }, isConnected: true, children: [], replaceChildren(...items) { this.children = items; },
});
const node = (id) => nodes.get(id) || nodes.set(id, makeNode()).get(id);
node('#containers').hidden = true;
const fields = {};
const formControls = [];
const clearBoxes = [];
const webRadios = ['127.0.0.1', '0.0.0.0'].map(value => ({ name: 'web-visibility', value }));
const dialogTitles = [];
let dialogAnswer = 'ok';
let typedVersion = '';
const dialog = node('#confirm-dialog');
dialog.showModal = function showModal() {
  dialogTitles.push({ title: node('#confirm-title').textContent, intro: node('#confirm-intro').textContent, items: node('#confirm-items').innerHTML, note: node('#confirm-note').textContent, ok: node('#confirm-ok').textContent,
    experimentalHidden: node('#confirm-experimental').hidden, recommendationHidden: node('#confirm-recommendation').hidden,
    versionHint: node('#confirm-version-hint').textContent,
    settingsAction: node('#confirm-settings-action').textContent,
  });
  this.open = true;
  node('#confirm-version').value = typedVersion;
  this.returnValue = dialogAnswer;
  if (dialogAnswer === 'settings' && node('#confirm-settings-action').onclick) node('#confirm-settings-action').onclick();
  this.open = false;
  if (this.onclose) this.onclose();
};
dialog.close = function close(value) { this.returnValue = value; };
const backupDialog = node('#backup-choice-dialog');
const backupShown = [];
let backupDriver = null;
backupDialog.showModal = function showModal() {
  this.open = true; this.returnValue = '';
  backupShown.push({ title: node('#backup-choice-title').textContent, intro: node('#backup-choice-intro').textContent, options: node('#backup-choice-options').innerHTML, notes: node('#backup-choice-notes').innerHTML, ok: node('#backup-choice-ok').textContent, okClass: node('#backup-choice-ok').className });
  setImmediate(async () => { if (backupDriver) await backupDriver(); else backupDialog.close('cancel'); });
};
backupDialog.close = function close(value) { this.returnValue = value; this.open = false; if (this.onclose) this.onclose(); };
let fetchImpl = async () => ({ ok: true, json: async () => ({ configuration: context.__ui.state.config, conflicts: [] }) });
let popupFactory = () => null;
const context = {
  console, location: { hash: '', pathname: '/', search: '' }, history: { calls: [], replaceState(...args) { this.calls.push(args); context.location.hash = ''; } },
  setTimeout: () => 0, clearTimeout() {},
  localStorage: { values: {}, getItem(key) { return this.values[key] || ''; }, setItem(key, value) { this.values[key] = value; }, removeItem(key) { delete this.values[key]; } },
  sessionStorage: { values: {}, getItem(key) { return this.values[key] || ''; }, setItem(key, value) { this.values[key] = value; }, removeItem(key) { delete this.values[key]; } },
  window: { addEventListener() {}, confirm: () => { throw new Error('window.confirm must not be used'); }, open: (...args) => popupFactory(...args), location: { reload() {} } },
  document: {
    createElement: (tag) => new FakeEl(tag), createElementNS: (ns, tag) => new FakeEl(tag, ns), createTextNode: (text) => new FakeText(text),
    hidden: false, activeElement: { dataset: {} }, addEventListener(type, callback) { documentListeners[type] = callback; },
    querySelector: (selector) => node(selector),
    querySelectorAll: (selector) => selector === '[name="web-visibility"]' ? webRadios : selector.includes('#config-form') ? formControls : selector.includes('data-clear-secret') ? clearBoxes : [],
  },
  URL, URLSearchParams, Date,
  fetch: (...args) => fetchImpl(...args),
};
vm.createContext(context);
vm.runInContext('const scheduleNote = () => "";\n' + sourceWithContainers, context);
vm.runInContext('this.__renderFirstDisplayCommand = renderFirstDisplayCommand;', context);
const ui = context.__ui;
const tick = () => new Promise((resolve) => setImmediate(resolve));
const ok = (payload) => ({ ok: true, json: async () => payload });
const control = (name, value, extra = {}) => { const item = { name, value, type: 'text', disabled: false, dataset: { readOnly: 'false' }, ...extra }; formControls.push(item); return item; };

// ---- static structure -------------------------------------------------------
assert.doesNotMatch(appSource, /\bconfirm\s*\(/, 'no window.confirm (or any confirm call) is left in app.js');
assert.doesNotMatch(appSource, /\balert\s*\(|\bprompt\s*\(/, 'no blocking native dialogs');
assert.match(appSource, /function requireReauth\(message\) \{[\s\S]*?resetOwnerSetup\(\);/, 'reauth clears owner setup readings before the next sign-in');
const versionRuleSource = appSource.match(/!\/(\^v\?.+?\$)\/\.test/)[1];
const versionRule = new RegExp(versionRuleSource);
assert.equal(versionRule.test('2026.6.5'), true, 'component versions accept a valid version');
assert.equal(versionRule.test('v0.10.0-alpine'), true, 'a single zero is valid');
assert.equal(versionRule.test('01.6.5'), false, 'component versions reject leading zeros');
assert.equal(versionRule.test('2026.06.5'), false, 'component versions reject leading zeros in a segment');
assert.equal(versionRule.test('2026.6.05'), false, 'component versions reject leading zeros in the patch number');
assert.equal((html.match(/id="sb-apply"/g) || []).length, 1, 'exactly one Apply control');
assert.doesNotMatch(html, /Apply configuration|Apply now/, 'the duplicate Apply card and old label are gone');
assert.doesNotMatch(html, /Install &amp; start|Run preflight|Create backup|Your boat computer,/, 'old hero is gone');
assert.match(html, /Reinstall &amp; start/); assert.match(html, /Check setup/);
['Home', 'Equipment', 'Boat data', 'Settings', 'Displays', 'Updates', 'Repair'].forEach((name) => assert.match(html, new RegExp(`data-tab="[^"]+"[^>]*>[\\s\\S]*?<span>${name}<\\/span>`), `${name} stays in the accessible shell navigation`));
// The phone dock is Home, History, Ask, More; equipment management remains in More.
assert.deepEqual([...new Set([...html.slice(html.indexOf("nav-group-primary"), html.indexOf("tabs-more")).matchAll(/(?:id="tab-([a-z]+)"|data-tab="([a-z]+)")/g)].map((match) => match[1] || match[2]))], ["home", "history", "ask"]);
assert.match(html, /<div class="nav-heading">Boat<\/div>[\s\S]*data-tab="setup"/);
assert.match(html, /<div class="nav-heading system-heading">System<\/div>[\s\S]*data-tab="apps"/);
assert.match(appSource, /\[data-open-chat\][\s\S]*openBoatChat\(\)/);
for (const id of ["home", "history", "apps", "equipment", "setup", "settings", "displays", "backups", "updates", "maintenance"]) assert.match(html, new RegExp(`<section id="${id}" class="tab-panel"`), `${id} keeps its id`);
assert.match(html, /<section id="backups"[\s\S]*sudo vesselstackctl restore[\s\S]*<section id="maintenance"/, "restore commands live with Backups");
assert.match(appSource, /COMPONENT_PROBLEM_ERROR = "This system has a problem\. Open Repair for the details\."/);
assert.match(appSource, /const taskGroups = \[\["Your boat"/);
assert.match(appSource, /\["Connections", \["Network & access"/);
assert.doesNotMatch(html + appSource, /version-chip/);
// First-display handoff is shell-safe, schema-aligned, and rejects unknown boards without running anything.
node('#display-first-board').value = 'waveshare-esp32-s3-touch-lcd-2.8c';
node('#display-first-id').value = 'a';
node('#display-first-name').value = "Helm's; $(touch /tmp/nope)";
context.__renderFirstDisplayCommand();
assert.equal(node('#display-first-error').textContent, '');
assert.match(node('#display-first-command').textContent, /--name='Helm'\\''s; \$\(touch \/tmp\/nope\)'/);
node('#display-first-board').value = 'unknown-board'; context.__renderFirstDisplayCommand();
assert.match(node('#display-first-error').textContent, /supported board/);
node('#display-first-board').value = 'waveshare-esp32-s3-touch-lcd-2.8c';
node('#display-first-name').value = 'x'.repeat(33); context.__renderFirstDisplayCommand();
assert.match(node('#display-first-error').textContent, /32 characters/);
node('#display-first-name').value = 'Helm\u0007'; context.__renderFirstDisplayCommand();
assert.match(node('#display-first-error').textContent, /printable name/);
node('#display-first-name').value = 'Helm'; node('#display-first-id').value = 'a'; context.__renderFirstDisplayCommand();
assert.match(node('#display-first-command').textContent, /display add a /);
assert.doesNotMatch(html + appSource, /role="tab(list|panel)?"|"tablist"/);
assert.match(html, /aria-current="page" data-tab="home"/);
assert.match(html, /id="headline"[\s\S]*id="service-line"[\s\S]*id="home-measurement"/);
assert.doesNotMatch(html.slice(html.indexOf('<section id="home"'), html.indexOf('<section id="apps"')), /component-grid|id="systems"/, 'Home has no service grid');
assert.match(html.slice(html.indexOf('<section id="apps"')), /id="other-services"[\s\S]*id="component-grid"/);
// The fake page answers any selector, so check here that every id the scripts look up really exists.
{
  const scripts = appSource + fs.readFileSync('control-panel/static/owner-setup.js', 'utf8') + fs.readFileSync('control-panel/static/first-run.js', 'utf8');
  const looked = new Set([...scripts.matchAll(/\$\("#([A-Za-z][\w-]*)/g)].map((match) => match[1]));
  const missing = [...looked].filter((id) => !id.startsWith("setting-") && !new RegExp(`id(="|: ")${id}"`).test(html + scripts) && !scripts.includes(`.id = "${id}"`));
  assert.deepEqual(missing, [], 'no script looks up an id that nothing creates');
}
assert.match(html, /id="home-title"[^>]*>Home<\/h1>/);
assert.doesNotMatch(html, /home-apps-shortcut/);
assert.match(appSource, /#home-title"\)\.textContent = data\.boat_name \|\| "Home"/);
assert.doesNotMatch(html.slice(html.indexOf('<section id="home"'), html.indexOf('<section id="apps"')), /id="band"|class="band"/);
assert.doesNotMatch(html + appSource, /component-search|data-component-filter|component-note|lan all|—/);
assert.match(html, /Sign out and forget this device/);
assert.match(html, /<p>VesselTwin keeps your boat's long-term record. VesselStack never needs a VesselTwin account./);
assert.match(html, /Nothing is sent until you pair it and turn on sending/);
assert.equal(html.split("VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.").length, 2);
assert.match(css, /\.banner\.info\{color:var\(--ink\)/);
assert.match(css, /\.field\{[^}]*align-content:start/);
assert.match(css, /\.login input\[aria-invalid="true"\]/);
assert.match(html, /id="sb-save">Save only[\s\S]*id="sb-apply"[^>]*disabled>Save and apply/);
assert.match(html, /id="equipment"/); assert.match(html, /Save for later/);
assert.match(html, /<span class="nowrap"><button[^>]*>Settings<\/button>\.<\/span>/, 'Settings and its punctuation stay together');
assert.match(appSource, /\/api\/equipment\/draft/); assert.match(appSource, /candidate_id/); assert.match(appSource, /dashboard_pending/);
assert.match(html, /id="owner-setup-routes"/); assert.match(fs.readFileSync('control-panel/static/owner-setup.js', 'utf8'), /\/api\/owner-setup/);
assert.match(html, /data-tab="apps"[^>]*>[\s\S]*?<span>Apps<\/span>/);
assert.match(html, /data-tab="backups"[^>]*>[\s\S]*?<span>Backups<\/span>/);
assert.match(html, /id="backups"/);
assert.match(html, /id="backup-setting-keep"[^>]*min="1"[^>]*max="365"[^>]*aria-describedby="backup-keep-help"/);
assert.match(html, /id="backup-keep-help"[^>]*>Keep 1–365 of each kind: automatic, manual and before-update\. The default is 2\. After a new verified backup, older copies of that kind made by this computer are permanently deleted\. Remove other copies by hand\.</);
assert.match(appSource, /v\.VESSELSTACK_BACKUP_KEEP \|\| "2"/);
// The backup made before a restore must not prune the copy chosen for it.
assert.match(appSource, /performBackupAction\("before-restore"/);
assert.match(appSource, /action === "before-restore" \? \{ keep_older: true \}/);
assert.match(appSource, /VESSELSTACK_BACKUP_KEEP: String\(keep\)/, 'a custom retention value is submitted');
assert.match(appSource, /fetch\("\/api\/backups\/download",[\s\S]*method: "POST"/);
assert.match(appSource, /input\.value === word/);
assert.match(appSource, /VESSELSTACK_BACKUP_TIME/);
assert.match(appSource, /item\.restorable === true/);
assert.match(appSource, /\["ai", "displays", "equipment", "setup", "apps", "containers", "backups", "settings", "updates", "maintenance"\]\.includes\(requestedTab\)/, 'deep links include every shell destination');
assert.match(html, /data-app-view="installed"[^>]*>Installed/);
assert.match(html, /data-app-view="store"[^>]*>App Store/);
assert.match(appSource, /\/api\/apps\/plan/); assert.match(appSource, /\/api\/apps\/\$\{encodeURIComponent\(id\)\}\/details/);
assert.doesNotMatch(appSource, /item\.url/);
assert.match(appSource, /launch_port/); assert.match(appSource, /uptime-kuma/);
assert.match(appSource, /Other compatible service/);
assert.match(appSource, /https:\/\/provider\.example\/v1/);
assert.match(appSource, /Your questions and boat data may go to this provider/);
assert.match(appSource, /Saving does not contact the provider/);
assert.match(appSource, /syncProviderSelection/);
assert.match(appSource, /closest\?\.\("\.field"\)\?\.hidden/);
assert.match(appSource, /component\.id === "boat-chat" \? "AI provider"/);
assert.match(css, /ai-provider-guidance/);
assert.match(html, /id="dockge-install-dialog"/);
assert.match(html, /I allow Dockge to control the whole boat computer/);
assert.match(html, /Create a new, unique administrator password in Dockge/);
assert.match(appSource, /item\.dockge_install/);
assert.match(appSource, /\/api\/apps\/dockge\/install/);
assert.match(appSource, /accept_host_access: true/);
assert.match(appSource, /\/api\/apps\/dockge\/setup/);
assert.match(appSource, /dockgeSetupKey/);
assert.match(appSource, /dockgeSetupOperationId/);
assert.match(appSource, /current\.id === dockgeSetupOperationId/);
assert.match(html, /id="dockge-setup-next"/);
assert.match(appSource, /Dockge is ready for its first sign-in/);
assert.match(appSource, /If you leave setup, return to Installed → Dockge → Open/);
assert.match(appSource, /reply\?\.operation && typeof reply\.operation === "object"/);
assert.match(appSource, /current\.state === "succeeded" && dockgeSetupKey/);
assert.match(html, /id="secure-app-access"/);
assert.match(html, /id="secure-access-root"/);
assert.match(appSource, /api\("\/api\/secure-access"\)/);
assert.match(appSource, /secure-access\/\$\{action\}/);
assert.match(appSource, /confirmed: true/);
assert.match(appSource, /Secure app access is off/);
assert.match(appSource, /data-secure-access-open/);
assert.match(appSource, /temporary HTTPS setup link for 30 minutes/);
assert.match(appSource, /Current Control Panel passphrase/);
assert.match(appSource, /accept_signalk = true/);
assert.doesNotMatch(appSource, /localStorage\.(?:setItem|getItem)\([^)]*secure-access/i, 'secure access credentials never use browser storage');
assert.doesNotMatch(appSource, /renderOperation\(operation\);[\s\S]{0,180}dockgeSetupKey = ""/, 'a running Dockge operation does not discard its setup key');
assert.match(appSource, /submitGatewayLaunch\(popup, result, gateway, "dockge"\)/);
assert.match(appSource, /dockgeSetupKey = ""/);
assert.doesNotMatch(appSource, /localStorage\.(?:setItem|getItem)\([^)]*dockge/i, 'Dockge setup keys never use browser storage');
assert.match(appSource, /popup\.opener = null/);
assert.match(appSource, /\/api\/equipment\/unpin/); assert.match(appSource, /data-equipment-unpin/); assert.match(appSource, /use_ip_address/);
assert.match(appSource, /function safeComponentDetail\(value\)/);
assert.match(appSource, /COMPONENT_MANAGER_ERROR/);
assert.match(appSource, /component\.last_error \?\? component\.lastError/);
{
  const ownerSource = fs.readFileSync('control-panel/static/owner-setup.js', 'utf8');
  assert.match(html, /data-tab-link="setup">Boat data/); assert.match(html, /id="owner-setup-measurement"/);
  assert.match(html, /<details class="card setup-technical">/);
  assert.match(ownerSource, /SOCKETCAN_ENABLE/); assert.match(ownerSource, /SIGNALK_URL/);
  assert.match(ownerSource, /ownerSetupBusy/); assert.match(ownerSource, /setOwnerSetupBusy/);
  assert.doesNotMatch(ownerSource + html, /owner-setup-save|Save source choice|remembers your plan|lan all/);
  assert.match(ownerSource, /Set up an NMEA 0183 connection/);
  assert.match(ownerSource, /Set up a Wi-Fi gateway/);
  assert.match(ownerSource, /Set up an Ethernet gateway/);
  assert.match(ownerSource, /Set up a Bluetooth sensor/);
  assert.match(ownerSource, /Return here and choose Check for a reading/);
  assert.match(html, /id="owner-setup-clear"/); assert.match(ownerSource, /\/api\/owner-setup\/clear/);
  assert.match(ownerSource, /target="_blank" rel="noopener noreferrer"/, 'external guide link opens safely');
  assert.match(ownerSource, /requireReauth/, 'a 401 returns to sign-in');
  assert.match(ownerSource, /sample\?\.source \|\| sample\?\.label/);
  assert.match(ownerSource, /class="sensor-line"/);
}
assert.equal((html.match(/id="displays"/g) || []).length, 1, 'one Displays panel');
assert.doesNotMatch(html, /\sstyle=/, 'no inline style attributes (CSP style-src self)');
assert.match(html, /<dialog id="confirm-dialog"/);
assert.match(html, /<p id="confirm-experimental"[^>]*><strong>Experimental<\/strong><\/p>[\s\S]*<p id="confirm-recommendation"[^>]*>The recommended path is to wait for the VesselStack release\.<\/p>[\s\S]*<p id="confirm-intro"[\s\S]*<ul id="confirm-items"/);
assert.match(html, /<dialog id="backup-choice-dialog"/); assert.match(html, /id="backup-choice-ack"/);
assert.match(html, /I understand there is no backup|backup-choice-ack-text/);
assert.match(appSource, /I understand there is no backup to restore if this update fails/);
assert.match(html, /id="pair-code"[\s\S]*<summary>First-device access from the boat computer<\/summary>[\s\S]*sudo vesselstackctl panel-link/); assert.match(html, /ssh -L 8780:127\.0\.0\.1:8780/); assert.match(html, /id="show-token"/);
assert.match(html, /Contacts github\.com only when you press it/);
for (const id of ['notice', 'banner', 'signin-root', 'history-root', 'release-result', 'displays-status']) assert.match(html, new RegExp(`id="${id}"[^>]*aria-live="polite"`));
assert.match(html, /id="apply-saved"[^>]*data-action="apply"/);
assert.match(html, /id="lock"[^>]*aria-label="Sign out and forget this device"[^>]*>Sign out</);
assert.match(html, /In Settings, choose Apply saved settings to put your saved changes into effect\./);
assert.doesNotMatch(html, /\bstyle="/, 'CSP forbids inline styles');
// The SVG namespace identifier (never fetched) is the one allowed non-local URL.
assert.doesNotMatch(html + appSource, /https?:\/\/(?!127\.0\.0\.1|github\.com|provider\.example|platform\.claude\.com\/keys\/api-keys\"|platform\.openai\.com\/api-keys\"|console\.x\.ai\/team\/default\/api-keys\"|openrouter\.ai\/keys\"|vercel\.com\/d\?to=%2F%5Bteam%5D%2F%7E%2Fai-gateway%2Fapi-keys&title=AI\+Gateway\+API\+Keys\"|www\.w3\.org\/2000\/svg")/, 'no external requests');
assert.doesNotMatch(css, /@import|url\(\s*["']?https?:/, 'no external stylesheet or font requests');
assert.match(css, /prefers-color-scheme: dark/); assert.match(css, /IBM Plex Mono/);
assert.doesNotMatch(appSource, /style="/, 'generated markup has no inline styles');
assert.doesNotMatch(appSource, /SignalK|Started:|restart vesselstack-control-panel\.service/, 'no stale prose');

// ---- token parsing ----------------------------------------------------------
assert.equal(ui.normalizeToken('CONTROL_PANEL_TOKEN=abc123'), 'abc123');
assert.equal(ui.normalizeToken('  CONTROL_PANEL_TOKEN = abc123 \n'), 'abc123');
assert.equal(ui.normalizeToken("CONTROL_PANEL_TOKEN='abc 123'"), 'abc 123');
assert.equal(ui.normalizeToken('export CONTROL_PANEL_TOKEN="abc"'), 'abc');
assert.equal(ui.normalizeToken(' abc=def '), 'abc=def');
assert.equal(ui.normalizeToken('CONTROL_PANEL_TOKEN='), '');

// Fictional configuration. The two shortcuts share a single saved address.
{
  const web = { key: 'VESSELSTACK_WEB_BIND_ADDRESS', kind: 'text', label: 'Web pages visible to' };
  const markup = ui.sectionFields([web, { key: 'VESSELSTACK_FIREWALL_ALLOW_TCP' }, { key: 'VESSELSTACK_FIREWALL_ALLOW_UDP' }, { key: 'CONTROL_PANEL_PORT', kind: 'port' }], {});
  const [simple, advanced] = markup.split('<summary>Advanced</summary>');
  assert.equal((simple.match(/type="radio"/g) || []).length, 2);
  for (const key of [web.key, 'VESSELSTACK_FIREWALL_ALLOW_TCP', 'VESSELSTACK_FIREWALL_ALLOW_UDP', 'CONTROL_PANEL_PORT']) {
    assert.ok(advanced.includes('name="' + key + '"'));
    assert.ok(!simple.includes('name="' + key + '"'));
  }
  const custom = node('#setting-' + web.key);
  custom.value = '192.0.2.4';
  ui.syncWebVisibility();
  assert.equal(custom.value, '192.0.2.4');
  assert.equal(node('#web-custom').hidden, false);
  assert.equal(webRadios.some(radio => radio.checked), false);
  ui.syncWebVisibility(webRadios[0]);
  assert.equal(custom.value, '127.0.0.1');
  assert.equal(webRadios[0].checked, true);
  custom.value = '';
  ui.syncWebVisibility();
  assert.equal(custom.value, '', 'a blank saved address stays blank');
  assert.equal(webRadios[1].checked, true);
  const primary = node('#setting-BOAT_CHAT_PROVIDER'), fallback = node('#setting-BOAT_CHAT_FALLBACK_PROVIDER');
  const providerRows = {};
  for (const key of ['AWS_REGION', 'AWS_SECRET_ACCESS_KEY', 'OPENAI_API_KEY', 'BOAT_CHAT_MODEL', 'BOAT_CHAT_FALLBACK_MODEL']) {
    providerRows[key] = makeNode();
    node('#setting-' + key).closest = () => providerRows[key];
  }
  primary.value = 'local'; fallback.value = '';
  ui.updateProviderFields();
  assert.ok(Object.values(providerRows).every(row => row.hidden));
  primary.value = 'openai'; fallback.value = 'bedrock';
  ui.updateProviderFields();
  assert.ok(Object.values(providerRows).every(row => !row.hidden));
  fallback.value = 'local'; ui.updateProviderFields();
  assert.equal(providerRows.AWS_SECRET_ACCESS_KEY.hidden, true);
  assert.equal(providerRows.OPENAI_API_KEY.hidden, false);
  providerRows.ANTHROPIC_API_KEY = makeNode();
  node('#setting-ANTHROPIC_API_KEY').closest = () => providerRows.ANTHROPIC_API_KEY;
  for (const [first, backup, shown] of [['claude_cli', '', true], ['local', 'claude_cli', true], ['anthropic', '', true], ['openai', 'codex_cli', false]]) {
    primary.value = first; fallback.value = backup; ui.updateProviderFields();
    assert.equal(providerRows.ANTHROPIC_API_KEY.hidden, !shown, `Anthropic key with ${first} and ${backup || 'no backup'}`);
  }
  primary.value = 'openai'; fallback.value = 'local'; ui.updateProviderFields();
  control('AWS_REGION', 'edited', { closest: () => providerRows.AWS_REGION });
  assert.equal(Object.hasOwn(ui.currentSettings(), 'AWS_REGION'), false, 'hidden edits are not submitted');
  formControls.length = 0;
  ui.renderConfiguration({ sections: [{ name: 'AI provider', advanced: false, lead: 'Choose how Boat Chat answers.' }], fields: [
    { key: 'BOAT_CHAT_PROVIDER', section: 'AI provider', kind: 'select', choices: ['local', 'openai'], label: 'Primary provider' },
    { key: 'BOAT_CHAT_FALLBACK_PROVIDER', section: 'AI provider', kind: 'select', choices: ['local', 'openai'], label: 'Fallback provider' },
  ], values: { BOAT_CHAT_PROVIDER: 'openai', BOAT_CHAT_FALLBACK_PROVIDER: 'local' }, overridden: ['BOAT_CHAT_PROVIDER'] });
  assert.match(node('#config-form').innerHTML, /Provider selection is currently controlled by a saved override/, 'provider guidance updates for mixed local/cloud choices');
  assert.match(node('#config-form').innerHTML, /saved Boat Chat override currently takes precedence/, 'provider guidance warns about saved overrides');
  // Backup settings live on the Backups tab: Settings leaves the four out, says where they went, and never counts them as edited.
  formControls.length = 0;
  const backupSpecs = ['VESSELSTACK_BACKUP', 'VESSELSTACK_BACKUP_SCHEDULE', 'VESSELSTACK_BACKUP_TIME', 'VESSELSTACK_BACKUP_KEEP'].map((key) => ({ key, section: 'Storage & history', kind: 'text', label: key, choices: [], on_tab: 'backups' }));
  const storageConfig = { sections: [{ name: 'Storage & history', advanced: true, lead: 'Where data is kept.' }], fields: [
    { key: 'INFLUXDB_ORG', section: 'Storage & history', kind: 'text', label: 'InfluxDB organization', choices: [] }, ...backupSpecs,
  ], values: { INFLUXDB_ORG: 'boat', VESSELSTACK_BACKUP: '/media/x', VESSELSTACK_BACKUP_SCHEDULE: 'daily', VESSELSTACK_BACKUP_TIME: '03:30', VESSELSTACK_BACKUP_KEEP: '2' } };
  ui.renderConfiguration(storageConfig);
  assert.match(node('#config-form').innerHTML, /Backup settings are on the Backups tab/);
  assert.match(node('#config-form').innerHTML, /data-tab-link="backups"/);
  assert.match(node('#config-form').innerHTML, /InfluxDB organization/);
  assert.doesNotMatch(node('#config-form').innerHTML, /id="setting-VESSELSTACK_BACKUP|name="VESSELSTACK_BACKUP/);
  ui.state.config = storageConfig; formControls.length = 0;
  assert.equal(ui.dirtyKeys().filter((key) => key.startsWith('VESSELSTACK_BACKUP')).length, 0, 'fields edited on another tab are never dirty here');
  ui.state.config = null;
  context.location.hostname = '192.0.2.10';
  const values = { SIGNALK_URL: 'http://127.0.0.1:3000/signalk?extra=1#fragment', SIGNALK_MODE: 'docker', SIGNALK_VESSELTWIN_PRELOAD: 'true' };
  ui.renderVesselTwin(values);
  assert.match(node('#vesseltwin-install').textContent, /included in your installation settings/);
  assert.equal(node('#vesseltwin-admin-note').hidden, true);
  assert.equal(node('#vesseltwin-admin').href, 'http://192.0.2.10:3000/admin/');
  assert.equal(ui.signalAdminUrl('wss://192.0.2.12:3443/signalk/'), 'https://192.0.2.12:3443/admin/');
  assert.equal(ui.signalAdminUrl('javascript:void(0)'), '');
  ui.renderVesselTwin({ ...values, SIGNALK_MODE: 'existing' });
  assert.match(node('#vesseltwin-install').textContent, /unchanged/);
  ui.renderVesselTwin({ ...values, SIGNALK_VESSELTWIN_PRELOAD: 'false', SIGNALK_URL: '' });
  assert.match(node('#vesseltwin-install').textContent, /stays installed/);
  assert.equal(node('#vesseltwin-admin').hidden, true); assert.equal(node('#vesseltwin-admin-note').hidden, true);
  context.location.hostname = '127.0.0.1';
  ui.renderVesselTwin({ SIGNALK_URL: 'http://127.0.0.1:3000/signalk' });
  assert.equal(node('#vesseltwin-admin-note').hidden, false);
  context.location.hostname = '192.0.2.10';
  assert.equal(ui.readingValue({ value: 12.3, unit: 'V' }), '12.30');
  assert.equal(ui.readingValue({ value: 2, unit: 'kn' }), '2.0');
}

// ---- dirty tracking, switches and secrets -----------------------------------
ui.state.config = { fields: [
  { key: 'TOKEN', kind: 'secret', read_only: false, choices: [] },
  { key: 'MODE', kind: 'select', choices: ['existing', 'docker'], read_only: false },
  { key: 'ENABLED', kind: 'boolean', choices: [], read_only: false },
], values: { TOKEN: { configured: true } } };
const tokenBox = control('TOKEN', 'replacement'); const modeBox = control('MODE', 'existing'); const enabledBox = control('ENABLED', 'on', { type: 'checkbox', checked: false, dataset: { readOnly: 'false', bool: 'true' } });
assert.deepEqual(ui.dirtyKeys(), ['TOKEN'], 'replacing a configured secret is dirty');
tokenBox.value = ''; assert.equal(ui.isConfigDirty(), false, 'blank secret preserves its value, default select and switch are clean');
enabledBox.checked = true; assert.deepEqual(ui.dirtyKeys(), ['ENABLED'], 'turning a switch on is a change');
assert.equal(ui.currentSettings().ENABLED, 'true'); enabledBox.checked = false; assert.equal(ui.currentSettings().ENABLED, 'false', 'an unchecked switch is sent as false, not dropped');
clearBoxes.push({ checked: true, dataset: { clearSecret: 'TOKEN' } });
assert.equal(ui.isConfigDirty(), true, 'clearing a configured secret is dirty'); clearBoxes.length = 0;

formControls.length = 0;
ui.state.busy = false;
control('BOAT_NAME', 'My Boat');
ui.state.config = { fields: [{ key: 'BOAT_NAME', kind: 'text', read_only: false }], values: { BOAT_NAME: 'Original' } };
ui.setBusy(true);
assert.equal(ui.isConfigDirty(), true, 'disabled busy form still reports unsaved edits');
assert.equal(node('#sb-state').textContent, 'Unsaved changes (1)');
assert.match(node('#sb-note').textContent, /restart/);
assert.equal(node('#sb-apply').disabled, true, 'Apply is off while edits are unsaved');
assert.equal(node('#apply-saved').disabled, true, 'saved apply is off while edits are unsaved');
ui.setBusy(false);
assert.equal(node('#sb-save').disabled, false); assert.equal(node('#sb-discard').disabled, false);
formControls[0].value = 'Original';
ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'No unsaved edits');
assert.equal(node('#savebar').hidden, true);
assert.equal(node('#sb-apply').disabled, true, 'nothing to apply');
assert.equal(node('#apply-saved').disabled, false, 'saved apply stays available when clean');
ui.state.configApply = { revision: ui.state.configRevision, status: 'saved' }; ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'Saved to disk');
assert.equal(node('#savebar').hidden, false);
assert.equal(node('#sb-apply').disabled, false);
assert.equal(node('#sb-apply').textContent, 'Apply');
ui.state.configApply.status = 'running'; ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'Applying saved settings…');
ui.state.configApply.status = 'uncertain'; ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'Apply status unavailable');
ui.state.configApply.status = 'applied'; ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'Apply completed'); assert.equal(node('#savebar').hidden, true);
ui.state.configApply.status = 'failed'; ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'Apply failed');
ui.state.configApply.status = 'rejected'; ui.updateConfigStatus();
assert.equal(node('#sb-state').textContent, 'Apply was rejected');
ui.state.configApply = null; ui.updateConfigStatus();

// ---- dialogs replace window.confirm -------------------------------------------
(async () => {
  fetchImpl = async () => { throw new TypeError('Failed to fetch'); };
  await assert.rejects(ui.api('/api/status'), error => /boat network/.test(error.message) && !/SSH|Failed to fetch/.test(error.message));
  context.location.hostname = '127.0.0.1';
  fetchImpl = async () => ({ ok: false, status: 502, statusText: 'Bad Gateway', json: async () => { throw new Error(); } });
  await assert.rejects(ui.api('/api/status'), error => error.status === 502 && /SSH tunnel/.test(error.message) && !/502|Bad Gateway/.test(error.message));
  fetchImpl = async () => ok({ passphrase_set: false });
  await ui.refreshAuthStatus();
  assert.equal(node('#pair-disclosure').open, true);
  assert.equal(node('#token-disclosure').open, false);
  for (const field of ['pair-code', 'passphrase', 'token', '']) {
    ui.loginError('Try again.', field);
    for (const id of ['pair-code', 'passphrase', 'token']) assert.equal(node('#' + id).attrs['aria-invalid'], String(id === field));
  }
  ui.loginError('');
  const posts = [];
  fetchImpl = async (path, options = {}) => {
    if (options.method === 'POST') { posts.push({ path, body: JSON.parse(options.body) }); return path === '/api/ports/check' ? ok({ conflicts: [] }) : ok({ id: 1, label: 'x', state: 'running', output: [] }); }
    return ok({ components: [], operation: { state: 'idle' }, installed_version: '0.6.0', running_version: '0.6.0' });
  };
  ui.state.token = 'test-token';
  ui.state.components = [{ id: 'grafana', label: 'Grafana', status: 'running' }, { id: 'signalk', label: 'Signal K', status: 'running' }];
  ui.state.installedVersion = '0.6.0';
  const askedFor = async (run) => { dialogTitles.length = 0; dialogAnswer = 'cancel'; await run(); await tick(); return dialogTitles.slice(); };
  for (const [action, title] of [['stop', 'Stop all services?'], ['restart', 'Restart all services?'], ['start', 'Start all services?'], ['install', 'Reinstall & start?'], ['apply', 'Apply saved settings?'], ['restart-panel', 'Restart the Control Panel?']]) {
    const asked = await askedFor(() => ui.runAction(action));
    assert.equal(asked.length, 1, `${action} asks first`);
    assert.equal(asked[0].title, title);
    assert.equal(posts.length, 0, `cancelling ${action} starts nothing`);
  }
  assert.match((await askedFor(() => ui.runAction('stop')))[0].items, /Home Assistant and Grafana[\s\S]*Signal K[\s\S]*Boat Chat[\s\S]*Displays/, 'Stop all lists what goes dark');
  assert.match((await askedFor(() => ui.runAction('install')))[0].items, /Live data pauses[\s\S]*Unsaved edits[\s\S]*not touched/, 'Reinstall lists its effects');
  const reviewed = await askedFor(() => ui.runAction('update', { source_directory: '/var/lib/vesselstack/releases/x' }));
  assert.match(reviewed[0].title, /update from this folder/); assert.match(reviewed[0].intro, /\/var\/lib\/vesselstack\/releases\/x/);
  for (const [verb, pattern] of [['stop', /^Stop Signal K\?$/], ['restart', /^Restart Signal K\?$/], ['remove', /^Disable Signal K\?$/]]) {
    const asked = await askedFor(() => ui.runComponent('signalk', verb));
    assert.equal(asked.length, 1, `component ${verb} asks first`); assert.match(asked[0].title, pattern);
  }
  assert.match((await askedFor(() => ui.runComponent('signalk', 'remove')))[0].intro, /stay off, including after a restart or Start all/);
  ui.state.components.push({ id: 'homeassistant', label: 'Home Assistant', status: 'running', version_update: true, example: '2026.7.0' });
  ui.renderComponents(ui.state.components, true);
  assert.match(node('#component-grid').innerHTML, /data-fk="homeassistant-update"/);
  assert.doesNotMatch(node('#component-grid').innerHTML, /data-fk="signalk-update"/);
  const plannedUpdate = await askedFor(() => ui.runComponent('homeassistant', 'update'));
  assert.equal(plannedUpdate[0].title, 'Update Home Assistant?');
  assert.match(plannedUpdate[0].items, /stops and restarts for a verified backup/);
  assert.equal(plannedUpdate[0].experimentalHidden, false);
  assert.equal(plannedUpdate[0].recommendationHidden, false);
  assert.equal(plannedUpdate[0].versionHint, ' (for example 2026.7.0)');
  assert.equal(posts.length, 0, 'cancelling a component update starts nothing');
  dialogAnswer = 'ok'; typedVersion = '2026.6.5';
  await ui.runComponent('homeassistant', 'update'); await tick();
  assert.deepEqual(posts.at(-1), { path: '/api/component', body: { component: 'homeassistant', action: 'update', version: '2026.6.5', confirmed: true } });
  ui.state.components.push({ id: 'ais-catcher', label: 'AIS-catcher', status: 'running', version_update: true, example: 'ghcr.io/jvde-github/ais-catcher:v0.71' });
  ui.renderComponents(ui.state.components, true);
  typedVersion = '';
  const aisDialog = await askedFor(() => ui.runComponent('ais-catcher', 'update'));
  assert.equal(aisDialog[0].versionHint, ' (for example v0.71)', 'AIS-catcher shows its version tag, not the full image reference');
  ui.state.components.push({ id: 'influxdb', label: 'InfluxDB', status: 'running', version_update: true });
  ui.renderComponents(ui.state.components, true);
  const noExampleDialog = await askedFor(() => ui.runComponent('influxdb', 'update'));
  assert.equal(noExampleDialog[0].versionHint, '', 'components without examples omit the version hint');
  typedVersion = ''; posts.length = 0; ui.state.busy = false; ui.state.pendingOperation = null;
  ui.state.releases = [{ id: 9, tag: 'v0.6.1', version: '0.6.1', name: 'Fixes', html_url: 'https://github.com/jclima/VesselStack/releases/tag/v0.6.1' }];
  const install = await askedFor(() => ui.installRelease(9));
  assert.equal(install[0].title, 'Back up & install 0.6.1?'); assert.equal(posts.length, 0);
  // The permanent Settings control applies clean saved values directly, without a save POST.
  {
    const applyAction = html.match(/id="apply-saved"[^>]*data-action="([^"]+)"/)[1];
    const applyTarget = { id: 'apply-saved', dataset: { action: applyAction }, closest() { return this; } };
    const clickApply = () => documentListeners.click({ target: applyTarget });
    const savedConfigApply = ui.state.configApply;
    const savedPendingOperation = ui.state.pendingOperation;
    const savedBusy = ui.state.busy;
    const savedSaving = ui.state.saving;
    const savedFieldValue = formControls[0]?.value;
    const savedPosts = posts.slice();
    formControls[0].value = 'Original';
    assert.equal(ui.isConfigDirty(), false, 'the populated Settings form is clean');
    ui.state.configApply = null; ui.state.busy = false; ui.state.saving = false;
    try { context.sessionStorage.removeItem('vesselstack_apply_pending'); } catch (_error) {}
    ui.updateConfigStatus(); assert.equal(node('#apply-saved').disabled, false);
    posts.length = 0; dialogAnswer = 'cancel'; clickApply(); await tick();
    assert.equal(posts.length, 0, 'cancelling clean Apply posts nothing');
    dialogAnswer = 'ok'; clickApply(); await tick(); await tick();
    assert.deepEqual(posts.map((post) => post.path), ['/api/ports/check', '/api/action'], 'clean Apply checks ports before posting the action');
    assert.deepEqual(posts[1].body, { action: 'apply' });
    ui.state.busy = false; ui.state.configApply = { revision: ui.state.configRevision, status: 'running' }; ui.updateConfigStatus(); assert.equal(node('#apply-saved').disabled, true);
    ui.state.busy = false; ui.state.configApply.status = 'uncertain'; ui.updateConfigStatus(); assert.equal(node('#apply-saved').disabled, true);
    ui.state.configApply = savedConfigApply; ui.state.pendingOperation = savedPendingOperation; ui.state.busy = savedBusy; ui.state.saving = savedSaving;
    formControls[0].value = savedFieldValue;
    posts.splice(0, posts.length, ...savedPosts);
    ui.updateConfigStatus();
  }
  assert.match(appSource, /function openBoatChat\(topic = ""\)/);
  assert.match(appSource, /CHAT_TOPIC_CODES/);
  assert.match(appSource, /target\.hash = `topic=\$\{encodeURIComponent\(code\)\}`/);
  assert.match(appSource, /submitGatewayLaunch\(popup, result, gateway, id, topic\)/);
  // ---- backup choice: the normal dialog when the backup works, a choice dialog when it does not ----------
  {
    const pre = (extra = {}) => ({ path: '/media/backup-drive/backups', mount: 'not_mounted', default_ok: false, fstab_mount: false, drives: [], refused: [], mounted_elsewhere: [],
      system_disk_once: { offered: true, reason: '', target: '/var/backups/vesselstack' }, skip: { offered: true }, ...extra });
    const drive = { uuid: 'AB12-CD34', label: 'BACKUP <b>', size: '58G', fstype: 'ext4', device: '/dev/sda1' };
    const originalFetch = fetchImpl;
    let preflights = [];
    const configPosts = [];
    const useBackupFetch = () => {
      fetchImpl = async (path, options = {}) => {
        if (path === '/api/backup-preflight') { if (preflights.length === 0) throw new Error('offline'); const next = preflights.length > 1 ? preflights.shift() : preflights[0]; if (next instanceof Error) throw next; return ok(next); }
        if (path === '/api/config' && options.method === 'POST') { configPosts.push(JSON.parse(options.body)); return ok({ configuration: ui.state.config }); }
        if (options.method === 'POST') { posts.push({ path, body: JSON.parse(options.body) }); return path === '/api/ports/check' ? ok({ conflicts: [] }) : ok({ id: 1, label: 'x', state: 'running', output: [] }); }
        return ok({ components: [], operation: { state: 'idle' }, installed_version: '0.6.0', running_version: '0.6.0' });
      };
    };
    const reset = () => { ui.state.busy = false; ui.state.pendingOperation = null; posts.length = 0; backupShown.length = 0; dialogTitles.length = 0; configPosts.length = 0; node('#backup-choice-ack').checked = false; node('#backup-choice-path').value = ''; };
    const pick = (value) => node('#backup-choice-options').onchange({ target: { value } });
    useBackupFetch();

    // The backup works: today's confirmation, nothing else, and no backup field in the request.
    reset(); preflights = [pre({ default_ok: true, mount: 'mounted' })]; dialogAnswer = 'ok';
    await ui.installRelease(9); await tick();
    assert.equal(backupShown.length, 0, 'a working backup never shows the choice dialog');
    assert.equal(dialogTitles[0].title, 'Back up & install 0.6.1?');
    assert.deepEqual(posts[0].body, {}, 'the normal operation preflight sends no settings');
    assert.deepEqual(posts[1].body, { action: 'update-release', release_id: 9, channel: ui.state.releaseChannel }, 'the default request is unchanged');
    // A failed lookup falls back to the same confirmation (the server still requires a mounted backup).
    reset(); preflights = [];
    await ui.installRelease(9); await tick();
    assert.equal(backupShown.length, 0); assert.equal(dialogTitles[0].title, 'Back up & install 0.6.1?');
    assert.equal(Object.hasOwn(posts.at(-1).body, 'backup'), false);

    // Not mounted: the choice dialog lists drives, refused and already-mounted ones, and escapes names.
    const listing = pre({ fstab_mount: true, drives: [drive],
      refused: [{ device: '/dev/sdb1', label: 'CAMERA', size: '29G', fstype: 'vfat', reason: 'vfat is not supported for backups' }],
      mounted_elsewhere: [{ device: '/dev/sde1', label: '', size: '16G', fstype: 'ext4', mountpoint: '/media/pi/USBSTICK' }] });
    reset(); preflights = [listing]; backupDriver = async () => { backupDialog.close('cancel'); };
    await ui.installRelease(9); await tick();
    assert.equal(dialogTitles.length, 0, 'the usual confirmation is replaced by the choice dialog'); assert.equal(backupShown.length, 1); assert.equal(posts.length, 0, 'cancel starts nothing');
    const shown = backupShown[0];
    assert.equal(shown.title, 'Back up & install 0.6.1?'); assert.match(shown.intro, /not mounted \(\/media\/backup-drive\)/);
    assert.match(shown.options, /Mount the backup drive now/); assert.match(shown.options, /Mount &quot;BACKUP &lt;b&gt;&quot; \(58G, ext4\)/); assert.doesNotMatch(shown.options, /<b>/, 'drive names are escaped');
    assert.match(shown.options, /check again/); assert.match(shown.options, /system disk this once \(not recommended\)/); assert.match(shown.options, /different backup folder/); assert.match(shown.options, /Install without a backup/);
    assert.match(shown.options, /value="fstab" checked/, 'the first safe choice is preselected, never the skip');
    assert.match(shown.notes, /\/dev\/sdb1 29G &quot;CAMERA&quot; vfat: vfat is not supported/); assert.match(shown.notes, /already mounted at \/media\/pi\/USBSTICK/);

    // Each choice posts exactly its backup object.
    const choose = async (value, action = 'update-release') => {
      reset(); preflights = [listing];
      backupDriver = async () => { pick(value); await node('#backup-choice-ok').onclick(); };
      if (action === 'update') await ui.runAction('update', { source_directory: '/var/lib/vesselstack/releases/x' }); else await ui.installRelease(9);
      await tick();
      return posts.at(-1)?.body;
    };
    assert.deepEqual((await choose('fstab')).backup, { mode: 'mount_fstab' });
    assert.deepEqual((await choose('drive:AB12-CD34')).backup, { mode: 'mount_drive', uuid: 'AB12-CD34' });
    assert.deepEqual((await choose('system')).backup, { mode: 'system_disk_once', confirm: 'system-disk-once' });
    const folderUpdate = await choose('drive:AB12-CD34', 'update');
    assert.deepEqual(folderUpdate, { action: 'update', source_directory: '/var/lib/vesselstack/releases/x', backup: { mode: 'mount_drive', uuid: 'AB12-CD34' } }, 'update from a folder offers the same choices');

    // Skipping needs the checkbox and uses the danger button.
    reset(); preflights = [listing]; let blocked;
    backupDriver = async () => {
      pick('skip');
      assert.equal(node('#backup-choice-skip-ack').hidden, false); assert.equal(node('#backup-choice-ok').disabled, true, 'the button is off until the box is ticked');
      assert.equal(node('#backup-choice-ok').className, 'danger solid'); assert.equal(node('#backup-choice-ok').textContent, 'Install without a backup');
      assert.equal(node('#backup-choice-ack-text').textContent, 'I understand there is no backup to restore if this update fails');
      await node('#backup-choice-ok').onclick(); blocked = backupDialog.open;
      node('#backup-choice-ack').checked = true; node('#backup-choice-ack').onchange();
      assert.equal(node('#backup-choice-ok').disabled, false);
      await node('#backup-choice-ok').onclick();
    };
    await ui.installRelease(9); await tick();
    assert.equal(blocked, true, 'pressing the disabled button does nothing');
    assert.deepEqual(posts.at(-1).body.backup, { mode: 'skip', confirm: 'install-without-backup' });
    pick('fstab'); assert.equal(node('#backup-choice-skip-ack').hidden, true, 'the checkbox only shows for the skip choice');

    // Turned off by the lock: neither the system disk nor the skip is offered, and the reason is shown.
    reset(); preflights = [pre({ drives: [drive], system_disk_once: { offered: false, reason: 'Turned off: VESSELSTACK_BACKUP_ALLOW_UNMOUNTED=false is set in the configuration.', target: '' }, skip: { offered: false } })];
    backupDriver = async () => { backupDialog.close('cancel'); };
    await ui.installRelease(9); await tick();
    assert.doesNotMatch(backupShown[0].options, /system disk this once|Install without a backup/); assert.match(backupShown[0].notes, /ALLOW_UNMOUNTED=false/);

    // "Check again": a drive that turned up means the normal backup, so no backup field is sent.
    reset(); preflights = [pre(), pre({ default_ok: true, mount: 'mounted' })];
    backupDriver = async () => { pick('recheck'); await node('#backup-choice-ok').onclick(); };
    await ui.installRelease(9); await tick();
    assert.equal(Object.hasOwn(posts.at(-1).body, 'backup'), false);
    // ... and a drive that is still missing keeps the dialog open with a refreshed list.
    reset(); preflights = [pre(), pre({ drives: [drive] })];
    backupDriver = async () => { pick('recheck'); await node('#backup-choice-ok').onclick(); assert.match(node('#backup-choice-options').innerHTML, /AB12-CD34/); backupDialog.close('cancel'); };
    await ui.installRelease(9); await tick();
    assert.equal(posts.length, 0);

    // A different folder is saved through the settings call, then the check runs again.
    reset(); preflights = [pre(), pre({ default_ok: true, mount: 'mounted', path: '/media/other/backups' })];
    backupDriver = async () => { pick('folder'); assert.equal(node('#backup-choice-ok').disabled, true, 'an empty folder cannot be saved'); node('#backup-choice-path').value = '/media/other/backups'; node('#backup-choice-path').oninput(); await node('#backup-choice-ok').onclick(); };
    await ui.installRelease(9); await tick();
    assert.deepEqual(configPosts, [{ settings: { VESSELSTACK_BACKUP: '/media/other/backups' } }]);
    assert.equal(Object.hasOwn(posts.at(-1).body, 'backup'), false);
    backupDriver = null; dialogAnswer = 'cancel'; preflights = [];
    fetchImpl = originalFetch;
    reset();
  }
  // Edits are never discarded and the panel never locks without asking.
  formControls[0].value = 'Edited'; ui.state.config = { fields: [{ key: 'BOAT_NAME', kind: 'text', read_only: false }], values: { BOAT_NAME: 'Original' } };
  node('#device-menu').open = true;
  assert.equal((await askedFor(() => ui.discardEdits()))[0].title, 'Discard your edits?');
  const locked = await askedFor(() => ui.lock());
  assert.equal(locked[0].title, 'Sign out and forget this device?'); assert.equal(ui.state.token, 'test-token', 'cancelling the lock keeps the session');
  assert.equal(node('#device-menu').open, false, 'sign out closes the device menu even when confirmation is needed');
  formControls[0].value = 'Original';
  // Starting everything, restarting one component and the safe actions.
  ui.state.busy = false; ui.state.pendingOperation = null; posts.length = 0;
  const backupAsked = await askedFor(() => ui.runAction('backup'));
  assert.equal(backupAsked.length, 1, 'a plain backup asks exactly once'); assert.equal(backupAsked[0].title, 'Back up now?');
  assert.match(backupAsked[0].note, /permanently deleted/);
  assert.doesNotMatch(backupAsked[0].note, /not secure/, 'easy mode may delete over plain HTTP, so the dialog must not promise otherwise');
  assert.match((await askedFor(() => ui.backupAction('now')))[0].note, /permanently deleted/, 'the Backups tab button warns too');
  assert.equal(posts.length, 0, 'cancelling the backup confirmation starts nothing');
  dialogAnswer = 'ok'; await ui.runAction('backup'); await tick();
  assert.equal(posts.at(-1).body.action, 'backup', 'confirming starts the backup');
  for (const action of ['preflight', 'bootstrap-history']) {
    ui.state.busy = false; ui.state.pendingOperation = null;
    assert.equal((await askedFor(() => ui.runAction(action))).length, 0, `${action} is not interrupting and needs no dialog`);
    assert.equal(posts.at(-1).body.action, action);
  }
  dialogAnswer = 'ok';
  ui.state.busy = false; ui.state.pendingOperation = null; posts.length = 0;
  await ui.runAction('stop'); await tick();
  assert.deepEqual(posts[0], { path: '/api/action', body: { action: 'stop' } }, 'confirming Stop all posts the same action id as before');
  ui.state.busy = false; ui.state.pendingOperation = null;
  await ui.runAction('install'); await tick();
  assert.equal(posts.at(-1).body.action, 'install', 'Reinstall & start keeps its install action id');
  ui.state.busy = false; ui.state.pendingOperation = null;
  await ui.runAction('preflight'); await tick();
  assert.equal(posts.at(-1).body.action, 'preflight', 'Check setup keeps its preflight action id');
  ui.state.busy = false; ui.state.pendingOperation = null;
  await ui.runComponent('grafana', 'remove'); await tick();
  assert.deepEqual(posts.at(-1), { path: '/api/component', body: { component: 'grafana', action: 'remove' } });
  assert.ok(ui.CONFIRMS.backup && ui.CONFIRMS.backup.ok === 'Back up now' && ui.CONFIRMS.backup.items.length > 0, 'a plain backup stops every service, so it needs its own confirmation');
  assert.doesNotMatch(html.slice(html.indexOf('<section id="home"'), html.indexOf('<section id="apps"')), /Back up now/);
  assert.equal(Object.keys(ui.CONFIRMS).sort().join(), ['apply', 'backup', 'install', 'restart', 'restart-panel', 'start', 'stop'].join());
  ui.state.pendingOperation = null; ui.state.busy = false;

  // A cancelled or failed save must never apply the previous configuration.
  {
    const requests = [];
    const field = formControls[0];
    field.value = 'Fictional boat';
    ui.state.configApply = null;
    ui.updateConfigStatus();
    assert.equal(node('#sb-apply').disabled, false);
    assert.equal(node('#sb-apply').textContent, 'Save and apply');
    let refuse = true;
    fetchImpl = async (path, options = {}) => {
      if (options.method === 'POST') requests.push([path, JSON.parse(options.body)]);
      if (path === '/api/config') return refuse
        ? { ok: false, status: 400, json: async () => ({ error: 'Check your settings.' }) }
        : ok({ configuration: { fields: ui.state.config.fields, values: { BOAT_NAME: field.value } } });
      const operation = { id: 80, state: 'succeeded', label: 'apply' };
      if (path === '/api/ports/check') return ok({ conflicts: [] });
      return ok(path === '/api/action' ? operation : { components: [], operation });
    };
    dialogAnswer = 'cancel'; await ui.applyConfiguration();
    assert.equal(requests.length, 0);
    dialogAnswer = 'ok'; await ui.applyConfiguration();
    assert.deepEqual(requests.map(([path]) => path), ['/api/config']);
    assert.equal(ui.isConfigDirty(), true);
    refuse = false; requests.length = 0;
    await ui.applyConfiguration(); await tick();
    assert.deepEqual(requests, [['/api/config', { settings: { BOAT_NAME: field.value } }], ['/api/ports/check', {}], ['/api/action', { action: 'apply' }]]);
    assert.equal(node('#savebar').hidden, true);
    assert.ok(!context.sessionStorage.getItem('vesselstack_apply_pending'));
    requests.length = 0;
    field.value = 'Another fictional boat'; ui.updateConfigStatus();
    await ui.saveConfiguration();
    assert.equal(requests.length, 1);
    assert.equal(node('#sb-apply').textContent, 'Apply');
    assert.equal(node('#sb-apply').disabled, false);
    assert.equal(context.sessionStorage.getItem('vesselstack_apply_pending'), '1');
    await ui.applyConfiguration(); await tick();
    assert.equal(requests[2][0], '/api/action');
    assert.equal(node('#savebar').hidden, true);
  }

  // A service name must never authorize controls on an unrelated project.
  {
    const saved = ui.state.containers;
    const svc = { id: 'grafana', label: 'Grafana', name: 'vesselstack-grafana', group: 'core',
      state: 'running', health: 'healthy', actions: ['stop', 'restart', 'update'], uptime_seconds: 3600,
      memory_mb: 16, cpu_percent: 0, restarts: 0, image: 'example/grafana:1' };
    const addon = { ...svc, label: 'Dockge', id: 'dockge', group: 'addon', name: 'vesselstack-addon-dockge' };
    const custom = { ...svc, name: 'custom', label: '<unsafe>', group: 'other', state: 'exited', health: null };
    const disabled = { ...svc, name: 'disabled', state: 'exited', health: null, disabled: true };
    const unhealthy = { ...svc, name: 'unhealthy', state: 'running', health: 'unhealthy' };
    ui.state.containers = { ...saved, items: [svc, addon, custom, disabled, unhealthy], refreshedAt: '2026-01-01T00:00:00Z',
      expanded: new Set([svc.name, addon.name, custom.name]), events: new Map() };
    ui.renderContainers();
    const html = node('#containers-list').innerHTML;
    assert.match(html, /1h 0m/);
    assert.match(html, /16 MB/);
    assert.match(html, /0% CPU/);
    assert.match(html, /Check recent events/);
    assert.match(html, /Change version/);
    assert.match(html, /&lt;unsafe&gt;/);
    assert.doesNotMatch(ui.containerCard(custom), /data-container-action|data-container-events|<unsafe>/);
    assert.doesNotMatch(ui.containerCard(addon), /data-container-action/);
    ui.state.containers.filter = 'attention';
    ui.renderContainers();
    assert.match(node('#containers-list').innerHTML, /Unhealthy/);
    assert.doesNotMatch(node('#containers-list').innerHTML, /Dockge|vesselstack-grafana|Stopped/);
    ui.state.containers.filter = 'all';
    ui.state.containers.query = 'DOCK';
    ui.renderContainers();
    assert.match(node('#containers-list').innerHTML, /Go to Apps/);
    assert.doesNotMatch(node('#containers-list').innerHTML, /vesselstack-grafana/);
    ui.state.containers.stale = true;
    assert.doesNotMatch(ui.containerCard(svc), /data-container-action/);
    ui.state.containers = saved;
  }

  // ---- components: names, statuses, menu, configure -----------------------
  ui.state.apps = { ...ui.state.apps, items: [
    { id: 'grafana', label: 'Grafana', description: 'View trends', category: 'See trends', installed: true, status: 'running', actions: ['stop'], launch_port: 3000 },
    { id: 'uptime-kuma', label: 'Uptime Kuma', description: 'Check services', category: 'Monitor', installed: false, retained: true, status: 'disabled', actions: ['add', 'start'] },
  ], view: 'installed', selected: null, details: null };
  ui.renderApps();
  assert.match(node('#apps-grid').innerHTML, /Grafana/);
  assert.doesNotMatch(node('#apps-grid').innerHTML, /Uptime Kuma/);
  ui.state.apps.view = 'store'; ui.renderApps();
  assert.match(node('#apps-grid').innerHTML, /Uptime Kuma/);
  assert.match(node('#apps-grid').innerHTML, />Enable</);
  context.location.protocol = 'http:';
  assert.equal(ui.appLaunchUrl({ launch_port: 3000 }), '', 'loopback launch URLs stay hidden');
  context.location.hostname = 'boat.example';
  assert.equal(ui.appLaunchUrl({ launch_port: 3000 }), 'http://boat.example:3000/');
  assert.equal(ui.appLaunchUrl({ launch_port: 70000 }), '');
  context.location.hostname = '127.0.0.1';

  const comps = [
    { id: 'grafana', label: 'Grafana', description: 'Charts', section: 'Services & ports', manageable: true, enabled: true, state: 'running', status: 'running' },
    { id: 'homepage', label: 'Home page', description: 'Start page', section: 'Services & ports', manageable: true, enabled: true, state: 'exited', status: 'stopped' },
    { id: 'telegram', label: 'Telegram chat bot', description: 'Chat bot', section: 'Boat Chat', manageable: false, enabled: false, state: 'active', status: 'disabled', still_running: true },
    { id: 'socketcan', label: 'SocketCAN', description: 'CAN', section: 'Signal K & NMEA 2000', manageable: false, enabled: false, state: 'inactive', status: 'disabled' },
    { id: 'ais-catcher', label: 'AIS-catcher', description: 'AIS', section: 'AIS receiver', manageable: false, enabled: true, state: 'unknown', status: 'unknown' },
    { id: 'control-panel', label: 'Control Panel', status: 'running' },
  ];
  const appsBefore = ui.state.apps.items; ui.state.apps.items = [];
  ui.renderComponents(comps, true);
  const grid = node('#component-grid').innerHTML;
  assert.match(grid, /<h3>AIS-catcher<\/h3>/); assert.match(grid, /<h3>Telegram chat bot<\/h3>/); assert.match(grid, /<h3>SocketCAN<\/h3>/);
  assert.doesNotMatch(grid, /Control Panel<\/h3>/, 'the panel does not list itself');
  assert.doesNotMatch(grid, /Active|Available|Ais Catcher|Socketcan/, 'only Running, Stopped and Disabled words, real names');
  assert.match(grid, /status running">Running/); assert.match(grid, /status stopped">Stopped/); assert.match(grid, /status disabled">Disabled/); assert.match(grid, /status unknown">Unknown/);
  assert.match(grid, /data-configure-section="Services &amp; ports"/, 'Configure link where there are settings');
  assert.match(grid, /Turn on in Settings/, 'a config-driven disabled component points at Settings');
  assert.match(grid, /Still running although it is turned off/);
  assert.doesNotMatch(grid, /data-verb="remove"[^>]*>Remove/, 'no Remove button, only the menu');
  assert.match(grid, /aria-label="More actions for Grafana"/);
  assert.doesNotMatch(grid, /aria-label="More actions for (Telegram|SocketCAN|AIS)/, 'only core services can be disabled');
  assert.equal(node('#service-line').className, 'service-line warn');
  ui.renderComponents(comps);
  assert.match(serviceText(), /is stopped/);
  ui.state.menuOpen = 'grafana'; ui.renderComponents(comps, true);
  assert.match(node('#component-grid').innerHTML, /removes its container and marks it disabled/, 'the menu explains what Disable does');
  ui.state.menuOpen = null;
  ui.renderComponents([{ id: 'grafana', label: 'Grafana', manageable: true, enabled: false, state: 'running', status: 'disabled', still_running: true }], true);
  assert.match(node('#component-grid').innerHTML, /Retry disabling/, 'disabled but still running core component offers a retry');
  ui.renderComponents([{ id: 'grafana', label: 'Grafana', manageable: true, enabled: false, state: 'stopped', status: 'disabled' }], true);
  assert.doesNotMatch(node('#component-grid').innerHTML, /Retry disabling/); assert.match(node('#component-grid').innerHTML, />Enable</);
  ui.renderComponents([{ id: 'socketcan', label: 'SocketCAN', manageable: false, enabled: true, state: 'active', status: 'running' }], true);
  assert.doesNotMatch(node('#component-grid').innerHTML, /Add component|Remove|Retry removal|data-verb="add"/, 'hardware never offers membership actions');
  ui.renderComponents([{ id: 'a', label: 'A', status: 'running' }, { id: 'b', label: 'B', status: 'running' }], true);
  assert.equal(node('#service-line').hidden, true);
  assert.equal(node('#service-line').hidden, true, 'healthy service counts stay off Home');
  ui.renderComponents(ui.state.components);

  // Existing Signal K is an external, read-only component. Its status is
  // intentionally distinct from managed service actions and labels.
  ui.renderComponents([
    { id: 'signalk-existing', kind: 'external', label: 'Signal K', status: 'running', description: 'Connected to the existing Signal K server.', section: 'Configure', manageable: true, version_update: true },
    { id: 'alerts', label: 'Alerts', description: 'Sends configured boat alerts through Telegram.', section: 'Boat Chat', manageable: false, enabled: false, state: 'inactive', status: 'disabled' },
  ], true);
  let external = node('#component-grid').innerHTML;
  assert.match(external, /status running">Connected/);
  assert.match(external, /Connected to the existing Signal K server/);
  assert.match(external, /<h3>Alerts<\/h3>[\s\S]*status disabled">Disabled/);
  assert.match(external, /Alerts[\s\S]*Turn on in Settings/);
  assert.match(external, /data-configure-section="Configure"/);
  assert.doesNotMatch(external, /data-verb="(?:start|stop|restart|add|remove|update)"|data-more=/);
  assert.equal(node('#service-line').hidden, true);
  assert.doesNotMatch(serviceText(), /stopped/);
  ui.renderComponents([{ id: 'signalk-existing', kind: 'external', label: 'Signal K', status: 'unknown', description: 'Signal K could not be verified.', section: 'Configure' }], true);
  external = node('#component-grid').innerHTML;
  assert.match(external, /status unknown">Not verified/);
  assert.match(external, /data-configure-section="Configure"/);
  assert.equal(node('#service-line').className, 'service-line warn');

  // Apps carries the services that have an app entry; the rest, and any without a Start there, keep a card.
  Object.assign(ui.state.apps, { view: 'installed', selected: null, loading: false });
  ui.state.apps.items = [{ id: 'grafana', status: 'stopped' }, { id: 'signalk', status: 'external' }, { id: 'influxdb', status: 'unknown' }];
  ui.renderComponents([{ id: 'grafana', label: 'Grafana', status: 'stopped' }, { id: 'signalk', label: 'Signal K (Docker)', status: 'running' },
    { id: 'influxdb', label: 'InfluxDB', status: 'unknown' }, { id: 'firewall', label: 'Network firewall', status: 'running' }], true);
  const others = node('#component-grid').innerHTML;
  assert.doesNotMatch(others, /<h3>Grafana<\/h3>/);
  assert.match(others, /<h3>Signal K \(Docker\)<\/h3>[\s\S]*<h3>InfluxDB<\/h3>[\s\S]*<h3>Network firewall<\/h3>/);
  assert.equal(node('#other-services').hidden, false);
  // A crash-looping service is "starting" in Apps, with no actions there, so its card keeps Stop.
  ui.state.apps.items = [{ id: 'grafana', status: 'starting' }];
  ui.renderComponents([{ id: 'grafana', label: 'Grafana', status: 'running', manageable: true }], true);
  assert.match(node('#component-grid').innerHTML, /<h3>Grafana<\/h3>[\s\S]*data-verb="stop"/);
  ui.state.apps.items = [];

  // Rendered diagnostics never expose raw systemctl text, regardless of which
  // server field supplied it; deliberate safe messages remain unchanged.
  for (const field of ['detail', 'last_error', 'lastError']) {
    const raw = { id: 'grafana', label: 'Grafana', status: 'stopped', [field]: 'private-token Failed to connect to bus' };
    ui.renderComponents([raw], true);
    const markup = node('#component-grid').innerHTML;
    assert.match(markup, /VesselStack could not check this system/);
    assert.doesNotMatch(markup, /private-token/);
  }
  ui.renderComponents([{ id: 'grafana', label: 'Grafana', status: 'stopped', detail: "Command '['systemctl']' timed out after 3 seconds" }], true);
  assert.match(node('#component-grid').innerHTML, /VesselStack could not check this system/);
  ui.renderComponents([{ id: 'grafana', label: 'Grafana', status: 'stopped', detail: 'This system is not installed.' }], true);
  assert.match(node('#component-grid').innerHTML, /This system is not installed\./);
  ui.state.apps.items = appsBefore;

  // ---- result banner -----------------------------------------------------------
  ui.state.components = [{ id: 'grafana', label: 'Grafana', status: 'running' }];
  ui.state.bootId = 'boot'; ui.state.status = { backup: { path: '/media/backup', mount: 'mounted', state: 'ok', last_backup_at: Math.floor(Date.now() / 1000) - 60 } };
  const now = Math.floor(Date.now() / 1000);
  ui.renderOperation({ id: 3, label: 'backup', state: 'failed', started_at: now - 5, finished_at: now, output: ['ctl: running backup', 'ERROR: backup mount /media/backup is not mounted'], summary: { reason: 'backup mount /media/backup is not mounted' } });
  assert.doesNotMatch(node('#banner').innerHTML, /role="(?:alert|status)"/); assert.match(node('#banner').innerHTML, /Backup failed<\/strong>\. backup mount \/media\/backup is not mounted\. Plug in or mount the backup drive and try again\./);
  assert.match(node('#banner').innerHTML, /<details class="disc"><summary>Show details<\/summary><pre class="log"[^>]*>ctl: running backup\nERROR/, 'details hold the operation log');
  assert.doesNotMatch(node('#banner').innerHTML, /Update failed/, 'no update wording for a backup');
  assert.match(node('#banner').innerHTML, /aria-label="Dismiss message"/);
  ui.renderOperation({ id: 5, label: 'backup', state: 'failed', started_at: now - 5, finished_at: now, output: ['x'], summary: { reason: 'backup mount /media/backup is not mounted', fix: 'mount the backup drive at /media/backup and run again, or pass <b>--allow-unmounted</b>. sudo env X=1 vesselstackctl update <i>' } });
  assert.match(node('#banner').innerHTML, /<div class="fix"><strong>To fix:<\/strong> mount the backup drive at \/media\/backup and run again, or pass &lt;b&gt;--allow-unmounted&lt;\/b&gt;\. <span class="mono">sudo env X=1 vesselstackctl update &lt;i&gt;<\/span><\/div>/, 'the fix is shown escaped with the command in monospace');
  assert.doesNotMatch(node('#banner').innerHTML, /<b>|<i>/, 'no injected markup');
  ui.renderOperation({ id: 4, label: 'backup', state: 'succeeded', started_at: now, finished_at: now, output: ['x'], summary: { saved_path: '/media/backup/vesselstack-1.tar.gz' } });
  assert.match(node('#banner').innerHTML, /Backup finished [^<]*<\/strong>\. Saved to <span class="mono">\/media\/backup\/vesselstack-1\.tar\.gz<\/span>/);
  assert.doesNotMatch(node('#banner').innerHTML, /restart vesselstack-control-panel/, 'no routine restart advice on success');
  ui.renderOperation({ id: 5, label: 'stop grafana', state: 'running', started_at: now, output: [] });
  assert.match(node('#banner').innerHTML, /Stopping Grafana…/); assert.equal(ui.state.busy, true);
  ui.renderOperation({ id: 5, label: 'stop grafana', state: 'succeeded', started_at: now, finished_at: now, output: [] });
  assert.match(node('#banner').innerHTML, /Grafana stopped [^<]*</); assert.equal(ui.state.busy, false);
  ui.renderOperation({ id: 6, label: 'update-release', state: 'succeeded', phase: 'complete', target_version: '0.6.1', running_version: '0.6.1', started_at: now, finished_at: now, output: [] });
  assert.match(node('#banner').innerHTML, /Installed 0\.6\.1/);
  ui.renderOperation({ id: 7, label: 'update-release', state: 'succeeded', phase: 'installing', target_version: '0.6.1', running_version: '0.6.0', started_at: now, output: [] });
  assert.match(node('#banner').innerHTML, /waiting for the Control Panel to confirm/); assert.equal(ui.state.busy, true, 'unverified update success keeps controls locked');
  ui.state.busy = false; ui.state.operationRunning = false; ui.state.pendingOperation = null;
  ui.renderOperation({ id: 3, label: 'backup', state: 'failed', started_at: now - 5, finished_at: now, output: ['e'], summary: { reason: 'boom' } });
  assert.match(node('#banner').innerHTML, /Backup failed/);
  context.document.querySelector('#banner').innerHTML = node('#banner').innerHTML;
  ui.state.dismissed.add(`boot:3:${now - 5}:backup`);
  ui.renderOperation({ id: 3, label: 'backup', state: 'failed', started_at: now - 5, finished_at: now, output: ['e'], summary: { reason: 'boom' } });
  assert.equal(node('#banner').innerHTML, '', 'a dismissed result stays dismissed across polls');
  ui.renderOperation({ id: 1, label: 'backup', state: 'succeeded', started_at: now - 7200, finished_at: now - 7100, output: [] });
  assert.equal(node('#banner').innerHTML, '', 'an old result from an earlier session is not shown');
  // ---- heater hold: Home Assistant was left alone, and only a ticked box goes on -------------
  {
    const statement = 'I have checked this heater, or switched it off at the breaker.';
    const componentPosts = [];
    const before = fetchImpl;
    fetchImpl = async (path, options = {}) => {
      if (path === '/api/component') componentPosts.push(JSON.parse(options.body));
      return { ok: true, json: async () => ({ id: 41, label: 'restart homeassistant', state: 'running', output: [] }) };
    };
    const held = (id, label, switches) => ({ id, label, state: 'failed', started_at: now, finished_at: now, output: ['WARNING: x'], summary: { reason: 'x' }, heater_hold: { switches, retry: { component: 'homeassistant', action: label.split(' ')[0] } } });
    ui.state.busy = false; ui.state.pendingOperation = null; ui.state.operationRunning = false;
    ui.renderOperation(held(40, 'restart homeassistant', ['switch.fictional_<heater>']));
    const banner = node('#banner').innerHTML;
    assert.match(banner, /Home Assistant was not restarted<\/strong>\. Not confirmed off: switch\.fictional_&lt;heater&gt;\. Check the heater, or switch it off at the breaker\./);
    assert.match(banner, /data-heater-continue="restart"/);
    assert.equal(componentPosts.length, 0, 'the hold sends nothing by itself');
    ui.renderOperation(held(42, 'stop homeassistant', []));
    assert.match(node('#banner').innerHTML, /Home Assistant was not stopped<\/strong>\. VesselStack could not tell whether every heater is off\./);
    const show = dialog.showModal;
    const seen = [];
    let answer = 'cancel';
    dialog.showModal = function showHold() {
      seen.push({ title: node('#confirm-title').textContent, hidden: node('#confirm-checked-wrap').hidden, label: node('#confirm-checked-text').textContent, disabled: node('#confirm-ok').disabled, checked: node('#confirm-checked').checked });
      node('#confirm-checked').checked = true; node('#confirm-checked').onchange();
      seen.push({ disabled: node('#confirm-ok').disabled });
      this.returnValue = answer;
      this.onclose();
    };
    ui.renderOperation(held(43, 'restart homeassistant', ['switch.fictional_heater']));
    const continueTarget = { dataset: { heaterContinue: 'restart' }, closest() { return this; } };
    documentListeners.click({ target: continueTarget }); await tick();
    assert.deepEqual(seen, [{ title: 'Restart Home Assistant?', hidden: false, label: statement, disabled: true, checked: false }, { disabled: false }]);
    assert.equal(componentPosts.length, 0, 'cancelling sends nothing');
    answer = 'ok';
    documentListeners.click({ target: continueTarget }); await tick(); await tick();
    assert.deepEqual(componentPosts, [{ component: 'homeassistant', action: 'restart', heater_checked: true }]);
    // Stop all, Restart all and every update: the same banner, box and one-request flag.
    const sent = [];
    fetchImpl = async (path, options = {}) => {
      if (path === '/api/component' || path === '/api/action') sent.push([path, JSON.parse(options.body)]);
      if (path === '/api/ports/check') return ok({ conflicts: [] });
      return ok({ id: 60, label: 'x', state: 'running', output: [] });
    };
    const uuid = '1111-2222';
    const folder = '/var/lib/vesselstack/releases/vesselstack-9.9.9';
    for (const [label, retry, banner, title, button, backupWords, extra] of [
      ['stop', { action: 'stop' }, 'Stop all did not run', 'Stop all services?', 'Stop all', '', {}],
      ['restart', { action: 'restart' }, 'Restart all did not run', 'Restart all services?', 'Restart all', '', {}],
      ['update', { action: 'update', source_directory: folder }, 'The update did not start', 'Back up &amp; update from this folder?', 'Back up &amp; update', '', {}],
      ['update', { action: 'update', source_directory: folder, backup: { mode: 'mount_drive', uuid } }, 'The update did not start', 'Back up &amp; update from this folder?', 'Back up &amp; update', ' The backup goes to the drive you chose.', {}],
      ['update-release', { action: 'update-release', release_id: 9, channel: 'stable', backup: { mode: 'skip', confirm: 'install-without-backup' } }, 'The update did not start', 'Update to 9.9.9?', 'Update', ' No backup will be made, as you chose.', { target_version: '9.9.9' }],
      ['update-release', { action: 'update-release', release_id: 9, channel: 'lab', backup: { mode: 'system_disk_once', confirm: 'system-disk-once' } }, 'The update did not start', 'Update to 9.9.9?', 'Update', ' The backup goes to the system disk this once, as you chose.', { target_version: '9.9.9' }],
      ['update grafana', { component: 'grafana', action: 'update', version: '1.2.3', confirmed: true }, 'Grafana was not updated', 'Update Grafana?', 'Back up &amp; update', '', {}],
    ]) {
      const known = ui.state.components;
      ui.state.components = [{ id: 'grafana', label: 'Grafana' }];
      ui.state.busy = false; ui.state.pendingOperation = null; ui.state.operationRunning = false;
      sent.length = 0; seen.length = 0; answer = 'cancel';
      ui.renderOperation({ ...held(50 + seen.length, label, ['switch.fictional_heater']), ...extra, heater_hold: { switches: ['switch.fictional_heater'], retry } });
      const shown = node('#banner').innerHTML;
      assert.ok(shown.includes(`<strong>${banner}</strong>. Not confirmed off: switch.fictional_heater. Check the heater, or switch it off at the breaker.`), `${label}: ${shown}`);
      assert.match(shown, /data-heater-continue/);
      const target = { dataset: { heaterContinue: retry.action }, closest() { return this; } };
      dialog.showModal = function showHold() {
        seen.push({ title: node('#confirm-title').textContent, intro: node('#confirm-intro').textContent, ok: node('#confirm-ok').textContent, label: node('#confirm-checked-text').textContent, disabled: node('#confirm-ok').disabled });
        node('#confirm-checked').checked = true; node('#confirm-checked').onchange();
        this.returnValue = answer;
        this.onclose();
      };
      documentListeners.click({ target }); await tick();
      const plain = (text) => text.replaceAll('&amp;', '&');
      assert.deepEqual(seen, [{ title: plain(title), intro: `A heater was not confirmed off. It may stay on while Home Assistant is down.${backupWords}${retry.component && retry.action === 'update' ? ' VesselStack gives heaters no permit until the update ends, including the download.' : ''}`, ok: plain(button), label: statement, disabled: true }], label);
      assert.equal(sent.length, 0, 'cancelling sends nothing');
      answer = 'ok';
      documentListeners.click({ target }); await tick(); await tick(); await tick();
      assert.deepEqual(sent, [[retry.component ? '/api/component' : '/api/action', { ...retry, heater_checked: true }]], `${label} sends the same request with the flag`);
      ui.state.components = known;
    }
    // A hold with no request to repeat offers nothing that would send one.
    ui.state.busy = false; ui.state.pendingOperation = null; ui.state.operationRunning = false;
    ui.renderOperation({ ...held(70, 'stop', []), heater_hold: { switches: [] } });
    assert.match(node('#banner').innerHTML, /Stop all did not run<\/strong>\. VesselStack could not tell/);
    assert.doesNotMatch(node('#banner').innerHTML, /data-heater-continue/);
    dialog.showModal = show;
    ui.state.busy = false; ui.state.pendingOperation = null; ui.state.operationRunning = false;
    await ui.runComponent('grafana', 'remove'); await tick();
    assert.equal(node('#confirm-checked-wrap').hidden, true, 'other confirmations have no box');
    assert.equal(node('#confirm-ok').disabled, false);
    assert.match(html, /<label id="confirm-checked-wrap" class="ack" hidden><input type="checkbox" id="confirm-checked">/);
    fetchImpl = before;
    ui.state.busy = false; ui.state.pendingOperation = null; ui.state.operationRunning = false;
  }

  assert.match(ui.describeOperation({ label: 'remove grafana' }).done, /disabled/);
  assert.equal(ui.operationSucceeded({ label: 'backup', state: 'succeeded', output: [] }), true);
  assert.equal(ui.operationSucceeded({ label: 'restart grafana', state: 'succeeded' }), true);

  assert.match(ui.describeOperation({ label: 'update-release', target_version: '0.6.2', backup_skipped: true }).running, /without a backup/);
  assert.match(ui.describeOperation({ label: 'update-release', target_version: '0.6.2', backup_mode: 'skip' }).done, /no backup was made/);
  assert.doesNotMatch(JSON.stringify(ui.describeOperation({ label: 'update-release', target_version: '0.6.2', backup_skipped: true })), /backed up first/, 'a skipped backup is never described as made');
  assert.match(ui.describeOperation({ label: 'update', backup_skipped: true }).running, /without a backup/);
  assert.match(ui.describeOperation({ label: 'update-release', target_version: '0.6.2' }).running, /Backing up, then installing 0\.6\.2/);

  // ---- field markup ----------------------------------------------------------
  assert.equal(ui.optionLabel('BOAT_UNITS', 'us_customary'), 'US customary');
  assert.equal(ui.dimensionFromMetres('12', 'us_customary'), '39.37');
  assert.equal(ui.dimensionFromMetres('12.345', 'metric'), '12.345');
  assert.equal(ui.dimensionToMetres('39.37', 'us_customary'), '11.999976');
  assert.equal(ui.dimensionToMetres('', 'us_customary'), '');
  assert.equal(ui.dimensionToMetres('not-a-number', 'us_customary'), 'not-a-number');
  // Dimension controls keep a canonical metre value beside the displayed value.
  formControls.length = 0;
  const dimensionField = (key, value) => {
    const label = { firstChild: { textContent: '' } };
    const help = { replaceChildren() {}, appendChild() {} };
    const field = { querySelector: (selector) => selector === 'label' ? label : selector === '.help' ? help : null, classList: { remove() {} } };
    const item = control(key, value, { dataset: { readOnly: 'false' }, closest: () => field, removeAttribute() {} });
    nodes.set(`#setting-${key}`, item);
    return item;
  };
  const units = control('BOAT_UNITS', 'metric'); nodes.set('#setting-BOAT_UNITS', units);
  const loa = dimensionField('BOAT_LOA_M', '3');
  const beam = dimensionField('BOAT_BEAM_M', '1');
  ui.state.config = { fields: [{ key: 'BOAT_UNITS', kind: 'select', read_only: false }, { key: 'BOAT_LOA_M', kind: 'number', read_only: false }, { key: 'BOAT_BEAM_M', kind: 'number', read_only: false }], values: { BOAT_UNITS: 'metric', BOAT_LOA_M: '3', BOAT_BEAM_M: '1' } };
  ui.state.dimensionUnits = 'metric'; ui.updateDimensionFields('metric');
  loa.value = '3.20041'; beam.value = '';
  units.value = 'us_customary'; ui.updateDimensionFields('metric');
  assert.equal(loa.value, '10.5'); assert.equal(beam.value, '');
  units.value = 'metric'; ui.updateDimensionFields('us_customary');
  assert.equal(loa.value, '3.20041', 'edited metric precision survives a feet round trip');
  assert.equal(ui.currentSettings().BOAT_LOA_M, '3.20041');
  assert.equal(ui.currentSettings().BOAT_BEAM_M, '', 'cleared dimensions remain empty across toggles');
  units.value = 'us_customary'; ui.updateDimensionFields('metric');
  loa.value = '40';
  let dimensionPost = null;
  ui.state.token = 'dimension-token';
  fetchImpl = async (path, options) => { if (path === '/api/config') { dimensionPost = JSON.parse(options.body); return ok({ configuration: ui.state.config }); } return ok({}); };
  await ui.saveConfiguration();
  assert.deepEqual(dimensionPost.settings, { BOAT_UNITS: 'us_customary', BOAT_LOA_M: '12.192', BOAT_BEAM_M: '' }, 'edited US dimensions are posted as metres');
  formControls.length = 0; ui.state.config = null; ui.state.token = '';
  assert.equal(ui.optionLabel('BOAT_CHAT_FALLBACK_PROVIDER', ''), 'None');
  const selectMarkup = ui.fieldMarkup({ key: 'SIGNALK_MODE', label: 'Signal K mode', kind: 'select', choices: ['docker', 'existing'], description: 'Help <b>text</b>', read_only: false }, 'existing');
  assert.match(selectMarkup, /<option value="docker" >Docker \(recommended\)<\/option>/, 'select options show human labels but keep stored values');
  assert.match(selectMarkup, /aria-describedby="setting-SIGNALK_MODE-err setting-SIGNALK_MODE-help"/); assert.match(selectMarkup, /Help &lt;b&gt;text&lt;\/b&gt;/);
  assert.match(selectMarkup, /id="setting-SIGNALK_MODE-err" role="alert"/, 'room for an inline error next to the field');
  const switchMarkup = ui.fieldMarkup({ key: 'SOCKETCAN_ENABLE', label: 'Read the NMEA 2000 network', kind: 'boolean', description: 'Turn on after testing', read_only: false }, 'true');
  assert.match(switchMarkup, /type="checkbox"[^>]*data-bool="true"[^>]*checked/); assert.match(switchMarkup, /<strong>Read the NMEA 2000 network/);
  const secretMarkup = ui.fieldMarkup({ key: 'OPENAI_API_KEY', label: 'OpenAI API key', kind: 'secret', description: 'x', read_only: false }, { configured: true });
  assert.match(secretMarkup, /Saved · leave blank to keep/); assert.doesNotMatch(secretMarkup, /value="[^"]+"[^>]*name="OPENAI/);
  assert.doesNotMatch(selectMarkup + switchMarkup + secretMarkup, /`/, 'no literal backticks');
  const codeHelp = ui.fieldMarkup({ key: 'REMOTE_ACCESS', label: 'Remote access', kind: 'select', choices: ['off'], description: 'Run `sudo vesselstackctl remote enable` on the boat computer', read_only: false }, 'off');
  assert.match(codeHelp, /Run `sudo vesselstackctl remote enable` on the boat computer/);
  const unsafeHelp = ui.fieldMarkup({ key: 'HELP', label: 'Help', kind: 'text', description: 'Use `<script>` and <b>never trust HTML</b>', read_only: false }, '');
  assert.doesNotMatch(unsafeHelp, /<script>/); assert.match(unsafeHelp, /&lt;script&gt;/); assert.match(unsafeHelp, /&lt;b&gt;never trust HTML&lt;\/b&gt;/);
  const helpNode = new FakeEl('span');
  const helpInput = 'Run `sudo vesselstackctl remote enable`; unknown `backticks` and <b>markup</b>. 127.0.0.1, but not 127.0.0.10.';
  ui.hydrateHelpSpan(helpNode, helpInput);
  assert.equal(helpNode.textContent, helpInput, 'help hydration preserves every input character');
  assert.equal(helpNode.children.filter((child) => child.tagName === 'code').map((child) => child.textContent).join('|'), 'sudo vesselstackctl remote enable|127.0.0.1');
  assert.equal(helpNode.children.filter((child) => child.tagName === 'code').length, 2, 'known tokens are styled with boundaries and longest matches');
  const punctuationNode = new FakeEl('span');
  ui.hydrateHelpSpan(punctuationNode, 'sudo vesselstackctl panel-access local. 127.0.0.1, 127.0.0.1/foo 127.0.0.10');
  assert.equal(punctuationNode.textContent, 'sudo vesselstackctl panel-access local. 127.0.0.1, 127.0.0.1/foo 127.0.0.10');
  assert.deepEqual(punctuationNode.children.filter((child) => child.tagName === 'code').map((child) => child.textContent), ['sudo vesselstackctl panel-access local', '127.0.0.1']);
  const repeatedOne = new FakeEl('span'), repeatedTwo = new FakeEl('span');
  const repeatedInput = '127.0.0.1 and 127.0.0.1; CUSTOM_SETTING and CUSTOM_SETTINGX';
  ui.hydrateHelpSpan(repeatedOne, repeatedInput, ['CUSTOM_SETTING']);
  ui.hydrateHelpSpan(repeatedTwo, repeatedInput, ['CUSTOM_SETTING']);
  assert.equal(repeatedOne.textContent, repeatedInput); assert.equal(repeatedTwo.textContent, repeatedInput);
  assert.deepEqual(repeatedOne.children.filter((child) => child.tagName === 'code').map((child) => child.textContent), ['127.0.0.1', '127.0.0.1', 'CUSTOM_SETTING']);
  const mapped = new FakeEl('span'); mapped.id = 'setting-CUSTOM_SETTING-help'; mapped.setAttribute('id', mapped.id);
  const mappedContainer = { querySelectorAll: () => [mapped] };
  ui.hydrateHelp(mappedContainer, [{ key: 'CUSTOM_SETTING', description: 'Use CUSTOM_SETTING twice: CUSTOM_SETTING.' }]);
  assert.equal(mapped.textContent, 'Use CUSTOM_SETTING twice: CUSTOM_SETTING.');
  assert.equal(mapped.children.filter((child) => child.tagName === 'code').length, 2, 'configuration fields hydrate through the container mapping');

  // ---- toasts --------------------------------------------------------------
  ui.toast('Something failed', true);
  assert.match(node('#toast').className, /error/);
  assert.equal(node('#toast-close').hidden, false, 'error toast offers a dismiss button');
  ui.toast('Fine'); assert.equal(node('#toast-close').hidden, true);
  assert.match(css, /#toast button\{min-height:44px/, 'toast Dismiss is a 44px target');

  // ---- updates --------------------------------------------------------------
  ui.state.busy = false; ui.state.installedVersion = '0.6.0'; ui.state.releaseChecked = false; ui.state.releases = [];
  ui.renderUpdates();
  assert.match(node('#release-result').innerHTML, /Not checked yet\./);
  assert.doesNotMatch(node('#release-result').innerHTML, /Nothing is contacted/);
  assert.equal(node('#update-badge').hidden, true);
  ui.renderReleases({ channel: 'stable', installed_version: '0.6.0', running_version: '0.6.0', releases: [] });
  assert.match(node('#release-result').innerHTML, /You're up to date on 0\.6\.0/); assert.equal(node('#update-badge').hidden, true);
  ui.renderReleases({ channel: 'stable', installed_version: '0.6.0', running_version: '0.6.0', releases: [
    { id: 42601, tag: 'v0.6.1', version: '0.6.1', name: 'Fixes', html_url: 'https://github.com/jclima/VesselStack/releases/tag/v0.6.1' },
    { id: 1, tag: 'v0.5.0', version: '0.5.0', name: 'Old', html_url: 'https://github.com/jclima/VesselStack/releases/tag/v0.5.0' },
    { id: 2, tag: 'v9', version: '9.0.0', name: 'Bad link', html_url: 'https://evil.example/releases/tag/v9' }] });
  assert.match(node('#release-result').innerHTML, /0\.6\.1 is available/); assert.match(node('#release-result').innerHTML, /Back up &amp; install 0\.6\.1/);
  assert.doesNotMatch(node('#release-result').innerHTML, /0\.5\.0|9\.0\.0|evil\.example/, 'older and unreviewable releases are never offered');
  assert.equal(node('#update-badge').hidden, false); assert.equal(node('#update-badge').textContent, '1');

  // An unfinished installation: persistent notice (escaped), no restart note, and a resumable release row.
  const hostile = '/x/<img src=x onerror=alert(1)>.tar.gz';
  const incomplete = { components: [], operation: { state: 'idle' }, installed_version: '0.6.1', running_version: '0.6.0', boot_id: 'b1', restart_needed: true, install_incomplete: { version: '0.6.1', from: '0.6.0', started: '2026-01-02T03:04:05Z', backup: hostile } };
  ui.state.token = 'incomplete-token'; ui.state.bootId = null;
  fetchImpl = () => Promise.resolve(ok(incomplete));
  await ui.refreshStatus();
  assert.match(ui.state.notices['install-incomplete'].text, /The update to 0\.6\.1 did not finish/); assert.match(ui.state.notices['install-incomplete'].text, /Finish this update/);
  assert.match(ui.state.notices['install-incomplete'].text, /sudo vesselstackctl restore .* --yes/);
  // Recovery leads with the Backups tab; the terminal command is the fallback, after it.
  assert.ok(ui.state.notices['install-incomplete'].text.indexOf('Backup & recovery') < ui.state.notices['install-incomplete'].text.indexOf('sudo vesselstackctl restore'));
  assert.match(ui.state.notices['install-incomplete'].text, /If Restore is not offered/);
  assert.match(node('#notice').innerHTML, /data-tab-link="backups">Open Backup &amp; recovery<\/button>/);
  assert.equal(ui.state.notices['restart-needed'], undefined, 'no restart note beside the unfinished-install note');
  assert.doesNotMatch(node('#notice').innerHTML, /<img/); assert.match(node('#notice').innerHTML, /&lt;img/);
  fetchImpl = () => Promise.resolve(ok({ ...incomplete, install_incomplete: { version: null, from: null, started: '2026-01-02T03:04:05Z', backup: '' } }));
  await ui.refreshStatus();
  assert.match(ui.state.notices['install-incomplete'].text, /^An installation did not finish/); assert.doesNotMatch(ui.state.notices['install-incomplete'].text, /restore/);
  ui.state.status = { install_incomplete: incomplete.install_incomplete };
  ui.state.installedVersion = '0.6.1'; ui.state.releaseChecked = true;
  ui.renderReleases({ channel: 'stable', installed_version: '0.6.1', running_version: '0.6.0', releases: [{ id: 5, tag: 'v0.6.1', version: '0.6.1', name: 'Fixes', resume: true, html_url: 'https://github.com/jclima/VesselStack/releases/tag/v0.6.1' }] });
  assert.match(node('#release-result').innerHTML, /Finish this update/); assert.match(node('#release-result').innerHTML, /did not finish\./); assert.doesNotMatch(node('#release-result').innerHTML, /Back up &amp; install/);
  ui.renderReleases({ channel: 'stable', installed_version: '0.6.1', running_version: '0.6.0', releases: [{ id: 5, tag: 'v0.6.1', version: '0.6.1', name: 'Fixes', html_url: 'https://github.com/jclima/VesselStack/releases/tag/v0.6.1' }] });
  assert.doesNotMatch(node('#release-result').innerHTML, /Finish this update/, 'an equal version without resume is not offered');
  fetchImpl = () => Promise.resolve(ok({ ...incomplete, install_incomplete: null, restart_needed: false }));
  await ui.refreshStatus();
  assert.equal(ui.state.notices['install-incomplete'], undefined, 'the notice goes away when the marker does');
  ui.state.status = null; ui.state.installedVersion = '0.6.0';

  fetchImpl = (path) => { posts.push({ path }); return Promise.resolve(ok({ channel: 'stable', installed_version: '1.0.0', running_version: '1.0.0', releases: [{ id: 2, tag: 'v2', version: '2.0.0', name: 'Stable', html_url: 'https://github.com/example/repo/releases/tag/v2' }] })); };
  ui.state.token = 'async-token'; node('#include-lab').checked = true;
  let resolveLab;
  fetchImpl = (path) => path.includes('channel=lab') ? new Promise((resolve) => { resolveLab = resolve; }) : Promise.resolve(ok({ channel: 'stable', installed_version: '1.0.0', running_version: '1.0.0', releases: [{ id: 2, tag: 'v2', version: '2.0.0', name: 'Stable', html_url: 'https://github.com/example/repo/releases/tag/v2' }] }));
  const labRequest = ui.checkReleases();
  node('#include-lab').checked = false;
  const stableRequest = ui.checkReleases();
  await stableRequest;
  resolveLab(ok({ channel: 'lab', releases: [{ id: 1, tag: 'lab', version: '9.0.0-lab', name: 'Lab', html_url: 'https://github.com/example/repo/releases/tag/lab' }] }));
  await labRequest;
  assert.equal(ui.state.releases[0].id, 2, 'out-of-order catalog response cannot replace the newest channel');
  fetchImpl = () => Promise.reject(new Error('offline'));
  await ui.checkReleases();
  assert.match(node('#release-result').innerHTML, /Couldn't check for updates<\/strong>\. Can&#039;t reach the boat computer/); assert.equal(ui.state.releaseChecked, false);

  // ---- operations, reconciliation and connection states -------------------------
  {
    const portPosts = [];
    fetchImpl = async (path, options = {}) => {
      if (options.method === 'POST') portPosts.push([path, JSON.parse(options.body || '{}')]);
      if (path === '/api/ports/check') return ok({ conflicts: [{ service: 'ais-catcher', label: 'AIS-catcher', key: 'AIS_WEB_PORT', port: 8100, kind: 'busy', suggested: 8101 }] });
      if (path === '/api/ports/resolve') return ok({ conflicts: [], configuration: { fields: [{ key: 'AIS_WEB_PORT', kind: 'port', read_only: false }], values: { AIS_WEB_PORT: '8101' } } });
      return ok({ operation: { id: 90, state: 'running', label: 'update' } });
    };
    dialogAnswer = 'ok';
    ui.state.token = 'async-token'; ui.state.busy = false; ui.state.pendingOperation = null;
    const portPrompt = await askedFor(() => ui.startOperation({ action: 'update' }));
    assert.equal(portPosts.length, 1, 'cancel leaves ports and services unchanged');
    dialogAnswer = 'ok';
    await ui.startOperation({ action: 'update' });
    assert.match(portPrompt[0].title, /port is already in use/i);
    assert.match(portPrompt[0].ok, /8101/);
    assert.equal(portPosts[0][0], '/api/ports/check');
    assert.deepEqual(portPosts[2], ['/api/ports/resolve', { app: '', key: 'AIS_WEB_PORT', port: 8100, suggested: 8101 }]);
    assert.equal(ui.state.config.values.AIS_WEB_PORT, '8101');
    assert.equal(portPosts.length, 3, 'a changed port requires an explicit retry');
    const reviewPosts = [];
    fetchImpl = async (path, options = {}) => {
      if (options.method === 'POST') reviewPosts.push([path, JSON.parse(options.body || '{}')]);
      return path === '/api/ports/check'
        ? ok({ conflicts: [{ service: 'ais-catcher', label: 'AIS-catcher', port: 8100, kind: 'duplicate', suggested: null, recovery: { action: 'settings', section: 'AIS receiver' } } ] })
        : ok({ operation: { id: 91, state: 'running' } });
    };
    dialogAnswer = 'ok';
    const duplicatePrompt = await askedFor(() => ui.portPreflight({ app: 'ais-catcher' }));
    assert.equal(duplicatePrompt.length, 1, 'duplicate installations show guidance without a replacement action');
    assert.match(duplicatePrompt[0].items, /another AIS receiver/i);
    dialogAnswer = 'settings';
    reviewPosts.length = 0;
    const section = { tagName: 'DETAILS', dataset: { section: 'AIS receiver' }, open: false, scrollIntoView() {}, querySelector: () => ({ focus() { section.focused = true; } }) };
    const realAll = context.document.querySelectorAll;
    context.document.querySelectorAll = (selector) => selector === '[data-section]' ? [section] : realAll(selector);
    await ui.portPreflight({ app: 'ais-catcher' });
    assert.equal(node('#confirm-settings-action').textContent, 'Review settings');
    assert.deepEqual(reviewPosts, [['/api/ports/check', { app: 'ais-catcher' }]], 'reviewing AIS settings does not apply a port change');
    assert.equal(section.open, true, 'reviewing AIS settings opens the AIS receiver section');
    assert.equal(section.focused, true, 'reviewing AIS settings focuses Enable AIS-catcher');
    context.document.querySelectorAll = realAll;

    // Recovery targets use the exact field, including a field inside Advanced,
    // rather than whichever control happens to be first in the section.
    const advanced = { tagName: 'DETAILS', open: false };
    const nodeSection = { tagName: 'DETAILS', dataset: { section: 'Services & ports' }, open: false, scrollIntoView() {}, querySelector: () => ({ focus() { nodeSection.firstFocused = true; } }) };
    advanced.parentElement = nodeSection;
    const nodeRed = { disabled: false, parentElement: advanced, focus() { nodeRed.focused = true; } };
    const realGetElementById = context.document.getElementById;
    context.document.getElementById = (id) => id === 'setting-NODERED_ENABLE' ? nodeRed : null;
    context.document.querySelectorAll = (selector) => selector === '[data-section]' ? [nodeSection] : realAll(selector);
    fetchImpl = async (path) => path === '/api/ports/check'
      ? ok({ conflicts: [{ service: 'nodered', label: 'Node-RED', port: 1880, kind: 'duplicate', suggested: null,
        recovery: { action: 'settings', section: 'Services & ports', field: 'NODERED_ENABLE', guidance: 'Choose one Node-RED instance.' } }] })
      : ok({});
    dialogAnswer = 'settings';
    dialogTitles.length = 0;
    await ui.portPreflight({ app: 'nodered' });
    const nodeRedPrompt = dialogTitles.slice();
    assert.equal(nodeRedPrompt.length, 1);
    assert.equal(nodeSection.open, true, 'reviewing Node-RED settings opens its section');
    assert.equal(advanced.open, true, 'reviewing Node-RED settings opens nested Advanced controls');
    assert.equal(nodeRed.focused, true, 'reviewing Node-RED settings focuses the exact field');
    ui.renderOperation({ id: 92, label: 'update', state: 'failed', finished_at: Date.now() / 1000,
      summary: { reason: 'Node-RED could not restart', recovery: { action: 'settings', section: 'Services & ports', field: 'NODERED_ENABLE', guidance: 'Choose one Node-RED instance.' } } });
    assert.match(node('#banner').innerHTML, /data-configure-field="NODERED_ENABLE"/);
    const bannerTarget = { dataset: { configureSection: 'Services & ports', configureField: 'NODERED_ENABLE' }, closest() { return this; } };
    nodeRed.focused = false;
    documentListeners.click({ target: bannerTarget });
    assert.equal(nodeRed.focused, true, 'failed update action focuses the exact field');
    context.document.getElementById = realGetElementById;
    context.document.querySelectorAll = realAll;

    // Apps recovery opens Apps, while inspect recovery remains guidance only.
    const appsPosts = [];
    fetchImpl = async (path, options = {}) => {
      if (options.method === 'POST') appsPosts.push([path, JSON.parse(options.body || '{}')]);
      return path === '/api/ports/check'
      ? ok({ conflicts: [{ service: 'thing', label: 'Thing', port: 1234, kind: 'unknown', suggested: null,
        recovery: { action: 'apps', guidance: 'Review the installed apps.' } }] }) : ok({});
    };
    dialogAnswer = 'settings';
    const appsPrompt = await askedFor(() => ui.portPreflight({ app: 'thing' }));
    assert.equal(appsPrompt.length, 1);
    assert.equal(node('#confirm-settings-action').textContent, 'Review Apps');
    assert.deepEqual(appsPosts, [['/api/ports/check', { app: 'thing' }]], 'Apps recovery does not apply anything');
    appsPosts.length = 0;
    fetchImpl = async (path, options = {}) => {
      if (options.method === 'POST') appsPosts.push([path, JSON.parse(options.body || '{}')]);
      return path === '/api/ports/check'
      ? ok({ conflicts: [{ service: 'thing', label: 'Thing', port: 1234, kind: 'unknown', suggested: null,
        recovery: { action: 'inspect', guidance: 'Inspect which listener owns this port.' } }] }) : ok({});
    };
    dialogAnswer = 'ok';
    const inspectPrompt = await askedFor(() => ui.portPreflight({ app: 'thing' }));
    assert.match(inspectPrompt[0].items, /Inspect which listener/);
    assert.equal(node('#confirm-settings-action').textContent, '', 'inspect recovery has no navigation action');
    assert.deepEqual(appsPosts, [['/api/ports/check', { app: 'thing' }]], 'inspect recovery does not apply anything');

    // A failed update uses the same settings target and does not offer Apply.
    ui.state.watching.add('boot:92:update');
    ui.renderOperation({ id: 92, label: 'update', state: 'failed', finished_at: Date.now() / 1000,
      summary: { reason: 'Node-RED could not restart', recovery: { action: 'settings', section: 'Services & ports', field: 'NODERED_ENABLE', guidance: 'Choose one Node-RED instance.' } } });
    assert.match(node('#banner').innerHTML, /data-configure-field="NODERED_ENABLE"/);
    assert.doesNotMatch(node('#banner').innerHTML, /Apply/);
    context.document.getElementById = realGetElementById;
    dialogAnswer = 'ok';
  }
  ui.state.token = 'async-token'; ui.state.busy = false; ui.state.operationRunning = false; ui.state.pendingOperation = null;
  fetchImpl = (path, options = {}) => options.method === 'POST' && path !== '/api/ports/check'
    ? Promise.reject(new Error('network drop'))
    : path === '/api/ports/check'
      ? Promise.resolve(ok({ conflicts: [] }))
    : Promise.resolve(ok({ components: [], operation: { state: 'idle' } }));
  await ui.startOperation({ action: 'update-release', release_id: 2, channel: 'stable' });
  await Promise.resolve(); await Promise.resolve();
  assert.equal(ui.state.busy, true, 'lost POST response keeps controls busy while status reconciles');
  ui.renderOperation({ state: 'idle' });
  assert.match(ui.state.notices.opstatus.text, /status is unavailable/i, 'uncertain admission shows recovery guidance');
  ui.state.pendingOperation = { baselineId: 7, operationId: null };
  ui.renderOperation({ id: 7, label: 'backup', state: 'succeeded', output: [] });
  assert.equal(ui.state.busy, true, 'old terminal operation cannot satisfy a lost new request');
  ui.renderOperation({ id: 8, label: 'backup', state: 'succeeded', output: [] });
  assert.equal(ui.state.busy, false, 'new terminal operation releases the pending request');
  ui.state.token = 'async-token'; ui.state.busy = false; ui.state.pendingOperation = null;
  fetchImpl = (path, options = {}) => options.method === 'POST'
    ? Promise.resolve({ ok: false, status: 400, json: async () => ({ error: 'invalid release' }) })
    : Promise.resolve(ok({ components: [], operation: { state: 'idle' } }));
  await ui.startOperation({ action: 'update-release', release_id: 2, channel: 'stable' });
  await Promise.resolve(); await Promise.resolve();
  assert.equal(ui.state.busy, false, 'known HTTP 400 allows retry after clearing the rejected request');
  fetchImpl = (path, options = {}) => options.method === 'POST'
    ? Promise.resolve({ ok: false, status: 409, json: async () => ({ error: 'another operation is running' }) })
    : Promise.resolve(ok({ components: [], operation: { id: 55, label: 'backup', state: 'running' } }));
  await ui.startOperation({ action: 'backup' });
  await tick();
  assert.equal(ui.state.busy, true, 'HTTP 409 reconciles an already-running operation');

  fetchImpl = () => Promise.resolve({ ok: false, status: 404, statusText: 'Not Found', json: async () => ({ error: 'missing status' }) });
  ui.state.token = 'async-token'; ui.state.pendingOperation = null; ui.state.busy = false; ui.state.reconnectTimer = null; ui.state.reconnectAttempts = 0;
  await ui.refreshStatus();
  assert.equal(ui.state.busy, true, 'status 404 keeps controls locked');
  assert.equal(ui.state.reconnectTimer, 0, 'status 404 schedules bounded retry without recursive hot loop');
  assert.equal(node('#connection-label').textContent, 'Disconnected', 'a dead backend is Disconnected, not Locked');
  assert.equal(node('#retry').hidden, false, 'Retry now is offered');
  assert.equal(ui.state.connection, 'disconnected');
  for (let i = 0; i < 6; i += 1) await ui.refreshStatus();
  assert.equal(ui.state.reconnectTimer, 0, 'polling keeps being rescheduled after more than five failures');
  assert.match(ui.state.notices.offline.text, /Still trying every 15 seconds; press Retry now/);
  assert.doesNotMatch(appSource, /reconnectAttempts <= 5/, 'no hard stop after five attempts');
  assert.match(appSource, /window\.addEventListener\("online", reconnectNow\)/, 'regaining the network reconnects at once');
  assert.match(appSource, /visibilitychange", \(\) => \{\s*if \(!document\.hidden\) \{[^}]*reconnectNow\(\)/, 'waking the page reconnects even while busy');
  assert.match(ui.state.notices.offline.text, /Can't reach the boat computer/); assert.doesNotMatch(JSON.stringify(ui.state.notices), /Unlock button|Use Unlock/);
  ui.state.bootId = null;
  fetchImpl = () => Promise.resolve(ok({ components: [{ id: 'grafana', label: 'Grafana', status: 'running' }], operation: { state: 'idle' }, installed_version: '0.6.0', running_version: '0.6.0', boot_id: 'b1', boat_name: 'Example Vessel', backup: { path: '/media/backup', mount: 'mounted', state: 'ok', last_backup_at: Math.floor(Date.now() / 1000) }, restart_needed: false }));
  await ui.refreshStatus();
  assert.equal(node('#connection-label').textContent, 'Connected'); assert.equal(node('#retry').hidden, true); assert.equal(ui.state.notices.offline, undefined);
  assert.equal(node('#boat-name').textContent, 'Example Vessel'); assert.doesNotMatch(html, /version-chip/);
  // A restarted panel with unsaved edits is information, not an error.
  ui.state.bootId = 'b1'; formControls.length = 0; control('BOAT_NAME', 'Edited'); ui.state.config = { fields: [{ key: 'BOAT_NAME', kind: 'text', read_only: false }], values: { BOAT_NAME: 'Original' } };
  fetchImpl = () => Promise.resolve(ok({ components: [], operation: { state: 'idle' }, boot_id: 'b2' }));
  await ui.refreshStatus();
  assert.equal(ui.state.notices.restarted.kind, 'info'); assert.match(node('#notice').innerHTML, /class="banner info"/); assert.doesNotMatch(node('#notice').innerHTML, /banner fail/);
  // An idle poll that finds the token rotated tells the user plainly.
  fetchImpl = () => Promise.resolve({ ok: false, status: 401, statusText: 'Unauthorized', json: async () => ({ error: 'nope' }) });
  await ui.refreshStatus();
  assert.equal(node('#login-error').textContent, 'Your session ended. Unlock again. Your unsaved edits are kept.');
  assert.equal(ui.state.token, '');
  // Numeric settings render as text inputs so a non-numeric saved value is shown as stored and is not an edit.
  const lengthMarkup = ui.fieldMarkup({ key: 'BOAT_LOA_M', label: 'Length overall (m)', kind: 'number', description: 'x', read_only: false }, '12m');
  assert.match(lengthMarkup, /type="text"/); assert.match(lengthMarkup, /inputmode="decimal"/); assert.match(lengthMarkup, /value="12m"/); assert.doesNotMatch(lengthMarkup, /type="number"/);
  assert.match(ui.fieldMarkup({ key: 'CONTROL_PANEL_PORT', label: 'Port', kind: 'port', description: 'x', read_only: false }, '8780'), /type="text" [^>]*value="8780"/);
  formControls.length = 0; control('BOAT_LOA_M', '12m'); ui.state.config = { fields: [{ key: 'BOAT_LOA_M', kind: 'number', read_only: false }], values: { BOAT_LOA_M: '12m' } };
  assert.deepEqual(ui.dirtyKeys(), [], 'an untouched non-numeric saved length is not counted as edited');
  formControls.length = 0; control('BOAT_LOA_M', '13');
  assert.deepEqual(ui.dirtyKeys(), ['BOAT_LOA_M'], 'changing the value is an edit');
  formControls.length = 0; ui.state.config = null;

  // Inline per-field errors come back from the server and are placed next to the field.
  const invalidField = { classList: { add() { this.added = true; }, contains: () => false, remove() {} }, querySelector: () => errorNode };
  const errorNode = { textContent: '' };
  node('#setting-BOAT_TIMEZONE').closest = () => invalidField; node('#setting-BOAT_TIMEZONE').closest = () => invalidField;
  ui.showFieldErrors({ BOAT_TIMEZONE: 'Timezone not recognised. Use a name like Europe/Lisbon' });
  assert.equal(invalidField.classList.added, true); assert.equal(errorNode.textContent, 'Timezone not recognised. Use a name like Europe/Lisbon');

  // Dimension errors use the selected display units and distinguish registry range failures from syntax failures.
  const dimensionError = (key) => {
    const error = { textContent: '' };
    const field = { classList: { add() {}, contains: () => false, remove() {} }, querySelector: () => error };
    const controlNode = node('#setting-' + key);
    controlNode.setAttribute = () => {};
    controlNode.scrollIntoView = () => {};
    controlNode.focus = () => {};
    controlNode.closest = () => field;
    return { field, error };
  };
  const metricRange = dimensionError('BOAT_BEAM_M');
  node('#setting-BOAT_UNITS').value = 'metric';
  ui.showFieldErrors({ BOAT_BEAM_M: 'Invalid range for BOAT_BEAM_M' });
  assert.match(metricRange.error.textContent, /From 0\.01 m to 100 m/);
  const metricSyntax = dimensionError('BOAT_LOA_M');
  ui.showFieldErrors({ BOAT_LOA_M: 'Invalid number for BOAT_LOA_M' });
  assert.match(metricSyntax.error.textContent, /plain decimal number such as 3\.2/);
  const usRange = dimensionError('BOAT_LOA_M');
  node('#setting-BOAT_UNITS').value = 'us_customary';
  ui.showFieldErrors({ BOAT_LOA_M: 'Invalid range for BOAT_LOA_M' });
  assert.match(usRange.error.textContent, /From 0\.033 ft to 1640\.419 ft/);
  const usSyntax = dimensionError('BOAT_BEAM_M');
  ui.showFieldErrors({ BOAT_BEAM_M: 'Invalid number for BOAT_BEAM_M' });
  assert.match(usSyntax.error.textContent, /plain decimal number such as 10\.5/);

  ui.state.token = 'async-token'; ui.state.config = null; formControls.length = 0;
  ui.lock(true);
  assert.equal(ui.state.token, '', 'lock clears token before late async work can restore state');
  assert.equal(context.sessionStorage.values.vesselstack_control_token, undefined, 'lock clears the session token');
  assert.equal(node('#app').hidden, true, 'lock hides the app and secrets');
  assert.equal(node('#connection-label').textContent, 'Locked');

  {
  // ---- Displays tab: pure helpers and DOM builders -------------------------------------
  const deq = (actual, expected) => assert.deepEqual(JSON.parse(JSON.stringify(actual)), JSON.parse(JSON.stringify(expected))); // the app runs in another realm
  const fixture = JSON.parse(fs.readFileSync('tests/fixtures/displays/panel_show.json', 'utf8'));
  const themesJson = JSON.parse(fs.readFileSync('displays/themes.json', 'utf8'));
  const ready = (extra = {}) => ({ displays_enabled: true, secrets_readable: true, mqtt_password_stored: true, wifi_stored: true, data_bind_non_loopback: true, data_bind_hint: 'HINT-TEXT', docker_available: true, esphome_image_present: true, toolchain_cache_present: true, free_disk_bytes: 5e10, min_free_bytes_first_build: 3221225472, min_free_bytes_warm_build: 1073741824, firmware: { status: 'current', built_at_utc: 'T1', esphome_version: 'x', reasons: [], credentials_checked: true, has_previous: false }, last_flash: { at: 'T2', method: 'serial', ok: true, built_at_utc: 'T1', ota_target: null, credentials_changed: false }, ...extra });
  const chip = (extra) => ui.firmwareChip(ready(extra));
  deq([chip().state, chip().label], ['on-screen', 'Firmware sent']);
  assert.equal(chip({ last_flash: null }).label, 'Not on the screen yet');
  assert.equal(chip({ last_flash: { ok: false, built_at_utc: 'T1' } }).state, 'flash-failed');
  assert.equal(chip({ last_flash: { ok: true, built_at_utc: 'OLD' } }).label, 'Changes not on screen', 'a flash of an older build is not on screen');
  assert.equal(chip({ last_flash: { ok: true, built_at_utc: 'OLD', matches_settings: true } }).label, 'Firmware sent');
  assert.equal(chip({ firmware: { status: 'outdated', built_at_utc: 'NEW' }, last_flash: { ok: true, built_at_utc: 'OLD', matches_settings: true } }).label, 'Firmware sent');
  assert.equal(chip({ last_flash: { ok: true, built_at_utc: 'T1', matches_settings: false } }).label, 'Changes not on screen');
  assert.equal(chip({ firmware: { status: 'outdated', built_at_utc: 'T1' } }).label, 'Changes not on screen');
  assert.equal(chip({ firmware: { status: 'none', built_at_utc: null }, last_flash: null }).label, 'Not on the screen yet');
  assert.equal(chip({ firmware: { status: 'unknown' } }).label, 'Unknown');
  assert.equal(ui.firmwareChip(null).state, 'unknown');

  const todo = (items) => items.filter((item) => item.state === 'todo').map((item) => item.key);
  deq(todo(ui.readinessItems('helm', ready())), []);
  assert.match(ui.readinessItems('helm', ready()).find((item) => item.key === 'network').label, /configured to listen/);
  const loop = ui.readinessItems('helm', ready({ data_bind_non_loopback: false, data_bind_hint: '' })).find((item) => item.key === 'network');
  assert.equal(loop.state, 'todo'); assert.match(loop.hint, /set only MQTT_BIND_ADDRESS.*IPv4.*trusted boat network.*installer/);
  assert.doesNotMatch(loop.hint, /firewall|shared only/);
  const custom = ui.readinessItems('helm', ready({ data_bind_non_loopback: false, settings_path: '/tmp/custom.env', data_bind_hint: 'Set MQTT_BIND_ADDRESS in vesselstack.env, then rerun installer.' })).find((item) => item.key === 'network');
  assert.match(custom.hint, /\/tmp\/custom\.env/); assert.doesNotMatch(custom.hint, /vesselstack\.env/);
  const fallbackHint = ui.readinessItems('helm', ready({ data_bind_non_loopback: false, settings_path: '/tmp/custom.env', data_bind_hint: 'Use lan all and firewall.' })).find((item) => item.key === 'network');
  assert.match(fallbackHint.hint, /\/tmp\/custom\.env.*run the installer again/); assert.doesNotMatch(fallbackHint.hint, /lan all|firewall/);
  assert.doesNotMatch(loop.hint + loop.command, /lan all|--yes|0\.0\.0\.0|VESSELSTACK_DATA_BIND_ADDRESS/);
  assert.equal(loop.command, '');
  assert.equal(chip({ last_flash: { ok: false } }).label, 'Sending failed');
  const noWifi = ui.readinessItems('helm', ready({ wifi_stored: false })).find((item) => item.key === 'wifi');
  assert.equal(noWifi.command, 'sudo vesselstackctl display wifi');
  assert.equal(ui.readinessItems('helm', ready({ mqtt_password_stored: false })).find((item) => item.key === 'mqtt').command, 'sudo vesselstackctl display rotate helm');
  deq(todo(ui.readinessItems('helm', ready({ displays_enabled: false }))), ['enabled']);
  assert.ok(ui.readinessItems('helm', ready({ secrets_readable: false })).filter((item) => ['mqtt', 'wifi'].includes(item.key)).every((item) => item.state === 'unknown'));
  assert.ok(todo(ui.readinessItems('helm', ready({ docker_available: false }))).includes('docker'));
  assert.ok(todo(ui.readinessItems('helm', ready({ free_disk_bytes: 1e8 }))).includes('disk'));
  assert.ok(!todo(ui.readinessItems('helm', ready({ free_disk_bytes: 2e9, toolchain_cache_present: true }))).includes('disk'), 'a warm build needs less space');
  assert.ok(todo(ui.readinessItems('helm', ready({ free_disk_bytes: 2e9, toolchain_cache_present: false }))).includes('disk'));

  // Preview model: the boxes come straight from `show --json`; colours come from the theme.
  deq(fixture.preview.map((item) => item.layout), ['grid-2x2', 'status-grid', 'tank-bars', 'gauge-arc', 'electrical']);
  const live = ui.liveRowsByPath({ rows: [{ path: fixture.instruments.sog.path, live_state: 'live', value: 6.44, convert: fixture.instruments.sog.convert }, { path: fixture.instruments.depth.path, live_state: 'live', value: 9, convert: 'other-conversion' }, { path: 'x.y', live_state: 'no_live_data' }] });
  const grid = ui.previewModel(fixture, 0, themesJson, { mode: 'day', severity: 'plain' }, live);
  assert.equal(grid.round, true); deq(grid.cells.map((cell) => cell.box), fixture.preview[0].cells);
  deq(grid.header, fixture.preview[0].header); assert.equal(grid.footer.pages, 5);
  assert.equal(grid.cells[0].label, 'SOG'); assert.equal(grid.cells[0].value, '6.4', 'live value uses the item precision');
  assert.equal(grid.cells[1].value, '…', 'a value converted differently is not shown as this item');
  assert.equal(grid.cells[2].value, '…', 'no live data gives a placeholder');
  assert.equal(ui.previewModel(fixture, 0, themesJson, {}, null).cells[0].value, '…');
  const status = ui.previewModel(fixture, 1, themesJson, {});
  assert.equal(status.cells.length, 9); assert.equal(status.cells[0].cellKind, 'status'); assert.equal(status.cells[0].valueSize, 30, 'three-column status grid uses the small font');
  assert.equal(ui.previewModel(fixture, 2, themesJson, {}).cells[0].cellKind, 'bar');
  const gauge = ui.previewModel(fixture, 3, themesJson, {}); assert.equal(gauge.arc.sweep, 270); assert.equal(gauge.cells[0].cellKind, 'gauge');
  const elec = ui.previewModel(fixture, 4, themesJson, {}); assert.equal(elec.cells.length, 0); assert.equal(elec.rows.length, 5); assert.equal(elec.rows[0].role, 'voltage'); deq(elec.textBox, fixture.preview[4].text_box);
  assert.equal(ui.previewModel(fixture, 9, themesJson, {}), null, 'an unknown page has no preview');
  assert.equal(ui.previewModel(fixture, 0, null, {}), null, 'no theme data, no preview');
  const classic = themesJson.themes.classic;
  const day = ui.themeVars(classic, 'day', 'plain'); const night = ui.themeVars(classic, 'night', 'plain');
  assert.equal(day['--pv-page'], classic.day.page_bg); assert.equal(night['--pv-page'], classic.night.page_bg); assert.notEqual(ui.themeVars(themesJson.themes.daylight, 'day', 'plain')['--pv-page'], ui.themeVars(themesJson.themes.daylight, 'night', 'plain')['--pv-page'], 'night repaints a light theme');
  assert.equal(ui.themeVars(classic, 'day', 'alarm')['--pv-tile'], classic.sev.day.alarm[0]);
  assert.equal(ui.themeVars(classic, 'day', 'stale')['--pv-tile'], classic.sev.day.unknown[0], 'stale uses the unknown colours');
  assert.equal(ui.themeVars(classic, 'day', 'warn')['--pv-gauge'], classic.gauge.day.warn);
  assert.equal(ui.themeVars(themesJson.themes['high-contrast'], 'day', 'plain')['--pv-border'] !== 'transparent', true, 'a themed tile border shows');
  assert.equal(ui.themeVars(classic, 'day', 'plain')['--pv-border'], 'transparent');
  const ocean = ui.previewModel(fixture, 0, themesJson, { theme: 'ocean' });
  assert.equal(ocean.vars['--pv-tile'], themesJson.themes.ocean.day.tile);
  const svg = ui.previewSvg(grid);
  assert.equal(svg.attrs.viewBox, '0 0 480 480'); assert.match(svg.attrs['aria-label'], /Approximate preview/);
  assert.equal(svg.find((el) => el.tagName === 'text').length > 0, true);
  assert.equal(svg.find((el) => el.tagName === 'clipPath').length, 1, 'a round screen is clipped to a circle');
  assert.equal(svg.find((el) => el.attrs && 'style' in el.attrs).length, 0, 'no inline style attributes');
  [3, 4, 2, 1].forEach((index) => assert.ok(ui.previewSvg(ui.previewModel(fixture, index, themesJson, { mode: 'night', severity: 'alarm' }, live)).find((el) => el.tagName === 'path' || el.tagName === 'rect').length > 0));

  // Badges, value text, search and grouping.
  const names = (id) => ({ helm: 'Helm' }[id] || id);
  deq(ui.rowBadges({ live_state: 'live', group: 'Navigation', used_on: ['helm'] }, names).map((b) => b.text), ['Live', 'Used on Helm']);
  deq(ui.rowBadges({ live_state: 'no_live_data', group: 'Navigation', used_on: [] }).map((b) => b.key), ['nolive']);
  deq(ui.rowBadges({ live_state: 'unknown', group: 'Navigation', used_on: [] }), [], 'live data was not asked for: no live badge');
  deq(ui.rowBadges({ live_state: 'live', group: 'Uncatalogued', row_id: 'unc:a.b', used_on: [] }).map((b) => b.key), ['live', 'uncatalogued']);
  assert.equal(ui.rowValueText({ live_state: 'live', value: 6.4, unit: 'kn' }), '6.4 kn'); assert.equal(ui.rowValueText({ live_state: 'no_live_data', value: 6.4, unit: 'kn' }), '');
  const rows = [{ label: 'SOG', group: 'Navigation', path: 'navigation.speedOverGround' }, { label: 'House', group: 'Electrical', path: 'electrical.batteries.house.voltage' }, { label: 'Depth', group: 'Navigation', path: 'environment.depth' }];
  assert.equal(ui.filterCatalogRows(rows, 'sog').length, 1); assert.equal(ui.filterCatalogRows(rows, 'ELECTRICAL').length, 1); assert.equal(ui.filterCatalogRows(rows, 'depth')[0].label, 'Depth'); assert.equal(ui.filterCatalogRows(rows, '  ').length, 3);
  deq(ui.groupCatalogRows(rows, ['Electrical', 'Navigation', 'Empty']).map((g) => [g.name, g.rows.length]), [['Electrical', 1], ['Navigation', 2]]);

  // Text from the boat configuration is only ever text: a hostile label creates no elements.
  const hostile = JSON.parse(JSON.stringify(fixture)); hostile.instruments.sog.label = '<img src=x onerror=alert(1)>'; hostile.display.name = '"><script>x</script>';
  hostile.readiness = ready({ data_bind_non_loopback: false, data_bind_hint: '<b>hint</b>' }); hostile.display.pages[0].title = '<i>t</i>';
  const hostileCard = ui.displayCard(hostile);
  const cardText = allText(hostileCard);
  assert.ok(cardText.includes('<img src=x onerror=alert(1)>') && cardText.includes('<b>hint</b>') && cardText.includes('"><script>x</script>'), 'hostile text is shown literally');
  assert.equal(hostileCard.find((el) => ['img', 'script', 'b'].includes(el.tagName) || (el.tagName === 'i' && el.textContent === 't')).length, 0, 'and never becomes markup');
  assert.equal(hostileCard.find((el) => el.attrs && ('style' in el.attrs || 'onerror' in el.attrs)).length, 0);
  assert.ok(hostileCard.find((el) => el.tagName === 'button' && el.attrs['data-theme-id']).every((el) => 'disabled' in el.attrs), 'theme swatches are read-only until Edit is pressed');
  const current = hostileCard.find((el) => el.attrs && el.attrs['data-theme-id'] === 'classic')[0];
  assert.match(current.attrs['aria-label'], /Classic theme, current/); assert.equal(current.attrs['aria-pressed'], 'true');
  deq(hostileCard.find((el) => el.tagName === 'button' && el.attrs['data-theme-id']).length, 4);

  // Loading: fixed endpoints, rendering from the responses, session and lock handling.
  ['#displays-root', '#displays-status', '#catalog-root', '#catalog-note', '#displays-updated'].forEach((id) => nodes.set(id, new FakeEl('div')));
  const calls = [];
  const shown = { ...fixture, readiness: ready({ firmware: { status: 'outdated', built_at_utc: 'T1' } }), revision: 'r' };
  const catalogPayload = { schema: 1, live: { requested: true, ok: true }, groups: ['Navigation', 'Uncatalogued'], rows: [{ label: 'SOG', group: 'Navigation', path: 'navigation.speedOverGround', live_state: 'live', value: 6.4, unit: 'kn', used_on: ['helm'], convert: 'm/s->kn', row_id: 'sog' }, { label: 'Odd', group: 'Uncatalogued', row_id: 'unc:odd', path: 'odd.path', live_state: 'live', used_on: [] }] };
  const routes = { '/api/displays': { schema: 1, displays: [shown, { id: 'aux', name: 'Aux', board: 'b', error: 'could not be read' }] }, '/api/displays/themes': themesJson, '/api/displays/catalog?live=1': catalogPayload };
  fetchImpl = async (path, options) => { calls.push([path, options.headers['X-VesselStack-Token']]); return ok(routes[path]); };
  ui.state.token = 'tok'; ui.resetDisplays();
  await ui.loadDisplays(true);
  deq(calls, [['/api/displays', 'tok'], ['/api/displays/themes', 'tok'], ['/api/displays/catalog?live=1', 'tok']]);
  assert.equal(ui.state.displays.loaded, true); assert.equal(ui.state.displays.list.length, 2);
  const rootText = allText(node('#displays-root'));
  assert.match(rootText, /Helm/); assert.match(rootText, /Changes not on screen/); assert.match(rootText, /could not be read/); assert.match(rootText, /Approximate preview/);
  assert.match(rootText, /Edit theme and pages/); assert.match(rootText, /Apply to screen/);
  const browserText = allText(node('#catalog-root'));
  assert.match(browserText, /SOG/); assert.match(browserText, /6\.4 kn/); assert.match(browserText, /Used on Helm/); assert.match(browserText, /Uncatalogued/);
  assert.equal(calls.length, 3); await ui.loadDisplays(false); assert.equal(calls.length, 3, 'a fresh tab is not reloaded');
  ui.state.displays.query = 'zzz'; ui.renderDataBrowser(); assert.match(allText(node('#catalog-root')), /Nothing matches/);
  // Preview toggles and page choice go through the delegated handler.
  const clickOn = (attrs) => ui.onDisplaysClick({ target: { closest: () => ({ dataset: attrs, id: attrs.id || '' }) } });
  clickOn({ previewMode: 'night' }); assert.equal(ui.state.displays.mode, 'night');
  clickOn({ previewSeverity: 'alarm' }); assert.equal(ui.state.displays.severity, 'alarm');
  clickOn({ previewPage: '2', display: 'helm' }); assert.equal(ui.state.displays.page.helm, 2);
  // ---- Displays tab: editing, adding data, saving and applying ------------------------------------------------
  {
    const REV = 'a'.repeat(64);
    const entry = () => JSON.parse(JSON.stringify({ ...fixture, readiness: ready(), revision: REV }));
    const row = (extra) => ({ kind: 'instrument', row_id: 'stw', label: 'STW', path: 'navigation.speedThroughWater', group: 'Navigation', convert: 'm/s->kn', unit: 'kn', precision: 1, layouts: ['single', 'grid-2x2', 'status-grid'], roles: [], proposed_id: 'stw', id_stem: 'stw', configured_as: null, used_on: [], template: false,
      definition: { path: 'navigation.speedThroughWater', label: 'STW', convert: 'm/s->kn', unit: 'kn', precision: 1, stale_after_s: 10 }, ...extra });
    const note = (extra) => ({ kind: 'notification', row_id: 'smoke', label: 'Smoke', path: 'notifications.smoke', group: 'Safety', layouts: ['status-grid', 'electrical'], roles: [], proposed_id: 'smoke', id_stem: 'smoke', configured_as: null, used_on: [], template: false,
      definition: { path: 'notifications.smoke', label: 'Smoke', alarm: false }, ...extra });

    // Draft and dirty tracking.
    const e1 = entry(); const draft = ui.newDraft(e1);
    assert.equal(ui.draftDirty(e1, draft), false); assert.equal(ui.draftDirty(e1, null), false);
    deq(draft.pages.map((p) => p.layout), ['grid-2x2', 'status-grid', 'tank-bars', 'gauge-arc', 'electrical']);
    draft.theme = 'ocean'; assert.equal(ui.draftDirty(e1, draft), true); draft.theme = 'classic'; assert.equal(ui.draftDirty(e1, draft), false, 'putting it back is clean again');
    draft.pages[0].title = 'Nav2'; assert.equal(ui.draftDirty(e1, draft), true); draft.pages[0].title = 'Nav'; assert.equal(ui.draftDirty(e1, draft), false);
    draft.pages[0].items.reverse(); assert.equal(ui.draftDirty(e1, draft), true); draft.pages[0].items.reverse();
    draft.pages[0].items.push('x'); ui.removeItem(draft, 0, 4); assert.equal(ui.draftDirty(e1, draft), false);
    assert.equal(e1.display.pages[0].items.length, 4, 'editing the draft never touches the loaded display');

    // The preview follows the draft: theme, and pages whose geometry is known.
    const themed = ui.draftShow(e1, { ...draft, theme: 'ocean' });
    assert.equal(ui.previewModel(themed, 0, themesJson, { theme: 'ocean' }).vars['--pv-tile'], themesJson.themes.ocean.day.tile);
    assert.equal(ui.geometryFor(e1, { layout: 'grid-2x2', items: ['a'] }, 0).layout, 'grid-2x2', 'a grid keeps its cell boxes whatever the number of values');
    assert.equal(ui.geometryFor(e1, { layout: 'status-grid', items: ['a', 'b'] }, 7), null, 'a layout with a new number of values has no geometry until it is saved');
    const draftGeometry = { layout: 'status-grid', screen: { width: 480, height: 480, shape: 'round' }, content: { x: 0, y: 0, width: 480, height: 480 }, cells: [] };
    const withDraftGeometry = { ...e1, preview_layouts: { 'status-grid': { 2: draftGeometry } } };
    assert.equal(ui.geometryFor(withDraftGeometry, { layout: 'status-grid', items: ['a', 'b'] }, 7), draftGeometry, 'authoritative geometry previews an unsaved layout and item count');
    // Overflow is a preview projection only: authoritative geometry uses the first capacity values,
    // while validation and the save payload continue to see every original draft item.
    const overflowGeometry = { ...draftGeometry, cells: [{ x: 0, y: 0, width: 480, height: 480 }] };
    const overflow = { ...e1, layouts: { ...e1.layouts, 'status-grid': { ...e1.layouts['status-grid'], capacity: 1 } },
      preview_layouts: { 'status-grid': { 1: overflowGeometry } } };
    const overflowDraft = ui.newDraft(overflow); overflowDraft.pages[0] = { title: 'Overflow', layout: 'status-grid', items: ['a', 'b', 'c'] };
    assert.equal(ui.geometryFor(overflow, overflowDraft.pages[0], 0), overflowGeometry, 'overflow uses bounded authoritative geometry');
    const overflowShow = ui.draftShow(overflow, overflowDraft);
    assert.equal(overflowShow.display.pages[0].items.length, 1, 'preview projects only the first value');
    assert.equal(overflowDraft.pages[0].items.length, 3, 'the draft keeps all values');
    assert.equal(ui.savePayload(overflow, overflowDraft).pages[0].items.length, 3, 'save payload keeps all values');
    assert.ok(ui.draftProblems(overflow, overflowDraft).some((problem) => /holds 1, but it has 3/.test(problem.text)), 'overflow still blocks saving');
    ui.state.displays.editing = 'helm'; ui.state.displays.page.helm = 0; ui.state.displays.drafts.helm = overflowDraft;
    const overflowCard = ui.displayCard(overflow);
    assert.match(allText(overflowCard), /Preview shows the first 1 of 3 values/);
    assert.doesNotMatch(allText(overflowCard), /appears after you save/);
    ui.state.displays.editing = null; delete ui.state.displays.drafts.helm;
    deq(ui.layoutChoices(e1), ['single', 'grid-2x2', 'status-grid', 'tank-bars', 'gauge-arc', 'electrical']);
    deq(ui.layoutChoices({ ...e1, board: { layouts: ['single', 'grid-2x2'] } }), ['single', 'grid-2x2'], 'only layouts of the board');

    // Titles.
    assert.match(ui.titleProblem(''), /name/); assert.match(ui.titleProblem('x'.repeat(17)), /16/); assert.match(ui.titleProblem('a\u0007b'), /ordinary/); assert.equal(ui.titleProblem('Nav 2'), '');

    // Add-to-page compatibility rules, with a reason for every refusal.
    const d1 = ui.newDraft(e1); d1.selected = 0;
    assert.match(ui.addCheck(e1, d1, row()).reason, /full \(4 values\)/, 'capacity');
    ui.removeItem(d1, 0, 3); assert.equal(ui.addCheck(e1, d1, row()).ok, true);
    assert.match(ui.addCheck(e1, d1, row({ configured_as: 'sog' })).reason, /Already on this page/);
    d1.selected = 2; assert.match(ui.addCheck(e1, d1, note()).reason, /Cannot be shown on a Tank bars page/);
    assert.match(ui.addCheck(e1, d1, row()).reason, /minimum and maximum/, 'a value with no range cannot go on a bar');
    ui.removeItem(d1, 2, 2); assert.equal(ui.addCheck(e1, d1, row({ layouts: ['tank-bars'], min: 0, max: 100 })).ok, true);
    d1.selected = 4; assert.match(ui.addCheck(e1, d1, row({ layouts: ['electrical'], roles: ['voltage'] })).reason, /full/); assert.match(ui.addCheck(e1, d1, row()).reason, /Cannot be shown on a Electrical page/);
    ui.removeItem(d1, 4, 4); ui.removeItem(d1, 4, 3);
    assert.match(ui.addCheck(e1, d1, row({ layouts: ['electrical'], roles: ['voltage'] })).reason, /next slot is “shore”/, 'electrical slots keep their roles');
    assert.equal(ui.addCheck(e1, d1, note()).ok, true, 'a notification fits the shore slot');
    assert.equal(ui.addCheck(e1, d1, row({ layouts: ['electrical'], roles: ['shore'] })).ok, true);
    assert.match(ui.addCheck({ ...e1, layouts: {} }, d1, row()).reason, /cannot show/);
    assert.match(ui.addCheck(e1, { pages: [], selected: 0 }, row()).reason, /Choose a page/);

    // Adding: ids, definitions, opt-in alarms and ranges.
    const d2 = ui.newDraft(e1); d2.selected = 1; ui.removeItem(d2, 1, 8);
    const plain = ui.addRowToDraft(e1, d2, row({ layouts: ['status-grid'], suggested_thresholds: { warn_above: 10 } }));
    assert.equal(plain.ok, true); assert.equal(plain.id, 'stw'); assert.equal(d2.pages[1].items.length, 9, 'the status page had room for one more');
    deq(Object.keys(d2.newInstruments), ['stw']); assert.equal(d2.newInstruments.stw.thresholds, undefined, 'suggested limits are OFF unless opted in');
    ui.removeItem(d2, 1, d2.pages[1].items.length - 1);
    assert.equal(Object.keys(d2.newInstruments).length, 0, 'removing the only use of a new item forgets its definition');
    const withAlarm = ui.addRowToDraft(e1, d2, row({ layouts: ['status-grid'], suggested_thresholds: { warn_above: 10 } }), { alarm: true });
    deq(d2.newInstruments[withAlarm.id].thresholds, { warn_above: 10 });
    const dn = ui.newDraft(e1); dn.selected = 1; ui.removeItem(dn, 1, 8);
    ui.addRowToDraft(e1, dn, note()); assert.equal(dn.newNotifications.smoke.alarm, false, 'a new notification does not count in the alarm banner by default');
    const dn0 = ui.newDraft(e1); dn0.selected = 1; ui.removeItem(dn0, 1, 8);
    const noAlarmKey = note(); delete noAlarmKey.definition.alarm; ui.addRowToDraft(e1, dn0, noAlarmKey);
    assert.strictEqual(dn0.newNotifications.smoke.alarm, false, 'alarm is explicitly false when the definition has no alarm key and the opt-in is off');
    const dn3 = ui.newDraft(e1); dn3.selected = 0; ui.removeItem(dn3, 0, 3);
    const hot = ui.addRowToDraft(e1, dn3, row({ layouts: ['single', 'grid-2x2'], suggested_thresholds: { warn_above: 10 } }));
    assert.equal(dn3.newInstruments[hot.id].thresholds, undefined, 'no thresholds are added when the opt-in is off');
    const dn2 = ui.newDraft(e1); dn2.selected = 1; ui.removeItem(dn2, 1, 8);
    ui.addRowToDraft(e1, dn2, note(), { alarm: true }); assert.equal(dn2.newNotifications.smoke.alarm, true, 'the opt-in maps to alarm:true');
    // An id that is already taken gets a suffix; an item added twice is one item.
    const d3 = ui.newDraft(e1); d3.selected = 0; ui.removeItem(d3, 0, 3); ui.removeItem(d3, 0, 2);
    const clash = ui.addRowToDraft(e1, d3, row({ proposed_id: 'sog', layouts: ['grid-2x2'] }));
    assert.equal(clash.id, 'sog_2', 'never reuses an existing id');
    d3.selected = 3; const again = ui.addRowToDraft(e1, d3, row({ proposed_id: 'sog', layouts: ['gauge-arc'], min: 0, max: 30 }));
    assert.equal(again.ok, false, 'gauge page is full'); d3.selected = 1; ui.removeItem(d3, 1, 8);
    assert.equal(ui.addRowToDraft(e1, d3, row({ proposed_id: 'sog', layouts: ['grid-2x2', 'status-grid'] })).id, 'sog_2', 'the same row on a second page reuses the item');
    assert.equal(Object.keys(d3.newInstruments).length, 1);
    // Ranges for bars and arcs.
    const d4 = ui.newDraft(e1); d4.selected = 2; ui.removeItem(d4, 2, 2);
    const tank = row({ row_id: 'oil', label: 'Oil', layouts: ['tank-bars'], min: 0, max: 100, definition: { path: 'tanks.oil', label: 'Oil', min: 0, max: 100 }, proposed_id: 'oil' });
    const ranged = ui.addRowToDraft(e1, d4, tank);
    assert.equal(d4.newInstruments[ranged.id].max, 100);
    assert.equal(d4.newInstruments[ranged.id].min, 0);
    ui.removeItem(d4, 2, 2);
    const rangeControls = ui.rowAddControls(e1, d4, tank);
    assert.match(allText(rangeControls), /Range 0 to 100/);
    assert.equal(rangeControls.find((el) => el.tagName === 'input' && el.attrs.type === 'number').length, 0);
    // Suggested sources use the concrete definition supplied by the catalog.
    const tpl = row({ row_id: 'eng', label: 'Engine Port temp', template: true, instance: 'port', path: 'propulsion.port.temperature', id_stem: 'engine_temp_port', proposed_id: 'engine_temp_port', layouts: ['grid-2x2'], definition: { path: 'propulsion.port.temperature', label: 'Engine Port temp', convert: 'K->C', unit: '°C', precision: 0, stale_after_s: 30 } });
    const d5 = ui.newDraft(e1); d5.selected = 0; ui.removeItem(d5, 0, 3);
    assert.match(ui.addRowToDraft(e1, d5, tpl, {}).error, /Choose the suggested Signal K source/);
    assert.match(ui.addRowToDraft(e1, d5, tpl, { instance: 'starboard' }).error, /Choose the suggested Signal K source/);
    const port = ui.addRowToDraft(e1, d5, tpl, { instance: 'port' });
    assert.equal(port.id, 'engine_temp_port'); assert.equal(d5.newInstruments.engine_temp_port.path, 'propulsion.port.temperature'); assert.equal(d5.newInstruments.engine_temp_port.label, 'Engine Port temp');

    // Page operations.
    const d6 = ui.newDraft(e1);
    while (d6.pages.length < 8) assert.equal(ui.addPage(e1, d6), true);
    assert.equal(ui.addPage(e1, d6), false, 'at most 8 pages'); assert.equal(d6.pages[7].layout, 'grid-2x2'); assert.equal(d6.selected, 7);
    assert.ok(ui.draftProblems(e1, d6).some((p) => /Page 6: add at least 1 value/.test(p.text)), 'an empty page blocks saving');
    const d7 = ui.newDraft({ ...e1, display: { ...e1.display, pages: [e1.display.pages[0]] } });
    assert.equal(ui.removePage(d7, 0), false, 'a display keeps at least one page');
    const d8 = ui.newDraft(e1); assert.equal(ui.moveWithin(d8.pages[0].items, 0, -1), false); assert.equal(ui.moveWithin(d8.pages[0].items, 0, 1), true); assert.equal(d8.pages[0].items[0], 'depth');
    const d9 = ui.newDraft(e1); d9.pages[0].layout = 'single'; d9.pages[1].title = 'x'.repeat(20);
    const issues = ui.draftProblems(e1, d9).map((p) => p.text).join('|');
    assert.match(issues, /holds 1, but it has 4/); assert.match(issues, /at most 16/);
    d9.pages[2].layout = 'grid-2x2'; d9.pages[0].layout = 'grid-2x2'; d9.pages[1].title = 'S'; d9.pages[2].items = ['sog'];
    d9.pages[3].layout = 'tank-bars'; d9.pages[3].items = ['sog'];
    assert.match(ui.draftProblems(e1, d9).map((p) => p.text).join('|'), /“SOG” needs a minimum and maximum/);

    // The save request: exact shape, nothing unrequested.
    const d10 = ui.newDraft(e1);
    deq(ui.savePayload(e1, d10), { id: 'helm', revision: REV, pages: e1.display.pages.map((p) => ({ title: p.title, layout: p.layout, items: p.items })) });
    d10.theme = 'daylight'; d10.pages[0].title = ' Wind '; d10.selected = 0; ui.removeItem(d10, 0, 3);
    ui.addRowToDraft(e1, d10, row({ layouts: ['grid-2x2'] }), { alarm: true });
    const payload = ui.savePayload(e1, d10);
    deq(Object.keys(payload).sort(), ['id', 'new_instruments', 'pages', 'revision', 'theme']);
    assert.equal(payload.theme, 'daylight'); assert.equal(payload.pages[0].title, 'Wind'); deq(payload.new_instruments.stw, { path: 'navigation.speedThroughWater', label: 'STW', convert: 'm/s->kn', unit: 'kn', precision: 1, stale_after_s: 10 });
    assert.equal(payload.new_notifications, undefined);

    // Upload targets, client side.
    ['192.0.2.50', 'vs-helm.local', 'boat-helm', '2001:db8::1', 'helm.boat.example.'].forEach((value) => assert.equal(ui.otaTargetProblem(value), '', value));
    ['', '-x', '--force', 'a b', ' 192.0.2.50', 'http://192.0.2.50', '192.0.2.50:80', 'a/b', '..', 'x..y', 'a_b', '999.1.1.1', 'bootsel', 'COM3', '12345', 'a'.repeat(300), 'host\n'].forEach((value) => assert.notEqual(ui.otaTargetProblem(value), '', JSON.stringify(value)));
    const ports = [{ path: '/dev/serial/by-id/usb-X-if00', device: '/dev/ttyACM0' }];
    assert.equal(ui.serialProblem('/dev/serial/by-id/usb-X-if00', ports), ''); assert.notEqual(ui.serialProblem('/dev/ttyUSB1', ports), ''); assert.notEqual(ui.serialProblem('', ports), ''); assert.notEqual(ui.serialProblem('x', []), '');
    deq(ui.uploadRequest(e1, 'ota', '192.0.2.50', ports), { body: { id: 'helm', method: 'ota', target: '192.0.2.50' } });
    assert.ok(ui.uploadRequest(e1, 'ota', '-x', ports).error); assert.ok(ui.uploadRequest(e1, 'telnet', 'x', ports).error);
    assert.equal(ui.defaultOtaTarget(e1), 'vs-helm.local'); assert.equal(ui.defaultOtaTarget({ ...e1, readiness: ready({ last_flash: { ok: true, method: 'ota', ota_target: '192.0.2.77' } }) }), '192.0.2.77');
    assert.equal(ui.defaultMethod(e1), 'serial', 'the first flash is by USB'); assert.equal(ui.defaultMethod({ ...e1, readiness: ready({ last_flash: { ok: true, method: 'ota' } }) }), 'ota'); assert.equal(ui.defaultMethod({ ...e1, readiness: ready({ last_flash: null }) }), 'serial');
    // Apply is blocked with a reason and the command to fix it.
    assert.equal(ui.applyBlock(e1), null);
    assert.equal(ui.applyBlock({ ...e1, readiness: ready({ wifi_stored: false }) }).command, 'sudo vesselstackctl display wifi');
    assert.equal(ui.applyBlock({ ...e1, readiness: ready({ mqtt_password_stored: false }) }).command, 'sudo vesselstackctl display rotate helm');
    assert.match(ui.applyBlock({ ...e1, readiness: ready({ docker_available: false }) }).reason, /Docker/);
    assert.equal(ui.applyBlock({ ...e1, readiness: ready({ free_disk_bytes: 1e8 }) }), null, 'disk space is checked only when compilation is needed');
    assert.equal(ui.applyBlock({ ...e1, readiness: ready({ esphome_image_present: false }) }), null, 'a missing builder image is downloaded by the build, not a blocker');

    // Progress stepper from STAGE lines.
    const stepStates = (lines, op, kind) => ui.parseStages(lines, op, kind).steps.map((s) => `${s.key}:${s.status}`).join(' ');
    assert.equal(stepStates([], 'running'), 'render:active compile:todo upload:todo done:todo');
    assert.equal(stepStates(['STAGE: render', 'x', 'STAGE: compile', 'log'], 'running'), 'render:done compile:active upload:todo done:todo');
    assert.equal(stepStates(['STAGE: render', 'STAGE: compile', 'STAGE: upload'], 'failed'), 'render:done compile:done upload:failed done:todo');
    assert.equal(stepStates(['STAGE: render', 'STAGE: compile', 'STAGE: upload', 'STAGE: done'], 'succeeded'), 'render:done compile:done upload:done done:done');
    assert.equal(stepStates(['STAGE: render'], 'succeeded'), 'render:done compile:done upload:done done:done');
    const skipped = ui.parseStages(['STAGE: render', 'STAGE: compile', 'note: the stored firmware already matches the current settings and credentials; skipping the compile', 'STAGE: upload'], 'running');
    assert.equal(skipped.skippedCompile, true); assert.equal(skipped.steps[1].label, 'Firmware was already up to date');
    assert.equal(stepStates(['STAGE: upload'], 'running', 'rollback'), 'upload:active done:todo');
    assert.equal(stepStates(['STAGE:  upload  junk'], 'running'), 'render:active compile:todo upload:todo done:todo', 'only exact STAGE lines count');

    // ---- the DOM: edit mode, save bar, data list controls ----
    const posts2 = [];
    const base = { ...entry(), id: 'helm' };
    const st = ui.state.displays;
    st.mode = 'day'; st.severity = 'plain'; st.list = [base]; st.themes = themesJson; st.loaded = true; st.editing = null; st.drafts = {}; st.page = {}; st.saveErrors = {}; st.conflict = {}; st.rowOpts = {}; st.rowErrors = {}; st.query = '';
    st.catalog = { schema: 1, live: { requested: true, ok: true }, groups: ['Navigation'], rows: [row({ layouts: ['grid-2x2', 'status-grid', 'single'] }), note(), row({ row_id: 'tpl', label: 'Engine temp', template: true, instance: 'port', path: 'propulsion.port.temperature', id_stem: 'engine_temp_port', proposed_id: 'engine_temp_port', definition: { path: 'propulsion.port.temperature', label: 'Engine Port temp', convert: 'K->C' }, layouts: ['grid-2x2'], suggested_thresholds: { warn_above: 90 } })] };
    ui.state.operationRunning = false; ui.state.operation = null;
    const readOnly = allText(ui.displayCard(base));
    assert.match(readOnly, /Edit theme and pages/); assert.doesNotMatch(readOnly, /Discard/);
    ui.renderDisplays(); ui.renderDataBrowser();
    assert.doesNotMatch(allText(node('#catalog-root')), /Add to page/, 'no Add buttons until a display is being edited');
    ui.runDisplayAction({ act: 'edit', display: 'helm' });
    assert.equal(st.editing, 'helm'); assert.equal(ui.displaysDirty(), false);
    let cardEl = node('#displays-root').children[0];
    const buttons = (root, predicate) => root.find((el) => el.tagName === 'button' && predicate(el.attrs));
    const bar = () => node('#displays-root').children[0].find((el) => el.attrs && el.attrs['data-savebar'] === 'helm')[0];
    let save = buttons(bar(), (a) => a['data-act'] === 'save')[0]; let apply = buttons(bar(), (a) => a['data-act'] === 'apply')[0]; let cancel = buttons(bar(), (a) => a['data-act'] === 'cancel')[0];
    assert.equal(allText(cancel), 'Done', 'Done exits an unchanged draft');
    assert.ok('disabled' in save.attrs && !('disabled' in cancel.attrs), 'Save is off while nothing changed'); assert.ok(!('disabled' in apply.attrs), 'Apply to screen is available');
    assert.ok(buttons(node('#displays-root').children[0], (a) => a['data-theme-id']).every((b) => !('disabled' in b.attrs)), 'swatches are selectable in edit mode');
    assert.ok(buttons(node('#displays-root').children[0], (a) => /^Move .* up$/.test(a['aria-label'] || '')).length > 0, 'reorder buttons carry accessible names');
    assert.ok(buttons(node('#displays-root').children[0], (a) => /^Remove SOG from page 1$/.test(a['aria-label'] || '')).length === 1);
    // Choosing a theme and typing a name makes the draft dirty and the preview follows.
    ui.runDisplayAction({ act: 'theme', display: 'helm', themeId: 'ocean' });
    assert.equal(st.drafts.helm.theme, 'ocean'); assert.equal(ui.displaysDirty(), true);
    assert.equal(allText(buttons(bar(), (a) => a['data-act'] === 'cancel')[0]), 'Cancel');
    dialogAnswer = 'cancel';
    ui.runDisplayAction({ act: 'cancel', display: 'helm' });
    await tick();
    assert.equal(st.drafts.helm.theme, 'ocean', 'keeping the draft preserves edits');
    dialogAnswer = 'ok';
    assert.match(allText(node('#displays-root')), /Ocean theme/);
    const frame = node('#displays-root').children[0].find((el) => el.attrs && el.attrs.class && el.attrs.class.startsWith('preview-frame'))[0];
    assert.equal(frame.styleVars['--pv-tile'], themesJson.themes.ocean.day.tile, 'the preview shows the draft theme');
    save = buttons(bar(), (a) => a['data-act'] === 'save')[0]; assert.ok(!('disabled' in save.attrs), 'Save is on once something changed');
    ui.onDisplaysInput({ target: { dataset: { pageTitle: '0', display: 'helm' }, value: 'Wind', type: 'text' } });
    assert.equal(st.drafts.helm.pages[0].title, 'Wind');
    // Data rows: disabled with a reason when the page is full, enabled once there is room.
    ui.runDisplayAction({ act: 'toggle-picker', display: 'helm' });
    const picker = () => node('#displays-root').find((el) => el.attrs.id === 'display-picker-results')[0];
    assert.equal(node('#display-data').hidden, true);
    assert.match(allText(node('#displays-root')), /Find a value to add/);
    const addButtons = () => picker().find((el) => el.tagName === 'button' && el.attrs['data-act'] === 'add-row');
    assert.equal(addButtons().length, 3);
    assert.ok(addButtons().every((b) => 'disabled' in b.attrs), 'page 1 is full'); assert.match(allText(picker()), /This page is full/);
    assert.equal(node('#displays-root').find((el) => el.tagName === 'input' && el.attrs['data-editor-search'] === 'true').length, 1, 'editing includes a focused value picker');
    ui.runDisplayAction({ act: 'item-remove', display: 'helm', page: '0', item: '3' });
    assert.ok(!('disabled' in addButtons()[0].attrs), 'room for the first row');
    assert.match(picker().find((el) => el.tagName === 'button' && el.attrs['data-row-id'] === 'smoke')[0].attrs['aria-label'], /^Add Smoke to page 1$/);
    assert.ok('disabled' in addButtons().find((b) => b.attrs['data-row-id'] === 'smoke').attrs && /Cannot be shown on a 2 × 2 grid page/.test(allText(picker())), 'a notification cannot go on a grid');
    assert.equal(picker().find((el) => el.tagName === 'select' && el.attrs['data-row-opt'] === 'instance').length, 1, 'a template row offers a source dropdown');
    assert.match(allText(picker()), /port \(suggested\)/);
    assert.equal(picker().find((el) => el.tagName === 'input' && el.attrs['data-row-opt'] === 'alarm').length, 2, 'the alarm opt-in is offered for a row with suggested limits and for a notification');
    assert.match(allText(picker()), /Count in alarm banner \(uses the suggested limits\)/);
    // Searching updates the picker results in place.
    nodes.set('#display-picker-results', picker());
    ui.onDisplaysInput({ target: { dataset: { editorSearch: 'true' }, value: 'Engine temp' } });
    assert.equal(addButtons().length, 1);
    ui.onDisplaysInput({ target: { dataset: { editorSearch: 'true' }, value: '' } });
    assert.equal(addButtons().length, 3);
    // Add a template row without selecting the source, then with a catalog choice.
    ui.runDisplayAction({ act: 'add-row', rowId: 'tpl' });
    assert.match(st.rowErrors.tpl, /Choose the suggested Signal K source/); assert.match(allText(picker()), /Choose the suggested Signal K source/);
    ui.onDisplaysInput({ target: { dataset: { rowOpt: 'instance', rowId: 'tpl' }, value: 'port', type: 'select-one' } });
    ui.onDisplaysInput({ target: { dataset: { rowOpt: 'alarm', rowId: 'tpl' }, checked: true, type: 'checkbox' } });
    ui.runDisplayAction({ act: 'add-row', rowId: 'tpl' });
    deq(st.drafts.helm.pages[0].items, ['sog', 'depth', 'house_v', 'engine_temp_port']);
    deq(st.drafts.helm.newInstruments.engine_temp_port.thresholds, { warn_above: 90 });
    assert.equal(st.drafts.helm.newInstruments.engine_temp_port.label, 'Engine Port temp');
    assert.equal(st.rowOpts.tpl, undefined, 'the options are used up');
    // Save: success path posts exactly the payload, leaves edit mode and reloads.
    ui.state.token = 'tok-save';
    const sent = [];
    fetchImpl = async (path, options = {}) => {
      if (options.method === 'POST') { sent.push([path, JSON.parse(options.body), options.headers['X-VesselStack-Token']]); return ok({ ok: true, changed: true }); }
      return ok(routes[path]);
    };
    routes['/api/displays'] = { schema: 1, displays: [base] };
    await ui.saveDraft(base);
    assert.equal(sent.length, 1); assert.equal(sent[0][0], '/api/displays/save'); assert.equal(sent[0][2], 'tok-save');
    deq(Object.keys(sent[0][1]).sort(), ['id', 'new_instruments', 'pages', 'revision', 'theme']); assert.equal(sent[0][1].pages[0].title, 'Wind'); assert.equal(sent[0][1].theme, 'ocean');
    assert.equal(st.editing, null, 'a saved draft leaves edit mode'); assert.equal(st.saving, false);
    // Save: a changed revision (409 code 3) keeps the edits and offers a reload; validation errors are listed.
    ui.runDisplayAction({ act: 'edit', display: 'helm' }); ui.runDisplayAction({ act: 'theme', display: 'helm', themeId: 'daylight' });
    fetchImpl = async (path, options = {}) => options.method === 'POST' ? ({ ok: false, status: 409, statusText: 'Conflict', json: async () => ({ error: 'changed', errors: ['changed'], code: 3 }) }) : ok(routes[path]);
    await ui.saveDraft(base);
    assert.equal(st.conflict.helm, true); assert.equal(st.editing, 'helm', 'the edits are kept'); assert.match(allText(node('#displays-root')), /changed somewhere else/); assert.match(allText(node('#displays-root')), /Reload the latest settings and drop my edits/);
    fetchImpl = async (path, options = {}) => options.method === 'POST' ? ({ ok: false, status: 400, statusText: 'Bad', json: async () => ({ error: 'one', errors: ['pages[0].title: too long', 'second problem'], code: 2 }) }) : ok(routes[path]);
    await ui.saveDraft(base);
    assert.equal(st.conflict.helm, false); assert.match(allText(node('#displays-root')), /pages\[0\]\.title: too long/); assert.match(allText(node('#displays-root')), /second problem/);
    fetchImpl = async (path, options = {}) => options.method === 'POST' ? ({ ok: false, status: 409, statusText: 'Conflict', json: async () => ({ error: 'Another operation is running' }) }) : ok(routes[path]);
    await ui.saveDraft(base);
    assert.equal(st.conflict.helm, false, 'a busy server is not a revision conflict'); assert.match(allText(node('#displays-root')), /Another operation is running/);
    ui.runDisplayAction({ act: 'reload', display: 'helm' }); assert.equal(st.editing, null); assert.equal(st.drafts.helm, undefined);
    // An invalid draft is never sent.
    ui.runDisplayAction({ act: 'edit', display: 'helm' }); st.drafts.helm.pages[0].title = '';
    sent.length = 0; fetchImpl = async (path, options = {}) => { sent.push(path); return ok({}); };
    await ui.saveDraft(base); assert.equal(sent.length, 0); assert.match(allText(node('#displays-root')), /Give the page a name/);
    ui.runDisplayAction({ act: 'cancel', display: 'helm' }); await tick(); assert.equal(st.editing, null);

    // ---- Apply: dialog result, deploy request, operation tracking ----
    nodes.set('#apply-body', new FakeEl('div'));
    const applyDialog = node('#apply-dialog');
    let dialogSeen = null;
    applyDialog.showModal = function showModal() {
      const dlg = ui.state.displays.applyDialog;
      dialogSeen = { method: dlg.method, text: allText(node('#apply-body')), title: node('#apply-title').textContent };
      dlg.host.value = dlgInput.host; dlg.port.value = dlgInput.port;
      node('#apply-ok').onclick();
      if (this.onclose) this.onclose();
    };
    applyDialog.close = function close(value) { this.returnValue = value; };
    let dlgInput = { host: '192.0.2.50', port: '/dev/serial/by-id/usb-X-if00' };
    const calls2 = [];
    const opState = { id: 41, label: 'display deploy helm', state: 'running', output: [], started_at: 1, finished_at: null };
    fetchImpl = async (path, options = {}) => {
      calls2.push([path, options.method || 'GET', options.body ? JSON.parse(options.body) : null]);
      if (path === '/api/displays/serial-ports') return ok({ schema: 1, ports });
      if (options.method === 'POST') return ok(opState);
      if (path === '/api/status') return ok({ components: [], operation: opState, installed_version: '0.6.0', running_version: '0.6.0', boot_id: 'b' });
      return ok(routes[path]);
    };
    ui.state.token = 'tok-apply'; ui.state.busy = false; ui.state.pendingOperation = null;
    // First flash: USB is the default, Wi-Fi shown as unverified, every note present.
    await ui.applyToScreen('helm');
    assert.equal(dialogSeen.method, 'serial'); assert.match(dialogSeen.text, /By USB cable/); assert.match(dialogSeen.text, /Over Wi-Fi/); assert.match(dialogSeen.text, /Wi-Fi updates are not yet verified on hardware/); assert.match(dialogSeen.text, /first time a new display is set up it must be sent by USB cable/);
    assert.match(dialogSeen.text, /3 to 6 minutes/); assert.match(dialogSeen.text, /backups, updates and settings changes are paused/);
    const post = calls2.find(([path, method]) => method === 'POST');
    assert.equal(post[0], '/api/displays/deploy'); deq(post[2], { id: 'helm', method: 'serial', target: '/dev/serial/by-id/usb-X-if00' });
    const submitDialog = applyDialog.showModal;
    ui.state.displays.list = [base];
    ui.startEditing('helm');
    const pendingDraft = ui.state.displays.drafts.helm;
    pendingDraft.pages[0].title = 'New title';
    calls2.length = 0;
    applyDialog.showModal = function showModal() {
      assert.equal(node('#apply-ok').textContent, 'Save and upload');
      node('#apply-cancel').onclick();
      if (this.onclose) this.onclose();
    };
    await ui.applyToScreen('helm');
    assert.equal(calls2.filter(([, method]) => method === 'POST').length, 0);
    assert.equal(ui.state.displays.drafts.helm, pendingDraft);
    ui.state.operationRunning = false; ui.state.pendingOperation = null; ui.state.busy = false;
    applyDialog.showModal = submitDialog;
    await ui.applyToScreen('helm');
    deq(calls2.filter(([, method]) => method === 'POST').map(([path]) => path), ['/api/displays/save', '/api/displays/deploy']);
    assert.equal(ui.state.displays.drafts.helm, undefined);
    // Over Wi-Fi after a Wi-Fi flash: host prefilled from the last target; a bad host is refused inside the dialog.
    base.readiness = ready({ toolchain_cache_present: false, last_flash: { ok: true, method: 'ota', ota_target: '192.0.2.77', built_at_utc: 'T1' } });
    await tick(); await tick(); await tick();
    dlgInput = { host: '-x', port: '' }; calls2.length = 0; ui.state.pendingOperation = null; ui.state.busy = false;
    applyDialog.showModal = function showModal() {
      const dlg = ui.state.displays.applyDialog;
      assert.equal(dlg.method, 'ota'); assert.equal(dlg.host.attrs.value, '192.0.2.77', 'prefilled from the last Wi-Fi target');
      assert.match(allText(node('#apply-body')), /10 to 15 minutes the first time/); assert.match(allText(node('#apply-body')), /needs about 3\.0 GB of free space; this computer has 47 GB/);
      dlg.host.value = '-x'; node('#apply-ok').onclick();
      assert.match(dlg.error.textContent, /IP address or host name/, 'a bad host is explained and the dialog stays open');
      assert.equal(this.returnValue, '', 'it did not close');
      dlg.host.value = '192.0.2.77'; node('#apply-ok').onclick();
      if (this.onclose) this.onclose();
    };
    await ui.applyToScreen('helm');
    const post2 = calls2.find(([path, method]) => method === 'POST');
    deq(post2[2], { id: 'helm', method: 'ota', target: '192.0.2.77' });
    // Blocked Apply: no dialog, a reason.
    base.readiness = ready({ wifi_stored: false }); calls2.length = 0; dialogSeen = null; ui.state.busy = false;
    await ui.applyToScreen('helm'); assert.equal(dialogSeen, null); assert.equal(calls2.length, 0);
    assert.match(node('#toast-text').textContent, /Wi-Fi name and password/);
    // Rollback uses its own endpoint.
    await tick(); await tick(); await tick();
    base.readiness = ready({ last_flash: { ok: true, method: 'ota', ota_target: '192.0.2.77', built_at_utc: 'T1' }, firmware: { status: 'current', built_at_utc: 'T1', has_previous: true, rollback_possible: true } }); calls2.length = 0; ui.state.pendingOperation = null; ui.state.busy = false;
    applyDialog.showModal = function showModal() { const dlg = ui.state.displays.applyDialog; assert.equal(dlg.kind, 'rollback'); assert.match(node('#apply-title').textContent, /previous firmware/); dlg.host.value = '192.0.2.77'; dlg.port.value = ''; node('#apply-ok').onclick(); if (this.onclose) this.onclose(); };
    await ui.runDisplayAction({ act: 'rollback', display: 'helm' }); await tick(); await tick();
    assert.equal(calls2.find(([path, method]) => method === 'POST')[0], '/api/displays/rollback');
    assert.match(allText(ui.displayCard(base)), /Put previous firmware back/);

    // OTA target confirmation: the image holds the Wi-Fi password, so a new address needs an explicit tick.
    assert.equal(ui.isNewOtaTarget(base, '192.0.2.77'), false); assert.equal(ui.isNewOtaTarget(base, ' 192.0.2.77 '), false); assert.equal(ui.isNewOtaTarget(base, '192.0.2.99'), true);
    assert.equal(ui.isNewOtaTarget({ readiness: ready() }, '192.0.2.77'), true, 'no recorded target: every address is new');
    deq(ui.uploadRequest(base, 'ota', '192.0.2.99', ports, true).body, { id: 'helm', method: 'ota', target: '192.0.2.99', confirm_new_target: true });
    deq(ui.uploadRequest(base, 'ota', '192.0.2.77', ports, false).body, { id: 'helm', method: 'ota', target: '192.0.2.77' });
    for (const kind of ['deploy', 'rollback']) {
      if (kind === 'rollback') base.readiness = ready({ last_flash: { ok: true, method: 'ota', ota_target: '192.0.2.77', built_at_utc: 'T1' }, firmware: { status: 'current', built_at_utc: 'T1', has_previous: true, rollback_possible: true } });
      else base.readiness = ready({ last_flash: { ok: true, method: 'ota', ota_target: '192.0.2.77', built_at_utc: 'T1' } });
      await tick(); await tick(); await tick();
      calls2.length = 0; ui.state.pendingOperation = null; ui.state.busy = false;
      let seen = null;
      applyDialog.showModal = function showModal() {
        const dlg = ui.state.displays.applyDialog;
        dlg.host.value = '192.0.2.99'; dlg.sync();
        seen = { hidden: dlg.confirmRow.hidden, disabled: node('#apply-ok').disabled, text: allText(node('#apply-body')) };
        node('#apply-ok').onclick();
        seen.closedEarly = this.returnValue === 'ok'; seen.error = dlg.error.textContent;
        dlg.confirmBox.checked = true; dlg.sync(); seen.enabled = node('#apply-ok').disabled === false;
        node('#apply-ok').onclick();
        if (this.onclose) this.onclose();
      };
      await (kind === 'rollback' ? ui.runDisplayAction({ act: 'rollback', display: 'helm' }) : ui.applyToScreen('helm')); await tick(); await tick();
      assert.equal(seen.hidden, false, kind); assert.equal(seen.disabled, true, kind + ': Start stays disabled until ticked');
      assert.match(seen.text, /Send firmware, which contains this boat's Wi-Fi password, to 192\.0\.2\.99/); assert.equal(seen.closedEarly, false); assert.match(seen.error, /Tick the box/); assert.equal(seen.enabled, true);
      const sent = calls2.find(([path, method]) => method === 'POST');
      deq(sent[2], { id: 'helm', method: 'ota', target: '192.0.2.99', confirm_new_target: true });
    }

    // The progress panel is built from the operation output: stepper, details, and the exact remedy on failure.
    const hostileOutput = ['STAGE: render', 'STAGE: compile', '<img src=x onerror=alert(1)>', 'STAGE: upload'];
    ui.state.operation = { id: 7, label: 'display deploy helm', state: 'running', output: hostileOutput, started_at: 1 };
    let panel = ui.deployPanel(base);
    assert.equal(panel.find((el) => el.tagName === 'li' && el.attrs.class === 'step active').length, 1); assert.match(allText(panel), /Sending it to the screen/); assert.match(allText(panel), /Backups, updates and settings changes are paused/);
    assert.ok(allText(panel).includes('<img src=x onerror=alert(1)>')); assert.equal(panel.find((el) => el.tagName === 'img').length, 0, 'tool output is text only');
    ui.state.operation = { id: 7, label: 'display deploy helm', state: 'failed', output: hostileOutput, started_at: 1, finished_at: Math.floor(Date.now() / 1000), summary: { reason: 'the upload failed (exit status 1).', fix: 'Check that the display is powered on.' } };
    panel = ui.deployPanel(base); const failedText = allText(panel);
    assert.match(failedText, /did not finish/); assert.match(failedText, /To fix: Check that the display is powered on\./); assert.equal(panel.find((el) => el.tagName === 'li' && el.attrs.class === 'step failed').length, 1);
    ui.state.operation = { id: 8, label: 'display deploy helm', state: 'succeeded', output: ['STAGE: done'], started_at: 1, finished_at: Math.floor(Date.now() / 1000) };
    assert.match(allText(ui.deployPanel(base)), /Firmware sent.*Check the pages and live readings/);
    ui.state.operation = { id: 9, label: 'display deploy aux', state: 'running', output: [], started_at: 1 };
    assert.equal(allText(ui.deployPanel(base)), '', 'another display\'s operation is not shown here');
    ui.state.operation = { id: 10, label: 'backup', state: 'running', output: [], started_at: 1 };
    assert.equal(allText(ui.deployPanel(base)), '');
    assert.equal(ui.describeOperation({ label: 'display deploy helm' }).running, 'Putting the settings on Helm\'s screen…');
    assert.match(ui.describeOperation({ label: 'display rollback helm' }).done, /Previous firmware sent. Check Helm for live readings/);
    // While an operation runs, saving is off and says why.
    ui.state.operationRunning = true; st.editing = null; ui.runDisplayAction({ act: 'edit', display: 'helm' }); ui.runDisplayAction({ act: 'theme', display: 'helm', themeId: 'daylight' });
    const busyBar = node('#displays-root').children[0].find((el) => el.attrs && el.attrs['data-savebar'] === 'helm')[0];
    assert.ok(buttons(busyBar, (a) => a['data-act'] === 'save').every((b) => 'disabled' in b.attrs)); assert.match(allText(busyBar), /Another operation is running/);
    ui.state.operationRunning = false; ui.runDisplayAction({ act: 'cancel', display: 'helm' }); await tick();

    // ---- History and restore ----
    ui.formatStamp && assert.equal(ui.formatStamp('20260101T120000Z'), '2026-01-01 12:00 UTC');
    const historyCalls = [];
    fetchImpl = async (path, options = {}) => { historyCalls.push([path, options.method || 'GET', options.body ? JSON.parse(options.body) : null]); if (path === '/api/displays/history') return ok({ schema: 1, backups: [{ stamp: '20260101T120000Z', size: 900, revision: 'r' }, { stamp: '20251231T080000Z', size: 880, revision: 'q' }] }); if (options.method === 'POST') return ok({ ok: true, revision: 'new' }); return ok(routes[path]); };
    ui.state.token = 'tok-hist'; routes['/api/displays'] = { schema: 1, displays: [{ ...base, readiness: ready({ firmware: { status: 'current', built_at_utc: 'T1', rollback_possible: true } }) }] };
    nodes.set('#history-root', new FakeEl('div'));
    await ui.loadHistory();
    const histText = allText(node('#history-root')); assert.match(histText, /2026-01-01 12:00 UTC/); assert.match(histText, /2025-12-31 08:00 UTC/);
    const restoreButtons = node('#history-root').find((el) => el.tagName === 'button' && el.attrs['data-act'] === 'restore'); assert.equal(restoreButtons.length, 2);
    assert.match(restoreButtons[0].attrs['aria-label'], /Restore the settings from 2026-01-01 12:00 UTC/);
    historyCalls.length = 0; dialogAnswer = 'cancel';
    await ui.restoreBackup('20260101T120000Z'); assert.equal(historyCalls.filter(([, m]) => m === 'POST').length, 0, 'cancel restores nothing');
    dialogAnswer = 'ok'; ui.state.displays.list = [{ ...base, revision: REV }];
    await ui.restoreBackup('20260101T120000Z');
    deq(historyCalls.find(([, m]) => m === 'POST'), ['/api/displays/restore', 'POST', { stamp: '20260101T120000Z', revision: REV }]);
    assert.match(dialogTitles[dialogTitles.length - 1].title, /Restore these settings/);
    assert.match(allText(node('#history-root')), /settings were restored/); assert.match(allText(node('#history-root')), /Put previous firmware back on Helm/, 'after a restore, rolling the firmware back is offered');
    dialogAnswer = 'ok';
    // Restore is off while there are unsaved edits.
    ui.state.displays.list = [base]; ui.runDisplayAction({ act: 'edit', display: 'helm' }); ui.runDisplayAction({ act: 'theme', display: 'helm', themeId: 'daylight' });
    ui.renderHistory(); assert.ok(node('#history-root').find((el) => el.tagName === 'button' && el.attrs['data-act'] === 'restore').every((b) => 'disabled' in b.attrs)); assert.match(allText(node('#history-root')), /Save or discard your edits first/);
    ui.runDisplayAction({ act: 'cancel', display: 'helm' }); await tick();

    // Nothing the editor builds uses inline styles or raw HTML.
    ui.runDisplayAction({ act: 'edit', display: 'helm' });
    assert.equal(node('#displays-root').find((el) => el.attrs && 'style' in el.attrs).length, 0);
    assert.doesNotMatch(appSource, /innerHTML\s*=\s*[^;]*(draft|row\.|entry\.)/, 'editor data never goes through innerHTML');
    ui.runDisplayAction({ act: 'cancel', display: 'helm' }); await tick();
    ui.state.operation = null;
  }

  routes['/api/displays'] = { schema: 1, displays: [shown, { id: 'aux', name: 'Aux', board: 'b', error: 'could not be read' }] };
  // A refresh started before a save must not replace the reloaded display with its old revision.
  let finishOldList;
  fetchImpl = async (path) => path === '/api/displays'
    ? new Promise((resolve) => { finishOldList = resolve; }) : ok(routes[path]);
  const oldRefresh = ui.loadDisplays(true);
  fetchImpl = async (path) => path === '/api/displays'
    ? ok({ displays: [{ ...shown, revision: 'new-revision' }] }) : ok(routes[path]);
  await ui.loadDisplays(true);
  finishOldList(ok({ displays: [{ ...shown, revision: 'old-revision' }] }));
  await oldRefresh;
  assert.equal(ui.state.displays.list[0].revision, 'new-revision');

  // A failing catalog does not hide the displays; a failing list shows one plain message.
  fetchImpl = async (path) => path === '/api/displays/catalog?live=1' ? ({ ok: false, status: 504, statusText: 'x', json: async () => ({ error: 'too long' }) }) : ok(routes[path]);
  await ui.loadDisplays(true); assert.equal(ui.state.displays.list.length, 2); assert.match(ui.state.displays.error, /data list could not be loaded: too long/);
  fetchImpl = async () => ({ ok: false, status: 502, statusText: 'Bad Gateway', json: async () => ({ error: 'The display tool is not available on this boat computer.' }) });
  await ui.loadDisplays(true); assert.match(ui.state.displays.error, /Couldn't load the displays: The display tool is not available/);
  assert.match(allText(node('#displays-status')), /not available/);
  // A response that arrives after Lock is dropped, and Lock forgets everything.
  const releases = []; fetchImpl = (path) => new Promise((resolve) => { releases.push(() => resolve(ok(routes[path]))); });
  ui.state.token = 'tok2'; ui.resetDisplays();
  const pending = ui.loadDisplays(true);
  ui.lock(true); releases.forEach((release) => release()); await pending; await tick();
  assert.equal(ui.state.displays.list.length, 0); assert.equal(ui.state.displays.loaded, false); assert.equal(allText(node('#displays-root')), '');
  fetchImpl = async () => { throw new Error('no network for the tab test'); };
  ui.state.token = 'tok3'; ui.selectTab('displays'); await tick();
  assert.equal(ui.state.displays.loading, false);
  ui.lock(true);
  }
  // ---- passphrase sign-in ---------------------------------------------------
  {
    const KEY = 'vesselstack_device_token';
    const calls = [];
    const failure = (status, payload) => ({ ok: false, status, statusText: '', json: async () => payload });
    let loginReply = ok({ device_token: 'device-token-1', device_id: 'abc', expires_at: 1900000000 });
    fetchImpl = async (path, options = {}) => {
      calls.push({ path, headers: options.headers || {}, body: options.body ? JSON.parse(options.body) : null });
      if (path === '/api/auth/login') return loginReply;
      if (path === '/api/config') return ok({ fields: [], values: {} });
      if (path === '/api/auth/devices') return ok({ devices: [{ id: 'abc', label: 'Safari on Mac', created: 1800000000, last_seen: 1800000000, expires: 1802592000, current: true }, { id: 'def', label: 'Phone', created: 1800000000, last_seen: 1800000000, expires: 1802592000, current: false }], max_devices: 20, passphrase_set: true, via: 'device' });
      return ok({});
    };
    const forget = () => { context.localStorage.values = {}; context.sessionStorage.values = {}; ui.state.token = ''; ui.state.device = ''; calls.length = 0; };
    forget();
    assert.equal(ui.deviceLabel('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15'), 'Safari on Mac');
    assert.equal(ui.deviceLabel('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'), 'Safari on iPhone');
    assert.equal(ui.deviceLabel('Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0'), 'Firefox on Linux');

    // Remember ticked: the device token goes to localStorage and rides in X-VesselStack-Device.
    node('#passphrase').value = 'correct horse battery'; node('#remember-device').checked = true; node('#device-label').value = 'Chart table';
    await ui.passphraseLogin(); await tick(); await tick();
    assert.deepEqual(calls[0].body, { passphrase: 'correct horse battery', remember: true, label: 'Chart table' });
    assert.equal(context.localStorage.values[KEY], 'device-token-1');
    assert.equal(context.sessionStorage.values[KEY], undefined);
    assert.equal(node('#passphrase').value, '', 'the passphrase field is cleared');
    const authed = calls.find((call) => call.path === '/api/config');
    assert.equal(authed.headers['X-VesselStack-Device'], 'device-token-1');
    assert.equal('X-VesselStack-Token' in authed.headers, false);
    assert.equal(ui.signedIn(), true);
    const settings = calls.filter((call) => call.path === '/api/auth/devices');
    assert.ok(settings.length >= 1, 'the Settings Sign-in list is loaded after unlocking');
    const listed = node('#signin-root').children.filter(Boolean).map((child) => child.textContent).join(' ');
    assert.match(listed, /Safari on Mac/); assert.match(listed, /this device/); assert.match(listed, /Phone/);

    // Lock signs the device out on the boat and forgets it locally.
    calls.length = 0;
    ui.lock(true);
    assert.equal(calls.find((call) => call.path === '/api/auth/logout').headers['X-VesselStack-Device'], 'device-token-1');
    assert.equal(context.localStorage.values[KEY], undefined); assert.equal(ui.state.device, ''); assert.equal(ui.signedIn(), false);

    // Not remembered: sessionStorage only.
    forget();
    node('#passphrase').value = 'correct horse battery'; node('#remember-device').checked = false; node('#device-label').value = '';
    loginReply = ok({ device_token: 'device-token-2', device_id: 'xyz', expires_at: 1900000000 });
    await ui.passphraseLogin(); await tick(); await tick();
    assert.equal(calls[0].body.remember, false); assert.equal(calls[0].body.label, ui.deviceLabel());
    assert.equal(context.sessionStorage.values[KEY], 'device-token-2'); assert.equal(context.localStorage.values[KEY], undefined);
    ui.lock(true);
    assert.equal(context.sessionStorage.values[KEY], undefined);

    // Refusals leave nothing behind and say something useful.
    forget();
    node('#passphrase').value = 'wrong'; loginReply = failure(401, { error: 'x' });
    await ui.passphraseLogin();
    assert.equal(node('#passphrase').attrs['aria-invalid'], 'true');
    assert.equal(node('#token').attrs['aria-invalid'], 'false');
    assert.match(node('#login-error').textContent, /wasn't accepted/); assert.equal(ui.signedIn(), false); assert.deepEqual(context.localStorage.values, {});
    node('#passphrase').value = 'wrong'; loginReply = failure(429, { error: 'Too many', retry_after: 290 });
    await ui.passphraseLogin();
    assert.match(node('#login-error').textContent, /5 minutes/); assert.match(node('#login-error').textContent, /long token/);
    node('#passphrase').value = ''; calls.length = 0;
    await ui.passphraseLogin();
    assert.equal(calls.length, 0, 'an empty passphrase is not sent');

    // Revoking this device from the list locks the panel; the long token still works as before.
    forget(); ui.state.device = 'device-token-3';
    fetchImpl = async (path, options = {}) => { calls.push({ path }); return path === '/api/auth/devices/revoke' ? ok({ ok: true, revoked: 1, revoked_current: true }) : ok({}); };
    await ui.revokeDevices('abc'); await tick();
    assert.equal(ui.state.device, '');
    ui.state.token = 'tok-long'; ui.state.device = '';
    assert.equal(ui.signedIn(), true, 'the long token still counts as signed in');
    ui.lock(true);
    assert.doesNotMatch(appSource, /document\.cookie/, 'device tokens never use cookies');
    assert.doesNotMatch(appSource, /innerHTML\s*=\s*[^;]*device/, 'device rows are built with textContent only');
  }

  // ---- pairing links --------------------------------------------------------
  {
    assert.equal(ui.normalizePairingCode('abcde-fghjk'), 'ABCDEFGHJK');
    assert.equal(ui.normalizePairingCode(' oilo1 l0ilo '), '0110110110', 'O reads as 0, I and L as 1');
    assert.equal(ui.normalizePairingCode('short'), '');
    assert.equal(ui.normalizePairingCode('ABCDE-FGHJU'), '', 'U is not in the alphabet');
    // The fragment leaves the address bar before anything is requested.
    const requests = [];
    fetchImpl = async (path, options = {}) => { requests.push({ path, options, hashAtRequest: context.location.hash }); return ok({ device_token: 'paired-token-0123456789abcdef', device_id: 'dev1' }); };
    context.location.hash = '#pair=abcde-fghjk';
    const taken = ui.takePairFragment();
    assert.equal(taken, 'abcde-fghjk');
    assert.equal(context.location.hash, '', 'fragment removed from the URL');
    assert.equal(context.history.calls.length, 1);
    assert.equal(requests.length, 0, 'nothing was requested before the fragment was stripped');
    assert.equal(ui.takePairFragment(), '', 'no fragment, no code');
    ui.state.token = ''; ui.state.device = '';
    assert.equal(await ui.redeemPairing(taken), true); await tick();
    const pair = requests.find((item) => item.path === '/api/auth/pair');
    assert.equal(pair.hashAtRequest, '', 'the request was made after the fragment was gone');
    assert.deepEqual(Object.keys(JSON.parse(pair.options.body)).sort(), ['code', 'label']);
    assert.equal(JSON.parse(pair.options.body).code, 'ABCDEFGHJK');
    assert.equal(context.localStorage.getItem('vesselstack_device_token'), 'paired-token-0123456789abcdef', 'pair links always remember the device');
    assert.equal(ui.state.device, 'paired-token-0123456789abcdef');
    requests.length = 0;
    assert.equal(await ui.redeemPairing('nope'), false);
    assert.equal(requests.length, 0, 'a malformed code is not sent');
    // The QR renders as one SVG path built by DOM calls only.
    const host = node('#pair-result');
    const hostText = () => host.children.map((child) => child.textContent).join(' ');
    ui.renderPairing({ url: 'http://boat.local:8780/#pair=ABCDEFGHJK', code: 'ABCDE-FGHJK', expires_at: Math.floor(Date.now() / 1000) + 600, modules: [[1, 0], [0, 1]], for: 'panel', admin: false, tunnel: false });
    const svg = host.children.find((child) => child.tagName === 'svg');
    assert.equal(svg.getAttribute('viewBox'), '-2 -2 6 6');
    assert.equal(svg.children[1].getAttribute('d'), 'M0 0h1v1h-1zM1 1h1v1h-1z');
    assert.equal(svg.find((el) => 'style' in el.attrs).length, 0, 'no inline style on the QR');
    assert.doesNotMatch(hostText(), /null|undefined/);
    // Your boat's address: name first, then the number, with a QR code and no secret anywhere.
    const address = new FakeEl('div');
    nodes.set('#address-body', address);
    ui.renderAddress({ urls: ['http://raspberrypi.local:8780/', 'http://192.0.2.20:8780/'], modules: [[1, 0], [0, 1]] });
    assert.equal(node('#address-card').hidden, false);
    const anchors = address.find((el) => el.tagName === 'a').map((el) => el.href || el.getAttribute('href'));
    assert.deepEqual(anchors, ['http://raspberrypi.local:8780/', 'http://192.0.2.20:8780/']);
    assert.equal(address.find((el) => el.tagName === 'svg').length, 1);
    assert.match(address.textContent, /Add to Home Screen/);
    assert.doesNotMatch(address.textContent, /null|undefined|#pair/);
    ui.renderAddress({ urls: [], modules: [] });
    assert.equal(node('#address-card').hidden, true);
    assert.equal(address.textContent, '');
    const link = { code: 'ABCDE-FGHJK', expires_at: Math.floor(Date.now() / 1000) + 600, modules: [[1]], for: 'panel', admin: false };
    for (const local of [{ ...link, tunnel: true, url: 'http://127.0.0.1:8780/#pair=ABCDEFGHJK' }, { ...link, tunnel: false, url: 'http://127.0.0.1:8780/#pair=ABCDEFGHJK' }, { ...link, tunnel: true, url: 'http://boat.local:8780/#pair=ABCDEFGHJK' }, { ...link, for: 'chat', tunnel: true, url: 'http://127.0.0.1:8765/#pair=ABCDEFGHJK' }]) {
      ui.renderPairing(local);
      assert.equal(host.children.some((child) => child.tagName === 'svg'), false, 'no QR code for an address a phone cannot open');
      assert.doesNotMatch(hostText(), /127\.0\.0\.1|null/);
      assert.match(hostText(), /A phone can't open this yet/);
      assert.match(hostText(), local.for === 'chat' ? /Change the Boat Chat address/ : /Set up secure access/);
    }
    ui.state.signin = { devices: [], passphraseSet: true, via: 'token' };
    node('#signin-root').replaceChildren = function replaceChildren(...items) { FakeEl.prototype.replaceChildren.apply(this, items); };
    ui.renderSignIn();
    assert.equal(node('#signin-root').children.map((child) => child.textContent).join(''), 'No devices are signed in with a passphrase.');
    ui.lock(true);
  }
  // A restore that changes the sign-in mode says so before it is confirmed.
  {
    const row = { id: 'b'.repeat(64), kind: 'scheduled', location: 'drive', created_at: 1700000000, restorable: true, size_bytes: 123456 };
    ui.state.token = 'fixture';
    ui.state.busy = false;
    ui.state.saving = false;
    for (const [mode, expected] of [['easy', /brings back easy sign-in/], ['strict', /brings back strict sign-in/], ['unknown', /may change how you sign in/]]) {
      fetchImpl = async (path) => path === '/api/backups'
        ? ok({ secure: true, status: { state: 'ok', mount: 'mounted' }, archives: [row], free_bytes: 300000, total_bytes: 400000 })
        : ok({ ok: true, restore_sign_in_mode: mode });
      await ui.loadBackups();
      await tick();
      await ui.backupAction('restore-open', row.id);
      assert.match(node('#backup-history').innerHTML, expected);
      await ui.backupAction('restore-cancel', row.id);
    }
  }
  // A copy can only be recovered after verification on a protected connection.
  {
    const row = { id: 'a'.repeat(64), kind: 'scheduled', location: 'drive', created_at: 1700000000, restorable: true, size_bytes: 123456 };
    const listing = { secure: true, status: { state: 'ok', mount: 'mounted', next_run: 'Sunday' },
      archives: [row], free_bytes: 300000, total_bytes: 400000 };
    const requests = [];
    ui.state.token = 'fixture';
    ui.state.busy = false;
    ui.state.saving = false;
    fetchImpl = async (path, options = {}) => {
      if (path === '/api/backups') return ok(listing);
      requests.push([path, options.method, JSON.parse(options.body)]);
      return ok({ ok: true, predates_sign_in_mode: true });
    };
    await ui.loadBackups();
    await tick();
    assert.doesNotMatch(node('#backup-history').innerHTML, /data-backup-action="restore"/);
    assert.match(node('#backup-capacity').textContent, /2 more copies/);
    assert.match(node('#backup-history').innerHTML, /Automatic copy/);
    assert.match(node('#backup-history').innerHTML, /External drive/);
    listing.restore_state = 'attention';
    await ui.loadBackups();
    assert.match(node('#backup-protection-status').innerHTML, /Data restored. Homepage needs attention/);
    listing.restore_state = 'succeeded';
    await ui.loadBackups();
    assert.match(node('#backup-protection-status').innerHTML, /Last recovery completed/);
    const history = () => node('#backup-history').innerHTML;
    assert.match(history(), /data-backup-action="restore-open"[^>]*>Restore…/);
    assert.match(history(), /<summary>More<\/summary>[\s\S]*data-backup-action="verify"[\s\S]*"download"[\s\S]*"delete"/);
    await ui.backupAction('restore', row.id);
    assert.equal(requests.length, 0, 'no restore without the flow');
    node('#toast-text').textContent = '';
    await ui.backupAction('restore-open', row.id);
    assert.equal(node('#toast-text').textContent, '', 'no toast over the next step of a restore');
    assert.deepEqual(requests, [['/api/backups/verify', 'POST', { id: row.id }]]);
    assert.match(history(), /data-backup-action="restore-backup"/);
    assert.match(history(), /made before sign-in modes/, 'an older copy is named as such before restoring');
    assert.doesNotMatch(history(), /data-backup-action="restore"/, 'a fresh backup comes before the restore');
    // Not awaited: without the gate this would sit in the typed confirmation.
    const realCreate = context.document.createElement;
    let asked = 0;
    context.document.createElement = (tag) => { if (tag === 'dialog') asked += 1; return realCreate(tag); };
    ui.backupAction('restore', row.id); await tick(); await tick();
    context.document.createElement = realCreate;
    assert.equal(asked, 0, 'a verified copy still needs the fresh backup before RESTORE is asked for');
    // The fresh backup: only a finished, successful one moves on.
    for (const [state, expected] of [['failed', /restore-backup[\s\S]*/], ['succeeded', /data-backup-action="restore"/]]) {
      const pending = { baselineId: 7, operationId: 8, label: 'backup' };
      Object.assign(ui.state.backups.restore, { step: 'backing', pending });
      ui.state.pendingOperation = pending;
      ui.renderOperation({ id: 8, label: 'backup', state: 'running' });
      assert.equal(ui.state.backups.restore.step, 'backing');
      ui.renderOperation({ id: 8, label: 'backup', state, exit_code: state === 'succeeded' ? 0 : 1, verified: state === 'succeeded', phase: 'complete' });
      await tick(); await tick();
      assert.match(history(), expected);
      assert.equal(ui.state.backups.restore.step, state === 'succeeded' ? 'confirm' : 'backup');
      ui.state.busy = false; ui.state.operationRunning = false;
    }
    // Focus: the step's button, never the flow around it, and a redraw of the same step leaves it alone.
    {
      const box = node('#backup-history'), was = context.document.activeElement, focused = [];
      const target = (name) => ({ focus: (options) => focused.push([name, options?.preventScroll]) });
      // Like a browser, a selector list answers with the first in the page: the flow, not its button.
      box.querySelector = (selector) => target(!selector.includes(', ') && selector.includes('restore-actions') ? 'action' : 'flow');
      context.document.activeElement = null;
      ui.renderBackups();
      assert.deepEqual(focused, [], 'the same step takes no focus from elsewhere on the page');
      ui.state.backups.restore.drawn = 'backing';
      ui.renderBackups();
      assert.deepEqual(focused, [['action', true]], 'a new step focuses its button without scrolling');
      // A reload blanks the list; focus that was in the flow comes back with it.
      box.contains = () => true;
      ui.state.backups.loading = true; ui.renderBackups();
      box.contains = () => false; ui.state.backups.loading = false; focused.length = 0; ui.renderBackups();
      assert.deepEqual(focused, [['action', false]], 'and is scrolled to, clear of the dock');
      delete box.querySelector; delete box.contains;
      context.document.activeElement = was;
    }
    // A refused backup gives the server's reason inside the flow, with no toast over the button.
    {
      const flow = ui.state.backups.restore, realFetch = fetchImpl, dialog = node('#confirm-dialog'), realShow = dialog.showModal, realValue = dialog.returnValue;
      Object.assign(flow, { step: 'backup', error: '' });
      fetchImpl = async (path) => (path === '/api/action' ? { ok: false, status: 409, json: async () => ({ error: 'Another job is running.' }) } : ok({ default_ok: true }));
      let restoreNote = null;
      dialog.showModal = () => { restoreNote = node('#confirm-note').textContent; dialog.returnValue = 'ok'; queueMicrotask(() => dialog.onclose()); };
      node('#toast-text').textContent = '';
      await ui.backupAction('restore-backup', row.id); await tick(); await tick();
      assert.match(restoreNote, /Services start again/);
      assert.doesNotMatch(restoreNote, /deleted/, 'the backup before a restore deletes nothing and does not warn');
      assert.equal(flow.step, 'backup');
      assert.equal(flow.error, 'Another job is running.');
      assert.equal(node('#toast-text').textContent, '');
      fetchImpl = realFetch; ui.state.busy = false; ui.state.operationRunning = false;
      dialog.showModal = realShow; dialog.returnValue = realValue;
    }
    // A lost reply reconciles with whatever job ran next; only a backup unlocks Restore.
    const lost = { baselineId: 8, operationId: null, label: 'backup' };
    Object.assign(ui.state.backups.restore, { step: 'backing', pending: lost });
    ui.state.pendingOperation = lost;
    ui.renderOperation({ id: 9, label: 'apply', state: 'succeeded', exit_code: 0, phase: 'complete' });
    await tick(); await tick();
    assert.equal(ui.state.backups.restore.step, 'backup');
    ui.state.busy = false; ui.state.operationRunning = false;
    await ui.backupAction('restore-cancel', row.id);
    assert.doesNotMatch(history(), /restore-flow/);
    listing.secure = false;
    await ui.loadBackups();
    assert.doesNotMatch(history(), /data-backup-action="(?:verify|download|delete|restore)"/);
    await ui.backupAction('restore-open', row.id);
    assert.match(history(), /not protected[\s\S]*data-anchor="secure-app-access"/);
    assert.equal(requests.length, 1, 'nothing is sent from an unprotected connection');
    await ui.backupAction('restore-cancel', row.id);
    listing.secure = true;
    row.restorable = false;
    await ui.loadBackups();
    assert.doesNotMatch(history(), /data-backup-action="restore/);
    assert.match(history(), /boat computer/);
  }

  // ---- choice pickers: ready-made answers in front of the real text input ----
  {
    const opts = (...pairs) => pairs.map(([value, label]) => ({ value, label }));
    const boatType = { key: 'BOAT_TYPE', label: 'Boat type', kind: 'text', description: 'x', read_only: false, choices: [], allow_other: true, other_label: 'Other…', options: opts(['Motor vessel', 'Motor vessel'], ['Catamaran', 'Catamaran']) };
    const known = ui.fieldMarkup(boatType, 'Catamaran');
    assert.match(known, /<select id="setting-BOAT_TYPE-choice" data-options-for="BOAT_TYPE"/, 'the picker has no name of its own');
    assert.doesNotMatch(known.match(/<select[^>]*>/)[0], /name=/, 'only the text input is submitted');
    assert.match(known, /<option value="Catamaran" selected>Catamaran<\/option>/);
    assert.match(known, /<option value="__other__" >Other…<\/option>/, 'the last entry is Other');
    assert.match(known, /<input class="choice-other" id="setting-BOAT_TYPE" name="BOAT_TYPE"[^>]* value="Catamaran"[^>]* hidden>/, 'a preset hides the text input');
    const unknown = ui.fieldMarkup(boatType, 'Ketch');
    assert.match(unknown, /<option value="__other__" selected>Other…<\/option>/, 'an unlisted saved value shows as Other');
    assert.match(unknown, /name="BOAT_TYPE"[^>]* value="Ketch"(?![^>]* hidden)/, 'and its value is shown, not blank');
    assert.match(ui.fieldMarkup(boatType, ''), /<option value="" selected>Not set<\/option>/, 'a blank saved value is not shown as an empty Other');

    // Unknown saved value round-trips: untouched means no edit, and the text input still carries it.
    formControls.length = 0; control('BOAT_TYPE', 'Ketch');
    ui.state.config = { fields: [boatType], values: { BOAT_TYPE: 'Ketch' } };
    assert.deepEqual(ui.dirtyKeys(), []); assert.equal(ui.currentSettings().BOAT_TYPE, 'Ketch');
    const model = ui.sectionFields([{ ...boatType, key: 'BOAT_TYPE' }], { BOAT_TYPE: 'Ketch' });
    assert.match(model, /id="setting-BOAT_TYPE-choice"/);

    // Picking a preset writes the stored string into the text input and hides it.
    const input = node('#setting-BOAT_TYPE'), picker = node('#setting-BOAT_TYPE-choice');
    picker.dataset = { optionsFor: 'BOAT_TYPE' }; picker.value = 'Catamaran'; input.value = 'Ketch'; input.hidden = false;
    ui.state.config.fields = [boatType];
    ui.refreshChoiceField('BOAT_TYPE');
    assert.equal(node('#setting-BOAT_TYPE-choice').value, '__other__', 'render selects Other for an unlisted value');
    assert.equal(node('#setting-BOAT_TYPE').hidden, false);
    input.value = 'Catamaran'; ui.refreshChoiceField('BOAT_TYPE');
    assert.equal(node('#setting-BOAT_TYPE-choice').value, 'Catamaran'); assert.equal(node('#setting-BOAT_TYPE').hidden, true);
    formControls.length = 0;

    // A blank saved value that means "use the default" shows the default as chosen; nothing is written.
    const journal = { key: 'VESSELSTACK_JOURNAL_MAX_USE', label: 'System log size', kind: 'text', read_only: false, choices: [], allow_other: true, blank_means: '200M', other_label: 'Other size…',
      options: opts(['100M', '100 MB'], ['200M', '200 MB (default)'], ['1G', '1 GB']) };
    const blankJournal = ui.fieldMarkup(journal, '');
    assert.match(blankJournal, /<option value="200M" selected>200 MB \(default\)<\/option>/, 'a blank saved value shows the effective default');
    assert.doesNotMatch(blankJournal, /Not set/);
    assert.match(blankJournal, /name="VESSELSTACK_JOURNAL_MAX_USE"[^>]* value=""[^>]* hidden>/, 'the text input stays empty and hidden, so Save writes nothing');
    assert.match(ui.fieldMarkup(journal, '1G'), /<option value="1G" selected>/);
    assert.match(ui.fieldMarkup(journal, '300M'), /<option value="__other__" selected>/);
    assert.match(ui.fieldMarkup({ ...journal, blank_means: 'nope' }, ''), /<option value="" selected>Not set<\/option>/, 'a default that is not offered keeps Not set');
    formControls.length = 0; control('VESSELSTACK_JOURNAL_MAX_USE', '');
    ui.state.config = { fields: [journal], values: { VESSELSTACK_JOURNAL_MAX_USE: '' } };
    assert.deepEqual(ui.dirtyKeys(), [], 'showing the default does not mark the form changed'); formControls.length = 0;

    // Discovered lists: a searchable box for time zones, and one plain sentence when a list is not available.
    const zone = { key: 'BOAT_TIMEZONE', label: 'Timezone', kind: 'text', read_only: false, choices: [], control: 'datalist', allow_other: false, options: opts(['Europe/Lisbon', 'Europe/Lisbon'], ['UTC', 'UTC']) };
    const zoneHtml = ui.fieldMarkup(zone, 'Mars/Olympus');
    assert.match(zoneHtml, /<input id="setting-BOAT_TIMEZONE" name="BOAT_TIMEZONE"[^>]* value="Mars\/Olympus"[^>]* list="setting-BOAT_TIMEZONE-list"/, 'a saved value outside the list still shows');
    assert.match(zoneHtml, /<datalist id="setting-BOAT_TIMEZONE-list"><option value="Europe\/Lisbon"><\/option>/);
    assert.doesNotMatch(zoneHtml, /data-options-for/);
    const bilge = { key: 'ALERT_BILGE_ENTITY', label: 'Bilge alert entity', kind: 'text', read_only: false, choices: [], allow_other: true, empty_label: 'Off (no alert)', options: [], options_note: 'Connect Home Assistant to choose from a list.' };
    const noList = ui.fieldMarkup(bilge, '');
    assert.match(noList, /<input id="setting-ALERT_BILGE_ENTITY" name="ALERT_BILGE_ENTITY"/); assert.doesNotMatch(noList, /<select/);
    assert.match(noList, /Connect Home Assistant to choose from a list\./);
    const withList = ui.fieldMarkup({ ...bilge, options: opts(['binary_sensor.bilge_pump', 'Bilge pump (binary_sensor.bilge_pump)']) }, 'binary_sensor.bilge_pump');
    assert.match(withList, /<option value="binary_sensor.bilge_pump" selected>Bilge pump/); assert.doesNotMatch(withList, /Connect Home Assistant/);
    assert.match(ui.fieldMarkup({ ...bilge, options: opts(['binary_sensor.bilge_pump', 'Bilge pump']) }, ''), /<option value="" selected>Off \(no alert\)<\/option>/);

    // Provider-dependent model list: no entries means a plain text box, entries add a provider default and Custom.
    const modelSpec = { key: 'BOAT_CHAT_MODEL', label: 'Primary model', kind: 'text', read_only: false, choices: [], allow_other: true, empty_label: 'Provider default', other_label: 'Custom…',
      options: [], options_from: 'BOAT_CHAT_PROVIDER', options_by: { openai: opts(['gpt-5.5', 'gpt-5.5'], ['gpt-5.4', 'gpt-5.4']) } };
    node('#setting-BOAT_CHAT_PROVIDER').value = 'openai';
    const openai = ui.fieldMarkup(modelSpec, '');
    assert.match(openai, /<option value="" selected>Provider default<\/option>/); assert.match(openai, /<option value="gpt-5.4" >gpt-5.4<\/option>/); assert.match(openai, /Custom…/);
    assert.match(ui.fieldMarkup(modelSpec, 'my-private-model'), /<option value="__other__" selected>Custom…<\/option>/);
    node('#setting-BOAT_CHAT_PROVIDER').value = 'bedrock';
    const bedrock = ui.fieldMarkup(modelSpec, 'amazon.nova-lite');
    assert.match(bedrock, /<select[^>]* hidden>/, 'no list for this provider: only the text box shows');
    assert.doesNotMatch(bedrock.match(/<input[^>]*>/)[0], / hidden/);

    // Two-choice address radios reuse the web-pages pattern for the other address settings.
    const bind = { key: 'NODERED_BIND_ADDRESS', label: 'Node-RED visible to', kind: 'text', description: 'Keep this computer only.', read_only: false, choices: [], control: 'bind', blank_means: '127.0.0.1',
      options: opts(['127.0.0.1', 'This computer only'], ['0.0.0.0', 'Devices on the boat network']) };
    const radios = ui.sectionFields([bind], { NODERED_BIND_ADDRESS: '' });
    const [simple, advanced] = radios.split('<summary>Advanced</summary>');
    assert.equal((simple.match(/type="radio" name="bind-NODERED_BIND_ADDRESS"/g) || []).length, 2);
    assert.match(simple, /value="127.0.0.1" data-read-only="false" checked/, 'a blank saved address shows the default as chosen');
    assert.match(advanced, /name="NODERED_BIND_ADDRESS"/); assert.doesNotMatch(simple, /name="NODERED_BIND_ADDRESS"/);
    assert.match(advanced, /Node-RED visible to \(IPv4 address\)/);
    assert.match(ui.sectionFields([{ ...bind, read_only: true }], { NODERED_BIND_ADDRESS: '0.0.0.0' }), /name="bind-NODERED_BIND_ADDRESS" value="0.0.0.0" data-read-only="true" checked disabled/);
    formControls.length = 0; control('bind-NODERED_BIND_ADDRESS', '0.0.0.0', { type: 'radio' }); control('NODERED_BIND_ADDRESS', '127.0.0.1');
    assert.deepEqual(Object.keys(ui.currentSettings()), ['NODERED_BIND_ADDRESS'], 'the radios are never submitted themselves');
    formControls.length = 0;

    // Plain words instead of raw values.
    assert.equal(ui.optionLabel('VESSELSTACK_WATCHDOG', 'auto'), 'Automatic (Raspberry Pi only)');
    assert.equal(ui.optionLabel('VESSELSTACK_WATCHDOG', 'false'), 'Off');
    assert.equal(ui.optionLabel('VESSELSTACK_BACKUP_SCHEDULE', 'weekly'), 'Every Sunday');
    assert.equal(ui.optionLabel('VESSELSTACK_BACKUP_SCHEDULE', 'daily'), 'Every day');
    assert.equal(ui.optionLabel('REMOTE_ACCESS', 'tailscale'), 'Tailscale');
    assert.match(ui.fieldMarkup({ key: 'VESSELSTACK_BACKUP_SCHEDULE', label: 'Scheduled backups', kind: 'select', choices: ['off', 'daily', 'weekly'], read_only: false }, 'off'), />Every Sunday<\/option>/);

    // Shortening raw retention asks first; keeping or lengthening it does not.
    assert.equal(ui.retentionShortens('30d', '7d'), true);
    assert.equal(ui.retentionShortens('30d', '90d'), false);
    assert.equal(ui.retentionShortens('30d', '720h'), false, '720h is the same as 30d');
    assert.equal(ui.retentionShortens('30d', '0'), false, 'forever never deletes');
    assert.equal(ui.retentionShortens('0', '365d'), true);
    assert.equal(ui.retentionShortens('', '30d'), true, 'an unset saved window may hold older readings');
    assert.equal(ui.retentionShortens('30d', '30d'), false);
    assert.equal(ui.retentionShortens('30d', '1 month'), false, 'an unparsable value is left to validation');
    const retention = { key: 'INFLUXDB_RAW_RETENTION', label: 'Keep raw data for', kind: 'text', read_only: false, choices: [], allow_other: true, options: opts(['', 'Keep as installed'], ['7d', '7 days'], ['30d', '30 days']) };
    formControls.length = 0; const retentionBox = control('INFLUXDB_RAW_RETENTION', '7d');
    ui.state.config = { fields: [retention], values: { INFLUXDB_RAW_RETENTION: '30d' } };
    ui.state.token = 'retention-token';
    const posts = []; dialogTitles.length = 0;
    fetchImpl = async (path, options = {}) => { if (options.method === 'POST') posts.push(JSON.parse(options.body)); return ok({ configuration: { fields: [retention], values: { INFLUXDB_RAW_RETENTION: '7d' } } }); };
    dialogAnswer = 'cancel';
    await ui.saveConfiguration();
    assert.equal(posts.length, 0, 'cancelling keeps the saved retention and sends nothing');
    assert.equal(dialogTitles.at(-1).title, 'Delete older raw readings?');
    assert.match(dialogTitles.at(-1).intro, /7 days/); assert.match(dialogTitles.at(-1).intro, /permanently deletes/);
    dialogAnswer = 'ok';
    await ui.saveConfiguration();
    assert.deepEqual(posts, [{ settings: { INFLUXDB_RAW_RETENTION: '7d' } }]);
    posts.length = 0; dialogTitles.length = 0;
    ui.state.config = { fields: [retention], values: { INFLUXDB_RAW_RETENTION: '7d' } };
    retentionBox.value = '30d';
    await ui.saveConfiguration();
    assert.equal(dialogTitles.length, 0, 'lengthening the window needs no confirmation'); assert.equal(posts.length, 1);
    formControls.length = 0; ui.state.config = null; ui.state.token = '';
  }

  // ---- address exposure: leaving "this computer only" needs an explicit yes; staying or tightening does not ----
  {
    const opts = (...pairs) => pairs.map(([value, label]) => ({ value, label }));
    const bindSpec = (key, label) => ({ key, label, kind: 'text', read_only: false, choices: [], control: 'bind', blank_means: '127.0.0.1', options: opts(['127.0.0.1', 'This computer only'], ['0.0.0.0', 'Devices on the boat network']) });
    const specs = [bindSpec('VESSELSTACK_DATA_BIND_ADDRESS', 'Data services visible to'), bindSpec('NODERED_BIND_ADDRESS', 'Node-RED visible to'),
      { ...bindSpec('HOMEASSISTANT_BIND_ADDRESS', 'Home Assistant visible to'), blank_means: '0.0.0.0' }];
    const setup = (saved, typed) => {
      formControls.length = 0;
      Object.entries(typed).forEach(([key, value]) => control(key, value));
      ui.state.config = { fields: specs, values: saved };
      ui.state.token = 'exposure-token';
    };
    const posts = []; dialogTitles.length = 0;
    fetchImpl = async (path, options = {}) => { if (options.method === 'POST') posts.push(JSON.parse(options.body)); return ok({ configuration: { fields: specs, values: { VESSELSTACK_DATA_BIND_ADDRESS: '0.0.0.0' } } }); };

    ui.state.config = { fields: specs, values: {} };
    assert.deepEqual([...ui.exposedAddresses({ NODERED_BIND_ADDRESS: '' }, { NODERED_BIND_ADDRESS: '0.0.0.0' })], ['NODERED_BIND_ADDRESS'], 'blank means this computer only');
    assert.deepEqual([...ui.exposedAddresses({ NODERED_BIND_ADDRESS: '127.0.0.1' }, { NODERED_BIND_ADDRESS: '192.0.2.5' })], ['NODERED_BIND_ADDRESS'], 'a typed Other address counts');
    assert.deepEqual([...ui.exposedAddresses({ NODERED_BIND_ADDRESS: '0.0.0.0' }, { NODERED_BIND_ADDRESS: '127.0.0.1' })], [], 'tightening needs no question');
    assert.deepEqual([...ui.exposedAddresses({ NODERED_BIND_ADDRESS: '0.0.0.0' }, { NODERED_BIND_ADDRESS: '192.0.2.5' })], [], 'already open stays open');
    assert.deepEqual([...ui.exposedAddresses({ NODERED_BIND_ADDRESS: '' }, { NODERED_BIND_ADDRESS: '' })], []);
    assert.deepEqual([...ui.exposedAddresses({ HOMEASSISTANT_BIND_ADDRESS: '127.0.0.1' }, { HOMEASSISTANT_BIND_ADDRESS: '0.0.0.0' })], ['HOMEASSISTANT_BIND_ADDRESS'], 'widening Home Assistant asks too');
    assert.deepEqual([...ui.exposedAddresses({ HOMEASSISTANT_BIND_ADDRESS: '' }, { HOMEASSISTANT_BIND_ADDRESS: '' })], [], 'a blank that already means network-wide is not a change');
    assert.deepEqual([...ui.exposedAddresses({ HOMEASSISTANT_BIND_ADDRESS: '' }, { HOMEASSISTANT_BIND_ADDRESS: '0.0.0.0' })], [], 'picking the displayed network-wide default asks nothing');
    assert.deepEqual([...ui.exposedAddresses({ HOMEASSISTANT_BIND_ADDRESS: '127.0.0.1' }, { HOMEASSISTANT_BIND_ADDRESS: '127.0.0.1' })], [], 'nothing changed');
    ui.state.config = { fields: [...specs, { ...bindSpec('BOAT_CHAT_HOST', 'Boat Chat visible to'), blank_means: '0.0.0.0' }], values: {} };
    assert.deepEqual([...ui.exposedAddresses({ BOAT_CHAT_HOST: '127.0.0.1' }, { BOAT_CHAT_HOST: '0.0.0.0' })], ['BOAT_CHAT_HOST'], 'widening Boat Chat asks too');
    assert.deepEqual([...ui.exposedAddresses({ BOAT_CHAT_HOST: '' }, { BOAT_CHAT_HOST: '' })], [], 'a blank Boat Chat address already means the network');
    assert.deepEqual([...ui.exposedAddresses({ BOAT_CHAT_HOST: '0.0.0.0' }, { BOAT_CHAT_HOST: '127.0.0.1' })], [], 'tightening asks nothing');
    ui.state.config = { fields: specs, values: {} };

    setup({ VESSELSTACK_DATA_BIND_ADDRESS: '' }, { VESSELSTACK_DATA_BIND_ADDRESS: '0.0.0.0' });
    dialogAnswer = 'cancel';
    await ui.saveConfiguration();
    assert.equal(posts.length, 0, 'cancel sends nothing');
    assert.equal(dialogTitles.at(-1).title, 'Let other devices reach this?');
    assert.match(dialogTitles.at(-1).intro, /Data services visible to/);
    dialogAnswer = 'cancel'; dialogTitles.length = 0;
    setup({ NODERED_BIND_ADDRESS: '127.0.0.1' }, { NODERED_BIND_ADDRESS: '198.51.100.9' });
    await ui.saveConfiguration();
    assert.equal(posts.length, 0, 'the same check covers a typed address and every save path (Save and apply saves through here)');
    dialogAnswer = 'ok'; dialogTitles.length = 0;
    setup({ VESSELSTACK_DATA_BIND_ADDRESS: '' }, { VESSELSTACK_DATA_BIND_ADDRESS: '0.0.0.0' });
    await ui.saveConfiguration();
    assert.deepEqual(posts, [{ settings: { VESSELSTACK_DATA_BIND_ADDRESS: '0.0.0.0' } }]);
    posts.length = 0; dialogTitles.length = 0;
    setup({ VESSELSTACK_DATA_BIND_ADDRESS: '0.0.0.0' }, { VESSELSTACK_DATA_BIND_ADDRESS: '127.0.0.1' });
    await ui.saveConfiguration();
    assert.equal(dialogTitles.length, 0, 'switching back to this computer only is not questioned'); assert.equal(posts.length, 1);
    formControls.length = 0; ui.state.config = null; ui.state.token = ''; posts.length = 0;
  }

  // ---- a blank setting stays blank when its displayed default is picked again ----
  {
    const journal = { key: 'VESSELSTACK_JOURNAL_MAX_USE', label: 'System log size', kind: 'text', read_only: false, choices: [], allow_other: true, blank_means: '200M',
      options: [{ value: '200M', label: '200 MB (default)' }, { value: '1G', label: '1 GB' }] };
    const input = node('#setting-VESSELSTACK_JOURNAL_MAX_USE');
    const picker = { dataset: { optionsFor: 'VESSELSTACK_JOURNAL_MAX_USE' }, value: '200M' };
    ui.state.config = { fields: [journal], values: { VESSELSTACK_JOURNAL_MAX_USE: '' } };
    input.value = ''; ui.onChoiceChange(picker);
    assert.equal(input.value, '', 're-picking the default on a blank setting writes nothing');
    picker.value = '1G'; ui.onChoiceChange(picker);
    assert.equal(input.value, '1G');
    picker.value = '200M'; ui.onChoiceChange(picker);
    assert.equal(input.value, '', 'going back to the default on a blank setting restores blank');
    ui.state.config = { fields: [journal], values: { VESSELSTACK_JOURNAL_MAX_USE: '1G' } };
    picker.value = '200M'; ui.onChoiceChange(picker);
    assert.equal(input.value, '200M', 'a saved real value is changed to the default as written');
    ui.state.config = null;
  }

  // ---- the revealed "Other" box has its own name, and numeric boxes keep their keyboard ----
  {
    const spec = { key: 'ALERT_REPEAT_MINUTES', label: 'Repeat alerts', kind: 'number', read_only: false, choices: [], allow_other: true, other_label: 'Other (minutes)…',
      options: [{ value: '60', label: 'Every hour' }] };
    const markup = ui.fieldMarkup(spec, '45');
    assert.match(markup, /<input class="choice-other" id="setting-ALERT_REPEAT_MINUTES" name="ALERT_REPEAT_MINUTES"[^>]* aria-label="Repeat alerts, Other \(minutes\)"/);
    assert.match(markup.match(/<input[^>]*>/)[0], /inputmode="decimal"/);
    assert.match(ui.fieldMarkup({ ...spec, kind: 'port' }, '45').match(/<input[^>]*>/)[0], /inputmode="numeric"/);
    assert.doesNotMatch(ui.fieldMarkup({ ...spec, kind: 'text' }, '45').match(/<input[^>]*>/)[0], /inputmode/);
  }

  // ---- controls locked for plain HTTP stay locked after a busy period ----
  {
    formControls.length = 0;
    const locked = control('BOAT_CHAT_API_KEY_LOCKED', '', { dataset: { readOnly: 'false', transportLocked: 'true' }, disabled: true });
    const open = control('BOAT_NAME', 'Example Boat');
    ui.state.config = { fields: [], values: {} };
    ui.setBusy(true);
    assert.equal(locked.disabled, true); assert.equal(open.disabled, true);
    ui.setBusy(false);
    assert.equal(locked.disabled, true, 'an AI-provider control locked for plain HTTP is not re-enabled');
    assert.equal(open.disabled, false);
    formControls.length = 0; ui.state.config = null;
  }

  // ---- backup buttons that need the boat computer are off while it cannot be reached ----
  {
    const realAll = context.document.querySelectorAll, realFetch = fetchImpl, history = node('#backup-history');
    const staticButtons = ['now', 'save-settings', 'discard', 'refresh'].map((action) => ({ action, disabled: false }));
    let drawn = '', rows = [];
    // The list is innerHTML here, so its buttons are rebuilt, enabled, after every redraw.
    const buttons = () => {
      if (history.innerHTML !== drawn) {
        drawn = history.innerHTML;
        rows = [...drawn.matchAll(/data-backup-action="([\w-]+)"/g)].map((match) => ({ action: match[1], disabled: false }));
      }
      return [...staticButtons, ...rows];
    };
    context.document.querySelectorAll = (selector) => selector.startsWith('[data-backup-action]')
      ? buttons().filter((button) => !selector.includes(`:not([data-backup-action="${button.action}"])`))
      : realAll(selector);
    const off = () => buttons().filter((button) => button.disabled).map((button) => button.action).sort();
    const all = () => buttons().filter((button) => !['discard', 'restore-cancel'].includes(button.action)).map((button) => button.action).sort();
    ui.state.backups.data = { secure: true, status: {}, archives: [{ id: 'a', kind: 'manual', location: 'drive', restorable: true, size_bytes: 1, created_at: '2026-01-01T00:00:00Z' }] };
    ui.state.backups.error = ''; ui.state.backups.loading = false; ui.state.backups.restore = null;
    ui.state.token = 'x';
    ui.state.busy = false; ui.state.operationRunning = false; ui.state.pendingOperation = null;
    ui.renderBackups();
    assert.deepEqual(off(), [], 'connected: the backup buttons work');
    fetchImpl = async () => { throw new TypeError('offline'); };
    await ui.refreshStatus(true);
    assert.equal(ui.state.connection, 'disconnected');
    assert.ok(all().includes('now') && all().includes('restore-open') && all().includes('delete'));
    assert.deepEqual(off(), all(), 'offline: every button that contacts the boat computer is off');
    ui.state.backups.restore = { id: 'a', step: 'backup', error: '', pending: null, drawn: 'backup' };
    ui.renderBackups();
    assert.ok(all().includes('restore-backup'));
    assert.deepEqual(off(), all(), 'a redraw while offline stays off, and Cancel still works');
    const reply = (operation) => async (path) => ok(path === '/api/status' ? { components: [], operation } : {});
    fetchImpl = reply({ id: 41, label: 'apply', state: 'running' });
    await ui.refreshStatus(true); await tick();
    assert.equal(ui.state.connection, 'connected');
    assert.deepEqual(off(), all(), 'reconnecting does not enable them while a job is still running');
    fetchImpl = reply({ id: 41, label: 'apply', state: 'succeeded', exit_code: 0, verified: true, phase: 'complete' });
    await ui.refreshStatus(true); await tick();
    assert.deepEqual(off(), [], 'connected and idle: they work again');
    context.document.querySelectorAll = realAll; fetchImpl = realFetch;
    ui.state.backups.restore = null; ui.state.backups.data = null;
  }

  // ---- lists the panel fetches in the background are asked for again, without touching unsaved edits ----
  {
    const bilge = { key: 'ALERT_BILGE_ENTITY', label: 'Bilge alert entity', kind: 'text', read_only: false, choices: [], allow_other: true, options: [], options_pending: true, options_note: 'Looking.' };
    const name = { key: 'BOAT_NAME', label: 'Boat name', kind: 'text', read_only: false, choices: [], options: [] };
    const fresh = () => ({ fields: [{ ...bilge, options: [{ value: 'binary_sensor.bilge_pump', label: 'Bilge pump' }], options_pending: undefined, options_note: undefined }, name], values: { BOAT_NAME: 'Server value' } });
    const config = { fields: [{ ...bilge }, { ...name }], values: { BOAT_NAME: 'Saved' } };
    assert.deepEqual([...ui.pendingOptionKeys(config)], ['ALERT_BILGE_ENTITY']);
    assert.deepEqual([...ui.mergePendingOptions(config, { fields: [{ ...bilge }] })], [], 'still pending stays pending');
    assert.deepEqual([...ui.mergePendingOptions(config, fresh(), ['ALERT_BILGE_ENTITY'])], [], 'a field being typed in is left alone');
    ui.state.config = config; ui.state.token = 'pending-token';
    formControls.length = 0; control('BOAT_NAME', 'Typed but unsaved');
    let fetched = 0;
    fetchImpl = async () => { fetched += 1; return ok(fresh()); };
    assert.equal(await ui.refetchPendingOptions(), true);
    assert.equal(fetched, 1);
    assert.equal(config.fields[0].options.length, 1); assert.equal(config.fields[0].options_pending, undefined);
    assert.equal(config.values.BOAT_NAME, 'Saved', 'saved values are not replaced');
    assert.equal(ui.currentSettings().BOAT_NAME, 'Typed but unsaved', 'unsaved edits survive');
    assert.equal(await ui.refetchPendingOptions(), false); assert.equal(fetched, 1, 'nothing pending, nothing fetched');
    formControls.length = 0; ui.state.config = null; ui.state.token = '';
  }
  // ---- fix-round regressions: each of these fails if the behaviour it names is removed ----
  {
    const bilge = { key: 'ALERT_BILGE_ENTITY', label: 'Bilge alert entity', kind: 'text', read_only: false, choices: [], allow_other: true, options: [], options_pending: true, options_note: 'Looking.' };
    const ready = () => ({ fields: [{ ...bilge, options: [{ value: 'binary_sensor.bilge_pump', label: 'Bilge pump' }], options_pending: undefined, options_note: undefined }], values: {} });
    const editor = node('#setting-ALERT_BILGE_ENTITY');
    editor.value = 'binary_sensor.typed'; editor.closest = () => null;
    fetchImpl = async () => ok(ready());

    // A field being typed in is not rebuilt (refetchPendingOptions passes the "being typed in" list).
    let config = { fields: [{ ...bilge }], values: { ALERT_BILGE_ENTITY: '' } };
    ui.state.config = config; ui.state.token = 'regress-token';
    context.document.activeElement = editor;
    assert.equal(await ui.refetchPendingOptions(), true);
    assert.equal(config.fields[0].options_pending, true, 'the focused field keeps its old list and is not rebuilt');
    context.document.activeElement = { dataset: {} };

    // While a save or an operation locks the form, nothing is merged, so no field becomes the one editable control.
    for (const flag of ['busy', 'saving']) {
      config = { fields: [{ ...bilge }], values: {} }; ui.state.config = config; ui.state[flag] = true;
      assert.equal(await ui.refetchPendingOptions(), true);
      assert.equal(config.fields[0].options_pending, true, `not merged while state.${flag}`);
      ui.state[flag] = false;
      assert.equal(await ui.refetchPendingOptions(), true);
      assert.equal(config.fields[0].options_pending, undefined, `merged once state.${flag} is clear`);
    }

    // A rebuilt field keeps what was typed (not the saved value) and its inline error.
    const spec = { ...bilge, options: [{ value: 'binary_sensor.bilge_pump', label: 'Bilge pump' }], options_pending: undefined };
    ui.state.config = { fields: [spec], values: { ALERT_BILGE_ENTITY: 'binary_sensor.saved' } };
    const marks = [];
    const oldField = { classList: { contains: (name) => name === 'invalid', add: (name) => marks.push(name) },
      querySelector: () => ({ textContent: 'Not a known entity' }), replaceWith(next) { marks.push('replaced'); this.next = next; } };
    const newMessage = { textContent: '' };
    const nextField = { classList: { contains: () => false, add: (name) => marks.push('new:' + name) }, querySelector: (selector) => selector === '.err' ? newMessage : null, querySelectorAll: () => [] };
    editor.value = 'binary_sensor.typed_not_saved'; editor.closest = () => oldField; editor.hidden = false; editor.attrs = {};
    let rebuiltMarkup = '';
    const realCreate = context.document.createElement;
    context.document.createElement = () => ({ set innerHTML(html) { rebuiltMarkup = html; }, get firstElementChild() { return nextField; } });
    try {
      editor.closest = (selector) => (marks.includes('replaced') ? nextField : oldField);
      ui.rebuildChoiceField('ALERT_BILGE_ENTITY');
    } finally { context.document.createElement = realCreate; }
    assert.match(rebuiltMarkup, /value="binary_sensor.typed_not_saved"/, 'the unsaved input is carried into the rebuilt field');
    assert.doesNotMatch(rebuiltMarkup, /binary_sensor\.saved/, 'not the saved value');
    assert.equal(oldField.next, nextField);
    assert.ok(marks.includes('new:invalid'), 'the inline error state is restored');
    assert.equal(newMessage.textContent, 'Not a known entity');
    assert.equal(editor.attrs['aria-invalid'], 'true');
    ui.state.config = null; ui.state.token = '';
  }

  {
    // Home asks for the Finish setup card.
    const firstRunSource = fs.readFileSync('control-panel/static/first-run.js', 'utf8');
    assert.match(firstRunSource, /\["todo", "unknown", "checking"\]/, 'Finish setup prioritizes actionable steps over checking');
    assert.match(firstRunSource, /Other steps \(\$\{rest\.length\}\)/, 'remaining setup steps use a compact disclosure');
    let asked = 0;
    context.loadFirstRun = () => { asked += 1; };
    ui.state.token = 'tab-token'; fetchImpl = async () => ok({});
    ui.selectTab('home');
    assert.equal(asked, 1, 'showing Home loads the Finish setup card');
    ui.selectTab('apps'); assert.equal(asked, 1, 'other tabs do not');
    delete context.loadFirstRun; ui.state.token = '';
  }

  {
    // The pickers in front of the AI-provider text boxes are locked with them on plain HTTP.
    const controls = [{ tag: 'input', name: 'BOAT_CHAT_MODEL', dataset: { readOnly: 'false' }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } },
      { tag: 'select', dataset: { optionsFor: 'BOAT_CHAT_MODEL', readOnly: 'false' }, attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } }];
    const section = node('#s-ai-provider');
    section.classList = { toggle() {}, add() {}, remove() {}, contains: () => false };
    section.querySelectorAll = (selector) => selector.split(',').map((part) => part.trim()).flatMap((part) => controls.filter((item) =>
      (part === 'input[name]' && item.tag === 'input' && item.name) || (part === 'select[name]' && item.tag === 'select' && item.name) ||
      (part === 'select[data-options-for]' && item.tag === 'select' && item.dataset.optionsFor)));
    context.location.protocol = 'http:'; const hostBefore = context.location.hostname; context.location.hostname = 'boat.example';
    try { ui.protectAiProviderFields(); } finally { context.location.protocol = 'https:'; context.location.hostname = hostBefore; }
    assert.deepEqual(controls.map((item) => item.disabled), [true, true], 'the picker is locked with its text box');
    assert.equal(controls[1].dataset.transportLocked, 'true');
    ui.protectAiProviderFields();
    assert.deepEqual(controls.map((item) => item.disabled), [false, false]);
    delete section.querySelectorAll;
  }

  {
    // Fields edited on another tab are never counted as edited here, even if a control for one exists with a different value.
    ui.state.config = { fields: [{ key: 'VESSELSTACK_BACKUP_KEEP', kind: 'text', label: 'Copies', choices: [], on_tab: 'backups' }, { key: 'BOAT_NAME', kind: 'text', label: 'Name', choices: [] }],
      values: { VESSELSTACK_BACKUP_KEEP: '2', BOAT_NAME: 'Example Boat' } };
    formControls.length = 0; control('VESSELSTACK_BACKUP_KEEP', '9'); control('BOAT_NAME', 'Another');
    assert.deepEqual([...ui.dirtyKeys()], ['BOAT_NAME'], 'an on_tab field is never dirty in Settings');
    formControls.length = 0; ui.state.config = null;
  }

  {
    // Picking the address a blank setting already means writes nothing, for the radios as for the pickers.
    const spec = { key: 'HOMEASSISTANT_BIND_ADDRESS', label: 'Home Assistant visible to', kind: 'text', read_only: false, choices: [], control: 'bind', blank_means: '0.0.0.0',
      options: [{ value: '127.0.0.1', label: 'This computer only' }, { value: '0.0.0.0', label: 'Devices on the boat network' }] };
    const address = node('#setting-HOMEASSISTANT_BIND_ADDRESS');
    ui.state.config = { fields: [spec], values: { HOMEASSISTANT_BIND_ADDRESS: '' } };
    address.value = '';
    ui.syncBindChoice('HOMEASSISTANT_BIND_ADDRESS', { name: 'bind-HOMEASSISTANT_BIND_ADDRESS', value: '0.0.0.0' });
    assert.equal(address.value, '', 're-picking the displayed default leaves the blank setting blank');
    ui.syncBindChoice('HOMEASSISTANT_BIND_ADDRESS', { name: 'bind-HOMEASSISTANT_BIND_ADDRESS', value: '127.0.0.1' });
    assert.equal(address.value, '127.0.0.1', 'a different choice is written');
    ui.state.config.values.HOMEASSISTANT_BIND_ADDRESS = '0.0.0.0';
    ui.syncBindChoice('HOMEASSISTANT_BIND_ADDRESS', { name: 'bind-HOMEASSISTANT_BIND_ADDRESS', value: '0.0.0.0' });
    assert.equal(address.value, '0.0.0.0', 'a saved real value is written as chosen');
    ui.state.config = null;
  }

  // ---- Home: offline truth, one request at a time, no polling while hidden ---
  {
    ui.lock(true); await tick();
    const marks = new Set();
    node('#app').classList = { toggle(name, on) { if (on) marks.add(name); else marks.delete(name); }, add() {}, remove() {}, contains: (name) => marks.has(name) };
    node('#app').hidden = false; node('#home').hidden = false; context.document.hidden = false;
    ui.state.token = 'home-token'; ui.state.bootId = null;
    const status = (name) => ({ components: [{ id: 'grafana', label: 'Grafana', status: 'running' }], operation: { state: 'idle' }, boot_id: 'b1', boat_name: name, backup: { path: '/media/backup', mount: 'mounted', state: 'ok', last_backup_at: Math.floor(Date.now() / 1000) } });

    const pending = [];
    fetchImpl = (url) => new Promise((resolve) => pending.push({ url, resolve }));
    const statusCalls = () => pending.filter((call) => call.url === '/api/status');
    const first = ui.refreshStatus(); const second = ui.refreshStatus(); ui.refreshStatus();
    assert.equal(statusCalls().length, 1, 'status requests never overlap');
    statusCalls()[0].resolve(ok(status('One'))); await tick(); await tick();
    assert.equal(statusCalls().length, 2, 'calls made meanwhile run once more, together');
    statusCalls()[1].resolve(ok(status('Two'))); await first; await second;
    assert.equal(node('#boat-name').textContent, 'Two');

    const slow = ui.refreshStatus();
    const retried = ui.retryNow();
    const [older, newer] = statusCalls().slice(-2);
    newer.resolve(ok(status('Newer'))); await retried;
    older.resolve(ok(status('Older'))); await slow; await tick();
    assert.equal(node('#boat-name').textContent, 'Newer', 'a slow older reply never overwrites a newer one');

    fetchImpl = async () => ok({ state: 'attention', items: [{ label: 'Boat watch', reason: 'Anchor: drift 41 ft', severity: 'warning' }], age_seconds: 5 });
    await ui.loadBoatStatus(true);
    fetchImpl = async () => { throw new TypeError('offline'); };
    await ui.refreshStatus();
    assert.equal(node('#headline').hidden, false);
    assert.equal(node('#headline-title').textContent, "Can't reach your boat");
    assert.deepEqual(node('#headline-rows').children.map((row) => row.textContent), ['Last known: Boat watchAnchor: drift 41 ft'], 'a warning does not vanish with the link');
    assert.match(node('#headline-detail').textContent, /^Last computer contact .*\. Observation .*\.$/);
    assert.ok(marks.has('offline'), 'Home is marked offline');
    assert.match(css, /#app\.offline \.status,[^{]*\{color:var\(--muted\)/);
    assert.match(css, /#app\.offline \.backup-status \.status-dot\{background:var\(--muted\)\}/);

    const timers = [];
    const realTimeout = context.setTimeout;
    context.setTimeout = (callback, delay) => { timers.push({ callback, delay }); return timers.length; };
    context.document.hidden = true;
    ui.scheduleHomePoll();
    assert.equal(timers.length, 0, 'nothing is scheduled while the page is hidden');
    context.document.hidden = false;
    ui.scheduleHomePoll();
    assert.deepEqual(timers.map((timer) => timer.delay), [60000]);
    let reads = 0;
    context.loadOwnerSetup = () => { reads += 1; };
    ui.refreshHome(true); ui.refreshHome(); ui.refreshHome();
    assert.equal(reads, 1, 'the costly readings are not read again within five minutes');
    ui.homePoll.readingsAt = Date.now() - 6 * 60 * 1000; ui.refreshHome();
    assert.equal(reads, 2);
    context.document.hidden = true; ui.refreshHome(true);
    assert.equal(reads, 2, 'hidden pages read nothing');
    context.document.hidden = false; delete context.loadOwnerSetup; context.setTimeout = realTimeout;
    ui.lock(true); await tick();
  }

  // ---- Home: one answer about the boat ----------------------------------------
  {
    node('#app').hidden = false; node('#home').hidden = false; context.document.hidden = false;
    ui.state.token = 'boat-token'; ui.state.connection = 'connected';
    const reply = (state, extra = {}) => ({ state, items: [], reporting_count: 8, age_seconds: 5, unavailable_reason: null, ...extra });
    const answer = async (payload) => { fetchImpl = async () => ok(payload); await ui.loadBoatStatus(true); return ui.headlineView(); };
    const title = () => node('#headline-title').textContent;
    const rows = () => node('#headline-rows').children.map((row) => row.textContent);
    const item = (label, severity) => ({ label, severity, reason: `${label} reason` });

    assert.equal(ui.headlineView().title, 'Checking your boat…');
    let view = await answer(reply('clear'));
    assert.equal(title(), 'Nothing needs attention');
    assert.equal(node('#headline-detail').textContent, 'Based on 8 checks. Updated just now.');
    assert.equal(node('#headline').className, 'card headline clear');
    assert.equal((await answer(reply('clear', { reporting_count: 1 }))).detail, 'Based on 1 check. Updated just now.');
    assert.equal(ui.headlineView(Date.now() + 11 * 60 * 1000).tone, 'unknown', 'a clear answer stops being green after ten minutes');
    assert.notEqual((await answer(reply('clear', { age_seconds: 601 }))).tone, 'clear');
    assert.notEqual((await answer(reply('clear', { age_seconds: null }))).tone, 'clear');
    assert.equal((await answer(reply('incomplete', { age_seconds: null }))).detail, 'Update time unavailable.', 'an unknown age is not "just now"');

    await answer(reply('attention', { items: [item('Fuel', 'unknown'), item('Bilge', 'warning'), item('Oil change', 'notice'), item('<b>x</b>', 'notice')] }));
    assert.equal(title(), '4 things need attention');
    assert.deepEqual(rows(), ['BilgeBilge reasonExplain', 'FuelFuel reasonExplain', 'Oil changeOil change reason'], 'three rows, most severe first, as text');
    assert.match(node('#headline-more').children[0].textContent, /Show all 4 checks/);
    ui.state.homeIssuesExpanded = true;
    ui.renderHeadline();
    assert.equal(node('#headline-rows').children.length, 4, 'show all checks expands every available issue');
    ui.state.homeIssuesExpanded = false; ui.renderHeadline();
    assert.equal(node('#headline-rows').children.length, 3, 'show fewer checks collapses the issue list');
    assert.equal(node('#headline').className, 'card headline warning');
    assert.equal(node('#headline-action').textContent, 'Ask Boat Chat');
    await answer(reply('attention', { items: [item('Oil change', 'notice')] }));
    assert.equal(title(), '1 thing needs attention');
    assert.equal(node('#headline').className, 'card headline notice', 'an overdue job does not look like a boat fault');
    await answer(reply('attention', { items: Array.from({ length: 10 }, (_, i) => item(`Check ${i}`, 'warning')) }));
    assert.equal(title(), '10 or more things need attention'); assert.equal(node('#headline-more').children[0].textContent, 'Show all 10 available checks');
    ui.state.connection = 'disconnected';
    const offline = ui.headlineView(Date.now() + 120 * 1000);
    assert.match(offline.detail, /Observation 2 min ago\./, 'offline observation age includes known age and time since receipt');
    ui.state.connection = 'connected';
    await answer(reply('attention'));
    assert.equal(title(), 'Something needs attention');

    await answer(reply('incomplete'));
    assert.equal(title(), 'Some checks are not reporting'); assert.deepEqual(rows(), []);
    await answer(reply('incomplete', { items: [item('Depth', 'unknown')] }));
    assert.deepEqual(rows(), ['DepthDepth reasonExplain']);
    view = await answer(reply('not_set_up', { reporting_count: null, age_seconds: null }));
    assert.equal(title(), 'Nothing is being checked yet');
    assert.equal(view.detail, 'No status checks are set up, so nothing here can warn you.'); assert.equal(view.action.label, 'Set up boat data'); assert.equal(view.action.tab, 'setup');
    const seen = new Set();
    for (const code of ['disabled', 'unreachable', 'refused', 'timeout', 'invalid']) {
      view = await answer(reply('unavailable', { unavailable_reason: code }));
      assert.equal(view.title, 'Boat checks are unavailable'); assert.ok(view.action, code);
      assert.notEqual(view.tone, 'clear'); seen.add(view.detail);
    }
    assert.equal(seen.size, 5, 'each reason has its own next step');
    assert.equal((await answer({ unexpected: true })).title, 'Boat checks are unavailable');
    fetchImpl = async () => ({ ok: false, status: 404, json: async () => ({ error: 'Not found' }) }); await ui.loadBoatStatus(true);
    assert.equal(title(), 'Boat checks are unavailable');
    assert.doesNotMatch(appSource + html, /Your boat is OK|All is well/);

    await answer(reply('clear'));
    const announced = node('#headline-announce').textContent;
    node('#headline-announce').textContent = 'untouched';
    await answer(reply('clear', { age_seconds: 200 }));
    assert.equal(node('#headline-announce').textContent, 'untouched', 'a refresh with the same answer is not announced again');
    assert.equal(announced, 'Nothing needs attention');

    const pending = [];
    fetchImpl = () => new Promise((resolve) => pending.push(resolve));
    const older = ui.loadBoatStatus(true); ui.loadBoatStatus(); assert.equal(pending.length, 1, 'one boat request at a time');
    const newer = ui.loadBoatStatus(true);
    pending[1](ok(reply('attention'))); await newer;
    pending[0](ok(reply('clear'))); await older;
    assert.equal(title(), 'Something needs attention', 'a late reply does not turn Home green again');

    ui.state.status = { boat_name: 'Example' };
    const line = () => node('#service-line').textContent || node('#service-line').children.map((part) => part.textContent).join('|');
    ui.state.components = [{ id: 'grafana', label: 'Grafana', status: 'running' }, { id: 'influxdb', label: 'InfluxDB', status: 'running' }, { id: 'telegram', label: 'Telegram', status: 'disabled' }];
    ui.renderServiceLine(); assert.equal(node('#service-line').hidden, true);
    ui.state.components[0].status = 'stopped'; ui.renderServiceLine(); assert.equal(line(), 'Grafana is stoppedApps →');
    assert.equal(node('#service-line').className, 'service-line warn');
    ui.state.status = { install_incomplete: {}, restart_needed: false, backup: { schedule: 'daily', last_scheduled: { result: 'failed' } } };
    ui.renderServiceLine();
    assert.match(line(), /An installation did not finishUpdates →\|Grafana is stoppedApps →\|The last automatic backup failedBackups →/);
    ui.state.connection = 'disconnected'; ui.renderServiceLine();
    assert.match(line(), /^Last known: /); assert.equal(node('#service-line').className, 'service-line plain');
    ui.lock(true); await tick();
    assert.equal(ui.headlineView().title, 'Checking your boat…', 'signing out forgets the last answer');
  }
  // The next backup reads like the last one, with the wall-clock time the boat computer sent.
  {
    const RealDate = context.Date;
    context.Date = class extends RealDate { constructor(...args) { super(...(args.length ? args : [2026, 11, 22, 14, 34])); } };
    const clock = new RealDate(Date.UTC(2026, 0, 1, 3, 30)).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' });
    const short = (month, day) => new RealDate(Date.UTC(2026, month - 1, day)).toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
    assert.equal(ui.backupRunLabel('Wed 2026-12-23 03:30:00 PST'), `tomorrow ${clock}`);
    assert.equal(ui.backupRunLabel('2026-12-23 03:30'), `tomorrow ${clock}`);
    assert.equal(ui.backupRunLabel('Tue 2026-12-22 03:30:00 CET'), `today ${clock}`);
    assert.equal(ui.backupRunLabel('Sun 2026-12-27 03:30:00 +04'), `${short(12, 27)} ${clock}`);
    for (const text of ['Sunday', 'Sun 03:30', '03:30', '2026-02-30 03:30', '2026-12-23 25:00', 'next 2026-12-23 03:30 or so', '<b>']) assert.equal(ui.backupRunLabel(text), text);
    const utc = ui.backupRunLabel('Wed 2026-12-23 03:30:00 UTC');
    if (new RealDate(2026, 11, 22).getTimezoneOffset() === 0) assert.equal(utc, `tomorrow ${clock}`);
    else assert.ok(utc.includes(clock) && utc.endsWith(' UTC') && !utc.startsWith('tomorrow'), utc);
    context.Date = RealDate;
  }
  // A first-use Home Ask opens its gesture-owned tab before metadata loads, and a blocked tab fails visibly.
  {
    context.location.hostname = 'boat.test'; context.location.protocol = 'http:';
    ui.state.token = 'token'; ui.state.device = ''; ui.state.connection = 'connected'; ui.state.busy = false;
    ui.state.apps.items = [];
    let resolveApps; let requests = 0;
    const popup = { opener: 'panel', closed: false, document: { title: '', body: { textContent: '' } }, location: { replace(url) { this.url = url; } }, close() { this.closed = true; } };
    popupFactory = () => { requests += 1; return popup; };
    fetchImpl = async (path) => path === '/api/apps' ? new Promise(resolve => { resolveApps = resolve; }) : ok({});
    const launch = ui.openBoatChat('wind');
    assert.equal(requests, 1, 'the blank popup is opened synchronously on the Ask gesture');
    assert.equal(popup.opener, null, 'the temporary popup has no opener');
    resolveApps(ok({ apps: [{ id: 'boat-chat', label: 'Boat Chat', installed: true, status: 'running', launch_port: 8781 }], gateway: null }));
    await launch;
    assert.equal(popup.location.url, 'http://boat.test:8781/#topic=wind');
    popupFactory = () => null; let blockedFetches = 0;
    fetchImpl = async () => { blockedFetches += 1; return ok({}); };
    await ui.openBoatChat('depth');
    assert.equal(blockedFetches, 0, 'a blocked popup does not fetch app metadata');
  }
  // ---- easy sign-in: one boat code, Boat Chat opens signed in, the stored device survives everything but 401 ----
  {
    context.location.hostname = 'boat.test'; context.location.protocol = 'http:';
    const reply = (status, payload) => ({ ok: status < 400, status, json: async () => payload });
    fetchImpl = async () => reply(200, { passphrase_set: true, access_mode: 'easy' });
    await ui.refreshAuthStatus();
    assert.equal(ui.state.accessMode, 'easy');
    assert.equal(node('#passphrase-label').textContent, 'Boat code');
    assert.equal(node('#remember-row').hidden, true);
    assert.equal(node('#device-label-row').hidden, true);
    assert.equal(node('#other-signin-summary').hidden, false);
    assert.equal(node('#other-signin').open, false);
    ui.loginError('Wrong token.', 'token');
    await ui.refreshAuthStatus();
    assert.equal(node('#other-signin').open, true, 'a late status reply does not hide the field with the error');
    ui.loginError(''); node('#token-disclosure').open = false;
    // Status unknown (the page still thinks strict, box unticked): the server's answer decides where the device is kept.
    ui.state.accessMode = 'strict'; node('#passphrase').value = 'kettle42wave'; node('#remember-device').checked = false;
    delete context.localStorage.values.vesselstack_device_token;
    fetchImpl = async (path) => (path === '/api/auth/login' ? reply(200, { device_token: 'remembered', device_id: 'd0', remember: true }) : reply(503, { access_mode: 'easy' }));
    await ui.passphraseLogin(); await tick(); await tick();
    assert.equal(context.localStorage.values.vesselstack_device_token, 'remembered');
    fetchImpl = async () => reply(503, { error: 'cannot read', access_mode: 'easy' });
    await ui.refreshAuthStatus();
    assert.equal(ui.state.passphraseSet, null, 'a failed status is not "no boat code"');
    assert.equal(node('#passphrase-form').hidden, false);

    const sent = [];
    node('#passphrase').value = 'kettle42wave'; node('#remember-device').checked = false;
    delete context.localStorage.values.vesselstack_device_token;
    fetchImpl = async (path, options = {}) => { if (options.method === 'POST') sent.push(JSON.parse(options.body)); return path === '/api/auth/login' ? reply(200, { device_token: 'kept-device', device_id: 'd1' }) : reply(503, { error: 'cannot read', access_mode: 'easy' }); };
    await ui.passphraseLogin(); await tick(); await tick();
    assert.equal(sent[0].remember, true, 'easy sign-in always remembers the device');
    const plainLogin = fetchImpl;
    node('#passphrase').value = 'kettle42wave'; node('#toast-text').textContent = '';
    fetchImpl = async (path) => (path === '/api/auth/login' ? reply(200, { device_token: 'kept-device', device_id: 'd1', note: 'Change the crew passphrase.' }) : reply(503, { error: 'cannot read', access_mode: 'easy' }));
    await ui.passphraseLogin(); await tick(); await tick();
    assert.equal(node('#toast-text').textContent, 'Change the crew passphrase.');
    fetchImpl = plainLogin;
    assert.equal(context.localStorage.values.vesselstack_device_token, 'kept-device', 'a 503 keeps the stored device');
    assert.equal(ui.state.device, 'kept-device');

    // Boat Chat opens with a one-time access link; if none can be made, the plain link opens.
    const popup = { opener: null, document: { body: {} }, location: { replace(url) { this.url = url; } }, close() {} };
    popupFactory = () => popup;
    ui.state.connection = 'connected'; ui.state.busy = false;
    ui.state.apps.items = [{ id: 'boat-chat', label: 'Boat Chat', installed: true, status: 'running', launch_port: 8781 }]; ui.state.apps.gateway = null;
    let asked = null;
    fetchImpl = async (path, options = {}) => { if (path === '/api/auth/pairing') { asked = JSON.parse(options.body); return reply(200, { code: 'ABCDE-FGHJK' }); } return reply(200, {}); };
    await ui.openBoatChat('depth');
    assert.deepEqual([asked.for, asked.admin, asked.ask], ['chat', false, true]);
    assert.equal(popup.location.url, 'http://boat.test:8781/#pair=ABCDEFGHJK&topic=depth');
    fetchImpl = async (path) => reply(path === '/api/auth/pairing' ? 500 : 200, {});
    await ui.openBoatChat();
    assert.equal(popup.location.url, 'http://boat.test:8781/');
    popupFactory = () => null;

    // A link opened on a signed-in device keeps that device and stores nothing new.
    const linked = [];
    fetchImpl = async (path, options = {}) => { if (path === '/api/auth/pair') { linked.push(JSON.parse(options.body)); return reply(200, { already_signed_in: true }); } return reply(503, { error: 'cannot read', access_mode: 'easy' }); };
    assert.equal(await ui.redeemPairing('abcde-fghjk', true), true); await tick();
    assert.equal(linked[0].from_link, true);
    assert.equal(context.localStorage.values.vesselstack_device_token, 'kept-device');
    assert.equal(ui.state.device, 'kept-device');

    // Enabling Secure app access from an easy boat says on screen that it switches to strict sign-in.
    const secure = { state: 'ready', secure: true, mode: 'docker', passphrase_set: true, addresses: [['192', '168', '50', '2'].join('.')] };
    ui.state.secureAccess.data = secure; ui.state.secureAccess.error = ''; ui.state.accessMode = 'easy';
    ui.renderSecureAccess();
    assert.match(node('#secure-access-root').innerHTML, /switches your boat to strict sign-in/);
    assert.match(node('#secure-access-root').innerHTML, /Every device, this one included, is signed out/);
    ui.state.accessMode = 'strict'; ui.renderSecureAccess();
    assert.doesNotMatch(node('#secure-access-root').innerHTML, /strict sign-in/);
    ui.state.secureAccess.data = null; ui.state.accessMode = 'easy';

    // Enabling signs this device out before the panel moves: the sign-in screen keeps the secure address.
    ui.state.secureAccess.data = { ...secure, url: 'https://boat.test:9443/', mode: 'existing' };
    node('#secure-access-passphrase').value = 'fictional-code';
    ui.state.busy = false; ui.state.device = 'kept-device';
    fetchImpl = async (path) => reply(200, path === '/api/secure-access/enable' ? { id: 'fictional', status: 'running' } : {});
    await ui.secureAccessOperation('enable');
    assert.match(node('#secure-access-root').innerHTML, /reopen the secure Control Panel/);
    fetchImpl = async (path) => path === '/api/auth/status' ? reply(200, { passphrase_set: true, access_mode: 'easy' }) : reply(401, { error: 'signed out' });
    ui.requireReauth('Your session ended.'); await tick();
    assert.equal(node('#secure-switch-note').hidden, false);
    assert.match(node('#secure-switch-note').innerHTML, /href="https:\/\/boat\.test:9443\/\?tab=settings#secure-app-access"/);
    assert.match(node('#secure-switch-note').innerHTML, /Sign in here only if the switch failed/);
    assert.equal(node('#login').hidden, false, 'signing in is still possible after a failed switch');
    ui.loginError("That boat code wasn't accepted.", 'passphrase');
    assert.equal(node('#secure-switch-note').hidden, false, 'a wrong code keeps the address on screen');
    ui.state.secureSwitchUrl = '';
    ui.requireReauth('Your session ended.'); await tick();
    assert.equal(node('#secure-switch-note').hidden, true);
    ui.state.device = 'kept-device';

    fetchImpl = async () => reply(401, { error: 'no' });
    ui.requireReauth('Your session ended.'); await tick();
    assert.equal(context.localStorage.values.vesselstack_device_token, undefined);
    fetchImpl = async () => reply(200, { passphrase_set: true });
    await ui.refreshAuthStatus();
    assert.equal(ui.state.accessMode, 'strict', 'a reply that names no mode is strict');
    assert.equal(node('#passphrase-label').textContent, 'Passphrase');
    assert.equal(node('#other-signin').open, true);
  }
  finished = true;
  {
    // ---- Connect your AI ------------------------------------------------------
    assert.match(html, /<button id="tab-ai" data-tab="ai"[^>]*>[\s\S]*?<span>Connect your AI<\/span><\/button>/);
    assert.ok(html.indexOf('class="tabs-more-menu"') < html.indexOf('id="tab-ai"'), 'the tab is in the More group');
    assert.match(html, /<section id="ai" class="tab-panel ai-connect" hidden>/);
    assert.match(html, /<input id="ai-key" type="password" autocomplete="off"/);
    assert.match(html, /billed separately from a Claude, ChatGPT or Grok subscription/);
    assert.match(html, /made-up boat data/);
    assert.match(html, /restarts Boat Chat[\s\S]*id="ai-save"/, 'the restart is announced before Save');
    for (const id of ['ai-result', 'ai-save-status', 'ai-lookups-status']) assert.match(html, new RegExp(`id="${id}"[^>]*role="status"`));
    const block = css.slice(css.indexOf('/* Connect your AI */'), css.indexOf('/* end Connect your AI */'));
    assert.ok(block.length > 100, 'the page has its own CSS block');
    assert.doesNotMatch(block, /#[0-9a-fA-F]{3,8}\b|rgba?\(|hsl/, 'existing colour variables only');

    const entry = (gateway, id, extra = {}) => ({ gateway, id, tier: 'balanced', input_price: 2, output_price: 10, price_verified: true, price_note: '', labels: [], ...extra });
    const catalog = { prices_as_of: '2026-12-23', gateways: { anthropic: { default_model: 'claude-sonnet-5-6' }, openai: { default_model: 'gpt-6.2-sol' } },
      models: [entry('anthropic', 'claude-sonnet-5-6'), entry('anthropic', 'claude-haiku-5-5', { tier: 'budget', labels: ['recommended_questions'] }),
        entry('openai', 'gpt-6.2-sol', { input_price: null, output_price: null, price_verified: false })] };
    const config = (ai = {}) => ({ sections: [], fields: [], values: {}, ai: { catalog, tools: 'off', keys_set: {}, provider: 'local', model: '', base_url: '', ollama_address: '', ...ai } });
    const calls = [];
    let testReply = { ok: true, tools_worked: true, code: '', message: 'Connected.' };
    let saveFails = false;
    let restartState = 'succeeded';
    let operationId = 100;
    let saved = config();
    const reply = async (path, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      calls.push({ path, body });
      if (path === '/api/ai/test') return ok(typeof testReply === 'function' ? await testReply() : testReply);
      if (path === '/api/config') {
        if (saveFails) return { ok: false, status: 400, json: async () => ({ error: 'Choose a model.' }) };
        const settings = body.settings;
        const ai = { ...saved.ai };
        if (settings.BOAT_CHAT_PROVIDER) Object.assign(ai, { provider: settings.BOAT_CHAT_PROVIDER, model: settings.BOAT_CHAT_MODEL });
        if (settings.ANTHROPIC_API_KEY) ai.keys_set = { anthropic: true };
        if (settings.BOAT_CHAT_AGENT_TOOLS) ai.tools = settings.BOAT_CHAT_AGENT_TOOLS;
        saved = config(ai);
        return ok({ configuration: saved, backup: '/example/backup' });
      }
      if (path === '/api/component') return ok({ id: (operationId += 1), state: restartState, label: 'restart boat-chat' });
      return new Promise(() => {}); // status polling stays out of the way
    };
    const paths = () => calls.map((item) => item.path).filter((path) => path !== '/api/status');
    const key = node('#ai-key');
    node('#s-ai-provider').querySelectorAll = () => [];
    ['BOAT_LOA_M', 'BOAT_BEAM_M'].forEach((name) => { node('#setting-' + name).closest = () => null; });
    const open = (ai) => {
      formControls.length = 0; clearBoxes.length = 0; calls.length = 0;
      ui.state.token = 'tab-token'; ui.state.busy = false; ui.state.pendingOperation = null; ui.state.ai = ui.freshAi();
      key.value = ''; saved = config(ai); ui.state.config = saved; ui.renderConfiguration(saved);
    };
    const pick = (value) => { node('#ai-gateway').value = value; node('#ai-gateway').onchange(); };
    const typeKey = (value) => { key.value = value; key.oninput(); };
    const submit = async () => { await node('#ai-form').onsubmit({ preventDefault() {} }); };
    const offered = () => !node('#ai-lookups-on').hidden;
    fetchImpl = reply; node('#apps').hidden = true; node('#backups').hidden = true;
    context.location.protocol = 'https:';

    // Model choice, price date, unverified price and the Recommended label.
    open();
    assert.equal(node('#ai-test').disabled, true, 'nothing to test before a service is chosen');
    pick('anthropic');
    const models = () => node('#ai-model-choice').children.map((option) => option.textContent).join('|');
    assert.equal(node('#ai-model-choice').value, 'claude-sonnet-5-6');
    assert.match(node('#ai-model-detail').textContent, /\$2 in and \$10 out per million tokens, as listed on 2026-12-23/);
    assert.doesNotMatch(node('#ai-model-detail').textContent, /Recommended/);
    assert.equal((models().match(/Recommended for questions/g) || []).length, 1, 'only the labelled model says Recommended');
    assert.match(node('#ai-key-label').textContent, /Claude \(Anthropic\)/);
    assert.equal(node('#ai-key-link').href, 'https://platform.claude.com/keys/api-keys');
    pick('openai');
    assert.match(node('#ai-model-detail').textContent, /Price not confirmed/);
    assert.doesNotMatch(node('#ai-model-detail').textContent, /null|\$/);
    assert.match(node('#ai-key-label').textContent, /ChatGPT models \(OpenAI\)/);
    pick('ollama');
    assert.equal(node('#ai-key-row').hidden, true);
    assert.equal(node('#ai-model-choice-row').hidden, true);
    assert.equal(node('#ai-model-other-row').hidden, false);
    pick('openai_compatible');
    assert.equal(node('#ai-address-row').hidden, false);
    assert.equal(node('#ai-key-label').textContent, '3. API key');

    // Plain HTTP on boat Wi-Fi locks the key, Test, Save and the lookup switches.
    const host = context.location.hostname;
    context.location.protocol = 'http:'; context.location.hostname = '192.0.2.10';
    open({ tools: 'read', provider: 'anthropic', model: 'claude-sonnet-5-6', keys_set: { anthropic: true } });
    assert.deepEqual([key.disabled, node('#ai-test').disabled, node('#ai-save').disabled, node('#ai-lookups-off').disabled], [true, true, true, true]);
    assert.equal(node('#ai-locked').hidden, false);
    context.location.protocol = 'https:'; context.location.hostname = host;

    // A saved key is tested without typing it, and a pasted Bearer prefix is removed.
    open({ provider: 'anthropic', model: 'claude-sonnet-5-6', keys_set: { anthropic: true } });
    assert.equal(node('#ai-test').disabled, false);
    await submit();
    assert.equal('api_key' in calls[0].body, false);
    typeKey('sk bad'); assert.equal(node('#ai-test').disabled, true);
    typeKey('  Bearer sk-example-1 '); calls.length = 0; await submit();
    assert.equal(calls[0].body.api_key, 'sk-example-1');
    assert.match(node('#ai-result').textContent, /Passed\. Connected\./);
    assert.match(node('#ai-result').textContent, /claude-sonnet-5-6/);

    // Test, Save, restart, then the offer.
    open(); pick('anthropic'); typeKey('sk-example-1');
    assert.equal(offered(), false);
    await submit();
    assert.equal(offered(), false, 'a passed test alone does not offer lookups');
    await node('#ai-save').onclick();
    assert.deepEqual(paths(), ['/api/ai/test', '/api/config', '/api/component']);
    assert.deepEqual(calls[1].body.settings, { BOAT_CHAT_PROVIDER: 'anthropic', BOAT_CHAT_MODEL: 'claude-sonnet-5-6', ANTHROPIC_API_KEY: 'sk-example-1' });
    assert.deepEqual(calls[2].body, { component: 'boat-chat', action: 'restart' });
    assert.equal(key.value, '', 'the key is cleared after Save');
    assert.equal(offered(), true);
    assert.equal(node('#ai-lookups-later').hidden, false);
    assert.equal(node('#ai-lookups-explain').hidden, false, 'what leaves the boat is explained with the offer');
    node('#ai-lookups-later').onclick();
    assert.equal(node('#ai-lookups-later').hidden, true);
    assert.equal(offered(), true, 'the switch stays after Not now');

    // Turning them on and off again are each one click, one save and one restart.
    calls.length = 0; await node('#ai-lookups-on').onclick();
    assert.deepEqual(paths(), ['/api/config', '/api/component']);
    assert.deepEqual(calls[0].body.settings, { BOAT_CHAT_AGENT_TOOLS: 'read' });
    assert.equal(node('#ai-lookups-off').hidden, false);
    assert.equal(offered(), false);
    calls.length = 0; await node('#ai-lookups-off').onclick();
    assert.deepEqual(calls[0].body.settings, { BOAT_CHAT_AGENT_TOOLS: 'off' });
    assert.equal(calls[1].path, '/api/component');
    assert.equal(node('#ai-lookups-later').hidden, true, 'turning lookups off does not ask to turn them on again');
    assert.equal(node('#ai-save-status').textContent, '', 'the earlier save message is cleared');

    // Lookups that are already on (read or propose) can be turned off without a test.
    open({ tools: 'propose' });
    assert.equal(node('#ai-lookups-off').hidden, false);
    assert.doesNotMatch(html + appSource, /BOAT_CHAT_AGENT_TOOLS: "propose"/);

    // Changing the key, the model or the service after a pass voids it.
    open(); pick('anthropic'); typeKey('sk-example-1'); await submit();
    typeKey('sk-example-2');
    assert.match(node('#ai-result').textContent, /changed/i);
    await node('#ai-save').onclick();
    assert.equal(offered(), false, 'a changed key was never tested');
    open({ keys_set: { anthropic: true, openai: true } }); pick('anthropic'); typeKey('sk-example-1');
    pick('openai');
    assert.equal(key.value, '', 'a key typed for one service is not carried to another');

    // A change while the test is running discards its result.
    open(); pick('anthropic'); typeKey('sk-example-1');
    testReply = async () => { typeKey('sk-example-9'); return { ok: true, tools_worked: true, message: 'Connected.' }; };
    await submit();
    assert.doesNotMatch(node('#ai-result').textContent, /Passed/);
    await node('#ai-save').onclick();
    assert.equal(offered(), false);
    testReply = { ok: false, tools_worked: false, code: 'auth', message: 'The service refused the key.' };
    open(); pick('anthropic'); typeKey('sk-example-1'); await submit();
    assert.match(node('#ai-result').textContent, /Test failed\. The service refused the key\./);
    await node('#ai-save').onclick();
    assert.equal(offered(), false, 'saving after a failed test offers nothing');
    testReply = { ok: true, tools_worked: true, message: 'Connected.' };

    // Leaving the tab clears a typed key, and its pass with it.
    open({ keys_set: { anthropic: true } }); pick('anthropic'); typeKey('sk-example-1'); await submit();
    ui.selectTab('maintenance');
    assert.equal(key.value, '');
    await node('#ai-save').onclick();
    assert.equal(offered(), false);

    // A failed save keeps the key and restarts nothing.
    open(); pick('anthropic'); typeKey('sk-example-1'); saveFails = true; await node('#ai-save').onclick(); saveFails = false;
    assert.deepEqual(paths(), ['/api/config']);
    assert.equal(key.value, 'sk-example-1');
    assert.match(node('#ai-save-status').textContent, /Nothing was saved/);

    // A failed restart says so, offers nothing and can be retried.
    let titleFocused = 0; node('#ai-lookups-title').focus = () => { titleFocused += 1; };
    open(); pick('anthropic'); typeKey('sk-example-1'); await submit(); restartState = 'failed'; await node('#ai-save').onclick();
    assert.match(node('#ai-save-status').textContent, /has not restarted/);
    assert.equal(node('#ai-restart').hidden, false);
    assert.equal(offered(), false);
    restartState = 'succeeded'; context.document.activeElement = context.document.body; ui.state.busy = false; ui.state.pendingOperation = null; await node('#ai-restart').onclick();
    assert.equal(node('#ai-restart').hidden, true);
    assert.equal(offered(), true);
    assert.equal(titleFocused > 0, true, 'focus moves to the offer once Boat Chat has restarted');

    // Lookups that are on do not follow the owner to a new destination unasked.
    const note = () => node('#ai-save-lookups').textContent;
    const running = { tools: 'read', provider: 'ollama', model: 'example-model', keys_set: { anthropic: true } };
    open(running);
    assert.equal(note(), '', 'the saved service keeps lookups');
    pick('anthropic');
    assert.match(note(), /also turns boat lookups off/);
    calls.length = 0; await node('#ai-save').onclick();
    assert.equal(calls[0].body.settings.BOAT_CHAT_AGENT_TOOLS, 'off');
    assert.match(node('#ai-save-status').textContent, /Boat lookups are off/);
    assert.equal(offered(), false, 'no offer without a passed test');
    open(running); pick('anthropic'); await submit(); await node('#ai-save').onclick();
    assert.equal(offered(), true, 'offered again after a passed test');
    // The same destination with another model keeps them; a new address does not.
    open({ tools: 'read', provider: 'anthropic', model: 'claude-sonnet-5-6', keys_set: { anthropic: true } });
    assert.equal(note(), '');
    calls.length = 0; await node('#ai-save').onclick();
    assert.equal('BOAT_CHAT_AGENT_TOOLS' in calls[0].body.settings, false);
    open({ tools: 'read', provider: 'openai_compatible', model: 'example-model', base_url: 'https://one.example/v1' });
    assert.equal(note(), '');
    node('#ai-base-url').value = 'https://two.example/v1'; node('#ai-base-url').oninput();
    assert.match(note(), /also turns boat lookups off/);
    // Lookups agreed for another service show as paused, and turning them on only asks the server to agree.
    open({ tools: 'read', provider: 'xai', model: 'example-model', keys_set: { xai: true }, paused: true });
    assert.match(node('#ai-lookups-state').textContent, /paused/);
    assert.equal(node('#ai-lookups-on').hidden, false);
    assert.equal(node('#ai-lookups-on').textContent, 'Turn on for this service');
    calls.length = 0; await node('#ai-lookups-on').onclick();
    assert.deepEqual({ ...calls[0].body.settings }, { BOAT_CHAT_AGENT_DESTINATION: 'confirm' });
    open({ tools: 'read', provider: 'xai', model: 'example-model', keys_set: { xai: true } });
    assert.doesNotMatch(node('#ai-lookups-state').textContent, /paused/);
    // Lookups cannot be turned on for a service that needs a key when none is saved.
    open({ tools: 'read', provider: 'xai', model: 'example-model', paused: true, key_missing: true });
    assert.equal(node('#ai-lookups-on').disabled, true);
    assert.match(node('#ai-lookups-state').textContent, /needs an API key for Grok \(xAI\), and none is saved/);
    assert.doesNotMatch(node('#ai-lookups-state').textContent, /then turn them on/);
    calls.length = 0; await node('#ai-lookups-on').onclick();
    assert.deepEqual(paths(), [], 'nothing is saved');
    assert.equal(node('#ai-lookups-off').disabled, false, 'lookups can still be turned off');
    typeKey('sk-example-1');
    assert.equal(node('#ai-lookups-on').disabled, true, 'a typed key is not a saved key');
    for (const provider of ['ollama', 'openai_compatible', 'xai']) {
      open({ tools: 'read', provider, model: 'example-model', paused: true, key_missing: false });
      assert.equal(node('#ai-lookups-on').disabled, false, `${provider} can be turned on`);
    }
    assert.match(html, /id="ai-lookups-on"[^>]*aria-describedby="ai-lookups-state"/);
    assert.match(html, /your boat's name, MMSI and call sign unless you chose to share them/);

    // Unsaved Settings edits are never thrown away by saving here.
    open(); pick('anthropic'); typeKey('sk-example-1');
    ui.state.config = { ...ui.state.config, fields: [{ key: 'BOAT_NAME', kind: 'text', label: 'Name', choices: [] }], values: { BOAT_NAME: 'Example Boat' } };
    control('BOAT_NAME', 'Another');
    await node('#ai-save').onclick();
    assert.deepEqual(paths(), []);
    assert.match(node('#ai-save-status').textContent, /unsaved changes/i);
    formControls.length = 0;

    ui.state.token = ''; ui.state.config = null; ui.state.ai = ui.freshAi();
  }

  // ------------------------------------------------ Changes (Connect your AI): approvals, undo and reset
  {
    const ui = context.__ui;
    const calls = [];
    const heater = (extra = {}) => ({
      id: 'a'.repeat(32), status: 'pending', created_at: 1800000000, expires_at: 1800000900, revision: 1, result: '',
      target_kind: 'heater', target_entity: 'switch.example_heater', name: 'Example heater', applied_at: null, undone_at: null,
      payload_sha256: 'b'.repeat(64), card_sha256: 'c'.repeat(64),
      card: { fixed: { title: 'Example heater', target_kind: 'heater', lines: ['Name: <img src=x onerror=alert(1)>'],
        attestation: 'This switch powers only an electric heater. It has its own thermostat and over-temperature cut-off. It is safe to lose power at any moment.', notice: 'fictional notice' },
        live: { reading: '50 °F', read_at: '2027-01-15T08:00:00Z' } },
      guard: { latched_at: null, on_seconds: 0, run_open: false, off_failed: false, guard_note: '' }, ...extra });
    const overview = (extra = {}) => ({
      service: { state: 'running', installed: true, enabled: true, running: true, token: 'set', health: {} },
      secure: true, token_allowed: true, passphrase_set: true, now: 1800000010, complete: true, problems: [], job: null,
      lookups: { tools: 'propose', paused: false }, proposals: [heater()], ...extra });
    let next = overview();
    let reply = { ok: true, json: async () => ({ ok: true, message: 'Applied.', record: heater({ status: 'applied' }) }) };
    let held = null;
    fetchImpl = async (path, options = {}) => {
      calls.push({ path, body: options.body ? JSON.parse(options.body) : null, method: options.method || 'GET' });
      if (path === '/api/agent/changes') return { ok: true, json: async () => next };
      if (held) await held;
      return reply;
    };
    const posts = () => calls.filter((item) => item.method === 'POST');
    ui.state.token = 'x';
    ui.resetAgentChanges();
    const pane = (id) => node(id).children;
    const found = (id, predicate) => pane(id).flatMap((child) => (child.find ? child.find(predicate) : []));
    const text = (id) => pane(id).map(allText).join(' ');
    const button = (id, label) => found(id, (el) => el.tagName === 'button' && el.textContent === label)[0];
    const box = (id) => found(id, (el) => el.tagName === 'input' && el.getAttribute('type') === 'checkbox')[0];
    const secret = (id) => found(id, (el) => el.tagName === 'input' && el.getAttribute('type') === 'password')[0];
    const tick = (on = true) => { box('#ac-pending').checked = on; box('#ac-pending').onchange(); };
    const submit = () => found('#ac-pending', (el) => el.tagName === 'form')[0].onsubmit({ preventDefault() {} });
    const load = async (value) => { next = value || next; await ui.loadAgentChanges(); };

    await load(overview());
    assert.match(text('#ac-pending'), /<img src=x onerror=alert\(1\)>/, 'service text is shown as text');
    assert.match(text('#ac-pending'), /It has its own thermostat and over-temperature cut-off/);
    assert.match(text('#ac-pending'), /50 °F/);
    let approve = button('#ac-pending', 'Approve');
    assert.equal(approve.disabled, true, 'Approve waits for the tick');
    await submit();
    assert.equal(posts().length, 0);
    tick();
    assert.equal(approve.disabled, false);
    assert.ok(secret('#ac-pending'), 'a heater asks for the passphrase');

    // A poll keeps the tick and the typed passphrase.
    secret('#ac-pending').value = 'example passphrase';
    await load(overview({ now: 1800000020 }));
    assert.equal(box('#ac-pending').checked, true);
    assert.equal(secret('#ac-pending').value, 'example passphrase');
    assert.equal(button('#ac-pending', 'Approve'), approve);

    // Two presses send one approval, with the hashes on the card, and the passphrase does not stay.
    let release; held = new Promise((resolve) => { release = resolve; });
    const first = submit();
    const second = submit();
    assert.equal(secret('#ac-pending').value, '', 'the passphrase field is cleared at once');
    assert.equal(approve.disabled, true);
    release(); held = null; await first; await second;
    assert.equal(posts().length, 1);
    assert.deepEqual(posts()[0], { path: '/api/agent/changes/approve', method: 'POST', body: { id: 'a'.repeat(32), payload_sha256: 'b'.repeat(64), card_sha256: 'c'.repeat(64), confirmation: 'APPROVE', attested: true, passphrase: 'example passphrase' } });
    assert.doesNotMatch(JSON.stringify(ui.state.agent), /example passphrase/);
    assert.match(node('#ac-status').textContent, /Applied/);

    // A changed card is shown again, unticked, and is never approved by itself.
    ui.resetAgentChanges(); await load(overview()); calls.length = 0;
    tick(); secret('#ac-pending').value = 'example passphrase';
    const changed = heater({ card_sha256: 'd'.repeat(64), revision: 2 });
    reply = { ok: false, status: 409, json: async () => ({ error: 'This proposal changed since you read it. Read it again, tick the statement again, then approve.', reason: 'changed', record: changed }) };
    next = overview({ proposals: [changed] });
    await submit();
    assert.equal(posts().length, 1, 'no retry');
    assert.equal(box('#ac-pending').checked || false, false);
    assert.equal(button('#ac-pending', 'Approve').disabled, true);
    assert.match(text('#ac-pending'), /changed since you last read it/i);
    assert.match(node('#ac-status').textContent, /Read it again/);

    // Without a secure page or a passphrase there is no approval.
    for (const [extra, why] of [[{ secure: false }, /secure Control Panel/], [{ passphrase_set: false }, /passphrase in Settings/], [{ proposals: [heater({ heater_allowed: false })] }, /This heater is not allowed\. Allow it under Allowed heaters first\./]]) {
      ui.resetAgentChanges(); await load(overview(extra)); tick();
      assert.equal(button('#ac-pending', 'Approve').disabled, true, String(why));
      assert.match(text('#ac-pending'), why);
    }
    // Another load takes no passphrase.
    const other = heater({ target_kind: 'other' });
    reply = { ok: true, json: async () => ({ ok: true, message: 'Not confirmed yet.', record: other }) };
    ui.resetAgentChanges(); await load(overview({ proposals: [other] })); calls.length = 0; tick();
    assert.equal(secret('#ac-pending'), undefined);
    await submit();
    assert.equal('passphrase' in posts()[0].body, false);
    assert.match(node('#ac-status').textContent, /Not confirmed yet/);

    // A heater that did not switch off is shown red with the breaker sentence; removal has no leave-on choice.
    const stuck = heater({ status: 'applied', applied_at: 1800000000, guard: { ...heater().guard, off_failed: true } });
    ui.resetAgentChanges(); await load(overview({ proposals: [stuck] })); calls.length = 0;
    const alarm = found('#ac-active', (el) => el.getAttribute('class') === 'ac-alarm')[0];
    assert.match(alarm.textContent, /Switch it off at the breaker\./);
    assert.equal(alarm.getAttribute('role'), 'alert');
    button('#ac-active', 'Remove automation').onclick();
    assert.equal(box('#ac-active'), undefined, 'no leave-on choice for a heater');
    assert.equal(posts().length, 0, 'removal takes a second press');
    reply = { ok: false, status: 409, json: async () => ({ error: 'The heater did not confirm off. Switch it off at the breaker.', reason: 'off_unconfirmed' }) };
    await button('#ac-active', 'Switch off and remove').onclick();
    assert.deepEqual(posts()[0].body, { id: 'a'.repeat(32), confirmation: 'UNDO' });
    assert.match(node('#ac-status').textContent, /breaker/);

    // Latched: reset needs the passphrase.
    ui.resetAgentChanges(); await load(overview({ proposals: [heater({ status: 'applied', applied_at: 1800000000, guard: { ...heater().guard, latched_at: 1800000000 } })] })); calls.length = 0;
    assert.match(text('#ac-active'), /Run limit reached/);
    reply = { ok: true, json: async () => ({ ok: true, message: 'Run limit reset.' }) };
    secret('#ac-active').value = 'example passphrase';
    const reset = found('#ac-active', (el) => el.tagName === 'form')[0].onsubmit({ preventDefault() {} });
    assert.equal(secret('#ac-active').value, '');
    await reset;
    assert.deepEqual(posts()[0], { path: '/api/agent/changes/reset-limit', method: 'POST', body: { id: 'a'.repeat(32), confirmation: 'RESET', passphrase: 'example passphrase' } });
    assert.ok(button('#ac-active', 'Remove automation'));

    // A lost heater alert appears and clears in an open panel, with no reload.
    const guarded = (guard) => overview({ proposals: [heater({ status: 'applied', applied_at: 1800000000, guard: { ...heater().guard, ...guard } })] });
    const alarms = () => found('#ac-active', (el) => el.getAttribute('class') === 'ac-alarm');
    ui.resetAgentChanges(); await load(guarded({}));
    assert.equal(alarms().length, 0);
    await load(guarded({ guard_note: 'lost' }));
    assert.match(alarms()[0].textContent, /cannot see this heater/);
    assert.match(text('#ac-active'), /State not known\. While its write service can reach Home Assistant, VesselStack tries to switch it off\. Check the heater now\./);
    assert.ok(text('#ac-active').includes(`If its relay has no power because you switched it off at the breaker, give up on the automation on the boat computer: sudo vesselstackctl agent-write forget ${'a'.repeat(32)}`));
    await load(guarded({}));
    assert.equal(alarms().length, 0);
    assert.doesNotMatch(text('#ac-active'), /State not known/);
    await load(guarded({ guard_note: 'edited' }));
    assert.match(text('#ac-active'), /changed in Home Assistant/);

    // A row from a backup says so, not that it reached its run limit.
    await load(guarded({ latched_at: 1800000000, guard_note: 'restored', restored: true }));
    assert.match(text('#ac-active'), /This came back from a backup\. VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off until you reset it\. Check the heater\./);
    assert.doesNotMatch(text('#ac-active'), /Run limit reached/);
    assert.ok(secret('#ac-active'), 'reset still takes the passphrase');
    await load(guarded({ latched_at: 1800000000, guard_note: 'run_limit', restored: false }));
    assert.match(text('#ac-active'), /Run limit reached/);

    // A changed rule that was not filed as a heater is flagged.
    await load(overview({ proposals: [heater({ target_kind: 'other', status: 'applied', result: 'needs_heater_edited' })] }));
    assert.match(text('#ac-active'), /leaves the automation and, while its write service can reach Home Assistant, tries to switch it off\. Check the switch now\./);
    await load(overview({ proposals: [heater({ target_kind: 'other', status: 'applied', result: 'needs_heater' })] }));
    assert.match(text('#ac-active'), /so VesselStack tries to switch it off and remove it while its write service can reach Home Assistant\./);
    await load(overview({ proposals: [heater({ target_kind: 'other', status: 'undoing', result: 'needs_heater', guard: { ...heater().guard, off_failed: true } })] }));
    assert.equal(alarms()[0]?.textContent, 'The heater did not confirm off. Switch it off at the breaker.');

    // Another load may be left as it is or switched off.
    ui.resetAgentChanges(); await load(overview({ proposals: [heater({ target_kind: 'other', status: 'applied', applied_at: 1800000000 })] })); calls.length = 0;
    button('#ac-active', 'Remove automation').onclick();
    box('#ac-active').checked = false;
    await button('#ac-active', 'Remove').onclick();
    assert.deepEqual(posts()[0].body, { id: 'a'.repeat(32), confirmation: 'UNDO', turn_target_off: false });

    // Heaters in states that are not finished say so, and can still be removed.
    for (const [status, words] of [['approved', /not confirmed yet/i], ['cleaning', /Removal is not confirmed/], ['undoing', /Off and removal are not confirmed/]]) {
      ui.resetAgentChanges(); await load(overview({ proposals: [heater({ status })] }));
      assert.match(text('#ac-active'), words, status);
      assert.ok(button('#ac-active', 'Remove automation'), status);
    }
    // History shows approvals and removals with their times.
    ui.resetAgentChanges(); await load(overview({ proposals: [heater({ status: 'undone', applied_at: 1800000000, undone_at: 1800000600 })] }));
    assert.match(text('#ac-history'), /Example heater.*Applied .*removed /);
    assert.equal(text('#ac-active'), '');

    // A stopped service: the last known heaters stay, with nothing to press.
    ui.resetAgentChanges(); await load(overview({ proposals: [heater({ status: 'applied', applied_at: 1800000000 })] }));
    await load(overview({ proposals: [], complete: false, service: { ...overview().service, state: 'stopped' }, problems: [{ level: 'danger', text: 'The write service is stopped. A heater it was running turns off.' }] }));
    assert.match(text('#ac-alerts'), /write service is stopped/);
    assert.match(text('#ac-active'), /Last known/);
    assert.equal(button('#ac-active', 'Remove automation').disabled, true);

    // Off: the explanation, the token and the button to turn it on. The token is sent once and cleared.
    ui.resetAgentChanges(); await load(overview({ proposals: [], service: { state: 'off', installed: true, enabled: false, running: false, token: 'missing', health: null }, lookups: { tools: 'read', paused: false } }));
    assert.equal(node('#ac-off').hidden, false);
    assert.equal(node('#ac-token-form').hidden, false);
    assert.equal(node('#ac-enable').disabled, true, 'a token is needed first');
    assert.equal(node('#ac-disable').hidden, true);
    calls.length = 0; node('#ac-token').value = 'fictional-token';
    reply = { ok: true, json: async () => ({ ok: true, message: 'Token saved.' }) };
    const saving = node('#ac-token-form').onsubmit({ preventDefault() {} });
    assert.equal(node('#ac-token').value, '');
    await saving;
    assert.deepEqual(posts(), [{ path: '/api/agent/changes/token', method: 'POST', body: { token: 'fictional-token' } }]);
    node('#ac-token').value = 'left-behind'; ui.leaveAgentChanges();
    assert.equal(node('#ac-token').value, '');
    for (const phrase of [/approve it here/i, /administrator/, /should turn off within about 4 minutes/, /own thermostat and over-temperature cut-off/, /No heater is allowed until you choose it under Allowed heaters/, /automations\.yaml/]) {
      assert.match(html.slice(html.indexOf('id="ac-off"'), html.indexOf('id="ac-enable"')), phrase, 'explained before the button');
    }
    assert.match(html, /id="ac-status"[^>]*role="status"/);
    assert.match(html, /id="ac-token" type="password" autocomplete="off"/);
    assert.match(css, /\.ac-alarm\{[^}]*var\(--red\)/);
    // A poll that only moves the run time keeps the card; a kept heater is marked and locked.
    const running = (seconds) => heater({ status: 'applied', applied_at: 1800000000, guard: { ...heater().guard, latched_at: 1800000000, on_seconds: seconds } });
    ui.resetAgentChanges(); await load(overview({ proposals: [running(600)] }));
    secret('#ac-active').value = 'half typed';
    await load(overview({ proposals: [running(900)] }));
    assert.equal(secret('#ac-active').value, 'half typed');
    assert.match(text('#ac-active'), /15 min/);
    await load(overview({ proposals: [], complete: false }));
    assert.equal(button('#ac-active', 'Remove automation').disabled, true);
    assert.equal(found('#ac-active', (el) => el.getAttribute('class') === 'ac-notice')[0].hidden, false);
    // An unconfirmed approval is announced when it resolves.
    ui.resetAgentChanges(); await load(overview({ proposals: [heater({ status: 'approved' })] }));
    await load(overview({ proposals: [heater({ status: 'applied', applied_at: 1800000000 })] }));
    assert.match(node('#ac-status').textContent, /Example heater: applied/);
    // Rejected proposals do not push an approval out of the history.
    const rejected = Array.from({ length: 12 }, (_, i) => heater({ id: String(i).padStart(32, '0'), status: 'rejected', name: 'Rejected one' }));
    ui.resetAgentChanges(); await load(overview({ proposals: [...rejected, heater({ status: 'undone', applied_at: 1800000000, undone_at: 1800000600, name: 'Old approval' })] }));
    assert.match(text('#ac-history'), /Old approval/);
    // A page reloaded during turn on still offers the Boat Chat restart.
    ui.resetAgentChanges(); await load(overview({ proposals: [], job: { number: 3, action: 'enable', running: false, ok: true, message: 'Changes are on.', restart_chat: true } }));
    assert.equal(node('#ac-restart').hidden, false);
    calls.length = 0; await node('#ac-restart').onclick();
    assert.deepEqual(posts().map((item) => item.path), ['/api/component']);
    assert.equal(node('#ac-restart').hidden, true);
    // Turning changes off takes a second press, because it removes heater automations. A finished job that
    // changed Boat Chat's mode restarts Boat Chat.
    ui.resetAgentChanges(); await load(overview({ proposals: [] })); calls.length = 0;
    node('#ac-disable').onclick();
    assert.equal(node('#ac-disable-confirm').hidden, false);
    assert.equal(posts().length, 0);
    reply = { ok: true, json: async () => ({ ok: true, job: 7, message: 'Turning changes off.' }) };
    next = overview({ proposals: [], job: { number: 7, action: 'disable', running: false, ok: true, message: 'Changes are off.', restart_chat: true } });
    ui.state.pendingOperation = null; ui.state.busy = false; ui.state.ai = ui.freshAi();  // the restart above is still running
    await node('#ac-disable-yes').onclick();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(posts().map((item) => [item.path, item.body]), [['/api/agent/changes/disable', {}], ['/api/component', { component: 'boat-chat', action: 'restart' }]]);
    assert.match(html, /id="ac-disable-confirm"[^>]*hidden[\s\S]*?removes every heater automation/);
    ui.resetAgentChanges(); ui.state.token = '';
  }

  // ------------------------------------------------ Allowed heaters
  {
    const ui = context.__ui;
    const calls = [];
    const entry = (extra = {}) => ({ entity_id: 'switch.example_heater', name: 'Example heater', allowed_at: 1800000000, allowed: true,
      changed: false, held: false, device: true, waiting: false, found: true, automation: null, ...extra });
    const statements = ['First statement.', 'Second statement.', 'Third statement.'];
    const list = (allowed = [], extra = {}) => ({ list: 'ok', max: 12, statements, statement_sha256: 'e'.repeat(64), notice: 'the safety statement', allowed, automations_known: true, ...extra });
    const overview = (extra = {}) => ({ service: { state: 'running', installed: true, enabled: true, running: true, token: 'set', health: {} },
      secure: true, allow_secure: true, token_allowed: true, passphrase_set: true, now: 1800000010, complete: true, problems: [], job: null,
      lookups: { tools: 'propose', paused: false }, proposals: [], heaters: list(), ...extra });
    const candidate = (extra = {}) => ({ entity_id: 'switch.cabin', name: 'Cabin <img src=x onerror=alert(1)>', state: 'off', allowed: false, automation: null, ...extra });
    let next = overview();
    let found = { ok: true, statements, statement_sha256: 'e'.repeat(64), notice: 'the safety statement', list: 'ok', truncated: false,
      candidates: [candidate(), candidate({ entity_id: 'switch.done', name: 'Already', allowed: true })] };
    const good = (body) => ({ ok: true, json: async () => body });
    const bad = (status, body) => ({ ok: false, status, json: async () => body });
    let reply = good({ ok: true, message: 'Cabin is allowed. You still approve each automation for it.', heater: entry() });
    fetchImpl = async (path, options = {}) => {
      calls.push({ path, body: options.body ? JSON.parse(options.body) : null, method: options.method || 'GET' });
      if (path === '/api/agent/changes') return good(next);
      if (path === '/api/agent/changes/heater-candidates') return good(found);
      return reply;
    };
    const posts = () => calls.filter((item) => item.method === 'POST');
    ui.state.token = 'x';
    const load = async (value) => { next = value || next; await ui.loadAgentChanges(); };
    const start = async (value) => { ui.resetAgentChanges(); await load(value); calls.length = 0; };
    const under = (id, predicate) => node(id).children.flatMap((child) => (child.find ? child.find(predicate) : []));
    const text = (id) => node(id).children.map(allText).join(' ');
    const onScreen = (element) => (element.hidden ? [] : [element, ...(element.children || []).flatMap(onScreen)]);
    const press = (label) => node('#ah-list').children.flatMap(onScreen).filter((el) => el.tagName === 'button' && el.textContent === label).at(-1);
    const ticks = () => under('#ah-statements', (el) => el.tagName === 'input');
    const tickAll = () => ticks().forEach((box) => { box.checked = true; box.onchange(); });
    const secret = () => under('#ah-secret', (el) => el.tagName === 'input')[0];
    const submit = () => node('#ah-form').onsubmit({ preventDefault() {} });
    const choose = (value) => { node('#ah-switch').value = value; node('#ah-switch').onchange(); };

    await start(overview());
    assert.equal(node('#ac-heaters').hidden, false);
    assert.equal(node('#ah-empty').hidden, false);
    assert.equal(node('#ah-secure').hidden, true);
    assert.equal(node('#ah-add').disabled, false);

    // Without a secure connection it is explained before any form is filled in.
    for (const [mode, note] of [['strict', false], ['easy', true]]) {
      ui.state.accessMode = mode;
      await start(overview({ allow_secure: false }));
      assert.equal(node('#ah-add').disabled, true);
      assert.equal(node('#ah-secure').hidden, false);
      assert.match(node('#ah-secure').textContent, /needs a secure connection\. Use Secure app access, or the Control Panel on the boat computer itself\./);
      assert.equal(/switches this boat to strict sign-in/.test(node('#ah-secure').textContent), note, mode);
      await node('#ah-add').onclick();
      assert.equal(calls.length, 0, 'nothing is fetched');
    }
    await start(overview({ passphrase_set: false }));
    assert.match(node('#ah-secure').textContent, /Set a boat code/);
    ui.state.accessMode = 'strict';

    // The form: names as text, three ticks, and a poll leaves it alone.
    await start(overview());
    await node('#ah-add').onclick();
    assert.equal(node('#ah-form').hidden, false);
    assert.deepEqual(node('#ah-switch').children.map((option) => option.getAttribute('value')), ['', 'switch.cabin'], 'an allowed switch is not offered');
    assert.match(text('#ah-switch'), /<img src=x onerror=alert\(1\)>/);
    assert.equal(node('#ah-notice').textContent, 'the safety statement');
    assert.equal(ticks().length, 3);
    assert.equal(secret().getAttribute('type'), 'password');
    assert.equal(node('#ah-submit').disabled, true);
    assert.match(node('#ah-why').textContent, /Choose a switch/);
    choose('switch.cabin');
    assert.match(node('#ah-why').textContent, /Tick all three statements first\./);
    ticks().slice(0, 2).forEach((box) => { box.checked = true; box.onchange(); });
    assert.equal(node('#ah-submit').disabled, true, 'two ticks are not enough');
    await submit();
    assert.equal(posts().length, 0);
    tickAll();
    assert.equal(node('#ah-submit').disabled, false);
    const boxes = ticks();
    const field = secret();
    field.value = 'example passphrase';
    await load(overview({ now: 1800000020 }));
    assert.equal(ticks()[0], boxes[0], 'the form was not rebuilt');
    assert.equal(boxes.every((box) => box.checked), true);
    assert.equal(secret(), field);
    assert.equal(field.value, 'example passphrase');
    assert.equal(node('#ah-switch').value, 'switch.cabin');

    // Changed statements are shown again, unticked.
    const changed = ['First statement.', 'Second statement, reworded.', 'Third statement.'];
    await load(overview({ heaters: list([], { statements: changed, statement_sha256: 'f'.repeat(64) }) }));
    assert.match(text('#ah-statements'), /reworded/);
    assert.equal(ticks().some((box) => box.checked), false);
    assert.equal(node('#ah-submit').disabled, true);

    // Sent once, exactly, and the secret does not stay.
    await start(overview()); await node('#ah-add').onclick(); choose('switch.cabin'); tickAll();
    secret().value = 'example passphrase';
    calls.length = 0;
    const typed = secret();
    const first = submit();
    const second = submit();
    assert.equal(typed.value, '');
    await first; await second;
    assert.deepEqual(posts(), [{ path: '/api/agent/changes/allow-heater', method: 'POST', body: { entity_id: 'switch.cabin', name: candidate().name, statement_sha256: 'e'.repeat(64), attested: true, confirmation: 'ALLOW', passphrase: 'example passphrase' } }]);
    assert.doesNotMatch(JSON.stringify(ui.state.agent), /example passphrase/);
    assert.equal(node('#ah-form').hidden, true);
    assert.match(node('#ah-status').textContent, /is allowed/);
    assert.equal(under('#ah-secret', () => true).length, 0);

    // A refusal keeps the form, with the secret cleared; leaving clears it too.
    await node('#ah-add').onclick(); choose('switch.cabin'); tickAll(); secret().value = 'wrong';
    reply = bad(403, { error: 'Check your Control Panel passphrase and try again.' });
    await submit();
    assert.equal(node('#ah-form').hidden, false);
    assert.equal(secret().value, '');
    assert.match(text('#ah-alert'), /Check your Control Panel passphrase/);
    const left = secret(); left.value = 'left behind';
    ui.leaveAgentChanges();
    assert.equal(left.value, '');
    assert.equal(node('#ah-form').hidden, true);

    // Cancel clears it.
    await start(overview()); await node('#ah-add').onclick(); secret().value = 'typed';
    const cancelled = secret(); node('#ah-cancel').onclick();
    assert.equal(cancelled.value, '');
    assert.equal(node('#ah-form').hidden, true);

    // An existing automation on the chosen switch, known or not.
    found = { ...found, candidates: [candidate({ automation: { id: 'a', name: 'Cabin below 40', status: 'applied' } }), candidate({ entity_id: 'switch.other', name: 'Other' })] };
    await start(overview()); await node('#ah-add').onclick();
    choose('switch.cabin');
    assert.equal(node('#ah-existing').textContent, 'An approved automation for this switch exists: Cabin below 40. It can run again when you allow the heater.');
    choose('switch.other');
    assert.equal(node('#ah-existing').hidden, true);
    await load(overview({ heaters: list([], { automations_known: false }) }));
    assert.match(node('#ah-existing').textContent, /cannot tell whether an automation exists/);

    // One known to have been changed in Home Assistant is not passed off as what was approved.
    const linkedRow = (extra) => ({ id: 'a', status: 'applied', created_at: 1800000000, expires_at: 1800000900, target_kind: 'heater', target_entity: 'switch.cabin', name: 'Cabin below 40',
      payload_sha256: 'b'.repeat(64), card_sha256: 'c'.repeat(64), card: { fixed: { lines: [] }, live: {} }, guard: {}, result: '', ...extra });
    for (const [extra, edited] of [[{}, false], [{ result: 'edited' }, true], [{ guard: { guard_note: 'edited' } }, true]]) {
      await start(overview({ proposals: [linkedRow(extra)] })); await node('#ah-add').onclick(); choose('switch.cabin');
      assert.equal(node('#ah-existing').textContent.endsWith('It was changed in Home Assistant. Check it there first.'), edited, JSON.stringify(extra));
    }

    // May be allowed all the same: stopping is offered although it is not listed.
    for (const [body, keeps] of [[{ error: 'could not be confirmed saved', reason: 'precondition', maybe_allowed: true }, 'unsaved'], [{ error: 'did not answer', reason: 'unknown', maybe_allowed: true }, 'ok']]) {
      found = { ...found, candidates: [candidate({ name: 'Cabin' })] };
      await start(overview()); await node('#ah-add').onclick(); choose('switch.cabin'); tickAll(); secret().value = 'x';
      next = overview({ heaters: list([], { list: keeps }) });
      reply = bad(502, body);
      await submit();
      assert.equal(node('#ah-form').hidden, true);
      assert.match(text('#ah-list'), /Cabin \(switch\.cabin\)\.\s*It may still be allowed/);
      assert.ok(press('Stop allowing'));
    }
    await load(overview());
    assert.match(text('#ah-list'), /may still be allowed/, 'an unanswered allow can still take effect');
    await load(overview({ heaters: list([entry({ entity_id: 'switch.cabin', name: 'Cabin' })]) }));
    assert.doesNotMatch(text('#ah-list'), /may still be allowed/);

    // Entries say what state they are in.
    await start(overview({ heaters: list([entry({ name: '<b>Aft</b>' })]) }));
    assert.match(text('#ah-list'), /<b>Aft<\/b> \(switch\.example_heater\)\. Allowed /);
    assert.equal(node('#ah-empty').hidden, true);
    for (const [extra, words] of [
      [{ waiting: true }, /Allowed, but not confirmed yet\. It will not run until Home Assistant confirms the device, which VesselStack checks at least every 15 minutes\./],
      [{ found: false }, /Home Assistant has no switch with this id now\./],
      [{ device: false }, /reports no device for this switch/]]) {
      await start(overview({ heaters: list([entry(extra)]) }));
      assert.match(text('#ah-list'), words);
      if (extra.allowed === false) assert.doesNotMatch(text('#ah-list'), /Allowed \w/);
      assert.ok(press('Stop allowing'), 'every entry can be stopped');
    }

    // A changed or held heater: what VesselStack does depends on whether an automation is known to exist.
    const linked = { id: 'a'.repeat(32), name: 'Cabin below 40', status: 'applied', result: '' };
    const tries = 'VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off.';
    const nothing = 'VesselStack permits no automation to run it. VesselStack is not switching it off.';
    const said = (extra, known) => start(overview({ heaters: list([entry({ allowed: false, ...extra })], { automations_known: known }) })).then(() => text('#ah-list'));
    for (const [extra, head, tail] of [
      [{ changed: true }, 'Home Assistant now reports a different device for this switch. It is no longer allowed.', ' Check what it powers, then allow it again.'],
      [{ held: true }, 'Home Assistant did not confirm this is the same device.', '']]) {
      for (const [automation, known, middle] of [[linked, true, ` ${tries}`], [linked, false, ` ${tries}`], [null, true, ` ${nothing}`], [null, false, '']]) {
        const shown = await said({ ...extra, automation }, known);
        assert.ok(shown.includes(`${head}${middle}${tail}`), shown);
        if (!middle) assert.doesNotMatch(shown, /switching it off|switch it off\.|permits no automation/);
        assert.doesNotMatch(shown, /keeps it off|keeps the heater off|stays off|held off|Allowed \w/);
      }
    }

    // While a stop is running it says so, in the polite live region.
    await start(overview({ heaters: list([entry()]) }));
    press('Stop allowing').onclick();
    let answer;
    reply = new Promise((resolve) => { answer = resolve; });
    const stopping = press('Stop allowing').onclick();
    assert.equal(node('#ah-status').textContent, 'Stopping. This can take up to a minute.');
    assert.equal(node('#ah-alert').children.length, 0);
    answer(good({ ok: true, outcome: 'none', saved: true, list: null, message: 'Example heater is no longer allowed.' }));
    await stopping;
    assert.equal(node('#ah-status').textContent, 'Example heater is no longer allowed.');

    // The words do not outlast an error, an ended session or a reset.
    for (const [ending, alerts] of [['error', 1], ['401', 0], ['reset', 0]]) {
      await start(overview({ heaters: list([entry()]) }));
      press('Stop allowing').onclick();
      let finish;
      reply = new Promise((resolve) => { finish = resolve; });
      const pending = press('Stop allowing').onclick();
      assert.equal(node('#ah-status').textContent, 'Stopping. This can take up to a minute.');
      if (ending === 'reset') {
        ui.resetAgentChanges();
        assert.equal(node('#ah-status').textContent, '', ending);
      }
      finish(ending === 'reset' ? good({ ok: true, outcome: 'none', saved: true, list: null, message: 'Late.' })
        : bad(ending === '401' ? 401 : 502, { error: 'Refused.', reason: 'x' }));
      await pending;
      assert.equal(node('#ah-status').textContent, '', ending);
      assert.equal(node('#ah-alert').children.length, alerts, ending);
      if (ending === '401') ui.state.token = 'token';
    }

    // Stopping is one confirmed press, with no passphrase.
    const automation = { id: 'a'.repeat(32), name: 'Cabin below 40', status: 'applied' };
    for (const [heaters, question, yes] of [
      [list([entry({ automation })]), /This switches Example heater off, removes its automation and stops allowing it\./, 'Switch off and stop allowing'],
      [list([entry()]), /Boat Chat can no longer propose an automation for Example heater\./, 'Stop allowing'],
      [list([entry()], { automations_known: false }), /cannot tell whether Example heater has an automation/, 'Switch off and stop allowing']]) {
      await start(overview({ heaters }));
      press('Stop allowing').onclick();
      assert.match(text('#ah-list'), question);
      assert.equal(posts().length, 0, 'a second press is needed');
      assert.ok(press('Keep it allowed'));
      await load(overview({ heaters, now: 1800000030 }));
      assert.ok(press('Keep it allowed'), 'a poll keeps the question');
      reply = good({ ok: true, outcome: 'none', saved: true, list: null, message: 'Example heater is no longer allowed.' });
      await press(yes).onclick();
      assert.deepEqual(posts(), [{ path: '/api/agent/changes/disallow-heater', method: 'POST', body: { entity_id: 'switch.example_heater', confirmation: 'STOP' } }]);
      assert.equal(node('#ah-status').textContent, 'Example heater is no longer allowed.');
      assert.equal(node('#ah-alert').children.length, 0);
    }

    // A result the owner has to act on is an alert, and an unsaved stop can be sent again.
    await start(overview({ heaters: list([entry()]) }));
    press('Stop allowing').onclick();
    next = overview({ heaters: list([], { list: 'unsaved' }) });
    reply = good({ ok: true, outcome: 'off_unconfirmed', saved: false, list: 'unsaved', message: 'Switch it off at the breaker. Not saved.' });
    await press('Stop allowing').onclick();
    assert.match(text('#ah-alert'), /breaker/);
    assert.match(text('#ah-list'), /may still be allowed/);
    assert.ok(press('Stop allowing'));
    await load(overview());
    assert.equal(text('#ah-list'), '', 'saved on a later try');
    await start(overview({ heaters: list([entry()]) }));
    press('Stop allowing').onclick();
    next = overview({ heaters: list([], { list: 'error' }) });
    reply = good({ ok: true, outcome: 'none', saved: false, list: 'error', message: 'Example heater is no longer allowed.' });
    await press('Stop allowing').onclick();
    assert.equal(text('#ah-list'), '', 'an unreadable list allows nothing');

    // A list that cannot be read hides nothing else; the last one is kept and marked.
    await start(overview({ heaters: list([entry()]) }));
    await load(overview({ heaters: null }));
    assert.match(node('#ah-unavailable').textContent, /last one read/);
    assert.match(text('#ah-list'), /Example heater/);
    await start(overview({ heaters: null }));
    assert.equal(node('#ah-empty').hidden, true, 'not read is not none');
    assert.equal(node('#ah-add').disabled, true);
    await load(overview({ service: { ...overview().service, state: 'off' }, heaters: null }));
    assert.equal(node('#ac-heaters').hidden, true);

    // Cards for a heater that is not allowed.
    const row = { id: 'a'.repeat(32), status: 'applied', created_at: 1800000000, expires_at: 1800000900, target_kind: 'heater', target_entity: 'switch.example_heater', name: 'Held', applied_at: 1800000000,
      payload_sha256: 'b'.repeat(64), card_sha256: 'c'.repeat(64), card: { fixed: { lines: [] }, live: {} }, guard: {}, heater_allowed: false };
    await start(overview({ proposals: [row] }));
    assert.match(text('#ac-active'), /This heater is not allowed\. VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off\. Check the heater\. Allow it under Allowed heaters, or remove this automation\./);
    await load(overview({ proposals: [{ ...row, heater_allowed: true }] }));
    assert.doesNotMatch(text('#ac-active'), /not allowed/);
    // Held does not mean off: edited, unconfirmed and unseen heaters are to be checked, and none "runs".
    for (const [extra, words, alarm] of [
      [{ result: 'edited' }, /changed in Home Assistant\. Check the heater now\. Delete the automation in Home Assistant, then remove it here\./],
      [{ guard: { off_failed: true } }, /This heater is not allowed\. Check the heater now\./, /Switch it off at the breaker/],
      [{ guard: { guard_note: 'lost' } }, /This heater is not allowed\. Check the heater now\./, /cannot see this heater/]]) {
      await start(overview({ proposals: [{ ...row, ...extra }] }));
      assert.match(text('#ac-active'), words);
      assert.doesNotMatch(text('#ac-active'), /keeps it off|stays off|held off|Running in Home Assistant/);
      if (alarm) assert.match(text('#ac-active'), alarm);
    }
    await start(overview({ proposals: [row] }));
    assert.match(text('#ac-active'), /installed in Home Assistant, but this heater is not permitted to run/);
    assert.doesNotMatch(text('#ac-active'), /Running in Home Assistant/);

    // No reply from the boat computer is not a failure: both ways the result is unknown.
    const dropped = () => Promise.reject(new TypeError('Failed to fetch'));
    for (const broken of [dropped, () => bad(502, {}), () => ({ ok: true, json: async () => null })]) {
      const normal = fetchImpl;
      found = { ...found, candidates: [candidate({ name: 'Cabin' })] };
      await start(overview()); await node('#ah-add').onclick(); choose('switch.cabin'); tickAll(); secret().value = 'x';
      fetchImpl = async (path, options) => (path.endsWith('/allow-heater') ? broken() : normal(path, options));
      await submit();
      assert.match(text('#ah-alert'), /not known whether the heater is allowed/);
      assert.equal(node('#ah-form').hidden, true);
      assert.match(text('#ah-list'), /may still be allowed/);
      assert.ok(press('Stop allowing'));
      fetchImpl = normal;
      await start(overview({ heaters: list([entry()]) }));
      press('Stop allowing').onclick();
      next = overview();  // by the next read it has gone from the list
      fetchImpl = async (path, options) => (path.endsWith('/disallow-heater') ? broken() : normal(path, options));
      await press('Stop allowing').onclick();
      assert.match(text('#ah-alert'), /not known whether the heater is still allowed\..*Check the heater now\./);
      fetchImpl = normal;
    }
    // The boat computer unreachable altogether: stopping is still offered for what was asked to be allowed.
    found = { ...found, candidates: [candidate({ name: 'Cabin' })] };
    await start(overview()); await node('#ah-add').onclick(); choose('switch.cabin'); tickAll();
    const normal = fetchImpl;
    fetchImpl = dropped;
    await submit();
    assert.ok(press('Stop allowing'));
    fetchImpl = normal;

    // A poll that rebuilds a card leaves the keyboard on the same button.
    await start(overview({ heaters: list([entry({ waiting: true })]) }));
    press('Stop allowing').onclick();
    const before = press('Keep it allowed');
    context.document.activeElement = before;
    let focusedNode = null;
    const create = context.document.createElement;
    context.document.createElement = (tag) => { const made = create(tag); made.focus = () => { focusedNode = made; }; return made; };
    await load(overview({ heaters: list([entry()]) }));
    context.document.createElement = create;
    context.document.activeElement = { dataset: {} };
    assert.notEqual(press('Keep it allowed'), before, 'the card was rebuilt');
    assert.equal(focusedNode, press('Keep it allowed'));
    assert.doesNotMatch(appSource + html, /LIMITED_LOADS|limited_loads|Heater approvals are off/);
    assert.doesNotMatch(appSource + html, /VesselStack keeps it off|keeps the heater off|keeps every heater off|heaters? (it runs )?(turns off and )?stays? off|held off|so it stays off/i);
    assert.match(html, /id="ah-status"[^>]*role="status"/);
    assert.match(html, /id="ah-alert" role="alert"/);
    assert.match(html, /<label for="ah-switch">Switch<\/label>/);
    ui.resetAgentChanges(); ui.state.token = '';
  }

  // ---- Connect your AI: Your own AI app.  Every name, address and key here is fictional.
  {
    const ui = context.__ui;
    const KEY = `vsmcp_a1b2c3d4_${'k'.repeat(43)}`;
    const address = 'https://boat.tailnet-example.ts.net:8791/mcp';
    const app = (extra = {}) => ({ id: 'a1b2c3d4', name: 'laptop', status: 'active', created: 1798000000, expires: 1805776000, last_used: null, ...extra });
    const view = (extra = {}) => ({ available: true, problem: null, mode: 'read', lookups: 'read', effective: 'read', service: 'active', published: true, local: false, address, clients: [app()], secure: true, allow_secure: true, passphrase_set: true, job: null, ...extra });
    let current = view();
    let reply = () => ok({ ok: true, client: app(), token: KEY });
    const posts = [];
    const before = fetchImpl;
    fetchImpl = async (path, options = {}) => {
      if (path === '/api/agent/mcp') return ok(current);
      if (path.startsWith('/api/agent/mcp/')) { posts.push({ path, body: JSON.parse(options.body) }); return reply(); }
      return ok({});
    };
    const show = async (extra) => { current = view(extra); await ui.loadOwnAi(); };
    const text = (id) => node(id).textContent;
    const add = async () => {
      node('#am-name').value = 'laptop'; node('#am-days').value = '30'; node('#am-pass').value = 'example passphrase words';
      await ui.ownAdd({ preventDefault() {} });
    };
    ui.state.token = 'example'; ui.state.accessMode = 'strict'; ui.resetOwnAi();

    await show();
    assert.equal(text('#am-state'), 'On, read only.');
    assert.match(text('#am-address'), /tailnet/);
    assert.match(text('#am-lookups'), /read only.*tick the box below/);
    assert.equal(node('#am-locked').hidden, true);
    assert.equal(node('#am-form').hidden, false);
    assert.equal(node('#am-read').attrs['aria-pressed'], 'true');
    assert.match(node('#am-list').children[0].textContent, /laptop.*Never used/);

    await show({ mode: 'off', lookups: 'off', clients: [] });
    assert.match(text('#am-state'), /^Off\./);
    assert.match(text('#am-lookups'), /Boat lookups is off/);
    assert.equal(node('#am-form').hidden, true);
    assert.equal(node('#am-empty').hidden, false);
    assert.equal(node('#am-remove-all').hidden, true);

    await show({ mode: 'propose', lookups: 'propose', service: 'failed', problem: '<b>not html</b>' });
    assert.match(text('#am-state'), /may propose changes.*not running/);
    assert.equal(node('#am-lookups').hidden, true);
    assert.equal(text('#am-problem'), '<b>not html</b>');

    await show({ allow_secure: false });
    assert.match(text('#am-locked'), /secure connection.*sudo vesselstackctl agent client add NAME/);
    assert.equal(node('#am-form').hidden, true);
    assert.equal(node('#am-read').disabled, true);
    assert.equal(node('#am-off').disabled, false, 'turning off stays possible');

    await show({ allow_secure: false, mode: 'off' });
    assert.match(text('#am-locked'), /sudo vesselstackctl agent-mcp enable$/);

    await show({ passphrase_set: false });
    assert.match(text('#am-locked'), /Set a Control Panel passphrase/);
    await show({ secure: false, allow_secure: false });
    assert.equal(node('#am-off').disabled, true);

    await show({ clients: [app({ status: 'expired' }), app({ id: 'b1b2c3d4', name: 'gone', status: 'revoked' })] });
    assert.equal(node('#am-list').children.length, 1, 'removed apps are not listed');
    assert.match(node('#am-list').children[0].textContent, /Expired/);
    await show({ clients: null });
    assert.match(text('#am-empty'), /could not be read/);
    assert.equal(node('#am-remove-all').hidden, false, 'a damaged list can still be replaced');

    await show({ available: false, problem: 'Update VesselStack.', mode: null, clients: null, address: null });
    assert.equal(text('#am-state'), 'Update VesselStack.');
    assert.equal(node('#am-form').hidden, true);

    // The key is shown once, as text, with commands that name the variable and not the key.
    await show();
    await add();
    assert.deepEqual(posts.at(-1).body, { name: 'laptop', days: 30, passphrase: 'example passphrase words' });
    assert.equal(node('#am-pass').value, '');
    assert.equal(node('#am-new').hidden, false);
    assert.equal(text('#am-key'), KEY);
    assert.equal(text('#am-claude'), `claude mcp add --transport http --scope user vesselstack ${address} --header 'Authorization: Bearer \${VESSELSTACK_MCP_TOKEN}'`);
    assert.equal(text('#am-codex'), `codex mcp add vesselstack --url ${address} --bearer-token-env-var VESSELSTACK_MCP_TOKEN`);
    assert.equal(node('#am-key').innerHTML, '', 'never inserted as HTML');
    assert.doesNotMatch(JSON.stringify(ui.state), /vsmcp_/);
    assert.doesNotMatch(JSON.stringify(context.localStorage.values), /vsmcp_/);
    await ui.loadOwnAi();
    assert.equal(text('#am-key'), KEY, 'a poll leaves it in place');
    await ui.ownCopy('#am-key');
    assert.match(text('#am-copied'), /copy it yourself|Copied/);

    ui.leaveOwnAi();
    assert.equal(text('#am-key'), '');
    assert.equal(text('#am-claude'), '');
    assert.equal(node('#am-new').hidden, true);

    await show({ mode: 'propose', address: 'http://127.0.0.1:8791/mcp', local: true, published: false });
    await add();
    assert.equal(node('#am-local').hidden, false);
    ui.selectTab('home');
    assert.equal(text('#am-key'), '', 'changing page clears the key');
    await show({ address: null });
    await add();
    assert.equal(node('#am-steps').hidden, true);
    assert.equal(text('#am-claude'), '');
    ui.resetOwnAi();
    assert.equal(text('#am-key'), '', 'signing out clears the key');

    // Leaving before the reply arrives: nothing is shown, and the owner is told.
    await show();
    let release;
    reply = () => new Promise((resolve) => { release = () => resolve(ok({ ok: true, client: app(), token: KEY })); });
    const pending = add();
    ui.leaveOwnAi();
    release();
    await pending;
    assert.equal(text('#am-key'), '');
    assert.match(text('#am-warning'), /made for laptop but not shown/);

    // A lost or unreadable reply: a key may exist.  A plain refusal does not say so.
    for (const lost of [() => { throw new TypeError('Failed to fetch'); },
      () => ({ ok: false, status: 502, json: async () => ({ error: 'x', reason: 'maybe_added' }) }),
      () => ({ ok: true, json: async () => { throw new Error('cut off'); } }),
      () => ({ ok: false, status: 500, json: async () => null })]) {
      reply = async () => lost();
      await show(); await add();
      assert.equal(node('#am-warning').hidden, false);
      assert.match(text('#am-warning'), /A key may exist/);
      assert.equal(text('#am-key'), '');
    }
    reply = async () => ({ ok: false, status: 409, json: async () => ({ error: 'An app with that name is already connected. Nothing was changed.', reason: 'refused' }) });
    await add();
    assert.equal(node('#am-warning').hidden, true);
    assert.match(text('#am-status'), /already connected/);

    // Turning off needs no passphrase; turning on does, and clears the box.
    reply = async () => ok({ ok: true, message: 'Changing Your own AI app.', job: 3 });
    await show();
    posts.length = 0;
    await ui.ownSwitch('propose');
    assert.equal(posts.length, 0);
    assert.match(text('#am-status'), /passphrase first/);
    node('#am-switch-pass').value = 'example passphrase words';
    await ui.ownSwitch('propose');
    assert.deepEqual(posts.at(-1), { path: '/api/agent/mcp/switch', body: { mode: 'propose', passphrase: 'example passphrase words' } });
    assert.equal(node('#am-switch-pass').value, '');
    await show({ job: { number: 3, mode: 'propose', running: true, ok: null, message: '' } });
    assert.match(text('#am-state'), /Turning it on/);
    assert.equal(node('#am-off').disabled, true);
    // Removing does not wait for the switch job.
    assert.equal(node('#am-remove-all').disabled, false);
    assert.equal(node('#am-remove-yes').disabled, false);
    const row = node('#am-list').children[0].find((element) => element.tagName === 'button')[0];
    assert.notEqual(row.disabled, true);
    const sent = posts.length;
    reply = async () => ok({ ok: true, message: 'Removed.' });
    await row.onclick();
    assert.deepEqual(posts.slice(sent), [{ path: '/api/agent/mcp/revoke', body: { id: 'a1b2c3d4' } }]);
    await show({ mode: 'propose', job: { number: 3, mode: 'propose', running: false, ok: true, message: 'Your own AI app is on and may propose changes.' } });
    assert.match(text('#am-status'), /may propose changes/);
    await ui.ownSwitch('off');
    assert.deepEqual(posts.at(-1).body, { mode: 'off' });
    await ui.ownRevoke({ all: true });
    assert.deepEqual(posts.at(-1), { path: '/api/agent/mcp/revoke', body: { all: true } });

    // Removing another app keeps the new key on screen; removing its own clears it.
    reply = () => ok({ ok: true, client: app(), token: KEY });
    await show(); await add();
    reply = async () => ok({ ok: true, message: 'Removed.' });
    await ui.ownRevoke({ id: 'ffffffff' });
    assert.equal(text('#am-key'), KEY);
    await ui.ownRevoke({ id: 'a1b2c3d4' });
    assert.equal(text('#am-key'), '');
    // A session that ends while the key is showing takes it out of the page.
    reply = () => ok({ ok: true, client: app(), token: KEY });
    await add();
    assert.equal(text('#am-key'), KEY);
    const answering = fetchImpl;
    fetchImpl = async (path) => (path === '/api/agent/mcp' ? { ok: false, status: 401, json: async () => ({ error: 'Sign in' }) } : ok({}));
    await ui.loadOwnAi();
    assert.equal(text('#am-key'), '');
    assert.equal(text('#am-claude'), '');
    assert.equal(node('#am-new').hidden, true);
    assert.equal(node('#am-pass').value, '');
    assert.equal(node('#am-switch-pass').value, '');
    fetchImpl = answering; ui.state.token = 'example';

    // A key that arrives after the session ended is never shown; the owner is only told one may exist.
    await show();
    node('#am-switch-pass').value = 'typed but not sent';
    reply = () => new Promise((resolve) => { release = () => resolve(ok({ ok: true, client: app(), token: KEY })); });
    const late = add();
    fetchImpl = async (path, options) => (path === '/api/agent/mcp' ? { ok: false, status: 401, json: async () => ({ error: 'Sign in' }) } : answering(path, options));
    await ui.loadOwnAi();
    assert.equal(node('#am-switch-pass').value, '');
    release();
    await late;
    assert.equal(text('#am-key'), '');
    assert.equal(text('#am-claude'), '');
    assert.match(text('#am-warning'), /A key may exist/);
    fetchImpl = answering; ui.state.token = 'example';

    assert.match(html.slice(html.indexOf('id="am-title"'), html.indexOf('id="am-state"')),
      /Your boat's name, MMSI and call sign can go too if you turned on identity sharing\./);

    // Unknown state: Turn off and Remove all apps are shown and can be used.
    const section = html.slice(html.indexOf('id="am-title"'), html.indexOf('id="am-form"'));
    assert.match(section, /<div id="am-controls">/);
    assert.match(section, /<button type="button" id="am-off" aria-pressed="false">Turn off<\/button>/);
    assert.match(section, /<button type="button" id="am-remove-all" class="danger">Remove all apps<\/button>/);
    assert.ok(section.indexOf('id="am-off"') < section.indexOf('id="am-remove-all"'), 'keyboard order');
    const usable = (why) => {
      for (const id of ['#am-off', '#am-remove-all', '#am-remove-yes']) {
        assert.equal(Boolean(node(id).hidden), false, `${why}: ${id} is shown`);
        assert.equal(Boolean(node(id).disabled), false, `${why}: ${id} can be used`);
      }
      assert.equal(Boolean(node('#am-controls').hidden), false, why);
      for (const mode of ['off', 'read', 'propose']) assert.equal(node(`#am-${mode}`).attrs['aria-pressed'], 'false', why);
    };
    const answered = fetchImpl;
    const failing = (error) => async (path, options) => { if (path === '/api/agent/mcp') throw error; return answered(path, options); };
    await show({ mode: 'off', clients: [], secure: false });  // hides Remove all and disables both
    ui.resetOwnAi();
    let answer;
    fetchImpl = async (path, options) => (path === '/api/agent/mcp' ? new Promise((resolve) => { answer = resolve; }) : answered(path, options));
    const first = ui.loadOwnAi();
    usable('first request not answered yet');
    for (const id of ['#am-read', '#am-propose', '#am-switch-pass-row']) assert.equal(node(id).hidden, true);
    answer({ ok: false, status: 500, json: async () => ({ error: 'x' }) });
    await first;
    usable('first request failed');
    for (const error of [new TypeError('Failed to fetch'), Object.assign(new Error('timed out'), { name: 'AbortError' })]) {
      ui.resetOwnAi();
      fetchImpl = failing(error);
      await ui.loadOwnAi();
      usable(error.name);
      assert.match(text('#am-state'), /could not be checked/);
    }
    fetchImpl = answered;
    await show({ available: false, problem: 'Update VesselStack.', mode: null, clients: null, address: null });
    usable('the state could not be read');
    assert.equal(node('#am-read').hidden, true);
    await show({ clients: [], job: { number: 9, mode: 'read', running: true, ok: null, message: '' } });
    assert.equal(node('#am-read').hidden, false);
    assert.equal(node('#am-remove-all').hidden, true);
    fetchImpl = failing(new TypeError('Failed to fetch'));
    await ui.loadOwnAi();
    usable('a later request failed');
    fetchImpl = answered;
    reply = async () => ok({ ok: true, message: 'Done.' });
    const count = posts.length;
    await ui.ownSwitch('off');
    await ui.ownRevoke({ all: true });
    assert.deepEqual(posts.slice(count).map((post) => post.body), [{ mode: 'off' }, { all: true }]);

    // Boat lookups: a separate box, unticked, only while lookups are too low.
    ui.resetOwnAi();
    reply = async () => ok({ ok: true, message: 'Changing Your own AI app.', job: 4 });
    await show({ mode: 'off', lookups: 'off', clients: [] });
    assert.equal(node('#am-with-lookups-row').hidden, false);
    assert.equal(Boolean(node('#am-with-lookups').checked), false);
    node('#am-with-lookups').checked = true;
    node('#am-switch-pass').value = 'example passphrase words';
    await ui.ownSwitch('read');
    assert.equal(posts.at(-1).body.with_lookups, true);
    await show({ lookups: 'propose' });
    assert.equal(node('#am-with-lookups-row').hidden, true);

    assert.match(html, /Claude Desktop, ChatGPT and websites are not/);
    assert.match(html, /Keep the app's permission prompts on/);
    assert.match(html, /expires after 15 minutes/);
    assert.match(html, /What leaves the boat, and to whom/);
    assert.match(html, /also removes every app connected/);
    ui.resetOwnAi(); ui.state.token = ''; fetchImpl = before;
  }

  console.log('control-panel UI regression checks passed');
})().catch((error) => { console.error(error); process.exitCode = 1; });
