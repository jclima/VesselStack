const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const panelPath = 'ha-setup/custom_components/vesselstack_boat_chat/panel.js';
const source = fs.readFileSync(panelPath, 'utf8');

assert.match(source, /vesselstack-boat-chat/);
assert.match(source, /\/api\/vesselstack_boat_chat\/ask/);
// localStorage holds the easy-mode device token only; the behaviour checks below cover what is written.
assert.doesNotMatch(source, /Math\.random|sessionStorage|eval\s*\(/);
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

function makeStorage(initial = {}) {
  const items = new Map(Object.entries(initial));
  const writes = [];
  return {
    items, writes,
    getItem: key => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => { writes.push([key, String(value)]); items.set(key, String(value)); },
    removeItem: key => items.delete(key),
  };
}

function makePanel({ secure = true, hostname = 'homeassistant.local', randomSeed = 7, storage = makeStorage() } = {}) {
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
    localStorage: storage,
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

  await easyModeChecks();
})().catch(error => { console.error(error); process.exitCode = 1; });

const STATUS = '/api/vesselstack_boat_chat/status';
const SIGN_IN = '/api/vesselstack_boat_chat/signin';
const SIGN_OUT = '/api/vesselstack_boat_chat/signout';
const ASK = '/api/vesselstack_boat_chat/ask';
const KEY = 'vesselstack-boat-chat:device:user-1';
const TOKEN = 'device-token-for-tests-0123456789';
const tick = () => new Promise(resolve => setImmediate(resolve));
const reply = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const answered = () => reply(200, { answer: 'ok', answered_at: '2026-12-29T12:00:00Z', evidence: [] });

// A fake Home Assistant: one reply function per path, and a log of what the panel sent.
function makeHass(handlers = {}, userId = 'user-1') {
  const requests = [];
  const routes = {
    [STATUS]: () => reply(200, { mode: 'easy' }),
    [SIGN_IN]: () => reply(200, { device_token: TOKEN }),
    [SIGN_OUT]: () => reply(200, { ok: true }),
    [ASK]: answered,
    ...handlers,
  };
  return {
    requests,
    routes,
    sent: path => requests.filter(request => request.path === path),
    user: { id: userId },
    fetchWithAuth: async (path, options = {}) => { requests.push({ path, options }); return routes[path](options); },
  };
}

async function easyPanel({ handlers, storage = makeStorage(), secure = false, hostname = 'boat.example' } = {}) {
  const panel = makePanel({ secure, hostname, storage });
  panel._els.codeLabel = new FakeNode();
  panel._els.unencrypted = new FakeNode();
  panel._els.unencrypted.hidden = true;
  const hass = makeHass(handlers);
  panel.hass = hass;
  await tick();
  return { panel, hass, storage };
}

async function askWith(panel, code, question = 'How are the batteries?') {
  panel._els.code.value = code;
  panel._els.question.value = question;
  await panel._ask();
}

async function easyModeChecks() {
  // Easy mode over plain HTTP: one field, the unencrypted line, one exchange, only the token stored.
  const { panel, hass, storage } = await easyPanel();
  assert.equal(panel._els.codeLabel.textContent, 'Boat code');
  assert.equal(panel._els.unencrypted.hidden, false);
  assert.equal(panel._els.code.disabled, false);
  await askWith(panel, 'blue heron 42');
  assert.equal(JSON.parse(hass.sent(SIGN_IN)[0].options.body).code, 'blue heron 42');
  assert.equal(hass.sent(ASK)[0].options.headers['X-Boat-Chat-Device'], TOKEN);
  assert.equal(hass.sent(ASK)[0].options.headers['X-Boat-Chat-Token'], undefined);
  assert.doesNotMatch(hass.sent(ASK)[0].options.body, /blue heron/);
  assert.deepEqual(storage.writes, [[KEY, TOKEN]], 'only the device token is written, never the code');
  assert.equal(panel._els.code.value, '');
  assert.equal(panel._els.access.hidden, true);
  assert.equal(panel._code, '');
  await askWith(panel, '', 'And the voltage?');
  assert.equal(hass.sent(SIGN_IN).length, 1, 'a remembered device signs in once');

  // A new page load: the first hass assignment keeps the stored token.
  const again = await easyPanel({ storage });
  assert.equal(storage.items.get(KEY), TOKEN);
  assert.equal(again.panel._els.access.hidden, true);
  await askWith(again.panel, '');
  assert.equal(again.hass.sent(SIGN_IN).length, 0);
  assert.equal(again.hass.sent(ASK)[0].options.headers['X-Boat-Chat-Device'], TOKEN);

  // Errors that do not prove the sign-in ended keep the token.
  for (const failure of [() => reply(503, {}), () => reply(502, {}), () => reply(429, {}), () => reply(403, {}),
    () => { throw new Error('network'); }]) {
    again.hass.routes[ASK] = failure;
    await askWith(again.panel, '');
    assert.equal(storage.items.get(KEY), TOKEN);
    assert.match(again.panel._els.notice.textContent, /could not answer/);
  }
  // A status check that fails keeps the token and the mode.
  again.hass.routes[STATUS] = () => reply(502, {});
  await again.panel._refreshMode();
  assert.equal(again.panel._mode, 'easy');
  assert.equal(storage.items.get(KEY), TOKEN);

  // Only the proxy's signed_out answer drops it.
  again.hass.routes[ASK] = () => reply(403, { code: 'signed_out' });
  await askWith(again.panel, '');
  assert.equal(storage.items.has(KEY), false);
  assert.equal(again.panel._els.access.hidden, false);
  await tick();
  assert.match(again.panel._els.notice.textContent, /sign-in ended/, 'the status check that follows keeps the message');

  // Sign out removes and revokes.
  const out = await easyPanel();
  await askWith(out.panel, 'blue heron 42');
  out.panel._lock();
  assert.equal(out.storage.items.has(KEY), false);
  assert.equal(out.hass.sent(SIGN_OUT)[0].options.headers['X-Boat-Chat-Device'], TOKEN);

  // Sign out with Boat Chat unreachable, before the mode is known, still removes the token.
  const offline = await easyPanel({
    storage: makeStorage({ [KEY]: TOKEN }),
    handlers: { [STATUS]: () => reply(502, {}), [SIGN_OUT]: () => { throw new Error('network'); } },
  });
  offline.panel._lock();
  await tick();
  assert.equal(offline.storage.items.has(KEY), false);
  assert.equal(offline.hass.sent(SIGN_OUT).length, 1);

  // The strict-only warning goes once the boat is known to be easy.
  const warned = makePanel({ secure: false, hostname: 'boat.example' });
  warned._render();
  assert.match(warned._els.notice.textContent, /secure Home Assistant connection/);
  warned.hass = makeHass();
  await tick();
  assert.equal(warned._els.notice.textContent, '');
  assert.equal(warned._els.code.disabled, false);

  // Another Home Assistant user does not get the first one's sign-in; detaching keeps it stored.
  const shared = await easyPanel();
  await askWith(shared.panel, 'blue heron 42');
  shared.panel.disconnectedCallback();
  shared.panel._mounted = true;
  const other = makeHass({}, 'user-2');
  shared.panel.hass = other;
  await tick();
  await askWith(shared.panel, '');
  assert.equal(other.sent(ASK).length, 0);
  assert.equal(shared.storage.items.get(KEY), TOKEN);

  // Wrong code, too many tries and a boat without a code store nothing.
  for (const [status, code, message] of [[403, 'rejected', /not accepted/], [429, 'tries', /at least an hour/],
    [429, 'wait', /refusing sign-ins/],
    [409, 'no_code', /passphrase set boat/], [502, undefined, /could not sign you in/]]) {
    const bad = await easyPanel({ handlers: { [SIGN_IN]: () => reply(status, { code }) } });
    await askWith(bad.panel, 'wrong code');
    assert.match(bad.panel._els.notice.textContent, message);
    assert.equal(bad.hass.sent(ASK).length, 0);
    assert.deepEqual(bad.storage.writes, []);
  }

  // The installer's long access code is not sent.
  const long = await easyPanel();
  await askWith(long.panel, 'ab'.repeat(32));
  assert.equal(long.hass.sent(SIGN_IN).length, 0);
  assert.equal(long.hass.sent(ASK).length, 0);
  assert.equal(long.panel._els.code.value, '');

  // A boat that turned strict after the page loaded never receives the code over HTTP.
  const turned = await easyPanel();
  turned.hass.routes[STATUS] = () => reply(200, { mode: 'strict' });
  await askWith(turned.panel, 'blue heron 42');
  assert.equal(turned.hass.sent(SIGN_IN).length, 0);
  assert.equal(turned.hass.sent(ASK).length, 0);
  assert.equal(turned.panel._els.code.value, '');
  assert.equal(turned.panel._els.code.disabled, true);

  // Signing out while the sign-in is in flight keeps nothing and revokes the token.
  let release;
  const late = await easyPanel({ handlers: { [SIGN_IN]: () => new Promise(resolve => { release = resolve; }) } });
  const pending = askWith(late.panel, 'blue heron 42');
  await tick();
  late.panel._lock();
  release(reply(200, { device_token: TOKEN }));
  await pending;
  assert.deepEqual(late.storage.writes, []);
  assert.equal(late.hass.sent(SIGN_OUT).length, 1);
  assert.equal(late.hass.sent(ASK).length, 0);

  // A browser without storage still works for as long as the panel stays open.
  const none = await easyPanel({ storage: null });
  await askWith(none.panel, 'blue heron 42');
  await askWith(none.panel, '');
  assert.equal(none.hass.sent(SIGN_IN).length, 1);
  assert.equal(none.hass.sent(ASK).length, 2);

  // Strict mode: the access code goes as before, nothing is written, a leftover token is removed.
  const strictStore = makeStorage({ [KEY]: TOKEN });
  const strict = await easyPanel({ storage: strictStore, secure: true, handlers: { [STATUS]: () => reply(200, { mode: 'strict' }) } });
  await askWith(strict.panel, 'manual-code');
  assert.equal(strict.hass.sent(ASK)[0].options.headers['X-Boat-Chat-Token'], 'manual-code');
  assert.equal(strict.hass.sent(SIGN_IN).length, 0);
  assert.deepEqual(strictStore.writes, []);
  assert.equal(strictStore.items.has(KEY), false);
  const strictHttp = await easyPanel({ handlers: { [STATUS]: () => reply(200, { mode: 'strict' }) } });
  await askWith(strictHttp.panel, 'manual-code');
  assert.equal(strictHttp.hass.sent(ASK).length, 0);
  assert.match(strictHttp.panel._els.notice.textContent, /secure Home Assistant connection/);
}
