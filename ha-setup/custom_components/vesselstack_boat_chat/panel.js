/* VesselStack Home Assistant panel: Boat Chat. */
(() => {
  const TAG = 'vesselstack-boat-chat';
  const API_PATH = '/api/vesselstack_boat_chat/ask';

  const loopbackHost = (hostname) => {
    const host = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '');
    return host === 'localhost' || host.endsWith('.localhost') || host === '::1'
      || /^127(?:\.\d{1,3}){3}$/.test(host);
  };

  class VesselStackBoatChat extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: 'open' });
      this._hass = null;
      this._userKey = null;
      this._code = '';
      this._conversationId = this._randomConversationId();
      this._requestId = 0;
      this._mounted = false;
    }

    set hass(value) {
      const oldKey = this._userKey;
      this._hass = value;
      this._userKey = value && value.user
        ? (value.user.id || value.user.name || value.user.email || null)
        : null;
      if (oldKey !== this._userKey) this._lock();
    }

    get hass() { return this._hass; }

    connectedCallback() {
      if (this._mounted) return;
      this._mounted = true;
      this._render();
    }

    disconnectedCallback() {
      this._mounted = false;
      this._requestId += 1;
      this._code = '';
      this._conversationId = this._randomConversationId();
      if (this._els) {
        this._els.code.value = '';
        this._els.conversation.textContent = '';
        this._els.question.value = '';
        this._els.loading.textContent = '';
        this._els.ask.disabled = false;
      }
    }

    _randomConversationId() {
      const bytes = new Uint8Array(16);
      if (!globalThis.crypto || typeof globalThis.crypto.getRandomValues !== 'function') {
        throw new Error('Secure random values are unavailable.');
      }
      globalThis.crypto.getRandomValues(bytes);
      return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    }

    _render() {
      this.shadowRoot.innerHTML = `
        <style>
          :host { display:block; height:100%; overflow-y:auto; overflow-x:hidden; color:var(--primary-text-color,var(--text-primary-color)); background:var(--primary-background-color,var(--lovelace-background)); min-height:100%; font-family:var(--paper-font-body1_-_font-family,var(--ha-font-family,system-ui,sans-serif)); }
          .shell { box-sizing:border-box; width:min(100%,760px); margin:0 auto; padding:clamp(16px,4vw,32px); }
          header { display:flex; align-items:center; gap:12px; margin-bottom:22px; }
          .menu { flex:0 0 auto; width:40px; height:40px; padding:0; border:0; color:var(--primary-text-color,var(--text-primary-color)); background:transparent; }
          h1 { margin:0; font-size:clamp(1.35rem,3vw,1.8rem); line-height:1.2; color:var(--primary-text-color,var(--text-primary-color)); }
          .subtle { color:var(--secondary-text-color,var(--text-secondary-color)); font-size:.9rem; }
          .card { background:var(--card-background-color,var(--primary-background-color)); border:1px solid var(--divider-color,var(--ha-card-border-color)); border-radius:16px; padding:clamp(16px,3vw,24px); box-shadow:var(--ha-card-box-shadow); }
          .conversation { display:grid; gap:14px; margin-bottom:18px; }
          .conversation:empty { display:none; }
          .message { border-radius:12px; padding:12px 14px; white-space:pre-wrap; overflow-wrap:anywhere; }
          .question { background:var(--secondary-background-color,var(--card-background-color)); }
          .answer { background:var(--primary-background-color,var(--card-background-color)); border:1px solid var(--divider-color,var(--ha-card-border-color)); }
          .label { display:block; margin-bottom:5px; color:var(--secondary-text-color,var(--text-secondary-color)); font-size:.78rem; font-weight:600; letter-spacing:.03em; text-transform:uppercase; }
          .time { color:var(--secondary-text-color,var(--text-secondary-color)); font-size:.78rem; margin-top:8px; }
          .evidence { margin:12px 0 0; padding:10px 12px; border-top:1px solid var(--divider-color,var(--ha-card-border-color)); }
          .evidence-item { margin:7px 0; }
          .evidence-item strong { color:var(--primary-text-color,var(--text-primary-color)); }
          .notice { min-height:1.3em; margin:0 0 12px; color:var(--error-color,var(--text-error-color)); }
          .notice:empty { display:none; }
          .notice[data-kind="info"] { color:var(--secondary-text-color,var(--text-secondary-color)); }
          label { display:block; margin:0 0 7px; font-weight:600; }
          input, textarea { box-sizing:border-box; width:100%; max-width:100%; border:1px solid var(--input-ink-color,var(--divider-color,var(--ha-card-border-color))); border-radius:10px; padding:11px 12px; color:var(--primary-text-color,var(--text-primary-color)); background:var(--text-input-field-color,var(--card-background-color)); font:inherit; }
          textarea { min-height:92px; resize:vertical; }
          input:focus, textarea:focus, button:focus-visible { outline:2px solid var(--focus-color,var(--primary-color)); outline-offset:2px; }
          .actions { display:flex; flex-wrap:wrap; gap:10px; margin-top:12px; }
          button { border:1px solid transparent; border-radius:10px; padding:10px 15px; cursor:pointer; font:inherit; font-weight:600; }
          .primary { color:var(--primary-background-color,var(--card-background-color)); background:var(--primary-text-color,var(--text-primary-color)); }
          .secondary { color:var(--primary-color,var(--text-primary-color)); background:transparent; border-color:var(--primary-color,var(--text-primary-color)); }
          button[disabled] { cursor:wait; opacity:.55; }
          .loading { min-height:1.3em; margin:10px 0 0; color:var(--primary-text-color,var(--text-primary-color)); }
          .loading:empty { display:none; }
          .access { margin-bottom:18px; }
        </style>
        <main class="shell">
          <header><button class="menu" type="button" aria-label="Open Home Assistant menu"><ha-icon icon="mdi:menu"></ha-icon></button><div><h1>Boat Chat</h1><div class="subtle">Ask about your boat's latest readings</div></div></header>
          <section class="card" aria-label="Boat Chat">
            <div class="conversation" aria-live="polite"></div>
            <p class="notice" role="status"></p>
            <div class="access">
              <label for="access-code">Boat Chat access code</label>
              <input id="access-code" type="password" autocomplete="off" spellcheck="false" inputmode="text">
            </div>
            <label for="question">Your question</label>
            <textarea id="question" maxlength="2000" placeholder="How are the batteries looking?" aria-describedby="loading"></textarea>
            <div class="actions"><button class="primary ask" type="button">Ask</button><button class="secondary clear" type="button">Clear</button><button class="secondary lock" type="button">Lock</button></div>
            <p id="loading" class="loading" role="status" aria-live="assertive"></p>
          </section>
        </main>`;
      this._els = {
        conversation: this.shadowRoot.querySelector('.conversation'), notice: this.shadowRoot.querySelector('.notice'),
        access: this.shadowRoot.querySelector('.access'), code: this.shadowRoot.querySelector('#access-code'),
        question: this.shadowRoot.querySelector('#question'), ask: this.shadowRoot.querySelector('.ask'),
        clear: this.shadowRoot.querySelector('.clear'), lock: this.shadowRoot.querySelector('.lock'), loading: this.shadowRoot.querySelector('#loading')
      };
      this._els.menu = this.shadowRoot.querySelector('.menu');
      this._els.menu.addEventListener('click', () => this.dispatchEvent(new CustomEvent('hass-toggle-menu', { bubbles: true, composed: true })));
      this._els.ask.addEventListener('click', () => this._ask());
      this._els.clear.addEventListener('click', () => this._clear());
      this._els.lock.addEventListener('click', () => this._lock());
      this._els.question.addEventListener('keydown', event => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') this._ask(); });
      if (!this._safeToSendCode()) {
        this._els.code.disabled = true;
        this._setNotice('Boat Chat access codes require a secure Home Assistant connection, or HTTP on this computer.', '');
      }
    }

    _setNotice(text, kind) { this._els.notice.textContent = text || ''; this._els.notice.dataset.kind = kind || ''; }

    _showAccess() { this._els.access.hidden = false; this._els.code.focus(); }

    _safeToSendCode() {
      if (globalThis.isSecureContext === true) return true;
      const location = globalThis.location;
      return Boolean(location && location.protocol === 'http:' && loopbackHost(location.hostname));
    }

    _clear() {
      this._requestId += 1;
      this._conversationId = this._randomConversationId();
      this._els.conversation.textContent = '';
      this._els.question.value = '';
      this._setNotice('', '');
      this._els.loading.textContent = '';
      this._els.ask.disabled = false;
    }

    _lock() {
      this._requestId += 1;
      this._code = '';
      this._conversationId = this._randomConversationId();
      if (!this._els) return;
      this._els.code.value = '';
      this._els.access.hidden = false;
      this._els.conversation.textContent = '';
      this._els.question.value = '';
      this._els.loading.textContent = '';
      this._els.ask.disabled = false;
      this._setNotice('Boat Chat is locked.', 'info');
    }

    _appendMessage(role, text, answeredAt, evidence) {
      const item = document.createElement('article');
      item.className = `message ${role}`;
      const label = document.createElement('span'); label.className = 'label'; label.textContent = role === 'question' ? 'You' : 'Boat Chat'; item.append(label);
      const body = document.createElement('div'); body.textContent = text; item.append(body);
      if (role === 'answer') {
        const time = document.createElement('div'); time.className = 'time'; time.textContent = `Answered ${this._formatTime(answeredAt)}`; item.append(time);
        const details = document.createElement('div'); details.className = 'evidence';
        const heading = document.createElement('span'); heading.className = 'label'; heading.textContent = 'Readings used'; details.append(heading);
        if (!Array.isArray(evidence) || evidence.length === 0) { const none = document.createElement('div'); none.textContent = 'No separate reading details were returned.'; details.append(none); }
        else evidence.forEach(reading => {
          const row = document.createElement('div');
          row.className = 'evidence-item';
          const title = document.createElement('strong');
          title.textContent = reading && reading.label ? String(reading.label) : 'Reading';
          row.append(title);
          const detail = reading && reading.detail != null ? String(reading.detail) : '';
          const value = reading && reading.reading != null ? String(reading.reading) : '';
          if (detail) row.append(document.createTextNode(`: ${detail}`));
          if (value && value !== detail) row.append(document.createTextNode(detail ? ` (${value})` : `: ${value}`));
          if (value || (reading && reading.observed_at != null && reading.observed_at !== '')) {
            const observed = document.createElement('div');
            observed.className = 'time';
            observed.textContent = `Observed ${this._formatTime(reading && reading.observed_at)}`;
            row.append(observed);
          }
          details.append(row);
        });
        item.append(details);
      }
      this._els.conversation.append(item);
      item.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }

    _formatTime(value) {
      if (value === null || value === undefined || value === '') return 'time unavailable';
      const numeric = typeof value === 'number' || (typeof value === 'string' && /^\d+(?:\.\d+)?$/.test(value)) ? Number(value) : null;
      const date = new Date(numeric === null ? value : (numeric < 100000000000 ? numeric * 1000 : numeric));
      return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
    }

    async _ask() {
      if (this._els.ask.disabled) return;
      if (!this._hass || typeof this._hass.fetchWithAuth !== 'function') { this._setNotice('Home Assistant is not ready.', ''); return; }
      const message = this._els.question.value.trim();
      if (!message) { this._setNotice('Enter a question first.', ''); this._els.question.focus(); return; }
      if (!this._safeToSendCode()) {
        this._setNotice('Boat Chat needs a secure Home Assistant connection before sending an access code.', '');
        return;
      }
      const code = this._els.code.value.trim() || this._code;
      if (!code) { this._showAccess(); this._setNotice('Enter your Boat Chat access code.', ''); return; }
      this._code = code;
      const requestId = ++this._requestId;
      this._els.ask.disabled = true; this._els.loading.textContent = 'Boat Chat is thinking…'; this._setNotice('', '');
      try {
        const response = await this._hass.fetchWithAuth(API_PATH, { method:'POST', headers:{ 'X-Boat-Chat-Token':code, 'Content-Type':'application/json' }, body:JSON.stringify({ message, conversation:this._conversationId }) });
        if (requestId !== this._requestId || !this._mounted) return;
        if (response.status === 403) { this._code = ''; this._els.code.value = ''; this._showAccess(); this._setNotice('That access code was not accepted.', ''); return; }
        if (!response.ok) throw new Error('request failed');
        const data = await response.json();
        if (requestId !== this._requestId || !this._mounted) return;
        const answer = data && data.answer != null ? String(data.answer) : 'No answer was returned.';
        this._appendMessage('question', message); this._appendMessage('answer', answer, data.answered_at, data.evidence);
        if (this._els.question.value.trim() === message) this._els.question.value = '';
        this._els.code.value = ''; this._els.access.hidden = true;
        this._setNotice('', '');
      } catch (error) {
        if (requestId === this._requestId && this._mounted) this._setNotice('Boat Chat could not answer that. Check the connection and try again.', '');
      } finally { if (requestId === this._requestId) { this._els.ask.disabled = false; this._els.loading.textContent = ''; } }
    }
  }

  if (!customElements.get(TAG)) customElements.define(TAG, VesselStackBoatChat);
})();
