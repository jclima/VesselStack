const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const nodes = new Map();
let fakeNow = Date.parse('2026-12-14T10:15:00Z');
class FakeDate extends Date { static now() { return fakeNow; } }
const visibilityListeners = {};
function node(selector) {
  if (!nodes.has(selector)) {
    nodes.set(selector, {
      listeners: {}, addEventListener(type, callback) { this.listeners[type] = callback; }, removeAttribute() {}, setAttribute() {},
      closest() { return null; }, focus() {},
      hidden: false, textContent: '', className: '', innerHTML: '', disabled: false, value: '',
    });
  }
  return nodes.get(selector);
}
const context = {
  console,
  URL,
  window: { location: { hostname: 'boat.local' } },
  document: { getElementById: node, hidden: false, addEventListener(type, callback) { visibilityListeners[type] = callback; } },
  Date: FakeDate,
  $: node,
  api: async () => ({}),
  escapeHtml: (value) => String(value),
  requireReauth: () => {},
  equipmentTime: (value) => value,
  readingValue: (sample) => sample.value.toFixed(sample.unit === 'V' ? 2 : 1),
  chatTopicCode: (topic) => ({ 'Battery voltage': 'battery-voltage', 'Generator hours': 'generator-hours' }[topic] || ''),
  timers: [],
  setTimeout(callback, delay) { context.timers.push({ callback, delay }); return context.timers.length; },
  clearTimeout(id) { if (id && context.timers[id - 1]) context.timers[id - 1].cancelled = true; },
  selectTab() {},
  state: { config: { values: { HOME_ASSISTANT_URL: 'http://127.0.0.1:8123?token=secret' } } },
};
vm.createContext(context);
vm.runInContext(fs.readFileSync('control-panel/static/owner-setup.js', 'utf8'), context);

assert.equal(context.homeAssistantIntegrationsUrl(), 'http://boat.local:8123/config/integrations/dashboard');
const credentialed = new URL('https://example.test:9443/ignored?q=1#fragment');
credentialed.username = 'user';
credentialed.password = 'pass';
context.state.config.values.HOME_ASSISTANT_URL = credentialed.toString();
assert.equal(context.homeAssistantIntegrationsUrl(), 'https://example.test:9443/config/integrations/dashboard');
context.state.config.values.HOME_ASSISTANT_URL = 'http://[::1]:8123';
assert.equal(context.homeAssistantIntegrationsUrl(), 'http://boat.local:8123/config/integrations/dashboard');
context.state.config.values.VESSELSTACK_DISABLED_COMPONENTS = 'mosquitto, homeassistant';
assert.equal(context.homeAssistantIntegrationsUrl(), '');
context.state.config.values.VESSELSTACK_DISABLED_COMPONENTS = '';
context.state.config.values.HOME_ASSISTANT_URL = 'ftp://example.test';
assert.equal(context.homeAssistantIntegrationsUrl(), '');
context.window.location.hostname = '127.0.0.1';
context.state.config.values.HOME_ASSISTANT_URL = 'http://localhost:8123';
assert.equal(context.homeAssistantIntegrationsUrl(), '');

// Fictional readings from the existing check appear in both places.
(async () => {
  const requests = [];
  const result = {
    routes: [{ id: 'bluetooth', label: 'Bluetooth sensor', detail: 'Choose a sensor.' }],
    reading: { status: 'fresh', measurement: {
      value: 12.3, raw_value: 12.304, unit: 'V', source: 'Signal K', label: 'Battery',
      observed_at: '2026-12-14T10:15:00Z',
    } },
    adapter: { status: 'not_found', serial_links: [], can_interfaces: [] },
    storage: {}, boundaries: {}, history: { destination: {} }, features: [],
  };
  context.api = async (path) => { requests.push(path); return result; };
  await context.loadOwnerSetup();
  assert.deepEqual(requests, ['/api/owner-setup']);
  const home = node('#home-measurement'), setup = node('#owner-setup-measurement');
  assert.equal(home.innerHTML.replace(/<button[^>]*(?:data-owner-reading-check|data-ask-topic)[^>]*>.*?<\/button>/g, ''), setup.innerHTML);
  assert.match(home.innerHTML, /Fresh at last check/);
  assert.doesNotMatch(home.innerHTML, /data-owner-reading-check/);
  assert.match(home.innerHTML, /Ask Boat Chat/);
  assert.doesNotMatch(setup.innerHTML, /Ask Boat Chat/);
  assert.match(home.innerHTML, /12\.30[\s\S]*<span class="measurement-unit">V<\/span>[\s\S]*Signal K[\s\S]*2026-12-14T10:15:00Z/);
  assert.doesNotMatch(home.innerHTML, /12\.304/);
  const expiry = context.timers.find((timer) => !timer.cancelled);
  assert.ok(expiry, 'fresh reading schedules one expiry timer');
  fakeNow += 10 * 60 * 1000;
  await expiry.callback();
  assert.match(home.innerHTML, /Over 10 minutes old/);
  assert.doesNotMatch(home.innerHTML, /This reading arrived in the last 15 minutes/);
  result.reading = { status: 'fresh', measurement: { ...result.reading.measurement, observed_at: new Date(fakeNow).toISOString() } };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /Fresh at last check/);
  context.api = async () => { throw new Error('Unavailable'); };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /12\.30[\s\S]*Last known reading/, 'a failed check keeps the value and says it is the last known one');
  assert.doesNotMatch(home.innerHTML, /Fresh at last check/);
  context.state.connection = 'disconnected';
  context.api = async () => result;
  await context.loadOwnerSetup(true);
  assert.match(home.innerHTML, /Last known reading/);
  assert.doesNotMatch(home.innerHTML, /Fresh at last check|data-owner-reading-check|Ask Boat Chat/, 'offline: nothing is current and there is nothing to press');

  // A check cannot overlap, and a disconnected source remains visible as unavailable.
  let releaseCheck;
  const firstCheck = context.runOwnerSetupOperation(() => new Promise((resolve) => { releaseCheck = resolve; }));
  assert.equal(await context.runOwnerSetupOperation(() => Promise.resolve(true)), false, 'the owner check lock rejects a concurrent check');
  releaseCheck(true);
  await firstCheck;
  context.state.connection = 'connected';
  fakeNow = Date.parse('2026-12-14T10:15:00Z');
  node('#home-measurement').closest = () => node('.measurement-card');
  result.reading = { status: 'fresh', measurement: { value: 12.3, raw_value: 12.3, unit: 'V', source: 'Signal K', label: 'Battery', binding: 'binding-a', observed_at: '2026-12-14T10:15:00Z' }, pinned: [
    { equipment_id: 'pin-a', binding: 'binding-a', equipment_name: 'House bank', equipment_kind: 'battery', value: 12.3, unit: 'V', source: 'Signal K', observed_at: '2026-12-14T10:15:00Z', fresh: true, available: true },
    { equipment_id: 'pin-b', equipment_name: 'Start bank', equipment_kind: 'battery', value: 12.3, unit: 'V', source: 'Signal K', observed_at: '2026-12-14T10:15:00Z', fresh: true, available: true },
  ] };
  context.renderReading(result.reading);
  assert.match(node('#home-reading-history').innerHTML, /House bank/);
  assert.match(node('#home-reading-history').innerHTML, /Start bank/, 'same-value distinct pins both remain visible');
  assert.equal(node('.measurement-card').hidden, true, 'an exact featured match hides only the duplicate featured card');
  result.reading.pinned[0] = { ...result.reading.pinned[0], value: 12.8, observed_at: '2026-12-14T10:16:00Z' };
  context.renderReading(result.reading);
  assert.match(node('#home-reading-history').innerHTML, /Changed since first check/, 'numeric change is compared with the first fresh sample');
  const historyBeforeFailedCheck = node('#equipment-history').innerHTML;
  context.api = async () => { throw new Error('Unavailable'); };
  await context.loadOwnerSetup();
  assert.doesNotMatch(node('#home-reading-history').innerHTML, /Live at last check/, 'a failed check never labels cached pins as live');
  assert.match(node('#home-reading-history').innerHTML, /Last known reading/, 'a failed check keeps cached pins as last known');
  assert.equal(node('#equipment-history').innerHTML, historyBeforeFailedCheck, 'a failed check does not record another history sample');
  context.state.connection = 'disconnected';
  context.renderReading({ ...result.reading, pinned: result.reading.pinned.map((item) => ({ ...item, fresh: false, available: false })) });
  assert.match(node('#home-reading-history').innerHTML, /Unavailable/);
  assert.doesNotMatch(node('#home-reading-history').innerHTML, /Live at last check/);
  context.state.connection = 'connected';
  context.resetOwnerSetup();
  visibilityListeners.visibilitychange();
  assert.doesNotMatch(home.innerHTML, /Fresh at last check/);
  context.api = async (path) => { requests.push(path); return result; };
  await context.loadOwnerSetup();
  assert.equal(node('#owner-setup-clear').hidden, true, 'reset stays hidden without a selected or saved route');
  const requestCount = requests.length;
  node('#owner-setup-source').listeners.change({ target: { value: 'bluetooth' } });
  assert.equal(node('#owner-setup-clear').hidden, false, 'reset appears for an unsaved selection');
  assert.match(node('#owner-setup-route-settings').innerHTML, /<ol>.*Home Assistant/);
  assert.doesNotMatch(node('#owner-setup-route-settings').innerHTML, /<details/);
  assert.equal(requestCount, requests.length, 'selection immediately shows steps without posting a draft');
  node('#owner-setup-source').listeners.change({ target: { value: '' } });
  assert.equal(node('#owner-setup-clear').hidden, true, 'reset hides again when an unsaved selection is cleared');
  result.draft = { route: 'bluetooth' };
  node('#owner-setup-source').listeners.change({ target: { value: '' } });
  assert.equal(node('#owner-setup-clear').hidden, false, 'reset stays reachable when an older draft remains saved');
  result.reading = { status: 'not verified', reason: 'Data is arriving, but none of the readings shown here yet.' };
  await context.loadOwnerSetup();
  assert.equal(home.innerHTML, setup.innerHTML);
  assert.ok(home.innerHTML.includes(result.reading.reason));
  result.draft = { route: 'dock_later' };
  result.reading = { status: 'not verified', reason: 'No readings yet. Check that your source is connected and turned on.' };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /Connect a source/);
  assert.match(home.innerHTML, /Connect a source when you are ready/);
  assert.doesNotMatch(home.innerHTML, /No observation/);
  context.api = async () => { throw new Error('Unavailable'); };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /Check failed/);
  assert.match(home.innerHTML, /Check again/);
  assert.doesNotMatch(home.innerHTML, /Connect a source when you are ready/);
  result.draft = null;
  context.api = async (path) => { requests.push(path); return result; };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /Check for a reading/);
  context.api = async () => { throw new Error('Unavailable'); };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /Check the connection to your boat computer/);
  assert.doesNotMatch(home.innerHTML, /Fresh/);
  // Bluetooth help works offline: the steps are inline, the link is secondary and points at a heading that exists.
  context.api = async () => ({ ...result, features: [
    { id: 'bluetooth', label: 'Bluetooth discovery', status: 'automatic', detail: 'Use an adapter.', action: 'Bluetooth setup and recovery',
      help: ['Open Home Assistant, then Settings, Devices & services.', 'Run <b>bluetoothctl list</b>.'], guide: 'https://github.com/jclima/VesselStack/blob/main/docs/REFERENCE.md#bluetooth-for-home-assistant' },
    { id: 'backup', label: 'Scheduled backups', status: 'optional', detail: 'Choose media.', action: 'Backup settings', tab: 'backups' },
  ] });
  await context.loadOwnerSetup();
  const features = node('#owner-setup-features').innerHTML;
  assert.match(features, /<ol class="small"><li>Open Home Assistant, then Settings, Devices & services\.<\/li>/);
  assert.match(features, /Run <b>bluetoothctl list<\/b>/, 'help text is passed through escapeHtml by the page; the fake leaves it');
  assert.match(features, /REFERENCE\.md#bluetooth-for-home-assistant" target="_blank" rel="noopener noreferrer">Bluetooth setup and recovery \(needs internet\)/);
  assert.doesNotMatch(features, /VesselStack#bluetooth-for-home-assistant/);
  assert.match(features, /<button type="button" data-tab-link="backups">Backup settings<\/button>/);
  assert.doesNotMatch(features, /data-owner-setting="VESSELSTACK_BACKUP_SCHEDULE"/);
  node('#owner-setup-source').listeners.change({ target: { value: 'bluetooth' } });
  assert.match(node('#owner-setup-route-settings').innerHTML, /bluetoothctl list/);
  assert.match(node('#owner-setup-route-settings').innerHTML, /REFERENCE\.md#bluetooth-for-home-assistant/);
  assert.match(node('#owner-setup-route-settings').innerHTML, /Full Bluetooth guide \(needs internet\)/);
  assert.doesNotMatch(node('#owner-setup-route-settings').innerHTML, /<details/);

  // "Finish setup" card: status only. Steps, one action each, hidden when done, quiet on failure.
  context.state.session = 1;
  context.requireReauth = (message) => { context.reauth = message; };
  const firstRunCalls = [];
  context.api = async (path, options) => { firstRunCalls.push([path, options]); return path === '/api/first-run' ? context.firstRunResult : result; };
  vm.runInContext(fs.readFileSync('control-panel/static/first-run.js', 'utf8'), context);
  await new Promise((resolve) => setImmediate(resolve)); // the load a remembered device starts as the script loads
  assert.equal(firstRunCalls.length, 1);
  const card = node('#first-run');
  context.firstRunResult = { complete: false, remaining: 3, steps: [
    { id: 'passphrase', label: 'Set a Control Panel passphrase', state: 'todo', detail: 'Now you use a token.', action: { kind: 'link', tab: 'settings', label: 'Set a passphrase in Settings' } },
    { id: 'signalk', label: 'Approve read access', state: 'todo', detail: 'Needs a terminal. <b>x</b>', action: { kind: 'instruction', text: 'Run this on the boat computer.', command: 'sudo vesselstackctl signalk-token request' } },
    { id: 'accounts', label: 'Owner accounts', state: 'unknown', detail: 'Could not check.', action: { kind: 'link', tab: 'evil"><script>', label: 'Bad' } },
    { id: 'backup', label: 'First backup', state: 'done', detail: 'Done.', action: null },
  ] };
  await context.loadFirstRun();
  assert.equal(card.hidden, false);
  assert.ok(firstRunCalls.every((call) => call[0] === '/api/first-run' || call[0] === '/api/owner-setup'));
  assert.ok(firstRunCalls.every((call) => call[1] === undefined || call[1].method === undefined), 'only GET requests');
  const steps = node('#first-run-steps').innerHTML;
  assert.match(steps, /data-tab-link="settings">Set a passphrase in Settings/);
  assert.match(steps, /<code>sudo vesselstackctl signalk-token request<\/code>/);
  assert.match(steps, /To do/); assert.match(steps, /Couldn't check/); assert.match(steps, /Done/);
  assert.doesNotMatch(steps, /evil|<script/, 'an unknown tab name is never rendered as a link');
  assert.equal(node('#first-run-intro').textContent, '3 steps are left.');
  context.firstRunResult = { complete: true, remaining: 0, steps: [{ id: 'backup', label: 'First backup', state: 'done', detail: '', action: null }] };
  await context.loadFirstRun();
  assert.equal(card.hidden, true, 'hidden when everything is done');
  context.firstRunResult = { complete: false, remaining: 1, steps: [{ id: 'backup', label: 'First backup', state: 'todo', detail: '', action: null }] };
  const before = firstRunCalls.filter((call) => call[0] === '/api/first-run').length;
  await context.loadOwnerSetup();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(firstRunCalls.filter((call) => call[0] === '/api/first-run').length, before, 'the owner-setup loader no longer drags the checklist along; app.js asks for it when Home is shown');
  await context.loadFirstRun();
  assert.equal(card.hidden, false);
  assert.equal(node('#first-run-intro').textContent, 'One step is left.');

  // A slow check shows "Checking…" and the page asks again, a bounded number of times.
  context.timers.length = 0;
  let polls = 0;
  context.api = async () => { polls += 1; return { complete: false, checking: true, remaining: 2, steps: [{ id: 'accounts', label: 'Owner accounts', state: 'checking', detail: 'Checking…', action: null }] }; };
  await context.loadFirstRun();
  assert.match(node('#first-run-steps').innerHTML, /first-run-step checking/);
  assert.match(node('#first-run-steps').innerHTML, />Checking…</);
  assert.equal(node('#first-run-intro').textContent, 'Checking your setup…');
  assert.equal(context.timers.filter((timer) => !timer.cancelled).length, 1, 'one poll is scheduled');
  for (let index = 0; index < 30; index += 1) {
    const timer = context.timers.filter((item) => !item.cancelled).pop();
    if (!timer) break;
    timer.cancelled = true;
    await timer.callback();
  }
  assert.equal(polls, 13, 'one load plus at most 12 polls');
  context.timers.length = 0;
  context.api = async () => ({ complete: false, checking: false, remaining: 1, steps: [{ id: 'backup', label: 'First backup', state: 'todo', detail: '', action: null }] });
  await context.loadFirstRun();
  assert.equal(context.timers.filter((timer) => !timer.cancelled).length, 0, 'a settled card does not poll');

  // A hidden card is never brought back while every step is done or still being checked (no flash on a finished boat).
  card.hidden = true;
  context.timers.length = 0;
  context.api = async () => ({ complete: false, checking: true, remaining: 2, steps: [
    { id: 'passphrase', label: 'Passphrase', state: 'done', detail: '', action: null },
    { id: 'accounts', label: 'Owner accounts', state: 'checking', detail: 'Checking…', action: null },
    { id: 'signalk', label: 'Read access', state: 'checking', detail: 'Checking…', action: null }] });
  await context.loadFirstRun();
  assert.equal(card.hidden, true, 'done and checking steps do not open a hidden card');
  assert.equal(node('#first-run-steps').innerHTML, '');
  assert.equal(context.timers.filter((timer) => !timer.cancelled).length, 1, 'it still asks again so a real To do can appear');
  context.api = async () => ({ complete: false, checking: false, remaining: 1, steps: [
    { id: 'passphrase', label: 'Passphrase', state: 'done', detail: '', action: null },
    { id: 'accounts', label: 'Owner accounts', state: 'todo', detail: 'x', action: null }] });
  await context.loadFirstRun();
  assert.equal(card.hidden, false, 'a real To do opens it');
  // With a To do showing and a refresh running, the intro counts steps instead of claiming a full re-check.
  context.api = async () => ({ complete: false, checking: true, remaining: 1, steps: [{ id: 'accounts', label: 'Owner accounts', state: 'todo', detail: 'x', action: null }] });
  await context.loadFirstRun();
  assert.equal(node('#first-run-intro').textContent, 'One step is left.');
  context.timers.length = 0;

  // The passphrase step links to the sign-in card, and only a plain id is ever rendered as an anchor.
  context.api = async () => ({ complete: false, remaining: 1, steps: [
    { id: 'passphrase', label: 'Passphrase', state: 'todo', detail: '', action: { kind: 'link', tab: 'settings', label: 'Set one', anchor: 'signin-card' } },
    { id: 'x', label: 'X', state: 'todo', detail: '', action: { kind: 'link', tab: 'settings', label: 'Bad', anchor: 'a" onclick="x' } }] });
  await context.loadFirstRun();
  assert.match(node('#first-run-steps').innerHTML, /data-tab-link="settings" data-anchor="signin-card">Set one/);
  assert.doesNotMatch(node('#first-run-steps').innerHTML, /onclick/);

  context.api = async () => { throw new Error('Unavailable'); };
  await context.loadFirstRun();
  assert.equal(card.hidden, true, 'a failed check hides the card instead of adding an error');
  context.api = async () => { const error = new Error('no'); error.status = 401; throw error; };
  await context.loadFirstRun();
  assert.equal(context.reauth, 'Your session ended.');

  // A setting whose text box is hidden behind a picker is focused through the picker, not left at the page heading.
  const focused = [];
  const mark = (name, extra) => Object.assign(node(name), { focus() { focused.push(name); }, scrollIntoView() { focused.push(name + ':scroll'); } }, extra);
  mark('setting-BOAT_TYPE', { hidden: true });
  mark('setting-BOAT_TYPE-choice', { hidden: false });
  context.ownerSetting('BOAT_TYPE');
  assert.deepEqual(focused, ['setting-BOAT_TYPE-choice', 'setting-BOAT_TYPE-choice:scroll']);
  focused.length = 0;
  mark('setting-BOAT_NAME', { hidden: false });
  context.ownerSetting('BOAT_NAME');
  assert.deepEqual(focused, ['setting-BOAT_NAME', 'setting-BOAT_NAME:scroll'], 'a plain text setting is focused directly');
  focused.length = 0;
  mark('setting-BOAT_TYPE', { hidden: false });
  context.ownerSetting('BOAT_TYPE');
  assert.equal(focused[0], 'setting-BOAT_TYPE', 'when the text box is showing (Other), it is the target');
  console.log('owner setup integration URL and reading tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
