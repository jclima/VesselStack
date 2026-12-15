const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const nodes = new Map();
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
  document: { getElementById: node },
  $: node,
  api: async () => ({}),
  escapeHtml: (value) => String(value),
  equipmentTime: (value) => value,
  readingValue: (sample) => sample.value.toFixed(sample.unit === 'V' ? 2 : 1),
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
  assert.equal(home.innerHTML, setup.innerHTML);
  assert.match(home.innerHTML, /12\.30 V.*Battery voltage.*Signal K.*2026-12-14T10:15:00Z/);
  assert.doesNotMatch(home.innerHTML, /12\.304/);
  node('#owner-setup-source').listeners.change({ target: { value: 'bluetooth' } });
  assert.match(node('#owner-setup-route-settings').innerHTML, /<ol>.*Home Assistant/);
  assert.doesNotMatch(node('#owner-setup-route-settings').innerHTML, /<details/);
  assert.equal(requests.length, 1, 'selection immediately shows steps without posting a draft');
  result.reading = { status: 'not verified', reason: 'Data is arriving, but none of the readings shown here yet.' };
  await context.loadOwnerSetup();
  assert.equal(home.innerHTML, setup.innerHTML);
  assert.ok(home.innerHTML.includes(result.reading.reason));
  context.api = async () => { throw new Error('Unavailable'); };
  await context.loadOwnerSetup();
  assert.match(home.innerHTML, /Could not check/);
  assert.doesNotMatch(home.innerHTML, /Fresh/);
  console.log('owner setup integration URL and reading tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
