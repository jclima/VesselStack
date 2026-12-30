// Boat Chat page behaviour: the shipped app.js against a small stand-in DOM. All data is fictional.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'boat-chat', 'static', 'app.js'), 'utf8');

class El {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.dataset = {}; this.listeners = {};
    this._text = ''; this.value = ''; this.hidden = false; this.open = false; this.checked = false;
    this.scrollTop = 0; this.scrollHeight = 0; this.clientHeight = 0; this.offsetHeight = 0; this.isConnected = true;
    this.style = {setProperty() {}}; this.options = []; this.className = '';
    const names = () => new Set(this.className.split(' ').filter(Boolean));
    const save = set => { this.className = [...set].join(' '); };
    this.classList = {add: n => save(names().add(n)), remove: n => { const s = names(); s.delete(n); save(s); },
      toggle: (n, on) => { const s = names(); if (on) s.add(n); else s.delete(n); save(s); }, contains: n => names().has(n)};
  }
  get textContent() { return this._text + this.children.map(c => c.textContent).join(' '); }
  set textContent(value) { this._text = String(value); this.children = []; }
  appendChild(child) { this.children.push(child); return child; }
  append(...items) { this.children.push(...items.map(item => typeof item === 'string' ? {textContent: item} : item)); }
  replaceChildren(...items) { this.children = items; this._text = ''; }
  after() {} remove() {} focus() {} closest() { return null; } reset() {}
  contains(node) { return node === this; }
  showModal() { this.open = true; } close() { this.open = false; }
  setAttribute(k, v) { this.attrs[k] = String(v); } removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(k, fn) { (this.listeners[k] ||= []).push(fn); }
  fire(k, event = {}) { return Promise.all((this.listeners[k] || []).map(fn => fn({preventDefault() {}, target: this, ...event}))); }
  all(match, out = []) { this.children.forEach(c => { if (c.all) { if (match(c)) out.push(c); c.all(match, out); } }); return out; }
  querySelector(selector) {
    if (selector.startsWith('.')) return this.all(c => c.classList.contains(selector.slice(1)))[0] || null;
    return this.all(c => c.tagName === selector.toUpperCase())[0] || (this.cache ||= new Map()).get(selector)
      || this.cache.set(selector, new El()).get(selector);
  }
  querySelectorAll() { return []; }
  getBoundingClientRect() { return {top: this.top ? this.top() : 0}; }
}

function boot({visible = true} = {}) {
  const nodes = new Map();
  const node = id => nodes.get(id) || nodes.set(id, new El()).get(id);
  const documentListeners = {};
  const messages = node('#messages');
  const document = {
    hidden: !visible, body: new El('body'), documentElement: new El('html'), activeElement: new El(),
    querySelector: node, getElementById: id => node(`#${id}`), querySelectorAll: () => [],
    createElement: tag => { const el = new El(tag); el.top = () => 700 - messages.scrollTop; return el; },
    createElementNS: (_ns, tag) => new El(tag), createTextNode: text => ({textContent: String(text)}),
    addEventListener: (k, fn) => { (documentListeners[k] ||= []).push(fn); },
  };
  const form = node('#settings-form');
  const fields = {};
  form.elements = new Proxy(fields, {get: (t, k) => t[k] ||= new El('input')});
  const store = () => { const map = new Map(); return {getItem: k => map.has(k) ? map.get(k) : null, setItem: (k, v) => map.set(k, String(v)), removeItem: k => map.delete(k)}; };
  const intervals = new Map(); let timerId = 0;
  const requests = [];
  const timeouts = new Map();
  const replies = {};
  const context = {
    document, sessionStorage: store(), localStorage: store(), console,
    location: {hash: '', search: '', pathname: '/', hostname: 'boat.test', protocol: 'http:'}, history: {replaceState() {}},
    navigator: {userAgent: 'test'}, crypto: {randomUUID: () => 'id'}, URL, URLSearchParams, Headers, Intl, Date,
    AbortController, AbortSignal: {timeout: () => undefined}, FormData: class { entries() { return []; } },
    matchMedia: () => ({matches: false, addEventListener() {}}), addEventListener() {}, confirm: () => { throw new Error('no browser dialog expected'); },
    setTimeout: (fn, ms) => { if (ms <= 60) return setImmediate(fn); timeouts.set(++timerId, {fn, ms}); return timerId; }, clearTimeout: id => timeouts.delete(id),
    setInterval: (fn, ms) => { intervals.set(++timerId, {fn, ms}); return timerId; }, clearInterval: id => intervals.delete(id),
    fetch: (url, init = {}) => {
      requests.push({url, init});
      const reply = replies[url] ? replies[url]() : {status: 200, body: {}};
      return Promise.resolve(reply).then(({status = 200, body, down}) => {
        if (down) throw new TypeError('network');
        return {ok: status < 400, status, json: async () => body};
      });
    },
  };
  context.window = context;
  const moreItems = new El(); moreItems.className = 'more-items';
  node('.more-menu').appendChild(moreItems);
  node('#answer-mode').value = 'concise';
  document.body.dataset.view = 'overview';
  replies['/api/status'] = () => ({body: status()});
  replies['/health'] = () => ({body: {ready: true}});
  vm.createContext(context);
  vm.runInContext(source + `\nthis.__ui = {loadBoatStatus, fetchStatus, showStatus, signOutView, renderBoatStatus, ageText, ask, showView, loadInsights,
    addFeedbackControls, get polling() { return pollTimers.length; }};`, context);
  return {context, ui: context.__ui, node, requests, replies, intervals, timeouts, document, documentListeners, messages};
}

const settle = () => new Promise(resolve => setTimeout(resolve, 20));
function status(extra = {}) {
  return {cards: [{id: 'mode', label: 'Watch mode', value: 'Anchor watch', tone: 'normal', prompt: 'p'}], alerts: [], attention: [],
    reporting_count: 8, all_clear: true, condition: 'No reported issues', age_seconds: 5, freshness: 'current', system_status: 'OK', ...extra};
}
const row = (severity, extra = {}) => ({label: 'Battery', value: 'x', severity, reason: 'Battery charge is below 20 %', ...extra});
const headline = app => app.node('#boat-condition').textContent;
const tone = app => app.node('#overview-headline').dataset.tone;
const note = app => app.node('#observation-age').textContent;
const current = app => app.node('#owner-overview').dataset.current;
async function show(extra) {
  const app = boot(); await settle();
  app.replies['/api/status'] = () => ({body: status(extra)});
  await app.ui.loadBoatStatus(); await settle();
  return app;
}
const buttons = element => element.all(c => c.tagName === 'BUTTON').map(b => b.textContent);

// Boat Hub maintenance, all fictional.
const hubTask = {id: 7, title: 'Fictional oil change', due_date: '2030-05-01', notes: 'Fictional note', completed: false,
  due_status: 'scheduled', engine: 'port', interval_hours: 100, interval_days: 365, last_done_date: '2029-05-01',
  last_done_hours: 400, due_hours: null};
const SCHEDULE = ['engine', 'interval_hours', 'interval_days', 'last_done_date', 'last_done_hours', 'due_hours'];
const hubEngines = [{id: 'port', label: 'Port engine', hours: 450, source: 'meter', estimate: false, read_label: '1 May'},
  {id: 'starboard', label: 'Starboard engine', hours: 460, source: 'signalk', read_label: '1 May'}];
async function hub(extra = {}) {
  const app = boot(); await settle();
  app.replies['/api/insights'] = () => ({body: {status: status(), alerts: [], maintenance: [{...hubTask}], maintenance_available: true,
    maintenance_counts: {open: 1, overdue: 0}, ais: {targets: []}, engines: hubEngines, ...extra}});
  await app.ui.loadInsights();
  app.content = app.node('#insights-content');
  app.find = match => app.content.all(match);
  app.one = (match, what) => { const found = app.find(match); assert.equal(found.length, 1, what); return found[0]; };
  app.posts = url => app.requests.filter(r => r.url === url && r.init.method === 'POST').map(r => JSON.parse(r.init.body));
  return app;
}
const field = (form, text) => {
  const label = form.all(c => c.tagName === 'LABEL' && c.children[0].textContent === text);
  assert.equal(label.length, 1, `one "${text}" field`);
  return label[0].children[1];
};
const byClass = name => c => c.classList.contains(name);

const easyStatus = {passphrase_set: true, access_mode: 'easy'};
const openDialog = async app => { await app.node('#connect-open').fire('click'); await settle(); };
const posted = (app, url) => app.requests.filter(r => r.url === url).map(r => JSON.parse(r.init.body));
async function signedIn(token = 'kept-token', setup = () => {}) {
  const app = boot(); await settle();
  app.context.localStorage.setItem('boatChatDevice', token);
  setup(app);
  return app;
}

const tests = {
  async 'easy sign-in has one field, no remember box, and always remembers'() {
    const app = boot(); await settle();
    app.replies['/api/auth/status'] = () => ({body: easyStatus});
    await openDialog(app);
    assert.equal(app.node('#connect-passphrase-label').textContent, 'Boat code or crew passphrase');
    assert.equal(app.node('#connect-remember-row').hidden, true);
    app.replies['/api/auth/login'] = () => ({body: {device_token: 'easy-token', remember: true}});
    app.node('#connect-passphrase').value = 'kettle42wave';
    await app.node('#connect-form').fire('submit'); await settle();
    assert.equal(posted(app, '/api/auth/login')[0].remember, true);
    assert.equal(app.context.localStorage.getItem('boatChatDevice'), 'easy-token');
    app.replies['/api/auth/status'] = () => ({status: 503, body: {error: 'Cannot read right now.', access_mode: 'easy'}});
    await openDialog(app);
    assert.equal(app.node('#passphrase-block').hidden, false);
    assert.equal(app.node('#connect-message').textContent, 'Cannot read right now.');
  },
  async 'strict sign-in keeps its remember box'() {
    const app = boot(); await settle();
    app.replies['/api/auth/status'] = () => ({body: {passphrase_set: true}});
    await openDialog(app);
    assert.equal(app.node('#connect-passphrase-label').textContent, 'Passphrase');
    assert.equal(app.node('#connect-remember-row').hidden, false);
  },
  async 'a 503 keeps the stored token and a 401 drops it'() {
    const app = await signedIn();
    app.replies['/api/status'] = () => ({status: 503, body: {error: 'x'}});
    await app.ui.loadBoatStatus(); await settle();
    assert.equal(app.context.localStorage.getItem('boatChatDevice'), 'kept-token');
    app.replies['/api/status'] = () => ({status: 401, body: {error: 'x'}});
    await app.ui.loadBoatStatus(); await settle();
    assert.equal(app.context.localStorage.getItem('boatChatDevice'), null);
  },
  async 'a late refusal of an old token does not erase the new one'() {
    const app = await signedIn('old-token');
    let answer;
    app.replies['/api/status'] = () => new Promise(resolve => { answer = resolve; });
    const late = app.ui.loadBoatStatus(); await settle();
    app.context.localStorage.setItem('boatChatDevice', 'new-token');
    answer({status: 401, body: {}}); await late; await settle();
    assert.equal(app.context.localStorage.getItem('boatChatDevice'), 'new-token');
  },
  async 'a pairing link on a signed-in device keeps its token'() {
    const app = await signedIn('kept-token', app => { app.replies['/api/auth/pair'] = () => ({body: {already_signed_in: true}}); });
    app.context.PAIR = 'ABCDE-FGHJK';
    await vm.runInContext('redeemPairing(PAIR, true)', app.context); await settle();
    assert.equal(posted(app, '/api/auth/pair')[0].from_link, true);
    assert.equal(app.context.localStorage.getItem('boatChatDevice'), 'kept-token');
    assert.equal(app.node('#connect-dialog').open, false);
  },
  async 'Edit opens a task with its schedule and saves every field'() {
    const app = await hub();
    await app.one(c => c.attrs['aria-label'] === 'Edit task: Fictional oil change', 'one Edit button').fire('click');
    const form = app.one(byClass('task-form'), 'the edit form');
    assert.equal(field(form, 'Engine').value, 'port');
    assert.equal(field(form, 'Service interval (engine hours)').value, 100);
    field(form, 'Task').value = 'Fictional oil and filter';
    field(form, 'Service interval (days)').value = '180';
    field(form, 'Due at (engine hours)').value = '500';
    await form.fire('submit'); await settle();
    const [body, more] = app.posts('/api/maintenance');
    assert.equal(more, undefined);
    assert.equal(body.id, 7);
    assert.equal(body.title, 'Fictional oil and filter');
    assert.deepEqual(SCHEDULE.map(key => String(body[key])), ['port', '100', '180', '2029-05-01', '400', '500']);
    assert.deepEqual([body.due_date, body.notes], ['2030-05-01', 'Fictional note']);
  },
  async 'a new task can carry an engine-hour schedule'() {
    const app = await hub({maintenance: []});
    const form = app.one(byClass('maintenance-form'), 'the add form');
    const more = form.all(c => c.tagName === 'DETAILS');
    assert.equal(more.length, 1, 'the optional schedule section');
    assert.match(more[0].textContent, /Engine hours and service interval \(optional\)/);
    form.all(c => c.attrs['aria-label'] === 'New maintenance task')[0].value = 'Fictional impeller';
    field(more[0], 'Engine').value = 'starboard';
    field(more[0], 'Service interval (engine hours)').value = '250';
    await form.fire('submit'); await settle();
    const [body] = app.posts('/api/maintenance');
    assert.equal(body.title, 'Fictional impeller');
    assert.deepEqual(SCHEDULE.map(key => body[key]), ['starboard', '250', '', '', '', '']);
  },
  async 'engine hours are asked for only where Signal K does not give them'() {
    const app = await hub();
    const form = app.one(byClass('meter-form'), 'one hour meter form, for the port engine');
    field(form, 'Port engine hour meter').value = '455';
    field(form, 'Read on').value = '2030-04-02';
    await form.fire('submit'); await settle();
    assert.deepEqual(app.posts('/api/maintenance/meter'), [{engine: 'port', hours: '455', read_date: '2030-04-02'}]);
    const unavailable = await hub({maintenance: [], maintenance_available: false});
    assert.equal(unavailable.find(byClass('meter-form')).length, 0, 'no saving while records are unavailable');
  },
  async 'recording a service asks for the hours and says what was recorded, once'() {
    const app = await hub();
    app.replies['/api/maintenance'] = () => app.posts('/api/maintenance').length === 1
      ? {status: 409, body: {error: 'Enter the engine hours at this service.', needs_hours: true}}
      : {body: {task: {...hubTask}, recorded: {date: '2030-04-02', hours: 455}}};
    const check = app.one(c => c.attrs['aria-label'] === 'Mark done: Fictional oil change', 'one tick box');
    check.checked = true; await check.fire('change'); await settle();
    const form = app.one(byClass('task-form'), 'the hours form');
    field(form, 'Engine hours at this service').value = '455';
    await form.fire('submit'); await settle();
    const bodies = app.posts('/api/maintenance');
    assert.deepEqual(bodies.map(b => [b.id, b.completed, b.completion_hours]), [[7, true, undefined], [7, true, '455']]);
    const notices = () => app.find(c => c.attrs.role === 'status' && /Recorded Fictional oil change/.test(c.textContent));
    assert.equal(notices().length, 1, 'the service recorded notice');
    assert.equal(notices()[0].textContent, 'Recorded Fictional oil change as done on 2030-04-02 at 455 engine hours. It stays open for the next service. Use Edit to correct this.');
    await app.ui.loadInsights();
    assert.equal(notices().length, 0, 'shown once');
  },
  async 'browser alerts follow what is new or worse, not a changing number'() {
    const app = await show();
    const sent = [];
    const context = app.context;
    context.Notification = class { constructor(title, options) { sent.push(options.body); } static permission = 'granted'; };
    context.localStorage.setItem('boatChatBrowserAlerts', 'on');
    context.localStorage.setItem('boatChatAlertSignature', 'Boat:ok|Weather risk:high');   // stored by 0.19
    const see = async attention => {
      app.replies['/api/insights'] = () => ({body: {status: status({attention}), alerts: [], maintenance: [], maintenance_counts: {open: 0, overdue: 0}, ais: {targets: []}}});
      await app.ui.loadInsights();
      return sent.length;
    };
    const battery = row('warning', {reason: 'Battery charge is below 20 %'});
    assert.equal(await see([battery]), 0, 'an older stored value is a new baseline');
    assert.equal(await see([{...battery, reason: 'Battery charge is below 9.5 %'}]), 0, 'a changing number');
    const signalk = (...alarms) => row('warning', {label: 'Signal K alarm', reason: `${alarms[0]} and ${alarms.length - 1} more.`, alarms});
    assert.equal(await see([battery, signalk('Alarm: fire 1')]), 1);
    assert.match(sent[0], /Battery: Battery charge is below 20 %/);
    assert.equal(await see([battery, signalk('Alarm: fire 1', 'Alarm: fire 2')]), 2, 'a second alarm');
    assert.equal(await see([battery, signalk('Alarm: fire 1', 'Alarm: fire 2', 'Warn: depth')]), 3, 'a third');
    assert.equal(await see([battery, signalk('Alarm: fire 1', 'Alarm: fire 2')]), 3, 'one cleared');
    assert.equal(await see([battery, signalk('Alarm: fire 7')]), 3, 'another cleared');
    assert.equal(await see([battery, signalk('Emergency: fire 7')]), 4, 'worse');
    assert.equal(await see([battery, row('notice', {label: 'Maintenance', reason: '1 job is overdue'})]), 4, 'notices do not notify');
    app.replies['/api/insights'] = () => ({body: {insights: [], diagnostic: 'Readings are being refreshed.'}});
    await app.ui.loadInsights();
    assert.equal(await see([battery]), 4, 'a reply without a status keeps the last set');
    assert.equal(await see([battery, row('unknown', {label: 'Fuel'})]), 5);
  },
  async 'a Signal K alert is one thing to look at, without a jobs button'() {
    const app = await show({all_clear: false, condition: 'Needs attention', attention: [row('notice', {label: 'Signal K notice', reason: 'Alert: sample.', prompt: 'Show active warnings'})]});
    assert.equal(headline(app), '1 thing needs attention');
    assert.equal(tone(app), 'notice');
    assert.deepEqual(buttons(app.node('#owner-attention')), ['Explain']);
  },
  async 'all clear is the only green state'() {
    const app = await show();
    assert.equal(headline(app), 'Nothing needs attention');
    assert.equal(tone(app), 'clear');
    assert.equal(note(app), 'Based on 8 checks. Updated just now.');
    assert.equal(app.node('#sr-announcer').textContent, 'Nothing needs attention');
    app.node('#sr-announcer').textContent = '';
    await app.ui.loadBoatStatus(); await settle();
    assert.equal(app.node('#sr-announcer').textContent, '', 'a refresh does not repeat the headline');
  },
  async 'watch mode alone is not green'() {
    const app = await show({all_clear: false, reporting_count: 0, condition: 'Status incomplete'});
    assert.equal(headline(app), 'Some checks are not reporting');
    assert.notEqual(tone(app), 'clear');
  },
  async 'attention counts every entry and follows the worst severity'() {
    const attention = [row('warning', {prompt: 'Tell me about the battery'}), row('unknown')];
    const app = await show({all_clear: false, condition: 'Needs attention', attention});
    assert.equal(headline(app), '2 things need attention');
    assert.equal(tone(app), 'warning');
    const list = app.node('#owner-attention');
    assert.equal(list.children.length, 2);
    assert.deepEqual(buttons(list), ['Explain'], 'only a row with a question has a button');
    const notice = await show({all_clear: false, condition: 'Needs attention', attention: [row('notice', {label: 'Maintenance', reason: '1 job is overdue'})]});
    assert.equal(headline(notice), '1 thing needs attention');
    assert.equal(tone(notice), 'notice');
    assert.deepEqual(buttons(notice.node('#owner-attention')), ['Open jobs']);
  },
  async 'nothing checked and unavailable states'() {
    const empty = await show({all_clear: false, reporting_count: 0, condition: 'Nothing is being checked yet', setup_guidance: 'Set up a check.'});
    assert.equal(headline(empty), 'Nothing is being checked yet');
    assert.equal(empty.node('#condition-detail').textContent, 'Set up a check.');
    const broken = boot(); await settle(); broken.replies['/api/status'] = () => ({status: 500, body: {}});
    await broken.ui.loadBoatStatus(); await settle();
    assert.equal(headline(broken), 'Boat checks are unavailable');
    assert.equal(tone(broken), 'neutral');
  },
  async 'the first paint says it is checking, not green'() {
    const html = fs.readFileSync(path.join(__dirname, '..', 'boat-chat', 'static', 'index.html'), 'utf8');
    assert.match(html, /id="overview-headline" class="overview-heading" data-tone="neutral"/);
    assert.match(html, /<h2 id="boat-condition">Checking your boat…<\/h2>/);
  },
  async 'data older than 10 minutes is not green or current'() {
    const app = await show({age_seconds: 700});
    assert.notEqual(tone(app), 'clear');
    assert.equal(headline(app), 'Some checks are not reporting');
    assert.equal(current(app), 'false');
    assert.match(note(app), /^Showing what we knew at .+\.$/);
    const alarm = await show({age_seconds: 700, all_clear: false, condition: 'Needs attention', attention: [row('warning')]});
    assert.equal(headline(alarm), '1 thing needs attention', 'an old alarm is not hidden');
  },
  async 'unreachable boat'() {
    const never = boot(); await settle(); never.ui.signOutView('x'); never.replies['/api/status'] = () => ({down: true});
    await never.ui.loadBoatStatus(); await settle();
    assert.equal(headline(never), "Can't reach your boat");
    const app = await show();
    app.replies['/api/status'] = () => ({down: true});
    await app.ui.loadBoatStatus(); await settle();
    assert.equal(headline(app), "Can't reach your boat");
    assert.equal(tone(app), 'neutral');
    assert.match(note(app), /^Showing what we knew at .+\.$/);
    assert.equal(current(app), 'false');
    assert.equal(app.node('#refresh-status').textContent, 'Retry now');
    assert.match(app.node('#boat-status-strip').textContent, /Last known/);
    app.replies['/api/status'] = () => ({body: status()});
    await app.ui.loadBoatStatus(); await settle();
    assert.equal(tone(app), 'clear');
    assert.equal(current(app), 'true');
  },
  async 'no overlapping requests and no old reply over a newer one'() {
    const app = await show();
    let release;
    app.replies['/api/status'] = () => new Promise(resolve => { release = resolve; });
    const slow = app.ui.loadBoatStatus();
    const count = app.requests.length;
    await app.ui.loadBoatStatus();
    assert.equal(app.requests.length, count, 'no second request while one is running');
    app.replies['/api/status'] = () => ({body: status({all_clear: false, condition: 'Needs attention', attention: [row('warning')]})});
    app.ui.showStatus(await app.ui.fetchStatus());
    release({body: status()}); await slow;
    assert.equal(headline(app), '1 thing needs attention');
    app.replies['/api/status'] = () => new Promise(resolve => { release = resolve; });
    const late = app.ui.loadBoatStatus();
    await app.node('#disconnect-device').fire('click');
    release({body: status()}); await late;
    assert.equal(headline(app), 'Connect to your boat', 'a reply that lands after Disconnect is dropped');
  },
  async 'an old refusal before a sign-in reply does not lose the sign-in'() {
    const app = await show();
    app.replies['/api/status'] = () => ({status: 401, body: {}});
    const refused = await app.ui.fetchStatus();
    app.replies['/api/status'] = () => ({body: status()});
    const signedIn = await app.ui.fetchStatus();
    app.ui.showStatus(refused); app.ui.showStatus(signedIn);
    assert.equal(headline(app), 'Nothing needs attention');
  },
  async 'unknown age is not current'() {
    const app = await show({age_seconds: null, all_clear: false, condition: 'Status incomplete'});
    assert.equal(current(app), 'false');
    assert.equal(note(app), 'Update time unavailable.');
  },
  async 'header chip, battery lines and setup count'() {
    const setup = ['Boat', 'Charging'].map(label => ({id: label, label, value: 'Not set up', tone: 'neutral'}));
    const battery = {id: 'battery', label: 'Battery', value: 'House 2 Bank 82 % \u00b7 12.80 V\nStart not reporting', tone: 'normal', source_age_seconds: 5};
    const app = await show({cards: [...setup, battery]});
    const chip = () => [app.node('#status').textContent, app.node('#status').className];
    assert.deepEqual(chip(), ['Connected', '']);
    const [card] = app.node('#boat-status-strip').children;
    assert.equal(card.dataset.multiline, 'true');
    const value = card.children[1];
    assert.equal(value.attrs['aria-label'], battery.value);
    assert.equal(value.children[0].children[0].textContent, 'House 2 Bank');
    assert.equal(value.children[0].children[1].textContent, '82 % \u00b7 12.80 V');
    assert.ok(value.children[1].classList.contains('fallback'));
    assert.match(card.textContent, /\u00b7 +under 1 min ago/);
    assert.equal(app.node('#setup-readings-summary').textContent, '2 more readings can be set up.');
    assert.deepEqual(app.node('#setup-readings-list').children.map(c => c.textContent), ['Boat', 'Charging']);
    app.replies['/api/status'] = () => ({body: status({unavailable_count: 1})});
    await app.ui.loadBoatStatus(); assert.deepEqual(chip(), ['Limited data', '']);
    app.replies['/api/status'] = () => ({body: status({age_seconds: 700})});
    await app.ui.loadBoatStatus(); assert.deepEqual(chip(), ['Status outdated', 'is-busy']);
    app.replies['/api/status'] = () => ({down: true});
    await app.ui.loadBoatStatus(); assert.deepEqual(chip(), ['Offline', '']);
    assert.equal(app.node('#owner-overview').dataset.connection, 'offline');
  },
  async 'polling every 60 s only while visible'() {
    const app = await show();
    assert.ok([...app.intervals.values()].some(t => t.ms === 60000));
    app.document.hidden = true; app.documentListeners.visibilitychange.forEach(fn => fn());
    assert.equal(app.ui.polling, 0);
    assert.ok(![...app.intervals.values()].some(t => t.ms === 30000));
    const before = app.requests.length;
    app.document.hidden = false; app.documentListeners.visibilitychange.forEach(fn => fn());
    await settle();
    assert.equal(app.ui.polling, 2);
    assert.ok(app.requests.slice(before).some(r => r.url === '/api/status'), 'checks at once on return');
  },
  async 'an answer is shown from its top'() {
    for (const [scrolledAway, expected] of [[false, 692], [true, 100]]) {
      const app = await show();
      let release;
      app.replies['/api/chat'] = () => new Promise(resolve => { release = resolve; });
      Object.assign(app.messages, {scrollHeight: 2000, clientHeight: 500});
      const asked = app.ui.ask('How is my boat?');
      app.messages.scrollTop = scrolledAway ? 100 : 1500;
      release({body: {answer: 'Fine.'.repeat(400), request_id: 'r1'}}); await asked;
      assert.equal(app.messages.scrollTop, expected, scrolledAway ? 'left where the owner scrolled' : 'top of the answer');
    }
  },
  async 'feedback keeps the three ratings'() {
    const app = await show();
    const sent = () => app.requests.filter(r => r.url === '/api/feedback').map(r => JSON.parse(r.init.body).rating);
    for (const rating of ['helpful', 'incomplete', 'wrong']) {
      const item = new El();
      app.ui.addFeedbackControls(item, 'r1', 'q');
      const [controls, noteForm] = item.children;
      assert.deepEqual(buttons(controls).slice(0, 2), ['Helpful', 'Not right']);
      if (rating === 'helpful') await controls.children[0].fire('click');
      else {
        await controls.children[1].fire('click');
        noteForm.all(c => c.value === rating)[0].checked = true;
        await noteForm.fire('submit');
      }
      await settle();
    }
    assert.deepEqual(sent(), ['helpful', 'incomplete', 'wrong']);
  },
  async 'unreadable owner records are never an empty list'() {
    const app = await show();
    const content = app.node('#insights-content');
    const base = {status: status(), alerts: [], maintenance: [], maintenance_counts: {open: 0, overdue: 0}, ais: {targets: []}};
    for (const body of [{...base, maintenance_available: false}, {insights: [], diagnostic: 'Readings are being refreshed.'}]) {
      app.replies['/api/insights'] = () => ({body});
      await app.ui.loadInsights();
      assert.match(content.textContent, /cannot be opened|could not be shown/);
      assert.doesNotMatch(content.textContent, /No maintenance tasks/);
    }
    app.replies['/api/insights'] = () => ({body: {...base, maintenance_available: false, maintenance_message: 'Records cannot be read. Run the status command.'}});
    await app.ui.loadInsights();
    assert.match(content.textContent, /Records cannot be read\. Run the status command\./);
    assert.doesNotMatch(content.textContent, /cannot be opened right now/);
  },
  async 'jobs come first with overdue at the top, and old positions are marked'() {
    const app = await show();
    app.replies['/api/insights'] = () => ({body: {status: status(), alerts: [], maintenance_available: true, maintenance_counts: {open: 2, overdue: 1},
      maintenance: [{title: 'Check chain', due_status: 'none'}, {title: 'Impeller', due_status: 'overdue'}],
      ais: {target_count: 2, targets: [{name: 'Sample A', distance_nm: 1, bearing_deg: 10, position_age_minutes: 40, position_stale: true},
        {name: 'Sample B', distance_nm: 2, bearing_deg: 20}]},
      position: {label: '0.00000, 0.00000', age_seconds: 190, stale: false}}});
    await app.ui.loadInsights();
    const content = app.node('#insights-content');
    assert.deepEqual(content.children.map(c => c.children[0].textContent.split(' · ')[0]),
      ['Maintenance jobs', 'Last trip', 'Nearby vessels', 'Your position']);
    const text = content.textContent;
    assert.ok(text.indexOf('Impeller') < text.indexOf('Check chain'));
    assert.match(text, /position 40 min ago +Old/);
    assert.match(text, /position age not reported/);
    assert.match(text, /From readings saved under 1 min ago/);
    app.replies['/api/insights'] = () => ({body: {status: status({age_seconds: null}), alerts: [], maintenance: [], ais: {targets: []},
      position: {label: '0.00000, 0.00000', age_seconds: null, stale: true}}});
    await app.ui.loadInsights();
    assert.match(content.textContent, /When these readings were saved is unknown\./);
  },
  async 'your position shows the age of its own fix'() {
    const app = await show();
    const card = async position => {
      app.replies['/api/insights'] = () => ({body: {status: status(), alerts: [], maintenance: [], ais: {targets: []},
        position: {label: '0.00000, 0.00000', ...position}}});
      await app.ui.loadInsights();
      return app.node('#insights-content').children.at(-1);
    };
    const marks = element => element.all(c => c.className === 'due-badge').map(c => c.textContent);
    const fresh = await card({age_seconds: 190, stale: false});
    assert.match(fresh.textContent, /Position 3 min ago/);
    assert.deepEqual(marks(fresh), []);
    const old = await card({age_seconds: 2400, stale: true});
    assert.match(old.textContent, /Position 40 min ago +Old/);
    assert.deepEqual(marks(old), ['Old']);
    const unknown = await card({age_seconds: null, stale: true});
    assert.match(unknown.textContent, /Position age not reported/);
    assert.deepEqual(marks(unknown), []);
    assert.doesNotMatch(unknown.textContent, /time of the position fix/);
  },
  async 'clear needs a second press, which lapses and is dropped with the menu'() {
    const app = boot(); await settle();
    const button = app.node('#clear-chat'), menu = app.node('#chat-more');
    const cleared = () => app.requests.filter(r => r.url === '/api/session/clear').length;
    const armed = () => [...app.timeouts.values()].filter(t => t.ms === 5000);
    app.replies['/api/chat'] = () => ({body: {answer: 'Fictional answer.'}});
    await app.ui.ask('Question');
    const press = async () => { menu.open = true; await button.fire('click'); await settle(); };
    await press();
    assert.equal(button.textContent, 'Confirm clear');
    assert.equal(menu.open, true, 'the menu stays open between presses');
    assert.match(app.node('#sr-announcer').textContent, /Confirm clear/);
    assert.equal(cleared(), 0);
    armed()[0].fn();
    assert.equal(button.textContent, 'Clear', 'lapses after 5 seconds');
    await press();
    assert.equal(cleared(), 0, 'a press after the lapse only arms again');
    menu.open = false; await menu.fire('toggle');
    assert.equal(button.textContent, 'Clear', 'closing the menu disarms');
    assert.equal(armed().length, 0);
    await press();
    assert.equal(cleared(), 0);
    await press();
    assert.equal(cleared(), 1);
    assert.equal(menu.open, false);
    assert.equal(armed().length, 0);
    assert.doesNotMatch(app.messages.textContent, /Fictional answer/);
    await press();
    assert.equal(cleared(), 2, 'an empty conversation clears at once');
  },
  async 'the composer menu is named Options and the header menu More'() {
    const html = fs.readFileSync(path.join(__dirname, '..', 'boat-chat', 'static', 'index.html'), 'utf8');
    assert.match(html, /<details id="chat-more" class="chat-more">\s*<summary>Options<\/summary>/);
    assert.match(html, /<summary aria-label="More actions">More<\/summary>/);
  },
  async 'focused launch topics stay editable and phone navigation is present'() {
    const html = fs.readFileSync(path.join(__dirname, '..', 'boat-chat', 'static', 'index.html'), 'utf8');
    assert.match(source, /TOPIC_PROMPTS/);
    assert.match(source, /prefillTopic\(TOPIC_FRAGMENT\)/);
    assert.match(source, /showView\("chat"\)/);
    assert.match(html, /id="phone-home"/); assert.match(html, /id="phone-ask"/); assert.match(html, /id="phone-more"/);
    assert.match(html, /What changed overnight\?/); assert.match(html, /Why did it drop\?/); assert.match(html, /Last full charge/);
  },
};

(async () => {
  let failed = 0;
  for (const [name, run] of Object.entries(tests)) {
    try { await run(); } catch (error) { failed += 1; console.error(`FAIL ${name}\n${error.stack}`); }
  }
  console.log(`${Object.keys(tests).length - failed} of ${Object.keys(tests).length} Boat Chat UI checks passed`);
  process.exit(failed ? 1 : 0);
})();
