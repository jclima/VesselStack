// A pairing link carries its code in the fragment. Remove it from the address bar and history before anything is requested.
const TOPIC_PROMPTS = Object.freeze({battery:"Explain the battery reading and what changed.",fuel:"Explain the fuel reading and what changed.",engine:"Explain the engine reading and what changed.",temperature:"Explain the temperature reading and what changed.",bilge:"Explain the bilge alert and what changed.",network:"Explain the boat connection issue and what changed.",maintenance:"Explain the maintenance issue and what changed.",wind:"Explain the wind reading and what changed.",depth:"Explain the depth reading and what changed.",generator:"Explain the generator reading and what changed.",water:"Explain the water reading and what changed.",speed:"Explain the speed reading and what changed."});
const PAIR_FRAGMENT = (() => {
  try {
    const match = /(?:^|[#&])pair=([^&]*)/.exec(location.hash || "");
    if (!match) return "";
    const topic = /(?:^|[#&])topic=([^&]*)/.exec(location.hash || "");
    history.replaceState(null, "", location.pathname + location.search + (topic ? `#topic=${topic[1]}` : ""));
    return decodeURIComponent(match[1]);
  } catch { return ""; }
})();
const TOPIC_FRAGMENT = (() => {
  try {
    const match = /(?:^|[#&])topic=([^&]*)/.exec(location.hash || "");
    if (!match) return "";
    const code = decodeURIComponent(match[1]).toLowerCase();
    if (!Object.prototype.hasOwnProperty.call(TOPIC_PROMPTS, code)) return "";
    history.replaceState(null, "", location.pathname + location.search);
    return TOPIC_PROMPTS[code];
  } catch { return ""; }
})();
if (new URLSearchParams(window.location.search).get("embedded") === "ha") {
  document.documentElement.dataset.embedded = "ha";
}

const form = document.querySelector("#chat-form");
if ("ResizeObserver" in window) {
  const overview = document.querySelector("#owner-overview");
  new ResizeObserver(() => {
    overview.style.setProperty("--composer-height", `${form.offsetHeight}px`);
  }).observe(form, {box: "border-box"});
}
const input = document.querySelector("#message");
const messages = document.querySelector("#messages");
const announcer = document.querySelector("#sr-announcer");
const status = document.querySelector("#status");
const routeStatus = document.querySelector("#route-status");
const settingsDialog = document.querySelector("#settings-dialog");
const settingsForm = document.querySelector("#settings-form");
const settingsMessage = document.querySelector("#settings-message");
const sendButton = document.querySelector("#send-button");
const clearButton = document.querySelector("#clear-chat");
const answerMode = document.querySelector("#answer-mode");
const cancelButton = document.querySelector("#cancel-button");
const boatStatusStrip = document.querySelector("#boat-status-strip");
const capabilitiesDialog = document.querySelector("#capabilities-dialog");
const capabilitiesContent = document.querySelector("#capabilities-content");
const insightsDialog = document.querySelector("#insights-dialog");
const insightsContent = document.querySelector("#insights-content");
const aboutDialog = document.querySelector("#about-dialog");
const aboutTitle = document.querySelector("#about-title");
const aboutSafety = document.querySelector("#about-safety");
const SAFETY_STATEMENT = "VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.";
aboutTitle.textContent = "About VesselStack";
aboutSafety.textContent = SAFETY_STATEMENT;
const providerLabels = {
  local: "On the boat",
  codex_cli: "Codex CLI",
  claude_cli: "Claude CLI",
  openai: "OpenAI",
  vercel: "Vercel AI Gateway",
  bedrock: "AWS Bedrock",
  google: "Google",
  ollama: "Ollama",
  openai_compatible: "OpenAI compatible",
  anthropic: "Anthropic",
  xai: "xAI",
  openrouter: "OpenRouter",
};
const secretKeys = new Set([
  "BOAT_CHAT_SETTINGS_TOKEN",
  "BOAT_CHAT_ACCESS_TOKEN",
  "TELEGRAM_BOT_TOKEN",
  "TELEGRAM_ALLOWED_CHAT_IDS",
  "OPENAI_API_KEY",
  "AI_GATEWAY_API_KEY",
  "VERCEL_OIDC_TOKEN",
  "AWS_ACCESS_KEY_ID",
  "AWS_SECRET_ACCESS_KEY",
  "AWS_SESSION_TOKEN",
  "GOOGLE_API_KEY",
  "GEMINI_API_KEY",
  "GOOGLE_CLOUD_ACCESS_TOKEN",
  "GOOGLE_OAUTH_ACCESS_TOKEN",
  "BOAT_CHAT_API_KEY",
  "ANTHROPIC_API_KEY",
  "XAI_API_KEY",
  "OPENROUTER_API_KEY",
]);
const CUSTOM_MODEL = "__custom__";
const modelControls = {
  primary: {
    providerSelect: () => settingsForm.elements.BOAT_CHAT_PROVIDER,
    select: document.querySelector("#setting-model-select"),
    customWrap: document.querySelector("#setting-model-custom-wrap"),
    customInput: document.querySelector("#setting-model-custom"),
  },
  fallback: {
    providerSelect: () => settingsForm.elements.BOAT_CHAT_FALLBACK_PROVIDER,
    select: document.querySelector("#setting-fallback-model-select"),
    customWrap: document.querySelector("#setting-fallback-model-custom-wrap"),
    customInput: document.querySelector("#setting-fallback-model-custom"),
  },
};
let modelCatalog = { suggestions: {}, model_setting_key: {}, active: {} };
let loadedSettings = {};
function readConversation() {
  try {
    const saved = JSON.parse(sessionStorage.getItem("boatChatConversation") || "[]");
    return Array.isArray(saved) ? saved.filter(item => item && ["user", "assistant"].includes(item.role) && typeof item.content === "string").slice(-8) : [];
  } catch { return []; }
}
let conversation = readConversation();

function createSessionId() {
  if (typeof crypto?.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const random = new Uint32Array(4);
  if (typeof crypto?.getRandomValues === "function") {
    crypto.getRandomValues(random);
  } else {
    for (let index = 0; index < random.length; index += 1) {
      random[index] = Math.floor(Math.random() * 0x100000000);
    }
  }
  return `browser-${Date.now().toString(36)}-${Array.from(random, (value) => value.toString(36)).join("")}`;
}

let sessionId = sessionStorage.getItem("boatChatSessionId") || createSessionId();
sessionStorage.setItem("boatChatSessionId", sessionId);
answerMode.value = localStorage.getItem("boatChatAnswerMode") || "concise";
answerMode.addEventListener("change",()=>localStorage.setItem("boatChatAnswerMode",answerMode.value));
let activeController = null;
let progressTimer = null;
const CHAT_TIMEOUT_MS = 180000;

function announce(text) {
  // Separate polite live region: the conversation itself is not live, so restored
  // history and the per-second counter are never read out.
  announcer.textContent = "";
  window.setTimeout(() => { announcer.textContent = text; }, 60);
}
function accessCode() { try { return sessionStorage.getItem("boatChatAccessToken") || ""; } catch { return ""; } }
// Passphrase sign-in: a random device token, kept in localStorage when remembered and sessionStorage otherwise.
const DEVICE_KEY = "boatChatDevice";
function deviceToken() { try { return localStorage.getItem(DEVICE_KEY) || sessionStorage.getItem(DEVICE_KEY) || ""; } catch { return ""; } }
function clearDeviceToken() { try { localStorage.removeItem(DEVICE_KEY); sessionStorage.removeItem(DEVICE_KEY); } catch { /* storage may be blocked */ } }
function saveDeviceToken(token, remember) { clearDeviceToken(); try { (remember ? localStorage : sessionStorage).setItem(DEVICE_KEY, token); } catch { /* storage may be blocked */ } }
function hasAccess() { return Boolean(accessCode() || deviceToken()); }
const nativeFetch = window.fetch.bind(window);
window.fetch = async (input, init) => {
  const url = typeof input === "string" ? input : (input && input.url) || "";
  const token = url.startsWith("/api/") ? deviceToken() : "";
  if (token) {
    const headers = new Headers((init && init.headers) || {});
    if (!headers.has("X-Boat-Chat-Device")) headers.set("X-Boat-Chat-Device", token);
    init = { ...(init || {}), headers };
  }
  const response = await nativeFetch(input, init);
  // A rejected device token (revoked or expired) is forgotten so the sign-in screen can ask again.
  // Only the token that was refused: a late reply must not erase one saved while it was on its way.
  if (token && response.status === 401 && !url.startsWith("/api/auth/") && deviceToken() === token) clearDeviceToken();
  return response;
};
function describeHttpError(status, data) {
  if (status === 401) return "Connect this device to sign in.";
  if (status === 429 && !data?.error) return "Too many requests. Wait a minute, then try again.";
  return (data && typeof data.error === "string" && data.error) || `The boat returned an error (HTTP ${status}).`;
}
async function fetchJson(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => null);
  if (!response.ok) { const error = new Error(describeHttpError(response.status, data)); error.status = response.status; error.data = data; throw error; }
  if (data === null) throw new Error("The boat returned a response that could not be read.");
  return data;
}

function appendInline(parent, text) {
  // Deliberately small text-only markup parser. Never interpret model HTML.
  const parts = String(text).split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g);
  parts.forEach(part => {
    const bold = part.startsWith("**") && part.endsWith("**");
    const code = part.startsWith("`") && part.endsWith("`");
    if (bold || code) { const node = document.createElement(bold ? "strong" : "code"); node.textContent = bold ? part.slice(2, -2).replace(/(\d)%/g, "$1 %") : part.slice(1, -1); parent.appendChild(node); }
    else parent.appendChild(document.createTextNode(part.replace(/(\d)%/g, "$1 %")));
  });
}
function renderAnswer(parent, text) {
  const body = document.createElement("div"); body.className = "answer-body";
  let list = null;
  String(text).split("\n").forEach(line => {
    const bullet = line.match(/^\s*([-*]|\d+\.)\s+(.+)$/);
    if (bullet) {
      const type = /\d/.test(bullet[1]) ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== type) { list = document.createElement(type); body.appendChild(list); }
      const item = document.createElement("li"); appendInline(item, bullet[2]); list.appendChild(item); return;
    }
    list = null;
    if (!line.trim()) return;
    const heading = line.match(/^#{1,6}\s+(.+)$/);
    const row = document.createElement(heading ? "h3" : "p"); appendInline(row, heading ? heading[1] : line); body.appendChild(row);
  });
  parent.appendChild(body);
}
function addMessage(role, text) {
  const item = document.createElement("article");
  item.className = `message ${role}`;
  item.setAttribute("aria-label", role === "user" ? "Your question" : "Boat Chat answer");
  if (role === "assistant") renderAnswer(item, text); else item.textContent = text;
  messages.appendChild(item);
  messages.scrollTop = messages.scrollHeight;
  return item;
}
function readingAge(seconds) {
  if (!Number.isFinite(seconds)) return "time not reported";
  if (seconds < -60) return "time is in the future";
  if (seconds < 60) return "under 1 min ago";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  const days = Math.floor(seconds / 86400);
  return `${days} ${days === 1 ? "day" : "days"} ago`;
}

function boatTime(date, timeZone, reading = false) {
  if (!Number.isFinite(date.getTime())) return "time not reported";
  const options = {timeZone: timeZone || undefined};
  let day, clock;
  try {
    day = new Intl.DateTimeFormat("en-US", {...options, year:"numeric", month:"short", day:"numeric"});
    clock = new Intl.DateTimeFormat("en-GB", {...options, hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
  } catch {
    // A saved answer may use a zone this browser does not recognize.
    return date.toISOString().slice(0, 16).replace("T", " ") + " UTC";
  }
  const today = day.format(date) === day.format(Date.now());
  const prefix = today ? (reading ? "today " : "") : day.format(date).split(",")[0] + ", ";
  return prefix + clock.format(date);
}

function updateReadingSummary(summary) {
  const { answeredAt, timeZone, count, oldest, untimed, failed, proposalReadAt } = summary.dataset;
  const date = new Date(answeredAt || "");
  const stamp = Number.isFinite(date.getTime())
    ? `${failed ? "Tried at" : "Answered"} ${boatTime(date, timeZone)}.`
    : "Answer time not reported.";
  let note = "No boat readings were used.";
  if (proposalReadAt) note = `1 reading was used for the proposed change, read ${boatTime(new Date(proposalReadAt), timeZone, true)}.`;
  if (Number(count)) {
    note = `${count} ${count === "1" ? "reading" : "readings"}`;
    if (oldest) note += `, ${untimed ? "oldest timed reading" : "oldest"} ${readingAge(Date.now() / 1000 - Number(oldest))}`;
    if (untimed) note += `, time not reported for ${untimed}`;
    note += ".";
  }
  summary.textContent = `${stamp} ${note}`;
}

function addAnswerEvidence(item, experience, answeredAt, failed = false) {
  const evidence = Array.isArray(experience?.evidence) ? experience.evidence : [];
  // Older saved answers have only labels and display text.
  const readings = evidence.filter(row => row.reading || /reading|historical extrema/i.test(row.label));
  const times = readings.map(row => {
    if (row.reading) return row.observed_at;
    const stamp = row.detail?.match(/\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)/);
    return stamp ? Date.parse(stamp[0]) / 1000 : null;
  }).filter(Number.isFinite);
  const summary = document.createElement("p");
  summary.className = "answer-summary";
  summary.dataset.answeredAt = answeredAt || "";
  summary.dataset.timeZone = experience?.time_zone || "";
  if (failed) summary.dataset.failed = "true";
  summary.dataset.count = String(readings.length);
  const proposed = (Array.isArray(experience?.proposals) ? experience.proposals : []).find(row => row.read_at);
  if (proposed) summary.dataset.proposalReadAt = proposed.read_at;
  if (times.length) summary.dataset.oldest = String(Math.min(...times));
  if (readings.length > times.length) summary.dataset.untimed = String(readings.length - times.length);
  updateReadingSummary(summary);
  item.appendChild(summary);
  if (!evidence.length) return;
  const details = document.createElement("details"); details.className = "message-evidence";
  const title = document.createElement("summary"); title.textContent = "Sources and reading times"; details.appendChild(title);
  const list = document.createElement("ul");
  evidence.forEach(source => {
    const row = document.createElement("li");
    if (source.title) row.title = source.title;
    if (!["Current reading", "Signal K reading"].includes(source.label)) {
      const label = document.createElement("strong");
      label.textContent = `${source.label}: `;
      row.appendChild(label);
    }
    let detail = source.detail || "";
    if (source.source && Number.isFinite(source.observed_at)) {
      // Recompute "today" when a saved conversation is opened on another day.
      detail = `${source.value} · ${source.source} · ${boatTime(new Date(source.observed_at * 1000), experience.time_zone, true)}`;
    } else {
      detail = detail.replace(/\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)/g,
        stamp => boatTime(new Date(stamp), experience.time_zone, true));
    }
    row.appendChild(document.createTextNode(detail)); list.appendChild(row);
  });
  details.appendChild(list); item.appendChild(details);
}
const PROPOSAL_STATES = {
  pending: "Waiting for approval", approved: "Approved, being applied", applied: "Applied", rejected: "Rejected",
  expired: "Expired", failed: "Failed, not applied", cleaning: "Failed, being removed", undoing: "Being undone",
  undone: "Undone"
};
const PROPOSAL_FINAL = ["rejected", "expired", "failed", "undone"];
function proposalLine(parent, tag, text, className = "") {
  const node = document.createElement(tag); node.textContent = text;
  if (className) node.className = className;
  parent.appendChild(node); return node;
}
// The status shown here comes from the change service, never from the answer text. There is no approve control.
function proposalCard(proposal, timeZone = "") {
  const card = document.createElement("section");
  card.className = "proposal-card"; card.setAttribute("aria-label", "Proposed change");
  if (proposal.outcome !== "sent") {
    const refused = proposal.outcome === "refused";
    card.dataset.state = refused ? "refused" : "unconfirmed";
    proposalLine(card, "h3", refused ? "Proposal refused" : "Proposal not confirmed");
    if (proposal.message) proposalLine(card, "p", proposal.message);
    if (refused) proposalLine(card, "p", "Nothing was changed.");
    else if (!proposal.message) proposalLine(card, "p", "Check the Control Panel.");
    return card;
  }
  proposalLine(card, "h3", proposal.title ? `Proposed change: ${proposal.title}` : "An earlier proposed change");
  const status = proposalLine(card, "p", "", "proposal-status");
  status.setAttribute("role", "status");
  const show = state => {
    card.dataset.state = state;
    let text = PROPOSAL_STATES[state] || "Status not known. Check the Control Panel.";
    if (state === "pending" && Number.isFinite(proposal.expires_at)) {
      text += `, expires ${boatTime(new Date(proposal.expires_at * 1000), timeZone)}`;
    }
    if (status.textContent !== text) status.textContent = text;
  };
  if (Array.isArray(proposal.lines) && proposal.lines.length) {
    const list = document.createElement("ul");
    proposal.lines.forEach(line => proposalLine(list, "li", line));
    card.appendChild(list);
    if (proposal.reading) proposalLine(card, "p", `Reading when proposed: ${proposal.reading}, read ${boatTime(new Date(proposal.read_at), timeZone, true)}`);
    if (proposal.attestation) proposalLine(card, "p", `To approve, you confirm: ${proposal.attestation}`);
    if (proposal.note) proposalLine(card, "p", proposal.note, "proposal-note");
    if (proposal.notice) proposalLine(card, "p", proposal.notice, "proposal-notice");
  }
  proposalLine(card, "p", `Open the Control Panel, then Connect your AI, then Changes (${String(proposal.id).slice(0, 8)})`, "proposal-where");
  if (proposal.saved) status.textContent = "Checking the status…";
  else show(proposal.status);
  watchProposal(card, proposal, show, status);
  return card;
}
function proposalLost(card, lost) {
  let alarm = card.querySelector(".proposal-lost");
  if (lost && !alarm) {
    alarm = proposalLine(card, "p", "VesselStack cannot see this heater. It was last on. Check it now.", "proposal-lost");
    alarm.setAttribute("role", "alert");
  } else if (!lost && alarm) alarm.remove();
}
function watchProposal(card, proposal, show, status) {
  if (!/^[a-f0-9]{32}$/.test(proposal.id || "")) { status.textContent = "Status not known. Check the Control Panel."; return; }
  if (!proposal.saved && PROPOSAL_FINAL.includes(proposal.status)) return;
  let state = proposal.saved ? "" : proposal.status;
  let failures = 0;
  const later = delay => setTimeout(check, delay);
  const usual = () => state === "applied" ? 30000 : 6000;
  async function check() {
    if (!card.isConnected) return;
    // Nothing is asked for while the card is out of sight, so this can look again soon.
    if (document.hidden || card.offsetParent === null) { later(1500); return; }
    try {
      const headers = {}; const token = accessCode();
      if (token) headers["X-Boat-Chat-Token"] = token;
      const data = await fetchJson(`/api/agent/proposals/${proposal.id}`, {headers});
      state = String(data.status || "");
      if (Number.isFinite(data.expires_at)) proposal.expires_at = data.expires_at;
      proposal.status = state;
      failures = 0;
      show(state);
      proposalLost(card, data.lost === true);
    } catch (error) {
      // 401: the sign-in was refused and asking again cannot help. 404: the service no longer has it.
      if (error.status === 401 || error.status === 404) { status.textContent = "Status not known. Check the Control Panel."; return; }
      status.textContent = "Status not checked just now. Check the Control Panel.";
      failures += 1;
    }
    if (!PROPOSAL_FINAL.includes(state)) later(failures ? Math.min(30000, 6000 * 2 ** (failures - 1)) : usual());
  }
  later(proposal.saved ? 0 : usual());
}
function addProposals(item, experience) {
  (Array.isArray(experience?.proposals) ? experience.proposals : []).forEach(row => item.appendChild(proposalCard(row, experience.time_zone)));
}
// A saved conversation keeps only which proposal it was, so an old card cannot come back looking live.
function savedTurn(turn) {
  const rows = turn.experience?.proposals;
  if (!Array.isArray(rows)) return turn;
  const proposals = rows.map(row => ({outcome:row.outcome, id:row.id, saved:true, ...(row.read_at ? {read_at:row.read_at} : {})}));
  return {...turn, experience:{...turn.experience, proposals}};
}
function decorateAnswer(item, turn, question) {
  const verify = document.createElement("p");
  verify.textContent = "Verify before acting.";
  item.appendChild(verify);
  addProposals(item, turn.experience);
  addAnswerEvidence(item, turn.experience, turn.answered_at);
  addMetricCards(item, turn.experience?.metrics);
  addCharts(item, turn.experience?.charts);
  addFollowups(item, turn.experience?.followups);
  addFeedbackControls(item, turn.request_id, question, turn.session_id || sessionId);
}
function persistConversation() {
  try { sessionStorage.setItem("boatChatConversation", JSON.stringify(conversation.map(savedTurn))); return true; }
  catch { return false; }
}

function setStatus(text, state = "ready") {
  status.textContent = text;
  status.classList.toggle("is-busy", state === "busy");
  status.classList.toggle("is-error", state === "error");
}
// The header chip reports the same sources as the Overview (/health plus the boat
// status request), so the two can never contradict each other.
let healthState = "unknown";
function refreshConnectionStatus() {
  if (activeController) return;
  const signedOut = accessTokenRequired && !hasAccess();
  status.hidden = signedOut;
  if (signedOut) return;
  else if (statusError === "unavailable") setStatus("Unavailable");
  else if (connectionState === "offline" || healthState === "offline") setStatus("Offline");
  else if (connectionState === "connected" && lastBoatStatus) {
    if (isStatusOutdated()) setStatus("Status outdated", "busy");
    else if (lastBoatStatus.unavailable_count || lastBoatStatus.freshness === "outdated") setStatus("Limited data");
    else setStatus("Connected");
  } else setStatus("Checking…");
}

function providerName(value) {
  return providerLabels[value] || value || "none";
}

function hostedProvider(provider, ollamaLocal) {
  return Boolean(provider && provider !== "local" && !(provider === "ollama" && ollamaLocal));
}
function providerNotice(provider, ollamaLocal) {
  return hostedProvider(provider, ollamaLocal)
    ? `Answers are written by ${providerName(provider)}. Readings leave the boat. Position is withheld.`
    : "Answers are written on the boat.";
}
function setRoute(provider, fallbackProvider, ollamaLocal) {
  let note = providerNotice(provider, ollamaLocal);
  if (fallbackProvider && fallbackProvider !== provider && hostedProvider(fallbackProvider, ollamaLocal)) {
    note += ` If ${providerName(fallbackProvider)} steps in, readings leave the boat. Position is withheld.`;
  }
  routeStatus.textContent = note;
  routeStatus.hidden = false;
}

function clearRoute() {
  routeStatus.textContent = "";
  routeStatus.hidden = true;
}

function setBusy(isBusy) {
  sendButton.disabled = isBusy;
  clearButton.disabled = isBusy;
  cancelButton.hidden = !isBusy;
  sendButton.textContent = isBusy ? "Asking" : "Ask";
}
function prefillTopic(prompt) {
  if (!prompt || input.value.trim()) return;
  input.value = prompt; resizeInput(); showView("chat");
}

function addFollowups(messageElement, prompts) {
  if (!prompts?.length) return;
  const wrap = document.createElement("div"); wrap.className = "followups";
  prompts.forEach((prompt) => { const button=document.createElement("button"); button.type="button"; button.textContent=prompt; button.addEventListener("click",()=>ask(prompt)); wrap.appendChild(button); });
  messageElement.appendChild(wrap);
}

let statusBusy = false;
let lastBoatStatus = null;
let lastStatusReceived = 0;
let connectionState = "disconnected";
let statusError = ""; // "unreachable", "unavailable" or "" when the last request worked
let statusSequence = 0;
let statusApplied = 0; // replies numbered at or below this are too old to show
const STALE_SECONDS = 600;
let accessTokenRequired = false;
const connectDialog = document.querySelector("#connect-dialog");
// An answer is read from the top. It is aligned only if the owner was still at the end when it arrived.
let answerToShow = null;
let keyboardScroll = 0;
function nearEnd() { return messages.scrollHeight - messages.scrollTop - messages.clientHeight < 80; }
function showAnswerTop(item) {
  if (document.body.dataset.view !== "chat") { answerToShow = item; return; }
  clearTimeout(keyboardScroll); // a quick answer must not be scrolled away by the keyboard handler
  messages.scrollTop += item.getBoundingClientRect().top - messages.getBoundingClientRect().top - 8;
}
function showView(view) {
  document.body.dataset.view = view;
  if (view === "chat" && answerToShow) { const item = answerToShow; answerToShow = null; showAnswerTop(item); }
  [["overview", "#overview-open"], ["chat", "#chat-open"]].forEach(([name, selector]) => {
    const button = document.querySelector(selector);
    button.setAttribute("aria-pressed", String(view === name));
    if (view === name) button.setAttribute("aria-current", "page"); else button.removeAttribute("aria-current");
  });
  document.querySelector("#phone-home")?.setAttribute("aria-current", view === "overview" ? "page" : "false");
  document.querySelector("#phone-ask")?.setAttribute("aria-current", view === "chat" ? "page" : "false");
}
function updateAccessControls() {
  const connectButton = document.querySelector("#connect-open");
  connectButton.hidden = !accessTokenRequired;
  if (!accessTokenRequired && connectDialog.open) connectDialog.close();
}
function statusSeconds() {
  if (!lastBoatStatus) return null;
  const age = lastBoatStatus.age_seconds;
  const elapsed = Math.floor((Date.now() - lastStatusReceived) / 1000);
  return age == null ? null : age + elapsed;
}
function isStatusOutdated() {
  const seconds = statusSeconds();
  return seconds == null || seconds > STALE_SECONDS || connectionState !== "connected";
}
const HOME_ASSISTANT_PATHS = ["/lovelace/health", "/lovelace/anchor", "/lovelace/engines", "/lovelace/environment"];
function comparableHost(hostname) {
  return hostname.toLowerCase().replace(/^\[|\]$/g, "").replace(/\.$/, "");
}
function loopbackHost(hostname) {
  const host = comparableHost(hostname);
  return host === "localhost" || host.endsWith(".localhost") || host.startsWith("127.")
    || host === "::1" || /^::ffff:7f[0-9a-f]{2}:[0-9a-f]+$/.test(host);
}
function identifiableLanHost(hostname) {
  const host = comparableHost(hostname);
  if (host.endsWith(".local") || /^(?:f[cd]|fe[89ab])[0-9a-f]{1,2}:/.test(host)) return true;
  if (!/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)) return false;
  const [first, second] = host.split(".").map(Number);
  return first === 10 || (first === 192 && second === 168) || (first === 172 && second >= 16 && second <= 31);
}
function homeAssistantDestination(homeAssistant) {
  const missing = { guidance: "Check the Home Assistant address in Control Panel Settings." };
  if (!homeAssistant?.url) return missing;
  try {
    const configured = new URL(homeAssistant.url);
    if (!["http:", "https:"].includes(configured.protocol) || configured.username || configured.password || configured.search || configured.hash) return missing;
    if (!homeAssistant.loopback && !loopbackHost(configured.hostname)) return { url: configured };

    const browserHost = window.location.hostname;
    if (window.location.protocol === "http:" && identifiableLanHost(browserHost) && !loopbackHost(browserHost)) {
      configured.hostname = browserHost;
      return { url: configured };
    }
    const port = configured.port || (configured.protocol === "https:" ? "443" : "80");
    return { guidance: `Open Home Assistant from the boat network or forward its port ${port} through SSH.` };
  } catch {
    return missing;
  }
}
function homeAssistantLink(base, path) {
  const target = new URL(base.href);
  target.pathname = `${target.pathname.replace(/\/$/, "")}${path}`;
  return target.href;
}
function knownAt() {
  const age = lastBoatStatus?.age_seconds;
  if (age == null) return "";
  return `Showing what we knew at ${boatTime(new Date(lastStatusReceived - age * 1000))}.`;
}
const NO_CHECKS = "Nothing is being checked yet"; // the server's fixed wording
let announcedHeadline = "";
function headlineFor(data, stale) {
  if (statusError) return [statusError === "unreachable" ? "Can't reach your boat" : "Boat checks are unavailable", "neutral"];
  if (!data) return ["Checking your boat…", "neutral"];
  // Green is only ever the server's all_clear, on data no older than 10 minutes.
  if (data.all_clear === true && !stale) return ["Nothing needs attention", "clear"];
  const has = severity => data.attention.some(item => item.severity === severity);
  const tone = ["warning", "unknown", "notice"].find(has) || "neutral";
  if (data.condition === NO_CHECKS) return [NO_CHECKS, tone];
  const count = data.attention.length;
  if (data.condition === "Needs attention") return [count === 1 ? "1 thing needs attention" : `${count} things need attention`, tone];
  return ["Some checks are not reporting", tone];
}
function renderHeadline() {
  const seconds = statusSeconds();
  const stale = seconds != null && seconds > STALE_SECONDS;
  const [headline, tone] = headlineFor(lastBoatStatus, stale);
  document.querySelector("#boat-condition").textContent = headline;
  document.querySelector("#overview-headline").dataset.tone = tone;
  const overview = document.querySelector("#owner-overview");
  overview.dataset.current = String(!statusError && !stale && (!lastBoatStatus || seconds != null));
  document.querySelector("#refresh-status").textContent = statusError ? "Retry now" : "Refresh";
  let note = "";
  if (statusError) note = knownAt() || (statusError === "unreachable" ? "Check that you are on the boat Wi-Fi or connected through your remote-access VPN." : "");
  else if (stale) note = knownAt();
  else if (lastBoatStatus) {
    note = seconds == null ? "Update time unavailable." : seconds < 60 ? "Updated just now." : `Updated ${readingAge(seconds)}.`;
    const checks = lastBoatStatus.reporting_count;
    if (tone === "clear") note = `Based on ${checks} ${checks === 1 ? "check" : "checks"}. ${note}`;
  }
  document.querySelector("#observation-age").textContent = note;
  // Say the headline once when it changes, not on every refresh.
  if ((lastBoatStatus || statusError) && headline !== announcedHeadline) { announce(headline); announcedHeadline = headline; }
}
function ageText() {
  if (!lastBoatStatus) return;
  renderHeadline();
  const elapsed = (Date.now() - lastStatusReceived) / 1000;
  boatStatusStrip.querySelectorAll("[data-reading-age]").forEach(node => {
    node.textContent = readingAge(Number(node.dataset.readingAge) + elapsed);
  });
  refreshConnectionStatus();
}
function renderStatusCards(cards) {
  boatStatusStrip.replaceChildren();
  const visibleCards = cards.filter(card => card.value !== "Not set up");
  boatStatusStrip.dataset.cardCount = String(visibleCards.length);
  boatStatusStrip.hidden = !visibleCards.length;
  const example = document.querySelector("#equipment-question");
  const equipment = cards.find(card => ["battery", "engines", "fuel"].includes(card.id) && card.tone === "normal" && card.prompt);
  example.hidden = !equipment;
  example.textContent = example.dataset.prompt = equipment?.prompt || "";
  visibleCards.forEach((card) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "status-card";
    button.dataset.tone = card.tone;
    const lines = String(card.value ?? "").split("\n");
    if (lines.length > 1) button.dataset.multiline = "true";
    button.dataset.statusFocus = JSON.stringify(["card", card.id || card.label]);
    const label = document.createElement("span");
    label.textContent = card.label;
    const value = document.createElement("strong");
    if (card.id !== "battery") value.textContent = card.value;
    else {
      lines.forEach((line) => {
        const match = /^(.*?)(\s+[-+]?\d[\d.,]*\s*%(?:\s*[·/]\s*[-+]?\d[\d.,]*\s*V)?|\s+[-+]?\d[\d.,]*\s*V)$/.exec(line);
        const lineNode = document.createElement("span");
        lineNode.className = "status-card-value-line";
        if (!match) {
          lineNode.classList.add("fallback");
          lineNode.textContent = line;
          value.appendChild(lineNode);
          return;
        }
        // Keep the descriptive name shrinkable while keeping the numeric suffix
        // intact. If a provider sends an unrecognised format, preserve it whole.
        const name = document.createElement("span");
        name.className = "status-card-value-name";
        name.textContent = match[1];
        const reading = document.createElement("span");
        reading.className = "status-card-value-reading";
        reading.textContent = match[2].trim();
        lineNode.append(name, reading);
        value.appendChild(lineNode);
      });
    }
    if (card.id === "battery") value.setAttribute("aria-label", card.value);
    button.append(label, value);
    if (card.note) {
      const note = document.createElement("small");
      note.className = "status-card-note";
      note.textContent = card.note;
      button.appendChild(note);
    }
    const state = document.createElement("small");
    const word = document.createElement("span");
    word.className = "state-word";
    word.textContent = card.tone === "neutral" ? "" : ({warning:"Needs attention", unknown:"Unconfirmed", normal:"Normal", ok:"OK"})[card.tone] || "Unconfirmed";
    const lastKnown = document.createElement("span");
    lastKnown.className = "last-known";
    lastKnown.textContent = "Last known";
    state.append(word, lastKnown);
    if (card.tone !== "neutral" && Object.hasOwn(card, "source_age_seconds")) {
      const age = document.createElement("span");
      age.className = "state-age";
      if (Number.isFinite(card.source_age_seconds)) age.dataset.readingAge = String(card.source_age_seconds);
      age.textContent = readingAge(card.source_age_seconds);
      state.append("· ", age);
    }
    button.appendChild(state);
    button.addEventListener("click", () => ask(card.prompt));
    boatStatusStrip.appendChild(button);
  });
}

function renderSetupReadings(cards) {
  const details = document.querySelector("#setup-readings");
  const items = cards.filter(card => card.value === "Not set up").map(card => card.label);
  details.hidden = !items.length;
  if (!items.length) return;
  const count = items.length;
  document.querySelector("#setup-readings-summary").textContent = `${count} more reading${count === 1 ? "" : "s"} can be set up.`;
  const list = document.querySelector("#setup-readings-list");
  list.replaceChildren(...items.map(label => { const li = document.createElement("li"); li.textContent = label; return li; }));
}

function renderStatusAttention(attention, data) {
  attention.replaceChildren();
  attention.hidden = !data.attention.length;
  if (!data.attention.length) return;
  const homeAssistant = homeAssistantDestination(data.home_assistant);
  let showHomeAssistantHelp = false;
  data.attention.forEach((item) => {
    const key = item.path || item.prompt || item.label;
    const row = document.createElement("div");
    row.className = "owner-issue";
    row.dataset.severity = item.severity;
    const copy = document.createElement("div");
    const label = document.createElement("strong");
    label.textContent = item.label;
    const reason = document.createElement("p");
    reason.textContent = item.reason; // may quote Signal K text
    const lastKnown = document.createElement("span");
    lastKnown.className = "last-known";
    lastKnown.textContent = "Last known";
    copy.append(label, reason, lastKnown);
    row.appendChild(copy);
    const action = (name, description, focus, run) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = name;
      button.setAttribute("aria-label", description);
      button.dataset.statusFocus = JSON.stringify([focus, key]);
      button.addEventListener("click", run);
      row.appendChild(button);
    };
    if (item.prompt) action("Explain", `Explain ${item.label}`, "explain", () => ask(item.prompt));
    // An overdue job is the one notice about maintenance; it opens the job list.
    if (item.label === "Maintenance" && item.severity === "notice") action("Open jobs", "Open maintenance jobs", "jobs", openInsights);
    if (HOME_ASSISTANT_PATHS.includes(item.path)) {
      if (homeAssistant.url) {
        const link = document.createElement("a");
        link.textContent = "Open Home Assistant";
        link.href = homeAssistantLink(homeAssistant.url, item.path);
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.dataset.statusFocus = JSON.stringify(["home-assistant", key]);
        row.appendChild(link);
      } else {
        showHomeAssistantHelp = true;
      }
    }
    attention.appendChild(row);
  });
  if (showHomeAssistantHelp) {
    const guidance = document.createElement("p");
    guidance.textContent = homeAssistant.guidance;
    attention.appendChild(guidance);
  }
}

function renderBoatStatus(data) {
  const previous = lastBoatStatus;
  const focus = document.activeElement;
  const focusKey = focus?.dataset.statusFocus;
  const attention = document.querySelector("#owner-attention");

  lastBoatStatus = data;
  lastStatusReceived = Date.now();
  const overview = document.querySelector("#owner-overview");
  overview.dataset.connection = "connected";
  document.querySelector("#signed-out-card").hidden = true;
  const cards = Array.isArray(data.cards) ? data.cards : [];
  const detail = document.querySelector("#condition-detail");
  detail.textContent = data.setup_guidance || "";
  detail.hidden = !detail.textContent;
  if (JSON.stringify(previous?.cards) !== JSON.stringify(data.cards)) {
    renderSetupReadings(cards);
    renderStatusCards(cards);
  }
  if (JSON.stringify([previous?.attention, previous?.home_assistant, previous?.setup_guidance]) !== JSON.stringify([data.attention, data.home_assistant, data.setup_guidance])) {
    renderStatusAttention(attention, data);
  }
  if (focusKey && !focus.isConnected) {
    const replacement = [...document.querySelectorAll("[data-status-focus]")]
      .find((control) => control.dataset.statusFocus === focusKey);
    (replacement || document.querySelector("#refresh-status")).focus({ preventScroll: Boolean(replacement) });
  }

  document.querySelector("#owner-system").textContent = data.system_status;
  document.querySelector("#connect-open").textContent = "Manage connection";
  updateAccessControls();
  ageText();
}
function addConnectButton(parent) {
  const button = document.createElement("button");
  button.type = "button"; button.textContent = "Connect";
  button.addEventListener("click", () => {
    parent.closest("dialog")?.close();
    openConnect();
  });
  parent.append(" ", button);
}
function clearDeviceStatus(message) {
  lastBoatStatus=null; boatStatusStrip.replaceChildren(); boatStatusStrip.hidden=true;
  const example = document.querySelector("#equipment-question");
  example.hidden = true;
  example.textContent = example.dataset.prompt = "";
  const overview = document.querySelector("#owner-overview");
  const signedOut = connectionState === "disconnected";
  overview.dataset.connection = signedOut ? "disconnected" : "offline";
  document.querySelector("#signed-out-card").hidden = !signedOut;
  if (signedOut) {
    announcedHeadline = "";
    document.querySelector("#boat-condition").textContent = "Connect to your boat";
    document.querySelector("#observation-age").textContent = message;
    document.querySelector("#refresh-status").textContent = "Refresh";
    overview.dataset.current = "false";
  } else renderHeadline();
  if (connectionState === "disconnected") {
    clearRoute();
  }
  document.querySelector("#condition-detail").hidden = true;
  document.querySelector("#condition-detail").textContent = "";
  document.querySelector("#setup-readings").hidden = true;
  document.querySelector("#setup-readings-list").replaceChildren();
  document.querySelector("#owner-attention").replaceChildren();
  document.querySelector("#owner-attention").hidden = true;
  document.querySelector("#owner-system").textContent="Connect to check system status.";
  insightsContent.replaceChildren(); document.querySelector("#connect-open").textContent="Connect"; updateAccessControls();
  refreshConnectionStatus();
}
// The only way status is requested. Each request is numbered so a slow old reply cannot replace a newer one.
async function fetchStatus(headers = {}) {
  const sequence = ++statusSequence;
  try {
    const response = await fetch("/api/status", {headers, signal:AbortSignal.timeout(10000)});
    return {sequence, status: response.status, data: response.ok ? await response.json().catch(() => null) : null};
  } catch { return {sequence, status: 0, data: null}; }
}
function signOutView(message) {
  statusError = ""; connectionState = "disconnected"; clearDeviceStatus(message);
}
function showStatus({sequence, status, data}) {
  if (sequence <= statusApplied) return;
  statusApplied = sequence;
  if (status === 401) { accessTokenRequired = true; updateAccessControls(); signOutView("Connect this device to see your boat’s readings."); return; }
  if (data) {
    statusError = ""; connectionState = "connected"; renderBoatStatus(data);
    if (healthState === "offline") loadHealth();
    return;
  }
  statusError = status === 0 ? "unreachable" : "unavailable";
  connectionState = "offline";
  document.querySelector("#owner-overview").dataset.connection = "offline";
  if (lastBoatStatus) ageText();
  else clearDeviceStatus("");
}
async function loadBoatStatus() {
  if (statusBusy) return;
  if (accessTokenRequired && !hasAccess()) { signOutView("Connect this device to see your boat’s readings."); return; }
  statusBusy = true;
  try { showStatus(await fetchStatus({"X-Boat-Chat-Token":accessCode()})); }
  finally { statusBusy = false; refreshConnectionStatus(); }
}
document.querySelector("#overview-open").addEventListener("click",()=>{showView("overview");loadBoatStatus();});
document.querySelector("#chat-open").addEventListener("click",()=>{showView("chat");input.focus();});
document.querySelector("#refresh-status").addEventListener("click",loadBoatStatus);
let easySignIn = false;
// Easy mode has one field for the owner's boat code or the crew passphrase, and always remembers the device.
function applyConnectMode(mode) {
  easySignIn = mode === "easy";
  document.querySelector("#connect-help").textContent = easySignIn ? "Type it once. This device then stays signed in." : "Sign in with your Boat Chat passphrase.";
  document.querySelector("#connect-passphrase-label").textContent = easySignIn ? "Boat code or crew passphrase" : "Passphrase";
  document.querySelector("#connect-remember-row").hidden = easySignIn;
  document.querySelector("#connect-unencrypted").hidden = !easySignIn;
}
async function prepareConnectDialog() {
  const block = document.querySelector("#passphrase-block"), code = document.querySelector("#code-block");
  let enabled = false, problem = "";
  try {
    const response = await fetch("/api/auth/status");
    const data = await response.json();
    enabled = response.ok && data.passphrase_set === true;
    applyConnectMode(data.access_mode);
    // Easy mode says so when it cannot tell whether a code is set; keep the field.
    if (response.status === 503 && data.access_mode === "easy") { enabled = true; problem = data.error || ""; }
  } catch {
    enabled = easySignIn; // once known to be easy, an unreachable boat is not "no boat code"
    if (easySignIn) problem = "Can't reach the boat. Check this device is on the boat network, then try again.";
  }
  block.hidden = !enabled;
  code.open = !enabled;
  document.querySelector("#connect-message").textContent = enabled ? problem : easySignIn
    ? "No boat code is set yet. Use the access code, or on the boat computer run: sudo vesselstackctl passphrase set boat"
    : "No passphrase is set yet. Use the access code, then set a passphrase under Settings, Sign-in.";
  (enabled ? document.querySelector("#connect-passphrase") : document.querySelector("#connect-token")).focus();
}
function openConnect() { connectDialog.showModal(); prepareConnectDialog(); }
document.querySelector("#connect-open").addEventListener("click",openConnect);
document.querySelector("#owner-connect").addEventListener("click",openConnect);
document.querySelector("#connect-close").addEventListener("click",()=>connectDialog.close());
document.querySelector("#disconnect-device").addEventListener("click",async()=>{
  if(deviceToken()) { try { await fetch("/api/auth/logout",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"}); } catch { /* the token is forgotten here regardless */ } }
  clearDeviceToken(); sessionStorage.removeItem("boatChatAccessToken");statusApplied = ++statusSequence;signOutView("Device disconnected.");connectDialog.close();});
document.querySelector("#connect-form").addEventListener("submit",async(event)=>{
  event.preventDefault(); const field=document.querySelector("#connect-token"); const token=field.value.trim(); const message=document.querySelector("#connect-message"); message.textContent="Checking access…";
  const passField=document.querySelector("#connect-passphrase"); const passphrase=passField.value;
  if(!token && !document.querySelector("#passphrase-block").hidden) {
    if(!passphrase) { message.textContent=easySignIn ? "Enter the boat code or crew passphrase, or use the access code." : "Enter the passphrase, or use the access code."; return; }
    try {
      const response=await fetch("/api/auth/login",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({passphrase,remember:easySignIn || document.querySelector("#connect-remember").checked,label:(navigator.userAgent||"").slice(0,60)}),signal:AbortSignal.timeout(15000)});
      const data=await response.json().catch(()=>({}));
      if(!response.ok) throw new Error(response.status===429 ? `Too many attempts. Try again in ${Math.ceil((data.retry_after||60)/60)} minute(s), or use the access code.` : response.status===421 ? "This address is not recognised by the boat. Use the boat's usual address." : data.error||"Sign-in failed.");
      // The server's answer wins: it remembers every easy-mode device, even if this page has not learned the mode.
      saveDeviceToken(data.device_token,data.remember === true || document.querySelector("#connect-remember").checked); passField.value="";
      showStatus(await fetchStatus());
      message.textContent=""; connectDialog.close(); loadHealth();
    } catch(error) { message.textContent=error.message; }
    return;
  }
  try {
    const reply = await fetchStatus({"X-Boat-Chat-Token":token});
    if (!reply.data) throw new Error(reply.status === 401 ? "Access code not accepted. Check the Boat Chat access code and try again." : "Boat status is unavailable. Try again.");
    sessionStorage.setItem("boatChatAccessToken",token); field.value=""; showStatus(reply); message.textContent=""; connectDialog.close(); loadHealth();
  } catch(error) { message.textContent=error.message; }
});

// What a person typed (case, dashes and spaces ignored; I/L read as 1, O as 0) -> canonical code, or "".
function normalizePairingCode(text) {
  const cleaned = String(text || "").toUpperCase().replace(/[\s-]/g, "").replace(/[IL]/g, "1").replace(/O/g, "0");
  return cleaned.length === 10 && [...cleaned].every((ch) => "0123456789ABCDEFGHJKMNPQRSTVWXYZ".includes(ch)) ? cleaned : "";
}
async function redeemPairing(raw, fromLink) {
  const message = document.querySelector("#connect-message");
  const code = normalizePairingCode(raw);
  if (fromLink) { connectDialog.showModal(); }
  if (!code) { message.textContent = "That pairing code doesn't look right. It has 10 letters and numbers, like ABCDE-FGHJK."; return false; }
  message.textContent = "Pairing…";
  try {
    const response = await fetch("/api/auth/pair", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code, label: (navigator.userAgent || "").slice(0, 60), ...(fromLink ? { from_link: true } : {}) }), signal: AbortSignal.timeout(15000) });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(response.status === 429 ? `Too many attempts. Try again in ${Math.ceil((data.retry_after || 60) / 60)} minute(s).` : response.status === 421 ? "This address is not recognised by the boat. Use the boat's usual address." : response.status === 401 ? "That pairing code was not accepted or has expired. Ask for a new one." : data.error || "Pairing failed.");
    if (!data.already_signed_in) saveDeviceToken(data.device_token, true);
    document.querySelector("#connect-pair-code").value = "";
    showStatus(await fetchStatus());
    message.textContent = ""; if (connectDialog.open) connectDialog.close();
    loadHealth();
    return true;
  } catch (error) { message.textContent = error.message; document.querySelector("#connect-pair-code").value = ""; return false; }
}
document.querySelector("#connect-pair-submit").addEventListener("click", () => redeemPairing(document.querySelector("#connect-pair-code").value, false));
document.querySelector("#connect-pair-code").addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); redeemPairing(event.target.value, false); } });
if (PAIR_FRAGMENT) redeemPairing(PAIR_FRAGMENT, true);
// Ages are redrawn every 30 s. The overview is read every 60 s, only while the page is visible.
let pollTimers = [];
function schedulePolling() {
  pollTimers.forEach(clearInterval);
  pollTimers = document.hidden ? [] : [
    setInterval(() => { ageText(); document.querySelectorAll(".answer-summary").forEach(updateReadingSummary); }, 30000),
    setInterval(loadBoatStatus, 60000),
  ];
}
schedulePolling();
document.addEventListener("visibilitychange", () => {
  schedulePolling();
  if (!document.hidden) { ageText(); loadBoatStatus(); }
});
window.addEventListener("online",loadBoatStatus);

function savedQuestions() { try { return JSON.parse(localStorage.getItem("boatChatSavedQuestions") || "[]"); } catch { return []; } }
function saveQuestion(question) { const saved=[question,...savedQuestions().filter((item)=>item!==question)].slice(0,8); localStorage.setItem("boatChatSavedQuestions",JSON.stringify(saved)); renderSavedQuestions(); }
function renderSavedQuestions() { document.querySelectorAll(".saved-prompt").forEach((item)=>item.remove()); savedQuestions().forEach((prompt)=>{ const button=document.createElement("button"); button.type="button"; button.className="saved-prompt"; button.textContent=`★ ${prompt}`; button.title=prompt; button.addEventListener("click",()=>ask(prompt)); document.querySelector(".examples").appendChild(button); }); }

function hubCard(title) {
  const card=document.createElement("section"); card.className="hub-card";
  const heading=document.createElement("h3"); heading.textContent=title; card.appendChild(heading); return card;
}

// Shown once after the Boat Hub reloads, so the owner sees what ticking a repeating task recorded.
let maintenanceNotice = "";

function recordedText(title, recorded) {
  const hours=recorded.hours == null ? "" : ` at ${recorded.hours} engine hours`;
  return `Recorded ${title} as done on ${recorded.date}${hours}. It stays open for the next service. Use Edit to correct this.`;
}

async function saveMaintenance(task) {
  const token=accessCode();
  const result=await fetchJson("/api/maintenance",{method:"POST",headers:{"Content-Type":"application/json","X-Boat-Chat-Token":token},body:JSON.stringify(task)});
  if (result.recorded) maintenanceNotice=recordedText(result.task.title, result.recorded);
  await loadInsights();
}

function completionHoursForm(task, onError) {
  const form=document.createElement("form"); form.className="task-form";
  const note=document.createElement("p"); note.className="empty-state"; note.textContent="Enter the engine hours at this service. The boat has no current reading to record.";
  const hours=textControl("number",""); hours.required=true;
  const save=document.createElement("button"); save.type="submit"; save.textContent="Record service";
  const cancel=document.createElement("button"); cancel.type="button"; cancel.textContent="Cancel"; cancel.addEventListener("click",()=>form.remove());
  form.addEventListener("submit",async(event)=>{event.preventDefault(); save.disabled=true; try { await saveMaintenance({...task,completed:true,completion_hours:hours.value}); } catch(error) { save.disabled=false; onError(error); }});
  form.append(note,labelledControl("Engine hours at this service",hours),save,cancel);
  return form;
}

async function saveEngineMeter(meter) {
  const token=accessCode();
  await fetchJson("/api/maintenance/meter",{method:"POST",headers:{"Content-Type":"application/json","X-Boat-Chat-Token":token},body:JSON.stringify(meter)});
  await loadInsights();
  loadBoatStatus();
}

function alertItems(data) {
  return data.status.attention.filter((item)=>["warning", "unknown"].includes(item.severity));
}

// One entry per thing needing attention, with numbers blanked so a changing value is not news.
function alertSignature(items) {
  const counts = new Map();
  return items.flatMap((item)=>(item.alarms || [item.reason]).map((text)=>{
    const entry = `${item.label}|${item.severity}|${text}`.replace(/\d+(?:\.\d+)?/g, "#");
    counts.set(entry, (counts.get(entry) || 0) + 1);
    return `${entry}|${counts.get(entry)}`; // two alarms that differ only by number are still two
  }));
}

function processProactiveAlerts(data) {
  if (!Array.isArray(data?.status?.attention)) return; // no status: keep what was last seen
  const items=alertItems(data); const signature=alertSignature(items);
  let previous=null;
  try { previous=JSON.parse(localStorage.getItem("boatChatAlertSignature")); } catch { /* stored by an older release */ }
  localStorage.setItem("boatChatAlertSignature",JSON.stringify(signature));
  if (Array.isArray(previous) && signature.some((entry)=>!previous.includes(entry)) && localStorage.getItem("boatChatBrowserAlerts")==="on" && Notification.permission==="granted") {
    new Notification("Boat Chat alert",{body:items.map((item)=>`${item.label}: ${item.reason}`).join(" · "),tag:"boat-health",renotify:true});
  }
}

const alertLimit = "Alerts work only while this page is open. This is not an alarm.";
function showAlertChoice(state = "") {
  const on = localStorage.getItem("boatChatBrowserAlerts") === "on";
  document.querySelector("#alerts-enable").textContent = on ? "Browser alerts are on" : "Turn on browser alerts";
  document.querySelector("#alerts-state").textContent = state;
}
async function enableBrowserAlerts() {
  if (!("Notification" in window)) { showAlertChoice("This browser cannot show notifications."); return; }
  const permission=await Notification.requestPermission();
  localStorage.setItem("boatChatBrowserAlerts",permission==="granted" ? "on" : "off");
  showAlertChoice(permission==="granted" ? "" : "The browser blocked notifications.");
}
document.querySelector("#alerts-enable").addEventListener("click", enableBrowserAlerts);
document.querySelector("#alerts-limit").textContent = alertLimit;
showAlertChoice();

function addAisRadar(card, ais) {
  const targets=(ais?.targets || []).filter((item)=>Number.isFinite(Number(item.distance_nm)) && Number.isFinite(Number(item.bearing_deg)));
  if (!targets.length) { const empty=document.createElement("p"); empty.className="empty-state"; empty.textContent=ais?.error ? `AIS unavailable: ${ais.error}` : "No positioned AIS targets nearby."; card.appendChild(empty); return; }
  const range=Math.max(1,Math.min(10,Math.ceil(Math.max(...targets.map((item)=>Number(item.distance_nm))))));
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg"); svg.classList.add("radar"); svg.setAttribute("viewBox","0 0 300 300"); svg.setAttribute("role","img"); svg.setAttribute("aria-label",`${targets.length} AIS targets within ${range} nautical miles`);
  [50,100,140].forEach((radius)=>{const circle=document.createElementNS(svg.namespaceURI,"circle"); circle.setAttribute("class","radar-ring"); circle.setAttribute("cx","150"); circle.setAttribute("cy","150"); circle.setAttribute("r",String(radius)); svg.appendChild(circle);});
  const own=document.createElementNS(svg.namespaceURI,"circle"); own.setAttribute("class","radar-own"); own.setAttribute("cx","150"); own.setAttribute("cy","150"); own.setAttribute("r","6"); svg.appendChild(own);
  targets.forEach((target)=>{const angle=(Number(target.bearing_deg)-90)*Math.PI/180; const radius=Math.min(136,(Number(target.distance_nm)/range)*136); const dot=document.createElementNS(svg.namespaceURI,"circle"); dot.setAttribute("cx",String(150+Math.cos(angle)*radius)); dot.setAttribute("cy",String(150+Math.sin(angle)*radius)); dot.setAttribute("r",target.position_stale === false ? "5" : "3"); dot.setAttribute("class",target.position_stale === false ? "radar-target" : "radar-target is-stale"); const title=document.createElementNS(svg.namespaceURI,"title"); title.textContent=`${target.name || "Unknown"}: ${target.distance_nm} nm`; dot.appendChild(title); svg.appendChild(dot);}); card.appendChild(svg);
  const list=document.createElement("ol"); list.className="ais-list"; targets.forEach((target)=>{const row=document.createElement("li"); const age=Number.isFinite(target.position_age_minutes) ? `position ${readingAge(target.position_age_minutes*60)}` : "position age not reported"; row.textContent=`${target.name || "Unknown"} · ${target.distance_nm} nm · ${target.bearing_deg}° · ${age} `; if (target.position_stale) { const mark=document.createElement("span"); mark.className="due-badge"; mark.textContent="Old"; row.appendChild(mark); } list.appendChild(row);}); card.appendChild(list);
}

function downloadTripReport(trip) {
  const lines=["Boat trip report",`Window: ${trip.start_local} to ${trip.stop_local}`,`Duration: ${trip.duration_minutes ?? "unknown"} minutes`,"",trip.trip_summary || "No summary recorded."];
  const blob=new Blob([`${lines.join("\n")}\n`],{type:"text/plain"}); const url=URL.createObjectURL(blob); const link=document.createElement("a"); link.href=url; link.download=`vesselstack-trip-${(trip.start_local || "report").slice(0,10)}.txt`; link.click(); URL.revokeObjectURL(url);
}

function dueLabel(status) { return status === "overdue" ? "Overdue" : status === "soon" ? "Due soon" : ""; }
const DUE_ORDER = {overdue:0, soon:1, scheduled:2, none:3, complete:4};

const scheduleInputs = [
  ["interval_hours", "Service interval (engine hours)", "number"], ["interval_days", "Service interval (days)", "number"],
  ["last_done_date", "Last done (date)", "date"], ["last_done_hours", "Last done (engine hours)", "number"],
  ["due_hours", "Due at (engine hours)", "number"],
];

function labelledControl(text, control) {
  const label=document.createElement("label"); const name=document.createElement("span"); name.textContent=text; label.append(name,control); return label;
}

function textControl(type, value) {
  const input=document.createElement("input"); input.type=type; input.value=value ?? "";
  if (type === "number") { input.min="0"; input.step="any"; input.inputMode="decimal"; }
  return input;
}

// Engine, repeat and last-done controls shared by the add and edit forms. An empty control clears the stored value.
function scheduleFields(engines, task = {}) {
  const box=document.createElement("div"); box.className="schedule-fields";
  const select=document.createElement("select");
  const choices=[{id:"",label:"No engine chosen"},...engines];
  if (task.engine && !choices.some((engine)=>engine.id===task.engine)) choices.push({id:task.engine,label:task.engine});
  choices.forEach((engine)=>{const option=document.createElement("option"); option.value=engine.id; option.textContent=engine.label; select.appendChild(option);});
  select.value=task.engine || ""; box.appendChild(labelledControl("Engine",select));
  const controls={engine:select};
  scheduleInputs.forEach(([key,text,type])=>{
    const input=textControl(type,task[key]); if (key === "interval_days") { input.min="1"; input.step="1"; }
    controls[key]=input; box.appendChild(labelledControl(text,input));
  });
  return { box, values: () => Object.fromEntries(Object.entries(controls).map(([key,control])=>[key,control.value])) };
}

function hoursText(task) {
  const parts=[];
  if (task.due_at_hours != null) parts.push(`Due at ${task.due_at_hours} h`);
  if (task.hours_remaining != null) {
    const about=task.hours_estimate ? "about " : "";
    const amount=Math.round(Math.abs(task.hours_remaining)*10)/10;
    parts.push(task.hours_remaining < 0 ? `overdue by ${about}${amount} h` : `${about}${amount} h remaining${task.hours_estimate ? " (estimate)" : ""}`);
    parts.push(`hours read ${task.hours_read_label}`);
    if (task.hours_ran_since && !task.hours_estimate) parts.push("the engine has run since");
  } else if (task.due_at_hours != null) parts.push("no engine-hour reading");
  return parts.join(" · ");
}

function meterForm(engine, onError) {
  const form=document.createElement("form"); form.className="meter-form";
  const heading=document.createElement("p"); heading.className="empty-state";
  heading.textContent=engine.dropped_to != null && engine.source !== "meter"
    ? `${engine.label}: keeping ${engine.hours} h, read on ${engine.read_label}. Signal K now reports ${engine.dropped_to} h, which is lower. If the engine or hour meter was replaced, enter the meter reading.`
    : engine.source === "meter"
    ? `${engine.label}: ${engine.estimate ? "about " : ""}${engine.hours} h${engine.estimate ? " (estimate)" : ""}, from your meter reading on ${engine.read_label}.`
    : engine.source === "signalk_cached"
      ? `${engine.label}: ${engine.hours} h, last read from Signal K on ${engine.read_label}. Enter its hour meter if it has moved on.`
      : `${engine.label} does not report hours to Signal K. Enter its hour meter.`;
  const hours=textControl("number",""); hours.required=true;
  const today=new Date(); const read=textControl("date",`${today.getFullYear()}-${String(today.getMonth()+1).padStart(2,"0")}-${String(today.getDate()).padStart(2,"0")}`); read.required=true;
  const save=document.createElement("button"); save.type="submit"; save.textContent="Save reading";
  form.append(heading,labelledControl(`${engine.label} hour meter`,hours),labelledControl("Read on",read),save);
  form.addEventListener("submit",async(event)=>{event.preventDefault(); save.disabled=true; try { await saveEngineMeter({engine:engine.id,hours:hours.value,read_date:read.value}); } catch(error) { save.disabled=false; onError(error); }});
  return form;
}

async function loadInsights() {
  const token=accessCode();
  insightsContent.textContent="Loading trips and jobs…";
  if (accessTokenRequired && !hasAccess()) { insightsContent.textContent="Connect this device to see your trips and maintenance."; addConnectButton(insightsContent); return; }
  try {
    const data=await fetchJson("/api/insights",{headers:{"X-Boat-Chat-Token":token}}); insightsContent.replaceChildren();
    if (!data.status) {
      // The server sends only a reason when the readings cannot be matched to the boat profile.
      const note=document.createElement("p"); note.className="form-error"; note.setAttribute("role","alert");
      note.textContent=`Maintenance jobs, trips and positions could not be shown. ${data.diagnostic || ""}`.trim();
      insightsContent.appendChild(note); return;
    }
    processProactiveAlerts(data);
    const trip=hubCard("Last trip");
    if (data.trip) { const summary=document.createElement("p"); summary.textContent=data.trip.trip_summary || `${data.trip.start_local} to ${data.trip.stop_local}`; const actions=document.createElement("div"); actions.className="trip-actions"; const askTrip=document.createElement("button"); askTrip.type="button"; askTrip.textContent="Analyze trip"; askTrip.addEventListener("click",()=>{insightsDialog.close();ask("Give me a detailed report for the last trip");}); const download=document.createElement("button"); download.type="button"; download.textContent="Download report"; download.addEventListener("click",()=>downloadTripReport(data.trip)); actions.append(askTrip,download); trip.append(summary,actions); } else { const empty=document.createElement("p"); empty.className="empty-state"; empty.textContent="No recorded trip window is available yet."; trip.appendChild(empty); }
    const position=hubCard("Your position");
    if (data.position) { const coords=document.createElement("strong"); coords.textContent=data.position.label; const age=document.createElement("p"); const fixAge=data.position.age_seconds; age.textContent=Number.isFinite(fixAge) ? `Position ${readingAge(fixAge)} ` : "Position age not reported"; if (Number.isFinite(fixAge) && data.position.stale) { const mark=document.createElement("span"); mark.className="due-badge"; mark.textContent="Old"; age.appendChild(mark); } const saved=document.createElement("p"); saved.textContent=Number.isFinite(data.status.age_seconds) ? `From readings saved ${readingAge(data.status.age_seconds)}.` : "When these readings were saved is unknown."; const note=document.createElement("p"); note.className="empty-state"; note.textContent="Kept local; no coordinates are sent to a map provider."; position.append(coords,age,saved,note); } else { const empty=document.createElement("p"); empty.className="empty-state"; empty.textContent="Position is not present in the latest Signal K data."; position.appendChild(empty); }
    const ais=hubCard(`Nearby vessels · ${data.ais?.target_count || 0}`); addAisRadar(ais,data.ais);
    const maintenance=hubCard(`Maintenance jobs · ${data.maintenance_counts?.open || 0} open${data.maintenance_counts?.overdue ? ` · ${data.maintenance_counts.overdue} overdue` : ""}`); const list=document.createElement("ul"); list.className="maintenance-list";
    const maintenanceError=document.createElement("p"); maintenanceError.className="form-error"; maintenanceError.setAttribute("role","alert"); maintenanceError.hidden=true;
    const showMaintenanceError=(error)=>{ maintenanceError.textContent=`Could not save: ${error.message}`; maintenanceError.hidden=false; if (error.status === 401) addConnectButton(maintenanceError); };
    const engines=data.engines || [];
    if (!data.maintenance?.length) { const empty=document.createElement("li"); empty.className="empty-state"; empty.textContent="No maintenance tasks yet."; list.appendChild(empty); }
    [...(data.maintenance || [])].sort((a,b)=>(DUE_ORDER[a.due_status] ?? 3)-(DUE_ORDER[b.due_status] ?? 3) || String(a.due_date || "9999").localeCompare(String(b.due_date || "9999"))).forEach((task)=>{
      const row=document.createElement("li"); row.className="maintenance-row"; row.dataset.due=task.due_status;
      const check=document.createElement("input"); check.type="checkbox"; check.checked=task.completed; check.setAttribute("aria-label",`Mark done: ${task.title}`);
      check.addEventListener("change",async()=>{ maintenanceError.hidden=true; check.disabled=true; try { await saveMaintenance({...task,completed:check.checked}); } catch(error) { check.checked=!check.checked; check.disabled=false; if (error.data?.needs_hours) { row.querySelector(".task-form")?.remove(); const form=completionHoursForm(task,showMaintenanceError); row.appendChild(form); form.querySelector("input").focus(); } else showMaintenanceError(error); } });
      const copy=document.createElement("span"); copy.className="maintenance-copy"; const titleText=document.createElement("strong"); titleText.textContent=`${task.title}${task.due_date ? ` · due ${task.due_date}` : ""}`;
      if (dueLabel(task.due_status)) { const badge=document.createElement("span"); badge.className="due-badge"; badge.textContent=dueLabel(task.due_status); titleText.appendChild(badge); }
      copy.appendChild(titleText);
      const hours=hoursText(task); if(hours){const detail=document.createElement("small"); detail.textContent=hours; copy.appendChild(detail);}
      if(!task.completed && (task.interval_hours || task.interval_days)){const repeat=document.createElement("small"); repeat.textContent="Repeats. Ticking it records the service and keeps it open."; copy.appendChild(repeat);}
      if(task.notes){const note=document.createElement("small"); note.textContent=task.notes; copy.appendChild(note);}
      const edit=document.createElement("button"); edit.type="button"; edit.textContent="Edit"; edit.setAttribute("aria-label",`Edit task: ${task.title}`);
      edit.addEventListener("click",()=>{
        if (row.querySelector(".task-form")) return;
        const editForm=document.createElement("form"); editForm.className="task-form";
        const titleInput=textControl("text",task.title); titleInput.required=true;
        const dueInput=textControl("date",task.due_date);
        const noteInput=textControl("text",task.notes);
        const schedule=scheduleFields(engines,task);
        const save=document.createElement("button"); save.type="submit"; save.textContent="Save task";
        const cancel=document.createElement("button"); cancel.type="button"; cancel.textContent="Cancel"; cancel.addEventListener("click",()=>editForm.remove());
        editForm.addEventListener("submit",async(event)=>{ event.preventDefault(); maintenanceError.hidden=true; save.disabled=true; try { await saveMaintenance({...task,title:titleInput.value,due_date:dueInput.value,notes:noteInput.value,...schedule.values()}); } catch(error) { save.disabled=false; showMaintenanceError(error); } });
        editForm.append(labelledControl("Task",titleInput),labelledControl("Due date",dueInput),labelledControl("Notes",noteInput),schedule.box,save,cancel); row.appendChild(editForm); titleInput.focus();
      });
      row.append(check,copy,edit); list.appendChild(row);
    });
    const addForm=document.createElement("form"); addForm.className="maintenance-form"; const title=document.createElement("input"); title.required=true; title.placeholder="New maintenance task"; title.setAttribute("aria-label","New maintenance task"); const due=document.createElement("input"); due.type="date"; due.setAttribute("aria-label","Due date (optional)"); const add=document.createElement("button"); add.type="submit"; add.textContent="Add task";
    const more=document.createElement("details"); const summary=document.createElement("summary"); summary.textContent="Engine hours and service interval (optional)"; const addSchedule=scheduleFields(engines); more.append(summary,addSchedule.box); addForm.append(title,due,add,more);
    addForm.addEventListener("submit",async(event)=>{event.preventDefault(); maintenanceError.hidden=true; add.disabled=true; try { await saveMaintenance({title:title.value,due_date:due.value,...addSchedule.values()}); } catch(error) { showMaintenanceError(error); add.disabled=false; }});
    if (maintenanceNotice) { const notice=document.createElement("p"); notice.className="empty-state"; notice.setAttribute("role","status"); notice.textContent=maintenanceNotice; maintenance.appendChild(notice); maintenanceNotice=""; }
    if (data.maintenance_available === false || !Array.isArray(data.maintenance)) {
      maintenance.querySelector("h3")?.replaceChildren("Maintenance jobs · unavailable");
      const unavailable=document.createElement("p"); unavailable.className="form-error"; unavailable.setAttribute("role","alert"); unavailable.textContent=data.maintenance_message || "Maintenance records cannot be opened right now, so tasks are not shown and cannot be saved. See Boat Chat's recovery steps."; maintenance.appendChild(unavailable);
    } else {
      maintenance.append(list,addForm);
      engines.filter((engine)=>engine.source !== "signalk").forEach((engine)=>maintenance.appendChild(meterForm(engine,showMaintenanceError)));
      maintenance.appendChild(maintenanceError);
    }
    insightsContent.append(maintenance,trip,ais,position);
  } catch(error) { insightsContent.textContent=`Trips and jobs are unavailable: ${error.message}`; if (error.status === 401) addConnectButton(insightsContent); }
}

function addFeedbackControls(messageElement, requestId, question, feedbackSessionId = sessionId) {
  if (!requestId) return;
  const controls = document.createElement("div");
  controls.className = "feedback-controls";
  const noteForm = document.createElement("form"); noteForm.className = "inline-form"; noteForm.hidden = true;
  const kind = document.createElement("fieldset"); kind.className = "feedback-kind";
  const legend = document.createElement("legend"); legend.textContent = "What was not right?"; kind.appendChild(legend);
  const choices = [["incomplete", "Something is missing"], ["wrong", "Something is wrong"]].map(([value, text]) => {
    const label = document.createElement("label");
    const radio = document.createElement("input"); radio.type = "radio"; radio.name = `rating-${requestId}`; radio.value = value; radio.required = true;
    label.append(radio, document.createTextNode(text)); kind.appendChild(label);
    return radio;
  });
  const noteInput = document.createElement("input"); noteInput.placeholder = "What could be improved? (optional)"; noteInput.setAttribute("aria-label", "What could be improved? (optional)");
  const noteSend = document.createElement("button"); noteSend.type = "submit"; noteSend.textContent = "Send feedback";
  const noteCancel = document.createElement("button"); noteCancel.type = "button"; noteCancel.textContent = "Cancel";
  const noteError = document.createElement("p"); noteError.className = "form-error"; noteError.setAttribute("role", "alert"); noteError.hidden = true;
  noteForm.append(kind, noteInput, noteSend, noteCancel);
  async function sendFeedback(rating, note, button) {
    const token = accessCode();
    const headers = {"Content-Type":"application/json"};
    if (token) headers["X-Boat-Chat-Token"] = token;
    button.disabled = true; noteError.hidden = true;
    try {
      const response = await fetch("/api/feedback", {method:"POST", headers, body:JSON.stringify({request_id:requestId, session_id:feedbackSessionId, rating, note})});
      if (!response.ok) throw new Error("Feedback could not be saved");
      controls.textContent = "Feedback saved"; noteForm.remove(); noteError.remove();
    } catch {
      button.disabled = false; noteError.textContent = "Feedback could not be saved. Try again."; noteError.hidden = false;
    }
  }
  noteForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const chosen = choices.find(radio => radio.checked);
    if (chosen) sendFeedback(chosen.value, noteInput.value.trim(), noteSend);
  });
  noteCancel.addEventListener("click", () => { noteForm.hidden = true; noteError.hidden = true; });
  const helpful = document.createElement("button"); helpful.type = "button"; helpful.textContent = "Helpful";
  helpful.addEventListener("click", () => sendFeedback("helpful", "", helpful));
  const notRight = document.createElement("button"); notRight.type = "button"; notRight.textContent = "Not right";
  notRight.addEventListener("click", () => { noteForm.hidden = false; choices[0].focus(); });
  controls.append(helpful, notRight);
  const save=document.createElement("button"); save.type="button"; save.textContent="Save question"; save.addEventListener("click",()=>{saveQuestion(question); save.textContent="Saved";}); controls.appendChild(save);
  messageElement.append(controls, noteForm, noteError);
}

function addMetricCards(messageElement, metrics) {
  if (!metrics?.length) return;
  const grid=document.createElement("div"); grid.className="metric-grid";
  metrics.forEach(metric => {
    const card = document.createElement("div"); card.className = "metric-card";
    const label = document.createElement("span");
    const value = document.createElement("strong");
    const when = document.createElement("small");
    const range = document.createElement("small");
    const number = metric.latest ?? metric.avg;
    label.textContent = metric.label;
    value.textContent = number == null ? "Unavailable" :
      `${metric.latest == null ? "Average" : "Latest"} ${number} ${metric.unit || ""}`.trim();
    when.textContent = metric.time || "time not reported";
    range.textContent = `Low ${metric.min ?? "unknown"} · Average ${metric.avg ?? "unknown"} · High ${metric.max ?? "unknown"}`;
    card.append(label, value, when, range); grid.appendChild(card);
  });
  messageElement.appendChild(grid);
}

function addCharts(messageElement, charts) {
  if (!charts?.length) return;
  charts.forEach((series) => {
    const values=series.points.map((point)=>Number(point.value)).filter(Number.isFinite); if (values.length<2) return;
    const min=Math.min(...values), max=Math.max(...values), span=max-min || 1;
    const points=values.map((value,index)=>`${(index/(values.length-1))*300},${68-((value-min)/span)*58}`).join(" ");
    const figure=document.createElement("figure"); figure.className="sparkline-card";
    const caption=document.createElement("figcaption"); caption.textContent=`${series.label} · ${min.toFixed(2)}–${max.toFixed(2)} ${series.unit || ""}`;
    const svg=document.createElementNS("http://www.w3.org/2000/svg","svg"); svg.setAttribute("viewBox","0 0 300 76"); svg.setAttribute("role","img"); svg.setAttribute("aria-label",caption.textContent);
    const line=document.createElementNS("http://www.w3.org/2000/svg","polyline"); line.setAttribute("points",points); line.setAttribute("fill","none"); line.setAttribute("stroke","currentColor"); line.setAttribute("stroke-width","2"); svg.appendChild(line); figure.append(caption,svg); messageElement.appendChild(figure);
  });
}

function resizeInput() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 170)}px`;
}

async function ask(message) {
  message = String(message || "").trim();
  if (!message || activeController) return;
  document.querySelector(".welcome-message")?.remove?.();
  showView("chat");
  const history = conversation.slice(-8).map(({role, content}) => ({role, content}));
  const requestSession = sessionId;
  addMessage("user", message);
  const pending = addMessage("assistant", "Waiting for your boat's answer…");
  pending.classList.add("is-pending");
  const counter = document.createElement("span"); counter.className = "count-hint"; counter.setAttribute("aria-hidden", "true");
  (pending.querySelector("p") || pending).appendChild(counter);
  setStatus("Working", "busy"); setBusy(true);
  messages.setAttribute("aria-busy", "true");
  const controller = new AbortController(); activeController = controller;
  let timedOut = false; let statusIsError = false;
  const timeoutId = setTimeout(() => { timedOut = true; controller.abort(); }, CHAT_TIMEOUT_MS);
  const began = Date.now();
  progressTimer = setInterval(() => { counter.textContent = ` ${Math.floor((Date.now() - began) / 1000)} s`; }, 1000);
  try {
    const token = accessCode();
    const headers = {"Content-Type": "application/json"};
    if (token) headers["X-Boat-Chat-Token"] = token;
    const response = await fetch("/api/chat", {method:"POST", headers, signal:controller.signal,
      body:JSON.stringify({message, history, session_id:requestSession, answer_mode:answerMode.value})});
    const data = await response.json().catch(() => null);
    if (!response.ok || data?.error) {
      const error = new Error(describeHttpError(response.status, data));
      error.status = response.status; error.experience = data?.experience; error.answeredAt = data?.answered_at;
      throw error;
    }
    if (!data || typeof data.answer !== "string" || !data.answer.trim()) throw new Error("The boat returned an empty answer.");
    clearInterval(progressTimer);
    const follow = document.body.dataset.view !== "chat" || nearEnd();
    pending.classList.remove("is-pending"); pending.replaceChildren(); renderAnswer(pending, data.answer);
    const turn = {role:"assistant", content:data.answer, experience:data.experience || {}, request_id:data.request_id,
      answered_at:data.answered_at || new Date().toISOString(), session_id:requestSession};
    decorateAnswer(pending, turn, message);
    conversation.push({role:"user", content:message}, turn); conversation = conversation.slice(-8);
    const saved = persistConversation();
    announce(saved ? "Answer ready" : "Answer ready. History could not be saved in this browser.");
    if (follow) showAnswerTop(pending);
  } catch (error) {
    clearInterval(progressTimer);
    const follow = document.body.dataset.view !== "chat" || nearEnd();
    pending.classList.remove("is-pending"); pending.replaceChildren();
    const cancelled = error.name === "AbortError" && !timedOut;
    const explanation = timedOut ? "The boat did not answer within 3 minutes. Try again or ask a shorter question." :
      cancelled ? "Stopped waiting. The boat may still finish processing your question." :
      error instanceof TypeError ? "Could not reach Boat Chat. Check your boat Wi-Fi or remote connection." : error.message;
    renderAnswer(pending, explanation);
    if (error.experience) {
      addProposals(pending, error.experience);
      addAnswerEvidence(pending, error.experience, error.answeredAt, true);
      const details = pending.querySelector(".message-evidence");
      if (details) details.open = true;
    }
    announce(explanation);
    // Put the question back so nothing typed is lost (unless the user already started a new one).
    if (!input.value.trim()) { input.value = message; resizeInput(); }
    // A cancelled/failed request can still finish on the server. Isolate its session
    // so that an unseen answer cannot contaminate the next conversational turn.
    sessionId = createSessionId(); sessionStorage.setItem("boatChatSessionId", sessionId);
    const actions = document.createElement("div"); actions.className = "followups";
    if (error.status === 401) addConnectButton(actions);
    const retry=document.createElement("button"); retry.type="button"; retry.textContent="Retry question"; retry.addEventListener("click",()=>{ if (input.value.trim() === message) { input.value = ""; resizeInput(); } ask(message); });
    actions.appendChild(retry); pending.appendChild(actions);
    if (follow) showAnswerTop(pending);
    statusIsError = !cancelled;
    setStatus(timedOut ? "Timed out" : cancelled ? "Stopped waiting" : error.status === 401 ? "Sign-in needed" : "Try again", cancelled ? "ready" : "error");
  } finally {
    clearTimeout(timeoutId); clearInterval(progressTimer); progressTimer = null; activeController = null; setBusy(false);
    messages.removeAttribute("aria-busy");
    if (!statusIsError) refreshConnectionStatus();
  }
}

cancelButton.addEventListener("click", () => activeController?.abort());

async function loadHealth() {
  try {
    // /health names the provider and models only to a caller with access, so send the access code when there is one
    // (the device token is added by the fetch wrapper above only for /api/ paths, so it is set here too).
    const headers = {};
    if (accessCode()) headers["X-Boat-Chat-Token"] = accessCode();
    if (deviceToken()) headers["X-Boat-Chat-Device"] = deviceToken();
    const response = await fetch("/health", { headers });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    accessTokenRequired = data.access_token_required === true;
    updateAccessControls();
    healthState = data.ready ? "ready" : "limited";
    // Wait for an authenticated route before describing where readings go.
    if (data.provider) setRoute(data.provider, data.fallback_provider || "", data.ollama_local === true);
    else clearRoute();
  } catch (error) {
    healthState = "offline";
    clearRoute();
  }
  refreshConnectionStatus();
}

function setSettingValue(name, value) {
  const field = settingsForm.elements[name];
  if (field) {
    if (field.type === "checkbox") {
      field.checked = ["1", "true", "yes", "on"].includes(String(value || "").toLowerCase());
    } else {
      field.value = value || "";
    }
  }
}

// Preset selects: each <select data-preset-for="input-id"> offers plain-language choices plus
// "Other…". The named input stays the single source of truth for the saved value (its name is
// what gets sent), so the settings payload is identical to the old free-text fields.
const PRESET_OTHER = "__other__";
function presetSelects() {
  return [...settingsForm.querySelectorAll("select[data-preset-for]")];
}
function syncPresetSelect(select) {
  const input = document.getElementById(select.dataset.presetFor);
  const wrap = document.getElementById(`${select.dataset.presetFor}-wrap`);
  if (!input || !wrap) return;
  const value = input.value.trim();
  const options = [...select.options];
  const exact = options.find((option) => option.value !== PRESET_OTHER && option.value === value);
  const recommended = options.find((option) => option.hasAttribute("data-recommended"));
  if (exact) {
    select.value = exact.value;
  } else if (value === "" && recommended) {
    // Nothing saved: the built-in default applies. Show it without writing it back.
    select.value = recommended.value;
  } else {
    select.value = PRESET_OTHER;
  }
  wrap.hidden = select.value !== PRESET_OTHER;
}
function syncPresetSelects() {
  presetSelects().forEach(syncPresetSelect);
}
function onPresetChange(select) {
  const input = document.getElementById(select.dataset.presetFor);
  const wrap = document.getElementById(`${select.dataset.presetFor}-wrap`);
  if (!input || !wrap) return;
  if (select.value === PRESET_OTHER) {
    wrap.hidden = false;
    input.focus();
    return;
  }
  input.value = select.value;
  wrap.hidden = true;
}

function primaryModelKey(provider) {
  return modelCatalog.model_setting_key?.[provider] || "BOAT_CHAT_MODEL";
}

function configuredModelFor(role, provider) {
  if (role === "fallback") {
    return loadedSettings.BOAT_CHAT_FALLBACK_MODEL || modelCatalog.active?.fallback_model || "";
  }
  const key = primaryModelKey(provider);
  return (
    loadedSettings[key] ||
    loadedSettings.BOAT_CHAT_MODEL ||
    modelCatalog.active?.primary_model ||
    ""
  );
}

function populateModelSelect(role) {
  const controls = modelControls[role];
  const provider = controls.providerSelect()?.value || "";
  const select = controls.select;
  select.replaceChildren();

  const currentValue = provider ? configuredModelFor(role, provider) : "";
  const suggestions = [...(modelCatalog.suggestions?.[provider] || [])];
  if (currentValue && !suggestions.includes(currentValue)) {
    suggestions.unshift(currentValue);
  }

  if (!provider) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "select a provider first";
    select.appendChild(option);
    select.disabled = true;
    controls.customWrap.hidden = true;
    return;
  }
  select.disabled = false;

  suggestions.forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.appendChild(option);
  });
  if (!suggestions.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "provider default";
    select.appendChild(option);
  }
  const custom = document.createElement("option");
  custom.value = CUSTOM_MODEL;
  custom.textContent = "Custom...";
  select.appendChild(custom);

  if (currentValue && suggestions.includes(currentValue)) {
    select.value = currentValue;
    controls.customWrap.hidden = true;
  } else if (currentValue) {
    select.value = CUSTOM_MODEL;
    controls.customInput.value = currentValue;
    controls.customWrap.hidden = false;
  } else {
    select.selectedIndex = 0;
    controls.customWrap.hidden = true;
  }
}

function selectedModel(role) {
  const controls = modelControls[role];
  if (controls.select.disabled) return "";
  if (controls.select.value === CUSTOM_MODEL) {
    return controls.customInput.value.trim();
  }
  return controls.select.value.trim();
}

function localOllamaSetting() {
  const raw = settingsForm.elements.OLLAMA_HOST.value.trim();
  if (!raw) return true;
  // Match only literal loopback addresses, never names that merely start with 127.
  const host = raw.replace(/^https?:\/\//i, "").split("/")[0].replace(/:\d+$/, "").toLowerCase();
  return host === "localhost" || host === "[::1]" ||
    (/^127(?:\.(?:0|[1-9]\d{0,2})){3}$/.test(host) && host.split(".").every(octet => Number(octet) <= 255));
}

function updateProviderSettingsState() {
  const primary = settingsForm.elements.BOAT_CHAT_PROVIDER?.value || "";
  const fallback = settingsForm.elements.BOAT_CHAT_FALLBACK_PROVIDER?.value || "";
  const primaryNote = document.querySelector("#primary-provider-note");
  const fallbackNote = document.querySelector("#fallback-provider-note");
  if (primaryNote) {
    primaryNote.textContent = providerNotice(primary, localOllamaSetting());
  }
  if (fallbackNote) {
    fallbackNote.textContent = fallback ? `If the first provider cannot answer, this one takes over. ${providerNotice(fallback, localOllamaSetting())}` : "No fallback provider.";
  }

  document.querySelectorAll("[data-provider-config]").forEach((section) => {
    const providers = String(section.dataset.providerConfig || "")
      .split(/\s+/)
      .filter(Boolean);
    section.hidden = !(providers.includes(primary) || providers.includes(fallback));
  });
}

async function loadModelCatalog() {
  // /api/models needs access; without credentials (and with the access code required) there is nothing to ask for.
  if (accessTokenRequired && !hasAccess()) return;
  try {
    const accessToken = accessCode();
    const response = await fetch("/api/models", { headers: accessToken ? { "X-Boat-Chat-Token": accessToken } : {} });
    if (response.ok) {
      modelCatalog = await response.json();
    }
  } catch (error) {
    // Model suggestions are a convenience; settings still work without them.
  }
}

let settingsLoaded = false;
let initialSettings = {};
const REQUIRED_SETTING_LABELS = {
  BOAT_CHAT_PROVIDER: "Primary provider",
  BOAT_CHAT_MAX_TOKENS: "Answer length limit (tokens)",
  BOAT_CHAT_CONTEXT_CHARS: "Background information limit (characters)",
  BOAT_CHAT_HOST: "Host",
  BOAT_CHAT_PORT: "Port",
};

function currentSettingValues() {
  const values = {};
  for (const [key, value] of new FormData(settingsForm).entries()) values[key] = String(value).trim();
  values.__model = selectedModel("primary");
  values.__fallbackModel = selectedModel("fallback");
  return values;
}

async function loadSettings() {
  settingsLoaded = false;
  const accessToken = accessCode();
  const response = await fetch("/api/settings", { headers: accessToken ? { "X-Boat-Chat-Token": accessToken } : {} });
  const data = await response.json().catch(() => null);
  if (response.status === 401) {
    const error = new Error("Connect this device before opening Settings.");
    error.status = 401;
    throw error;
  }
  if (!response.ok || !data || typeof data !== "object") {
    throw new Error((data && data.error) || `The boat returned an error (HTTP ${response.status}).`);
  }
  loadedSettings = data.settings || {};
  const currentSettingsToken = document.querySelector("#setting-current-token");
  if (currentSettingsToken) currentSettingsToken.value = sessionStorage.getItem("boatChatSettingsToken") || "";

  function populateProviderSelect(selector, includeBlank) {
    const provider = document.querySelector(selector);
    provider.replaceChildren();
    if (includeBlank) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "none";
      provider.appendChild(option);
    }
    (data.providers || []).forEach((name) => {
      const option = document.createElement("option");
      option.value = name;
      option.textContent = providerName(name);
      provider.appendChild(option);
    });
    return provider;
  }

  const provider = populateProviderSelect("#setting-provider", false);
  const fallbackProvider = populateProviderSelect("#setting-fallback-provider", true);

  Object.entries(loadedSettings).forEach(([key, value]) => setSettingValue(key, value));
  syncPresetSelects();
  if (!provider.value && data.active_provider) {
    provider.value = data.active_provider;
  }
  if (!fallbackProvider.value && data.active_fallback_provider) {
    fallbackProvider.value = data.active_fallback_provider;
  }
  populateModelSelect("primary");
  populateModelSelect("fallback");
  updateProviderSettingsState();

  document.querySelectorAll("[data-secret]").forEach((item) => {
    const key = item.dataset.secret;
    item.textContent = data.secrets?.[key] ? "saved" : "";
  });
  document.querySelectorAll("#settings-form input[type=password]").forEach((field) => { if (field.name) field.value = ""; });
  const paused = document.querySelector("#setting-agent-paused");
  if (paused) {
    paused.textContent = data.agent_lookups_paused || "";
    paused.hidden = !data.agent_lookups_paused;
  }
  initialSettings = currentSettingValues();
  settingsLoaded = true;
}

function settingsToken() {
  const field = document.querySelector("#setting-current-token");
  const typed = field ? String(field.value).trim() : "";
  return typed || sessionStorage.getItem("boatChatSettingsToken") || "";
}

function showSettingsError(message, needsConnect) {
  settingsForm.dataset.state = "error";
  document.querySelector("#settings-error").hidden = false;
  document.querySelector("#settings-error-text").textContent = message;
  document.querySelector("#settings-connect").hidden = !needsConnect;
  settingsMessage.textContent = "";
}
function showSettingsReady() {
  settingsForm.dataset.state = "ok";
  document.querySelector("#settings-error").hidden = true;
}
async function openSettings() {
  settingsMessage.textContent = "";
  try {
    await loadModelCatalog();
    await loadSettings();
    showSettingsReady();
  } catch (error) {
    settingsLoaded = false;
    showSettingsError(error.status === 401 ? error.message : `Settings could not be loaded: ${error.message}`, error.status === 401);
  }
  if (!settingsDialog.open) settingsDialog.showModal();
}

// Only fields the user actually changed are sent, so an untouched or partly loaded form
// can never overwrite saved settings with blanks.
function changedSettings() {
  const now = currentSettingValues();
  const settings = {};
  for (const [key, value] of Object.entries(now)) {
    if (key.startsWith("__")) continue;
    if (secretKeys.has(key)) { if (value) settings[key] = value; continue; }
    if (value === (initialSettings[key] ?? "")) continue;
    if (value === "" && REQUIRED_SETTING_LABELS[key]) throw new Error(`${REQUIRED_SETTING_LABELS[key]} cannot be blank.`);
    settings[key] = value === "" ? null : value;
  }
  const provider = now.BOAT_CHAT_PROVIDER || "";
  const primaryKey = primaryModelKey(provider);
  if (now.__model !== initialSettings.__model || provider !== (initialSettings.BOAT_CHAT_PROVIDER ?? "")) {
    settings[primaryKey] = now.__model || null;
    // Clear the generic key so a stale value can't shadow the CLI model.
    if (primaryKey !== "BOAT_CHAT_MODEL" && loadedSettings.BOAT_CHAT_MODEL) settings.BOAT_CHAT_MODEL = null;
  }
  const fallbackProvider = now.BOAT_CHAT_FALLBACK_PROVIDER || "";
  if (now.__fallbackModel !== initialSettings.__fallbackModel || fallbackProvider !== (initialSettings.BOAT_CHAT_FALLBACK_PROVIDER ?? "")) {
    settings.BOAT_CHAT_FALLBACK_MODEL = fallbackProvider ? (now.__fallbackModel || null) : null;
  }
  return settings;
}

async function saveSettings(event) {
  event.preventDefault();
  if (!settingsLoaded) { settingsMessage.textContent = "Settings are not loaded. Close this window and open Settings again."; return; }
  let settings;
  try { settings = changedSettings(); } catch (error) { settingsMessage.textContent = error.message; return; }
  if (!Object.keys(settings).length) { settingsMessage.textContent = "No changes to save."; return; }
  const hosted = new Set();
  for (const key of ["BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER"]) {
    const provider = settingsForm.elements[key].value;
    if (hostedProvider(provider, localOllamaSetting()) &&
        (key in settings || (provider === "ollama" && "OLLAMA_HOST" in settings) ||
         (provider === "openai_compatible" && "BOAT_CHAT_BASE_URL" in settings))) {
      hosted.add(provider);
    }
  }
  if (hosted.size) {
    const notices = [...hosted].map(provider => providerNotice(provider, false));
    if (!window.confirm([...notices, "Save these settings?"].join("\n"))) return;
  }
  settingsMessage.textContent = "Saving...";

  const token = settingsToken();
  const accessToken = accessCode();
  const headers = { "Content-Type": "application/json" };
  // X-Boat-Chat-Token carries the admin code; the access code travels separately so one
  // request can prove both when they differ.
  if (token || accessToken) headers["X-Boat-Chat-Token"] = token || accessToken;
  if (accessToken) headers["X-Boat-Chat-Access-Token"] = accessToken;

  try {
    const response = await fetch("/api/settings", {
      method: "POST",
      headers,
      body: JSON.stringify({ settings }),
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      if (response.status === 401) { showSettingsError("Connect this device to save your settings.", true); return; }
      if (response.status === 403) throw new Error("Settings can only be changed from this device, or with the correct admin code.");
      throw new Error((data && data.error) || `HTTP ${response.status}`);
    }
    if (settings.BOAT_CHAT_SETTINGS_TOKEN || token) {
      sessionStorage.setItem("boatChatSettingsToken", settings.BOAT_CHAT_SETTINGS_TOKEN || token);
      const currentSettingsToken = document.querySelector("#setting-current-token");
      if (currentSettingsToken) currentSettingsToken.value = "";
    }
    if (settings.BOAT_CHAT_ACCESS_TOKEN) {
      sessionStorage.setItem("boatChatAccessToken", settings.BOAT_CHAT_ACCESS_TOKEN);
    }
    settingsMessage.textContent = "Saved" + (data && data.devices_signed_out ? `. ${data.devices_signed_out} signed-in device(s) were signed out.` : "") + (data && data.warning ? ` ${data.warning}` : "");
    await loadModelCatalog();
    await loadSettings();
    await loadHealth();
    await loadBoatStatus();
  } catch (error) {
    settingsMessage.textContent = `Save failed: ${error.message}`;
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const message = input.value.trim();
  if (!message) return;
  input.value = "";
  resizeInput();
  ask(message);
});

input.addEventListener("input", resizeInput);
input.addEventListener("focus", () => {
  // Keep the end in view when a phone keyboard opens, unless the owner is reading further up.
  if (!nearEnd()) return;
  keyboardScroll = window.setTimeout(() => { messages.scrollTop = messages.scrollHeight; }, 150);
});

input.addEventListener("keydown", (event) => {
  // Enter confirms an IME composition (e.g. Japanese, Chinese); it must not send.
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    const message = input.value.trim();
    if (!message || sendButton.disabled) return;
    input.value = "";
    resizeInput();
    ask(message);
  }
});

document.querySelectorAll("[data-prompt]").forEach((button) => {
  button.addEventListener("click", () => {
    if (sendButton.disabled) return;
    ask(button.dataset.prompt);
  });
});

const chatMore = document.querySelector("#chat-more");
chatMore.addEventListener("keydown", (event) => {
  if (event.key === "Escape") { chatMore.open = false; chatMore.querySelector("summary").focus(); }
});
document.addEventListener("pointerdown", (event) => { if (chatMore.open && !chatMore.contains(event.target)) chatMore.open = false; });
let clearArmTimer = null;
function disarmClear() {
  clearTimeout(clearArmTimer); clearArmTimer = null;
  clearButton.textContent = "Clear";
}
chatMore.addEventListener("toggle", () => { if (!chatMore.open) disarmClear(); });
clearButton.addEventListener("click", () => {
  if (conversation.length && !clearArmTimer) {
    // Two-step confirmation: the second press within 5 seconds clears.
    clearButton.textContent = "Confirm clear";
    announce("Press Confirm clear to clear this conversation.");
    clearArmTimer = setTimeout(disarmClear, 5000);
    return;
  }
  disarmClear();
  chatMore.open = false;
  const clearedSession = sessionId;
  sessionId = createSessionId();
  sessionStorage.setItem("boatChatSessionId", sessionId);
  conversation = [];
  sessionStorage.removeItem("boatChatConversation");
  const token = accessCode();
  const headers = {"Content-Type":"application/json"};
  if (token) headers["X-Boat-Chat-Token"] = token;
  fetch("/api/session/clear", {method:"POST", headers, body:JSON.stringify({session_id:clearedSession})}).catch(() => {});
  messages.replaceChildren();
  addWelcomeMessage();
  announce("Conversation cleared");
  input.focus();
});

document.querySelector("#capabilities-open").addEventListener("click", async () => {
  capabilitiesContent.textContent = "Loading the list of things you can ask…"; capabilitiesDialog.showModal();
  try { const data=await fetchJson("/api/capabilities", {headers:{"X-Boat-Chat-Token":accessCode()}}); capabilitiesContent.replaceChildren(); data.groups.forEach((group)=>{ const section=document.createElement("section"); section.className="capability-group"; const title=document.createElement("h2"); title.textContent=group.name; const prompts=document.createElement("div"); prompts.className="capability-prompts"; group.prompts.forEach((prompt)=>{ const button=document.createElement("button"); button.type="button"; button.textContent=prompt; button.addEventListener("click",()=>{capabilitiesDialog.close(); ask(prompt);}); prompts.appendChild(button); }); section.append(title,prompts); capabilitiesContent.appendChild(section); }); } catch(error) { capabilitiesContent.textContent=`The list of things you can ask is unavailable: ${error.message}`; }
});
document.querySelector("#capabilities-close").addEventListener("click",()=>capabilitiesDialog.close());
document.querySelector("#about-open").addEventListener("click",()=>aboutDialog.showModal());
document.querySelector("#about-close").addEventListener("click",()=>aboutDialog.close());
function openInsights() { insightsDialog.showModal(); loadInsights(); }
document.querySelector("#insights-open").addEventListener("click", openInsights);
document.querySelector("#maintenance-open").addEventListener("click", openInsights);
document.querySelector("#insights-close").addEventListener("click",()=>insightsDialog.close());

setInterval(async()=>{if(localStorage.getItem("boatChatBrowserAlerts")!=="on") return; const token=accessCode(); if(accessTokenRequired && !hasAccess()) return; try {const response=await fetch("/api/insights",{headers:{"X-Boat-Chat-Token":token}}); if(response.ok) processProactiveAlerts(await response.json());} catch(error) { /* Retry on the next interval. */ }},60000);

document.querySelector("#settings-open").addEventListener("click", openSettings);
document.querySelector("#settings-retry").addEventListener("click", openSettings);
document.querySelector("#settings-connect").addEventListener("click", () => { settingsDialog.close(); openConnect(); });

document.querySelector("#settings-close").addEventListener("click", () => {
  settingsDialog.close();
});

settingsForm.elements.OLLAMA_HOST.addEventListener("input", updateProviderSettingsState);
settingsForm.elements.BOAT_CHAT_PROVIDER?.addEventListener("change", () => {
  populateModelSelect("primary");
  updateProviderSettingsState();
});
settingsForm.elements.BOAT_CHAT_FALLBACK_PROVIDER?.addEventListener("change", () => {
  populateModelSelect("fallback");
  updateProviderSettingsState();
});
Object.values(modelControls).forEach((controls) => {
  controls.select.addEventListener("change", () => {
    controls.customWrap.hidden = controls.select.value !== CUSTOM_MODEL;
    if (!controls.customWrap.hidden) {
      controls.customInput.focus();
    }
  });
});
presetSelects().forEach((select) => select.addEventListener("change", () => onPresetChange(select)));
settingsForm.addEventListener("submit", saveSettings);

function addWelcomeMessage() {
  if (conversation.length) {
    conversation.forEach((item, index) => {
      const message = addMessage(item.role, item.content);
      if(item.role === "assistant") decorateAnswer(message, item, conversation[index - 1]?.content || "");
    });
    return;
  }
  const welcome = addMessage(
    "assistant",
    "Ask about your boat, look into a change or review a trip.\n\n" +
    SAFETY_STATEMENT
  );
  welcome.classList.add("welcome-message");
}

addWelcomeMessage();
renderSavedQuestions();
loadHealth();
loadBoatStatus();
prefillTopic(TOPIC_FRAGMENT);

// Header: on phones everything except the two view toggles lives under "More".
const moreMenu = document.querySelector(".more-menu");
const narrowHeader = window.matchMedia("(max-width: 480px)");
const moreItems = moreMenu.querySelector(".more-items");
function syncMoreMenu() {
  moreMenu.open = false;
  moreMenu.hidden = !narrowHeader.matches;
  if (narrowHeader.matches) moreMenu.appendChild(moreItems);
  else moreMenu.after(moreItems);
}
syncMoreMenu();
narrowHeader.addEventListener("change", syncMoreMenu);
document.querySelector("#phone-home")?.addEventListener("click", () => showView("overview"));
document.querySelector("#phone-ask")?.addEventListener("click", () => { showView("chat"); input.focus(); });
document.querySelector("#phone-more")?.setAttribute("aria-expanded", "false");
document.querySelector("#phone-more")?.addEventListener("click", () => { moreMenu.open = !moreMenu.open; syncMoreExpanded(); });
const phoneMore = document.querySelector("#phone-more");
function syncMoreExpanded() { phoneMore?.setAttribute("aria-expanded", String(Boolean(moreMenu.open))); }
moreMenu.addEventListener("toggle", syncMoreExpanded);
moreItems.addEventListener("click", (event) => {
  if (narrowHeader.matches && event.target.closest("button")) { moreMenu.open = false; syncMoreExpanded(); phoneMore?.focus(); }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && narrowHeader.matches && moreMenu.open) { moreMenu.open = false; syncMoreExpanded(); phoneMore?.focus(); }
});
document.addEventListener("pointerdown", (event) => {
  if (narrowHeader.matches && moreMenu.open && !moreMenu.contains(event.target) && !phoneMore?.contains(event.target)) { moreMenu.open = false; syncMoreExpanded(); }
});
showView(document.body.dataset.view || "overview");

// Settings > Sign-in: signed-in devices and the shared passphrase.
const signinMessage = document.querySelector("#signin-message");
function adminHeaders() { const headers = { "Content-Type": "application/json" }; const admin = settingsToken(); if (admin) headers["X-Boat-Chat-Token"] = admin; else if (accessCode()) headers["X-Boat-Chat-Token"] = accessCode(); return headers; }
async function loadSignin() {
  const list = document.querySelector("#signin-devices"), state = document.querySelector("#signin-state");
  list.replaceChildren(); signinMessage.textContent = "";
  try {
    const headers = adminHeaders(); delete headers["Content-Type"];
    const response = await fetch("/api/auth/devices", { headers });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) { state.textContent = "Connect this device to manage sign-in."; addConnectButton(state); return; }
    // Crew can sign out only this device; signing out others or everyone, and setting the first passphrase, need the admin code.
    const admin = data.admin === true;
    document.querySelector("#signin-revoke-all").hidden = !admin;
    const easy = data.access_mode === "easy";
    const crewSet = easy ? data.crew_passphrase_set : data.passphrase_set;
    const blocked = !crewSet && !admin;
    document.querySelector("#signin-current-label").textContent = easy ? "Current crew passphrase" : "Current passphrase";
    document.querySelector("#signin-new-label").textContent = easy ? "New crew passphrase (at least 8 characters)" : "New passphrase (at least 8 characters)";
    document.querySelector("#signin-change").disabled = blocked;
    state.textContent = easy ? `${crewSet ? "A crew passphrase is set." : "No crew passphrase is set."} Changing it here never changes the owner's boat code. ${data.devices.length} of ${data.max_devices} devices signed in.` : data.passphrase_set ? `Passphrase sign-in is on. ${data.devices.length} of ${data.max_devices} devices signed in.` : admin ? "No passphrase is set yet. Set one below so crew can sign in without the access code." : "No passphrase is set yet. Setting the first one needs the admin code (enter it in the field above) or an admin device.";
    data.devices.forEach((device) => {
      const row = document.createElement("li"); const info = document.createElement("span");
      info.textContent = device.label + (device.current ? " (this device)" : "");
      const detail = document.createElement("small"); detail.textContent = `Signed in until ${new Date(device.expires * 1000).toLocaleString()}`; info.appendChild(detail);
      row.append(info);
      if (admin || device.current) {
        const revoke = document.createElement("button"); revoke.type = "button"; revoke.textContent = "Sign out";
        revoke.addEventListener("click", async () => {
          const result = await fetch("/api/auth/devices/revoke", { method: "POST", headers: adminHeaders(), body: JSON.stringify({ id: device.id }) });
          if (result.ok && device.current) clearDeviceToken();
          loadSignin();
        });
        row.append(revoke);
      }
      list.appendChild(row);
    });
  } catch { state.textContent = "Could not read the sign-in list."; }
}
document.querySelector("#signin-revoke-all").addEventListener("click", async () => {
  const result = await fetch("/api/auth/devices/revoke", { method: "POST", headers: adminHeaders(), body: JSON.stringify({ id: "all" }) });
  if (result.ok) clearDeviceToken(); loadSignin();
});
document.querySelector("#signin-change").addEventListener("click", async () => {
  const current = document.querySelector("#signin-current"), fresh = document.querySelector("#signin-new");
  signinMessage.textContent = "Saving…";
  try {
    const response = await fetch("/api/auth/passphrase", { method: "POST", headers: adminHeaders(), body: JSON.stringify({ current: current.value, new: fresh.value }) });
    const data = await response.json().catch(() => ({}));
    signinMessage.textContent = response.ok ? `Passphrase saved. ${data.revoked_others || 0} other device(s) signed out.` : response.status === 429 ? "Too many attempts. Try again later." : data.error || "The passphrase was not saved.";
    if (response.ok) { current.value = ""; fresh.value = ""; loadSignin(); }
  } catch { signinMessage.textContent = "Could not reach the boat."; }
});
document.querySelectorAll("#signin-section input").forEach((field) => field.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); }));
document.querySelector("#settings-open")?.addEventListener("click", () => setTimeout(loadSignin, 0));
