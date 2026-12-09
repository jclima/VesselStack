const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const nodes = new Map();
function node(selector) {
  if (!nodes.has(selector)) {
    nodes.set(selector, {
      addEventListener() {}, removeAttribute() {}, setAttribute() {},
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

console.log('owner setup integration URL tests passed');
