const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const panelPath = 'ha-setup/custom_components/vesselstack_boat_chat/panel.js';
const source = fs.readFileSync(panelPath, 'utf8');

assert.match(source, /vesselstack-boat-chat/);
assert.match(source, /\/api\/vesselstack_boat_chat\/ask/);
assert.doesNotMatch(source, /Math\.random|localStorage|sessionStorage|eval\s*\(/);
assert.doesNotMatch(source, /<script\b/i);
assert.doesNotMatch(source, /#[0-9a-f]{3,8}\b/i);

class FakeNode {
  constructor() {
    this.value = '';
    this.textContent = '';
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.children = [];
    this.listeners = {};
  }
  append(...nodes) { this.children.push(...nodes); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  focus() { this.focused = true; }
  scrollIntoView() {}
}

class FakeShadowRoot extends FakeNode {
  constructor() { super(); this.innerHTML = ''; this.nodes = new Map(); }
  querySelector(selector) {
    if (!this.nodes.has(selector)) this.nodes.set(selector, new FakeNode());
    return this.nodes.get(selector);
  }
}

class FakeHTMLElement {
  attachShadow() { this.shadowRoot = new FakeShadowRoot(); return this.shadowRoot; }
  dispatchEvent() {}
}

function makePanel({ secure = true, hostname = 'homeassistant.local', randomSeed = 7 } = {}) {
  const registry = new Map();
  let randomCalls = 0;
  const context = {
    HTMLElement: FakeHTMLElement,
    CustomEvent: class {},
    customElements: {
      get: name => registry.get(name),
      define: (name, value) => registry.set(name, value),
    },
    document: {
      createElement: () => new FakeNode(),
      createTextNode: value => ({ textContent: String(value) }),
    },
    crypto: { getRandomValues: bytes => bytes.fill((randomSeed + randomCalls++) & 255) },
    isSecureContext: secure,
    location: { protocol: secure ? 'https:' : 'http:', hostname },
    console,
  };
  vm.runInNewContext(source, context, { filename: panelPath });
  const Panel = registry.get('vesselstack-boat-chat');
  const panel = new Panel();
  panel._mounted = true;
  panel._els = {
    conversation: new FakeNode(), notice: new FakeNode(), access: new FakeNode(),
    code: new FakeNode(), question: new FakeNode(), ask: new FakeNode(),
    clear: new FakeNode(), lock: new FakeNode(), loading: new FakeNode(),
  };
  return panel;
}

function nodeText(node) {
  return [node.textContent, ...(node.children || []).map(child => nodeText(child))].join(' ');
}

(async () => {
  const blocked = makePanel({ secure: false, hostname: 'boat.example' });
  blocked._render();
  assert.equal(blocked._els.code.disabled, true);
  assert.match(blocked._els.notice.textContent, /secure Home Assistant connection/);
  blocked._hass = { fetchWithAuth: () => { throw new Error('must not send'); } };
  blocked._els.code.value = 'manual-code';
  blocked._els.question.value = 'What is the battery state?';
  await blocked._ask();
  assert.match(blocked._els.notice.textContent, /secure Home Assistant connection/);

  const panel = makePanel();
  const requests = [];
  panel._hass = {
    fetchWithAuth: async (path, options) => {
      requests.push({ path, options });
      return { ok: true, status: 200, json: async () => ({
        answer: '<unsafe answer>', answered_at: '2026-12-29T12:00:00Z',
        evidence: [{ label: '<unsafe label>', detail: '<unsafe detail>', reading: '12 V', observed_at: '2026-12-29T11:59:00Z' }],
      }) };
    },
  };
  panel._els.code.value = 'manual-code';
  panel._els.question.value = 'How are the batteries looking?';
  await panel._ask();
  assert.equal(requests[0].path, '/api/vesselstack_boat_chat/ask');
  assert.equal(requests[0].options.headers['X-Boat-Chat-Token'], 'manual-code');
  const firstBody = JSON.parse(requests[0].options.body);
  assert.equal(firstBody.message, 'How are the batteries looking?');
  assert.equal(panel._els.code.value, '', 'manual code input is cleared after a successful request');
  assert.equal(panel._code, 'manual-code', 'manual code is retained only in component memory');
  const rendered = nodeText(panel._els.conversation);
  assert.match(rendered, /Readings used/);
  assert.match(rendered, /Answered/);
  assert.match(rendered, /Observed/);
  assert.match(rendered, /12 V/);
  assert.match(rendered, /<unsafe answer>/);
  assert.match(rendered, /<unsafe label>/);
  assert.equal(panel._els.conversation.children.some(child => /<unsafe answer>/.test(child.innerHTML || '')), false,
    'untrusted answer text is not inserted as HTML');

  panel._els.question.value = 'And now the voltage?';
  await panel._ask();
  const secondBody = JSON.parse(requests[1].options.body);
  assert.equal(secondBody.conversation, firstBody.conversation, 'follow-ups reuse the conversation nonce');
  panel._clear();
  panel._els.code.value = 'manual-code';
  panel._els.question.value = 'Fresh conversation?';
  await panel._ask();
  const freshBody = JSON.parse(requests[2].options.body);
  assert.notEqual(freshBody.conversation, firstBody.conversation, 'Clear starts a fresh conversation nonce');

  panel._lock();
  assert.equal(panel._code, '');
  assert.equal(panel._els.conversation.textContent, '');

  panel._code = 'another-code';
  panel._userKey = 'first-user';
  panel.hass = { user: { id: 'second-user' } };
  assert.equal(panel._code, '', 'changing the Home Assistant user clears the in-memory code');

  const forbidden = makePanel();
  forbidden._hass = { fetchWithAuth: async () => ({ ok: false, status: 403 }) };
  forbidden._els.code.value = 'bad-code';
  forbidden._els.question.value = 'Try this';
  await forbidden._ask();
  assert.equal(forbidden._code, '', 'a rejected access code is forgotten');

  let release;
  const pending = makePanel();
  pending._hass = { fetchWithAuth: () => new Promise(resolve => { release = resolve; }) };
  pending._els.code.value = 'pending-code';
  pending._els.question.value = 'Pending question';
  const pendingAsk = pending._ask();
  pending._lock();
  release({ ok: true, status: 200, json: async () => ({ answer: 'late answer' }) });
  await pendingAsk;
  assert.equal(pending._els.conversation.children.length, 0, 'Lock ignores a pending response');

  let disconnectRelease;
  const detached = makePanel();
  detached._hass = { fetchWithAuth: () => new Promise(resolve => { disconnectRelease = resolve; }) };
  detached._els.code.value = 'detached-code';
  detached._els.question.value = 'Detached question';
  const detachedAsk = detached._ask();
  detached.disconnectedCallback();
  disconnectRelease({ ok: true, status: 200, json: async () => ({ answer: 'late detached answer' }) });
  await detachedAsk;
  assert.equal(detached._els.conversation.children.length, 0, 'detach ignores a pending response');

  const nonceA = makePanel({ randomSeed: 1 });
  const nonceB = makePanel({ randomSeed: 2 });
  assert.notEqual(nonceA._conversationId, nonceB._conversationId, 'conversation IDs come from crypto values');

  const loopback = makePanel({ secure: false, hostname: '127.0.0.1' });
  assert.equal(loopback._safeToSendCode(), true, 'HTTP loopback is an allowed local context');
  const remote = makePanel({ secure: false, hostname: '192.0.2.10' });
  assert.equal(remote._safeToSendCode(), false);
})();
