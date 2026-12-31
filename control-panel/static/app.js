const APPLY_PENDING_KEY = "vesselstack_apply_pending";
const DEVICE_KEY = "vesselstack_device_token";
const storedDevice = () => {
  // localStorage holds a remembered device; sessionStorage a tab-only sign-in. Either may be unavailable.
  try { const kept = localStorage.getItem(DEVICE_KEY); if (kept) return kept; } catch (_error) { /* storage blocked */ }
  try { return sessionStorage.getItem(DEVICE_KEY) || ""; } catch (_error) { return ""; }
};
const forgetDevice = () => {
  try { localStorage.removeItem(DEVICE_KEY); } catch (_error) { /* storage blocked */ }
  try { sessionStorage.removeItem(DEVICE_KEY); } catch (_error) { /* storage blocked */ }
};
const state = {
  token: sessionStorage.getItem("vesselstack_control_token") || "",
  device: storedDevice(),
  passphraseSet: null,
  accessMode: "strict", // the server names the mode only when it is "easy"
  config: null,
  poller: null,
  components: [],
  status: null,
  menuOpen: null,
  componentSignature: "",
  busy: false,
  saving: false,
  session: 0,
  operationRunning: false,
  pendingOperation: null,
  configRevision: 0,
  configApply: null,
  lastOperationId: null,
  operation: null,
  watching: new Set(),
  dismissed: new Set(),
  notices: {},
  releaseEpoch: 0,
  releaseChannel: "stable",
  releases: [],
  releaseChecked: false,
  releaseError: "",
  bootId: null,
  reconnectTimer: null,
  reconnectAttempts: 0,
  connection: "locked",
  reauthDirty: false,
  releaseCheckPending: false,
  installedVersion: "unknown",
  runningVersion: "unknown",
  releaseCheckedAt: "",
  rollbackPath: "",
  openSections: new Set(),
  apps: { items: [], gateway: null, view: "installed", query: "", selected: null, details: null, loading: false, loaded: false, request: 0, detailsRequest: 0, returnFocus: null, eventQuery: "" },
  secureAccess: { data: null, loading: false, request: 0, error: "" },
  secureSwitchUrl: "",
  backups: { loading: false, data: null, error: "", verified: new Set(), refreshedOperation: null },
  homeIssuesExpanded: null,
  containers: { items: [], loading: false, request: 0, query: "", filter: "all", expanded: new Set(), events: new Map(), stale: false, refreshedAt: "" },
};

const IDLE_POLL_MS = 15000;
const HOME_POLL_MS = 60000;
const READING_REFRESH_MS = 5 * 60 * 1000;
const STATUS_TIMEOUT_MS = 20000;
const BOAT_TIMEOUT_MS = 10000;
const FRESH_MS = 10 * 60 * 1000; // the shared freshness rule: boat-chat/data_age.py FRESH_SECONDS
const BUSY_POLL_MS = 1200;
const RECENT_RESULT_SECONDS = 900;
const HOME_ISSUES_EXPANDED_KEY = "vesselstack_home_issues_expanded";

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const escapeHtml = (value) => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");

const signedIn = () => Boolean(state.token || state.device);
const easy = () => state.accessMode === "easy";
const EASY_LOCKED_HELP = "Sign in with your boat code on the boat network, or use the boat computer.";
const STRICT_SWITCH_NOTE = "Enabling this also switches your boat to strict sign-in. Your boat code still opens the Control Panel as its passphrase, and a new passphrase must have at least 12 characters. The boat code stops opening Boat Chat, so use the Boat Chat access code or passphrase there. Every device, this one included, is signed out of the Control Panel and Boat Chat. Your current bookmarks stop working; use the secure address.";
const UNENCRYPTED_NOTE = "Easy sign-in is not encrypted: what you type and download here travels in the clear over boat Wi-Fi.";

// This key is deliberately not part of state, storage, operation history, or
// status responses. It exists only until the owner completes this setup flow
// (or the session changes).
let dockgeSetupKey = "";
let dockgeSetupSession = 0;
let dockgeSetupReady = false;
let dockgeSetupOperationId = null;
let dockgeSetupPresentedOperationId = null;

function isLoopback(host) {
  return /^(?:localhost|127(?:\.\d+){3}|\[?::1\]?)$/i.test(host);
}

function connectionHelp() {
  return isLoopback(location.hostname)
    ? "If you use an SSH tunnel, check that it is still open."
    : "Check your connection to the boat network.";
}

const newController = () => (typeof AbortController === "function" ? new AbortController() : null);

// `timeout` (ms) or `controller` let a poll give up, so one hung request cannot block every later one.
async function api(path, request = {}) {
  const { timeout = 0, controller: given = null, ...options } = request;
  const controller = given || (timeout ? newController() : null);
  const timer = timeout && controller ? setTimeout(() => controller.abort(), timeout) : 0;
  try { return await send(path, controller ? { ...options, signal: controller.signal } : options); }
  finally { if (timer) clearTimeout(timer); }
}

async function send(path, options) {
  const headers = { ...(state.token ? { "X-VesselStack-Token": state.token } : {}), ...(state.device ? { "X-VesselStack-Device": state.device } : {}), ...(options.headers || {}) };
  if (options.body) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch (_error) {
    throw new Error(`Can't reach the boat computer. ${connectionHelp()}`);
  }
  const payload = await response.json().catch(() => null);
  if (response.ok && !payload) throw new Error("The Control Panel did not send a complete reply. Try again.");
  if (!response.ok) {
    const message = payload?.error;
    const error = new Error(typeof message === "string" && message && !/^(?:Failed to fetch|5\d\d\b)/i.test(message)
      ? message : `The Control Panel could not complete your request. ${connectionHelp()}`);
    error.status = response.status;
    if (payload?.fields && typeof payload.fields === "object") error.fields = payload.fields;
    if (Array.isArray(payload?.errors)) error.errors = payload.errors;
    if (typeof payload?.code === "number") error.code = payload.code;
    if (typeof payload?.retry_after === "number") error.retryAfter = payload.retry_after;
    if (typeof payload?.reason === "string") error.reason = payload.reason;
    if (payload?.maybe_allowed === true) error.maybeAllowed = true;
    throw error;
  }
  return payload;
}

// A pasted "CONTROL_PANEL_TOKEN=..." line works as well as the bare token.
function normalizeToken(value) {
  let text = String(value ?? "").trim().replace(/^(export\s+)?CONTROL_PANEL_TOKEN\s*=\s*/, "").trim();
  if (text.length >= 2 && text[0] === text[text.length - 1] && "'\"".includes(text[0])) text = text.slice(1, -1).trim();
  return text;
}

const OPTION_LABELS = {
  BOAT_UNITS: { us_customary: "US customary", metric: "Metric" },
  HOMEPAGE_THEME: { dark: "VesselStack dark (default)", light: "VesselStack light" },
  HOMEPAGE_HEADING: { boat: "Boat name", brand: "VesselStack" },
  HOMEPAGE_COLUMNS: { compact: "2", standard: "3 (default)", wide: "4" },
  HOMEPAGE_CLOCK: { "24h": "24-hour", "12h": "12-hour", hidden: "Hidden" },
  VESSELSTACK_WATCHDOG: { auto: "Automatic (Raspberry Pi only)", true: "On", false: "Off" },
  VESSELSTACK_BACKUP_SCHEDULE: { off: "Off", daily: "Every day", weekly: "Every Sunday" },
  REMOTE_ACCESS: { off: "Off", tailscale: "Tailscale" },
  SIGNALK_MODE: { docker: "Docker (recommended)", existing: "Existing server", native: "Native (on this Pi)" },
  PROVIDER: { "": "None", local: "Local (built-in, offline)", codex_cli: "Codex CLI", claude_cli: "Claude CLI", openai: "ChatGPT models (OpenAI)", vercel: "Vercel AI Gateway", bedrock: "Amazon Bedrock", google: "Google Gemini", ollama: "Ollama (on your network)", openai_compatible: "Other compatible service", anthropic: "Claude (Anthropic)", xai: "Grok (xAI)", openrouter: "OpenRouter" },
  BOAT_CHAT_AGENT_MAX_STEPS: { "": "Default (6)" },
};
const DIMENSION_KEYS = { BOAT_LOA_M: "loa", BOAT_BEAM_M: "beam" };
const METRES_PER_FOOT = 0.3048;
const dimensionPresentation = {
  loa: { metric: { label: "Length overall (m)", description: "Shown to Boat Chat as part of your boat's details. From 0.01 m to 500 m." }, us_customary: { label: "Length overall (ft)", description: "Shown to Boat Chat as part of your boat's details. From 0.033 ft to 1640.419 ft." } },
  beam: { metric: { label: "Beam (m)", description: "Width at the widest point of the hull. From 0.01 m to 100 m." }, us_customary: { label: "Beam (ft)", description: "Width at the widest point of the hull. From 0.033 ft to 328.08 ft." } },
};
const numericDimension = (value) => {
  const text = String(value ?? "").trim();
  if (!text || !/^(?:\d+\.?\d*|\.\d+)$/.test(text)) return null;
  const number = Number(text);
  return Number.isFinite(number) ? number : null;
};
const dimensionToMetres = (value, units) => {
  const number = numericDimension(value);
  return number === null ? value : String(units === "us_customary" ? Number((number * METRES_PER_FOOT).toFixed(6)) : number);
};
const dimensionFromMetres = (value, units) => {
  const number = numericDimension(value);
  if (number === null || units !== "us_customary") return value;
  return String(Number((number / METRES_PER_FOOT).toFixed(2)));
};
const optionLabel = (key, choice) => {
  const table = OPTION_LABELS[key] || (key.startsWith("BOAT_CHAT_") && key.endsWith("PROVIDER") ? OPTION_LABELS.PROVIDER : null);
  return (table && table[choice]) || choice || "None";
};

// ---------------------------------------------------------------- messages

function toast(message, isError = false) {
  const node = $("#toast");
  $("#toast-text").textContent = message;
  node.className = isError ? "show error" : "show";
  $("#toast-close").hidden = !isError;
  clearTimeout(node.timer);
  // Errors stay until dismissed; confirmations fade on their own.
  if (!isError) node.timer = setTimeout(() => { node.className = ""; }, 4200);
}

function setNotice(id, text, kind = "info", action = null) {
  if (text) state.notices[id] = { text, kind, action };
  else delete state.notices[id];
  const host = $("#notice");
  const link = (item) => item.action?.tab ? ` <button type="button" class="linklike" data-tab-link="${escapeHtml(item.action.tab)}">${escapeHtml(item.action.label)}</button>` : "";
  const html = Object.entries(state.notices).map(([key, item]) => `<div class="banner ${item.kind}" data-notice="${escapeHtml(key)}"><span class="icon" aria-hidden="true">i</span><div class="msg">${escapeHtml(item.text)}${link(item)}</div><button type="button" class="x" data-dismiss-notice="${escapeHtml(key)}" aria-label="Dismiss message">&#10005;</button></div>`).join("");
  // #notice is a live region: rewriting the same text on every poll would announce it again.
  if (html !== state.noticeHtml) { state.noticeHtml = html; host.innerHTML = html; }
}

function installIncompleteText(marker) {
  if (!marker || typeof marker !== "object") return "";
  const backup = typeof marker.backup === "string" ? marker.backup : "";
  const what = marker.version ? `The update to ${marker.version} did not finish.` : "An installation did not finish.";
  const restore = backup ? ` and restore the copy made before it (${backup.split("/").pop()})` : "";
  const needs = easy() ? "your boat code sign-in or the boat computer itself" : "the secure Control Panel connection or the boat computer itself";
  const fallback = backup ? ` If Restore is not offered there (it needs ${needs}), run this on the boat computer: sudo vesselstackctl restore ${backup} --yes` : "";
  return `${what} Services may be stopped or out of date. To go back, open Backup & recovery${restore}. To try again, open Updates and choose "Finish this update".${fallback}`;
}

function setConnection(mode) {
  state.connection = mode;
  $("#connection-dot").className = mode === "connected" ? "dot online" : mode === "disconnected" ? "dot offline" : "dot";
  $("#connection-label").textContent = mode === "connected" ? "Connected" : mode === "disconnected" ? "Disconnected" : "Locked";
  $("#retry").hidden = mode !== "disconnected";
  renderHome();
}

// ---------------------------------------------------------------- dialogs

const LIVE_DATA_NOTE = "Live instrument data pauses briefly.";
const BACKUP_NOTE = "Services start again by themselves when the backup finishes. This usually takes several minutes. Avoid it while under way or when you rely on an anchor alarm.";
const BACKUP_DELETE_WARNING = "After the new copy is checked, older manual copies made by this computer beyond the number you keep are permanently deleted.";
const CONFIRMS = {
  stop: { title: "Stop all services?", intro: "These will go dark:", items: ["Instruments in Home Assistant and Grafana", "Signal K (no boat data comes in)", "Boat Chat and the Telegram chat bot", "Displays"], note: "The Control Panel stays available. Press Start all to bring them back.", ok: "Stop all", danger: true },
  backup: { title: "Back up now?", intro: "A backup stops every service so the databases are copied safely. These go dark until it finishes:", items: ["Instruments in Home Assistant and Grafana", "Signal K (no boat data comes in)", "Boat Chat and the Telegram chat bot", "Displays"], note: `${BACKUP_DELETE_WARNING} ${BACKUP_NOTE}`, warning: BACKUP_DELETE_WARNING, ok: "Back up now" },
  restart: { title: "Restart all services?", intro: "Every service stops and starts again. Live data pauses for under a minute.", ok: "Restart all" },
  start: { title: "Start all services?", intro: `Starts every enabled service that is stopped. ${LIVE_DATA_NOTE}`, ok: "Start all" },
  install: { title: "Reinstall & start?", intro: "This re-applies your saved settings and restarts every service.", items: ["Live data pauses for about a minute", "Unsaved edits on the Settings page are not included", "Your data and backups are not touched"], ok: "Reinstall & start" },
  apply: { title: "Apply saved settings?", intro: "This starts the systems you turned on. Affected systems may restart or be recreated.", items: ["Check Home when the Control Panel finishes."], ok: "Apply" },
  "restart-panel": { title: "Restart the Control Panel?", intro: "This page will disconnect for a few seconds and reconnect by itself. Boat services are not affected.", ok: "Restart panel" },
};
const updateConfirm = (extra = {}) => ({
  title: "Back up & update from this folder?",
  intro: extra.source_directory ? `Folder: ${extra.source_directory}` : "A backup is taken first. Then the release in that folder is installed.",
  items: ["A backup is taken first and needs a writable backup folder", "The Control Panel and services may be interrupted", ...(isConfigDirty() ? ["Unsaved edits on the Settings page are kept but not applied"] : [])],
  ok: "Back up & update",
});
const releaseConfirm = (release) => ({
  title: `Back up & install ${release.version}?`,
  intro: `A backup is taken first. Then ${release.version} is installed.`,
  items: ["Needs a writable backup folder; if the backup cannot be saved the update stops", ...(isConfigDirty() ? ["Unsaved edits on the Settings page are kept but not applied"] : [])],
  note: "The Control Panel may restart. This page reconnects by itself, usually within a minute.",
  ok: "Back up & install",
});
const componentConfirm = (verb, name) => ({
  stop: { title: `Stop ${name}?`, intro: `${name} turns off and anything that depends on it stops working until you start it again. ${LIVE_DATA_NOTE}`, ok: "Stop", danger: true },
  restart: { title: `Restart ${name}?`, intro: `${name} stops and starts again. ${LIVE_DATA_NOTE}`, ok: "Restart" },
  remove: { title: `Disable ${name}?`, intro: `${name} will stop now and stay off, including after a restart or Start all. Anything that depends on it will stop working until you enable it again. Your saved data is kept.`, note: `Technically this removes the ${name} container and marks it disabled; Enable puts it back.`, ok: "Disable", danger: true },
}[verb]);
const LOCK_CONFIRM = { title: "Sign out and forget this device?", intro: "You will lose your unsaved changes in Settings.", ok: "Sign out and discard changes", danger: true };
const discardConfirm = (count) => ({ title: "Discard your edits?", intro: `${count} unsaved ${count === 1 ? "change" : "changes"} on this page will be reset to the saved settings.`, ok: "Discard", danger: true });
const versionHint = (example) => {
  const text = String(example || "").trim();
  if (!text) return "";
  const body = text.split("@", 1)[0];
  const slash = body.lastIndexOf("/");
  const colon = body.lastIndexOf(":");
  return colon > slash ? body.slice(colon + 1) : body;
};

function ask(spec) {
  const dialog = $("#confirm-dialog");
  if (dialog.open) return Promise.resolve(false);
  $("#confirm-title").textContent = spec.title;
  $("#confirm-experimental").hidden = !spec.experimental;
  $("#confirm-recommendation").hidden = !spec.experimental;
  $("#confirm-intro").textContent = spec.intro || "";
  $("#confirm-intro").hidden = !spec.intro;
  $("#confirm-items").innerHTML = (spec.items || []).map((item) => `<li>${escapeHtml(item)}</li>`).join("");
  $("#confirm-items").hidden = !(spec.items || []).length;
  $("#confirm-note").textContent = spec.note || "";
  $("#confirm-note").hidden = !spec.note;
  const settingsAction = $("#confirm-settings-action");
  settingsAction.hidden = !spec.configureSection && !spec.actionTab;
  settingsAction.textContent = spec.configureSection || spec.actionTab ? (spec.configureLabel || "Review settings") : "";
  $("#confirm-cancel").hidden = Boolean(spec.informational);
  $("#confirm-ok").textContent = spec.ok;
  $("#confirm-ok").className = spec.danger ? "danger solid" : "primary";
  const versionInput = $("#confirm-version");
  $("#confirm-version-wrap").hidden = !spec.version;
  const example = spec.version ? versionHint(spec.example) : "";
  $("#confirm-version-hint").textContent = example ? ` (for example ${example})` : "";
  $("#confirm-ha-releases").hidden = !spec.haReleases;
  versionInput.value = "";
  const passphraseInput = $("#app-passphrase");
  $("#confirm-passphrase-wrap").hidden = !spec.passphrase;
  passphraseInput.value = "";
  // A statement the owner has to tick before the button works.
  const checked = $("#confirm-checked");
  $("#confirm-checked-wrap").hidden = !spec.checkbox;
  $("#confirm-checked-text").textContent = spec.checkbox || "";
  checked.checked = false;
  checked.onchange = () => { $("#confirm-ok").disabled = !checked.checked; };
  $("#confirm-ok").disabled = Boolean(spec.checkbox);
  const opener = document.activeElement;
  let usedSettingsAction = false;
  return new Promise((resolve) => {
    dialog.onclose = () => {
      dialog.onclose = null;
      const target = usedSettingsAction ? null : (spec.returnFocus ? $(spec.returnFocus) : opener);
      if (target && target.isConnected !== false && typeof target.focus === "function") target.focus();
      const value = dialog.returnValue === "ok" ? (spec.passphrase ? passphraseInput.value : spec.version ? versionInput.value.trim() : true) : false;
      passphraseInput.value = "";
      resolve(value);
    };
    $("#confirm-ok").onclick = () => {
      if (spec.passphrase && !passphraseInput.value) {
        passphraseInput.setCustomValidity("Enter your panel passphrase.");
        passphraseInput.reportValidity();
        return;
      }
      if (spec.version && !/^v?(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){1,2}(?:-alpine|-debian)?$/.test(versionInput.value.trim())) {
        versionInput.setCustomValidity(example ? `Enter an exact numbered version, for example ${example}.` : "Enter an exact numbered version.");
        versionInput.reportValidity();
        return;
      }
      dialog.close("ok");
    };
    versionInput.setCustomValidity?.("");
    versionInput.oninput = () => versionInput.setCustomValidity("");
    passphraseInput.setCustomValidity?.("");
    passphraseInput.oninput = () => passphraseInput.setCustomValidity("");
    $("#confirm-cancel").onclick = () => dialog.close("cancel");
    settingsAction.onclick = () => { usedSettingsAction = true; dialog.close("cancel"); if (spec.configureSection) jumpToConfiguration(spec.configureSection, spec.configureField); else if (spec.actionTab) selectTab(spec.actionTab, { focus: true }); };
    // Escape closes the dialog without a return value: that is Cancel.
    dialog.returnValue = "";
    dialog.showModal();
    if (spec.passphrase) passphraseInput.focus();
  });
}

// ---------------------------------------------------------------- backup choice (drive not mounted)

const SKIP_ACK_TEXT = "I understand there is no backup to restore if this update fails";
const mountFolder = (path) => {
  const parts = String(path || "").split("/").filter(Boolean);
  return ["media", "mnt"].includes(parts[0]) && parts[1] ? `/${parts[0]}/${parts[1]}` : String(path || "");
};

function backupOptions(pre) {
  const folder = mountFolder(pre.path);
  const options = [];
  if (pre.fstab_mount) options.push({ id: "fstab", label: "Mount the backup drive now", detail: `It is listed in /etc/fstab for ${folder}.`, ok: "Mount and continue", backup: { mode: "mount_fstab" } });
  (pre.drives || []).forEach((drive) => options.push({
    id: `drive:${drive.uuid}`,
    label: `Mount ${drive.label ? `"${drive.label}"` : "the drive with no name"} (${drive.size}, ${drive.fstype})`,
    detail: `${drive.device} is mounted at ${folder} until the next restart. /etc/fstab is not changed.`,
    ok: "Mount and continue",
    backup: { mode: "mount_drive", uuid: drive.uuid },
  }));
  options.push({ id: "recheck", label: "I plugged the drive in; check again", ok: "Check again", action: "recheck" });
  if (pre.system_disk_once?.offered) options.push({
    id: "system", label: "Back up to the system disk this once (not recommended)",
    detail: `Saved in ${pre.system_disk_once.target || "the system backup folder"} on this computer's own disk. It will not survive a failed disk. This choice applies once.`,
    ok: "Back up to the system disk and continue", backup: { mode: "system_disk_once", confirm: "system-disk-once" },
  });
  options.push({ id: "folder", label: "Use a different backup folder", detail: "Saves the new folder as your backup folder setting, then checks again.", ok: "Save folder and check again", action: "folder" });
  if (pre.skip?.offered) options.push({
    id: "skip", label: "Install without a backup", danger: true,
    detail: "Nothing is saved first. If the update fails there is no archive to restore from.",
    ok: "Install without a backup", backup: { mode: "skip", confirm: "install-without-backup" },
  });
  return options;
}

// Resolves to the chosen backup object, { mode: "require_mounted" } when the drive turned up while the dialog
// was open (the normal backup then works), or null when cancelled. Nothing chosen here is saved anywhere.
function askBackupChoice(spec, first) {
  const dialog = $("#backup-choice-dialog");
  if (dialog.open) return Promise.resolve(null);
  const opener = document.activeElement;
  let current = first;
  let selected = "";
  let working = false;
  let outcome = null;
  let options = [];
  const chosen = () => options.find((option) => option.id === selected);
  const refresh = () => {
    const option = chosen();
    $("#backup-choice-folder").hidden = option?.id !== "folder";
    $("#backup-choice-skip-ack").hidden = option?.id !== "skip";
    const ok = $("#backup-choice-ok");
    ok.textContent = working ? "Working…" : option?.ok || "Continue";
    ok.className = option?.danger ? "danger solid" : "primary";
    ok.disabled = working || !option
      || (option.id === "skip" && !$("#backup-choice-ack").checked)
      || (option.id === "folder" && !$("#backup-choice-path").value.trim());
    $("#backup-choice-detail").textContent = option?.detail || "";
    $("#backup-choice-detail").hidden = !option?.detail;
  };
  const render = (error = "") => {
    options = backupOptions(current);
    if (spec.manualBackup) options = options.filter((item) => !["skip", "folder"].includes(item.id));
    if (!chosen()) selected = (options.find((option) => !option.danger) || options[0]).id;
    const dirty = isConfigDirty();
    $("#backup-choice-options").innerHTML = options.map((option) => {
      const blocked = option.id === "folder" && dirty;
      return `<label class="choice${option.danger ? " danger-choice" : ""}"><input type="radio" name="backup-choice" value="${escapeHtml(option.id)}"${option.id === selected ? " checked" : ""}${blocked ? " disabled" : ""}> <span>${escapeHtml(option.label)}${blocked ? ". Save or discard your unsaved Settings edits first." : ""}</span></label>`;
    }).join("");
    const notes = [
      ...(current.refused || []).map((item) => `${item.device} ${item.size} ${item.label ? `"${item.label}" ` : ""}${item.fstype}: ${item.reason}`),
      ...(current.mounted_elsewhere || []).map((item) => `${item.device} ${item.size} ${item.label ? `"${item.label}" ` : ""}${item.fstype}: already mounted at ${item.mountpoint}. Unmount it first to use it here.`),
      ...(current.system_disk_once && !current.system_disk_once.offered && current.system_disk_once.reason ? [`System disk: ${current.system_disk_once.reason}`] : []),
    ];
    $("#backup-choice-notes").innerHTML = notes.map((note) => `<li>${escapeHtml(note)}</li>`).join("");
    $("#backup-choice-notes").hidden = !notes.length;
    $("#backup-choice-error").textContent = error;
    $("#backup-choice-error").hidden = !error;
    refresh();
  };
  const folder = mountFolder(current.path);
  $("#backup-choice-title").textContent = spec.title;
  $("#backup-choice-intro").textContent = current.mount === "not_mounted"
    ? `The backup drive is not mounted (${folder}). ${spec.intro || ""} Choose how to handle the backup for this update only; nothing here is remembered.`.replace(/\s+/g, " ")
    : `The backup folder ${current.path || ""} is not on an external drive, so the normal backup cannot be required. ${spec.intro || ""} Choose how to handle the backup for this update only.`.replace(/\s+/g, " ");
  if (spec.manualBackup) {
    $("#backup-choice-intro").textContent = "The external drive is unavailable. Connect it and check again or choose a one-time option below. A backup pauses dashboards and logging for several minutes. Wait until you are safely docked.";
  }
  const items = [...(spec.items || []), ...(spec.warning ? [spec.warning] : [])];
  $("#backup-choice-items").innerHTML = items.map((item) => `<li>${escapeHtml(item)}</li>`).join("");
  $("#backup-choice-items").hidden = !items.length;
  $("#backup-choice-ack-text").textContent = SKIP_ACK_TEXT;
  $("#backup-choice-ack").checked = false;
  $("#backup-choice-path").value = "";
  $("#backup-choice-form").onsubmit = (event) => event.preventDefault();
  $("#backup-choice-options").onchange = (event) => { selected = String(event.target?.value || ""); refresh(); };
  $("#backup-choice-ack").onchange = refresh;
  $("#backup-choice-path").oninput = refresh;
  $("#backup-choice-cancel").onclick = () => dialog.close("cancel");
  $("#backup-choice-ok").onclick = async () => {
    const option = chosen();
    if (!option || working) return;
    if (option.id === "skip" && !$("#backup-choice-ack").checked) return;
    if (option.backup) {
      outcome = option.backup;
      dialog.close("ok");
      return;
    }
    const session = state.session;
    working = true;
    refresh();
    try {
      if (option.action === "folder") {
        const saved = await api("/api/config", { method: "POST", body: JSON.stringify({ settings: { VESSELSTACK_BACKUP: $("#backup-choice-path").value.trim() } }) });
        $("#backup-choice-path").value = "";
        // This option is unavailable while Settings has unsaved edits, so showing the saved values loses nothing.
        if (saved?.configuration && !isConfigDirty()) { state.config = saved.configuration; renderConfiguration(state.config); }
      }
      const next = await api("/api/backup-preflight");
      if (session !== state.session || !signedIn()) return;
      current = next;
      working = false;
      if (current.default_ok === true) {
        outcome = { mode: "require_mounted" };
        dialog.close("ok");
        return;
      }
      selected = "";
      render();
    } catch (error) {
      if (session !== state.session || !signedIn()) return;
      if (error.status === 401) { dialog.close("cancel"); requireReauth("Your session ended."); return; }
      working = false;
      render(error.message);
    }
  };
  return new Promise((resolve) => {
    dialog.onclose = () => {
      dialog.onclose = null;
      if (opener && opener.isConnected !== false && typeof opener.focus === "function") opener.focus();
      resolve(dialog.returnValue === "ok" ? outcome : null);
    };
    dialog.returnValue = "";
    render();
    dialog.showModal();
  });
}

// Asks first. When the normal mounted backup will not work, the owner picks what to do for this one
// request; otherwise the usual confirmation is shown unchanged. A failed lookup also falls back to the
// usual confirmation: the server still refuses to install without the normal backup.
async function confirmWithBackup(spec) {
  const session = state.session;
  let pre = null;
  try {
    pre = await api("/api/backup-preflight");
  } catch (error) {
    if (error.status === 401) { requireReauth("Your session ended."); return { proceed: false }; }
  }
  if (session !== state.session || !signedIn() || state.busy) return { proceed: false };
  if (!pre || pre.default_ok !== false) return { proceed: await ask(spec) };
  const choice = await askBackupChoice(spec, pre);
  if (!choice) return { proceed: false };
  return choice.mode === "require_mounted" ? { proceed: true } : { proceed: true, backup: choice };
}

// ---------------------------------------------------------------- session

function lock(force = false) {
  $("#device-menu").open = false;
  if (!force && isConfigDirty()) {
    ask(LOCK_CONFIRM).then((ok) => { if (ok) lock(true); });
    return;
  }
  clearTimeout(state.poller);
  clearTimeout(state.reconnectTimer);
  state.poller = null;
  // Sign this device out on the boat too; ignore failures, the local copy is dropped regardless.
  if (state.device || state.token) api("/api/auth/logout", { method: "POST", body: "{}" }).catch(() => {});
  state.token = "";
  state.device = "";
  dockgeSetupKey = ""; dockgeSetupSession = 0; dockgeSetupReady = false; dockgeSetupOperationId = null; dockgeSetupPresentedOperationId = null;
  forgetDevice();
  state.session += 1;
  if (typeof resetOwnerSetup === "function") resetOwnerSetup();
  state.saving = false;
  state.secureAccess.data = null;
  $("#secure-access-root")?.replaceChildren();
  state.config = null;
  state.backups = { loading: false, data: null, error: "", verified: new Set(), refreshedOperation: null };
  $("#backup-history").replaceChildren();
  $("#backup-settings-note").textContent = "";
  state.components = [];
  state.apps = { items: [], view: "installed", query: "", selected: null, details: null, loading: false, loaded: false, request: state.apps.request + 1, detailsRequest: state.apps.detailsRequest + 1, returnFocus: null, eventQuery: "" };
  state.containers = { items: [], loading: false, request: state.containers.request + 1, query: "", filter: "all", expanded: new Set(), events: new Map(), stale: false, refreshedAt: "" };
  state.status = null;
  state.releases = [];
  state.releaseChecked = false;
  state.releaseError = "";
  resetHome();
  state.busy = false;
  state.operationRunning = false;
  state.pendingOperation = null;
  state.configApply = null;
  state.configRevision = 0;
  state.lastOperationId = null;
  state.operation = null;
  state.notices = {};
  state.bootId = null;
  state.rollbackPath = "";
  state.componentSignature = "";
  $("#home-measurement").textContent = "Checking…";
  $("#home-measurement-title").textContent = "Latest boat reading";
  $("#owner-setup-measurement-title").textContent = "Latest boat reading";
  $("#owner-setup-measurement").textContent = "Not checked yet.";
  $("#owner-setup-source").value = "";
  $("#toast").className = "";
  $("#config-form").innerHTML = "";
  $("#banner").innerHTML = "";
  state.bannerHtml = "";
  $("#notice").innerHTML = "";
  $("#release-result").innerHTML = "";
  $("#apps-search").value = ""; $("#app-detail").innerHTML = ""; appNotice("");
  $("#apps-grid").innerHTML = "<p class=\"muted\">Checking apps…</p>";
  $("#containers-refresh").disabled = false;
  $("#containers-list").setAttribute("aria-busy", "false");
  $("#containers-search").value = "";
  $("#containers-filter").value = "all";
  $("#containers-notice").hidden = true;
  $("#containers-summary-text").textContent = "Checking containers…";
  $("#containers-refreshed").textContent = "";
  $("#containers-list").innerHTML = "<p class=\"muted\">Checking containers…</p>";
  $("#app-detail").hidden = true;
  resetDisplays();
  resetAiConnect();
  clearTimeout(pairing.timer);
  $("#pair-result").replaceChildren();
  sessionStorage.removeItem("vesselstack_control_token");
  $("#app").hidden = true;
  $("#lock").hidden = true;
  $("#device-menu").hidden = true;
  $("#login").hidden = false;
  $("#boat-name").textContent = "";
  $("#home-title").textContent = "Home";
  $("#token").value = "";
  $("#passphrase").value = "";
  loginError("");
  $("#token-disclosure").open = false;
  $("#pair-disclosure").open = false;
  resetSignIn();
  setConnection("locked");
  refreshAuthStatus();
}

function loginError(message, field = "") {
  $("#login-error").textContent = message;
  for (const id of ["token", "passphrase", "pair-code"]) {
    $(`#${id}`).setAttribute("aria-invalid", String(Boolean(message) && field === id));
  }
  if (field === "pair-code") $("#pair-disclosure").open = true;
  if (field === "token") $("#token-disclosure").open = true;
  if (field === "pair-code" || field === "token") $("#other-signin").open = true;
}

async function unlock() {
  const session = ++state.session;
  try {
    const config = await api("/api/config");
    if (session !== state.session) return;
    state.config = config;
    applyAccessMode(config.access_mode);
    // Keep the reminder across a reload of this tab. Never store settings or secrets here.
    try {
      if (sessionStorage.getItem(APPLY_PENDING_KEY)) state.configApply = { revision: state.configRevision, status: "saved" };
    } catch (_error) { /* storage blocked */ }
    if (state.token) sessionStorage.setItem("vesselstack_control_token", state.token);
    loginError("");
    state.secureSwitchUrl = "";
    $("#secure-switch-note").hidden = true;
    $("#login").hidden = true;
    $("#app").hidden = false;
    $("#device-menu").hidden = false;
    $("#lock").hidden = false;
    setConnection("connected");
    if (state.reauthDirty) {
      // Keep the user's locally edited controls intact across re-auth; the
      // fetched config becomes the new save/discard baseline.
      state.reauthDirty = false;
      updateConfigStatus();
    } else {
      renderConfiguration(config);
    }
    const requestedTab = new URLSearchParams(location.search).get("tab");
    if (["ai", "displays", "equipment", "setup", "apps", "containers", "backups", "settings", "updates", "maintenance"].includes(requestedTab)) selectTab(requestedTab);
    else {
      if ((!$("#home").hidden || !$("#setup").hidden) && typeof loadOwnerSetup === "function") { homePoll.readingsAt = Date.now(); loadOwnerSetup(); }
      if (!$("#home").hidden && typeof loadFirstRun === "function") loadFirstRun();
      renderHome();
      if (!$("#home").hidden) loadBoatStatus();
      scheduleHomePoll();
    }
    if (requestedTab === "settings" && location.hash === "#secure-app-access") setTimeout(() => {
      const secure = $("#secure-app-access");
      if (secure) secure.open = true;
      secure?.scrollIntoView({ block: "start" });
    }, 0);
    if (requestedTab !== "settings" && !$("#settings").hidden) loadSecureAccess();
    loadSignIn();
    loadAddress();
    await refreshStatus();
  } catch (error) {
    if (session !== state.session) return;
    setConnection("locked");
    // Only a rejected token is forgotten; a network problem keeps it for the retry.
    const usedDevice = !state.token && Boolean(state.device);
    // Only "not signed in" (401) drops the stored device. A 503 or a lost network keeps it for the next visit.
    if (error.status === 401) { sessionStorage.removeItem("vesselstack_control_token"); state.token = ""; state.device = ""; forgetDevice(); }
    refreshAuthStatus();
    loginError(error.status === 401
      ? (usedDevice ? `This device is no longer signed in. Enter the ${easy() ? "boat code" : "passphrase"} again.` : "That token wasn't accepted. Paste only the token, or the whole CONTROL_PANEL_TOKEN=… line.")
      : error.message, error.status === 401 && !usedDevice ? "token" : "");
  }
}

function requireReauth(message) {
  resetOwnAi();  // a key being shown must not stay in the page behind the sign-in screen
  resetHome();
  if (typeof resetOwnerSetup === "function") resetOwnerSetup();
  state.secureAccess.data = null;
  $("#secure-access-root")?.replaceChildren();
  state.reauthDirty = isConfigDirty();
  clearTimeout(state.poller);
  clearTimeout(state.reconnectTimer);
  state.poller = null;
  state.reconnectTimer = null;
  state.token = "";
  state.device = "";
  dockgeSetupKey = ""; dockgeSetupSession = 0; dockgeSetupReady = false; dockgeSetupOperationId = null; dockgeSetupPresentedOperationId = null;
  forgetDevice();
  state.session += 1;
  state.pendingOperation = null;
  state.configApply = null;
  state.configRevision = 0;
  state.operationRunning = false;
  state.busy = false;
  sessionStorage.removeItem("vesselstack_control_token");
  $("#login").hidden = false;
  $("#app").hidden = true;
  $("#lock").hidden = true;
  loginError("");
  // Turning Secure app access on signs this device out before the panel moves: keep the way there on screen.
  $("#secure-switch-note").hidden = !state.secureSwitchUrl;
  if (state.secureSwitchUrl) $("#secure-switch-note").innerHTML = `Secure app access is switching on, so you were signed out. <a href="${escapeHtml(state.secureSwitchUrl)}">Open the secure Control Panel</a>. Sign in here only if the switch failed.`;
  $("#login-error").textContent = `${message} Unlock again.${state.reauthDirty ? " Your unsaved edits are kept." : ""}`;
  $("#token").value = "";
  $("#passphrase").value = "";
  resetSignIn();
  setConnection("locked");
  refreshAuthStatus();
}

// ---------------------------------------------------------------- sign-in

// "Safari on Mac" style default name for this device, from the user agent.
function deviceLabel(agent = (typeof navigator !== "undefined" && navigator.userAgent) || "") {
  const browser = /Edg\//.test(agent) ? "Edge" : /OPR\/|Opera/.test(agent) ? "Opera" : /Firefox\//.test(agent) ? "Firefox"
    : /Chrome\/|CriOS/.test(agent) ? "Chrome" : /Safari\//.test(agent) ? "Safari" : "Browser";
  const system = /iPhone/.test(agent) ? "iPhone" : /iPad/.test(agent) ? "iPad" : /Android/.test(agent) ? "Android"
    : /Macintosh|Mac OS X/.test(agent) ? "Mac" : /Windows/.test(agent) ? "Windows" : /Linux/.test(agent) ? "Linux" : "";
  return system ? `${browser} on ${system}` : browser;
}

function formatEpoch(seconds) {
  const when = new Date(Number(seconds) * 1000);
  return Number.isNaN(when.getTime()) ? "unknown" : when.toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function formatWait(seconds) {
  const minutes = Math.ceil(Number(seconds) / 60);
  return minutes <= 1 ? "a minute" : `${minutes} minutes`;
}

function resetSignIn() {
  state.signin = { devices: null, error: "" };
  const root = $("#signin-root");
  if (root && root.replaceChildren) root.replaceChildren();
  const form = $("#signin-card");
  if (form) form.hidden = true;
  renderAddress(null);
}

// Shows the parts of the page that belong to this boat's sign-in mode.
function applyAccessMode(mode) {
  state.accessMode = mode === "easy" ? "easy" : "strict";
  const on = easy();
  $$("[data-easy]").forEach((node) => { node.hidden = !on; });
  $$("[data-strict]").forEach((node) => { node.hidden = on; });
  // Strict shows the other sign-in methods as before; easy tucks them under one disclosure.
  $("#other-signin-summary").hidden = !on;
  $("#other-signin").className = on ? "disc" : "";
  // Never close over a method someone is using or an error just opened.
  $("#other-signin").open = !on || state.passphraseSet === false || $("#pair-disclosure").open || $("#token-disclosure").open;
  $("#passphrase-label").textContent = on ? "Boat code" : "Passphrase";
  $("#remember-row").hidden = on;
  $("#pair-chat").textContent = on ? "Invite crew to Boat Chat" : "Add to Boat Chat";
  $("#pair-admin-row").hidden = on;
  $("#current-passphrase-label").textContent = on ? "Current boat code" : "Current passphrase";
  $("#new-passphrase-label").textContent = on ? "New boat code (at least 6 characters, 8 if only digits)" : "New passphrase (at least 12 characters)";
  $("#confirm-passphrase-label").textContent = on ? "Repeat the new boat code" : "Repeat the new passphrase";
  $("#signin-mode").textContent = `Sign-in mode: ${on ? "Easy" : "Strict"}. To change it, run this on the boat computer: sudo vesselstackctl access ${on ? "strict" : "easy"}`;
}

async function refreshAuthStatus() {
  try {
    const response = await fetch("/api/auth/status");
    const payload = await response.json();
    // A failed reply says nothing about whether a passphrase is set.
    state.passphraseSet = response.ok === false ? null : Boolean(payload.passphrase_set);
    if (response.ok !== false || payload.access_mode) applyAccessMode(payload.access_mode);
  } catch (_error) {
    state.passphraseSet = null; // unknown: leave the passphrase form usable
  }
  $("#passphrase-form").hidden = state.passphraseSet === false;
  $("#passphrase-hint").hidden = state.passphraseSet !== false;
  $("#device-label-row").hidden = easy() || !$("#remember-device").checked;
  if (state.passphraseSet === false) { $("#pair-disclosure").open = true; $("#other-signin").open = true; }
}

async function passphraseLogin() {
  const passphrase = $("#passphrase").value;
  if (!passphrase) { loginError(easy() ? "Enter your boat code." : "Enter your passphrase.", "passphrase"); $("#passphrase").focus(); return; }
  const remember = easy() || Boolean($("#remember-device").checked);
  const label = (easy() ? "" : $("#device-label").value.trim()) || deviceLabel();
  loginError("");
  try {
    const result = await api("/api/auth/login", { method: "POST", body: JSON.stringify({ passphrase, remember, label }) });
    forgetDevice();
    // The server's answer wins: it remembers every easy-mode device, even if this page had not learned the mode yet.
    try { (remember || result.remember === true ? localStorage : sessionStorage).setItem(DEVICE_KEY, result.device_token); } catch (_error) { /* kept in memory for this page only */ }
    $("#passphrase").value = "";
    state.token = "";
    state.device = result.device_token;
    state.deviceId = result.device_id;
    unlock();
    if (result.note) toast(result.note, true); // stays until dismissed
  } catch (error) {
    $("#passphrase").value = "";
    if (error.status === 429) loginError(`Too many attempts. Try again in ${formatWait(error.retryAfter)}, or use the long token.`);
    else if (error.status === 401) loginError(easy() ? "That boat code wasn't accepted." : "That passphrase wasn't accepted.", "passphrase");
    else { loginError(error.message); if (error.status === 409) refreshAuthStatus(); }
  }
}

async function loadSignIn() {
  const session = state.session;
  $("#signin-card").hidden = false;
  try {
    const info = await api("/api/auth/devices");
    if (session !== state.session) return;
    state.signin = { devices: info.devices, max: info.max_devices, passphraseSet: info.passphrase_set, via: info.via, error: "" };
  } catch (error) {
    if (session !== state.session) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    state.signin = { devices: null, error: error.message };
  }
  renderSignIn();
}

function renderSignIn() {
  const info = state.signin || {};
  const root = $("#signin-root");
  const rows = (info.devices || []).map((device) => h("li", { class: "device-row" },
    h("div", { class: "d" },
      h("strong", { text: device.label }),
      device.current ? h("span", { class: "chip", text: "this device" }) : null,
      h("span", { class: "small muted", text: `Signed in ${formatEpoch(device.created)} · last seen ${formatEpoch(device.last_seen)} · expires ${formatEpoch(device.expires)}` })),
    h("button", { type: "button", "data-revoke-device": device.id, text: device.current ? "Sign out" : "Revoke" })));
  // replaceChildren turns a null into the text "null", so empty parts are dropped first.
  root.replaceChildren(...[
    info.error ? h("p", { class: "field-err", text: `Signed-in devices are unavailable: ${info.error}` }) : null,
    info.devices && !rows.length ? h("p", { class: "small muted", text: easy() ? "No devices are signed in with the boat code." : "No devices are signed in with a passphrase." }) : null,
    rows.length ? h("ul", { class: "device-list" }, rows) : null,
    rows.length ? h("p", {}, h("button", { type: "button", class: "danger", "data-revoke-all": "1", text: "Revoke all devices" })) : null,
  ].filter(Boolean));
  $("#signin-current-row").hidden = !info.passphraseSet || info.via === "token";
  const word = easy() ? "boat code" : "passphrase";
  $("#passphrase-save").textContent = info.passphraseSet ? `Change ${word}` : `Set ${word}`;
  $("#signin-state").textContent = easy()
    ? (info.passphraseSet ? "One boat code signs in here and to Boat Chat. Changing it signs every other device out."
      : "No boat code is set. Choose one (at least 6 characters, 8 if only digits) to use it instead of the long token.")
    : info.passphraseSet
    ? "Passphrase sign-in is on. Changing it signs every other device out."
    : "Passphrase sign-in is off. Set a passphrase (at least 12 characters) to use it instead of the long token.";
}

async function savePassphrase(event) {
  event.preventDefault();
  const next = $("#new-passphrase").value;
  const error = $("#signin-error");
  error.textContent = "";
  if (next !== $("#confirm-passphrase").value) { error.textContent = easy() ? "The two new boat codes differ." : "The two new passphrases differ."; return; }
  if (next.length < (easy() ? 6 : 12)) { error.textContent = easy() ? "Use at least 6 characters." : "Use at least 12 characters; a few random words work well."; return; }
  try {
    const body = { new: next };
    if (!$("#signin-current-row").hidden) body.current = $("#current-passphrase").value;
    const result = await api("/api/auth/passphrase", { method: "POST", body: JSON.stringify(body) });
    ["#current-passphrase", "#new-passphrase", "#confirm-passphrase"].forEach((id) => { $(id).value = ""; });
    const saved = easy() ? "Boat code saved." : "Passphrase saved.";
    const signedOut = result.revoked_others ? ` ${result.revoked_others} other device(s) were signed out.` : "";
    toast(`${result.note || saved}${signedOut}`, Boolean(result.note));
    if (result.note) error.textContent = result.note;  // a toast goes away; this stays until the next change
    loadSignIn();
  } catch (failure) {
    if (failure.status === 401 && (failure.reason === "current_passphrase" || /current passphrase/i.test(failure.message))) error.textContent = failure.message;
    else if (failure.status === 401) requireReauth("Your session ended.");
    else error.textContent = failure.status === 429 ? `Too many attempts. Try again in ${formatWait(failure.retryAfter)}.` : failure.message;
  }
}

async function revokeDevices(target) {
  try {
    const result = await api("/api/auth/devices/revoke", { method: "POST", body: JSON.stringify({ id: target }) });
    if (result.revoked_current) { lock(true); return; }
    toast(target === "all" ? "All devices were signed out." : "Device revoked.");
    loadSignIn();
  } catch (failure) {
    if (failure.status === 401) requireReauth("Your session ended."); else toast(failure.message, true);
  }
}


// ---------------------------------------------------------------- pairing links

const PAIR_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
// What a person typed (case, dashes and spaces ignored; I/L read as 1, O as 0) -> canonical code, or "".
function normalizePairingCode(text) {
  const cleaned = String(text || "").toUpperCase().replace(/[\s-]/g, "").replace(/[IL]/g, "1").replace(/O/g, "0");
  return cleaned.length === 10 && [...cleaned].every((ch) => PAIR_ALPHABET.includes(ch)) ? cleaned : "";
}

// Reads #pair=CODE and removes it from the address bar and history BEFORE anything is requested.
function takePairFragment() {
  if (typeof location === "undefined" || !location.hash) return "";
  const match = /(?:^|[#&])pair=([^&]*)/.exec(location.hash);
  if (!match) return "";
  try { history.replaceState(null, "", location.pathname + location.search); } catch (_error) { /* the fragment may stay visible */ }
  try { return decodeURIComponent(match[1]); } catch (_error) { return ""; }
}

async function redeemPairing(raw, fromLink = false) {
  const code = normalizePairingCode(raw);
  if (!code) { loginError("That pairing code doesn't look right. It has 10 letters and numbers, like ABCDE-FGHJK.", "pair-code"); return false; }
  loginError("");
  try {
    const result = await api("/api/auth/pair", { method: "POST", body: JSON.stringify({ code, label: deviceLabel(), ...(fromLink ? { from_link: true } : {}) }) });
    if (result.already_signed_in) { unlock(); return true; }
    forgetDevice();
    try { localStorage.setItem(DEVICE_KEY, result.device_token); } catch (_error) { /* kept in memory for this page only */ }
    $("#pair-code").value = "";
    state.token = "";
    state.device = result.device_token;
    state.deviceId = result.device_id;
    unlock();
    return true;
  } catch (error) {
    $("#pair-code").value = "";
    if (error.status === 429) loginError(`Too many attempts. Try again in ${formatWait(error.retryAfter)}, or use the long token.`);
    else if (error.status === 401) loginError("That pairing code was not accepted or has expired. Ask for a new one.", "pair-code");
    else loginError(error.message);
    return false;
  }
}

const pairing = { timer: null, expires: 0 };

// An address on the boat computer itself would open the phone's own loopback, so it is never shown as a QR code.
function localOnlyLink(result) {
  if (result.tunnel) return true;
  try { return isLoopback(new URL(result.url).hostname); } catch (_error) { return false; }
}

function localOnlyHelp(result) {
  const chat = result.for === "chat";
  const next = chat
    ? h("button", { type: "button", class: "primary", text: "Change the Boat Chat address" })
    : h("button", { type: "button", class: "primary", "data-tab-link": "settings", "data-anchor": "secure-app-access", text: "Set up secure access" });
  if (chat) next.addEventListener?.("click", () => ownerSetting("BOAT_CHAT_HOST"));
  return [
    h("h3", { text: "A phone can't open this yet" }),
    h("p", { text: `${chat ? "Boat Chat" : "The Control Panel"} only answers on the boat computer, so its address would not work on a phone.` }),
    h("p", { text: chat ? "Set its address to your boat network, save and apply, then make a new code."
      : "Set up secure access. Then open the secure Control Panel on boat Wi-Fi and add the phone from there." }),
    h("p", {}, next),
    chat ? null : h("p", { class: "small muted" }, "Adding a computer that has its own SSH tunnel? Type this code on its sign-in screen: ",
      h("strong", { class: "mono", text: result.code })),
  ];
}

function qrSvg(modules, label) {
  const size = modules.length;
  let path = "";
  modules.forEach((row, y) => row.forEach((cell, x) => { if (cell) path += `M${x} ${y}h1v1h-1z`; }));
  return sv("svg", { class: "qr", viewBox: `-2 -2 ${size + 4} ${size + 4}`, role: "img", "aria-label": label, "shape-rendering": "crispEdges" },
    sv("rect", { x: -2, y: -2, width: size + 4, height: size + 4, fill: "#fff" }),
    sv("path", { d: path, fill: "#000" }));
}

function renderAddress(result) {
  const card = $("#address-card");
  const urls = result?.urls || [];
  card.hidden = !urls.length;
  if (!urls.length) { $("#address-body").replaceChildren(); return; }
  const link = (url) => h("a", { href: url, class: "mono", text: url });
  $("#address-body").replaceChildren(
    h("p", { text: "Bookmark this address and use the same one every day. A different address may ask you to sign in again." }),
    h("p", {}, link(urls[0])),
    urls.length > 1 ? h("p", { class: "small" }, "If that does not open, try ", ...urls.slice(1).flatMap((url, index) => [index ? " or " : "", link(url)]), ". This number can change.") : "",
    h("p", { text: "Scan with a phone on the boat network to open this page. The code holds only the address." }),
    qrSvg(result.modules, "QR code for the boat’s address"),
    h("p", { class: "small muted", text: "On a phone, open the address, then choose Add to Home Screen from the browser menu." }));
}

async function loadAddress() {
  const session = state.session;
  try {
    const result = await api("/api/address");
    if (session === state.session) renderAddress(result);
  } catch (_error) { /* the card is a convenience: stay hidden */ }
}

function renderPairing(result) {
  const root = $("#pair-result");
  clearTimeout(pairing.timer);
  if (localOnlyLink(result)) {
    root.replaceChildren(...localOnlyHelp(result).filter(Boolean));
    return;
  }
  pairing.expires = result.expires_at;
  const tick = () => {
    const left = Math.max(0, Math.round(pairing.expires - Date.now() / 1000));
    const clock = $("#pair-countdown");
    if (clock) clock.textContent = left > 0 ? `Expires in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}. Works once.` : "Expired.";
    if (left > 0) pairing.timer = setTimeout(tick, 1000);
    else root.replaceChildren(h("p", { text: "That code has expired. Make a new one above." }));
  };
  const target = result.for === "chat" ? "Boat Chat" : "the Control Panel";
  root.replaceChildren(
    h("p", { text: `Scan with the phone camera to sign it in to ${target}${result.admin ? " with admin rights" : ""}.` }),
    qrSvg(result.modules, "Pairing QR code"),
    h("p", {}, h("a", { href: result.url, class: "mono", text: result.url })),
    h("p", {}, "Or type this code on the sign-in screen: ", h("strong", { class: "mono", text: result.code })),
    h("p", { id: "pair-countdown", class: "small muted" }),
    h("p", { class: "small muted", text: result.url.startsWith("https:") ? "Set up trust on the new device first. Anyone who scans this code before it expires can sign in." : "Anyone who scans this before it expires gets a signed-in device. The link is plain HTTP on your boat network." }));
  tick();
}

async function createPairing(target) {
  const error = $("#pair-error");
  error.textContent = "";
  clearTimeout(pairing.timer);
  $("#pair-result").replaceChildren(h("p", { class: "muted", text: "Making a code…" }));
  try {
    const result = await api("/api/auth/pairing", { method: "POST", body: JSON.stringify({ for: target, admin: !easy() && target === "chat" && Boolean($("#pair-admin").checked), label: "" }) });
    renderPairing(result);
  } catch (failure) {
    $("#pair-result").replaceChildren();
    if (failure.status === 401) requireReauth("Your session ended.");
    else error.textContent = failure.message;
  }
}

// ---------------------------------------------------------------- tabs

const compactTabs = window.matchMedia?.("(max-width: 760px)");

function setTabSelection(name) {
  $$("[data-tab]").forEach((item) => {
    const selected = item.dataset.tab === name;
    item.classList.toggle("active", selected);
    if (selected) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  const activeTab = $("[data-tab].active");
  const overflowSelected = Boolean(activeTab?.closest(".tabs-more"));
  const moreLabel = $("#tabs-more-label");
  if (moreLabel) {
    moreLabel.classList.toggle("active", overflowSelected);
    moreLabel.setAttribute("aria-label", overflowSelected
      ? `More sections, ${activeTab.dataset.tab === "updates" ? "Updates" : activeTab.textContent.trim()} selected`
      : "More sections");
  }
}

// Scroll to a card on the tab that was just opened (a card that is still hidden is left alone).
function scrollToCard(id) {
  const card = document.getElementById(String(id));
  if (!card || card.hidden) return;
  let disclosure = card;
  while (disclosure) {
    if (disclosure.tagName === "DETAILS") disclosure.open = true;
    disclosure = disclosure.parentElement;
  }
  card.scrollIntoView?.({ block: "start" });
  const target = card.querySelector?.("h2, h3");
  if (target) { target.tabIndex = -1; target.focus?.({ preventScroll: true }); }
}

function selectTab(name, options = {}) {
  setTabSelection(name);
  $$(".tab-panel").forEach((panel) => { panel.hidden = panel.id !== name; });
  if (options.focus) {
    const heading = document.getElementById(name)?.querySelector("h1, h2");
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }
  if (name === "settings") { loadSecureAccess(); refetchPendingOptions(); }
  if (name === "ai") { renderAiConnect(); state.agent.on = true; loadAgentChanges(); loadOwnAi(); }
  else leaveAiConnect();
  if (name === "displays") loadDisplays(false);
  if (name === "equipment") loadEquipment();
  if (name === "apps") {
    loadApps();
    if (state.apps.selected) loadAppDetails(state.apps.selected);
  }
  if (name === "containers") loadContainers();
  if (name === "backups") loadBackups();
  if ((name === "home" || name === "setup") && typeof loadOwnerSetup === "function") { homePoll.readingsAt = Date.now(); loadOwnerSetup(); }
  if (name === "home") { renderHome(); loadBoatStatus(); }
  scheduleHomePoll();
  if (name === "home" && typeof loadFirstRun === "function") loadFirstRun();
}

function containerState(item) {
  if ((item.group === "other" || item.disabled) && ["exited", "created", "paused"].includes(item.state)) {
    return [({ exited: "Stopped", created: "Not started", paused: "Paused" })[item.state], "unknown"];
  }
  if (item.state === "running") {
    if (item.health === "unhealthy") return ["Unhealthy", "danger"];
    if (item.health === "starting") return ["Starting", "unknown"];
    return [item.health === "healthy" ? "Healthy" : "Running", "running"];
  }
  return [({ exited: "Stopped", dead: "Failed", paused: "Paused", restarting: "Restarting",
    created: "Not started", removing: "Removing" })[item.state] || "Unknown", "danger"];
}

function containerVisible(item) {
  const { query, filter } = state.containers;
  if (filter === "running" && item.state !== "running") return false;
  if (filter === "attention" && containerState(item)[1] !== "danger") return false;
  return [item.name, item.label, item.description, item.image].some((value) =>
    String(value || "").toLowerCase().includes(query.trim().toLowerCase()));
}

function containerDetails(item) {
  const c = state.containers;
  const id = escapeHtml(item.id);
  const managed = item.group === "core" && item.id;
  const metrics = [
    ["Uptime", item.uptime_seconds == null ? null : formatAppUptime(item.uptime_seconds).replace(" uptime", "")],
    ["CPU", item.cpu_percent == null ? null : `${item.cpu_percent}%`],
    ["Memory", item.memory_mb == null ? null : `${item.memory_estimated ? "≈ " : ""}${item.memory_mb} MB`],
    ["Restarts", item.restarts],
  ];
  const buttons = managed && !c.stale ? (item.actions || []).filter(action =>
    ["start","stop","restart","update"].includes(action)).map(action =>
    `<button type="button" data-container-action="${action}" data-container-id="${id}"
       data-fk="container-${id}-${action}" ${state.busy ? "disabled" : ""}>${action === "update" ? "Change version" : action[0].toUpperCase() + action.slice(1)}</button>`).join("") : "";
  const event = c.events.get(item.name);
  const history = item.id && item.group !== "other" ? `
    <div class="container-events">
      <button type="button" class="linklike" data-container-events="${escapeHtml(item.name)}" data-fk="events-${id}">
        ${event ? "Refresh recent events" : "Check recent events"}</button>
      ${event ? `<p role="status" class="small">${escapeHtml(event.message)}</p>` : ""}
    </div>` : "";
  const guidance = item.group === "other" ? "Read-only here. Use the tool that created this container to manage it."
    : item.id === "dockge" ? "Dockge manages custom projects. VesselStack looks after the boat’s built-in services."
    : item.description;
  return `<div class="container-detail">
    <p>${escapeHtml(guidance)}</p>
    <dl class="container-metrics">${metrics.map(([label,value]) =>
      `<div><dt>${label}</dt><dd>${escapeHtml(value ?? "Unavailable")}</dd></div>`).join("")}</dl>
    ${item.memory_estimated ? '<p class="small muted">Memory is estimated from running processes. Shared memory may count more than once.</p>' : ""}
    <p class="small">Container <span class="mono">${escapeHtml(item.name)}</span></p>
    <p class="small">Image <span class="mono">${escapeHtml(item.image || "Unavailable")}</span></p>
    ${item.release_version ? `<p class="small">Included with VesselStack · ${escapeHtml(item.release_version)}
      ${item.update_available === true ? '<strong class="container-update">Newer version available</strong>' : ""}</p>` : ""}
    ${history}
    <div class="container-actions">${buttons}${item.group === "addon" ?
      '<button type="button" data-tab-link="apps">Go to Apps</button>' : ""}</div>
  </div>`;
}

function containerCard(item) {
  const [status,tone] = containerState(item);
  const expanded = state.containers.expanded.has(item.name);
  const subtitle = item.uptime_seconds != null && item.state === "running" ?
    formatAppUptime(item.uptime_seconds) : item.name;
  return `<article class="container-card">
    <button type="button" class="container-summary" data-container-toggle="${escapeHtml(item.name)}"
      data-fk="toggle-${escapeHtml(item.name)}" aria-expanded="${expanded}">
      <span class="container-dot ${tone}" aria-hidden="true"></span>
      <span class="container-title"><strong>${escapeHtml(item.label || item.name)}</strong>
        <span class="small muted">${escapeHtml(subtitle)}</span></span>
      <span class="container-usage">${item.cpu_percent == null ? "" : escapeHtml(item.cpu_percent) + "% CPU"}</span>
      <span class="container-usage">${item.memory_mb == null ? "" : (item.memory_estimated ? "≈ " : "") + escapeHtml(item.memory_mb) + " MB"}</span>
      <span class="container-state ${tone}">${status}</span>
      <span class="container-chevron" aria-hidden="true">${expanded ? "−" : "+"}</span>
    </button>${expanded ? containerDetails(item) : ""}
  </article>`;
}

function renderContainers() {
  const c = state.containers;
  const root = $("#containers-list");
  const focus = root.contains?.(document.activeElement) && document.activeElement?.dataset?.fk;
  const running = c.items.filter(item => item.state === "running").length;
  const attention = c.items.filter(item => containerState(item)[1] === "danger").length;
  $("#containers-summary-text").textContent = c.refreshedAt ?
    `${running} of ${c.items.length} running${attention ? " · " + attention + (attention === 1 ? " needs attention" : " need attention") : ""}` : "Checking containers…";
  $("#containers-refreshed").textContent = c.refreshedAt ?
    `Updated ${new Date(c.refreshedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "";
  const empty = !c.items.length ? "No Docker containers found on this computer."
    : c.filter === "attention" && !c.query.trim() ? "No containers need attention."
    : "No matches. Try a different name or filter.";
  const groups = [["core", "VesselStack services"], ["addon", "Optional apps"], ["other", "Other containers"]];
  const visible = c.items.filter(containerVisible);
  root.innerHTML = groups.map(([key,label]) => {
    const rows = visible.filter(item => item.group === key);
    return rows.length ? `<h2 class="containers-group-heading">${label}</h2><div class="container-group">${rows.map(containerCard).join("")}</div>` : "";
  }).join("") || `<p class="muted">${c.refreshedAt ? empty : ""}</p>`;
  if (focus) [...root.querySelectorAll("[data-fk]")].find(btn => btn.dataset.fk === focus)?.focus({preventScroll:true});
}

async function containerEvents(item) {
  const c = state.containers;
  if (!item?.id || item.group === "other" || c.events.get(item.name)?.loading) return;
  c.events.set(item.name, {loading:true, message:"Checking the last 10 minutes…"});
  renderContainers();
  try {
    const data = await api(`/api/apps/${encodeURIComponent(item.id)}/details`);
    const checked = new Date().toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"});
    const summary = data.events?.length ? data.events.join(" · ") : "No recognized events in the preceding 10 minutes.";
    c.events.set(item.name, {message:`Checked ${checked} · ${summary}`});
  } catch (error) {
    if (c !== state.containers) return;
    if (error.status === 401) return requireReauth("Your session ended.");
    c.events.set(item.name, {message:"Couldn’t read recent events. Try again."});
  }
  if (c === state.containers && signedIn()) renderContainers();
}

async function loadContainers() {
  if (!signedIn() || $("#containers")?.hidden) return;
  if (state.containers.loading) return;
  const request = ++state.containers.request;
  state.containers.loading = true;
  $("#containers-refresh").disabled = true;
  $("#containers-list").setAttribute("aria-busy", "true");
  try {
    const data = await api("/api/containers");
    if (request !== state.containers.request || !signedIn()) return;
    if (!Array.isArray(data.containers)) throw new Error("Missing inventory");
    state.containers.stale = false;
    state.containers.items = data.containers;
    const names = new Set(data.containers.map(item => item.name));
    for (const key of state.containers.expanded) if (!names.has(key)) state.containers.expanded.delete(key);
    for (const key of state.containers.events.keys()) if (!names.has(key)) state.containers.events.delete(key);
    state.containers.refreshedAt = new Date().toISOString();
    $("#containers-notice").hidden = true;
    renderContainers();
  } catch (error) {
    if (request !== state.containers.request || !signedIn()) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    state.containers.stale = true;
    renderContainers();
    if (!state.containers.refreshedAt) $("#containers-summary-text").textContent = "Status unavailable";
    $("#containers-notice").textContent = state.containers.refreshedAt
      ? "Showing older information. Refresh before making changes." : "Couldn’t check containers. Try Refresh again.";
    $("#containers-notice").hidden = false;
  } finally {
    if (request === state.containers.request) {
      state.containers.loading = false;
      $("#containers-refresh").disabled = false;
      $("#containers-list").setAttribute("aria-busy", "false");
    }
  }
}

// ---------------------------------------------------------------- Backup & recovery

const backupBytes = (value) => {
  let size = Number(value);
  if (!Number.isFinite(size) || size < 0) return "unknown size";
  const units = ["bytes", "KB", "MB", "GB", "TB"];
  let unit = 0;
  while (size >= 1000 && unit < units.length - 1) {
    size /= 1000;
    unit += 1;
  }
  const shown = size >= 10 || unit === 0 ? Math.round(size) : size.toFixed(1);
  return `${shown} ${units[unit]}`;
};
const backupDate = (seconds) => {
  const value = Number(seconds);
  return Number.isFinite(value)
    ? new Date(value * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
    : "date unavailable";
};
const backupRunLabel = (value) => {
  if (!value) return "";
  if (typeof value === "number" || /^\d+(?:\.\d+)?$/.test(String(value))) return backupDate(value);
  return formatNextRun(String(value));
};

function renderBackupSettings() {
  if (!state.config || !$("#backup-setting-schedule")) return;
  if (state.backups.dirty) return;
  $("#backup-discard").hidden = true;
  const v = state.config.values || {};
  $("#backup-setting-schedule").value = String(v.VESSELSTACK_BACKUP_SCHEDULE || "off");
  $("#backup-setting-time").value = String(v.VESSELSTACK_BACKUP_TIME ?? "03:30");
  $("#backup-setting-keep").value = String(v.VESSELSTACK_BACKUP_KEEP || "2");
  $("#backup-setting-system-disk").checked = String(v.VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK ?? "false") === "true";
  const folder = $("#backup-setting-folder");
  if (folder) folder.value = String(v.VESSELSTACK_BACKUP || state.backups.data?.status?.path || "");
  const folders = $("#backup-folders");
  if (folders) folders.innerHTML = (state.backups.data?.destinations || []).map((path) => `<option value="${escapeHtml(path)}"></option>`).join("");
}

// Backup buttons that ask the boat computer for something. Cancel and Discard only change this page.
const BACKUP_SERVER_BUTTONS = '[data-backup-action]:not([data-backup-action="restore-cancel"]):not([data-backup-action="discard"])';

function renderBackups() {
  const data = state.backups.data;
  const status = $("#backup-protection-status");
  const capacity = $("#backup-capacity");
  const history = $("#backup-history");
  if (!status || !history) return;
  // Loading and error text replace the flow; if it had focus, give it back when the flow returns.
  if ((state.backups.loading || state.backups.error) && state.backups.restore && history.contains?.(document.activeElement)) Object.assign(state.backups.restore, { drawn: "", held: true });
  if (state.backups.loading) {
    status.textContent = "Checking backup storage…";
    history.innerHTML = "<p class=\"muted\">Loading saved copies…</p>";
    return;
  }
  if (state.backups.error) {
    status.innerHTML = `<span class="status-dot danger"></span>${escapeHtml(state.backups.error)}`;
    history.innerHTML = `<p class="small warn-text">${escapeHtml(state.backups.error)}</p>`;
    return;
  }
  const s = data?.status || {};
  const archives = Array.isArray(data?.archives) ? data.archives : [];
  const recent = archives.find((row) => row.location === "drive");
  const driveCopies = archives.filter((row) => row.location === "drive").length;
  const computerCopies = archives.filter((row) => row.location !== "drive").length;
  const copyCount = data.truncated ? `Showing ${archives.length.toLocaleString()} most recent copies` : `${archives.length.toLocaleString()} saved ${archives.length === 1 ? "copy" : "copies"}`;
  const failed = s.last_scheduled?.result === "failed" && s.schedule !== "off";
  const ready = s.state === "ok" && s.mount === "mounted" && recent && !failed;
  const title = failed ? "Last automatic backup failed" : ready ? "External drive connected"
    : s.mount === "system_disk" ? "Copies are on the boot disk" : s.message || "Check your backup drive";
  const recovery = { running: "Recovery in progress. Reconnect after services restart.",
    attention: "Data restored. Homepage needs attention. Check services in Apps before using your dashboards.",
    failed: "Recovery needs attention. Check the boat computer before trying again.",
    succeeded: "Last recovery completed. Check your apps and readings." };
  const warning = data?.secure ? "" : easy() ? `Saved copies are locked here. ${EASY_LOCKED_HELP}` : "Open the secure Control Panel on boat Wi-Fi to manage saved copies.";
  status.innerHTML = `<span class="status-dot ${ready ? "good" : "warn"}"></span><strong>${escapeHtml(title)}</strong>
    ${s.last_backup_at ? `<span class="small muted">Last copy ${escapeHtml(backupDate(s.last_backup_at))}</span>` : ""}
    <span class="small muted">${copyCount}${s.mount === "mounted" ? ` · ${driveCopies.toLocaleString()} on external drive` : ""}${computerCopies ? ` · ${computerCopies.toLocaleString()} on this computer` : ""}</span>
    <span class="small muted">${escapeHtml(warning)}</span>
    <span class="small muted">${escapeHtml(recovery[data?.restore_state] || "")}</span>`;
  const hasSpace = data?.free_bytes != null && data.total_bytes > 0;
  const size = (s.mount === "mounted" ? recent : archives[0])?.size_bytes;
  capacity.textContent = hasSpace ? `${backupBytes(data.free_bytes)} free of ${backupBytes(data.total_bytes)}` +
    (size ? ` · About ${Math.floor(data.free_bytes / size).toLocaleString()} more copies at the last size` : "")
    : "Free space will appear when the backup folder is available.";
  const meter = $("#backup-space");
  if (meter) {
    meter.hidden = !hasSpace;
    if (hasSpace) meter.value = 1 - data.free_bytes / data.total_bytes;
  }
  const planNote = $("#backup-plan-note");
  if (planNote) planNote.textContent = s.next_run ? `Next run · ${backupRunLabel(s.next_run)}. Times are local to the boat computer. Allow up to 15 minutes for the start.`
    : s.schedule && s.schedule !== "off" ? "No next run confirmed. Check that you applied your plan."
    : "Automatic backups are off.";
  if (!archives.length) {
    history.innerHTML = "<p class=\"muted\">No copies available here. Check your drive or make a new backup.</p>";
    return;
  }
  // A fresh backup can prune the copy that was chosen, so the flow only lives as long as its row.
  const flow = state.backups.restore;
  const gone = flow && !archives.some((item) => String(item.id) === flow.id);
  if (gone) state.backups.restore = null;
  const hadFocus = Boolean(history.contains?.(document.activeElement));
  history.innerHTML = archives.map((item) => {
    const id = escapeHtml(item.id);
    const verified = state.backups.verified.has(String(item.id));
    const label = item.kind === "scheduled" ? "Automatic copy" : item.kind === "pre-update" ? "Before-update copy" : "Manual or update copy";
    const button = (action, text) => `<button type="button" class="quiet small ${action === "delete" ? "danger-text" : ""}"
      data-backup-action="${action}" data-backup-id="${id}">${text}</button>`;
    return `<article class="backup-row" data-copy="${id}"><div><strong>${label}</strong>
      <span class="small muted">${escapeHtml(backupDate(item.created_at))} · ${escapeHtml(backupBytes(item.size_bytes))} · ${item.location === "drive" ? "External drive" : "This computer"}</span>
      ${verified ? '<span class="backup-verified">✓ Verified</span>' : ""}</div>
      <div class="backup-row-actions">
        ${item.restorable === true ? `<button type="button" data-backup-action="restore-open" data-backup-id="${id}">Restore…</button>` : ""}
        ${data.secure ? `<details class="backup-more"><summary>More</summary><div>${button("verify", verified ? "Verify again" : "Verify")}${button("download", "Download")}${button("delete", "Delete")}</div></details>` : ""}</div>
      ${state.backups.restore?.id === String(item.id) ? restoreFlow(state.backups.restore, data.secure) : ""}
      ${!item.restorable ? '<span class="small muted">Restore this copy from the boat computer.</span>' : ""}</article>`;
  }).join("");
  const open = state.backups.restore;
  // Other redraws leave focus alone; a new step takes it without scrolling someone who is reading elsewhere.
  if (open && (hadFocus || open.drawn !== open.step)) focusRestore(undefined, { preventScroll: !hadFocus && !open.held });
  if (open) Object.assign(open, { drawn: open.step, held: false });
  // A redrawn list starts enabled. While the boat cannot be reached it must not.
  if (state.connection === "disconnected") $$(BACKUP_SERVER_BUTTONS).forEach((button) => { button.disabled = true; });
  if (gone) history.insertAdjacentHTML("afterbegin", '<p class="small warn-text">The copy you chose is no longer in the list.</p>');
  if (data.truncated) history.insertAdjacentHTML("beforeend", '<p class="small">Only the 500 most recent copies are shown.</p>');
}

// One way to restore: check the copy, make a fresh backup, type RESTORE. The server checks the copy again.
function restoreFlow(flow, secure) {
  const id = escapeHtml(flow.id);
  const button = (action, text, kind = "") => `<button type="button" class="${kind}" data-backup-action="${action}" data-backup-id="${id}">${text}</button>`;
  const steps = {
    check: ["Checking this copy…", ""],
    failed: ["This copy could not be checked, or did not pass. Keep your other copies.", button("restore-open", "Check again", "primary")],
    backup: ["This copy passed its check. Next, back up the boat as it is now.", button("restore-backup", "Back up now", "primary")],
    backing: ["Making a fresh backup. Services pause while it runs.", ""],
    confirm: ["Fresh backup made. Restoring replaces newer settings, passwords and readings.", button("restore", "Restore this copy", "danger solid")],
  };
  const [text, action] = secure ? steps[flow.step] || steps.check
    : easy() ? [`Restore is locked here. ${EASY_LOCKED_HELP}`, ""]
    : ["Restore is not available on this connection, because it is not protected. Open the secure Control Panel on boat Wi-Fi.",
      '<button type="button" class="primary" data-tab-link="settings" data-anchor="secure-app-access">Set up secure access</button>'];
  return `<div class="restore-flow" role="status" tabindex="-1">${flow.error ? `<p class="warn-text">${escapeHtml(flow.error)}</p>` : ""}${flow.warning ? `<p class="warn-text">${escapeHtml(flow.warning)}</p>` : ""}<p>${text}</p>
    <p class="restore-actions">${action}${button("restore-cancel", "Cancel")}</p></div>`;
}

// Redrawing the list drops keyboard focus; give it back to the flow unless the person has moved elsewhere.
function focusRestore(selectors = [".restore-flow .restore-actions button:not([data-backup-action=\"restore-cancel\"])", ".restore-flow"], options) {
  const history = $("#backup-history");
  const active = document.activeElement;
  if (active && active !== document.body && !history.contains?.(active)) return;
  // One query each: a selector list would return the flow itself, which comes before its button.
  for (const selector of selectors) {
    const target = history.querySelector?.(selector);
    if (!target) continue;
    target.focus?.(options);
    // focus() can leave the button under the phone dock, or an earlier smooth scroll can carry it there. A new
    // scroll to the middle replaces that one.
    if (!options?.preventScroll) target.scrollIntoView?.({ block: "center" });
    return;
  }
}

const OLDER_BACKUP_WARNING = "This copy was made before sign-in modes. Restoring it may leave the Control Panel open only on the boat computer, and a later update will switch to easy sign-in and open it on the boat network. To keep strict sign-in, after that update run sudo vesselstackctl access strict, then sudo vesselstackctl panel-access local.";
const RESTORE_MODE_WARNINGS = {
  easy: "Restoring this copy brings back easy sign-in, with the passwords and signed-in devices from then. The Control Panel may open on the boat network over plain HTTP. To go back afterwards, run sudo vesselstackctl access strict.",
  strict: "Restoring this copy brings back strict sign-in, with the passwords and signed-in devices from then.",
  unknown: "The sign-in mode of this copy could not be read. Restoring it may change how you sign in.",
};

async function openRestore(id) {
  const item = state.backups.data?.archives?.find((entry) => String(entry.id) === id);
  if (!item?.restorable) return;
  const flow = { id, step: "check", error: "", pending: null };
  state.backups.restore = flow;
  state.backups.verified.delete(id);
  renderBackups();
  if (!state.backups.data.secure) return;
  await performBackupAction("verify", id);
  if (state.backups.restore !== flow) return;
  flow.step = state.backups.verified.has(id) ? "backup" : "failed";
  renderBackups();
}

async function loadBackups() {
  if (!$("#backup-history")) return;
  const session = state.session;
  state.backups.loading = true;
  state.backups.error = "";
  renderBackups();
  renderBackupSettings();
  try {
    const data = await api("/api/backups");
    if (session === state.session) state.backups.data = data;
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    state.backups.error = error.message;
  } finally {
    if (session !== state.session) return;
    state.backups.loading = false;
    renderBackups();
    renderBackupSettings();
  }
}

// Easy mode asks for the boat code again before a backup leaves the boat or replaces it.
async function typedBackupConfirmation(word, action) {
  const needsCode = easy() && word !== "DELETE";
  const dialog = document.createElement("dialog");
  dialog.className = "confirm-dialog";
  dialog.setAttribute("aria-labelledby", "backup-confirm-title");
  dialog.innerHTML = `<form method="dialog"><h2 id="backup-confirm-title">${word[0] + word.slice(1).toLowerCase()} backup?</h2>
    <p>${escapeHtml(action)}</p><label>Type <strong>${word}</strong> to continue
    <input autocomplete="off" autocapitalize="characters" spellcheck="false"></label>
    ${needsCode ? `<label>Boat code<input data-boat-code type="password" autocomplete="current-password" spellcheck="false"></label>
    <p class="small muted">${UNENCRYPTED_NOTE}</p>` : ""}
    <div class="foot"><button value="cancel" type="button">Cancel</button>
    <button value="ok" class="${word === "DOWNLOAD" ? "primary" : "danger solid"}" type="submit" disabled>Continue</button></div></form>`;
  document.body.append(dialog);
  const input = dialog.querySelector("input");
  const submit = dialog.querySelector('[value="ok"]');
  const boatCode = needsCode ? dialog.querySelector("[data-boat-code]") : null;
  const ready = () => input.value === word && (!boatCode || Boolean(boatCode.value));
  input.addEventListener("input", () => { submit.disabled = !ready(); });
  boatCode?.addEventListener("input", () => { submit.disabled = !ready(); });
  dialog.querySelector('[value="cancel"]').onclick = () => dialog.close("cancel");
  dialog.showModal();
  input.focus();
  return new Promise((resolve) => dialog.addEventListener("close", () => {
    const ok = dialog.returnValue === "ok" && ready();
    const passphrase = boatCode?.value;
    dialog.remove();
    resolve(!ok ? null : boatCode ? { confirmation: word, passphrase } : word);
  }, { once: true }));
}
async function backupDownload(id) {
  const session = state.session;
  const confirmation = await typedBackupConfirmation("DOWNLOAD", "This download may contain boat settings, credentials and telemetry. Download it only to a device you trust.");
  if (!confirmation || session !== state.session) return;
  const headers = {
    ...(state.token ? { "X-VesselStack-Token": state.token } : {}),
    ...(state.device ? { "X-VesselStack-Device": state.device } : {}),
    "Content-Type": "application/json",
  };
  const response = await fetch("/api/backups/download", {
    method: "POST",
    headers,
    body: JSON.stringify({ id, ...(typeof confirmation === "string" ? { confirmation } : confirmation) }),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    if (response.status === 401) requireReauth("Your session ended.");
    throw new Error(error?.error || "The backup could not be downloaded.");
  }
  const blob = await response.blob();
  if (session !== state.session) return;
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = response.headers.get("Content-Disposition")?.match(/filename="?([^";]+)"?/i)?.[1] || `vesselstack-backup-${id}.zip`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
async function backupAction(action, id = "") {
  if (action === "restore-cancel") {
    const chosen = state.backups.restore?.id;
    state.backups.restore = null;
    renderBackups();
    if (chosen) focusRestore([`[data-backup-action="restore-open"][data-backup-id="${chosen}"]`]);
    return;
  }
  if (state.backups.working || state.busy || state.saving) return;
  const session = state.session;
  state.backups.working = true;
  const note = $("#backup-recovery-notice");
  const progress = { verify: "Checking your backup…", download: "Preparing a private copy…", restore: "Preparing recovery…", delete: "Checking the selected copy…" };
  if (note) note.textContent = progress[action] || "";
  try {
    if (action === "restore-open") await openRestore(String(id));
    else if (action === "restore-backup") {
      const flow = state.backups.restore;
      if (flow?.step !== "backup" || flow.id !== String(id)) return;
      await performBackupAction("before-restore", "", {
        onPending: (pending) => { Object.assign(flow, { step: "backing", error: "", pending }); renderBackups(); },
        // A refused backup says why in the flow; a toast would stay over "Back up now".
        onRejected: (message) => { Object.assign(flow, { step: "backup", error: message, pending: null }); renderBackups(); },
      });
    } else await performBackupAction(action, id);
  } finally {
    if (session === state.session) {
      state.backups.working = false;
      if (note) note.textContent = "";
    }
  }
}

async function performBackupAction(action, id, route = null) {
  const session = state.session;
  if (action === "refresh") return loadBackups();
  if (action === "discard") {
    state.backups.dirty = false;
    renderBackupSettings();
    $("#backup-settings-note").textContent = "";
    $("#backup-discard").hidden = true;
    return;
  }
  if (action === "now" || action === "before-restore") {
    if (state.backups.dirty && $("#backup-setting-folder").value.trim() !== state.backups.data?.status?.path) {
      const message = "Save the new folder before backing up, or restore the saved plan.";
      if (route?.onRejected) route.onRejected(message);
      else toast(message, true);
      return;
    }
    // The backup before a restore deletes nothing, so it carries no deletion warning.
    const decision = await confirmWithBackup({ ...CONFIRMS.backup, ...(action === "before-restore" ? { note: BACKUP_NOTE, warning: "" } : {}), manualBackup: true });
    if (!decision.proceed || session !== state.session || !signedIn()) return;
    // The backup made before a restore removes nothing: the chosen copy may be the oldest of its kind.
    return startOperation({ action: "backup", ...(action === "before-restore" ? { keep_older: true } : {}), ...(decision.backup ? { backup: decision.backup } : {}) }, route);
  }
  if (action === "save-settings") {
    if (isConfigDirty()) {
      toast("Save or discard your existing Settings edits before changing the backup plan.", true);
      return;
    }
    const keep = Number($("#backup-setting-keep").value);
    const time = $("#backup-setting-time").value;
    const folder = $("#backup-setting-folder")?.value.trim();
    if (!folder) return toast("Choose a backup folder first.", true);
    if (!Number.isInteger(keep) || keep < 1 || keep > 365 || !/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) {
      toast("Choose a valid time and keep between 1 and 365 copies.", true);
      return;
    }
    const settings = {
      VESSELSTACK_BACKUP_SCHEDULE: $("#backup-setting-schedule").value,
      VESSELSTACK_BACKUP_TIME: time,
      VESSELSTACK_BACKUP_KEEP: String(keep),
      VESSELSTACK_BACKUP_SCHEDULE_SYSTEM_DISK: $("#backup-setting-system-disk").checked ? "true" : "false",
    };
    if (folder) settings.VESSELSTACK_BACKUP = folder;
    try {
      const result = await api("/api/config", { method: "POST", body: JSON.stringify({ settings }) });
      if (session !== state.session || !signedIn()) return;
      acceptSavedConfiguration(result);
      state.backups.dirty = false;
      renderBackupSettings();
      $("#backup-settings-note").textContent = "Saved. Apply from Settings if you choose to wait.";
      toast("Backup plan saved. Apply it before relying on the new schedule.");
      const apply = await ask({ title: "Apply the backup plan?", intro: "Services may restart. This also applies any other saved settings.", items: ["Automatic backups use the boat computer’s local time", "A backup can stop dashboards and logging for several minutes", "The selected folder may contain credentials and telemetry"], ok: "Apply backup plan" });
      if (apply && session === state.session) {
        $("#backup-settings-note").textContent = "";
        await startOperation({ action: "apply" });
      }
      else if (session === state.session) await loadBackups();
    } catch (error) {
      toast(error.message, true);
    }
    return;
  }
  const item = state.backups.data?.archives?.find((entry) => entry.id === id);
  if (!item || !state.backups.data.secure) return;
  const flow = state.backups.restore;
  if (action === "restore" && (!item.restorable || !state.backups.verified.has(id) || flow?.id !== id || flow.step !== "confirm")) return;
  try {
    if (action === "download") return await backupDownload(id);
    const copyDescription = `${backupDate(item.created_at)} · ${backupBytes(item.size_bytes)} · ${item.location === "drive" ? "external drive" : "this computer"}`;
    const confirmation = action === "verify" ? undefined : await typedBackupConfirmation(action.toUpperCase(), action === "restore"
      ? `Restore the copy from ${copyDescription}? This replaces newer settings, passwords and readings. Services restart.${flow.warning ? ` ${flow.warning}` : ""}`
      : action === "delete" ? `Delete the copy from ${copyDescription}? This cannot be undone.` : "Verify this backup before relying on it.");
    if (session !== state.session || (action !== "verify" && !confirmation)) return;
    if (action === "verify") state.backups.verified.delete(id);
    const result = await api(`/api/backups/${action}`, { method: "POST", body: JSON.stringify({ id, ...(typeof confirmation === "string" ? { confirmation } : confirmation || {}) }) });
    if (session !== state.session) return;
    if (action === "verify") {
      if (state.backups.restore?.id === id) state.backups.restore.warning = result.predates_sign_in_mode === true ? OLDER_BACKUP_WARNING : RESTORE_MODE_WARNINGS[result.restore_sign_in_mode] || "";
      state.backups.verified.add(String(id));
      // The restore flow says the result itself; a toast would cover its next button.
      if (state.backups.restore?.id !== id) toast(result.message || "Backup verified.");
    } else if (action === "restore") {
      state.backups.restore = null;
      toast(result.message || "Restore started. The Control Panel will reconnect when it is ready.");
    } else {
      toast(result.message || "Backup deleted.");
    }
    await loadBackups();
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else if ((action === "verify" || action === "restore") && state.backups.restore?.id === id) { state.backups.restore.error = error.message; renderBackups(); }
    else { renderBackups(); toast(error.message, true); }
  }
}

// ---------------------------------------------------------------- Apps

const secureAccessData = () => state.secureAccess.data || {};
const secureAccessDirtyGuard = () => isConfigDirty()
  ? "Save or discard your unsaved Settings changes before preparing secure app access."
  : "";
const secureAccessMatrix = (modules) => {
  const matrix = Array.isArray(modules) ? modules : modules?.qr?.matrix;
  if (!Array.isArray(matrix) || !matrix.length || !matrix.every(row => Array.isArray(row))) return "";
  return `<table class="secure-qr" role="img" aria-label="QR code for secure app access">${matrix.map(row => `<tr>${row.map(cell => `<td class="${cell ? "on" : "off"}"></td>`).join("")}</tr>`).join("")}</table>`;
};
const secureAccessLink = (value) => {
  const raw = String(value || "");
  if (!/^https:\/\//i.test(raw)) return "";
  try { const url = new URL(raw); url.searchParams.set("tab", "settings"); url.hash = "secure-app-access"; return url.toString(); } catch (_error) { return ""; }
};
function renderSecureAccess() {
  const root = $("#secure-access-root");
  if (!root) return;
  const d = secureAccessData();
  const error = state.secureAccess.error;
  if (state.secureAccess.loading && !d.state) { root.innerHTML = "<p class=muted>Checking secure app access…</p>"; return; }
  if (error) { root.innerHTML = `<h2 id="secure-access-title">Secure app access</h2><p class="app-alert">${escapeHtml(error)}</p><button type="button" data-secure-access-retry>Try again</button>`; return; }
  const addresses = Array.isArray(d.addresses) ? d.addresses.filter(value => /^\d{1,3}(?:\.\d{1,3}){3}$/.test(String(value))) : [];
  if (d.state === "unavailable") {
    root.innerHTML = `<h2 id="secure-access-title">Secure app access</h2><p>Secure app access needs attention.</p>${(d.blockers || []).map(item => `<p class=small>${escapeHtml(item)}</p>`).join("")}<button type="button" data-secure-access-retry>Check again</button>`;
    return;
  }
  const ready = d.state === "ready" && d.secure === true;
  const managed = d.mode === "docker" || d.mode === "native";
  const needsPassword = !d.passphrase_set;
  const blocked = Boolean(d.blockers?.length || secureAccessDirtyGuard() || needsPassword);
  const retry = '<button type="button" data-secure-access-retry>Check again</button>';
  const cancel = '<button type="button" data-secure-access-cancel>Cancel preparation</button>';
  const link = escapeHtml(secureAccessLink(d.url));
  const notes = [...(d.blockers || []), ...(d.warnings || [])];
  if (isConfigDirty()) notes.push(secureAccessDirtyGuard());
  if (needsPassword) notes.push("Set a Control Panel passphrase on the boat computer first. Keep your passphrase off this HTTP connection.");
  const notice = notes.map(item => `<p class="small app-alert">${escapeHtml(item)}</p>`).join("");
  let action;
  if (d.state === "enabled") {
    action = `<p>Secure app access is on. Open private apps from the secure Control Panel on your boat’s Wi-Fi.</p>
      ${d.secure ? '<button type="button" class="primary" data-tab-link="apps">Open Apps</button>' :
      `<a href="${link}" target="_blank" rel="noopener noreferrer">Open secure Control Panel ↗</a>`}`;
  } else if (d.state === "off") {
    const choices = addresses.length > 1
      ? `<label for="secure-access-bind">Boat Wi-Fi address</label><select id="secure-access-bind">${addresses.map(address => `<option${address === (addresses.includes(location.hostname) ? location.hostname : d.bind) ? " selected" : ""}>${escapeHtml(address)}</option>`).join("")}</select>`
      : `<p class="small">Boat Wi-Fi address · <span class="mono">${escapeHtml(addresses[0] || "Not detected")}</span></p>`;
    action = `<p>Try a temporary HTTPS setup link for 30 minutes. Your current Control Panel stays available until you confirm the switch. Setup may need internet to download missing components.</p>
      <div class="secure-access-fields">${choices}</div>${notice}
      <button type="button" class="primary" data-secure-access-prepare ${blocked ? "disabled" : ""}>Prepare secure access</button>
      ${blocked ? retry : ""}`;
  } else if (ready) {
    action = `<div class="secure-maintenance"><strong>Choose a time when safely docked</strong>
      <p>This applies all saved settings and restarts services. Direct web links, including Home Assistant on port 8123, will stop working. Use Apps instead.</p>
      <p>${managed ? "Check instruments that are switched off, too. We can only detect connected devices." : "Your external Signal K server stays unchanged."}</p></div>
      ${notice}
      ${easy() ? `<p class="small app-alert">${STRICT_SWITCH_NOTE}</p>` : ""}
      ${blocked ? retry : `<label for="secure-access-passphrase">${easy() ? "Your boat code" : "Current Control Panel passphrase"}</label>
        <input id="secure-access-passphrase" type="password" autocomplete="current-password">
        ${managed ? '<label class="sw secure-ack"><input id="secure-access-signalk" type="checkbox"><span class="track"></span><span class="txt">I’ve checked my instruments. They will lose direct access to Signal K on port 3000.</span></label>' : ""}
        <button type="button" class="primary" data-secure-access-enable>Enable secure app access</button>`}
      ${cancel}`;
  } else if (d.state === "ready") {
    action = `<p>Try the secure connection before switching. The setup link lasts 30 minutes.</p>
      <div class="secure-link">${secureAccessMatrix(d.modules)}<div>
      <strong>1. Trust your boat’s certificate</strong>
      <p><a href="${escapeHtml(d.setup_url)}" target="_blank" rel="noopener noreferrer">Open setup instructions ↗</a> or scan the code on another device.</p>
      <p class="small">Before trusting the certificate, compare its fingerprint with the one on your boat computer. Stop if they differ.</p>
      <details><summary>How to check the fingerprint</summary>
      <p>Run this on the boat computer and compare the result with the downloaded certificate.</p>
      <code>sudo openssl x509 -in /etc/vesselstack-gateway/ca.crt -noout -sha256 -fingerprint</code>
      <p>Expected fingerprint</p><code>${escapeHtml(d.fingerprint || "")}</code></details>
      </div></div>
      <strong>2. Sign in securely</strong>
      <p><a href="${link}" target="_blank" rel="noopener noreferrer">Open HTTPS Settings ↗</a> and sign in there. Stop if your browser shows a certificate warning.</p>
      ${notice}${cancel} ${retry}`;
  } else {
    action = retry;
  }
  root.innerHTML = `<h2 id="secure-access-title">Secure app access</h2>${action}`;
}
async function loadSecureAccess() {
  if (!signedIn()) return;
  const request = ++state.secureAccess.request;
  state.secureAccess.loading = true; state.secureAccess.error = ""; renderSecureAccess();
  try {
    const data = await api("/api/secure-access");
    if (request !== state.secureAccess.request || !signedIn()) return;
    state.secureAccess.data = data || {};
  } catch (error) {
    if (request !== state.secureAccess.request || !signedIn()) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    state.secureAccess.error = error.message;
  } finally { if (request === state.secureAccess.request) { state.secureAccess.loading = false; renderSecureAccess(); } }
}
async function secureAccessOperation(action) {
  const d = secureAccessData();
  if (action !== "cancel" && secureAccessDirtyGuard()) { toast(secureAccessDirtyGuard(), true); return; }
  if (["prepare", "enable"].includes(action) && d.blockers?.length) { toast("Resolve the secure access checks before continuing.", true); return; }
  const bind = $("#secure-access-bind")?.value || d.bind || d.addresses?.[0] || "";
  const mode = d.mode;
  const body = { bind, mode, confirmed: true };
  if (action === "enable") {
    const passphraseInput = $("#secure-access-passphrase");
    const passphrase = passphraseInput?.value || "";
    if (!passphrase) { toast(easy() ? "Enter your boat code." : "Enter your current Control Panel passphrase.", true); return; }
    if ((mode === "docker" || mode === "native") && !$("#secure-access-signalk")?.checked) { toast("Acknowledge the managed Signal K interruption before enabling.", true); return; }
    body.passphrase = passphrase;
    if (passphraseInput) passphraseInput.value = "";
    if (mode === "docker" || mode === "native") body.accept_signalk = true;
  }
  await startOperation(body, { path: `/api/secure-access/${action}`, label: `secure access ${action}`, onAccepted: () => {
    if (action === "enable") {
      state.secureSwitchUrl = secureAccessLink(d.url);
      $("#secure-access-root").innerHTML = `<h2 id="secure-access-title">Switching to secure access</h2>
        <p>Services will restart. Give them a few minutes, then <a href="${escapeHtml(secureAccessLink(d.url))}">reopen the secure Control Panel</a>. If the switch failed, return to your previous address.</p>`;
    }
  } });
}

const APP_STATUS_WORDS = { running: "Running", stopped: "Stopped", disabled: "Disabled", starting: "Starting", unhealthy: "Needs attention", unknown: "Status unknown" };
const appStatus = (item) => item.status || (item.installed ? "unknown" : "disabled");
const appName = (item) => item.label || item.name || item.id;
const appActionLabel = (action) => ({ add: "Install", remove: "Disable", start: "Start", stop: "Stop", restart: "Restart", update: "Update" }[action] || action);
const appById = (id) => state.apps.items.find((item) => item.id === id);

function appNotice(text, kind = "info") {
  const node = $("#apps-notice");
  if (!node) return;
  node.className = `banner ${kind}`; node.textContent = text; node.hidden = !text;
  if (text) node.scrollIntoView?.({ block: "center" });
}

function appMatches(item) {
  const query = state.apps.query.trim().toLowerCase();
  if (!query) return true;
  return [item.id, item.label, item.name, item.description, item.category].some((value) => String(value || "").toLowerCase().includes(query));
}

function appActionText(item, action) {
  if (action === "add") return item.id === "uptime-kuma" && !item.retained ? "Install" : "Enable";
  if (action === "remove") return "Disable";
  return appActionLabel(action);
}

function appLaunchUrl(item) {
  const port = Number(item.launch_port);
  const host = String(location.hostname || "");
  if (!Number.isInteger(port) || port < 1 || port > 65535 || location.protocol !== "http:" || !host || /^(?:localhost|127(?:\.\d+){3}|\[?::1\]?)$/i.test(host) || /.ts\.net$/i.test(host)) return "";
  return `${location.protocol}//${host}:${port}/`;
}

function appGateway() { return state.apps.gateway || null; }
function secureAppLaunch(item) {
  const gateway = appGateway();
  return Boolean(item?.secure_launch && gateway?.enabled && gateway?.secure && gateway?.url);
}

function renderAppGateway() {
  const node = $("#apps-gateway");
  const gateway = appGateway();
  if (!node) return;
  if (!gateway || typeof gateway.enabled !== "boolean") {
    node.hidden = true;
  } else if (!gateway.enabled) {
    node.innerHTML = "<div class=msg><strong>Secure app access is off.</strong><p>Prepare it from Settings when you are ready to open apps from another phone or computer on the private Wi-Fi.</p><button type=\"button\" class=\"primary\" data-secure-access-open>Set up secure app access</button></div>";
    node.hidden = false;
  } else if (gateway.unavailable) {
    node.textContent = "Secure app access needs attention. Check the last installation in Updates before opening apps.";
    node.hidden = false;
  } else if (!gateway.secure) {
    node.innerHTML = `<div class="msg"><strong>Open apps on your boat’s Wi-Fi</strong>
      <p><a class="button primary" href="${escapeHtml(gateway.url)}" target="_blank" rel="noopener noreferrer">Open secure panel ↗</a></p>
      <p>First time here? <a href="${escapeHtml(gateway.setup_url)}" target="_blank" rel="noopener noreferrer">Set up secure access</a>.
      Check the certificate against the code on your installation screen before trusting it.</p>
      <details><summary>Show certificate fingerprint</summary><code>${escapeHtml(gateway.fingerprint?.match(/.{1,4}/g)?.join(" ") || "Unavailable")}</code></details>
      </div>`;
    node.hidden = false;
  } else node.hidden = true;
}

function formatAppUptime(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value < 0) return "Uptime unavailable";
  const days = Math.floor(value / 86400); const hours = Math.floor(value / 3600) % 24; const minutes = Math.floor(value / 60) % 60;
  if (days) return `${days}d ${hours}h uptime`;
  if (hours) return `${hours}h ${minutes}m uptime`;
  return minutes ? `${minutes}m uptime` : "Under a minute";
}

function appSetupSteps(item) {
  if (item.id !== "uptime-kuma") return "";
  return `<section class="app-setup-steps" aria-labelledby="app-setup-title">
    <h3 id="app-setup-title">First-time setup</h3>
    <ol><li>Choose <strong>SQLite</strong> when Uptime Kuma asks where to store its checks. It keeps the data on this boat computer.</li>
    <li>Create a unique administrator password. This is separate from your VesselStack Control Panel sign-in.</li>
    <li>Add one monitor and confirm it reports <strong>Up</strong>. Uptime Kuma is a service monitor, not a marine alarm.</li></ol>
  </section>`;
}

// Task icons are decorative. The app name and status always appear in text.
const APP_PATHS = {
  "boat-chat": "M5 18H3V4h18v14h-9l-5 3v-3H5M7 9h10M7 13h6",
  grafana: "M3 4v16h18M6 15l5-6 4 3 6-8",
  homeassistant: "M3 11l9-8 9 8M5 10v10h14V10M10 20v-6h4v6",
  signalk: "M12 14V3L5 14h7Zm3-9 4 9h-4M3 17h18l-3 4H6z",
  homepage: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  nodered: "M2 9h6v6H2zM16 3h6v6h-6zM16 15h6v6h-6zM8 12h4V6h4M12 12v6h4",
  "uptime-kuma": "M2 12h5l3-8 4 16 3-8h5",
  "ais-catcher": "M12 12l7-7M14 3a9 9 0 1 0 7 7M12 7a5 5 0 1 0 5 5",
  influxdb: "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
  prometheus: "M3 18a10 10 0 1 1 18 0H3ZM12 14l5-6M6 12h1M12 6v1",
  mosquitto: "M8 6h8M13 3l3 3-3 3M16 18H8l3-3M8 18l3 3M4 9v6M20 9v6",
  dockge: "M3 4h18v16H3zM7 9l3 3-3 3M13 15h4",
};
function appIcon(id) {
  const path = APP_PATHS[id] || APP_PATHS[id === "signalk-native" ? "signalk" : "homepage"];
  return `<svg class="app-icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"
    stroke-width="1.65" stroke-linejoin="round" stroke-linecap="round"><path d="${path}"/></svg>`;
}

function appStatusMarkup(item) {
  const status = appStatus(item);
  if (status === "disabled" && !item.retained) return "";
  const word = status === "external" ? "External" : APP_STATUS_WORDS[status] || "Unknown";
  return `<span class="status ${escapeHtml(status)}">${word}</span>`;
}

function appButton(item, action) {
  const style = action === "remove" ? "danger" : ["add", "start"].includes(action) ? "primary" : "";
  const label = action === "update" ? "Update version…" : appActionText(item, action);
  return `<button type="button" class="${style}" data-app-action="${action}" data-app-id="${escapeHtml(item.id)}"
    aria-label="${label} ${escapeHtml(item.label)}" ${state.busy ? "disabled" : ""}>${label}</button>`;
}

function dockgeInstallButton(item) {
  if (item.id !== "dockge" || !item.dockge_install) return "";
  const label = item.retained || item.status === "stopped" ? "Enable" : "Install";
  return `<button type="button" class="primary" data-dockge-install aria-label="${label} Dockge">${label}</button>`;
}

function dockgeSetupButton(item) {
  if (item.id !== "dockge" || !dockgeSetupReady || !dockgeSetupKey || dockgeSetupSession !== state.session) return "";
  return `<button type="button" class="primary" data-dockge-setup aria-label="Set up Dockge">Set up Dockge</button>`;
}

function renderDockgeSetupNext() {
  const node = $("#dockge-setup-next");
  if (!node) return;
  const visible = dockgeSetupReady && dockgeSetupKey && dockgeSetupSession === state.session;
  node.hidden = !visible;
  if (visible) node.innerHTML = `<div class="msg"><strong>Dockge is ready for its first sign-in.</strong><br><span>Choose a new administrator password in Dockge, separate from your VesselStack panel password. If you leave setup, return to Installed → Dockge → Open.</span><br><button type="button" class="primary" data-dockge-setup>Set up Dockge</button></div>`;
}

function appOpen(item) {
  if (item.id === "dockge" && dockgeSetupReady) return "";
  if (secureAppLaunch(item)) return `<button type="button" class="app-open" data-app-open="${escapeHtml(item.id)}" aria-label="Open ${escapeHtml(item.label)} in a new tab">Open <span aria-hidden="true">↗</span></button>`;
  const launch = item.status === "running" && appLaunchUrl(item);
  if (launch && easy() && item.id === "boat-chat") return `<button type="button" class="app-open" data-chat-launch aria-label="Open ${escapeHtml(item.label)} in a new tab">Open <span aria-hidden="true">↗</span></button>`;
  return launch ? `<a class="app-open" href="${launch}" aria-label="Open ${escapeHtml(item.label)} in a new tab"
    target="_blank" rel="noopener noreferrer">Open <span aria-hidden="true">↗</span></a>` : "";
}

function appCard(item) {
  const primary = (item.actions || []).find(action => ["add", "start"].includes(action));
  const id = escapeHtml(item.id);
  const name = escapeHtml(appName(item));
  const category = state.apps.view === "store" ? `<p class="app-category">${escapeHtml(item.category)}</p>` : "";
  return `<article class="app-card">
    <div class="app-card-top">${appIcon(item.id)}<div>${category}<h3>${name}</h3><p class="app-description">${escapeHtml(item.description)}</p></div></div>
    <div class="app-card-foot">
      ${appStatusMarkup(item)}
      <button type="button" class="quiet" data-app-detail="${id}" aria-label="${name} details">Details</button>
      ${dockgeSetupButton(item)}${dockgeInstallButton(item)}${primary ? appButton(item, primary) : appOpen(item)}
    </div>
  </article>`;
}

function renderApps() {
  const grid = $("#apps-grid");
  const { items, view, selected, loading } = state.apps;
  const store = view === "store";
  const installed = items.filter(item => item.installed);
  const available = items.filter(item => !item.installed && !["dockge", "node-exporter"].includes(item.id));
  const running = installed.filter(item => item.status === "running").length;
  const attention = installed.filter(item => ["stopped", "unknown", "unhealthy"].includes(item.status) || item.still_running);
  grid.hidden = Boolean(selected);
  $("#apps-toolbar").hidden = Boolean(selected);
  $("#apps-view-note").textContent = !items.length && loading ? "Checking apps…" : store
    ? "Review what each app needs before adding it."
    : [`${running} running`, attention.length ? `${attention.length} to check` : "", installed.some(item => item.status === "external") ? "Signal K managed separately" : ""].filter(Boolean).join(" · ");
  $$("[data-app-view]").forEach(button => {
    const active = button.dataset.appView === view;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  const group = (title, rows) => {
    const matches = rows.filter(appMatches);
    return matches.length ? (title ? `<h2 class="apps-group-heading">${title}</h2>` : "") + matches.map(appCard).join("") : "";
  };
  const cards = store
    ? group("Available", available) + group("Advanced", items.filter(item => ["dockge", "node-exporter"].includes(item.id) && !item.installed))
      + group("Already installed", installed)
    : group("", [...attention, ...installed.filter(item => !attention.includes(item))]);
  grid.innerHTML = cards || (loading ? "" : `<p>No matching apps. Try another name or search for a task.</p>`);
  renderDockgeSetupNext();
  renderAppDetail();
  renderOtherServices();
}

function renderAppDetail() {
  const root = $("#app-detail");
  const item = appById(state.apps.selected);
  root.hidden = !item;
  if (!item) { root.innerHTML = ""; return; }
  const detail = state.apps.details;
  const actions = item.actions || [];
  const version = item.version ? ` · ${escapeHtml(item.version)}` : "";
  const metrics = [
    ["Uptime", detail?.uptime_seconds == null ? null : formatAppUptime(detail.uptime_seconds).replace(" uptime", "")],
    ["CPU", detail?.cpu_percent == null ? null : `${detail.cpu_percent}%`],
    ["Memory", detail?.memory_mb == null ? null : `${detail.memory_mb} MB`],
    ["Restarts", detail?.restarts],
  ].filter(([,value]) => value != null);
  const events = detail?.events || [];
  const facts = [["Access",item.access], ["Getting started", item.setup]];
  if (item.id === "homeassistant" && item.installed) {
    facts.push(["Boat dashboard", "If you set up the optional Signal K dashboard, open Home Assistant and choose your boat’s name in the sidebar."]);
  }
  facts.push(["Backups",item.backup]);
  const section = item.id === "boat-chat" ? "AI provider" : item.section;
  const settings = section ? `<button type="button" data-app-settings="${escapeHtml(section)}">Settings</button>` : "";
  const problem = (item.detail === "failed" ? "This app stopped unexpectedly. Check recent events before starting it again." : item.detail) || (detail?.health === "Unhealthy" ? "The app failed its health check. Review recent events before restarting." : "");
  root.innerHTML = `<button type="button" class="quiet app-back" data-app-close>‹ Back to ${state.apps.view === "store" ? "App Store" : "installed apps"}</button>
    <div class="app-card-top">${appIcon(item.id)}<div><p>${escapeHtml(item.category)}${version}</p>
    <h2 id="app-detail-title" tabindex="-1">${escapeHtml(appName(item))}</h2></div>${appStatusMarkup(item)}</div>
    <p>${escapeHtml(item.description)}</p>
    ${problem ? `<p class="app-alert">${escapeHtml(problem)}</p>` : ""}
    <div class="app-actions">${dockgeSetupButton(item)}${dockgeInstallButton(item)}${appOpen(item)}${actions.filter(a => ["add", "start"].includes(a)).map(a => appButton(item, a)).join("")}${settings}</div>
    ${item.id === "dockge" && !item.dockge_install && !item.installed ? `<p class="app-alert">${appGateway()?.secure && item.dockge_passphrase_set === false ? "Set a panel passphrase in Settings → Sign-in first. " : ""}Dockge installation is available when secure app access is ready. Follow the secure app access guidance above, then return here.</p>` : ""}
    ${appSetupSteps(item)}
    ${metrics.length ? `<dl class="app-metrics">${metrics.map(([k,v]) => `<div><dt>${k}</dt><dd>${escapeHtml(String(v))}</dd></div>`).join("")}</dl>` : ""}
    <dl class="app-facts">${facts.filter(([,v]) => v).map(([k,v]) => `<div><dt>${k}</dt><dd>${escapeHtml(v)}</dd></div>`).join("")}</dl>
    ${events.length ? `<details class="app-events" open><summary>Recent events</summary>
      <label for="app-event-search">Search events</label><input id="app-event-search" type="search">
      <ul>${events.map(e => `<li>${escapeHtml(e)}</li>`).join("")}</ul><p id="app-no-events" hidden>No matching events.</p></details>` : ""}
    ${actions.includes("restart") || actions.includes("remove") ? `<details class="app-events app-manage"><summary>Manage app</summary>
      <p>Stopping pauses the app.${actions.includes("remove") ? " Disabling keeps it off and preserves its data." : ""}</p>
      <div class="app-actions">${actions.filter(a => ["stop","restart","remove","update"].includes(a)).map(a => appButton(item,a)).join("")}</div></details>` : ""}`;
}
async function loadApps() {
  if (!signedIn()) return;
  const request = ++state.apps.request;
  const grid = $("#apps-grid");
  state.apps.loading = true;
  grid.setAttribute("aria-busy", "true");
  try {
    const payload = await api("/api/apps");
    if (request !== state.apps.request || !signedIn()) return;
    state.apps.items = payload.apps;
    state.apps.gateway = payload.gateway || null;
    state.apps.loaded = true;
    appNotice("");
    renderAppGateway();
    renderApps();
  } catch (error) {
    if (request !== state.apps.request || !signedIn()) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    state.apps.items = [];
    state.apps.selected = null;
    state.apps.details = null;
    renderApps();
    appNotice("Could not check your apps. Open Apps again when the boat computer is connected.", "fail");
    grid.innerHTML = "";
  } finally {
    if (request === state.apps.request) {
      state.apps.loading = false;
      grid.setAttribute("aria-busy", "false");
    }
  }
}

async function openSecureApp(id, topic = "", popup = null) {
  const item = appById(id);
  const gateway = appGateway();
  if (!item || !secureAppLaunch(item) || state.busy) return;
  let passphrase = "";
  if (id === "dockge") {
    passphrase = await ask({ title: `Open ${appName(item)} securely`, intro: "Enter your panel passphrase for this one-time launch. It is sent only to the boat computer and is not saved.", ok: "Open securely", passphrase: true });
    if (!passphrase) return;
  }
  popup ||= window.open("", "_blank");
  if (!popup) { toast("Your browser blocked the new tab. Allow pop-ups for this Control Panel, then try again.", true); return; }
  try {
    popup.opener = null;
    popup.document.title = "Opening " + appName(item);
    popup.document.body.textContent = "Opening " + appName(item) + " securely…";
    const result = await api("/api/apps/open", { method: "POST", body: JSON.stringify({ app: id, passphrase }) });
    if (!result.ticket || !result.url) throw new Error("The secure app gateway did not return a complete launch reply. Try again.");
    submitGatewayLaunch(popup, result, gateway, id, topic);
  } catch (error) {
    popup.close?.();
    if (error.status === 401) requireReauth("Your session ended.");
    else appNotice(error.message || "Could not open this app securely. Try again.", "fail");
  }
}

function submitGatewayLaunch(popup, result, gateway, id, topic = "") {
  if (!result?.ticket || !result?.url) throw new Error("The secure app gateway did not return a complete launch reply. Try again.");
  const target = new URL(result.url);
  const expected = new URL("/__vs/open", gateway.url);
  expected.hostname = expected.hostname.replace(/\.local$/, `-${id}.local`);
  if (expected.protocol !== "https:" || expected.port !== "9443" || !expected.hostname.endsWith(".local") || target.href !== expected.href) throw new Error("The secure app gateway returned an unexpected launch address. Try again.");
  const code = chatTopicCode(topic);
  if (id === "boat-chat" && code) target.hash = `topic=${encodeURIComponent(code)}`;
  const form = popup.document.createElement("form"); form.method = "POST"; form.action = target.toString(); form.target = "_self"; form.hidden = true;
  const ticket = popup.document.createElement("input"); ticket.type = "hidden"; ticket.name = "ticket"; ticket.value = String(result.ticket); form.appendChild(ticket);
  popup.document.body.appendChild(form); form.submit();
}

function askDockgeInstall() {
  const dialog = $("#dockge-install-dialog");
  if (!dialog || dialog.open) return Promise.resolve(null);
  const opener = document.activeElement;
  const passphrase = $("#dockge-install-passphrase");
  const consent = $("#dockge-host-access");
  const error = $("#dockge-install-error");
  const submit = $("#dockge-install-submit");
  consent.checked = false; passphrase.value = ""; error.hidden = true; error.textContent = ""; submit.disabled = false;
  return new Promise((resolve) => {
    let answer = null;
    dialog.onclose = () => {
      dialog.onclose = null;
      passphrase.value = "";
      const target = opener && opener.isConnected !== false ? opener : null;
      target?.focus?.();
      resolve(answer);
    };
    $("#dockge-install-cancel").onclick = () => dialog.close("cancel");
    $("#dockge-install-form").onsubmit = (event) => {
      event.preventDefault();
      if (!consent.checked) { error.textContent = "Confirm Dockge's whole-computer access before installing."; error.hidden = false; consent.focus(); return; }
      if (!passphrase.value) { error.textContent = "Enter your VesselStack panel passphrase."; error.hidden = false; passphrase.focus(); return; }
      answer = { passphrase: passphrase.value, accept_host_access: true };
      dialog.close("ok");
    };
    dialog.returnValue = "";
    dialog.showModal();
    consent.focus();
  });
}

async function installDockge() {
  const item = appById("dockge");
  if (!item || !item.dockge_install || state.busy) return;
  const session = state.session;
  const answer = await askDockgeInstall();
  if (!answer || session !== state.session || !signedIn()) return;
  // Clear the passphrase before doing any network work. It is never included
  // in an operation object, shared state, logs, or browser storage.
  const body = { passphrase: answer.passphrase, accept_host_access: true };
  answer.passphrase = "";
  await startOperation(body, {
    path: "/api/apps/dockge/install", label: "install dockge",
    onAccepted: (reply) => {
      if (session !== state.session || !signedIn()) return;
      dockgeSetupReady = false;
      dockgeSetupOperationId = Number(reply?.operation?.id ?? reply?.id) || null;
      if (typeof reply?.setup_key === "string" && reply.setup_key) {
        dockgeSetupKey = reply.setup_key;
        dockgeSetupSession = session;
      }
    },
  });
}

async function setupDockge() {
  if (!dockgeSetupKey || dockgeSetupSession !== state.session || state.busy) return;
  const gateway = appGateway();
  const popup = window.open("", "_blank");
  if (!popup) { appNotice("Your browser blocked the new tab. Allow pop-ups for this Control Panel, then try again.", "fail"); return; }
  try {
    popup.opener = null; popup.document.title = "Opening Dockge"; popup.document.body.textContent = "Opening Dockge securely…";
    const key = dockgeSetupKey;
    const result = await api("/api/apps/dockge/setup", { method: "POST", body: JSON.stringify({ setup_key: key }) });
    submitGatewayLaunch(popup, result, gateway, "dockge");
    dockgeSetupKey = ""; dockgeSetupReady = false; dockgeSetupOperationId = null;
    renderDockgeSetupNext();
    renderApps();
  } catch (error) {
    popup.close?.();
    if (error.status >= 400 && error.status < 500) { dockgeSetupKey = ""; dockgeSetupReady = false; dockgeSetupOperationId = null; renderApps(); }
    if (error.status === 401) requireReauth("Your session ended.");
    else appNotice(error.message || "Could not open Dockge securely. Try again.", "fail");
  }
}

async function loadAppDetails(id) {
  const request = ++state.apps.detailsRequest;
  const current = () => request === state.apps.detailsRequest && state.apps.selected === id && signedIn();
  try {
    const details = await api(`/api/apps/${encodeURIComponent(id)}/details`);
    if (!current()) return;
    state.apps.details = details;
    // Keep a disclosure or keyboard focus the owner reached while Docker was responding.
    const root = $("#app-detail");
    const open = root.querySelector(".app-manage")?.open;
    const focused = document.activeElement;
    const index = [...root.querySelectorAll("button, summary, a, h2")].indexOf(focused);
    renderAppDetail();
    const menu = root.querySelector(".app-manage");
    if (open && menu) menu.open = true;
    if (index >= 0) {
      const target = root.querySelectorAll("button, summary, a, h2")[index];
      if (target?.tagName === focused.tagName && target.textContent === focused.textContent) {
        target.focus({ preventScroll: true });
      }
    }
  } catch (error) {
    if (!current()) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    state.apps.details = null;
    appNotice("Usage and recent events are unavailable. Reopen Details to try again.");
  }
}

async function runAppAction(id, action) {
  const item = appById(id);
  if (!item || state.busy || !item.actions.includes(action)) return;
  const session = state.session;
  if (isConfigDirty() || state.saving || (state.configApply && state.configApply.status !== "applied")) {
    appNotice("Apply or discard your changes in Settings before changing apps.", "fail");
    return;
  }
  const usePlan = ["add", "remove"].includes(action) || (id === "uptime-kuma" && ["start", "stop", "restart"].includes(action));
  if (usePlan) {
    try {
      if (action === "add" && !(await portPreflight({ app: id }))) return;
      const plan = await api("/api/apps/plan", { method: "POST", body: JSON.stringify({ id, action }) });
      if (session !== state.session || !signedIn() || $("#apps").hidden || state.busy) return;
      if ((plan.blockers || []).length) { appNotice(`Can't ${appActionText(item, action).toLowerCase()} ${appName(item)}: ${(plan.blockers || []).join(" ")}`, "fail"); return; }
      const ok = await ask({ title: `${appActionText(item, action)} ${appName(item)}?`, intro: "Review the affected services before continuing.", items: plan.items || [], ok: appActionText(item, action), danger: action === "remove" });
      if (!ok || session !== state.session || !signedIn()) return;
      await startOperation({ id, action, plan_id: plan.plan_id, confirmed: true }, { path: "/api/apps/apply", label: `${action} ${id}` });
      return;
    } catch (error) {
      if (session !== state.session) return;
      if (error.status === 401) { requireReauth("Your session ended."); return; }
      appNotice(error.message, "fail");
      return;
    }
  }
  if (["start", "stop", "restart", "update"].includes(action)) { await runComponent(id, action); }
}

// Check sockets before an operation can stop or recreate services. A suggested
// port is always an explicit, saved change. The owner must retry the action so
// the final preflight runs against the new configuration.
function portHelp(item) {
  if (item.recovery?.guidance) return item.recovery.guidance;
  if (item.kind === "duplicate") {
    const guidance = {
      "ais-catcher": "If you already use another AIS receiver, turn off Enable AIS-catcher in Settings → AIS receiver.",
      signalk: "If you already run Signal K, choose the existing server in Settings.",
    };
    return guidance[item.service] || "Check which copy you want to keep before turning this app on.";
  }
  if (item.kind === "unknown") return "VesselStack couldn’t identify the listener. Check which app uses this port before continuing.";
  return "No safe alternative is available. Check the port settings for both apps before continuing.";
}

async function portPreflight(target = {}) {
  const session = state.session;
  const active = () => session === state.session && signedIn() && !state.busy;
  let saved = false;
  try {
    let result = await api("/api/ports/check", { method: "POST", body: JSON.stringify(target) });
    while (active()) {
      const conflicts = result?.conflicts;
      if (!Array.isArray(conflicts) || conflicts.some(item => !item?.label || !Number.isInteger(item.port))) {
        throw new Error("Check the saved settings and try again.");
      }
      if (!conflicts.length) {
        if (saved) toast("Port setting saved. Retry the action to continue.");
        return !saved;
      }
      const blocked = conflicts.find(item => !["busy", "configured"].includes(item.kind)
        || !item.key || !Number.isInteger(item.suggested) || item.suggested < 1 || item.suggested > 65535);
      if (blocked) {
        const duplicate = blocked.kind === "duplicate";
        const recovery = blocked.recovery || {};
        const action = recovery.action === "settings"
          ? { configureSection: recovery.section, configureField: recovery.field, configureLabel: "Review settings" }
          : recovery.action === "apps"
            ? { actionTab: "apps", configureLabel: "Review Apps" }
            : {};
        await ask({
          title: duplicate ? "This app may already be installed" : "A port is unavailable",
          intro: duplicate ? `VesselStack found another possible copy of ${blocked.label}. Changing ports could start a second copy.`
            : `${blocked.label} needs port ${blocked.port}.`,
          items: [portHelp(blocked)], note: "No services were stopped.", ok: "Close", informational: true,
          ...action,
        });
        return false;
      }
      if (isConfigDirty() || state.saving) {
        toast("Save or discard your Settings edits before changing ports.", true);
        return false;
      }
      const { label, key, port, suggested } = conflicts[0];
      const ok = await ask({
        title: "A port is already in use",
        intro: `${label} needs port ${port}. Port ${suggested} is available instead.`,
        note: "This saves the new port. Retry the action to use it, then update any saved links or devices that use the old port.",
        ok: `Use port ${suggested}`,
      });
      if (!ok || !active() || isConfigDirty() || state.saving) return false;
      result = await api("/api/ports/resolve", { method: "POST", body: JSON.stringify({ app: target.app || "", key, port, suggested }) });
      if (!active()) return false;
      if (isConfigDirty() || !result?.configuration?.fields || Number(result.configuration.values?.[key]) !== suggested) {
        throw new Error("Check Settings to confirm the saved port.");
      }
      acceptSavedConfiguration(result);
      saved = true;
    }
  } catch (error) {
    if (!active()) return false;
    if (error.status === 401) requireReauth("Your session ended.");
    else toast(`Could not complete the port check. ${error.message}`, true);
  }
  return false;
}

const equipmentFeedStates = {
  ready: "Reporting", quiet: "Waiting for a reading", unconfigured: "Set up a feed",
  needs_authorization: "Sign-in required", unavailable: "Could not connect",
  use_ip_address: "Use an IP address (host names are not used for token-bearing requests)",
};

function equipmentNotice(message, kind = "info") {
  const node = $("#equipment-notice");
  node.textContent = message;
  node.className = `banner ${kind}`;
  node.hidden = !message;
}

function equipmentTime(stamp) {
  const date = new Date(stamp);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleString([], {
    year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
  });
}

function readingValue(sample) {
  return Number.isFinite(sample.value) ? sample.value.toFixed(sample.unit === "V" ? 2 : 1) : sample.value;
}

// The server still marks a candidate fresh for 15 minutes; the shared rule here is 10.
const currentReading = (item) => Boolean(item?.fresh) && !(Date.now() - Date.parse(item.observed_at) >= FRESH_MS);

function renderEquipmentList() {
  const rows = [...state.equipment.rows].sort((a, b) => {
    const aPinned = a.pinned && !a.replaced_at ? 0 : 1;
    const bPinned = b.pinned && !b.replaced_at ? 0 : 1;
    return aPinned - bPinned;
  });
  const pinnedSection = $("#equipment-list")?.closest?.(".equipment-pinned");
  if (pinnedSection) pinnedSection.hidden = rows.length === 0;
  $("#equipment-list").innerHTML = rows.length ? rows.map((item) => `
    <article class="comp" id="equipment-${escapeHtml(item.id)}">
      <div class="top"><h3>${escapeHtml(item.name)}</h3>
        <span class="status ${item.replaced_at || !item.pinned ? "stopped" : "running"}">${item.replaced_at ? "Retired" : item.pinned ? "Pinned to Home" : "Not on Home"}</span>
      </div>
      <p><strong>${escapeHtml(readingValue(item))} ${escapeHtml(item.unit)}</strong><br>
        <span class="small muted">Last observed ${escapeHtml(equipmentTime(item.observed_at))}<br>
          ${escapeHtml(item.source.type)} · ${escapeHtml(item.source.label)}</span></p>
      ${item.replaced_at
        ? `<p class="small">Replaced ${escapeHtml(equipmentTime(item.replaced_at))}</p>`
        : `${item.pinned ? `<button type="button" data-equipment-unpin="${escapeHtml(item.id)}">Remove from Home</button> ` : ""}<button type="button" data-equipment-replace="${escapeHtml(item.id)}">Replace equipment</button>`}
    </article>`).join("") : `<p class="muted">No equipment pinned yet.</p>`;
}

function syncEquipmentDisclosure(hasDraft = false, force = false) {
  const disclosure = $("#equipment-add-disclosure");
  if (!disclosure) return;
  if (!force && state.equipment?.loaded) return;
  const hasPinned = (state.equipment?.rows || []).some((item) => item.pinned && !item.replaced_at);
  disclosure.open = !hasPinned || hasDraft || Boolean(state.equipment?.replaces);
}

async function loadEquipment() {
  try {
    const result = await api("/api/equipment");
    state.equipment ||= { candidates: [], rows: [] };
    state.equipment.rows = result.equipment || [];
    if (result.draft && !state.equipment.loaded) {
      $("#equipment-kind").value = result.draft.kind;
      $("#equipment-name").value = result.draft.name || "";
      state.equipment.replaces = result.draft.replaces || "";
      equipmentNotice("Your saved setup is ready to continue.");
    }
    const firstLoad = !state.equipment.loaded;
    state.equipment.loaded = true;
    renderEquipmentList();
    syncEquipmentDisclosure(Boolean(result.draft), firstLoad);
    const record = new URLSearchParams(location.search).get("equipment");
    if (firstLoad && record && /^[a-f0-9]{32}$/.test(record)) {
      document.getElementById(`equipment-${record}`)?.scrollIntoView({ block: "nearest" });
    }
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else equipmentNotice(error.message, "fail");
  }
}

function clearEquipmentSelection() {
  if (state.equipment) state.equipment.selected = null;
  $("#equipment-pin").disabled = true;
}

async function discoverEquipment() {
  const kind = $("#equipment-kind").value;
  const host = $("#equipment-candidates");
  const button = $("#equipment-discover");
  clearEquipmentSelection();
  button.disabled = true;
  host.textContent = "Looking for readings from local feeds…";
  try {
    const result = await api(`/api/equipment/discover?kind=${encodeURIComponent(kind)}`);
    if ($("#equipment-kind").value !== kind) return;
    state.equipment ||= { rows: [] };
    state.equipment.candidates = result.candidates || [];
    const feeds = (result.feeds || []).map((feed) =>
      `<li>${escapeHtml(feed.source)} · ${escapeHtml(equipmentFeedStates[feed.state] || "Unavailable")}</li>`).join("");
    $("#equipment-feeds").innerHTML = feeds;
    host.innerHTML = state.equipment.candidates.map((candidate) => `
      <article class="comp">
        <div class="top"><h3>${escapeHtml(candidate.source)} · ${escapeHtml(candidate.label)}</h3>
          <span class="status ${currentReading(candidate) ? "running" : "stopped"}">${currentReading(candidate) ? "Fresh" : "Last known"}</span></div>
        <p><strong>${escapeHtml(readingValue(candidate))} ${escapeHtml(candidate.unit)}</strong><br>
          <span class="small muted">${escapeHtml(candidate.source_path)}<br>
            Observed ${escapeHtml(equipmentTime(candidate.observed_at))}</span></p>
        <button type="button" aria-pressed="false" data-equipment-pin="${escapeHtml(candidate.id)}" ${currentReading(candidate) ? "" : "disabled"}>Use this reading</button>
      </article>`).join("");
    if (result.state !== "ready" || !(result.candidates || []).some(currentReading)) {
      equipmentNotice("No fresh reading yet. Try again when the device is awake, or save your setup for later.");
    } else {
      equipmentNotice("Choose the reading that belongs to this equipment.");
    }
  } catch (error) {
    host.textContent = "";
    equipmentNotice(error.message, "fail");
  } finally {
    button.disabled = false;
  }
}

function selectEquipmentReading(button) {
  const candidate = state.equipment?.candidates.find((item) => item.id === button.dataset.equipmentPin);
  if (!currentReading(candidate)) return;
  state.equipment.selected = candidate;
  $$("#equipment-candidates button").forEach((other) => {
    other.setAttribute("aria-pressed", String(other === button));
  });
  $("#equipment-pin").disabled = false;
  $("#equipment-name").focus();
}

async function pinEquipment() {
  const candidate = state.equipment?.selected;
  const name = $("#equipment-name").value.trim();
  if (!candidate || !name) {
    equipmentNotice("Choose a fresh reading and give the equipment a name.", "fail");
    if (!name) $("#equipment-name").focus();
    return;
  }
  const selection = { kind: $("#equipment-kind").value, name, candidate_id: candidate.id,
    replaces: state.equipment.replaces || undefined };
  const key = JSON.stringify(selection);
  if (state.equipment.save?.key !== key) {
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
    const id = Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
    state.equipment.save = { key, id };
  }
  const button = $("#equipment-pin");
  button.disabled = true;
  try {
    const result = await api("/api/equipment/pin", { method: "POST",
      body: JSON.stringify({ ...selection, request_id: state.equipment.save.id }) });
    equipmentNotice(result.dashboard_pending
      ? "Saved. Choose Pin to Home again to refresh it."
      : "Reading pinned to Home.", "ok");
    if (!result.dashboard_pending) {
      state.equipment.save = null;
      state.equipment.replaces = "";
      clearEquipmentSelection();
      $("#equipment-name").value = "";
      $("#equipment-candidates").textContent = "";
    }
    await loadEquipment();
  } catch (error) {
    equipmentNotice(error.message, "fail");
  } finally {
    button.disabled = !state.equipment.selected;
  }
}

async function saveEquipmentDraft() {
  const selection = { kind: $("#equipment-kind").value, name: $("#equipment-name").value.trim(),
    replaces: state.equipment?.replaces || undefined };
  try {
    await api("/api/equipment/draft", { method: "POST", body: JSON.stringify(selection) });
    equipmentNotice("Saved. Return to Equipment when the feed is available.", "ok");
  } catch (error) {
    equipmentNotice(error.message, "fail");
  }
}
$("#equipment-discover").addEventListener("click", discoverEquipment);
$("#equipment-kind").addEventListener("change", () => {
  clearEquipmentSelection();
  if (state.equipment) state.equipment.replaces = "";
  $("#equipment-candidates").textContent = "";
  $("#equipment-feeds").textContent = "";
  equipmentNotice("");
});
$("#equipment-candidates").addEventListener("click", (event) => {
  const button = event.target.closest("[data-equipment-pin]");
  if (button) selectEquipmentReading(button);
});
$("#equipment-pin").addEventListener("click", pinEquipment);
$("#equipment-save-later").addEventListener("click", saveEquipmentDraft);
async function unpinEquipment(button) {
  button.disabled = true;
  try {
    const result = await api("/api/equipment/unpin", { method: "POST", body: JSON.stringify({ id: button.dataset.equipmentUnpin }) });
    equipmentNotice(result.dashboard_pending
      ? "Removed. The Homepage did not refresh yet; run sudo vesselstackctl homepage sync."
      : "Removed from Home. The record is kept here and can be pinned again.", "ok");
    await loadEquipment();
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else equipmentNotice(error.message, "fail");
    button.disabled = false;
  }
}
$("#equipment-list").addEventListener("click", (event) => {
  const unpin = event.target.closest("[data-equipment-unpin]");
  if (unpin) { unpinEquipment(unpin); return; }
  const button = event.target.closest("[data-equipment-replace]");
  const row = state.equipment?.rows.find((item) => item.id === button?.dataset.equipmentReplace);
  if (!row) return;
  clearEquipmentSelection();
  state.equipment.replaces = row.id;
  $("#equipment-kind").value = row.kind;
  $("#equipment-name").value = row.name;
  $("#equipment-candidates").textContent = "";
  equipmentNotice("Choose a fresh reading from the replacement equipment. The previous reading stays in the retired record.");
  syncEquipmentDisclosure(false, true);
  $("#equipment-discover").focus();
});

// ---------------------------------------------------------------- components and the Home band

const STATUS_WORDS = { running: "Running", stopped: "Stopped", disabled: "Disabled", unknown: "Unknown" };
const visibleComponents = () => state.components.filter((item) => item.id !== "control-panel");

// With timeZone "UTC", `seconds` carries a wall-clock time that is shown exactly as written.
function formatWhen(seconds, timeZone) {
  const when = new Date(seconds * 1000);
  const now = new Date();
  const clock = when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", timeZone });
  const day = timeZone ? Date.UTC(when.getUTCFullYear(), when.getUTCMonth(), when.getUTCDate()) : Date.UTC(when.getFullYear(), when.getMonth(), when.getDate());
  const days = Math.round((Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) - day) / 86400000);
  if (days === 0) return `today ${clock}`;
  if (days === 1) return `yesterday ${clock}`;
  if (days === -1) return `tomorrow ${clock}`;
  return `${when.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric", timeZone })} ${clock}`;
}

// The next run arrives as systemd text in the boat computer's time zone, such as
// "Thu 2026-12-24 03:30:00 PST". The time is never converted; other text is shown as it came.
function formatNextRun(text) {
  const match = text.match(/^(?:[A-Za-z]{3} )?(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})(?::\d{2})?(?: ([A-Za-z0-9+\-/_:]+))?$/);
  const when = match ? new Date(`${match[1]}T${match[2]}:00Z`) : null;
  if (!when || Number.isNaN(when.getTime()) || !when.toISOString().startsWith(`${match[1]}T${match[2]}`)) return text;
  // A UTC boat computer read from another zone: today or tomorrow could be wrong, so give the date and say UTC.
  if (match[3] === "UTC" && new Date().getTimezoneOffset() !== 0) {
    return `${when.toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC" })} UTC`;
  }
  return formatWhen(when.getTime() / 1000, "UTC");
}

function componentCard(component) {
  const status = component.status || "unknown";
  const external = component.kind === "external";
  const id = escapeHtml(component.id);
  const name = escapeHtml(component.label || component.id);
  const verb = (action, text, extra = "") => `<button type="button" ${extra} data-component="${id}" data-verb="${action}" data-fk="${id}-${action}">${text}</button>`;
  let acts;
  if (external) acts = "";
  else if (status === "running") acts = `${verb("restart", "Restart")}${verb("stop", "Stop")}`;
  else if (status === "disabled") {
    if (component.manageable) acts = component.still_running ? verb("remove", "Retry disabling", 'class="danger"') : verb("add", "Enable");
    else acts = `<button type="button" data-configure-section="${escapeHtml(component.section || "")}" data-fk="${id}-turn-on">Turn on in Settings</button>`;
  } else acts = verb("start", "Start", 'class="primary"');
  const canMenu = !external && component.manageable && status !== "disabled";
  const more = canMenu ? `<button type="button" class="more" aria-haspopup="true" aria-expanded="${state.menuOpen === component.id}" aria-label="More actions for ${name}" data-more="${id}" data-fk="${id}-more">&#8943;</button>` : "";
  const menu = canMenu && state.menuOpen === component.id
    ? `<div class="menu" role="group" aria-label="More actions for ${name}"><p class="stat">Disable turns ${name} off and keeps it off, including after a restart or Start all. It stops ${name}, removes its container and marks it disabled. You can enable it again any time; your saved data is kept.</p><button type="button" data-disable="${id}" data-fk="${id}-disable">Disable…</button></div>` : "";
  const configureSection = component.id === "boat-chat" ? "AI provider" : component.section;
  const configure = configureSection && status !== "disabled" ? `<button type="button" class="cfg" data-configure-section="${escapeHtml(configureSection)}" data-fk="${id}-configure">Configure</button>` : "";
  const detailText = safeComponentDetail(component.detail ?? component.last_error ?? component.lastError);
  const detail = detailText ? `<span class="detail">${escapeHtml(detailText)}</span>` : "";
  const leftover = component.still_running ? `<p class="note">Still running although it is turned off.</p>` : "";
  const statusWord = external ? ({ running: "Connected", unknown: "Not verified" }[status] || STATUS_WORDS[status] || "Unknown") : (STATUS_WORDS[status] || "Unknown");
  return `<article class="comp ${status === "disabled" ? "is-disabled" : ""}"><div class="top"><h3>${name}</h3><span class="status ${status}">${statusWord}</span></div><p>${escapeHtml(component.description || "")}</p>${detail}${leftover}${configure}<div class="acts">${acts}${!external && status === "running" && component.version_update ? verb("update", "Update version…") : ""}${more}</div>${menu}</article>`;
}

const COMPONENT_MANAGER_ERROR = "VesselStack could not check this system. Try again, or restart the boat computer if it keeps happening.";
const COMPONENT_MISSING_ERROR = "This system is not installed.";
const COMPONENT_PROBLEM_ERROR = "This system has a problem. Open Repair for the details.";
function safeComponentDetail(value) {
  if (!value) return "";
  const text = String(value).trim();
  if (["failed", COMPONENT_MANAGER_ERROR, COMPONENT_MISSING_ERROR, COMPONENT_PROBLEM_ERROR].includes(text)) return text;
  const lowered = text.toLowerCase();
  if (lowered.includes("failed to connect to bus") || lowered.includes("system has not been booted") || lowered.includes("timed out") || lowered.includes("no such file or directory") && lowered.includes("systemctl")) return COMPONENT_MANAGER_ERROR;
  if (lowered.includes("not-found") || lowered.includes("could not be found") || lowered === "unknown") return COMPONENT_MISSING_ERROR;
  return COMPONENT_PROBLEM_ERROR;
}

function renderComponents(components, force = false) {
  state.components = components || [];
  const list = visibleComponents();
  const signature = JSON.stringify([list, state.menuOpen]);
  renderServiceLine();
  if (signature === state.componentSignature && !force) return;
  state.componentSignature = signature;
  const active = document.activeElement?.dataset?.fk;
  renderOtherServices();
  const focusKey = state.pendingFocus || active;
  state.pendingFocus = null;
  if (focusKey) $(`[data-fk="${focusKey}"]`)?.focus();
  if (state.busy) setBusy(true);
}

// Services keep their card under Apps when they have no app entry, or their entry has no actions (unknown or starting).
function renderOtherServices() {
  const { items, view, selected, loading } = state.apps;
  const covered = new Set(items.filter((item) => !["external", "starting"].includes(item.status)).map((item) => item.id));
  const others = visibleComponents().filter((item) => !covered.has(item.id) || item.status === "unknown");
  $("#other-services").hidden = !others.length || Boolean(selected) || view !== "installed" || (loading && !items.length);
  $("#component-grid").innerHTML = others.map(componentCard).join("");
  if (state.busy) $$("#component-grid button").forEach((button) => { button.disabled = true; });
}

function jumpToConfiguration(sectionName, fieldKey = "") {
  selectTab("settings");
  const section = $$("[data-section]").find((item) => item.dataset.section === sectionName);
  if (!section) return;
  if (section.tagName === "DETAILS") section.open = true;
  // Advanced fields live in a nested disclosure. Validate the backend key so
  // recovery guidance cannot become an arbitrary selector.
  const safeField = /^[A-Z0-9_]+$/.test(String(fieldKey || "")) ? String(fieldKey) : "";
  const field = safeField ? document.getElementById(`setting-${safeField}`) : null;
  if (field) {
    let disclosure = field.parentElement;
    while (disclosure && disclosure !== section) {
      if (disclosure.tagName === "DETAILS") disclosure.open = true;
      disclosure = disclosure.parentElement;
    }
  }
  section.scrollIntoView({ behavior: "smooth", block: "start" });
  (field && !field.disabled ? field : section.querySelector("input:not([disabled]), select:not([disabled])"))?.focus({ preventScroll: true });
}

const HEATER_CHECKED = "I have checked this heater, or switched it off at the breaker.";

// What a held action was: its banner words and the dialog of the second step.
function heaterHoldText(operation) {
  const retry = operation.heater_hold.retry || {};
  const [first, second] = String(operation.label || "").split(" ");
  const action = retry.action || first;
  const component = retry.component || second;
  const word = action === "stop" ? "Stop" : "Restart";
  if (component === "homeassistant" && action !== "update") return { banner: `Home Assistant was not ${action === "stop" ? "stopped" : "restarted"}`, title: `${word} Home Assistant?`, ok: word };
  if (component) {
    const name = (appById(component) || state.components.find((item) => item.id === component))?.label || component;
    return { banner: `${name} was not updated`, title: `Update ${name}?`, ok: "Back up & update" };
  }
  if (action === "stop" || action === "restart") return { banner: `${word} all did not run`, title: `${word} all services?`, ok: `${word} all` };
  if (action === "update") return { banner: "The update did not start", title: "Back up & update from this folder?", ok: "Back up & update" };
  return { banner: "The update did not start", title: `Update to ${operation.target_version || "the new release"}?`, ok: "Update" };
}

// The owner's backup choice is sent again as it was; the dialog says what it was.
const HEATER_BACKUP = {
  skip: " No backup will be made, as you chose.",
  system_disk_once: " The backup goes to the system disk this once, as you chose.",
  mount_fstab: " The backup goes to the drive you chose.",
  mount_drive: " The backup goes to the drive you chose.",
};

// The second step after the server held an action: the box is ticked for this one request.
async function continueHeaterHold() {
  const operation = state.operation;
  const retry = operation?.heater_hold?.retry;
  if (!retry || !["stop", "restart", "update", "update-release"].includes(retry.action) || state.busy) return;
  const session = state.session;
  const text = heaterHoldText(operation);
  // A component update's image is downloaded while the write service is stopped.
  const downtime = retry.component && retry.action === "update" ? " VesselStack gives heaters no permit until the update ends, including the download." : "";
  const agreed = await ask({ title: text.title, intro: `A heater was not confirmed off. It may stay on while Home Assistant is down.${HEATER_BACKUP[retry.backup?.mode] || ""}${downtime}`,
    checkbox: HEATER_CHECKED, ok: text.ok, danger: true });
  if (agreed && session === state.session && signedIn() && !state.busy) startOperation({ ...retry, heater_checked: true });
}

function heaterHoldBanner(operation) {
  const switches = (operation.heater_hold.switches || []).join(", ");
  const why = switches ? `Not confirmed off: ${escapeHtml(switches)}.` : "VesselStack could not tell whether every heater is off.";
  const next = operation.heater_hold.retry ? `<div class="fix"><button type="button" data-heater-continue="${escapeHtml(operation.heater_hold.retry.action)}">Continue…</button></div>` : "";
  return `<strong>${escapeHtml(heaterHoldText(operation).banner)}</strong>. ${why} Check the heater, or switch it off at the breaker.${next}`;
}

async function runComponent(component, action, fromContainers = false) {
  const initialSession = state.session;
  const focusKey = fromContainers ? "container-" + component : component;
  const known = state.components.find((item) => item.id === component);
  const name = known ? known.label : component;
  if (action === "update") {
    if (!known?.version_update || known.status !== "running") return;
    const session = state.session;
    const intro = "Enter the exact version from the component’s official release notes.";
    const version = await ask({ title: `Update ${name}?`, version: true, example: known.example, experimental: true, haReleases: component === "homeassistant",
      intro: known.configured_version ? `Configured version: ${known.configured_version}. ${intro}` : intro,
      items: ["This version is not tested with this VesselStack release. It downloads over the internet.", "The stack stops and restarts for a verified backup. Only this container is recreated for the version change.", "This version stays selected across VesselStack updates."],
      note: "Do this dockside. Restoring the backup reverts the whole VesselStack installation and discards readings and changes made after the backup.",
      ok: "Back up & update", returnFocus: `[data-fk="${focusKey}-update"]` });
    if (version && session === state.session && signedIn() && (!fromContainers || (!state.busy && !state.containers.stale))) startOperation({ component, action, version, confirmed: true });
    return;
  }
  if (["stop", "restart", "remove"].includes(action)) {
    if (!(await ask({ ...componentConfirm(action, name), returnFocus: `[data-fk="${focusKey}-${action === "remove" ? "more" : action}"]` }))) return;
  }
  if (initialSession === state.session && (!fromContainers || (signedIn() && !state.busy && !state.containers.stale))) startOperation({ component, action });
}

// ---------------------------------------------------------------- operations and the result banner

const OPERATION_TEXT = {
  backup: ["Backing up… Services pause while the copy is made; this can take a few minutes.", "Backup finished", "Backup failed", "Check the details, then try again."],
  apply: ["Applying your saved settings…", "Apply completed", "Apply failed", "Check the details, fix the cause, then apply again."],
  install: ["Reinstalling and starting…", "Reinstall finished", "Reinstall failed", "Check the details, then try again."],
  preflight: ["Checking setup…", "Setup check finished", "Setup check found a problem", "Check the details for what to fix."],
  start: ["Starting all services…", "All services started", "Starting the services failed", "Check the details, then try again."],
  stop: ["Stopping all services…", "All services stopped", "Stopping the services failed", "Check the details, then try again."],
  restart: ["Restarting all services…", "All services restarted", "Restarting the services failed", "Check the details, then try again."],
  "bootstrap-history": ["Setting up history storage…", "History storage is set up", "History storage setup failed", "Check the details, then try again. It is safe to run again."],
  update: ["Backing up, then updating from the folder…", "Update finished", "Update failed", "Nothing further was changed once it failed; check the details before trying again."],
  "restart-panel": ["Restarting the Control Panel…", "Control Panel restarted", "Control Panel restart failed", "Check the details, then try again."],
  "install dockge": ["Installing Dockge…", "Dockge installed", "Dockge installation failed", "Check the details, then try again."],
};
const COMPONENT_VERBS = {
  update: (n) => [`Downloading and backing up before updating ${n}…`, `${n} updated. Check it before relying on it.`, `${n} update did not pass`],
  start: (n) => [`Starting ${n}…`, `${n} started`, `${n} did not start`],
  stop: (n) => [`Stopping ${n}…`, `${n} stopped`, `${n} did not stop`],
  restart: (n) => [`Restarting ${n}…`, `${n} restarted`, `${n} did not restart`],
  add: (n) => [`Enabling ${n}…`, `${n} enabled`, `${n} could not be enabled`],
  remove: (n) => [`Disabling ${n}…`, `${n} disabled`, `${n} could not be disabled`],
};

function describeOperation(operation) {
  const label = String(operation.label || "");
  const component = /^(start|stop|restart|add|remove|update) (.+)$/.exec(label);
  if (component) {
    const known = appById(component[2]) || state.components.find((item) => item.id === component[2]);
    const [running, done, failed] = COMPONENT_VERBS[component[1]](known?.label || component[2]);
    return { running, done, failed, next: component[1] === "update" ? "Check the operation details and recovery instructions." : "Check the details, then try again." };
  }
  const upload = UPLOAD_LABEL_RE.exec(label);
  if (upload) {
    const name = displayName(entryById(upload[2])) || upload[2];
    return upload[1] === "rollback"
      ? { running: `Putting the previous firmware back on ${name}…`, done: `Previous firmware sent. Check ${name} for live readings`, failed: `Putting the previous firmware back on ${name} failed`, next: "Check the details, then try again." }
      : { running: `Putting the settings on ${name}'s screen…`, done: `Firmware sent. Check ${name} for live readings`, failed: `Updating ${name} failed`, next: "Check the details, then try again." };
  }
  if (label === "update-release") {
    const target = operation.target_version || "the update";
    if (operation.backup_skipped || operation.backup_mode === "skip") return { running: `Installing ${target} without a backup…`, done: `Installed ${target} (no backup was made)`, failed: `Installing ${target} failed`, next: "No backup was made for this update, so there is no archive to restore from. Check the details before trying again." };
    return { running: `Backing up, then installing ${target}…`, done: `Installed ${target}`, failed: `Installing ${target} failed`, next: "Your boat was backed up first if the backup step finished. Check the details before trying again." };
  }
  if (label === "update" && (operation.backup_skipped || operation.backup_mode === "skip")) {
    return { running: "Updating from the folder without a backup…", done: "Update finished (no backup was made)", failed: "Update failed", next: "No backup was made for this update, so there is no archive to restore from. Check the details before trying again." };
  }
  const entry = OPERATION_TEXT[label];
  if (entry) return { running: entry[0], done: entry[1], failed: entry[2], next: entry[3] };
  return { running: "Working…", done: "Finished", failed: "Failed", next: "Check the details, then try again." };
}

const clockTime = (seconds) => new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const operationKey = (operation) => `${state.bootId}:${operation.id}:${operation.started_at || ""}:${operation.label}`;
const logText = (operation) => (operation.output || []).join("\n");

function renderBanner(operation, context) {
  const host = $("#banner");
  const text = describeOperation(operation || {});
  let html = "";
  const log = (summary) => (operation?.output?.length ? `<details class="disc"><summary>${summary}</summary><pre class="log" tabindex="0">${escapeHtml(logText(operation))}</pre></details>` : "");
  const wasOpen = host.querySelector?.("details")?.open;
  if (context.uncertain || context.active) {
    const pendingLabel = state.pendingOperation?.label;
    const shown = operation?.label && operation.state === "running" ? text : describeOperation({ label: pendingLabel || operation?.label });
    const phase = operation?.phase && operation.state === "running" ? ` (${operation.phase})` : "";
    const waiting = context.verificationRequired ? "Finishing up… waiting for the Control Panel to confirm the new version." : shown.running + phase;
    html = `<div class="banner progress"><span class="icon spin" aria-hidden="true"></span><div class="msg"><strong>${escapeHtml(waiting)}</strong>${log("Show progress")}</div></div>`;
  } else if (operation && ["succeeded", "failed"].includes(operation.state) && operation.id != null) {
    const key = operationKey(operation);
    const finished = operation.finished_at || operation.started_at;
    const recent = finished ? Date.now() / 1000 - finished < RECENT_RESULT_SECONDS : false;
    if (!state.dismissed.has(key) && (state.watching.has(key) || recent)) {
      const when = operation.finished_at ? ` ${clockTime(operation.finished_at)}` : "";
      const summary = operation.summary || {};
      if (operation.state === "succeeded") {
        let tail = "";
        if (operation.label === "backup") tail = `. Saved to <span class="mono">${escapeHtml(summary.saved_path || state.status?.backup?.path || "the backup folder")}</span>`;
        if (operation.label === "update-release") tail = ". The Control Panel confirmed the new version.";
        html = `<div class="banner ok"><span class="icon" aria-hidden="true">&#10003;</span><div class="msg"><strong>${escapeHtml(text.done)}${escapeHtml(when)}</strong>${tail}${log("Details")}</div><button type="button" class="x" id="banner-x" aria-label="Dismiss message">&#10005;</button></div>`;
      } else if (operation.heater_hold) {
        html = `<div class="banner fail"><span class="icon" aria-hidden="true">!</span><div class="msg">${heaterHoldBanner(operation)}${log("Show details")}</div><button type="button" class="x" id="banner-x" aria-label="Dismiss message">&#10005;</button></div>`;
      } else {
        const reason = String(summary.reason || "see the details below").replace(/[.\s]+$/, "");
        const fix = String(summary.fix || "").trim();
        const next = fix ? "" : /mount/i.test(reason) && operation.label === "backup" ? "Plug in or mount the backup drive and try again." : text.next;
        // The exact remedy the script printed; a trailing "sudo ..." command is set in monospace. Everything is escaped.
        const split = fix.match(/^(.*?)(\bsudo\s.*)$/s);
        const recovery = summary.recovery || {};
        const settingsAction = recovery.action === "settings"
          ? `<button type="button" class="linklike" data-configure-section="${escapeHtml(recovery.section || "")}" data-configure-field="${escapeHtml(recovery.field || "")}">Review settings</button>`
          : recovery.action === "apps"
            ? `<button type="button" class="linklike" data-tab-link="apps">Review Apps</button>`
            : "";
        const fixHtml = fix ? `<div class="fix"><strong>To fix:</strong> ${split ? `${escapeHtml(split[1])}<span class="mono">${escapeHtml(split[2])}</span>` : escapeHtml(fix)}</div>` : "";
        html = `<div class="banner fail"><span class="icon" aria-hidden="true">!</span><div class="msg"><strong>${escapeHtml(text.failed)}</strong>. ${escapeHtml(reason)}.${next ? ` ${escapeHtml(next)}` : ""}${settingsAction ? `<div class="fix">${settingsAction}</div>` : ""}${fixHtml}${log("Show details")}</div><button type="button" class="x" id="banner-x" aria-label="Dismiss message">&#10005;</button></div>`;
      }
    }
  }
  if (state.bannerHtml !== html) {
    state.bannerHtml = html;
    host.innerHTML = html;
    const details = host.querySelector?.("details");
    if (details && wasOpen) details.open = true;
  }
}

function operationSucceeded(operation) {
  if (operation?.state !== "succeeded") return false;
  // Only these exact operation labels require boot/version confirmation. The
  // legacy operation store omits phase for ordinary backup/apply/component work.
  if (!["update-release", "restart-panel"].includes(operation.label)) return true;
  return operation.phase === "complete" && Boolean(operation.target_version && operation.running_version === operation.target_version);
}

async function refreshAppSettings() {
  const session = state.session;
  const config = state.config;
  if (!config || state.saving || isConfigDirty()) return;
  try {
    const next = await api("/api/config");
    if (session !== state.session || config !== state.config || state.saving || isConfigDirty()) return;
    if (JSON.stringify(next.values) !== JSON.stringify(config.values)) {
      state.config = next;
      renderConfiguration(next);
    }
  } catch (error) {
    if (session === state.session) setNotice("appsettings", "Reload to see the latest app settings.");
  }
}

function renderOperation(operation) {
  const wasRunning = state.operationRunning;
  const pending = state.pendingOperation;
  const applyPending = pending?.label === "apply" && state.configApply?.revision === state.configRevision;
  if (!operation && state.operationRunning) {
    if (applyPending) state.configApply.status = "uncertain";
    setBusy(true);
    setNotice("opstatus", "Operation status is unavailable. Controls stay locked; use Retry now or unlock again to recover the session.");
    return;
  }
  const current = operation || {};
  const verified = operationSucceeded(current);
  const matchesPending = pending && current.id != null
    && (pending.operationId != null ? current.id === pending.operationId : current.id !== pending.baselineId)
    && (pending.label !== "apply" || current.label === "apply");
  if (applyPending && matchesPending && ["succeeded", "failed", "running"].includes(current.state)) {
    state.configApply.status = current.state === "succeeded" ? "applied" : current.state;
    if (current.state === "succeeded") {
      try { sessionStorage.removeItem(APPLY_PENDING_KEY); } catch (_error) { /* storage blocked */ }
    }
  }
  const terminalForPending = matchesPending && ["succeeded", "failed"].includes(current.state);
  if (terminalForPending) state.pendingOperation = null;
  const restore = state.backups.restore;
  if (restore?.step === "backing" && !state.pendingOperation) {
    // Another device's job can answer for a lost reply, so only a backup counts.
    const made = pending === restore.pending && terminalForPending && verified && current.label === "backup";
    Object.assign(restore, { step: made ? "confirm" : "backup", error: made ? "" : "The backup did not finish. Try again." });
    renderBackups();
  }
  if (terminalForPending && pending.label === AI_RESTART) aiRestartSettled(verified);
  const label = current.state === "succeeded" && !verified ? "verification-required" : (current.state || "idle");
  const active = Boolean(state.pendingOperation || label === "running" || label === "verification-required" || (label !== "succeeded" && label !== "failed" && current.phase && current.phase !== "complete"));
  setBusy(active);
  state.operationRunning = active;
  const uncertain = Boolean(state.pendingOperation && !["running", "succeeded", "failed"].includes(current.state));
  setNotice("opstatus", uncertain ? "Operation status is unavailable. Controls stay locked; use Retry now or unlock again to recover the session." : "");
  state.operation = current;
  if (current.label === "install dockge") {
    const matchesDockgeInstall = current.id != null && current.id === dockgeSetupOperationId && dockgeSetupSession === state.session;
    if (matchesDockgeInstall && current.state === "succeeded" && dockgeSetupKey) {
      dockgeSetupReady = true;
      renderDockgeSetupNext();
      if (dockgeSetupPresentedOperationId !== current.id) {
        dockgeSetupPresentedOperationId = current.id;
        if (!$("#apps").hidden) setTimeout(() => $("[data-dockge-setup]")?.focus?.(), 0);
      }
    }
    if (matchesDockgeInstall && current.state === "failed") { dockgeSetupKey = ""; dockgeSetupReady = false; dockgeSetupOperationId = null; renderDockgeSetupNext(); }
  }
  if (current.id != null && (active || terminalForPending)) state.watching.add(operationKey(current));
  renderBanner(current, { active, uncertain, verificationRequired: label === "verification-required" });
  if (terminalForPending || (wasRunning && !active)) {
    if (String(current.label || "").startsWith("secure access ")) loadSecureAccess();
    if (["backup", "install", "apply"].includes(current.label) && !$("#backups").hidden && current.id !== state.backups.refreshedOperation) {
      state.backups.refreshedOperation = current.id;
      loadBackups();
    }
    if (/^(?:add|remove) nodered$/.test(current.label || "")) refreshAppSettings();
    if (!$("#apps").hidden) {
      loadApps();
      if (state.apps.selected) loadAppDetails(state.apps.selected);
    }
  }
  refreshDeployPanels();
  if (active) {
    clearTimeout(state.poller);
    state.poller = setTimeout(refreshStatus, BUSY_POLL_MS);
  }
}

async function startOperation(payload, route = null) {
  const session = state.session;
  if (state.busy) return;
  const label = route?.label || (payload.component ? `${payload.action} ${payload.component}` : payload.action);
  if (payload.action === "update" && payload.component) {
    if (!(await portPreflight({ app: payload.component }))) return;
  } else if (["apply", "update", "update-release", "install", "preflight"].includes(label) && !(await portPreflight())) return;
  if (session !== state.session || !signedIn() || state.busy) return;
  if (label === "apply") state.configApply = { revision: state.configRevision, status: "running" };
  const pending = { baselineId: state.lastOperationId, operationId: null, label };
  state.pendingOperation = pending;
  route?.onPending?.(pending);
  setBusy(true);
  renderBanner(state.operation, { active: true, uncertain: false });
  try {
    const reply = await api(route?.path || (payload.component ? "/api/component" : "/api/action"), { method: "POST", body: JSON.stringify(payload) });
    // Dockge installation returns its one-time setup key beside the normal
    // operation. Never place that credential in the operation/status state.
    const operation = reply?.operation && typeof reply.operation === "object" ? reply.operation : reply;
    if (session !== state.session || !signedIn()) return;
    route?.onAccepted?.(reply);
    if (label === "apply" && state.pendingOperation !== pending) return;
    if (state.pendingOperation) state.pendingOperation.operationId = operation.id ?? null;
    renderOperation(operation);
    refreshStatus();
  } catch (error) {
    if (session !== state.session || !signedIn()) return;
    if (label === "apply" && state.pendingOperation !== pending) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    if (error.status >= 400 && error.status < 500) {
      if (label === "apply" && state.configApply?.revision === state.configRevision) state.configApply.status = "rejected";
      state.pendingOperation = null;
      setBusy(false);
      updateConfigStatus();
      renderBanner(state.operation, { active: false, uncertain: false });
      if (route?.onRejected) route.onRejected(error.message);
      else toast(error.message, true);
      refreshStatus();
      return;
    }
    // A POST can be accepted even when its response is lost. Reconcile status
    // before releasing controls; only a terminal status may clear busy state.
    toast(`${error.message} Reconnecting to verify the operation…`, true);
    if (label === "apply" && state.configApply?.revision === state.configRevision) state.configApply.status = "uncertain";
    updateConfigStatus();
    refreshStatus();
  }
}

async function runAction(action, extra = {}) {
  const spec = action === "update" ? updateConfirm(extra) : CONFIRMS[action];
  if (action === "update") {
    const decision = await confirmWithBackup(spec);
    if (!decision.proceed) return;
    startOperation({ action, ...extra, ...(decision.backup ? { backup: decision.backup } : {}) });
    return;
  }
  if (spec && !(await ask(spec))) return;
  startOperation({ action, ...extra });
}

// ---------------------------------------------------------------- status polling

function schedulePoll(delay) {
  clearTimeout(state.poller);
  state.poller = setTimeout(refreshStatus, delay);
}

const statusPoll = { flight: null, controller: null, seq: 0, session: 0, again: false };

// One status request at a time. A call made while one is out runs again when it answers; `restart` (Retry now)
// gives up on the old one, whose late reply is then ignored.
function refreshStatus(restart = false) {
  if (!signedIn()) return Promise.resolve();
  if (statusPoll.flight && statusPoll.session === state.session && restart !== true) {
    statusPoll.again = true;
    return statusPoll.flight;
  }
  if (typeof document.hidden === "boolean" && document.hidden && !state.operationRunning) { schedulePoll(IDLE_POLL_MS); return Promise.resolve(); }
  statusPoll.controller?.abort();
  statusPoll.controller = newController();
  statusPoll.session = state.session;
  statusPoll.again = false;
  const seq = ++statusPoll.seq;
  const flight = readStatus(seq, state.session, statusPoll.controller).then((answered) => {
    if (seq !== statusPoll.seq) return undefined;
    statusPoll.flight = null;
    return answered && statusPoll.again ? refreshStatus() : undefined;
  });
  statusPoll.flight = flight;
  return flight;
}

async function readStatus(seq, session, controller) {
  try {
    const data = await api("/api/status", { timeout: STATUS_TIMEOUT_MS, controller });
    if (seq !== statusPoll.seq || session !== state.session || !signedIn()) return false;
    if (state.bootId && data.boot_id && state.bootId !== data.boot_id) {
      if (isConfigDirty()) {
        setNotice("restarted", "The Control Panel restarted. Your unsaved edits are kept. Save or discard them, then reload this page.");
      } else {
        state.bootId = data.boot_id;
        window.location.reload();
        return;
      }
    }
    state.bootId = data.boot_id || state.bootId;
    state.reconnectAttempts = 0;
    clearTimeout(state.reconnectTimer);
    setNotice("offline", "");
    if (data.operation?.id != null) state.lastOperationId = data.operation.id;
    state.status = data;
    if (data.installed_version) state.installedVersion = data.installed_version;
    if (data.running_version) state.runningVersion = data.running_version;
    $("#boat-name").textContent = data.boat_name || "";
    $("#home-title").textContent = data.boat_name || "Home";
    setNotice("install-incomplete", installIncompleteText(data.install_incomplete), "info", { tab: "backups", label: "Open Backup & recovery" });
    setNotice("restart-needed", data.restart_needed && !data.install_incomplete ? "A newer Control Panel is installed than the one running. Restart it from the Repair page to use the new version." : "");
    renderRemote(data.remote);
    renderUpdates();
    const wasOffline = state.connection === "disconnected";
    state.knownAt = Date.now();
    state.connection = "connected";
    renderComponents(data.components);
    if (wasOffline && !$("#apps").hidden) loadApps();
    setConnection("connected");
    if (wasOffline) { boat.data = null; boat.failed = false; refreshHome(true); scheduleHomePoll(); }
    renderOperation(data.operation);
    if ($("#containers")?.hidden === false && !state.busy && !document.hidden) loadContainers();
    if (!state.operationRunning) schedulePoll(IDLE_POLL_MS);
    return true;
  } catch (error) {
    if (seq !== statusPoll.seq || session !== state.session || !signedIn()) return false;
    if (error.status === 401) { requireReauth("Your session ended."); return false; }
    setConnection("disconnected");
    setBusy(true);
    state.reconnectAttempts += 1;
    const slow = state.reconnectAttempts >= 5;
    setNotice("offline", `Can't reach the boat computer. ${connectionHelp()} Controls are paused until it answers. Retrying…${slow ? " Still trying every 15 seconds; press Retry now to try immediately." : ""}`);
    clearTimeout(state.reconnectTimer);
    state.reconnectTimer = setTimeout(refreshStatus, slow ? 15000 : 2000 * state.reconnectAttempts);
    return false;
  }
}

function retryNow() {
  state.reconnectAttempts = 0;
  clearTimeout(state.reconnectTimer);
  return refreshStatus(true);
}

// ---------------------------------------------------------------- Home: what is current

// Readings cost the boat computer far more than a status check (Signal K, Home Assistant, InfluxDB), so they are
// read again on opening Home, on returning to the page, and at most every five minutes while Home stays open.
const homePoll = { timer: 0, readingsAt: 0 };
const homeShown = () => signedIn() && !$("#app").hidden && !$("#home").hidden && !document.hidden;

function refreshHome(now = false) {
  if (!homeShown()) return;
  loadBoatStatus(now);
  if (now || Date.now() - homePoll.readingsAt >= READING_REFRESH_MS) {
    homePoll.readingsAt = Date.now();
    if (typeof loadOwnerSetup === "function") loadOwnerSetup(true);
  }
}

function scheduleHomePoll() {
  clearTimeout(homePoll.timer);
  homePoll.timer = 0;
  if (!homeShown()) return;
  homePoll.timer = setTimeout(() => { refreshHome(); renderHome(); scheduleHomePoll(); }, HOME_POLL_MS);
}

function resetHome() {
  clearTimeout(homePoll.timer);
  homePoll.timer = 0;
  homePoll.readingsAt = 0;
  boat.controller?.abort();
  Object.assign(boat, { data: null, receivedAt: 0, failed: false, flight: null, seq: boat.seq + 1, announced: "", signature: "" });
  $("#headline-announce").textContent = "";
  $("#service-line").replaceChildren();
  state.serviceSignature = "";
  state.status = null;
  state.knownAt = 0;
  state.noticeHtml = "";
  statusPoll.controller?.abort();
  statusPoll.seq += 1;
  statusPoll.flight = null;
}

// ---------------------------------------------------------------- Home: boat checks

const boat = { data: null, receivedAt: 0, failed: false, flight: null, controller: null, seq: 0, announced: "", signature: "" };

function loadBoatStatus(restart = false) {
  if (!signedIn()) return Promise.resolve();
  if (boat.flight && !restart) return boat.flight;
  boat.controller?.abort();
  boat.controller = newController();
  const seq = ++boat.seq;
  const session = state.session;
  const flight = api("/api/boat-status", { timeout: BOAT_TIMEOUT_MS, controller: boat.controller }).then((data) => {
    if (seq !== boat.seq || session !== state.session) return;
    Object.assign(boat, { data, receivedAt: Date.now(), failed: false, flight: null });
    renderHome();
  }, (error) => {
    if (seq !== boat.seq || session !== state.session) return;
    boat.flight = null;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    boat.failed = true;
    renderHome();
    // No reply at all: the status poll decides whether the boat itself is out of reach.
    if (!error.status && state.connection === "connected") refreshStatus();
  });
  boat.flight = flight;
  return flight;
}

const openChat = { label: "Ask Boat Chat", app: "boat-chat" };
const UNAVAILABLE = {
  disabled: ["Boat Chat is turned off. Turn it on to see boat checks.", openChat],
  unreachable: ["Boat Chat is not answering. Check that it is running.", openChat],
  refused: ["Boat Chat did not accept the request. Check its access code in Settings.", { label: "Open Settings", tab: "settings" }],
  timeout: ["Boat Chat took too long to answer. Try again in a minute.", { label: "Check again", check: true }],
  invalid: ["The reply could not be read. Restart Boat Chat, then check again.", openChat],
  request: ["The Control Panel could not run the checks. Try again.", { label: "Check again", check: true }],
};
const SEVERITY_RANK = { warning: 0, unknown: 1, notice: 2 };
const updatedAgo = (seconds) => (seconds < 60 ? "just now" : `${Math.floor(seconds / 60)} min ago`);

const boatItems = (data) => (Array.isArray(data?.items) ? data.items : []).filter((item) => item && typeof item === "object")
  .map((item) => ({ label: String(item.label || "Boat check"), reason: String(item.reason || ""),
    topic: String(item.label || item.reason || ""), severity: item.severity in SEVERITY_RANK ? item.severity : "warning" }))
  .sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]);

// The one answer at the top of Home. Only a current "clear" reply is ever shown as clear.
function headlineView(now = Date.now()) {
  if (state.connection === "disconnected") {
    const items = boatItems(boat.data);
    const expanded = Boolean(state.homeIssuesExpanded);
    const rows = (expanded ? items : items.slice(0, 3)).map((item) => ({ ...item, label: `Last known: ${item.label}`, severity: "unknown" }));
    const knownAge = Number.isFinite(boat.data?.age_seconds) && boat.data.age_seconds >= 0 ? boat.data.age_seconds : null;
    const contactAt = Math.max(state.knownAt || 0, boat.receivedAt || 0);
    const contact = contactAt ? clockTime(contactAt / 1000) : "unknown";
    const observation = knownAge === null || !boat.receivedAt ? "unknown" : updatedAgo(knownAge + Math.max(0, (now - boat.receivedAt) / 1000));
    return { tone: "offline", title: "Can't reach your boat", retry: true, help: connectionHelp(), rows,
      more: items.length > 3 ? { count: items.length, capped: items.length >= 10, expanded } : "",
      detail: `Last computer contact ${contact}. Observation ${observation}.` };
  }
  const unavailable = (code) => {
    const [detail, action] = UNAVAILABLE[code] || UNAVAILABLE.invalid;
    return { tone: "unknown", title: "Boat checks are unavailable", detail, action };
  };
  if (boat.failed) return unavailable("request");
  const data = boat.data;
  if (!data) return { tone: "loading", title: "Checking your boat…" };
  if (data.state === "unavailable") return unavailable(data.unavailable_reason);
  if (data.state === "not_set_up") {
    return { tone: "unknown", title: "Nothing is being checked yet", detail: "No status checks are set up, so nothing here can warn you.", action: { label: "Set up boat data", tab: "setup" } };
  }
  if (!["clear", "attention", "incomplete"].includes(data.state)) return unavailable("invalid");

  const elapsed = Math.max(0, (now - boat.receivedAt) / 1000);
  const known = Number.isFinite(data.age_seconds) && data.age_seconds >= 0;
  const age = (known ? data.age_seconds : 0) + elapsed;
  const current = age * 1000 < FRESH_MS;
  const items = boatItems(data);
  const updated = !known ? "Update time unavailable."
    : current ? `Updated ${updatedAgo(age)}.` : `Last known, checked ${updatedAgo(age)}.`;

  if (data.state === "clear" && !items.length && known && current) {
    const count = data.reporting_count;
    const checks = Number.isInteger(count) && count > 0 ? `Based on ${count} ${count === 1 ? "check" : "checks"}. ` : "";
    return { tone: "clear", title: "Nothing needs attention", detail: `${checks}${updated}` };
  }
  // The server sends at most ten items, so ten means ten or more.
  const capped = items.length >= 10;
  const expanded = Boolean(state.homeIssuesExpanded);
  const view = { rows: expanded ? items : items.slice(0, 3), detail: updated, action: { ...openChat, topic: items[0]?.topic || "" },
    more: items.length > 3 ? { count: items.length, capped, expanded } : "" };
  if (data.state === "attention") {
    const title = !items.length ? "Something needs attention" : capped ? "10 or more things need attention"
      : items.length === 1 ? "1 thing needs attention" : `${items.length} things need attention`;
    return { ...view, title, tone: items[0]?.severity || "warning" };
  }
  return { ...view, title: "Some checks are not reporting", tone: "unknown" };
}

function renderHeadline() {
  const restoreExpandFocus = Boolean(document.activeElement?.hasAttribute?.("data-headline-expand"));
  if (state.homeIssuesExpanded === null) {
    try { state.homeIssuesExpanded = localStorage.getItem(HOME_ISSUES_EXPANDED_KEY) === "1"; } catch (_error) { state.homeIssuesExpanded = false; }
  }
  const view = headlineView();
  const signature = JSON.stringify(view);
  if (signature === boat.signature) return;
  boat.signature = signature;
  $("#headline").className = `card headline ${view.tone}`;
  $("#headline-title").textContent = view.title;
  $("#headline-detail").textContent = view.detail || "";
  $("#headline-rows").replaceChildren(...(view.rows || []).map((row) => h("li", { class: row.severity },
    h("strong", { text: row.label }), h("span", { text: row.reason }),
    ...(state.connection !== "disconnected" && chatTopicCode(row.topic) ? [h("button", { type: "button", class: "quiet headline-explain", text: "Explain", "data-headline-topic": row.topic })] : []))));
  const more = $("#headline-more");
  more.replaceChildren();
  if (view.more) {
    const label = view.more.expanded ? "Show fewer checks" : `Show all ${view.more.count}${view.more.capped ? " available" : ""} checks`;
    more.replaceChildren(h("button", { type: "button", class: "linklike", "data-headline-expand": "1", "aria-expanded": String(view.more.expanded), "aria-controls": "headline-rows" }, label));
  } else if (view.help) more.textContent = view.help;
  if (restoreExpandFocus) more.querySelector?.("[data-headline-expand]")?.focus?.();
  $("#headline-retry").hidden = !view.retry;
  const action = $("#headline-action");
  action.hidden = !view.action;
  if (view.action) {
    action.textContent = view.action.label;
    action.dataset.app = view.action.app || "";
    action.dataset.tab = view.action.tab ? view.action.tab : "";
  }
  // Screen readers hear a change in the answer, not each refresh of its age.
  const spoken = view.tone === "loading" ? "" : [view.title, ...(view.rows || []).map((row) => row.label)].join(". ");
  if (spoken && spoken !== boat.announced) { boat.announced = spoken; $("#headline-announce").textContent = spoken; }
}

const CHAT_TOPIC_CODES = Object.freeze({ battery: "battery", fuel: "fuel", engine: "engine", temperature: "temperature", bilge: "bilge", network: "network", maintenance: "maintenance", wind: "wind", depth: "depth", generator: "generator", water: "water", speed: "speed" });
function chatTopicCode(topic) {
  const value = String(topic || "").toLowerCase();
  return Object.keys(CHAT_TOPIC_CODES).find((code) => value.includes(code)) || "";
}
async function openBoatChat(topic = "") {
  const code = chatTopicCode(topic);
  if (!signedIn()) { toast("Unlock the Control Panel before opening Boat Chat.", true); return; }
  if (state.connection !== "connected" || state.busy) {
    toast(state.connection === "disconnected" ? "Reconnect to the boat computer before opening Boat Chat." : "Finish the current Control Panel action before opening Boat Chat.", true);
    return;
  }
  const popup = window.open("", "_blank");
  if (!popup) { toast("Your browser blocked the new tab. Allow pop-ups for this Control Panel, then try again.", true); return; }
  popup.opener = null;
  try { popup.document.title = "Opening Boat Chat"; popup.document.body.textContent = "Opening Boat Chat…"; } catch (_) { /* popup may be cross-origin */ }
  const session = state.session;
  let item = appById("boat-chat");
  if (!item && signedIn()) {
    await loadApps();
    if (session !== state.session || !signedIn()) { popup.close?.(); return; }
    item = appById("boat-chat");
  }
  if (!item) { popup.close?.(); state.apps.view = "installed"; state.apps.selected = "boat-chat"; state.apps.details = null; selectTab("apps", { focus: true }); return; }
  const raw = secureAppLaunch(item) ? appGateway()?.url : appLaunchUrl(item);
  if (!raw || (item.status !== "running" && !secureAppLaunch(item))) { popup.close?.(); state.apps.view = "installed"; state.apps.selected = "boat-chat"; state.apps.details = null; selectTab("apps", { focus: true }); return; }
  try {
    const target = new URL(raw);
    if (!["http:", "https:"].includes(target.protocol)) throw new Error("unsafe launch address");
    if (code) target.hash = `topic=${encodeURIComponent(code)}`;
    if (secureAppLaunch(item)) { await openSecureApp("boat-chat", code, popup); return; }
    if (easy()) {
      // A one-time access-role link signs Boat Chat in. If it cannot be made, the plain link still opens.
      try {
        const link = await api("/api/auth/pairing", { method: "POST", body: JSON.stringify({ for: "chat", admin: false, ask: true, label: deviceLabel() }), timeout: 15000 });
        const pair = normalizePairingCode(link.code);
        if (pair) target.hash = `pair=${pair}${code ? `&topic=${encodeURIComponent(code)}` : ""}`;
      } catch (_error) { /* plain link */ }
      if (session !== state.session || !signedIn()) { popup.close?.(); return; }
    }
    popup.location.replace(target.toString());
  } catch (_) {
    popup.close?.(); state.apps.view = "installed"; state.apps.selected = "boat-chat"; state.apps.details = null; selectTab("apps", { focus: true });
  }
}

function renderFirstDisplayCommand() {
  const board = $("#display-first-board")?.value || "";
  const id = $("#display-first-id")?.value.trim() || "";
  const name = $("#display-first-name")?.value.trim() || "";
  const supportedBoard = "waveshare-esp32-s3-touch-lcd-2.8c";
  const validId = /^[a-z](?:[a-z0-9-]{0,22}[a-z0-9])?$/.test(id);
  const validName = name.length > 0 && Array.from(name).length <= 32
    && Array.from(name).every((character) => !/[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u.test(character));
  const validBoard = board === supportedBoard;
  const shellQuote = (value) => `'${value.split("'").join("'\\''")}'`;
  const error = $("#display-first-error");
  if (error) error.textContent = validId && validName && validBoard ? "" : "Choose the supported board, use a display ID like helm, and enter a printable name of at most 32 characters.";
  const command = $("#display-first-command");
  if (command) command.textContent = validId && validName && validBoard
    ? `sudo vesselstackctl display add ${id} --board ${board} --name=${shellQuote(name)}\nsudo vesselstackctl display wifi`
    : "Enter a valid display ID and name to show the exact command.";
}

function headlineAction() {
  const view = headlineView().action;
  if (!view) return;
  if (view.app) openBoatChat(view.topic || "");
  else if (view.tab) selectTab(view.tab, { focus: true });
  else loadBoatStatus(true);
}

// ---------------------------------------------------------------- Home: services

const listOf = (items) => items.map((item) => item.label).join(", ");

// Software problems on this computer, kept apart from the boat checks above.
function serviceProblems() {
  const enabled = visibleComponents().filter((item) => item.status !== "disabled");
  const stopped = enabled.filter((item) => item.status === "stopped");
  const unknown = enabled.filter((item) => !["running", "stopped"].includes(item.status));
  const leftovers = visibleComponents().filter((item) => item.still_running);
  const backup = state.status?.backup;
  const problems = [];
  const add = (text, tab, link) => problems.push({ text, tab, link });
  if (state.status?.install_incomplete) add("An installation did not finish", "updates", "Updates");
  if (stopped.length) add(stopped.length === 1 ? `${stopped[0].label} is stopped` : `${stopped.length} services are stopped: ${listOf(stopped)}`, "apps", "Apps");
  if (unknown.length) add(`Status unknown for ${listOf(unknown)}`, "apps", "Apps");
  if (leftovers.length) add(`Still running after you turned them off: ${listOf(leftovers)}`, "apps", "Apps");
  if (state.status?.restart_needed && !state.status.install_incomplete) add("The Control Panel needs a restart", "maintenance", "Repair");
  if (backup?.schedule !== "off" && backup?.last_scheduled?.result === "failed") add("The last automatic backup failed", "backups", "Backups");
  return { problems, running: enabled.length };
}

function renderServiceLine() {
  const node = $("#service-line");
  const { problems, running } = serviceProblems();
  const offline = state.connection === "disconnected";
  let lines = problems;
  if (!lines.length) { node.hidden = true; node.className = "service-line"; node.replaceChildren(); state.serviceSignature = "clear"; return; }
  if (offline) lines = lines.map((line) => ({ ...line, text: `Last known: ${line.text}` }));
  const tone = offline || !state.components.length ? "plain" : problems.length ? "warn" : running ? "good" : "plain";
  const signature = JSON.stringify([lines, tone]);
  node.hidden = !state.status || !lines.length;
  if (signature === state.serviceSignature) return;
  state.serviceSignature = signature;
  node.className = `service-line ${tone}`;
  node.replaceChildren(...lines.map((line) => h("p", {}, h("span", { text: line.text }),
    h("button", { type: "button", class: "linklike", "data-tab-link": line.tab, text: `${line.link} →` }))));
}

function renderHome() {
  $("#app").classList.toggle("offline", state.connection === "disconnected");
  renderHeadline();
  renderServiceLine();
  // Home keeps backup and software management on their own tabs.
  if (typeof rerenderOwnerReading === "function") rerenderOwnerReading();
}

function renderRemote(remote) {
  const note = $("#remote-note");
  if (!note) return;
  if (!remote || !remote.enabled) { note.hidden = true; note.textContent = ""; return; }
  const where = remote.panel_url ? ` Reach this panel at ${remote.panel_url} from your own devices.` : "";
  note.textContent = remote.online
    ? `Remote access over Tailscale is on (${remote.name || "this boat"}).${where}`
    : "Tailscale is installed but this boat is not connected to your tailnet. Check it with: sudo vesselstackctl remote status";
  note.hidden = false;
}

// ---------------------------------------------------------------- updates

function releaseUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" && url.hostname === "github.com" && /^\/[^/]+\/[^/]+\/releases\/tag\/[^/]+$/.test(url.pathname) ? url.href : "";
  } catch (_) { return ""; }
}

function versionTuple(value) {
  const match = String(value || "").match(/^(\d+)\.(\d+)\.(\d+)/);
  return match ? match.slice(1).map(Number) : null;
}

function compareVersions(a, b) {
  const left = versionTuple(a);
  const right = versionTuple(b);
  for (let index = 0; index < 3; index += 1) {
    if (left[index] !== right[index]) return left[index] - right[index];
  }
  return 0;
}

function releaseEligible(release) {
  const candidate = versionTuple(release.version);
  const installed = versionTuple(state.installedVersion);
  if (!candidate || !installed) return false;
  if (release.resume === true) return compareVersions(release.version, state.installedVersion) >= 0;
  return compareVersions(release.version, state.installedVersion) > 0;
}

const eligibleReleases = () => state.releases.filter(releaseEligible).sort((a, b) => compareVersions(b.version, a.version));

function updateReleaseControls() {
  $("#check-releases").disabled = state.releaseCheckPending || state.busy;
  $$("[data-install]").forEach((button) => { button.disabled = state.releaseCheckPending || state.busy; });
}

function resumeDate() {
  const started = state.status?.install_incomplete?.started;
  const when = started ? new Date(started) : null;
  return when && !Number.isNaN(when.getTime()) ? `started on ${escapeHtml(when.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" }))}` : "was started earlier";
}

function renderUpdates() {
  $("#installed-version").textContent = state.installedVersion;
  $("#running-note").textContent = state.runningVersion !== "unknown" && state.runningVersion !== state.installedVersion ? `Running ${state.runningVersion}. Restart the Control Panel to use ${state.installedVersion}.` : "Running now";
  const available = eligibleReleases();
  const badge = $("#update-badge");
  badge.hidden = !available.length;
  badge.textContent = String(available.length);
  badge.setAttribute?.("aria-label", `${available.length} update available`);
  let html = "";
  if (state.releaseCheckPending) html = `<p><span class="spin" aria-hidden="true"></span>Contacting github.com…</p>`;
  else if (state.releaseError) html = `<div class="banner fail"><span class="icon" aria-hidden="true">!</span><div class="msg"><strong>Couldn't check for updates</strong>. ${escapeHtml(state.releaseError)} Check the boat computer's internet connection and try again.</div></div>`;
  else if (!state.releaseChecked) html = `<p class="muted">Not checked yet.</p>`;
  else if (!available.length) html = `<div class="banner ok"><span class="icon" aria-hidden="true">&#10003;</span><div class="msg"><strong>You're up to date on ${escapeHtml(state.installedVersion)}</strong><span class="detail">Checked ${escapeHtml(state.releaseCheckedAt)}.</span></div></div>`;
  else {
    html = `<div class="banner info"><span class="icon" aria-hidden="true">&#8593;</span><div class="msg"><strong>${escapeHtml(available[0].version)} is available</strong> <span class="muted">(you have ${escapeHtml(state.installedVersion)})</span><span class="detail">Checked ${escapeHtml(state.releaseCheckedAt)}.</span></div></div>`;
    html += available.map((release) => `<div class="release-item"><h3>${escapeHtml(release.name)}${release.prerelease ? " (early test release)" : ""}</h3><p><a href="${releaseUrl(release.html_url)}" target="_blank" rel="noreferrer">Read the release notes on GitHub</a></p>${release.resume === true ? `<p class="muted">This update ${resumeDate()} and did not finish.</p>` : ""}<button type="button" class="primary" data-install="${escapeHtml(release.id)}">${release.resume === true ? "Finish this update" : `Back up &amp; install ${escapeHtml(release.version)}`}</button><span class="hint">Takes a backup first, then installs. The Control Panel may restart and this page will reconnect by itself. Boat services pause briefly.</span></div>`).join("");
    if (state.releaseChannel === "lab") html += `<p class="small warn-text">Early test releases are for testing. Read the release notes before installing.</p>`;
  }
  $("#release-result").innerHTML = html;
  updateReleaseControls();
}

function renderReleases(data) {
  state.installedVersion = data.installed_version || state.installedVersion;
  state.runningVersion = data.running_version || state.runningVersion;
  state.releaseCheckedAt = clockTime((data.checked_at ? new Date(data.checked_at).getTime() : Date.now()) / 1000);
  state.releases = Array.isArray(data.releases) ? data.releases.filter((release) => Number.isInteger(release.id) && release.tag && release.version && release.name && releaseUrl(release.html_url)) : [];
  state.releaseChecked = true;
  state.releaseError = "";
  renderUpdates();
}

async function checkReleases() {
  const session = state.session;
  const epoch = ++state.releaseEpoch;
  const channel = $("#include-lab").checked ? "lab" : "stable";
  state.releaseChannel = channel;
  state.releaseCheckPending = true;
  state.releaseError = "";
  renderUpdates();
  try {
    const data = await api(`/api/releases?channel=${channel}`);
    if (session !== state.session || epoch !== state.releaseEpoch || !signedIn()) return;
    renderReleases(data);
  } catch (error) {
    if (session === state.session && epoch === state.releaseEpoch && signedIn()) {
      if (error.status === 401) requireReauth("Your session ended.");
      else { state.releaseError = error.message; state.releaseChecked = false; }
    }
  } finally {
    if (session === state.session && epoch === state.releaseEpoch && signedIn()) {
      state.releaseCheckPending = false;
      renderUpdates();
    }
  }
}

async function installRelease(releaseId) {
  const release = state.releases.find((item) => item.id === Number(releaseId) && releaseEligible(item));
  if (!release || state.busy) return;
  const decision = await confirmWithBackup(releaseConfirm(release));
  if (!decision.proceed) return;
  startOperation({ action: "update-release", release_id: release.id, channel: state.releaseChannel, ...(decision.backup ? { backup: decision.backup } : {}) });
}

// ---------------------------------------------------------------- settings

const slug = (name) => String(name).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

// Help is rendered as text nodes, with only these known values receiving a
// visual code treatment. Unknown backticks and markup remain literal text.
const HELP_CODE_TOKENS = [
  "sudo vesselstackctl panel-access local", "sudo vesselstackctl panel-access lan",
  "sudo vesselstackctl remote enable", "sudo vesselstackctl lan", "configuration.yaml",
  "tailscale serve", "127.0.0.1", "0.0.0.0", "http",
];

function helpTokenAt(text, index, tokens) {
  for (const token of tokens) {
    if (text.slice(index, index + token.length) !== token) continue;
    const before = index === 0 ? "" : text[index - 1];
    const after = text[index + token.length] || "";
    const afterNext = text[index + token.length + 1] || "";
    const beforePrev = index > 1 ? text[index - 2] : "";
    const adjacentWord = /[A-Za-z0-9_-]/;
    if (adjacentWord.test(before) || adjacentWord.test(after)) continue;
    if ((before === "." && adjacentWord.test(beforePrev)) || (after === "." && adjacentWord.test(afterNext))) continue;
    if ((before === "/" && adjacentWord.test(beforePrev)) || (after === "/" && adjacentWord.test(afterNext))) continue;
    return token;
  }
  return "";
}

function hydrateHelpSpan(span, text, extraTokens = []) {
  const tokens = [...new Set([...HELP_CODE_TOKENS, ...extraTokens])].sort((a, b) => b.length - a.length);
  const source = String(text);
  span.replaceChildren();
  let plain = "";
  const flush = () => { if (plain) { span.appendChild(document.createTextNode(plain)); plain = ""; } };
  for (let index = 0; index < source.length;) {
    const token = helpTokenAt(source, index, tokens);
    if (!token) { plain += source[index++]; continue; }
    flush();
    const code = document.createElement("code");
    code.className = "inline";
    code.textContent = token;
    span.appendChild(code);
    index += token.length;
  }
  flush();
}

function hydrateHelp(container, fields = []) {
  const descriptions = Object.fromEntries(fields.flatMap((item) => [[`setting-${item.key}-help`, item.description || ""], [`bind-${item.key}-help`, item.description || ""]]));
  container.querySelectorAll(".help").forEach((span) => hydrateHelpSpan(span, descriptions[span.id] || span.textContent, fields.map((item) => item.key)));
}


// ---- choice pickers: a select of ready-made answers in front of the real text input.
// The text input keeps its name and stays the only source of the saved value; the picker has
// no name, so saving, dirty tracking and the env file are unchanged. "Other" reveals the input.
const CHOICE_OTHER = "__other__";
const hasChoicePicker = (spec) => spec.kind !== "select" && spec.kind !== "boolean" && spec.kind !== "secret" && spec.control !== "bind" && spec.control !== "datalist" &&
  (Array.isArray(spec.options) && spec.options.length || spec.options_by && typeof spec.options_by === "object");

function choiceOptionList(spec) {
  if (spec.options_by && typeof spec.options_by === "object") {
    const provider = $(`#setting-${spec.options_from}`)?.value ?? state.config?.values?.[spec.options_from] ?? "";
    return spec.options_by[provider] || [];
  }
  return spec.options || [];
}

// Pure model of one picker: which entries to show, which one is selected, whether the text box shows.
function choiceModel(spec, value, options = choiceOptionList(spec)) {
  const text = String(value ?? "");
  const entries = options.map((item) => ({ value: String(item.value), label: item.label }));
  if (!entries.length) return { entries: [], selected: CHOICE_OTHER, textOnly: true, showInput: true };
  const has = (candidate) => entries.some((item) => item.value === candidate);
  // A blank saved value that means "use the default" shows the default as chosen. The text box stays empty and nothing is written.
  const shown = text === "" && spec.blank_means && has(String(spec.blank_means)) ? String(spec.blank_means) : text;
  if (!has("") && (spec.empty_label || (text === "" && shown === ""))) entries.unshift({ value: "", label: spec.empty_label || "Not set" });
  const isPreset = has(shown);
  entries.push({ value: CHOICE_OTHER, label: spec.other_label || "Other…" });
  return { entries, selected: isPreset ? shown : CHOICE_OTHER, textOnly: false, showInput: !isPreset };
}

function choiceFieldMarkup(spec, value, parts) {
  const { id, help, described, error, readOnly, tag } = parts;
  const model = choiceModel(spec, value);
  const optionsHtml = model.entries.map((item) => `<option value="${escapeHtml(item.value)}" ${item.value === model.selected ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("");
  const picker = `<select id="${id}-choice" data-options-for="${spec.key}" data-read-only="${spec.read_only}"${described}${readOnly}${model.textOnly ? " hidden" : ""}>${optionsHtml}</select>`;
  const inputMode = spec.kind === "number" ? ' inputmode="decimal"' : spec.kind === "port" ? ' inputmode="numeric"' : "";
  // The label points at the picker, so the revealed text box needs a name of its own.
  const otherName = escapeHtml(`${spec.label}, ${String(spec.other_label || "Other").replace(/[….]+$/, "")}`);
  const input = `<input class="choice-other" id="${id}" name="${spec.key}" type="text" data-read-only="${spec.read_only}" aria-label="${otherName}"${described} value="${escapeHtml(value || "")}"${inputMode} autocomplete="off" spellcheck="false"${readOnly}${model.showInput ? "" : " hidden"}>`;
  return `<div class="field text choice"><label for="${id}${model.textOnly ? "" : "-choice"}">${escapeHtml(spec.label)}${tag}</label>${picker}${input}${error}${help}</div>`;
}

// Rebuild one picker from the current provider and text value (after a render or a provider change).
function refreshChoiceField(key) {
  const spec = state.config?.fields?.find((item) => item.key === key);
  const select = $(`#setting-${key}-choice`), input = $(`#setting-${key}`);
  if (!spec || !select || !input) return;
  const model = choiceModel(spec, input.value);
  select.innerHTML = model.entries.map((item) => `<option value="${escapeHtml(item.value)}" ${item.value === model.selected ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("");
  select.value = model.selected;
  select.hidden = model.textOnly;
  input.hidden = !model.showInput;
  select.closest?.(".field")?.querySelector?.("label")?.setAttribute?.("for", `setting-${key}${model.textOnly ? "" : "-choice"}`);
}

function refreshChoiceFields() {
  (state.config?.fields || []).filter((spec) => hasChoicePicker(spec)).forEach((spec) => refreshChoiceField(spec.key));
}

function onChoiceChange(select) {
  const key = select.dataset.optionsFor;
  const input = $(`#setting-${key}`);
  if (!input) return;
  if (select.value === CHOICE_OTHER) {
    const spec = state.config?.fields?.find((item) => item.key === key);
    const presets = new Set(choiceOptionList(spec || {}).map((item) => String(item.value)));
    if (presets.has(input.value)) input.value = "";
    input.hidden = false;
    input.focus?.();
  } else {
    const spec = state.config?.fields?.find((item) => item.key === key);
    const saved = String(state.config?.values?.[key] ?? "");
    // Picking the default that a blank setting already means must not turn into a written value.
    const keepBlank = saved === "" && spec?.blank_means && select.value === String(spec.blank_means);
    input.value = keepBlank ? "" : select.value;
    input.hidden = true;
  }
  clearFieldError(input);
}

// ---- lists the panel is still fetching in the background (Home Assistant entities).
// /api/config never waits for Home Assistant, so those fields arrive marked options_pending. Ask again once, shortly
// after the page renders and whenever Settings is opened, and update only those fields: unsaved edits elsewhere stay.
let pendingOptionsBusy = false;
let pendingOptionsTimer = 0;
const pendingOptionKeys = (config = state.config) => (config?.fields || []).filter((spec) => spec.options_pending).map((spec) => spec.key);

function mergePendingOptions(config, fresh, skip = []) {
  const changed = [];
  for (const spec of config?.fields || []) {
    if (!spec.options_pending || skip.includes(spec.key)) continue;
    const next = (fresh?.fields || []).find((item) => item.key === spec.key);
    if (!next || next.options_pending) continue;
    spec.options = Array.isArray(next.options) ? next.options : [];
    if (next.options_note) spec.options_note = next.options_note; else delete spec.options_note;
    delete spec.options_pending;
    changed.push(spec.key);
  }
  return changed;
}

function rebuildChoiceField(key) {
  const spec = state.config?.fields?.find((item) => item.key === key);
  const input = $(`#setting-${key}`);
  const field = input?.closest?.(".field");
  if (!spec || !field || typeof document.createElement !== "function") return;
  // Keep what the person has typed (not the saved value) and an error message they are looking at.
  const invalid = Boolean(field.classList?.contains?.("invalid"));
  const errorText = field.querySelector?.(".err")?.textContent || "";
  const holder = document.createElement("div");
  holder.innerHTML = fieldMarkup(spec, input.value);
  const next = holder.firstElementChild;
  if (!next) return;
  field.replaceWith(next);
  hydrateHelp(next, state.config.fields);
  refreshChoiceField(key);
  if (!invalid) return;
  const control = $(`#setting-${key}`);
  const rebuilt = control?.closest?.(".field");
  if (!rebuilt) return;
  rebuilt.classList.add("invalid");
  const message = rebuilt.querySelector(".err");
  if (message) message.textContent = errorText;
  control.setAttribute("aria-invalid", "true");
  if (control.hidden) {
    control.hidden = false;
    const picker = $(`#setting-${key}-choice`);
    if (picker) picker.value = CHOICE_OTHER;
  }
}

async function refetchPendingOptions() {
  clearTimeout(pendingOptionsTimer);
  if (pendingOptionsBusy || !pendingOptionKeys().length || !signedIn()) return false;
  const session = state.session, config = state.config;
  pendingOptionsBusy = true;
  try {
    const fresh = await api("/api/config");
    if (session !== state.session || config !== state.config) return false;
    const typing = (config.fields || []).map((spec) => spec.key).filter((key) => $(`#setting-${key}`)?.contains?.(document.activeElement) || $(`#setting-${key}`) === document.activeElement);
    // While a save or an operation locks the form, the lists stay as they are: a rebuilt field would be the one editable control.
    const changed = state.busy || state.saving ? [] : mergePendingOptions(config, fresh, typing);
    changed.forEach(rebuildChoiceField);
    if (changed.length) updateConfigStatus();
    if (pendingOptionKeys().length) pendingOptionsTimer = setTimeout(refetchPendingOptions, 8000);
    return true;
  } catch (_error) {
    return false; // the text box still works; opening Settings again tries once more
  } finally {
    pendingOptionsBusy = false;
  }
}

function schedulePendingOptions() {
  clearTimeout(pendingOptionsTimer);
  if (pendingOptionKeys().length) pendingOptionsTimer = setTimeout(refetchPendingOptions, 2500);
}

// Shortening raw retention permanently deletes readings, so it needs an explicit yes.
const retentionHours = (text) => {
  const value = String(text ?? "").trim();
  if (value === "0") return Infinity;
  const found = /^([1-9][0-9]{0,4})([hdw])$/.exec(value);
  return found ? Number(found[1]) * { h: 1, d: 24, w: 168 }[found[2]] : null;
};
function retentionShortens(saved, next) {
  const after = retentionHours(next);
  if (after === null || after === Infinity || String(saved ?? "") === String(next ?? "")) return false;
  const before = retentionHours(saved);
  return before === null || after < before;
}
function retentionConfirm(next) {
  const spec = state.config?.fields?.find((item) => item.key === "INFLUXDB_RAW_RETENTION");
  const label = (spec?.options || []).find((item) => String(item.value) === String(next))?.label || String(next);
  return {
    title: "Delete older raw readings?",
    intro: `Keeping raw readings for ${label} permanently deletes raw readings older than that the next time settings are applied.`,
    items: ["Deleted readings cannot be recovered except from a backup", "The one-minute history is not part of this setting"],
    note: "Choose Cancel to keep your saved retention.",
    ok: "Shorten and delete",
    danger: true,
  };
}

// Letting other devices reach a service is a one-way door for a non-technical owner, so it needs an explicit yes.
// The check runs in the save path, so it covers Save, Save and apply and a typed address in Advanced alike.
const EXPOSURE_CONFIRM_KEYS = ["VESSELSTACK_DATA_BIND_ADDRESS", "NODERED_BIND_ADDRESS", "HOMEASSISTANT_BIND_ADDRESS", "BOAT_CHAT_HOST"];
const isThisComputerOnly = (value, blank) => (String(value ?? "").trim() || String(blank ?? "")) === "127.0.0.1";
function exposedAddresses(saved, current) {
  return EXPOSURE_CONFIRM_KEYS.filter((key) => {
    if (!Object.hasOwn(current, key)) return false;
    const blank = state.config?.fields?.find((item) => item.key === key)?.blank_means;
    return isThisComputerOnly(saved?.[key], blank) && !isThisComputerOnly(current[key], blank);
  });
}
function exposureConfirm(keys) {
  const names = keys.map((key) => state.config?.fields?.find((item) => item.key === key)?.label || key);
  return {
    title: "Let other devices reach this?",
    intro: `${names.join(" and ")} will no longer be limited to this computer. Other devices on the network will be able to reach ${keys.length === 1 ? "it" : "them"}.`,
    items: ["Only do this on a network you trust, with your firewall on", "You can change it back here at any time"],
    note: "Choose Cancel to keep it on this computer only.",
    ok: "Allow other devices",
    danger: true,
  };
}

function fieldMarkup(spec, value) {
  const id = `setting-${spec.key}`;
  const help = spec.description ? `<span class="help" id="${id}-help">${escapeHtml(spec.description)}</span>` : "";
  const described = ` aria-describedby="${id}-err${spec.description ? ` ${id}-help` : ""}"`;
  const error = `<span class="err" id="${id}-err" role="alert"></span>`;
  const readOnly = spec.read_only ? ' disabled' : "";
  const tag = spec.read_only ? '<span class="tag">read-only</span>' : "";
  if (spec.kind === "boolean") {
    return `<div class="field wide boolean"><label class="sw"><input type="checkbox" id="${id}" name="${spec.key}" data-bool="true" data-read-only="${spec.read_only}"${described} ${value === "true" ? "checked" : ""}${readOnly}><span class="track"></span><span class="txt"><strong>${escapeHtml(spec.label)}${tag}</strong>${help}</span></label>${error}</div>`;
  }
  if (hasChoicePicker(spec)) return choiceFieldMarkup(spec, value, { id, help, described, error, readOnly, tag });
  let input;
  if (spec.kind === "select") {
    input = `<select id="${id}" name="${spec.key}" data-read-only="${spec.read_only}"${described}${readOnly}>${spec.choices.map((choice) => `<option value="${escapeHtml(choice)}" ${choice === value ? "selected" : ""}>${escapeHtml(optionLabel(spec.key, choice))}</option>`).join("")}</select>`;
  } else {
    const type = spec.kind === "secret" ? "password" : "text";
    const shown = spec.kind === "secret" ? "" : escapeHtml(value || "");
    const configured = spec.kind === "secret" && value?.configured;
    const searchable = spec.control === "datalist" && Array.isArray(spec.options) && spec.options.length;
    const placeholder = spec.kind === "secret" ? (configured ? "••••••••••••" : "Not set") : searchable ? "Start typing to search" : "";
    // Numeric settings stay text inputs so a saved value such as "12m" is shown as stored
    // (a type=number input would display it blank and the next Save would clear it).
    const numeric = spec.kind === "number" ? 'inputmode="decimal"' : spec.kind === "port" ? 'inputmode="numeric"' : "";
    const secretAttrs = spec.kind === "secret" ? ' autocomplete="new-password"' : ' autocomplete="off"';
    input = `<input id="${id}" name="${spec.key}" type="${type}" data-read-only="${spec.read_only}"${described} value="${shown}" placeholder="${placeholder}" ${numeric}${secretAttrs}${searchable ? ` list="${id}-list"` : ""} spellcheck="false"${readOnly}>${searchable ? `<datalist id="${id}-list">${spec.options.map((item) => `<option value="${escapeHtml(item.value)}">${escapeHtml(item.label && item.label !== item.value ? item.label : "")}</option>`).join("")}</datalist>` : ""}`;
  }
  // One plain sentence when this computer could not offer a list (for example no Home Assistant token yet).
  const note = spec.options_note && !(Array.isArray(spec.options) && spec.options.length) ? `<span class="small" id="${id}-note">${escapeHtml(spec.options_note)}</span>` : "";
  const saved = spec.kind === "secret" && value?.configured ? `<span class="saved">&#10003; Saved${spec.read_only ? "" : " · leave blank to keep"}</span>` : "";
  const clear = spec.kind === "secret" && value?.configured && !spec.read_only
    ? `<label class="clear-secret"><input type="checkbox" data-clear-secret="${spec.key}"> Clear stored value</label>`
    : "";
  return `<div class="field ${spec.kind}"><label for="${id}">${escapeHtml(spec.label)}${tag}</label>${input}${error}${help}${note}${saved}${clear}</div>`;
}

function selectedUnits() { return $("#setting-BOAT_UNITS")?.value || state.config?.values?.BOAT_UNITS || "us_customary"; }
function updateDimensionFields(previousUnits = state.dimensionUnits || selectedUnits()) {
  const units = selectedUnits();
  for (const key of Object.keys(DIMENSION_KEYS)) {
    const control = $(`#setting-${key}`), field = control?.closest?.(".field");
    if (!control || !field) continue;
    if (control.dataset.dimensionMetres === undefined) control.dataset.dimensionMetres = state.config?.values?.[key] ?? "";
    if (control.dataset.dimensionShown === undefined) {
      control.value = dimensionFromMetres(control.dataset.dimensionMetres, units);
      control.dataset.dimensionShown = control.value;
    }
    if (previousUnits !== units) {
      const unchanged = control.value === control.dataset.dimensionShown;
      if (!unchanged) control.dataset.dimensionMetres = dimensionToMetres(control.value, previousUnits);
      control.value = dimensionFromMetres(control.dataset.dimensionMetres, units);
      control.dataset.dimensionShown = control.value;
    }
    const presentation = dimensionPresentation[DIMENSION_KEYS[key]][units] || dimensionPresentation[DIMENSION_KEYS[key]].metric;
    const label = field.querySelector("label"), help = field.querySelector(".help");
    if (label) label.firstChild.textContent = presentation.label;
    if (help) hydrateHelpSpan(help, presentation.description, state.config?.fields?.map((item) => item.key) || []);
    field.classList.remove("invalid");
    control.removeAttribute("aria-invalid");
    const error = field.querySelector(".err");
    if (error) error.textContent = "";
  }
  state.dimensionUnits = units;
}

const PROVIDER_FIELDS = {
  OLLAMA_HOST: "ollama", BOAT_CHAT_BASE_URL: "openai_compatible", BOAT_CHAT_API_KEY: "openai_compatible",
  OPENAI_API_KEY: "openai", AI_GATEWAY_API_KEY: "vercel", AWS_REGION: "bedrock",
  AWS_ACCESS_KEY_ID: "bedrock", AWS_SECRET_ACCESS_KEY: "bedrock", GOOGLE_API_KEY: "google", GOOGLE_CLOUD_PROJECT: "google",
  ANTHROPIC_API_KEY: ["anthropic", "claude_cli"], XAI_API_KEY: "xai", OPENROUTER_API_KEY: "openrouter",
};

const AI_PROVIDER_LABELS = {
  BOAT_CHAT_PROVIDER: "Primary provider", BOAT_CHAT_FALLBACK_PROVIDER: "Fallback provider",
  BOAT_CHAT_MODEL: "Primary model ID", BOAT_CHAT_FALLBACK_MODEL: "Fallback model ID",
  OLLAMA_HOST: "Ollama address", BOAT_CHAT_BASE_URL: "API endpoint", BOAT_CHAT_API_KEY: "API key",
  OPENAI_API_KEY: "OpenAI API key", AI_GATEWAY_API_KEY: "Vercel AI Gateway key",
  AWS_REGION: "Amazon Web Services region", AWS_ACCESS_KEY_ID: "AWS access key ID", AWS_SECRET_ACCESS_KEY: "AWS secret access key",
  GOOGLE_API_KEY: "Google Gemini API key", GOOGLE_CLOUD_PROJECT: "Google Cloud project ID",
  ANTHROPIC_API_KEY: "Claude (Anthropic) API key", XAI_API_KEY: "Grok (xAI) API key", OPENROUTER_API_KEY: "OpenRouter API key",
};
const AI_PROVIDER_DESCRIPTIONS = {
  BOAT_CHAT_PROVIDER: "Used first for Boat Chat questions.", BOAT_CHAT_FALLBACK_PROVIDER: "Used when the primary provider is unavailable. Local is an offline fallback.",
  BOAT_CHAT_MODEL: "Pick a model, or choose Custom and enter the model ID exactly as your provider shows it.", BOAT_CHAT_FALLBACK_MODEL: "Pick a fallback model, or choose Custom and enter the model ID exactly as your provider shows it.",
  BOAT_CHAT_BASE_URL: "For an OpenAI-compatible service, for example https://provider.example/v1.", BOAT_CHAT_API_KEY: "Write-only secret. Leave blank to keep the saved key.",
  OPENAI_API_KEY: "Write-only secret. Leave blank to keep the saved key.", AI_GATEWAY_API_KEY: "Write-only secret. Leave blank to keep the saved key.",
  AWS_REGION: "The Amazon region where your Bedrock models are enabled.", AWS_ACCESS_KEY_ID: "Write-only credential. Leave blank to keep the saved value.", AWS_SECRET_ACCESS_KEY: "Write-only credential. Leave blank to keep the saved value.",
  GOOGLE_API_KEY: "Write-only secret. Leave blank to keep the saved key.", GOOGLE_CLOUD_PROJECT: "The Google Cloud project used by Gemini.",
  ANTHROPIC_API_KEY: "Write-only secret. Leave blank to keep the saved key.", XAI_API_KEY: "Write-only secret. Leave blank to keep the saved key.", OPENROUTER_API_KEY: "Write-only secret. Leave blank to keep the saved key.", OLLAMA_HOST: "Choose this boat computer, or another computer if Ollama runs elsewhere on your network.",
};
const aiProviderField = (spec) => AI_PROVIDER_LABELS[spec.key] ? { ...spec, label: `${AI_PROVIDER_LABELS[spec.key]}${/overridden|override/i.test(spec.description || "") ? " (saved override)" : ""}`, description: /Overridden by/i.test(spec.description || "") ? spec.description : (AI_PROVIDER_DESCRIPTIONS[spec.key] || spec.description) } : spec;
const aiProviderGuidance = (values, fields = [], overridden = []) => {
  const selected = [values.BOAT_CHAT_PROVIDER, values.BOAT_CHAT_FALLBACK_PROVIDER].filter(Boolean);
  const labels = selected.map((value) => optionLabel("PROVIDER", value));
  const hasOverride = overridden.some((key) => key === "BOAT_CHAT_PROVIDER" || key === "BOAT_CHAT_FALLBACK_PROVIDER");
  const localOnly = selected.every((value) => value === "local") && !hasOverride;
  const primary = optionLabel("PROVIDER", values.BOAT_CHAT_PROVIDER);
  const fallback = optionLabel("PROVIDER", values.BOAT_CHAT_FALLBACK_PROVIDER);
  const detail = localOnly ? "Local (built-in) keeps Boat Chat on this computer and works without internet." : `Primary: ${primary}. Fallback: ${fallback}.`;
  const override = hasOverride ? "A saved Boat Chat override currently takes precedence for one or more provider fields. Saving that field here replaces the override." : "";
  const providerDetail = hasOverride ? "Provider selection is currently controlled by a saved override." : detail;
  const transport = !aiLocked() ? "" : easy() ? `<p class=app-alert>AI provider credentials are locked here. ${EASY_LOCKED_HELP}</p>`
    : "<p class=app-alert>AI provider credentials are locked on plain HTTP boat Wi-Fi. Open the secure panel from Apps, or use the Control Panel on the boat computer itself.</p>";
  return `<div class="ai-provider-guidance" role="note"><strong>Boat Chat provider</strong><p>${escapeHtml(providerDetail)}</p>${override ? `<p class="override-note">${escapeHtml(override)}</p>` : ""}${localOnly && !hasOverride ? "" : "<p>Your questions and boat data may go to this provider. Fees may apply. Saving does not contact the provider.</p>"}${transport}</div>`;
};
let providerLastSelection = { primary: "", fallback: "" };
function updateAiProviderGuidance() {
  const node = $(".ai-provider-guidance");
  if (node) node.outerHTML = aiProviderGuidance(currentSettings(), state.config?.fields || [], state.config?.overridden || []);
}

function protectAiProviderFields() {
  const blocked = aiLocked();
  const section = $(`#s-${slug("AI provider")}`);
  if (!section) return;
  section.classList.toggle("transport-locked", blocked);
  section.querySelectorAll("input[name], select[name], select[data-options-for]").forEach((control) => {
    control.disabled = blocked || control.dataset.readOnly === "true";
    control.dataset.transportLocked = String(blocked);
    control.setAttribute("aria-disabled", String(blocked));
  });
}

function updateProviderFields() {
  const primary = $("#setting-BOAT_CHAT_PROVIDER")?.value;
  const fallback = $("#setting-BOAT_CHAT_FALLBACK_PROVIDER")?.value;
  const show = (key, visible) => {
    const control = $(`#setting-${key}`);
    const field = control?.closest(".field");
    if (!field) return;
    field.hidden = !visible;
    if (!visible) clearFieldError(control);
  };
  show("BOAT_CHAT_MODEL", primary && primary !== "local");
  show("BOAT_CHAT_FALLBACK_MODEL", fallback && fallback !== "local");
  for (const [key, providers] of Object.entries(PROVIDER_FIELDS)) {
    show(key, [providers].flat().some((provider) => provider === primary || provider === fallback));
  }
}

function syncProviderSelection(control) {
  if (!control || !["BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER"].includes(control.name)) return;
  const role = control.name === "BOAT_CHAT_PROVIDER" ? "primary" : "fallback";
  const modelKey = role === "primary" ? "BOAT_CHAT_MODEL" : "BOAT_CHAT_FALLBACK_MODEL";
  const previous = providerLastSelection[role];
  const next = control.value;
  const model = $(`#setting-${modelKey}`);
  if (model && next === String(state.config?.values?.[control.name] || "")) model.value = state.config?.values?.[modelKey] || "";
  else if (model && previous !== next) model.value = "";
  providerLastSelection[role] = next;
  refreshChoiceField(modelKey);
  updateProviderFields();
  updateAiProviderGuidance();
}

function markProviderEndpointChanged(control) {
  if (control?.name !== "BOAT_CHAT_BASE_URL") return;
  const keyField = $(`#setting-BOAT_CHAT_API_KEY`)?.closest?.(".field");
  if (!keyField || !state.config?.values?.BOAT_CHAT_API_KEY?.configured) return;
  const help = keyField.querySelector(".help");
  const restored = String(control.value || "").trim() === String(state.config.values.BOAT_CHAT_BASE_URL || "").trim();
  keyField.classList.toggle("provider-key-warning", !restored);
  if (help) help.textContent = restored ? (AI_PROVIDER_DESCRIPTIONS.BOAT_CHAT_API_KEY || "Write-only secret. Leave blank to keep the saved key.") : "Endpoint changed. A fresh API key is required for this endpoint.";
}

function webVisibility(spec) {
  return `<div class="field wide" role="radiogroup" aria-labelledby="web-visibility-label" aria-describedby="web-visibility-help">
    <strong id="web-visibility-label">${escapeHtml(spec.label)}</strong>
    <div class="row"><label class="optcheck"><input type="radio" name="web-visibility" value="127.0.0.1">This computer only</label>
    <label class="optcheck"><input type="radio" name="web-visibility" value="0.0.0.0">Devices on the boat network</label></div>
    <span class="help" id="web-visibility-help">This affects Grafana, Homepage and AIS-catcher. The network choice shares them on every network connection. Use it only on trusted networks with your firewall on.</span>
    <span id="web-custom" class="small" hidden>You set a specific address in Advanced.</span></div>`;
}

function bindChoice(spec, value) {
  const name = `bind-${spec.key}`;
  const [local, network] = (spec.options || []).map((item) => item.label);
  const disabled = spec.read_only ? " disabled" : "";
  const current = String(value ?? "").trim() || spec.blank_means || "";
  const radio = (option) => `<label class="optcheck"><input type="radio" name="${name}" value="${escapeHtml(option.value)}" data-read-only="${spec.read_only}"${current === option.value ? " checked" : ""}${disabled}>${escapeHtml(option.label)}</label>`;
  return `<div class="field wide bind-choice" role="radiogroup" aria-labelledby="${name}-label" aria-describedby="${name}-help">
    <strong id="${name}-label">${escapeHtml(spec.label)}${spec.read_only ? '<span class="tag">read-only</span>' : ""}</strong>
    <div class="row">${(spec.options || []).map(radio).join("")}</div>
    <span class="help" id="${name}-help">${escapeHtml(spec.description || "")}</span>
    <span id="${name}-custom" class="small" ${["127.0.0.1", "0.0.0.0"].includes(current) ? "hidden" : ""}>You set a specific address in Advanced.</span></div>`;
}

function syncBindChoice(key, control) {
  const address = $(`#setting-${key}`);
  if (!address) return;
  const blank = state.config?.fields?.find((item) => item.key === key)?.blank_means || "";
  if (control?.name === `bind-${key}`) {
    // Picking the address a blank setting already means must not turn into a written value.
    const keepBlank = String(state.config?.values?.[key] ?? "") === "" && blank !== "" && control.value === String(blank);
    address.value = keepBlank ? "" : control.value;
    clearFieldError(address);
  }
  const value = address.value.trim() || blank;
  $$(`[name="bind-${key}"]`).forEach((radio) => { radio.checked = radio.value === value; });
  const custom = $(`#bind-${key}-custom`);
  if (custom) custom.hidden = ["127.0.0.1", "0.0.0.0"].includes(value);
}

function syncBindChoices() {
  (state.config?.fields || []).filter((spec) => spec.control === "bind").forEach((spec) => syncBindChoice(spec.key));
}

function syncWebVisibility(control) {
  const address = $("#setting-VESSELSTACK_WEB_BIND_ADDRESS");
  if (!address) return;
  if (control?.name === "web-visibility") {
    address.value = control.value;
    clearFieldError(address);
  }
  // An empty setting uses the existing Compose default. Leave the saved value alone.
  const value = address.value.trim() || "0.0.0.0";
  $$('[name="web-visibility"]').forEach((radio) => { radio.checked = radio.value === value; });
  $("#web-custom").hidden = ["127.0.0.1", "0.0.0.0"].includes(value);
}

function sectionFields(specs, values, advancedSection) {
  const regular = [], advanced = [];
  for (const spec of specs) {
    const value = values[spec.key];
    if (spec.key === "VESSELSTACK_WEB_BIND_ADDRESS") {
      regular.push(webVisibility(spec));
      advanced.push(fieldMarkup({ ...spec, label: "Web page IPv4 address" }, value));
    } else if (spec.control === "bind") {
      regular.push(bindChoice(spec, value));
      advanced.push(fieldMarkup({ ...spec, label: `${spec.label} (IPv4 address)` }, value));
    } else if (!advancedSection && (spec.kind === "port" || ["VESSELSTACK_FIREWALL_ALLOW_TCP", "VESSELSTACK_FIREWALL_ALLOW_UDP"].includes(spec.key))) {
      advanced.push(fieldMarkup(spec, value));
    } else regular.push(fieldMarkup(aiProviderField(spec), value));
  }
  const fields = (items) => `<div class="fields">${items.join("")}</div>`;
  return fields(regular) + (advanced.length ? `<details class="disc"><summary>Advanced</summary>${fields(advanced)}</details>` : "");
}

function signalAdminUrl(raw) {
  try {
    const url = new URL(raw);
    if (!["http:", "https:", "ws:", "wss:"].includes(url.protocol)) return "";
    url.protocol = url.protocol.replace(/^ws/, "http");
    if (isLoopback(url.hostname) && location.hostname && !isLoopback(location.hostname)) url.hostname = location.hostname;
    url.username = url.password = url.search = url.hash = "";
    url.pathname = url.pathname.replace(/(?:\/signalk)?\/*$/, "") + "/admin/";
    return url.href;
  } catch (_error) { return ""; }
}

function renderVesselTwin(values) {
  const enabled = values.SIGNALK_VESSELTWIN_PRELOAD;
  $("#vesseltwin-install").textContent = values.SIGNALK_MODE === "existing"
    ? "VesselStack leaves your existing Signal K server unchanged. Check for VesselTwin for Signal K in its Appstore."
    : enabled === "true" ? "VesselTwin for Signal K is included in your installation settings. Check Signal K to confirm it is installed."
    : enabled === "false" ? "VesselStack skips installing VesselTwin for Signal K. If you installed it earlier, it stays installed."
    : "Check the Signal K Appstore to see if VesselTwin for Signal K is installed.";
  const link = $("#vesseltwin-admin");
  const note = $("#vesseltwin-admin-note");
  const target = signalAdminUrl(values.SIGNALK_URL);
  link.hidden = !target;
  note.hidden = !(target && isLoopback(location.hostname) && isLoopback(new URL(target).hostname));
  if (target) link.href = target;
  else link.removeAttribute("href");
}

function renderConfiguration(config) {
  const existingSections = $$("#config-form details[data-section]");
  existingSections.forEach((item) => {
    if (item.open) state.openSections.add(item.dataset.section);
    else state.openSections.delete(item.dataset.section);
  });
  const names = (config.sections || []).map((item) => item.name);
  // Fields marked on_tab are edited on that tab (the backup plan), not in this form.
  const shown = config.fields.filter((item) => !item.on_tab);
  [...new Set(shown.map((item) => item.section))].forEach((name) => { if (!names.includes(name)) names.push(name); });
  const info = Object.fromEntries((config.sections || []).map((item) => [item.name, item]));
  const bySection = (name) => shown.filter((item) => item.section === name);
  const displaysLink = (name) => name === "Displays" ? `<p class="small"><button type="button" class="linklike" data-tab-link="displays">Choose what each display shows on the Displays tab &rarr;</button></p>` : name === "Storage & history" && config.fields.some((item) => item.on_tab === "backups") ? `<p class="small"><button type="button" class="linklike" data-tab-link="backups">Backup settings are on the Backups tab &rarr;</button></p>` : "";
  const body = (name) => `${displaysLink(name)}${name === "AI provider" ? aiProviderGuidance(config.values, config.fields, config.overridden || []) : ""}${info[name]?.advanced && info[name]?.lead && bySection(name).every((item) => item.read_only) ? `<p class="small read-only-note">${escapeHtml(info[name].lead)}</p>` : ""}${sectionFields(bySection(name), config.values, info[name]?.advanced)}`;
  const common = names.filter((name) => !info[name]?.advanced && bySection(name).length);
  const advanced = names.filter((name) => info[name]?.advanced && bySection(name).length);
  const topic = (name, isAdvanced) => `<details class="sect${isAdvanced ? " advanced" : ""}" id="s-${slug(name)}" data-section="${escapeHtml(name)}" ${state.openSections.has(name) ? "open" : ""}><summary><h2>${escapeHtml(name)}</h2></summary><div class="body">${info[name]?.lead ? `<p class="lead">${escapeHtml(info[name].lead)}</p>` : ""}${body(name)}</div></details>`;
  const taskGroups = [["Your boat", ["Vessel", "Homepage"]], ["Connections", ["Network & access", "Signal K & NMEA 2000", "Home Assistant", "Boat Chat", "AI provider", "Displays"]]];
  const groupedCommon = taskGroups.map(([label, sectionNames]) => {
    const items = common.filter((name) => sectionNames.includes(name));
    return items.length ? `<section class="settings-task-group" aria-labelledby="settings-task-${slug(label)}"><h2 id="settings-task-${slug(label)}">${label}</h2>${items.map((name) => topic(name, false)).join("")}</section>` : "";
  }).join("");
  const groupedNames = taskGroups.flatMap(([, sectionNames]) => sectionNames);
  const otherCommon = common.filter((name) => !groupedNames.includes(name));
  const otherHtml = otherCommon.length ? `<section class="settings-task-group" aria-labelledby="settings-task-other"><h2 id="settings-task-other">Other settings</h2>${otherCommon.map((name) => topic(name, false)).join("")}</section>` : "";
  const advancedHtml = advanced.length ? `<div class="advwrap"><h2>Advanced</h2><p>Rarely needed. Open a topic only if you know you need it.</p>${advanced.map((name) => topic(name, true)).join("")}</div>` : "";
  $("#config-form").innerHTML = `<div class="settings-body"><div class="settings-topic-list">${groupedCommon}${otherHtml}</div>${advancedHtml}</div>`;
  hydrateHelp($("#config-form"), config.fields);
  state.dimensionUnits = config.values.BOAT_UNITS || "us_customary";
  updateDimensionFields();
  updateProviderFields();
  providerLastSelection = { primary: config.values.BOAT_CHAT_PROVIDER || "", fallback: config.values.BOAT_CHAT_FALLBACK_PROVIDER || "" };
  refreshChoiceFields();
  protectAiProviderFields();
  syncWebVisibility();
  syncBindChoices();
  renderVesselTwin(config.values);
  renderAiConnect();
  schedulePendingOptions();
  $("#config-form").oninput = $("#config-form").onchange = (event) => {
    const control = event.target;
    if (control.name === "BOAT_UNITS") updateDimensionFields(state.dimensionUnits);
    clearFieldError(control);
    if (["BOAT_CHAT_PROVIDER", "BOAT_CHAT_FALLBACK_PROVIDER"].includes(control.name)) syncProviderSelection(control);
    markProviderEndpointChanged(control);
    if (["web-visibility", "VESSELSTACK_WEB_BIND_ADDRESS"].includes(control.name)) syncWebVisibility(control);
    if (control.dataset?.optionsFor) onChoiceChange(control);
    const bindKey = String(control.name || "").startsWith("bind-") ? control.name.slice(5) : (state.config?.fields || []).some((item) => item.control === "bind" && item.key === control.name) ? control.name : "";
    if (bindKey) syncBindChoice(bindKey, control);
    updateConfigStatus();
  };
  updateConfigStatus();
}

function clearFieldError(control) {
  const field = control?.closest?.(".field");
  if (!field || !field.classList.contains("invalid")) return;
  field.classList.remove("invalid");
  control.removeAttribute("aria-invalid");
  const message = field.querySelector(".err");
  if (message) message.textContent = "";
}

function showFieldErrors(fields) {
  let first = null;
  Object.entries(fields).forEach(([key, message]) => {
    const control = $(`#setting-${key}`);
    const field = control?.closest?.(".field");
    if (!field) return;
    field.classList.add("invalid");
    if (control.hidden) {
      control.hidden = false;
      const picker = $(`#setting-${key}-choice`);
      if (picker) picker.value = CHOICE_OTHER;
    }
    control.setAttribute("aria-invalid", "true");
    const dimension = DIMENSION_KEYS[key];
    const units = selectedUnits();
    const displayMessage = dimension
      ? (String(message).startsWith("Invalid range")
        ? dimensionPresentation[dimension][units].description
        : String(message).startsWith("Invalid number")
          ? `${dimensionPresentation[dimension][units].label} must be a plain decimal number such as ${units === "metric" ? "3.2" : "10.5"} (no units, signs or exponents)`
          : message)
      : message;
    field.querySelector(".err").textContent = displayMessage;
    let details = control.closest("details");
    while (details) {
      details.open = true;
      details = details.parentElement?.closest?.("details") || null;
    }
    first ||= control;
  });
  if (first) { first.scrollIntoView({ block: "center" }); first.focus({ preventScroll: true }); }
  updateConfigStatus();
}

function currentSettings() {
  const settings = {};
  // Read editable controls directly: busy-state disables the form, and unchecked
  // switches are absent from FormData, so neither can be left to the browser.
  $$("#config-form input[name], #config-form select[name]").forEach((control) => {
    if (control.dataset.readOnly === "true" || control.name === "web-visibility" || String(control.name).startsWith("bind-") || control.closest?.(".field")?.hidden || control.dataset.transportLocked === "true") return;
    if (control.dataset.bool === "true") settings[control.name] = String(Boolean(control.checked));
    else if (DIMENSION_KEYS[control.name]) settings[control.name] = control.value === control.dataset.dimensionShown ? control.dataset.dimensionMetres : dimensionToMetres(control.value, selectedUnits());
    else settings[control.name] = control.value;
  });
  $$('[data-clear-secret]').forEach((checkbox) => { if (checkbox.checked && !checkbox.closest?.(".field")?.hidden) settings[checkbox.dataset.clearSecret] = null; });
  return settings;
}

function defaultFieldValue(spec, original) {
  if (spec.kind === "secret") return "";
  if (original !== undefined && original !== null && original !== "") return original;
  if (spec.kind === "boolean") return "false";
  if (spec.kind === "select") return spec.choices?.[0] || "";
  return "";
}

function dirtyKeys() {
  if (!state.config) return [];
  const current = currentSettings();
  return state.config.fields.filter((spec) => {
    if (spec.read_only || spec.on_tab) return false;
    const original = state.config.values[spec.key];
    const next = Object.hasOwn(current, spec.key) ? current[spec.key] : defaultFieldValue(spec, original);
    if (spec.kind === "secret") {
      if (next === "") return false;
      if (next === null) return Boolean(original?.configured);
      return true;
    }
    const baseline = spec.kind === "boolean" && (original === undefined || original === null || original === "") ? "false" : spec.kind === "select" && (original === undefined || original === null || original === "") ? String(spec.choices?.[0] || "") : String(original ?? "");
    return String(next ?? "") !== baseline;
  }).map((spec) => spec.key);
}

const isConfigDirty = () => dirtyKeys().length > 0;

function updateConfigStatus() {
  const dirty = dirtyKeys();
  const count = dirty.length;
  const invalid = $$(".field.invalid").length;
  $$(".field").forEach((field) => {
    const control = field.querySelector("[name]");
    field.classList.toggle("dirty", Boolean(control) && dirty.includes(control.name));
  });
  const stateNode = $("#sb-state");
  let cleanState = "No unsaved edits";
  let cleanNote = "";
  if (state.configApply?.revision === state.configRevision) {
    if (state.configApply.status === "running") { cleanState = "Applying saved settings…"; cleanNote = "The Control Panel is checking the apply operation"; }
    else if (state.configApply.status === "uncertain") { cleanState = "Apply status unavailable"; cleanNote = "Controls stay locked while the Control Panel checks again"; }
    else if (state.configApply.status === "saved") { cleanState = "Saved to disk"; cleanNote = "Choose Apply to put your saved settings into effect."; }
    else if (state.configApply.status === "applied") { cleanState = "Apply completed"; cleanNote = "Check Home for service status and verify the setting in the affected service"; }
    else if (state.configApply.status === "failed") { cleanState = "Apply failed"; cleanNote = "Check the details, fix the cause, then apply again"; }
    else if (state.configApply.status === "rejected") { cleanState = "Apply was rejected"; cleanNote = "Fix the cause, then apply again"; }
  }
  const statusText = count ? `Unsaved changes (${count})${invalid ? ` · ${invalid} need${invalid === 1 ? "s" : ""} fixing` : ""}` : cleanState;
  if (stateNode.textContent !== statusText) stateNode.textContent = statusText;
  stateNode.className = `state${invalid ? " err" : count ? " dirty" : ""}`;
  const pending = state.configApply?.revision === state.configRevision && state.configApply.status !== "applied";
  $("#savebar").hidden = !count && !pending;
  $("#sb-note").textContent = count ? "Applying changes may restart affected systems." : cleanNote;
  $("#sb-apply").textContent = count ? "Save and apply" : "Apply";
  $("#rollback-note").textContent = state.rollbackPath ? `Previous settings were kept at ${state.rollbackPath}` : "";
  $("#sb-apply").disabled = (!count && !pending) || state.busy || state.saving ||
    (pending && ["running", "uncertain"].includes(state.configApply.status));
  const applySaved = $("#apply-saved");
  if (applySaved) applySaved.disabled = Boolean(count || state.busy || state.saving || ["running", "uncertain"].includes(state.configApply?.status));
  $("#sb-save").disabled = !count || state.busy || state.saving;
  $("#sb-discard").disabled = !count || state.busy || state.saving;
}

async function applyConfiguration() {
  if ($("#sb-apply").disabled) return;
  if (!isConfigDirty()) return runAction("apply");
  const session = state.session;
  if (!(await ask({ ...CONFIRMS.apply, title: "Save and apply your changes?", ok: "Save and apply" }))) return;
  if (session !== state.session || state.busy || state.saving || !signedIn()) return;
  if (await saveConfiguration(true) && session === state.session && signedIn()) await startOperation({ action: "apply" });
}

function acceptSavedConfiguration(result) {
  if (!result.configuration?.fields || !result.configuration.values) throw new Error("Could not confirm your saved settings. Check Settings before applying changes.");
  state.config = result.configuration;
  // Settings may have changed the service or its key, so an earlier test says nothing about what is saved now.
  state.ai.passedRev = null;
  state.ai.earned = false;
  state.ai.touched = false;
  state.configRevision += 1;
  state.configApply = { revision: state.configRevision, status: "saved" };
  try { sessionStorage.setItem(APPLY_PENDING_KEY, "1"); } catch (_error) { /* keep the in-memory reminder */ }
  renderConfiguration(state.config);
  if (result.backup) state.rollbackPath = result.backup;
  updateConfigStatus();
}

async function saveConfiguration(apply = false) {
  if (!isConfigDirty()) return toast("No settings changes to save.");
  const current = currentSettings();
  const session = state.session;
  const savedRetention = state.config.values.INFLUXDB_RAW_RETENTION ?? "";
  if (Object.hasOwn(current, "INFLUXDB_RAW_RETENTION") && retentionShortens(savedRetention, current.INFLUXDB_RAW_RETENTION)) {
    if (!(await ask(retentionConfirm(current.INFLUXDB_RAW_RETENTION)))) return;
    if (session !== state.session || state.busy || state.saving || !signedIn()) return;
  }
  const exposed = exposedAddresses(state.config.values, current);
  if (exposed.length) {
    if (!(await ask(exposureConfirm(exposed)))) return;
    if (session !== state.session || state.busy || state.saving || !signedIn()) return;
  }
  const controls = $$("#config-form input, #config-form select");
  controls.forEach((control) => { control.dataset.wasDisabled = control.disabled ? "true" : "false"; control.disabled = true; });
  state.saving = true;
  updateConfigStatus();
  const settings = {};
  state.config.fields.forEach((spec) => {
    if (spec.read_only) return;
    const original = state.config.values[spec.key];
    const next = Object.hasOwn(current, spec.key) ? current[spec.key] : defaultFieldValue(spec, original);
    if (spec.kind === "secret") {
      if (next === "") return;
      if (next === null && original?.configured) settings[spec.key] = null;
      else if (next !== null) settings[spec.key] = next;
      return;
    }
    const baseline = spec.kind === "boolean" && (original === undefined || original === null || original === "") ? "false" : spec.kind === "select" && (original === undefined || original === null || original === "") ? String(spec.choices?.[0] || "") : String(original ?? "");
    if (String(next ?? "") !== baseline) settings[spec.key] = next;
  });
  try {
    const result = await api("/api/config", { method: "POST", body: JSON.stringify({ settings }) });
    if (session !== state.session || !signedIn()) return;
    acceptSavedConfiguration(result);
    const notes = Array.isArray(result.notes) && result.notes.length ? ` ${result.notes.join(" ")}` : "";
    if (!apply || notes) toast(`Settings saved.${apply ? "" : " Choose Apply to put them into effect."}${notes}`);
    return true;
  } catch (error) {
    if (session !== state.session || !signedIn()) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    controls.forEach((control) => { control.disabled = control.dataset.wasDisabled === "true"; });
    if (error.fields) {
      showFieldErrors(error.fields);
      toast(`${Object.keys(error.fields).length} ${Object.keys(error.fields).length === 1 ? "setting needs" : "settings need"} fixing before they can be saved.`, true);
    } else toast(error.message, true);
  } finally {
    if (session === state.session && signedIn()) {
      state.saving = false;
      updateConfigStatus();
    }
  }
}

async function discardEdits() {
  const count = dirtyKeys().length;
  if (!count || !(await ask(discardConfirm(count)))) return;
  renderConfiguration(state.config);
  toast("Edits discarded.");
}

function setBusy(busy) {
  state.busy = busy;
  state.operationRunning = busy;
  $$('[data-action], #sb-save, #sb-discard, #run-update, #check-releases, [data-install], [data-app-action], [data-container-action], [data-component], [data-more], [data-disable]').forEach((button) => { button.disabled = busy; });
  $$(BACKUP_SERVER_BUTTONS).forEach((button) => { button.disabled = busy; });
  $$("#config-form input, #config-form select").forEach((control) => { control.disabled = busy || state.saving || control.dataset.readOnly === "true" || control.dataset.transportLocked === "true"; });
  updateReleaseControls();
  updateConfigStatus();
  syncAiButtons();
}

// ---------------------------------------------------------------- Connect your AI
// The key is never kept in state: it lives in its password box until Save, a change of service or leaving the tab.
// ``rev`` counts the owner's edits; a test result counts only for the revision it tested.

const AI_OTHER = "__other";
const AI_KEY_SETTINGS = { anthropic: "ANTHROPIC_API_KEY", openai: "OPENAI_API_KEY", xai: "XAI_API_KEY", openrouter: "OPENROUTER_API_KEY", vercel: "AI_GATEWAY_API_KEY", openai_compatible: "BOAT_CHAT_API_KEY" };
// Each address is the one the vendor's own documentation gives for making a key.
const AI_KEY_PAGES = {
  anthropic: ["https://platform.claude.com/keys/api-keys", "platform.claude.com"],
  openai: ["https://platform.openai.com/api-keys", "platform.openai.com"],
  xai: ["https://console.x.ai/team/default/api-keys", "console.x.ai"],
  openrouter: ["https://openrouter.ai/keys", "openrouter.ai"],
  vercel: ["https://vercel.com/d?to=%2F%5Bteam%5D%2F%7E%2Fai-gateway%2Fapi-keys&title=AI+Gateway+API+Keys", "vercel.com"],
};
const AI_TIERS = { best: "Best", balanced: "Balanced", budget: "Lowest cost", other: "Other" };
const AI_LABELS = { recommended_questions: "Recommended for questions" };
const AI_RESTART = "restart boat-chat";
const freshAi = () => ({ rev: 0, passedRev: null, testing: false, saving: false, restart: "idle", statusNode: "#ai-save-status", earned: false, dismissed: false, touched: false });
state.ai = freshAi();

const aiName = (gateway) => optionLabel("PROVIDER", gateway);
// Easy mode: the server says whether this connection and sign-in may carry keys. Strict: only HTTPS or the boat computer.
const aiLocked = () => (easy() ? state.config?.transport_allowed === false : location.protocol === "http:" && !isLoopback(location.hostname));
const aiGateways = () => [...Object.keys(state.config?.ai?.catalog?.gateways || {}), "ollama", "openai_compatible"];
const aiModels = (gateway) => (state.config?.ai?.catalog?.models || []).filter((item) => item.gateway === gateway);
const aiModel = () => {
  const choice = aiModels($("#ai-gateway").value).length ? $("#ai-model-choice").value : AI_OTHER;
  return choice === AI_OTHER ? String($("#ai-model-other").value || "").trim() : choice;
};
const cleanAiKey = (value) => String(value || "").trim().replace(/^bearer(\s+|$)/i, "");

function setAiStatus(selector, text, kind = "info") {
  const node = $(selector);
  node.textContent = text;
  node.className = text ? `ai-status banner ${kind}` : "ai-status";
}

function aiPriceText(entry) {
  const asOf = state.config?.ai?.catalog?.prices_as_of;
  if (!entry || !entry.price_verified || typeof entry.input_price !== "number" || typeof entry.output_price !== "number") {
    return "Price not confirmed. Check the service's own price page.";
  }
  return `$${entry.input_price} in and $${entry.output_price} out per million tokens, as listed on ${asOf || "an unknown date"}.${entry.price_note ? ` ${entry.price_note}` : ""}`;
}

function aiModelOption(entry) {
  const labels = (entry.labels || []).map((label) => AI_LABELS[label]).filter(Boolean);
  return [`${AI_TIERS[entry.tier] || "Other"}: ${entry.id}`, ...labels].join(", ");
}

// What still has to be filled in before Test or Save, or "" when nothing does.
function aiNeed() {
  const info = state.config?.ai;
  const gateway = $("#ai-gateway").value;
  if (!info || !gateway) return "Choose an AI service.";
  const model = aiModel();
  if (!model) return "Enter a model ID.";
  if (!/^[A-Za-z0-9._:\/-]{1,120}$/.test(model)) return "Enter the model ID exactly as the service shows it, without spaces.";
  const address = String($("#ai-base-url").value || "").trim();
  if (gateway === "openai_compatible" && !address) return "Enter the service address.";
  if (!AI_KEY_SETTINGS[gateway]) return "";
  const typed = String($("#ai-key").value || "");
  if (typed) {
    const key = cleanAiKey(typed);
    return key.length > 512 || !/^[!-~]+$/.test(key) ? "That does not look like an API key. Paste the key alone, with no spaces or line breaks." : "";
  }
  if (!info.keys_set?.[gateway]) return "Paste an API key.";
  return gateway === "openai_compatible" && address !== info.base_url ? "Enter the key again for a new service address." : "";
}

function syncAiModel() {
  const gateway = $("#ai-gateway").value;
  const listed = aiModels(gateway);
  const other = !listed.length || $("#ai-model-choice").value === AI_OTHER;
  $("#ai-model-choice-row").hidden = !listed.length;
  $("#ai-model-other-row").hidden = !gateway || !other;
  const entry = listed.find((item) => item.id === $("#ai-model-choice").value);
  $("#ai-model-detail").hidden = !gateway;
  $("#ai-model-detail").textContent = !gateway ? "" : gateway === "ollama" ? "Ollama runs on your own hardware and has no price per token." : aiPriceText(other ? null : entry);
}

// Rebuild the lists for the chosen service. ``reset`` fills the model and address from what is saved.
function syncAiGateway(reset) {
  const info = state.config?.ai;
  const gateway = $("#ai-gateway").value;
  const listed = aiModels(gateway);
  const keep = $("#ai-model-choice").value;
  $("#ai-model-choice").replaceChildren(...listed.map((entry) => h("option", { value: entry.id, text: aiModelOption(entry) })), h("option", { value: AI_OTHER, text: "Another model ID" }));
  if (reset) {
    const saved = info?.provider === gateway ? String(info.model || "") : "";
    const fallback = info?.catalog?.gateways?.[gateway]?.default_model;
    const wanted = saved || fallback || listed[0]?.id || "";
    const known = listed.some((entry) => entry.id === wanted);
    $("#ai-model-choice").value = known ? wanted : AI_OTHER;
    $("#ai-model-other").value = known ? "" : saved;
    $("#ai-base-url").value = gateway === "openai_compatible" ? info?.base_url || "" : "";
  } else {
    $("#ai-model-choice").value = keep;
  }
  const keyed = Boolean(AI_KEY_SETTINGS[gateway]);
  $("#ai-key-row").hidden = !keyed;
  $("#ai-address-row").hidden = gateway !== "openai_compatible";
  $("#ai-ollama-note").hidden = gateway !== "ollama";
  $("#ai-ollama-address").textContent = `Boat Chat uses Ollama at ${info?.ollama_address || "the default address on this boat computer"}.`;
  $("#ai-key-label").textContent = gateway === "openai_compatible" ? "3. API key" : `3. ${aiName(gateway)} API key`;
  $("#ai-key-help").textContent = info?.keys_set?.[gateway]
    ? "A key is saved. Leave this blank to test and keep it. The saved key is never shown."
    : "No key is saved for this service yet. Paste one here.";
  const page = AI_KEY_PAGES[gateway];
  const link = $("#ai-key-link");
  link.hidden = !page;
  if (page) { link.href = page[0]; link.textContent = `Create a key at ${page[1]} (opens in a new tab)`; }
  syncAiModel();
}

// Lookups that are on were agreed for one destination. A different one needs a new yes.
function aiSaveEndsLookups() {
  const info = state.config?.ai;
  const gateway = $("#ai-gateway").value;
  if (!info || !gateway || info.tools === "off") return false;
  const address = (value) => String(value || "").trim().replace(/\/+$/, "");
  return gateway !== info.provider || (gateway === "openai_compatible" && address($("#ai-base-url").value) !== address(info.base_url));
}

function syncAiButtons() {
  const locked = aiLocked();
  const busy = state.busy || state.ai.saving || state.ai.testing || state.ai.restart === "running";
  const need = aiNeed();
  $("#ai-locked").hidden = !locked;
  $("#ai-key").disabled = locked;
  $("#ai-test").disabled = locked || busy || Boolean(need);
  $("#ai-save").disabled = locked || busy || Boolean(need);
  $("#ai-need").textContent = locked ? "" : need;
  $("#ai-save-lookups").textContent = !locked && aiSaveEndsLookups()
    ? "Saving also turns boat lookups off, because your boat data would go somewhere new. You can turn them on again after a passed test." : "";
  ["#ai-lookups-on", "#ai-lookups-off", "#ai-restart"].forEach((id) => { $(id).disabled = locked || busy; });
  if (state.config?.ai?.key_missing) $("#ai-lookups-on").disabled = true;
}

function renderAiLookups() {
  const info = state.config?.ai;
  if (!info) return;
  const on = info.tools !== "off";
  const offer = !on && state.ai.earned && state.ai.restart === "done";
  const waiting = state.ai.restart === "running" || state.ai.restart === "failed";
  const paused = on && Boolean(info.paused);
  const noKey = (paused || offer) && info.key_missing
    ? ` Turning them on needs an API key for ${aiName(info.provider)}, and none is saved. Paste one above and save.` : "";
  const text = paused ? `Boat lookups are paused: they were not agreed for the AI service now saved.${noKey || " Read what can leave the boat, then turn them on for this service."}`
    : on ? "Boat lookups are on."
    : offer ? (state.ai.dismissed ? "Boat lookups are off." : "Boat lookups are off. Turn them on?")
      : "Boat lookups are off. Test your connection and save it, then you can turn them on here.";
  const stated = paused ? text : `${text}${noKey}`;
  $("#ai-lookups-state").textContent = waiting ? `${stated} Boat Chat has not restarted with this setting yet.` : stated;
  $("#ai-lookups-explain").hidden = !(on || offer);
  $("#ai-lookups-on").hidden = !(offer || paused);
  $("#ai-lookups-on").textContent = paused ? "Turn on for this service" : "Turn on boat lookups";
  $("#ai-lookups-later").hidden = !offer || state.ai.dismissed;
  $("#ai-lookups-off").hidden = !on;
  $("#ai-restart").hidden = state.ai.restart !== "failed";
}

function renderAiConnect() {
  const info = state.config?.ai;
  if (!info) return;
  const chosen = state.ai.touched ? $("#ai-gateway").value : info.provider;
  $("#ai-gateway").replaceChildren(h("option", { value: "", text: "Choose a service" }), ...aiGateways().map((id) => h("option", { value: id, text: aiName(id) })));
  $("#ai-gateway").value = aiGateways().includes(chosen) ? chosen : "";
  syncAiGateway(!state.ai.touched);
  renderAiLookups();
  syncAiButtons();
}

// The owner changed something, so an earlier pass no longer describes what is on the page.
function aiEdited() {
  const tested = state.ai.passedRev !== null || state.ai.testing;
  state.ai.rev += 1;
  state.ai.passedRev = null;
  state.ai.touched = true;
  state.ai.earned = false;
  if (tested) setAiStatus("#ai-result", "You changed something since the test. Test again.");
  else setAiStatus("#ai-result", "");
  if (state.ai.restart !== "running" && state.ai.restart !== "failed") ["#ai-save-status", "#ai-lookups-status"].forEach((id) => setAiStatus(id, ""));
  renderAiLookups();
  syncAiButtons();
}

function leaveAiConnect() {
  leaveAgentChanges();
  leaveOwnAi();
  const key = $("#ai-key");
  if (!key.value) return;
  key.value = "";
  state.ai.rev += 1;
  state.ai.passedRev = null;
  setAiStatus("#ai-result", "The key you typed was cleared when you left this page.");
  syncAiButtons();
}

async function runAiTest() {
  if (aiLocked() || state.ai.testing || aiNeed()) return;
  const session = state.session;
  const rev = state.ai.rev;
  const gateway = $("#ai-gateway").value;
  const model = aiModel();
  const body = { gateway, model };
  const key = AI_KEY_SETTINGS[gateway] ? cleanAiKey($("#ai-key").value) : "";
  if (key) body.api_key = key;
  if (gateway === "openai_compatible") body.base_url = $("#ai-base-url").value.trim();
  const hadFocus = document.activeElement === $("#ai-test");
  state.ai.testing = true;
  state.ai.passedRev = null;
  setAiStatus("#ai-result", "Testing. This can take about a minute.");
  syncAiButtons();
  try {
    const result = await api("/api/ai/test", { method: "POST", body: JSON.stringify(body) });
    if (session !== state.session) return;
    if (rev !== state.ai.rev) {
      setAiStatus("#ai-result", "You changed something during the test. Test again.");
    } else if (result.ok === true) {
      state.ai.passedRev = rev;
      const entry = aiModels(gateway).find((item) => item.id === model);
      const price = gateway === "ollama" ? "" : ` ${aiPriceText(entry)}`;
      setAiStatus("#ai-result", `Passed. ${result.message} Model: ${model}.${result.tools_worked ? " Lookups work with this model." : ""}${price}`, "ok");
    } else {
      setAiStatus("#ai-result", `Test failed. ${result.message}`, "fail");
    }
  } catch (error) {
    if (session !== state.session) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    setAiStatus("#ai-result", `Test failed. ${error.message}`, "fail");
  } finally {
    if (session === state.session) {
      state.ai.testing = false;
      syncAiButtons();
      if (hadFocus) $("#ai-test").focus();
    }
  }
}

function aiRestartSettled(ok) {
  if (state.ai.restart !== "running" && state.ai.restart !== "failed") return;
  state.ai.restart = ok ? "done" : "failed";
  if (!ok) setAiStatus(state.ai.statusNode, "Saved, but Boat Chat has not restarted and still uses its old settings. Choose Restart Boat Chat.", "fail");
  else if (state.ai.statusNode === "#ai-lookups-status") setAiStatus(state.ai.statusNode, `Saved. Boat Chat restarted and boat lookups are ${state.config?.ai?.tools === "off" ? "off" : "on"}.`, "ok");
  else {
    const next = state.ai.earned && state.config?.ai?.tools === "off" ? " You can now turn on boat lookups below." : "";
    setAiStatus(state.ai.statusNode, `Saved. Boat Chat restarted.${state.ai.endedLookups ? " Boat lookups are off." : ""}${next}`, "ok");
  }
  renderAiLookups();
  syncAiButtons();
  // Disabled buttons drop focus to the page; take keyboard and screen-reader users to the offer.
  const lost = !document.activeElement || document.activeElement === document.body;
  if (ok && lost && state.ai.earned && state.config?.ai?.tools === "off" && state.ai.statusNode === "#ai-save-status") $("#ai-lookups-title").focus();
}

async function restartBoatChat() {
  state.ai.restart = "running";
  setAiStatus(state.ai.statusNode, "Saved. Restarting Boat Chat.");
  renderAiLookups();
  syncAiButtons();
  let accepted = false;
  await startOperation({ component: "boat-chat", action: "restart" }, { path: "/api/component", label: AI_RESTART, onAccepted: () => { accepted = true; } });
  // A lost reply stays pending and is settled by status polling; a refusal or a busy panel is a failure here.
  if (!accepted && state.pendingOperation?.label !== AI_RESTART) aiRestartSettled(false);
}

// One save path: the same /api/config the Settings form uses, then a restart so Boat Chat reads it.
async function saveAiSettings(settings, statusNode, onSaved) {
  if (aiLocked() || state.busy || state.ai.saving) return;
  if (isConfigDirty()) {
    setAiStatus(statusNode, "You have unsaved changes on the Settings tab. Save or discard them first.", "fail");
    return;
  }
  const session = state.session;
  state.ai.saving = true;
  state.ai.statusNode = statusNode;
  setAiStatus(statusNode, "Saving.");
  syncAiButtons();
  try {
    const result = await api("/api/config", { method: "POST", body: JSON.stringify({ settings }) });
    if (session !== state.session || !signedIn()) return;
    if (!result.configuration?.fields || !result.configuration.values) throw new Error("Could not confirm the saved settings. Reload the page and check.");
    state.config = result.configuration;
    if (result.backup) state.rollbackPath = result.backup;
    onSaved();
    renderConfiguration(state.config);
    state.ai.saving = false;
    await restartBoatChat();
  } catch (error) {
    if (session !== state.session || !signedIn()) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    setAiStatus(statusNode, `Nothing was saved and Boat Chat was not restarted. ${error.message}`, "fail");
  } finally {
    if (session === state.session) {
      state.ai.saving = false;
      syncAiButtons();
    }
  }
}

async function saveAiConnect() {
  if (aiNeed()) return;
  const gateway = $("#ai-gateway").value;
  const settings = { BOAT_CHAT_PROVIDER: gateway, BOAT_CHAT_MODEL: aiModel() };
  const key = AI_KEY_SETTINGS[gateway] ? cleanAiKey($("#ai-key").value) : "";
  if (key) settings[AI_KEY_SETTINGS[gateway]] = key;
  if (gateway === "openai_compatible") settings.BOAT_CHAT_BASE_URL = $("#ai-base-url").value.trim();
  const passed = state.ai.passedRev === state.ai.rev;
  const endsLookups = aiSaveEndsLookups();
  if (endsLookups) settings.BOAT_CHAT_AGENT_TOOLS = "off";
  await saveAiSettings(settings, "#ai-save-status", () => {
    state.ai.endedLookups = endsLookups;
    $("#ai-key").value = "";
    state.ai.touched = false;
    state.ai.earned = passed;
    state.ai.dismissed = false;
  });
}

const setAiLookups = (tools) => saveAiSettings({ BOAT_CHAT_AGENT_TOOLS: tools }, "#ai-lookups-status", () => {
  setAiStatus("#ai-save-status", "");
  // The owner just chose, so do not ask again.
  state.ai.dismissed = true;
});

function resetAiConnect() {
  resetAgentChanges();
  resetOwnAi();
  state.ai = freshAi();
  ["#ai-key", "#ai-base-url", "#ai-model-other", "#ai-gateway"].forEach((id) => { $(id).value = ""; });
  ["#ai-result", "#ai-save-status", "#ai-lookups-status"].forEach((id) => setAiStatus(id, ""));
}

$("#ai-gateway").onchange = () => { $("#ai-key").value = ""; aiEdited(); syncAiGateway(true); syncAiButtons(); };
$("#ai-model-choice").onchange = () => { aiEdited(); syncAiModel(); syncAiButtons(); };
$("#ai-model-other").oninput = $("#ai-base-url").oninput = $("#ai-key").oninput = () => aiEdited();
$("#ai-form").onsubmit = (event) => { event.preventDefault(); return runAiTest(); };
$("#ai-save").onclick = () => saveAiConnect();
$("#ai-restart").onclick = () => restartBoatChat();
$("#ai-lookups-on").onclick = () => (state.config?.ai?.key_missing ? undefined : state.config?.ai?.paused
  ? saveAiSettings({ BOAT_CHAT_AGENT_DESTINATION: "confirm" }, "#ai-lookups-status", () => setAiStatus("#ai-save-status", ""))
  : setAiLookups("read"));
$("#ai-lookups-off").onclick = () => setAiLookups("off");
$("#ai-lookups-later").onclick = () => { state.ai.dismissed = true; renderAiLookups(); $("#ai-lookups-title").focus(); };

// ---------------------------------------------------------------- Connect your AI: Changes
// Boat Chat proposes, the owner approves here. Everything from the write service or Home Assistant goes in
// through textContent. Passphrases and the token live only in their input fields.
const AGENT_GUARDED = ["approved", "applied", "cleaning", "undoing"];
const AGENT_BREAKER = "The heater did not confirm off. Switch it off at the breaker.";
const AGENT_LOST = "VesselStack cannot see this heater. It was last on. Check it now.";
const AGENT_RESTORED = "This came back from a backup. VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off until you reset it. Check the heater.";
const AGENT_NOTES = {
  restored: "Restored from a backup, which cannot say how long this heater had run. VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off until you reset it. Check the heater.",
  edited: "Its automation was changed in Home Assistant. What it does may no longer be what you approved.",
};
// Allowed heaters. `doubtful` holds switches that may be allowed although the list does not show them, so that
// stopping is still offered for them.  `form` holds what the open form was built from.
const freshHeaters = () => ({ hList: null, hEntries: new Map(), hShown: [], doubtful: new Map(), confirming: "", form: null });
const freshAgent = () => ({ data: null, rows: [], nodes: new Map(), pendingIds: [], activeIds: [], seen: new Map(),
  alarms: new Set(), busy: new Set(), unconfirmed: new Set(), timer: 0, on: false, job: 0, handled: 0, problems: "", announced: new Set(), ticket: 0, ...freshHeaters() });
state.agent = freshAgent();

const agentTime = (seconds) => new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const agentStopped = () => !["running", "off"].includes(state.agent.data?.service?.state);

function agentSay(message) { $("#ac-status").textContent = message; }

async function loadAgentChanges() {
  clearTimeout(state.agent.timer);
  if (!signedIn()) return;
  const agent = state.agent;
  const ticket = ++agent.ticket;
  try {
    const data = await api("/api/agent/changes");
    if (agent !== state.agent || ticket !== agent.ticket) return;
    agent.data = data;
    renderAgentChanges();
    agentJob(data.job);
  } catch (error) {
    if (agent !== state.agent || ticket !== agent.ticket) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    agentSay(`Changes could not be checked. ${error.message}`);
  }
  if (agent === state.agent && agent.on) agent.timer = setTimeout(loadAgentChanges, agent.data?.job?.running ? 3000 : 10000);
}

// A job this page started: announce how it ended, and restart Boat Chat when its mode changed.
function agentJob(job) {
  if (!job || job.number !== state.agent.job || job.running) return;
  state.agent.job = 0;
  agentSay(job.message);
  if (job.restart_chat) agentRestart(job.number);
}

function agentRestart(number) {
  state.agent.handled = number;
  $("#ac-restart").hidden = true;
  state.ai.statusNode = "#ac-status";
  return restartBoatChat();
}

async function agentPost(key, route, body) {
  const agent = state.agent;
  if (agent.busy.has(key)) return null;
  agent.busy.add(key);
  agentSync();
  let result = null;
  try {
    result = await api(`/api/agent/changes/${route}`, { method: "POST", body: JSON.stringify(body) });
    if (agent !== state.agent) return null;
    agent.alarms.delete(body.id);
    agentSay(result.message || "Done.");
  } catch (error) {
    if (agent !== state.agent) return null;
    if (error.status === 401) { requireReauth("Your session ended."); return null; }
    if (error.reason === "off_unconfirmed") agent.alarms.add(body.id);
    agentSay(error.message);
  }
  await loadAgentChanges();
  agent.busy.delete(key);
  if (agent !== state.agent) return result;
  agentSync();
  // The pressed button is now disabled or gone: put the keyboard on what replaced it.
  const shown = agent.nodes.get(body.id);
  if (shown && [...agent.pendingIds, ...agent.activeIds].includes(shown.node)) shown.heading.focus?.();
  else $("#ac-title").focus();
  return result;
}

// Buttons only: nothing here rebuilds a card, so a tick or a typed passphrase survives a poll.
function agentSync() {
  state.agent.nodes.forEach((card) => card.sync());
  const data = state.agent.data;
  const locked = !data?.secure;
  const working = Boolean(data?.job?.running) || state.agent.busy.has("switch");
  $("#ac-enable").disabled = locked || working || data?.service?.token !== "set";
  $("#ac-propose").disabled = locked || working;
  $("#ac-disable").disabled = locked || working;
  $("#ac-disable-yes").disabled = locked || working;
  $("#ac-token").disabled = locked || !data?.token_allowed;
  $("#ac-token-save").disabled = locked || !data?.token_allowed || state.agent.busy.has("token");
  heaterSync();
}

function agentLines(row) {
  const fixed = row.card?.fixed || {};
  const live = row.card?.live || {};
  const read = live.read_at ? new Date(live.read_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "an unknown time";
  return [
    h("ul", { class: "ac-lines" }, (fixed.lines || []).map((line) => h("li", { text: line }))),
    h("p", { class: "ac-reading", text: `Reading used: ${live.reading ?? "unavailable"}, taken ${read}.` }),
  ];
}

const passphraseField = (id) => {
  const input = h("input", { id, type: "password", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
  return { input, row: h("div", { class: "field" }, h("label", { for: id, text: easy() ? "Boat code" : "Control Panel passphrase" }), input) };
};

function takeSecret(input) {
  const value = String(input?.value || "");
  if (input) input.value = "";
  return value;
}

function pendingCard(row, changed) {
  const short = row.id.slice(0, 8);
  const heater = row.target_kind === "heater";
  const tick = h("input", { type: "checkbox", id: `ac-tick-${short}` });
  const secretField = heater ? passphraseField(`ac-pass-${short}`) : null;
  const approve = h("button", { type: "submit", class: "primary", text: "Approve", "aria-describedby": `ac-why-${short}` });
  const reject = h("button", { type: "button", text: "Reject" });
  const why = h("p", { class: "small warn-text", id: `ac-why-${short}` });
  const expires = h("p", { class: "small muted" });
  const card = { row };
  const why_not = () => {
    const data = state.agent.data || {};
    if (!data.secure) return easy() ? `Approving is locked here. ${EASY_LOCKED_HELP}` : "Approving is locked on plain HTTP boat Wi-Fi. Open the secure Control Panel or use the boat computer.";
    if (data.service?.state !== "running") return "The write service cannot take an approval now.";
    if (heater && card.row.heater_allowed === false) return "This heater is not allowed. Allow it under Allowed heaters first.";
    if (heater && !data.passphrase_set) return easy() ? "Set a boat code in Settings, under Sign-in, to approve a heater." : "Set a Control Panel passphrase in Settings, under Signed-in devices, to approve a heater.";
    return "";
  };
  const sync = () => {
    const problem = why_not();
    const busy = state.agent.busy.has(row.id);
    why.textContent = problem;
    why.hidden = !problem;
    approve.disabled = busy || Boolean(problem) || !tick.checked;
    reject.disabled = busy || !state.agent.data?.secure;
  };
  tick.onchange = sync;
  const form = h("form", {},
    h("label", { class: "optcheck ac-attest", for: `ac-tick-${short}` }, tick, h("span", { text: row.card?.fixed?.attestation || "" })),
    secretField?.row,
    why,
    h("div", { class: "row" }, approve, reject));
  form.onsubmit = async (event) => {
    event.preventDefault();
    sync();
    if (approve.disabled) return;
    const body = { id: row.id, payload_sha256: row.payload_sha256, card_sha256: row.card_sha256, confirmation: "APPROVE", attested: true };
    if (heater) body.passphrase = takeSecret(secretField.input);
    await agentPost(row.id, "approve", body);
  };
  reject.onclick = () => agentPost(row.id, "reject", { id: row.id });
  const heading = h("h3", { tabindex: "-1", text: row.name });
  const node = h("article", { class: "ac-card" },
    heading,
    changed ? h("p", { class: "ac-notice", text: "This proposal changed since you last read it. Read it again and tick the statement again." }) : null,
    agentLines(row),
    h("p", { class: "small", text: row.card?.fixed?.notice || "" }),
    form,
    expires);
  return Object.assign(card, { node, heading, secrets: secretField ? [secretField.input] : [], sync: () => {
    const left = Math.max(0, Math.ceil((row.expires_at - (state.agent.data?.now || 0)) / 60));
    expires.textContent = `Proposal ${short}. It expires in about ${left} min.`;
    sync();
  } });
}

const AGENT_STATE_TEXT = {
  approved: "Approved, not confirmed yet. Home Assistant has not reported the automation as running. VesselStack keeps checking.",
  applied: "Running in Home Assistant.",
  cleaning: "Removal is not confirmed yet. VesselStack keeps trying.",
  undoing: "Off and removal are not confirmed yet. VesselStack keeps trying.",
};

function activeCard(row) {
  const card = { row };
  const short = row.id.slice(0, 8);
  const heater = row.target_kind === "heater";
  const guard = row.guard || {};
  const buttons = [];
  const secrets = [];
  const stale = h("p", { class: "ac-notice", text: "Last known. The write service is not answering, so this may be out of date." });
  const remove = h("button", { type: "button", text: "Remove automation" });
  const keep = h("button", { type: "button", text: "Keep it" });
  const sure = h("button", { type: "button", class: "primary", text: heater ? "Switch off and remove" : "Remove" });
  const offBox = heater ? null : h("input", { type: "checkbox", id: `ac-off-${short}` });
  if (offBox) offBox.checked = true;
  const confirm = h("div", { class: "ac-confirm" },
    h("p", { text: heater ? "This switches the heater off, then removes the automation." : "This removes the automation from Home Assistant." }),
    offBox ? h("label", { class: "optcheck", for: `ac-off-${short}` }, offBox, h("span", { text: "Also switch it off" })) : null,
    h("div", { class: "row" }, sure, keep));
  confirm.hidden = true;
  remove.onclick = () => { confirm.hidden = false; remove.hidden = true; sure.focus?.(); };
  keep.onclick = () => { confirm.hidden = true; remove.hidden = false; remove.focus?.(); };
  sure.onclick = () => {
    const body = { id: row.id, confirmation: "UNDO" };
    if (offBox) body.turn_target_off = Boolean(offBox.checked);
    return agentPost(row.id, "undo", body);
  };
  buttons.push(remove, sure);
  let latch = null;
  if (heater && guard.latched_at) {
    const secretField = passphraseField(`ac-reset-${short}`);
    const reset = h("button", { type: "submit", text: "Reset run limit" });
    latch = h("form", { class: "ac-latch" },
      h("p", { class: "warn-text", text: guard.restored ? AGENT_RESTORED : `Run limit reached ${agentTime(guard.latched_at)}. VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off until you reset it. Check the heater.` }),
      secretField.row, h("div", { class: "row" }, reset));
    latch.onsubmit = async (event) => {
      event.preventDefault();
      if (reset.disabled) return;
      await agentPost(row.id, "reset-limit", { id: row.id, confirmation: "RESET", passphrase: takeSecret(secretField.input) });
    };
    buttons.push(reset);
    secrets.push(secretField.input);
  }
  const lost = heater && guard.guard_note === "lost";
  const failedOff = (heater || row.result === "needs_heater") && (guard.off_failed || state.agent.alarms.has(row.id));
  const alarm = lost || failedOff ? h("p", { class: "ac-alarm", role: "alert", text: lost ? AGENT_LOST : AGENT_BREAKER }) : null;
  const note = AGENT_NOTES[guard.guard_note] && !(guard.restored && guard.guard_note === "restored") ? h("p", { class: "warn-text", text: AGENT_NOTES[guard.guard_note] }) : null;
  const noPower = lost ? h("p", { class: "warn-text", text: `If its relay has no power because you switched it off at the breaker, give up on the automation on the boat computer: sudo vesselstackctl agent-write forget ${row.id}` }) : null;
  // Not allowed does not prove it is off: an edited automation or an unconfirmed switch-off is checked by hand.
  const notAllowed = heater && row.heater_allowed === false;
  let heldText = "This heater is not allowed. VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off. Check the heater. Allow it under Allowed heaters, or remove this automation.";
  if (row.result === "edited") heldText = "This heater is not allowed, and its automation was changed in Home Assistant. Check the heater now. Delete the automation in Home Assistant, then remove it here.";
  else if (guard.off_failed || guard.guard_note === "lost" || state.agent.alarms.has(row.id)) heldText = "This heater is not allowed. Check the heater now. Allow it under Allowed heaters, or remove this automation.";
  const held = notAllowed ? h("p", { class: "warn-text", text: heldText }) : null;
  const which = h("p", { class: "small", text: `Switch: ${row.target_name ? `${row.target_name} (${row.target_entity})` : row.target_entity}` });
  const wrongKindText = {
    needs_heater: "This rule acts on a temperature sensor but was not filed as a heater, so VesselStack tries to switch it off and remove it while its write service can reach Home Assistant.",
    needs_heater_edited: "This rule acts on a temperature sensor but was not filed as a heater, and it was changed in Home Assistant. VesselStack leaves the automation and, while its write service can reach Home Assistant, tries to switch it off. Check the switch now. Delete the automation in Home Assistant, then remove it here.",
  }[row.result];
  const wrongKind = wrongKindText ? h("p", { class: "warn-text", text: wrongKindText }) : null;
  let line = AGENT_STATE_TEXT[row.status] || "Not running.";
  if (row.status === "applied" && row.applied_at) line = `Running in Home Assistant. Applied ${agentTime(row.applied_at)}.`;
  if (notAllowed && row.status === "applied") line = `The automation is installed in Home Assistant, but this heater is not permitted to run.`;
  if (lost) line = "State not known. While its write service can reach Home Assistant, VesselStack tries to switch it off. Check the heater now.";
  const used = h("p", { class: "small muted" });
  const edited = row.result === "edited" ? h("p", { class: "warn-text", text: "It was changed in Home Assistant, so VesselStack left it alone. Delete it in Home Assistant, then remove it here again." }) : null;
  const heading = h("h3", { tabindex: "-1", text: row.name });
  const node = h("article", { class: "ac-card" },
    heading,
    alarm, noPower, stale,
    which,
    h("p", { text: line }),
    held, used, edited, note, wrongKind, latch,
    h("details", {}, h("summary", { text: "What was approved" }), agentLines(row)),
    h("div", { class: "row" }, remove), confirm,
    h("p", { class: "small muted", text: `Proposal ${short}.` }));
  const sync = () => {
    const seconds = card.row.guard?.on_seconds;
    used.textContent = heater && seconds ? `Run time counted toward the limit: ${Math.round(seconds / 60)} min.` : "";
    used.hidden = !used.textContent;
    const lost = agentStopped() || Boolean(card.row.lost);
    stale.hidden = !lost;
    const blocked = lost || !state.agent.data?.secure || state.agent.busy.has(row.id);
    buttons.forEach((button) => { button.disabled = blocked; });
  };
  return Object.assign(card, { node, heading, secrets, sync });
}

// Cards are reused while what they show is unchanged; the list is replaced only when its members change.
function agentList(container, rows, kind) {
  const agent = state.agent;
  const cards = rows.map((row) => {
    const hashes = `${row.payload_sha256}|${row.card_sha256}`;
    const key = kind === "pending" ? `${kind}|${hashes}`
      : `${kind}|${row.status}|${row.result}|${row.guard?.latched_at || 0}|${Boolean(row.guard?.restored)}|${row.guard?.guard_note || ""}|${Boolean(row.guard?.off_failed)}|${agent.alarms.has(row.id)}|${row.heater_allowed}`;
    let card = agent.nodes.get(row.id);
    if (!card || card.key !== key) {
      const before = agent.seen.get(row.id);
      const changed = kind === "pending" && before !== undefined && before !== hashes;
      card = kind === "pending" ? pendingCard(row, changed) : activeCard(row);
      card.key = key;
      agent.nodes.set(row.id, card);
    }
    card.row = row;
    agent.seen.set(row.id, hashes);
    return card;
  });
  const ids = kind === "pending" ? "pendingIds" : "activeIds";
  const shown = cards.map((card) => card.node);
  if (agent[ids].length !== shown.length || shown.some((node, index) => node !== agent[ids][index])) {
    const focused = document.activeElement;
    container.replaceChildren(...shown);
    agent[ids] = shown;
    if (focused?.isConnected) focused.focus?.();
  }
}

function agentHistory(rows) {
  // Approvals and removals come first, so that rejected or expired proposals cannot push them off the list.
  const acted = (row) => (row.applied_at || row.undone_at ? 1 : 0);
  const items = [...rows].sort((a, b) => acted(b) - acted(a)).map((row) => {
    const times = [];
    if (row.applied_at) times.push(`Applied ${agentTime(row.applied_at)}`);
    if (row.undone_at) times.push(`removed ${agentTime(row.undone_at)}`);
    if (row.status === "rejected") times.push(`Rejected (proposed ${agentTime(row.created_at)})`);
    else if (row.status === "failed") times.push(`Did not apply, or was removed before it was confirmed (proposed ${agentTime(row.created_at)})`);
    else if (row.status === "expired" || row.status === "pending") times.push(`Expired ${agentTime(row.expires_at)}`);
    return h("li", {}, h("strong", { text: row.name }), h("span", { text: `: ${times.join(", ") || row.status}.` }));
  });
  $("#ac-history").replaceChildren(...items.slice(0, 10));
  $("#ac-history-block").hidden = !items.length;
}

function renderAgentChanges() {
  const agent = state.agent;
  const data = agent.data;
  if (!data) return;
  const service = data.service || {};
  // While the list cannot be read, keep showing what was last known to be running.
  const fresh = data.proposals || [];
  const have = new Set(fresh.map((row) => row.id));
  const kept = data.complete ? [] : agent.rows.filter((row) => !have.has(row.id) && AGENT_GUARDED.includes(row.status)).map((row) => ({ ...row, lost: true }));
  agent.rows = [...fresh, ...kept];
  agent.rows.forEach((row) => {
    if (row.status === "applied") agent.alarms.delete(row.id);  // from here the guard's own flag decides
    if (row.status === "approved") agent.unconfirmed.add(row.id);
    else if (agent.unconfirmed.delete(row.id)) {
      agentSay(row.status === "applied" ? `${row.name}: applied. Home Assistant is running the automation.`
        : `${row.name}: it was not confirmed as running. Check its status below.`);
    }
  });
  const waiting = agent.rows.filter((row) => row.status === "pending" && row.expires_at > data.now);
  const active = agent.rows.filter((row) => AGENT_GUARDED.includes(row.status));
  agentList($("#ac-pending"), waiting, "pending");
  agentList($("#ac-active"), active, "active");
  agentHistory(agent.rows.filter((row) => !waiting.includes(row) && !active.includes(row)));
  renderHeaters(data);

  const problems = data.problems || [];
  const signature = JSON.stringify(problems);
  if (signature !== agent.problems) {
    agent.problems = signature;
    $("#ac-alerts").replaceChildren(...problems.map((problem) => h("p", { class: problem.level === "danger" ? "ac-alarm" : "ac-problem", text: problem.text })));
  }
  const off = ["off", "not_installed"].includes(service.state);
  const words = { running: "Changes are on.", off: "Changes are off.", not_installed: "This installation does not have the write service yet. Update VesselStack.",
    stopped: "Changes are on, but the write service is stopped.", unanswered: "Changes are on, but the write service is not answering.", unknown: "The write service could not be checked." };
  $("#ac-state").textContent = data.job?.running ? `Turning changes ${data.job.action === "enable" ? "on" : "off"}. This can take a few minutes.` : words[service.state] || words.unknown;
  $("#ac-locked").hidden = Boolean(data.secure);
  $("#ac-off").hidden = service.state !== "off";
  $("#ac-token-form").hidden = !(service.state === "off" || (!off && ["missing", "unknown"].includes(service.token)) || service.health?.token === "rejected" || service.health?.token === "missing");
  $("#ac-enable").hidden = service.state !== "off";
  // A page reloaded while changes were being turned on or off has not restarted Boat Chat.
  const job = data.job;
  $("#ac-restart").hidden = !(job && !job.running && job.restart_chat && job.number !== agent.handled && job.number !== agent.job);
  $("#ac-disable").hidden = off || service.enabled !== true;
  const on = service.state === "running" && service.enabled === true;
  const reading = data.lookups?.tools === "read" && !data.lookups?.paused;
  $("#ac-propose").hidden = !(on && reading);
  $("#ac-lookups").hidden = !(on && (data.lookups?.tools === "off" || data.lookups?.paused));
  $("#ac-empty").hidden = Boolean(waiting.length || active.length) || !data.complete || off;
  $("#ac-waiting").hidden = !waiting.length;
  $("#ac-waiting").textContent = waiting.length === 1 ? "1 change is waiting for your approval" : `${waiting.length} changes are waiting for your approval`;
  if (waiting.some((row) => !agent.announced.has(row.id))) {
    waiting.forEach((row) => agent.announced.add(row.id));
    agentSay("A change is waiting for your approval.");
  }
  agentSync();
}

function leaveAgentChanges() {
  state.agent.on = false;
  clearTimeout(state.agent.timer);
  $("#ac-token").value = "";
  $("#ac-disable-confirm").hidden = true;
  closeHeaterForm();
  state.agent.confirming = "";
  state.agent.hEntries.clear();
  state.agent.nodes.forEach((card) => card.secrets.forEach((input) => { input.value = ""; }));
}

function resetAgentChanges() {
  leaveAgentChanges();
  state.agent = freshAgent();
  ["#ac-pending", "#ac-active", "#ac-history", "#ac-alerts", "#ah-list", "#ah-statements", "#ah-switch"].forEach((id) => $(id).replaceChildren());
  agentSay("");
  heaterSay("");
  $("#ac-heaters").hidden = true;
}

async function switchAgentChanges(action) {
  const result = await agentPost("switch", action, {});
  if (!result) return;
  state.agent.job = result.job;
  agentJob(state.agent.data?.job);
}

// ---------------------------------------------------------------- Connect your AI: Your own AI app
// The key is shown once. It lives only in the text of #am-key: never in state, storage or an address,
// and it is cleared on leaving the page. Everything from the boat goes in through textContent.
const OWN_MAYBE = "It is not known whether the app was added. A key may exist that you have not seen. Check the list below and remove any app you do not recognise, then add it again.";
const freshOwn = () => ({ data: null, timer: 0, on: false, ticket: 0, visit: 0, busy: false, rows: "", job: 0, shown: "", stale: false });
state.own = freshOwn();

const ownSay = (message) => { $("#am-status").textContent = message; };
const ownWord = () => (easy() ? "boat code" : "Control Panel passphrase");

function ownWarn(message) {
  $("#am-warning").textContent = message;
  $("#am-warning").hidden = !message;
}

async function loadOwnAi() {
  clearTimeout(state.own.timer);
  if (!signedIn()) return;
  const own = state.own;
  own.on = true;
  const ticket = ++own.ticket;
  if (ownUnknown()) ownSync();
  try {
    const data = await api("/api/agent/mcp", { timeout: 20000 });
    if (own !== state.own || ticket !== own.ticket) return;
    own.data = data;
    own.stale = false;
    renderOwnAi();
  } catch (error) {
    if (own !== state.own || ticket !== own.ticket) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    $("#am-state").textContent = `Your own AI app could not be checked. ${error.message}`;
    own.stale = true;
    // What was shown may be out of date, so the two ways to end access are offered whatever it said.
    $("#am-remove-all").hidden = false;
    ["off", "read", "propose"].forEach((mode) => $(`#am-${mode}`).setAttribute("aria-pressed", "false"));
    ownSync();
  }
  if (own === state.own && own.on) own.timer = setTimeout(loadOwnAi, own.data?.job?.running ? 3000 : 30000);
}

function ownRow(client) {
  const expired = client.status === "expired";
  const used = client.last_used ? `Last used ${agentTime(client.last_used)}.` : "Never used.";
  const remove = h("button", { type: "button", "data-own-remove": client.id, "aria-label": `Remove ${client.name}`, text: "Remove" });
  remove.onclick = () => ownRevoke({ id: client.id });
  return h("li", {}, h("strong", { text: client.name }),
    h("p", { class: "small", text: `Created ${agentTime(client.created)}. ${expired ? "Expired" : "Expires"} ${agentTime(client.expires)}. ${used}` }),
    remove);
}

function ownAccess(data) {
  if (!data.available) return data.problem || "The state could not be checked.";
  const job = data.job;
  if (job?.running) return job.mode === "off" ? "Turning it off." : "Turning it on. This can take a few minutes.";
  if (data.mode === "off") return "Off. No app can connect. Turn it on to add an app.";
  const words = data.mode === "propose" ? "On. Connected apps may propose changes." : "On, read only.";
  return data.service === "active" ? words : `${words} Its service is not running, so apps cannot connect now.`;
}

function renderOwnAi() {
  const own = state.own;
  const data = own.data;
  if (!data || typeof data.available !== "boolean") return;
  $("#am-state").textContent = ownAccess(data);
  const on = data.available && data.mode !== "off";
  $("#am-address").hidden = !(on && data.address);
  $("#am-address").textContent = on && data.address
    ? `Address: ${data.address}${data.address.startsWith("http://127.0.0.1") ? " (this works only on the boat computer)" : " (reachable over your tailnet)"}` : "";
  $("#am-problem").hidden = !(data.available && data.problem);
  $("#am-problem").textContent = data.available ? data.problem || "" : "";
  const lookups = data.lookups === "off"
    ? "Boat lookups is off, so connected apps get no boat data. To allow it, tick the box below, then choose Read only. No AI service needs to be saved."
    : data.lookups === "read" ? "Boat lookups is read only, so connected apps cannot propose changes. To allow that, tick the box below, then choose Let apps propose changes." : "";
  $("#am-lookups").hidden = !lookups;
  $("#am-lookups").textContent = lookups;
  let locked = "";
  if (!data.allow_secure) locked = `Adding an app, or turning this on, needs a secure connection. Use Secure app access, or the Control Panel on the boat computer itself.${easy() ? " Turning on Secure app access switches this boat to strict sign-in." : ""} Or on the boat computer run: sudo vesselstackctl ${data.mode === "off" ? "agent-mcp enable" : "agent client add NAME"}`;
  else if (!data.passphrase_set) locked = `Set a ${ownWord()} in Settings, under Sign-in, to turn this on or add an app.`;
  $("#am-locked").hidden = !locked;
  $("#am-locked").textContent = locked;
  $("#am-read").hidden = !data.available;
  $("#am-propose").hidden = !data.available;
  const tooLow = data.available && !locked && (data.lookups === "off" || data.lookups === "read");
  $("#am-with-lookups-row").hidden = !tooLow;
  if (!tooLow) $("#am-with-lookups").checked = false;
  $("#am-switch-pass-row").hidden = Boolean(locked) || !data.available;
  $("#am-switch-pass-label").textContent = `${easy() ? "Boat code" : "Control Panel passphrase"}, to turn on or change access`;
  $("#am-pass-label").textContent = easy() ? "Boat code" : "Control Panel passphrase";
  ["off", "read", "propose"].forEach((mode) => $(`#am-${mode}`).setAttribute("aria-pressed", String(data.mode === mode)));
  $("#am-form").hidden = !(on && !locked);

  // Removed apps stay in the helper's list for a while; they have no access, so they are not shown.
  const clients = data.clients ? data.clients.filter((client) => client.status !== "revoked") : null;
  const signature = JSON.stringify(clients);
  if (signature !== own.rows) {
    own.rows = signature;
    $("#am-list").replaceChildren(...(clients || []).map(ownRow));
  }
  $("#am-empty").hidden = Boolean(clients && clients.length);
  $("#am-empty").textContent = clients ? "No app is connected." : "The list of connected apps could not be read.";
  // Still offered when the list cannot be read: that is how a damaged list is replaced.
  $("#am-remove-all").hidden = Boolean(clients && !clients.length);
  if (own.job && data.job?.number === own.job && !data.job.running) {
    own.job = 0;
    ownSay(data.job.message);
  }
  ownSync();
}

// Not answered yet, not answered this time, or an answer that could not say.
const ownUnknown = () => state.own.stale || !state.own.data?.available;

function ownSync() {
  const data = state.own.data;
  // While the state is unknown only the boat's own refusal disables; an old "running" job does not.
  const busy = state.own.busy || (!ownUnknown() && Boolean(data.job?.running));
  const mayRemove = data?.secure !== false && !state.own.busy;  // removing an app does not wait for a switch
  const maySwitch = Boolean(data?.secure) && !busy;
  const mayAdd = maySwitch && Boolean(data?.allow_secure && data?.passphrase_set);
  $("#am-off").disabled = ownUnknown() ? !mayRemove : !maySwitch;
  $("#am-read").disabled = !mayAdd || !data?.available;
  $("#am-propose").disabled = !mayAdd || !data?.available;
  $("#am-add").disabled = !mayAdd;
  $("#am-remove-all").disabled = !mayRemove;
  $("#am-remove-yes").disabled = !mayRemove;
}

function ownError(error) {
  if (error.status === 401) { requireReauth("Your session ended."); return ""; }
  return error.status === 429 ? `Too many attempts. Try again in ${formatWait(error.retryAfter)}.` : error.message;
}

async function ownPost(route, body) {
  const own = state.own;
  if (own.busy) return null;
  own.busy = true;
  ownSync();
  let result = null;
  try {
    result = await api(`/api/agent/mcp/${route}`, { method: "POST", body: JSON.stringify(body) });
    if (own !== state.own) return null;
    ownSay(result.message || "Done.");
  } catch (error) {
    if (own !== state.own) return null;
    ownSay(ownError(error));
  }
  own.busy = false;
  if (result?.job) own.job = result.job;
  await loadOwnAi();
  return result;
}

function ownSwitch(mode) {
  const body = { mode };
  if (mode !== "off") {
    const passphrase = takeSecret($("#am-switch-pass"));
    if (!passphrase) { ownSay(`Type your ${ownWord()} first.`); $("#am-switch-pass").focus(); return null; }
    body.passphrase = passphrase;
    if (!$("#am-with-lookups-row").hidden && $("#am-with-lookups").checked) body.with_lookups = true;
    $("#am-with-lookups").checked = false;
  }
  return ownPost("switch", body);
}

function ownRevoke(body) {
  $("#am-remove-confirm").hidden = true;
  if (body.all || body.id === state.own.shown) ownClearKey();
  ownWarn("");
  return ownPost("revoke", body);
}

function ownClearKey() {
  ["#am-key", "#am-claude", "#am-codex", "#am-copied"].forEach((id) => { $(id).textContent = ""; });
  $("#am-new").hidden = true;
  state.own.shown = "";
}

function ownShowKey(result) {
  const address = state.own.data?.address || "";
  $("#am-new-title").textContent = `Key for ${result.client.name}`;
  $("#am-key").textContent = result.token;
  state.own.shown = result.client.id;  // the public id, never the key
  $("#am-steps").hidden = !address;
  $("#am-no-address").hidden = Boolean(address);
  $("#am-local").hidden = !address.startsWith("http://127.0.0.1");
  // The single quotes keep the variable's name, not the key, in the command and in the app's settings.
  $("#am-claude").textContent = address ? `claude mcp add --transport http --scope user vesselstack ${address} --header 'Authorization: Bearer \${VESSELSTACK_MCP_TOKEN}'` : "";
  $("#am-codex").textContent = address ? `codex mcp add vesselstack --url ${address} --bearer-token-env-var VESSELSTACK_MCP_TOKEN` : "";
  $("#am-new").hidden = false;
  $("#am-new-title").focus();
}

async function ownAdd(event) {
  event.preventDefault();
  const own = state.own;
  if (own.busy) return;
  const visit = own.visit;
  const name = String($("#am-name").value || "").trim();
  if (!name) { ownSay("Give the app a name."); $("#am-name").focus(); return; }
  const passphrase = takeSecret($("#am-pass"));
  if (!passphrase) { ownSay(`Type your ${ownWord()} first.`); $("#am-pass").focus(); return; }
  own.busy = true;
  ownSync();
  ownClearKey();
  ownWarn("");
  ownSay("Adding the app.");
  try {
    const result = await api("/api/agent/mcp/add", { method: "POST", body: JSON.stringify({ name, days: Number($("#am-days").value) || 90, passphrase }) });
    if (own !== state.own) { ownWarn(OWN_MAYBE); return; }  // the session ended: no key is shown
    if (visit !== own.visit) {
      ownSay("");
      ownWarn(`A key was made for ${name} but not shown, because you left this page. Remove that app, then add it again.`);
    } else {
      $("#am-name").value = "";
      ownSay("App added.");
      ownShowKey(result);
    }
  } catch (error) {
    if (own !== state.own) { ownWarn(OWN_MAYBE); return; }
    // No answer, half an answer or a failure with no reason: the key may have been made.
    if (!error.status || error.reason === "maybe_added" || (error.status >= 500 && !error.reason)) {
      ownSay("");
      ownWarn(OWN_MAYBE);
    } else ownSay(ownError(error));
  }
  own.busy = false;
  await loadOwnAi();
}

async function ownCopy(id) {
  const source = $(id);
  if (!source.textContent) return;
  try {
    await navigator.clipboard.writeText(source.textContent);
    $("#am-copied").textContent = "Copied.";
  } catch (_error) {
    window.getSelection?.().selectAllChildren(source);
    $("#am-copied").textContent = "Copying is not available here. The text is selected, so copy it yourself.";
  }
}

function leaveOwnAi() {
  const own = state.own;
  own.on = false;
  own.visit += 1;
  clearTimeout(own.timer);
  ownClearKey();
  ["#am-pass", "#am-switch-pass"].forEach((id) => { $(id).value = ""; });
  $("#am-remove-confirm").hidden = true;
}

function resetOwnAi() {
  leaveOwnAi();
  state.own = freshOwn();
  $("#am-list").replaceChildren();
  $("#am-name").value = "";
  ownSay("");
  ownWarn("");
  $("#am-state").textContent = "Checking.";
  ["#am-address", "#am-problem", "#am-lookups", "#am-locked", "#am-with-lookups-row", "#am-switch-pass-row", "#am-read", "#am-propose", "#am-form"].forEach((id) => { $(id).hidden = true; });
  $("#am-remove-all").hidden = false;
  ["off", "read", "propose"].forEach((mode) => $(`#am-${mode}`).setAttribute("aria-pressed", "false"));
  ownSync();
}

$("#am-form").onsubmit = ownAdd;
["off", "read", "propose"].forEach((mode) => { $(`#am-${mode}`).onclick = () => ownSwitch(mode); });
$("#am-remove-all").onclick = () => { $("#am-remove-confirm").hidden = false; $("#am-remove-yes").focus(); };
$("#am-remove-no").onclick = () => { $("#am-remove-confirm").hidden = true; $("#am-remove-all").focus(); };
$("#am-remove-yes").onclick = () => ownRevoke({ all: true });
$("#am-done").onclick = () => { ownClearKey(); $("#am-title").focus(); };
[["key", "#am-key"], ["read", "#am-read-key"], ["claude", "#am-claude"], ["codex", "#am-codex"]].forEach(([button, source]) => { $(`#am-copy-${button}`).onclick = () => ownCopy(source); });
window.addEventListener("pagehide", () => leaveOwnAi());
// Back from the back/forward cache: nothing typed or shown comes back with the page.
window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  const wasOn = !$("#am-title").closest("[hidden]");
  leaveOwnAi();
  if (wasOn) loadOwnAi();
});

// ---- Allowed heaters.  Names come from Home Assistant: they only ever reach the page as text.
const HEATER_STOPPING = "Stopping. This can take up to a minute.";
const HEATER_WAITING = "It will not run until Home Assistant confirms the device, which VesselStack checks at least every 15 minutes.";
const heaterRunning = () => state.agent.data?.service?.state === "running";
// The request may have reached the write service: no reply, half a reply, or a failure that gives no reason.
const heaterUnsure = (error) => !error.status || (error.status >= 500 && !error.reason);
const HEATER_ALLOW_UNKNOWN = "The boat computer did not answer, so it is not known whether the heater is allowed. Check the list below. If you do not want it allowed, stop allowing it.";
const HEATER_STOP_UNKNOWN = "The boat computer did not answer, so it is not known whether the heater is still allowed. Check the list below, then try again. Check the heater now.";

// Kept until a list read after this one settles it.
function heaterDoubt(id, name, why) {
  state.agent.doubtful.set(id, { name, why, seen: state.agent.data });
}

// Why this page cannot allow a heater, or "".  Said before the form is filled in.
function allowLocked() {
  const data = state.agent.data || {};
  if (!data.allow_secure) return `Allowing a heater needs a secure connection. Use Secure app access, or the Control Panel on the boat computer itself.${easy() ? " Turning on Secure app access switches this boat to strict sign-in." : ""}`;
  if (!data.passphrase_set) return easy() ? "Set a boat code in Settings, under Sign-in, to allow a heater." : "Set a Control Panel passphrase in Settings, under Signed-in devices, to allow a heater.";
  return "";
}

// A result the owner has to act on is an alert; the rest is a status line.
function heaterSay(message, loud = false) {
  $("#ah-status").textContent = loud ? "" : message;
  $("#ah-alert").replaceChildren(...(loud && message ? [h("p", { class: "ac-alarm", text: message })] : []));
}

function heaterEntry(entry, known) {
  const id = entry.entity_id;
  const name = entry.name || id;
  const stop = h("button", { type: "button", text: "Stop allowing", "aria-label": `Stop allowing ${name}` });
  const sure = h("button", { type: "button", class: "primary", text: entry.automation || !known ? "Switch off and stop allowing" : "Stop allowing" });
  const keep = h("button", { type: "button", text: "Keep it allowed" });
  let question = `Boat Chat can no longer propose an automation for ${name}.`;
  if (entry.automation) question = `This switches ${name} off, removes its automation and stops allowing it.`;
  else if (!known) question = `VesselStack cannot tell whether ${name} has an automation. If it has one, this switches the heater off, removes the automation and stops allowing it.`;
  const confirm = h("div", { class: "ac-confirm" }, h("p", { text: question }), h("div", { class: "row" }, sure, keep));
  const show = (asking) => { confirm.hidden = !asking; stop.hidden = asking; };
  show(state.agent.confirming === id);
  stop.onclick = () => { state.agent.confirming = id; show(true); sure.focus?.(); };
  keep.onclick = () => { state.agent.confirming = ""; show(false); stop.focus?.(); };
  sure.onclick = () => stopHeater(id, name);
  const lines = [];
  // Only a switch that was read off may be called off.  With no automation, nothing switches this one off.
  let doing = "";
  if (entry.automation) doing = " VesselStack gives it no permit and, while its write service can reach Home Assistant, tries to switch it off.";
  else if (known) doing = " VesselStack permits no automation to run it. VesselStack is not switching it off.";
  if (entry.doubtful) lines.push("It may still be allowed, or be allowed again after a restart. Stop allowing it to be sure.");
  else if (entry.changed) lines.push(`Home Assistant now reports a different device for this switch. It is no longer allowed.${doing} Check what it powers, then allow it again.`);
  else if (entry.held) lines.push(`Home Assistant did not confirm this is the same device.${doing}`);
  else if (entry.waiting) lines.push(`Allowed, but not confirmed yet. ${HEATER_WAITING}`);
  if (entry.found === false) lines.push("Home Assistant has no switch with this id now. If you renamed it, stop allowing this one and allow the new one.");
  if (entry.device === false) lines.push("Home Assistant reports no device for this switch, so VesselStack cannot tell if its id is later given to something else.");
  const date = entry.allowed && entry.allowed_at ? ` Allowed ${new Date(entry.allowed_at * 1000).toLocaleDateString([], { dateStyle: "medium" })}.` : "";
  const node = h("article", { class: "ac-card" },
    h("p", { text: `${name} (${id}).${date}` }),
    lines.map((line) => h("p", { class: "warn-text", text: line })),
    h("div", { class: "row" }, stop), confirm);
  const sync = () => {
    const blocked = !state.agent.data?.secure || state.agent.busy.has(`heater:${id}`);
    stop.disabled = blocked;
    sure.disabled = blocked;
  };
  return { node, sync, stop, sure, keep };
}

function renderHeaters(data) {
  const agent = state.agent;
  if (["off", "not_installed"].includes(data.service?.state)) {
    closeHeaterForm();
    Object.assign(agent, freshHeaters());
    $("#ah-list").replaceChildren();
    heaterSay("");
    $("#ac-heaters").hidden = true;
    return;
  }
  $("#ac-heaters").hidden = false;
  const fresh = data.heaters;
  if (fresh) agent.hList = fresh;
  const list = agent.hList;
  $("#ah-unavailable").hidden = Boolean(fresh);
  $("#ah-unavailable").textContent = list ? "The list of allowed heaters cannot be read just now. This is the last one read, so it may be out of date." : "The list of allowed heaters cannot be read just now.";
  const allowed = list?.allowed || [];
  const listed = new Set(allowed.map((entry) => entry.entity_id));
  agent.doubtful.forEach((doubt, id) => {
    // An allow that was never answered can still take effect, so only the list showing it settles that one.
    if (listed.has(id) || (fresh?.list === "ok" && doubt.why !== "allowing" && doubt.seen !== data)) agent.doubtful.delete(id);
  });
  const entries = [...allowed, ...[...agent.doubtful].map(([id, doubt]) => ({ entity_id: id, name: doubt.name, doubtful: true }))];
  const known = Boolean(fresh?.automations_known);
  // A rebuilt card is a new node: remember which button had the keyboard.
  const focused = document.activeElement;
  let had = null;
  agent.hEntries.forEach((card, id) => ["stop", "sure", "keep"].forEach((part) => { if (card[part] === focused) had = { id, part }; }));
  const cards = entries.map((entry) => {
    const key = JSON.stringify([entry, known]);
    let card = agent.hEntries.get(entry.entity_id);
    if (!card || card.key !== key) {
      card = heaterEntry(entry, known);
      card.key = key;
      agent.hEntries.set(entry.entity_id, card);
    }
    return card;
  });
  const shown = cards.map((card) => card.node);
  if (!shown.length || agent.hShown.length !== shown.length || shown.some((node, index) => node !== agent.hShown[index])) {
    agent.hShown = shown;
    $("#ah-list").replaceChildren(...shown);
    cards.forEach((card) => card.sync());  // a disabled button cannot take the focus back
    if (had) (entries.some((entry) => entry.entity_id === had.id) ? agent.hEntries.get(had.id)[had.part] : $("#ah-title")).focus?.();
    else if (focused?.isConnected) focused.focus?.();
  }
  $("#ah-empty").hidden = Boolean(entries.length) || !fresh;
  const form = agent.form;
  if (form && fresh && form.sha && fresh.statement_sha256 !== form.sha) {
    heaterStatements(fresh);
    heaterSay("The statements changed. Read them and tick them again.");
  }
}

function heaterSync() {
  const agent = state.agent;
  const locked = allowLocked();
  $("#ah-secure").textContent = locked;
  $("#ah-secure").hidden = !locked;
  $("#ah-add").disabled = Boolean(locked) || !heaterRunning() || !agent.hList;
  agent.hEntries.forEach((card) => card.sync());
  const form = agent.form;
  if (!form) return;
  const choice = form.candidates?.find((item) => item.entity_id === $("#ah-switch").value);
  const existing = $("#ah-existing");
  existing.textContent = !choice ? "" : choice.automation ? `An approved automation for this switch exists: ${choice.automation.name}. It can run again when you allow the heater.`
    : agent.data?.heaters?.automations_known ? "" : "VesselStack cannot tell whether an automation exists for this switch. If one does, it can run again when you allow the heater.";
  const linked = choice?.automation && (agent.data?.proposals || []).find((row) => row.id === choice.automation.id);
  if (linked && (linked.result === "edited" || linked.guard?.guard_note === "edited")) existing.textContent += " It was changed in Home Assistant. Check it there first.";
  existing.hidden = !existing.textContent;
  const why = locked || (!heaterRunning() ? "The write service cannot take that now." : !form.candidates ? "Reading the switches." : !choice ? "Choose a switch."
    : !(form.ticks.length && form.ticks.every((tick) => tick.checked)) ? "Tick all three statements first." : "");
  $("#ah-why").textContent = why;
  $("#ah-why").hidden = !why;
  $("#ah-submit").disabled = Boolean(why) || agent.busy.has("allow");
}

function heaterStatements(from) {
  const form = state.agent.form;
  form.sha = from.statement_sha256;
  form.ticks = from.statements.map((_line, index) => h("input", { type: "checkbox", id: `ah-tick-${index}` }));
  form.ticks.forEach((tick) => { tick.checked = false; tick.onchange = heaterSync; });
  $("#ah-statements").replaceChildren(...from.statements.map((line, index) => h("label", { class: "optcheck ac-attest", for: `ah-tick-${index}` }, form.ticks[index], h("span", { text: line }))));
  $("#ah-notice").textContent = from.notice || "";
}

function closeHeaterForm() {
  if (state.agent.form) state.agent.form.secret.value = "";
  state.agent.form = null;
  $("#ah-form").hidden = true;
  $("#ah-add").hidden = false;
  $("#ah-add").setAttribute("aria-expanded", "false");
  $("#ah-secret").replaceChildren();
}

async function loadHeaterCandidates() {
  const agent = state.agent;
  const form = agent.form;
  try {
    const found = await api("/api/agent/changes/heater-candidates");
    if (agent !== state.agent || form !== agent.form) return;
    form.candidates = found.candidates.filter((item) => !item.allowed);
    $("#ah-switch").replaceChildren(h("option", { value: "", text: form.candidates.length ? "Choose a switch" : "No switch can be chosen" }),
      ...form.candidates.map((item) => h("option", { value: item.entity_id, text: `${item.name} (${item.entity_id})` })));
    $("#ah-switch").value = "";
    $("#ah-truncated").hidden = !found.truncated;
    heaterStatements(found);
  } catch (error) {
    if (agent !== state.agent || form !== agent.form) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    closeHeaterForm();
    heaterSay(error.message, true);
    $("#ah-add").focus();
  }
  heaterSync();
}

function openHeaterForm() {
  if ($("#ah-add").disabled) return null;
  heaterSay("");
  const secretField = passphraseField("ah-pass");
  state.agent.form = { secret: secretField.input, candidates: null, sha: "", ticks: [] };
  $("#ah-secret").replaceChildren(secretField.row);
  ["#ah-switch", "#ah-statements"].forEach((id) => $(id).replaceChildren());
  $("#ah-switch").value = "";
  $("#ah-notice").textContent = "";
  $("#ah-truncated").hidden = true;
  $("#ah-form").hidden = false;
  $("#ah-add").hidden = true;
  $("#ah-add").setAttribute("aria-expanded", "true");
  heaterSync();
  $("#ah-switch").focus();
  return loadHeaterCandidates();
}

async function submitHeater(event) {
  event.preventDefault();
  heaterSync();
  const agent = state.agent;
  const form = agent.form;
  if (!form || $("#ah-submit").disabled) return;
  const choice = form.candidates.find((item) => item.entity_id === $("#ah-switch").value);
  const body = { entity_id: choice.entity_id, name: choice.name, statement_sha256: form.sha, attested: true, confirmation: "ALLOW", passphrase: takeSecret(form.secret) };
  agent.busy.add("allow");
  heaterSay("");
  heaterSync();
  let after = () => $("#ah-title").focus();
  try {
    const result = await api("/api/agent/changes/allow-heater", { method: "POST", body: JSON.stringify(body) });
    if (agent !== state.agent) return;
    closeHeaterForm();
    agent.doubtful.delete(choice.entity_id);
    heaterSay(result.heater?.waiting ? `${result.message} ${HEATER_WAITING}` : result.message);
  } catch (error) {
    if (agent !== state.agent) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    const unsure = heaterUnsure(error);
    heaterSay(unsure ? HEATER_ALLOW_UNKNOWN : error.message, true);
    if (unsure || error.maybeAllowed) {
      heaterDoubt(choice.entity_id, choice.name, unsure || error.reason === "unknown" ? "allowing" : "maybe");
      closeHeaterForm();
      if (agent.data) renderHeaters(agent.data);  // offered even if the list cannot be read again
    } else if (["changed", "hash_mismatch"].includes(error.reason) && agent.form === form) {
      form.candidates = null;
      after = () => { $("#ah-switch").focus(); return loadHeaterCandidates(); };
    } else if (agent.form === form) after = () => form.secret.focus?.();
  }
  await loadAgentChanges();
  agent.busy.delete("allow");
  if (agent !== state.agent) return;
  agentSync();
  await after();
}

async function stopHeater(id, name) {
  const agent = state.agent;
  const key = `heater:${id}`;
  if (agent.busy.has(key)) return;
  agent.busy.add(key);
  heaterSay(HEATER_STOPPING);
  heaterSync();
  try {
    const result = await api("/api/agent/changes/disallow-heater", { method: "POST", body: JSON.stringify({ entity_id: id, confirmation: "STOP" }) });
    if (agent !== state.agent) return;
    agent.doubtful.delete(id);
    if (!result.saved && result.list !== "error") heaterDoubt(id, name, "unsaved");
    heaterSay(result.message, !result.saved || !["none", "removed"].includes(result.outcome));
  } catch (error) {
    if (agent !== state.agent) return;
    if (error.status === 401) { heaterSay(""); requireReauth("Your session ended."); return; }
    const unsure = heaterUnsure(error);
    if ((unsure || error.reason === "unknown") && !agent.doubtful.has(id)) heaterDoubt(id, name, "stopping");
    heaterSay(unsure ? HEATER_STOP_UNKNOWN : error.message, true);
  }
  agent.confirming = "";
  agent.hEntries.delete(id);
  await loadAgentChanges();
  agent.busy.delete(key);
  if (agent !== state.agent) return;
  agentSync();
  $("#ah-title").focus();
}

$("#ah-add").onclick = openHeaterForm;
$("#ah-cancel").onclick = () => { closeHeaterForm(); heaterSync(); $("#ah-add").focus(); };
$("#ah-switch").onchange = () => { state.agent.form?.ticks.forEach((tick) => { tick.checked = false; }); heaterSync(); };
$("#ah-form").onsubmit = submitHeater;

$("#ac-token-form").onsubmit = async (event) => {
  event.preventDefault();
  const token = takeSecret($("#ac-token")).trim();
  if (!token) { agentSay("Paste the token first."); return; }
  await agentPost("token", "token", { token });
};
$("#ac-enable").onclick = () => switchAgentChanges("enable");
$("#ac-propose").onclick = () => switchAgentChanges("enable");
const confirmDisable = (show) => { $("#ac-disable-confirm").hidden = !show; };
$("#ac-disable").onclick = () => { confirmDisable(true); $("#ac-disable-yes").focus(); };
$("#ac-disable-no").onclick = () => { confirmDisable(false); $("#ac-disable").focus(); };
$("#ac-disable-yes").onclick = () => { confirmDisable(false); return switchAgentChanges("disable"); };
$("#ac-check").onclick = () => loadAgentChanges();
$("#ac-restart").onclick = () => agentRestart(state.agent.data?.job?.number);
$("#ac-waiting").onclick = () => { $("#ac-title").focus(); $("#ac-title").scrollIntoView(); };

// ---------------------------------------------------------------- Displays tab
// Pure helpers first (unit-tested), then DOM builders. Every piece of data reaches the page through
// textContent / createTextNode, never innerHTML; colours and sizes go through style.setProperty on
// CSS custom properties, because the page's CSP forbids inline style attributes.

const SVG_NS = "http://www.w3.org/2000/svg";
const DISPLAYS_STALE_MS = 30000;
const LAYOUT_NAMES = { single: "One big value", "grid-2x2": "2 × 2 grid", "status-grid": "Status grid", "tank-bars": "Tank bars", "gauge-arc": "Gauge", electrical: "Electrical" };
const SEVERITIES = [["plain", "Normal"], ["ok", "OK"], ["warn", "Warning"], ["alarm", "Alarm"], ["stale", "No data"]];
const SEVERITY_KEY = { plain: "ok", ok: "ok", warn: "warn", alarm: "alarm", stale: "unknown" };
const PREVIEW_FONT = { grid: 56, single: 96, small: 20, status_lg: 48, status_sm: 30, row: 26 };
const UNCATALOGUED_GROUP = "Uncatalogued";

const freshDisplays = () => ({
  loaded: false, loading: false, error: "", loadedAt: 0, epoch: 0,
  list: [], themes: null, catalog: null, query: "",
  mode: "day", severity: "plain", page: {}, editable: true,
  editing: null, drafts: {}, saving: false, saveErrors: {}, conflict: {}, rowOpts: {}, rowErrors: {}, history: null, restored: false,
  serialPorts: null, reloadedFor: "", applyDialog: null,
});
state.displays = freshDisplays();

function build(namespace, tag, props = {}, kids = []) {
  const node = namespace ? document.createElementNS(namespace, tag) : document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "text") node.textContent = String(value);
    else if (key === "vars") Object.entries(value).forEach(([name, item]) => node.style.setProperty(name, String(item)));
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  [kids].flat(Infinity).forEach((kid) => { if (kid !== undefined && kid !== null && kid !== false) node.append(kid.nodeType ? kid : document.createTextNode(String(kid))); });
  return node;
}
const h = (tag, props, ...kids) => build(null, tag, props, kids);
const sv = (tag, props, ...kids) => build(SVG_NS, tag, props, kids);

function displayName(entry) { return entry?.display?.name || entry?.name || entry?.id || ""; }
function displayId(entry) { return entry?.display?.id || entry?.id || ""; }

// Firmware chip: what is on the screen compared with what the settings say.
function firmwareChip(readiness) {
  const firmware = readiness?.firmware;
  const flash = readiness?.last_flash || null;
  const status = firmware?.status;
  if (flash && flash.ok === false) return { state: "flash-failed", label: "Sending failed", tone: "bad", hint: "Check that your display has power, then try again." };
  // The image on the screen was built from today's settings (even when it is the older, rolled-back build).
  if (flash && flash.matches_settings === true) return { state: "on-screen", label: "Firmware sent", tone: "good", hint: "The last upload matches your saved settings. Check the display for live readings." };
  if (status === "none") return { state: "not-built", label: "Not on the screen yet", tone: "warn", hint: "Choose Apply to screen to prepare and send your settings." };
  if (status === "outdated") return { state: "outdated", label: "Changes not on screen", tone: "warn", hint: "The settings changed after the firmware was built. Press Apply to screen to show them." };
  if (status === "current") {
    if (!flash) return { state: "never-flashed", label: "Not on the screen yet", tone: "warn", hint: "Your settings are ready to send. Choose Apply to screen." };
    if (flash.matches_settings === false || (flash.matches_settings === undefined && flash.built_at_utc !== firmware.built_at_utc)) return { state: "outdated", label: "Changes not on screen", tone: "warn", hint: "A newer build exists than the one that was sent. Press Apply to screen to show it." };
    return { state: "on-screen", label: "Firmware sent", tone: "good", hint: "The last upload matches your saved settings. Check the display for live readings." };
  }
  return { state: "unknown", label: "Unknown", tone: "plain", hint: "The Control Panel could not tell whether the display is up to date." };
}

const formatBytes = (value) => {
  const gb = Number(value) / 1073741824;
  return gb >= 10 ? `${Math.round(gb)} GB` : `${gb.toFixed(1)} GB`;
};

// Checklist of what must be true before a display can be built, flashed and reach the boat data.
// state: ok | todo (needs action) | unknown. `command` is shown as text to run on the boat computer.
function readinessItems(id, readiness) {
  const r = readiness || {};
  const items = [];
  const add = (key, state, label, hint = "", command = "", mono = []) => items.push({ key, state, label, hint, command, mono });
  add("enabled", r.displays_enabled ? "ok" : "todo", r.displays_enabled ? "Display bridge enabled in Settings" : "Boat data is unavailable while the display bridge is off",
    r.displays_enabled ? "" : "Turn on “Enable instrument displays” in Settings, then choose Save and apply.");
  if (r.secrets_readable === false) add("secrets", "unknown", "Display passwords could not be checked", "The Control Panel cannot read the displays secrets file, so the password and Wi-Fi checks below are unknown.");
  add("mqtt", r.secrets_readable === false ? "unknown" : r.mqtt_password_stored ? "ok" : "todo",
    r.mqtt_password_stored ? "This display has its own data password" : "This display has no data password yet",
    r.mqtt_password_stored ? "" : "Create a password, then choose Apply to screen to send it to your display.", r.mqtt_password_stored ? "" : `sudo vesselstackctl display rotate ${id}`);
  add("wifi", r.secrets_readable === false ? "unknown" : r.wifi_stored ? "ok" : "todo",
    r.wifi_stored ? "Wi-Fi details are stored" : "Wi-Fi details are not stored",
    r.wifi_stored ? "" : "The display needs the boat Wi-Fi name and password. They are typed on the boat computer so they never pass through this page.", r.wifi_stored ? "" : "sudo vesselstackctl display wifi");
  const lanBinding = r.data_bind_non_loopback === true;
  const hasSettingsPath = typeof r.settings_path === "string" && r.settings_path.trim();
  const settingsPath = hasSettingsPath ? r.settings_path.trim() : "vesselstack.env";
  const serverHint = typeof r.data_bind_hint === "string" ? r.data_bind_hint.trim() : "";
  const safeHint = serverHint && !/\blan\s+all\b|firewall/i.test(serverHint)
    ? serverHint.replace(/(?<![\w./-])vesselstack\.env\b/gi, () => settingsPath)
    : `On the boat computer, set only MQTT_BIND_ADDRESS in ${settingsPath} to the computer’s IPv4 address on your trusted boat network, then run the installer again.`;
  const networkHint = !serverHint || !hasSettingsPath || safeHint.includes(settingsPath) ? safeHint : `${safeHint} Your settings file is ${settingsPath}.`;
  add("network", lanBinding ? "ok" : "todo", lanBinding ? "MQTT is configured to listen on the network" : "MQTT is configured for this computer only",
    lanBinding ? "Check the screen for live readings after upload." : networkHint, "", [settingsPath, "MQTT_BIND_ADDRESS"]);
  if (r.docker_available === false) add("docker", "todo", "Docker is not available", "Building firmware on this computer needs Docker. You can instead export the project and build it elsewhere.", `sudo vesselstackctl display export ${id} --output FILE`);
  else if (r.docker_available === true) {
    if (r.esphome_image_present === false) add("image", "todo", "The firmware builder is not downloaded yet", "The first build downloads it, which needs an internet connection and a few minutes.");
    const need = r.toolchain_cache_present ? r.min_free_bytes_warm_build : r.min_free_bytes_first_build;
    if (Number.isFinite(r.free_disk_bytes) && Number.isFinite(need) && r.free_disk_bytes < need) add("disk", "todo", "Not enough free disk space for a build", `${formatBytes(r.free_disk_bytes)} free, ${formatBytes(need)} needed.`);
  }
  return items;
}

// What each item on a page is called and where its value comes from.
function itemInfo(show, id) {
  const inst = show?.instruments?.[id];
  if (inst) return { id, kind: "instrument", label: inst.label || id, unit: inst.unit || "", path: inst.path || "", precision: Number.isInteger(inst.precision) ? inst.precision : 0, convert: inst.convert || "" };
  const note = show?.notifications?.[id];
  if (note) return { id, kind: "notification", label: note.label || id, unit: "", path: note.path || "" };
  const ha = show?.ha?.[id];
  if (ha) return { id, kind: "ha", label: ha.label || id, unit: "", path: "" };
  return { id, kind: "missing", label: id, unit: "", path: "" };
}

const liveValueKey = (path, convert) => `${path}\u0000${convert}`;

const liveRowsByPath = (catalog) => {
  const map = new Map();
  for (const row of catalog?.rows || []) {
    if (row.live_state === "live" && row.path) {
      const key = liveValueKey(row.path, row.convert);
      if (!map.has(key)) map.set(key, row);
    }
  }
  return map;
};

// A live number is shown only when the catalog converted it the same way this item does.
function liveValue(info, live) {
  const row = info.kind === "instrument" ? live?.get(liveValueKey(info.path, info.convert)) : null;
  if (!row || row.value === undefined || row.value === null || !Number.isFinite(Number(row.value))) return "…";
  return Number(row.value).toFixed(info.precision);
}

function themeVars(theme, mode, severity) {
  const palette = theme[mode] || theme.day;
  const pair = (theme.sev?.[mode] || theme.sev?.day || {})[SEVERITY_KEY[severity] || "ok"] || [palette.tile, palette.value];
  const gauge = (theme.gauge?.[mode] || theme.gauge?.day || {})[SEVERITY_KEY[severity] || "ok"] || palette.value;
  const plain = severity === "plain";
  const border = mode === "day" ? theme.shape?.tile_border : palette.page_lo;
  const sevPair = plain ? ((theme.sev?.[mode] || theme.sev?.day || {}).ok || pair) : pair;
  return {
    "--pv-page": palette.page_bg, "--pv-tile": plain ? palette.tile : pair[0],
    "--pv-tile-label": plain ? palette.label : pair[1], "--pv-tile-value": plain ? palette.value : pair[1],
    "--pv-sev-bg": sevPair[0], "--pv-sev-fg": sevPair[1], "--pv-label": palette.label, "--pv-value": palette.value,
    "--pv-clock": palette.clock, "--pv-title": palette.title, "--pv-dot-ok": palette.dot_ok, "--pv-dot-bad": palette.dot_bad, "--pv-dot-unknown": palette.dot_unknown,
    "--pv-hi": palette.page_hi, "--pv-lo": palette.page_lo, "--pv-track": palette.track, "--pv-gauge": gauge,
    "--pv-border": (theme.shape?.tile_border_width || 0) > 0 && border ? border : "transparent",
  };
}

// Everything the preview draws, from `show --json` (geometry computed by the server) and the theme palettes.
function previewModel(show, pageIndex, themes, options = {}, live = null) {
  const page = show.display.pages[pageIndex];
  const geometry = show.preview?.[pageIndex];
  if (!page || !geometry) return null;
  const themeId = options.theme || show.theme || "classic";
  const theme = themes?.themes?.[themeId] || themes?.themes?.classic;
  if (!theme) return null;
  const mode = options.mode === "night" ? "night" : "day";
  const severity = SEVERITIES.some(([key]) => key === options.severity) ? options.severity : "plain";
  const infos = page.items.map((id) => itemInfo(show, id));
  const values = infos.map((info) => ({ ...info, value: info.kind === "instrument" ? liveValue(info, live) : "" }));
  const layout = geometry.layout;
  const model = {
    layout, pageIndex, title: page.title, themeId, mode, severity,
    screen: geometry.screen, round: geometry.screen.shape === "round", content: geometry.content, header: geometry.header || null,
    footer: show.board?.ring && show.display.pages.length > 1 ? { y: show.board.ring.footer_y, pages: show.display.pages.length } : null,
    vars: themeVars(theme, mode, severity), borderWidth: theme.shape?.tile_border_width || 0, radius: theme.shape?.tile_radius || 0,
    arc: geometry.arc || null, textBox: geometry.text_box || null, cells: [], rows: [], empty: infos.length === 0,
  };
  if (layout === "electrical") {
    const slots = show.layouts?.electrical?.slots || [];
    model.rows = values.map((item, index) => ({ ...item, role: slots[index]?.role || "" }));
    return model;
  }
  const statusFont = geometry.status_font && /lg/.test(geometry.status_font) ? PREVIEW_FONT.status_lg : PREVIEW_FONT.status_sm;
  model.cells = (geometry.cells || []).map((box, index) => {
    const item = values[index] || { label: "", value: "", unit: "", kind: "missing" };
    const kind = layout === "status-grid" ? "status" : layout === "tank-bars" ? "bar" : layout === "gauge-arc" ? "gauge" : "tile";
    const size = kind === "status" ? statusFont : layout === "single" ? PREVIEW_FONT.single : PREVIEW_FONT.grid;
    return { ...item, box, cellKind: kind, valueSize: size, labelSize: PREVIEW_FONT.small };
  });
  return model;
}

// Fit a label into a width using the average width of a condensed face (about half an em per letter).
const fitFont = (text, size, width) => Math.max(10, Math.min(size, Math.floor(width / Math.max(1, String(text).length * 0.5))));

function arcPath(box, width, start, sweep, fraction) {
  const radius = (box.width - width) / 2;
  const cx = box.x + box.width / 2;
  const cy = box.y + box.height / 2;
  const point = (degrees) => [cx + radius * Math.cos(degrees * Math.PI / 180), cy + radius * Math.sin(degrees * Math.PI / 180)];
  const span = sweep * fraction;
  const [x1, y1] = point(start);
  const [x2, y2] = point(start + span);
  return `M ${x1.toFixed(1)} ${y1.toFixed(1)} A ${radius} ${radius} 0 ${span > 180 ? 1 : 0} 1 ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

let previewSerial = 0;
function previewSvg(model) {
  const { screen } = model;
  const clip = `pv-clip-${++previewSerial}`;
  const text = (props, content) => sv("text", { "text-anchor": "middle", ...props }, content);
  const body = [];
  body.push(sv("rect", { class: "pv-page", x: 0, y: 0, width: screen.width, height: screen.height }));
  const c = model.content;
  body.push(sv("rect", { class: "pv-safe", x: c.x, y: c.y, width: c.width, height: c.height }));
  if (model.header) {
    const hd = model.header;
    body.push(sv("circle", { class: "pv-dot ok", cx: screen.width / 2 - 62, cy: hd.y + hd.height / 2, r: 6 }));
    body.push(text({ class: "pv-clock", x: screen.width / 2 + 6, y: hd.y + hd.height / 2 + 9, "font-size": 28 }, "12:00"));
  }
  const tile = (box, cls) => sv("rect", { class: cls, x: box.x, y: box.y, width: box.width, height: box.height, rx: model.radius, ry: model.radius, "stroke-width": model.borderWidth });
  model.cells.forEach((cell) => {
    const { box } = cell;
    const cx = box.x + box.width / 2;
    if (cell.cellKind === "status") {
      body.push(tile(box, "pv-sev"));
      const size = fitFont(cell.label, cell.valueSize, box.width - 8);
      body.push(text({ class: "pv-sev-text", x: cx, y: box.y + box.height / 2 + size / 3, "font-size": size }, cell.label));
    } else if (cell.cellKind === "bar") {
      body.push(sv("rect", { class: "pv-track", x: box.x, y: box.y, width: box.width, height: box.height, rx: 8, ry: 8 }));
      const fill = box.height * 0.6;
      body.push(sv("rect", { class: "pv-gauge", x: box.x, y: box.y + box.height - fill, width: box.width, height: fill, rx: 8, ry: 8 }));
      body.push(text({ class: "pv-label", x: cx, y: box.y - 10, "font-size": fitFont(cell.label, PREVIEW_FONT.small, box.width + 40) }, cell.label));
      body.push(text({ class: "pv-value", x: cx, y: box.y + box.height + 30, "font-size": fitFont(cell.value, 28, box.width + 40) }, cell.value));
    } else if (cell.cellKind === "gauge") {
      body.push(text({ class: "pv-label", x: cx, y: box.y + box.height * 0.22, "font-size": cell.labelSize }, cell.label));
      body.push(text({ class: "pv-value", x: cx, y: box.y + box.height * 0.62, "font-size": fitFont(cell.value, cell.valueSize, box.width) }, cell.value));
      body.push(text({ class: "pv-label", x: cx, y: box.y + box.height * 0.86, "font-size": cell.labelSize }, cell.unit));
    } else {
      body.push(tile(box, "pv-tile"));
      body.push(text({ class: "pv-tile-label", x: cx, y: box.y + box.height * 0.26, "font-size": fitFont(cell.label, cell.labelSize, box.width - 10) }, cell.label));
      body.push(text({ class: "pv-tile-value", x: cx, y: box.y + box.height * 0.64, "font-size": fitFont(cell.value, cell.valueSize, box.width - 10) }, cell.value));
      body.push(text({ class: "pv-tile-label", x: cx, y: box.y + box.height * 0.86, "font-size": cell.labelSize }, cell.unit));
    }
  });
  if (model.arc) {
    const arc = model.arc;
    body.push(sv("path", { class: "pv-arc-track", d: arcPath(arc.box, arc.width, arc.start_angle, arc.sweep, 1), "stroke-width": arc.width }));
    body.push(sv("path", { class: "pv-arc-fill", d: arcPath(arc.box, arc.width, arc.start_angle, arc.sweep, 0.65), "stroke-width": arc.width }));
  }
  if (model.layout === "electrical" && model.textBox) {
    const box = model.textBox;
    const step = Math.min(64, box.height / Math.max(1, model.rows.length));
    const top = box.y + (box.height - step * model.rows.length) / 2;
    model.rows.forEach((row, index) => {
      const y = top + step * index + step * 0.66;
      body.push(sv("text", { class: "pv-label", x: box.x + 6, y, "font-size": PREVIEW_FONT.small }, row.label));
      body.push(sv("text", { class: "pv-value", x: box.x + box.width - 6, y, "text-anchor": "end", "font-size": PREVIEW_FONT.row }, row.kind === "instrument" ? `${row.value} ${row.unit}`.trim() : ""));
    });
  }
  if (model.footer) {
    const { pages, y } = model.footer;
    for (let index = 0; index < pages; index += 1) body.push(sv("circle", { class: index === model.pageIndex ? "pv-pagedot hi" : "pv-pagedot", cx: screen.width / 2 + (index - (pages - 1) / 2) * 22, cy: y + 14, r: 5 }));
  }
  const defs = model.round ? [sv("clipPath", { id: clip }, sv("circle", { cx: screen.width / 2, cy: screen.height / 2, r: screen.width / 2 }))] : [];
  const group = sv("g", model.round ? { "clip-path": `url(#${clip})` } : {}, body);
  return sv("svg", { class: "pv-svg", viewBox: `0 0 ${screen.width} ${screen.height}`, role: "img", "aria-label": `Approximate preview of page ${model.pageIndex + 1}, ${model.title}, ${LAYOUT_NAMES[model.layout] || model.layout}` }, defs, group);
}

// ---- data list badges and search ------------------------------------------------------------

function rowBadges(row, nameOf = (id) => id) {
  const badges = [];
  if (row.live_state === "live") badges.push({ key: "live", text: "Live", tone: "good" });
  else if (row.live_state === "no_live_data") badges.push({ key: "nolive", text: "No live data", tone: "plain" });
  if (row.group === UNCATALOGUED_GROUP || String(row.row_id || "").startsWith("unc:")) badges.push({ key: "uncatalogued", text: "Uncatalogued", tone: "warn" });
  if (Array.isArray(row.used_on) && row.used_on.length) badges.push({ key: "used", text: `Used on ${row.used_on.map(nameOf).join(", ")}`, tone: "sea" });
  return badges;
}

function rowValueText(row) {
  if (row.live_state !== "live" || row.value === undefined || row.value === null) return "";
  return `${row.value}${row.unit ? ` ${row.unit}` : ""}`;
}

function filterCatalogRows(rows, query) {
  const needle = String(query || "").trim().toLowerCase();
  if (!needle) return rows.slice();
  return rows.filter((row) => [row.label, row.group, row.path, row.id_stem].some((value) => String(value || "").toLowerCase().includes(needle)));
}

function groupCatalogRows(rows, groups) {
  const byGroup = new Map();
  rows.forEach((row) => { if (!byGroup.has(row.group)) byGroup.set(row.group, []); byGroup.get(row.group).push(row); });
  const order = [...(groups || []), ...byGroup.keys()].filter((name, index, all) => all.indexOf(name) === index && byGroup.has(name));
  return order.map((name) => ({ name, rows: byGroup.get(name) }));
}

// ---- DOM: cards -------------------------------------------------------------------------------

function themeSwatches(entry, themes, draft = null) {
  const current = draft ? draft.theme : (entry.theme || "classic");
  const ids = (entry.themes || []).map((item) => item.id);
  return h("div", { class: "swatches", role: "group", "aria-label": `Colour theme for ${displayName(entry)}` }, ids.map((id) => {
    const theme = themes?.themes?.[id];
    const description = (entry.themes.find((item) => item.id === id) || {}).description || "";
    const label = id === "high-contrast" ? "High contrast" : id.charAt(0).toUpperCase() + id.slice(1);
    const isCurrent = id === current;
    const day = theme?.day || {};
    return h("button", {
      type: "button", class: `swatch${isCurrent ? " current" : ""}`, "data-theme-id": id, "data-display": displayId(entry),
      "aria-pressed": String(isCurrent), "aria-label": `${label} theme${isCurrent ? ", current" : ""}. ${description}`, disabled: !draft, title: description, "data-act": "theme", "data-theme-pick": id, "data-focus": `theme-${id}`,
      vars: { "--sw-page": day.page_bg || "#000", "--sw-tile": day.tile || "#222", "--sw-value": day.value || "#fff", "--sw-label": day.label || "#aaa" },
    }, h("span", { class: "sw-chip", "aria-hidden": "true" }, h("span", { class: "sw-tile" }, h("i", { class: "sw-v" }), h("i", { class: "sw-l" }))), h("span", { class: "sw-name", text: label }), isCurrent ? h("span", { class: "sw-now", text: "Current" }) : null);
  }));
}

function checklist(entry) {
  const id = displayId(entry);
  const items = readinessItems(id, entry.readiness);
  const mark = { ok: "✓", todo: "!", unknown: "?" };
  const renderHint = (text, values) => {
    const escaped = (values || []).filter(Boolean).map((value) => String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const parts = escaped.length ? text.split(new RegExp(`(${escaped.join("|")})`)) : [text];
    return parts.map((part, index) => index % 2 ? h("span", { class: "mono", text: part }) : part);
  };
  return h("ul", { class: "checks" }, items.map((item) => h("li", { class: `check ${item.state}` },
    h("span", { class: "mark", "aria-hidden": "true", text: mark[item.state] }),
    h("div", {}, h("strong", { text: item.label }), h("span", { class: "sr", text: item.state === "ok" ? " (done)" : item.state === "todo" ? " (needs attention)" : " (unknown)" }),
      item.hint ? h("p", { class: "small" }, renderHint(item.hint, item.mono)) : null,
      item.command ? h("code", { text: item.command }) : null))));
}

function pageList(entry) {
  const id = displayId(entry);
  const selected = state.displays.page[id] || 0;
  return h("ol", { class: "pages" }, entry.display.pages.map((page, index) => h("li", {},
    h("button", { type: "button", class: `pagebtn${index === selected ? " on" : ""}`, "data-preview-page": String(index), "data-display": id, "aria-pressed": String(index === selected) },
      h("strong", { text: page.title }), h("span", { class: "layout", text: LAYOUT_NAMES[page.layout] || page.layout }),
      h("span", { class: "items", text: page.items.map((item) => itemInfo(entry, item).label).join(" · ") })))));
}

function previewBlock(entry) {
  const id = displayId(entry);
  const d = state.displays;
  const draft = d.editing === id ? d.drafts[id] : null;
  const show = draftShow(entry, draft);
  const index = Math.max(0, Math.min(d.page[id] || 0, show.display.pages.length - 1));
  const model = previewModel(show, index, d.themes, { mode: d.mode, severity: d.severity, theme: draft ? draft.theme : undefined }, liveRowsByPath(d.catalog));
  const wrap = h("div", { class: "preview-wrap", "data-preview": id, tabindex: "-1", "data-focus": `preview-${id}` });
  if (!model) { wrap.append(h("p", { class: "small muted", text: "No preview is available for this page." })); return wrap; }
  const frame = h("div", { class: `preview-frame${model.round ? " round" : ""}`, vars: model.vars }, previewSvg(model));
  const page = draft?.pages?.[index] || show.display.pages[index];
  const capacity = entry.layouts?.[page?.layout]?.capacity;
  const overflow = Number.isFinite(capacity) && page.items.length > capacity;
  wrap.append(frame);
  if (overflow) wrap.append(h("p", { class: "small warn-text", role: "status", text: `Preview shows the first ${capacity} of ${page.items.length} values. Remove the extras or choose a layout that holds all ${page.items.length} values before saving.` }));
  wrap.append(h("p", { class: "small muted", text: "Approximate preview. The display itself is the final word on spacing and fonts." }));
  return wrap;
}

function previewControls() {
  const d = state.displays;
  return h("div", { class: "pvctl" },
    h("div", { class: "seg", role: "group", "aria-label": "Preview time of day" }, [["day", "Day"], ["night", "Night"]].map(([key, text]) => h("button", { type: "button", "data-preview-mode": key, "aria-pressed": String(d.mode === key), text }))),
    h("div", { class: "seg", role: "group", "aria-label": "Preview colour for values" }, SEVERITIES.map(([key, text]) => h("button", { type: "button", "data-preview-severity": key, "aria-pressed": String(d.severity === key), text }))));
}

function displayCard(entry) {
  const id = displayId(entry);
  const d = state.displays;
  if (entry.error) {
    return h("article", { class: "card dcard", "aria-labelledby": `dc-${id}` }, h("h3", { id: `dc-${id}`, text: displayName(entry) }), h("p", { class: "mono small", text: id }),
      h("p", { class: "small warn-text", role: "alert", text: `This display could not be read: ${entry.error}` }));
  }
  const chip = firmwareChip(entry.readiness);
  const editing = d.editing === id;
  const draft = editing ? d.drafts[id] : null;
  const themeName = themeLabel(draft ? draft.theme : entry.theme);
  const otherEditing = d.editing && d.editing !== id && displaysDirty();
  const applyBlocked = applyBlock(entry);
  const busy = state.operationRunning || d.saving;
  const rollbackOk = entry.readiness?.firmware?.rollback_possible === true;
  const dataBlocked = entry.readiness?.displays_enabled === false || entry.readiness?.data_bind_non_loopback === false;
  const fields = [
    h("h4", { text: "Colour theme" }), themeSwatches(entry, d.themes, draft),
    h("h4", { text: "Pages" }), draft ? pageEditor(entry, draft) : pageList(entry),
  ];
  return h("article", { class: `card dcard${editing ? " editing" : ""}`, "aria-labelledby": `dc-${id}` },
    h("header", { class: "dhead" },
      h("div", {}, h("h3", { id: `dc-${id}`, text: entry.display.name }), h("p", { class: "small muted" }, h("span", { class: "mono", text: id }), ` · ${entry.board?.name || entry.display.board} · ${themeName} theme`)),
      h("span", { class: `chip ${chip.tone}`, "data-chip": chip.state, title: chip.hint, text: chip.label })),
    h("div", { class: "dbody" },
      h("div", { class: "dpreview" }, previewControls(), previewBlock(entry)),
      h("div", { class: "dinfo" },
        editing ? h("fieldset", { class: "display-edit-fields", disabled: d.saving, "aria-label": "Theme and pages" }, fields) : fields,
        editing ? editNotes(entry) : null,
        editing ? saveBar(entry, draft) : h("div", { class: "savebar" },
          h("button", { type: "button", "data-act": "edit", "data-display": id, disabled: Boolean(otherEditing) || d.saving, title: otherEditing ? "Save or discard the changes on the other display first." : null, text: "Edit theme and pages" }),
          h("button", { type: "button", class: chip.state === "on-screen" ? "" : "primary", "data-act": "apply", "data-display": id, disabled: Boolean(applyBlocked) || busy, title: busy ? "Another operation is running." : applyBlocked ? applyBlocked.reason : null, text: "Apply to screen" }),
          rollbackOk ? h("button", { type: "button", "data-act": "rollback", "data-display": id, disabled: busy, text: "Put previous firmware back" }) : null,
          applyBlocked ? h("span", { class: "small muted", text: applyBlocked.reason }) : null,
          applyBlocked?.command ? h("code", { text: applyBlocked.command }) : null),
        !editing && !rollbackOk && entry.readiness?.firmware?.has_previous ? h("p", { class: "small muted", text: "The previous firmware can be put back only when the settings match the ones it was built from: restore that older saved copy under History first, then the button appears here." }) : null,
        deployPanel(entry),
        editing ? null : h("details", { class: "dgroup", open: dataBlocked }, h("summary", { text: "Upload and live data checks" }), checklist(entry)))));
}

function renderDisplays() {
  const d = state.displays;
  $("#displays-refresh").disabled = d.loading;
  const root = $("#displays-root");
  root.textContent = "";
  if (d.error) {
    $("#displays-status").textContent = "";
    $("#displays-status").append(h("div", { class: "banner fail" }, h("span", { class: "icon", "aria-hidden": "true", text: "!" }), h("div", { class: "msg", text: d.error })));
  } else {
    $("#displays-status").textContent = "";
    if (d.loading) $("#displays-status").append(h("span", { text: "Loading displays…" }));
  }
  if (d.loaded && !d.error && !d.list.length) {
    root.append(h("div", { class: "card flat empty" }, h("h2", { text: "No displays yet" }), h("p", { text: "Add your first display from the boat computer, then come back here to see its pages and preview." }), h("p", { text: "Use the validated first-display command below." })));
  }
  d.list.forEach((entry) => root.append(displayCard(entry)));
  $("#displays-updated").textContent = d.loadedAt ? `Updated ${new Date(d.loadedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "";
}

function rerenderPreviews() {
  state.displays.list.forEach((entry) => {
    if (entry.error) return;
    const old = $$(`[data-preview="${displayId(entry)}"]`)[0];
    if (old) old.replaceWith(previewBlock(entry));
  });
  $$("[data-preview-mode]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.previewMode === state.displays.mode)));
  $$("[data-preview-severity]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.previewSeverity === state.displays.severity)));
}

function renderDataBrowser() {
  const d = state.displays;
  const root = $("#catalog-root");
  root.textContent = "";
  $("#display-data").hidden = Boolean(d.editing);
  $("#display-history").hidden = Boolean(d.editing);
  const catalog = d.catalog;
  const note = $("#catalog-note");
  if (!catalog) { note.textContent = d.loading ? "Loading…" : "The data list is not available yet."; return; }
  const live = catalog.live || {};
  note.textContent = live.requested && live.ok ? "Values marked Live are being received from Signal K right now." : live.requested ? `Live values are unavailable${live.error ? ` (${live.error})` : ""}. The list shows common values without live data.` : "Live values were not requested.";
  if (!d.editing) renderCatalogRows(root);
}

function renderCatalogRows(root, addCtl = null) {
  const d = state.displays;
  const catalog = d.catalog;
  root.textContent = "";
  if (!catalog) { root.append(h("p", { class: "small muted", text: "Available data could not be loaded. Use Refresh to try again." })); return; }
  const names = new Map(d.list.map((entry) => [displayId(entry), displayName(entry)]));
  const nameOf = (id) => names.get(id) || id;
  const query = addCtl ? addCtl.draft.query : d.query;
  const rows = filterCatalogRows(catalog.rows || [], query);
  if (!rows.length) { root.append(h("p", { class: "muted", text: query ? "Nothing matches that search." : "No data is listed." })); return; }
  groupCatalogRows(rows, catalog.groups).forEach((group, index) => {
    const details = h("details", { class: "dgroup", open: Boolean(query) || index === 0 }, h("summary", {}, h("strong", { text: group.name }), h("span", { class: "n", text: ` ${group.rows.length}` })));
    details.append(h("ul", { class: "drows" }, group.rows.map((row) => {
      const value = rowValueText(row);
      return h("li", { class: "drow" },
        h("div", { class: "dmain" }, h("strong", { text: row.label }), h("span", { class: "mono small muted", text: row.path })),
        h("div", { class: "dside" }, value ? h("span", { class: "dvalue", text: value }) : null, rowBadges(row, nameOf).map((badge) => h("span", { class: `chip ${badge.tone}`, "data-badge": badge.key, text: badge.text }))),
        addCtl ? rowAddControls(addCtl.entry, addCtl.draft, row) : null);
    })));
    root.append(details);
  });
}

async function loadDisplays(force = false) {
  const d = state.displays;
  if (!signedIn() || (d.loading && !force)) return;
  if (!force && d.loaded && Date.now() - d.loadedAt < DISPLAYS_STALE_MS) return;
  const session = state.session;
  const epoch = ++d.epoch;
  d.loading = true;
  renderDisplays();
  try {
    const [list, themes, catalog] = await Promise.all([api("/api/displays"), api("/api/displays/themes"), api("/api/displays/catalog?live=1").catch((error) => ({ error }))]);
    if (session !== state.session || epoch !== d.epoch) return;
    d.list = list.displays || [];
    d.themes = themes;
    d.catalog = catalog.error ? null : catalog;
    d.error = "";
    d.loaded = true;
    d.loadedAt = Date.now();
    if (catalog.error) d.error = `The data list could not be loaded: ${catalog.error.message}`;
  } catch (error) {
    if (session !== state.session || epoch !== d.epoch) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    d.error = `Couldn't load the displays: ${error.message}`;
  } finally {
    if (session === state.session && epoch === d.epoch) { d.loading = false; renderDisplays(); renderDataBrowser(); }
  }
}

function resetDisplays() {
  state.displays = freshDisplays();
  $("#displays-refresh").disabled = false;
  $("#displays-root").textContent = "";
  $("#displays-status").textContent = "";
  $("#catalog-root").textContent = "";
  $("#catalog-note").textContent = "";
  $("#displays-updated").textContent = "";
  $("#history-root").textContent = "";
}

// ---------------------------------------------------------------- Displays: editing, saving and applying
// A draft is a private copy of one display's theme and pages. Nothing leaves the browser until Save
// (POST /api/displays/save); nothing reaches the screen until Apply to screen (POST /api/displays/deploy).

const MAX_PAGES = 8;
const PAGE_TITLE_MAX = 16;
const HOST_LABEL_RE = /^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
const RESERVED_HOSTS = ["bootsel", "mqtt", "mqttip"];
const FIXED_GEOMETRY_LAYOUTS = ["single", "grid-2x2", "gauge-arc", "electrical"];
const UPLOAD_LABEL_RE = /^display (deploy|rollback) (.+)$/;
const DEPLOY_STEPS = [["render", "Preparing"], ["compile", "Building the firmware"], ["upload", "Sending it to the screen"], ["done", "Done"]];
const ROLLBACK_STEPS = [["upload", "Sending it to the screen"], ["done", "Done"]];
const jsonClone = (value) => JSON.parse(JSON.stringify(value));
const savedPages = (entry) => entry.display.pages.map((page) => ({ title: page.title, layout: page.layout, items: [...page.items] }));
const themeLabel = (id) => (id === "high-contrast" ? "High contrast" : String(id || "classic").replace(/^./, (ch) => ch.toUpperCase()));

function newDraft(entry) {
  const theme = entry.theme || "classic";
  const pages = savedPages(entry);
  return { revision: entry.revision, baseTheme: theme, basePages: JSON.stringify(pages), theme, pages,
    newInstruments: {}, newNotifications: {}, selected: 0, query: "", pickerOpen: false };
}

function draftDirty(entry, draft) {
  if (!draft) return false;
  if (draft.theme !== (draft.baseTheme ?? entry.theme ?? "classic")) return true;
  if (Object.keys(draft.newInstruments).length || Object.keys(draft.newNotifications).length) return true;
  return JSON.stringify(draft.pages) !== (draft.basePages ?? JSON.stringify(savedPages(entry)));
}

function displaysDirty() {
  const d = state.displays;
  return Boolean(d.editing) && draftDirty(d.list.find((entry) => displayId(entry) === d.editing), d.drafts[d.editing]);
}

function titleProblem(title) {
  const text = String(title ?? "");
  if (!text.trim()) return "Give the page a name.";
  if ([...text.trim()].length > PAGE_TITLE_MAX) return `Use at most ${PAGE_TITLE_MAX} characters.`;
  if (/[\u0000-\u001f\u007f]/.test(text)) return "Use letters, numbers and ordinary symbols only.";
  return "";
}

const layoutChoices = (entry) => (entry.board?.layouts || Object.keys(entry.layouts || {})).filter((name) => entry.layouts?.[name]);

// What is wrong with the draft; the server is the final judge, this only keeps obvious mistakes from being sent.
function draftProblems(entry, draft) {
  const problems = [];
  const knownInstrument = (id) => ({ ...(entry.instruments || {}), ...draft.newInstruments })[id];
  draft.pages.forEach((page, index) => {
    const name = `Page ${index + 1}`;
    const title = titleProblem(page.title);
    if (title) problems.push({ page: index, text: `${name}: ${title}` });
    const spec = entry.layouts?.[page.layout];
    if (!spec) { problems.push({ page: index, text: `${name}: this display cannot show the ${page.layout} layout.` }); return; }
    if (page.items.length > spec.capacity) problems.push({ page: index, text: `${name}: the ${LAYOUT_NAMES[page.layout] || page.layout} layout holds ${spec.capacity}, but it has ${page.items.length}. Remove some or pick another layout.` });
    if (page.items.length < (spec.min_items || 1)) problems.push({ page: index, text: `${name}: add at least ${spec.min_items || 1} value${(spec.min_items || 1) === 1 ? "" : "s"}.` });
    page.items.forEach((id) => {
      const info = itemInfo({ ...entry, instruments: { ...(entry.instruments || {}), ...draft.newInstruments }, notifications: { ...(entry.notifications || {}), ...draft.newNotifications } }, id);
      if (!spec.slots && info.kind !== "missing" && !(spec.types || []).includes(info.kind)) problems.push({ page: index, text: `${name}: “${info.label}” cannot be shown on a ${LAYOUT_NAMES[page.layout] || page.layout} page.` });
      if (spec.needs_range && info.kind === "instrument") {
        const inst = knownInstrument(id);
        if (!Number.isFinite(inst?.min) || !Number.isFinite(inst?.max)) problems.push({ page: index, text: `${name}: “${info.label}” needs a minimum and maximum for this layout.` });
      }
    });
  });
  if (draft.pages.length < 1) problems.push({ page: null, text: "A display needs at least one page." });
  if (draft.pages.length > MAX_PAGES) problems.push({ page: null, text: `A display can have at most ${MAX_PAGES} pages.` });
  return problems;
}

function takenIds(entry, draft) {
  return new Set([...Object.keys(entry.instruments || {}), ...Object.keys(entry.notifications || {}), ...Object.keys(entry.ha || {}),
    ...Object.keys(draft.newInstruments), ...Object.keys(draft.newNotifications)]);
}

function uniqueId(stem, taken) {
  const base = (/^[a-z]/.test(stem) ? stem : `x${stem}`).slice(0, 28) || "item";
  let id = base;
  for (let n = 2; taken.has(id); n += 1) id = `${base}_${n}`;
  return id;
}

// The item a catalog row stands for on this display: already configured, already added in this draft, or new.
function existingItemFor(entry, draft, row) {
  if (row.configured_as) return row.configured_as;
  const block = row.kind === "notification" ? draft.newNotifications : draft.newInstruments;
  const match = Object.entries(block).find(([, def]) => def.path === row.path && (row.kind === "notification" || def.convert === row.convert));
  return match ? match[0] : null;
}

// Can this catalog row go on the selected page of the draft? {ok, reason}; the reason is shown next to the disabled button.
function addCheck(entry, draft, row) {
  const page = draft?.pages[draft.selected];
  if (!page) return { ok: false, reason: "Choose a page first." };
  const spec = entry.layouts?.[page.layout];
  const layoutName = LAYOUT_NAMES[page.layout] || page.layout;
  if (!spec) return { ok: false, reason: `This display cannot show the ${layoutName} layout.` };
  if (!(row.layouts || []).includes(page.layout)) {
    const needsRange = row.kind === "instrument" && spec.needs_range && !Number.isFinite(row.min);
    return { ok: false, reason: needsRange ? `A ${layoutName} page needs a minimum and maximum, which this value does not have.` : `Cannot be shown on a ${layoutName} page.` };
  }
  if (page.items.length >= spec.capacity) return { ok: false, reason: `This page is full (${spec.capacity} value${spec.capacity === 1 ? "" : "s"}).` };
  const existing = existingItemFor(entry, draft, row);
  if (existing && page.items.includes(existing)) return { ok: false, reason: "Already on this page." };
  if (spec.slots) {
    const slot = spec.slots[page.items.length];
    if (!slot) return { ok: false, reason: "All slots on this page are filled." };
    if (row.kind === "instrument") {
      if (!(row.roles || []).includes(slot.role)) return { ok: false, reason: `The next slot is “${slot.role}”; this value does not fit it.` };
      if ((slot.needs || []).includes("min_max") && !(Number.isFinite(row.min) && Number.isFinite(row.max))) return { ok: false, reason: `The “${slot.role}” slot needs a value with a minimum and maximum.` };
    } else if (!(slot.types || []).includes(row.kind)) return { ok: false, reason: `The next slot is “${slot.role}”; only ${(slot.types || []).join(" or ")} values fit it.` };
  }
  return { ok: true, reason: "" };
}

// Add a catalog row to the selected page. {ok:true, id} or {ok:false, error}. Thresholds and alarms are added only when opts.alarm is set.
function addRowToDraft(entry, draft, row, opts = {}) {
  const check = addCheck(entry, draft, row);
  if (!check.ok) return { ok: false, error: check.reason };
  const page = draft.pages[draft.selected];
  if (row.template && !row.configured_as && (!row.instance || opts.instance !== row.instance)) {
    return { ok: false, error: "Choose the suggested Signal K source." };
  }
  let id = existingItemFor(entry, draft, row);
  if (!id) {
    if (!row.definition) return { ok: false, error: "This value cannot be added." };
    const def = jsonClone(row.definition);
    const stem = row.proposed_id || row.id_stem || "item";
    // Counting in the alarm banner is opt-in: never inherit it from the catalog definition.
    if (row.kind === "notification") def.alarm = Boolean(opts.alarm);
    else if (opts.alarm && row.suggested_thresholds) def.thresholds = jsonClone(row.suggested_thresholds);
    id = uniqueId(stem, takenIds(entry, draft));
    (row.kind === "notification" ? draft.newNotifications : draft.newInstruments)[id] = def;
  }
  page.items.push(id);
  return { ok: true, id };
}

function pruneDraft(draft) {
  const used = new Set(draft.pages.flatMap((page) => page.items));
  [draft.newInstruments, draft.newNotifications].forEach((block) => Object.keys(block).forEach((id) => { if (!used.has(id)) delete block[id]; }));
}

function moveWithin(list, index, step) {
  const target = index + step;
  if (target < 0 || target >= list.length) return false;
  [list[index], list[target]] = [list[target], list[index]];
  return true;
}

function removeItem(draft, pageIndex, itemIndex) {
  draft.pages[pageIndex].items.splice(itemIndex, 1);
  pruneDraft(draft);
}

function addPage(entry, draft) {
  if (draft.pages.length >= MAX_PAGES) return false;
  const layout = layoutChoices(entry).includes("grid-2x2") ? "grid-2x2" : layoutChoices(entry)[0];
  draft.pages.push({ title: `Page ${draft.pages.length + 1}`, layout, items: [] });
  draft.selected = draft.pages.length - 1;
  return true;
}

function removePage(draft, index) {
  if (draft.pages.length <= 1) return false;
  draft.pages.splice(index, 1);
  draft.selected = Math.min(draft.selected, draft.pages.length - 1);
  pruneDraft(draft);
  return true;
}

// The request body of POST /api/displays/save.
function savePayload(entry, draft) {
  const body = { id: displayId(entry), revision: draft.revision ?? entry.revision, pages: draft.pages.map((page) => ({ title: page.title.trim(), layout: page.layout, items: [...page.items] })) };
  if (draft.theme !== (draft.baseTheme ?? entry.theme ?? "classic")) body.theme = draft.theme;
  if (Object.keys(draft.newInstruments).length) body.new_instruments = jsonClone(draft.newInstruments);
  if (Object.keys(draft.newNotifications).length) body.new_notifications = jsonClone(draft.newNotifications);
  return body;
}

// The display as the draft would make it, for the preview. Authoritative geometry is available
// for every supported layout and count up to capacity; overflow is projected only for preview.
function geometryFor(entry, page, index) {
  // Newer servers provide geometry for every supported layout and item count,
  // so an unsaved layout change can still be previewed accurately. Keep the
  // saved-page fallback below for older panel payloads.
  const layoutGeometry = entry.preview_layouts?.[page.layout];
  const capacity = entry.layouts?.[page.layout]?.capacity;
  if (layoutGeometry) {
    const count = Number.isFinite(capacity) ? Math.min(page.items.length, capacity) : page.items.length;
    const draftGeometry = layoutGeometry[count];
    if (draftGeometry) return draftGeometry;
  }
  const saved = entry.display.pages[index];
  const geometry = entry.preview || [];
  if (saved && geometry[index] && saved.layout === page.layout && saved.items.length === page.items.length) return geometry[index];
  const match = entry.display.pages.findIndex((other, i) => geometry[i] && other.layout === page.layout && (FIXED_GEOMETRY_LAYOUTS.includes(page.layout) || other.items.length === page.items.length));
  return match >= 0 ? geometry[match] : null;
}

function draftShow(entry, draft) {
  if (!draft) return entry;
  const pages = draft.pages.map((page) => {
    const capacity = entry.layouts?.[page.layout]?.capacity;
    return Number.isFinite(capacity) && page.items.length > capacity ? { ...page, items: page.items.slice(0, capacity) } : page;
  });
  return { ...entry, theme: draft.theme, display: { ...entry.display, pages },
    instruments: { ...(entry.instruments || {}), ...draft.newInstruments }, notifications: { ...(entry.notifications || {}), ...draft.newNotifications },
    preview: draft.pages.map((page, index) => geometryFor(entry, page, index)) };
}

// ---- apply (deploy) ---------------------------------------------------------------------------

function otaTargetProblem(value) {
  const text = String(value ?? "");
  const message = "Enter the display's IP address or host name (letters, digits, hyphens and dots).";
  if (!text || text.length > 253 || text !== text.trim()) return message;
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(text)) return text.split(".").every((part) => Number(part) <= 255) ? "" : message;
  if (text.includes(":")) return /^[0-9A-Fa-f:]{2,45}$/.test(text) && (text.match(/:/g) || []).length >= 2 ? "" : message;
  const labels = text.replace(/\.$/, "").split(".");
  if (!labels.every((label) => HOST_LABEL_RE.test(label)) || /^\d+$/.test(labels[labels.length - 1])) return message;
  if (RESERVED_HOSTS.includes(text.toLowerCase()) || text.startsWith("COM")) return "That name is reserved by ESPHome; use the display's IP address.";
  return "";
}

function serialProblem(value, ports) {
  const allowed = new Set((ports || []).flatMap((port) => [port.path, port.device]));
  return value && allowed.has(value) ? "" : "Choose a connected USB port (plug the display in and press Refresh).";
}

// {error} or {body}: what to POST to /api/displays/deploy (or /rollback).
function uploadRequest(entry, method, target, ports, confirmNewTarget = false) {
  const problem = method === "ota" ? otaTargetProblem(target) : method === "serial" ? serialProblem(target, ports) : "Choose how to send it.";
  if (problem) return { error: problem };
  const body = { id: displayId(entry), method, target };
  if (method === "ota" && confirmNewTarget) body.confirm_new_target = true;
  return { body };
}

// The firmware image contains the boat's Wi-Fi password: a Wi-Fi address other than the last one that worked needs a tick.
const isNewOtaTarget = (entry, target) => String(target ?? "").trim().toLowerCase() !== String(entry.readiness?.last_flash?.ota_target ?? "\u0000").toLowerCase();

// Default OTA address: what worked last time, else the name ESPHome advertises (vs-ID.local; an IP address is more reliable).
const defaultOtaTarget = (entry) => entry.readiness?.last_flash?.ota_target || `vs-${displayId(entry)}.local`;
const defaultMethod = (entry) => (entry.readiness?.last_flash?.method === "ota" ? "ota" : "serial");

// Why Apply is not possible yet: {reason, command} or null. Needs-internet items (the builder download) do not block.
function applyBlock(entry) {
  const r = entry.readiness;
  if (!r) return { reason: "The state of this display could not be read.", command: "" };
  if (r.wifi_stored === false) return { reason: "The boat's Wi-Fi name and password are not stored yet.", command: "sudo vesselstackctl display wifi" };
  if (r.mqtt_password_stored === false) return { reason: "This display has no data password yet.", command: `sudo vesselstackctl display rotate ${displayId(entry)}` };
  if (r.docker_available === false) return { reason: "Docker is not available on this computer, so firmware cannot be built here.", command: `sudo vesselstackctl display export ${displayId(entry)} --output FILE` };
  return null;
}

function parseStages(lines, opState, kind = "deploy") {
  const steps = kind === "rollback" ? ROLLBACK_STEPS : DEPLOY_STEPS;
  let current = null; let skipped = false;
  (lines || []).forEach((line) => {
    const found = /^STAGE:\s*(render|compile|upload|done)\s*$/.exec(String(line).trim());
    if (found) current = found[1];
    else if (current === "compile" && /skipping the compile/.test(String(line))) skipped = true;
  });
  const keys = steps.map(([key]) => key);
  const at = current && keys.includes(current) ? keys.indexOf(current) : 0;
  const finished = opState === "succeeded";
  const failed = opState === "failed";
  return {
    current, skippedCompile: skipped,
    steps: steps.map(([key, label], index) => {
      let status = "todo";
      if (finished || index < at || (index === at && key === "done" && current === "done")) status = "done";
      else if (index === at) status = failed ? "failed" : "active";
      const text = key === "compile" && skipped && status === "done" ? "Firmware was already up to date" : label;
      return { key, label: text, status };
    }),
  };
}

const uploadOperation = (operation, id) => {
  const found = UPLOAD_LABEL_RE.exec(String(operation?.label || ""));
  return found && found[2] === id ? { kind: found[1], operation } : null;
};

function deployPanel(entry) {
  const id = displayId(entry);
  const wrap = h("div", { class: "deploy", "data-deploy-panel": id });
  const info = uploadOperation(state.operation, id);
  if (!info || !["running", "succeeded", "failed"].includes(info.operation.state)) return wrap;
  const op = info.operation;
  const key = operationKey(op);
  if (op.state !== "running" && (state.dismissed.has(key) || !(state.watching.has(key) || (op.finished_at && Date.now() / 1000 - op.finished_at < RECENT_RESULT_SECONDS)))) return wrap;
  const parsed = parseStages(op.output, op.state, info.kind);
  const summary = op.summary || {};
  const title = info.kind === "rollback" ? "Putting the previous firmware back" : "Putting the settings on the screen";
  wrap.append(h("h4", { text: op.state === "running" ? `${title}…` : op.state === "succeeded" ? `${title}: done` : `${title}: it did not finish` }),
    h("ol", { class: "stepper", "aria-label": "Progress" }, parsed.steps.map((step) => h("li", { class: `step ${step.status}`, "data-step": step.key, "aria-current": step.status === "active" ? "step" : null },
      h("span", { class: "mark", "aria-hidden": "true", text: step.status === "done" ? "✓" : step.status === "failed" ? "!" : step.status === "active" ? "…" : "·" }),
      h("span", { text: step.label }), h("span", { class: "sr", text: ` (${step.status === "todo" ? "waiting" : step.status})` })))));
  if (op.state === "running") wrap.append(h("p", { class: "small muted", text: "Keep this page open. Backups, updates and settings changes are paused until this finishes." }));
  if (op.state === "succeeded") wrap.append(h("div", { class: "banner ok", role: "status" }, h("span", { class: "icon", "aria-hidden": "true", text: "✓" }), h("div", { class: "msg", text: "Firmware sent. Check the pages and live readings on the screen after it restarts." })));
  if (op.state === "failed") {
    const fix = String(summary.fix || "").trim();
    wrap.append(h("div", { class: "banner fail", role: "alert" }, h("span", { class: "icon", "aria-hidden": "true", text: "!" }),
      h("div", { class: "msg" }, h("strong", { text: "It did not finish." }), ` ${String(summary.reason || "See the details below.").replace(/[.\s]+$/, "")}.`,
        fix ? h("div", { class: "fix" }, h("strong", { text: "To fix: " }), fix) : null)));
  }
  const lines = (op.output || []).slice(-60);
  if (lines.length) wrap.append(h("details", { class: "disc" }, h("summary", { text: "Details" }), h("pre", { class: "log", tabindex: "0", text: lines.join("\n") })));
  return wrap;
}

function refreshDeployPanels() {
  state.displays.list.forEach((entry) => {
    if (entry.error) return;
    const old = $$(`[data-deploy-panel="${displayId(entry)}"]`)[0];
    if (old) old.replaceWith(deployPanel(entry));
  });
  const op = state.operation;
  if (op && UPLOAD_LABEL_RE.test(String(op.label || "")) && ["succeeded", "failed"].includes(op.state) && state.displays.reloadedFor !== operationKey(op)) {
    state.displays.reloadedFor = operationKey(op);
    if (signedIn()) loadDisplays(true);
  }
}

// ---- save, apply, restore ---------------------------------------------------------------------

const entryById = (id) => state.displays.list.find((entry) => displayId(entry) === id);

function startEditing(id) {
  const d = state.displays;
  if (d.saving) return;
  if (d.editing && d.editing !== id && displaysDirty()) { toast("Save or discard the changes on the other display first.", true); return; }
  const entry = entryById(id);
  if (!entry || entry.error) return;
  d.editing = id;
  d.drafts[id] = newDraft(entry);
  d.page[id] = 0;
  d.saveErrors[id] = [];
  d.conflict[id] = false;
  rerenderDisplays(`edit-title-0`);
}

function stopEditing(id) {
  const d = state.displays;
  if (d.editing === id) d.editing = null;
  delete d.drafts[id];
  d.rowOpts = {};
  d.rowErrors = {};
  d.saveErrors[id] = [];
  d.conflict[id] = false;
}

function rerenderDisplays(focusKey = "") {
  renderDisplays();
  renderDataBrowser();
  if (focusKey) $$(`[data-focus="${focusKey}"]`)[0]?.focus?.();
}

async function saveDraft(entry, { forUpload = false } = {}) {
  const d = state.displays;
  const id = displayId(entry);
  const draft = d.drafts[id];
  if (!draft || d.saving) return false;
  const problems = draftProblems(entry, draft);
  if (problems.length) { d.saveErrors[id] = problems.map((item) => item.text); rerenderDisplays(); return false; }
  const session = state.session;
  d.saving = true;
  d.saveErrors[id] = [];
  d.conflict[id] = false;
  rerenderDisplays();
  try {
    await api("/api/displays/save", { method: "POST", body: JSON.stringify(savePayload(entry, draft)) });
    if (session !== state.session) return false;
    stopEditing(id);
    await loadDisplays(true);
    if (!forUpload) toast("Saved on the boat computer. Use Apply to screen to upload.");
    return true;
  } catch (error) {
    if (session !== state.session) return false;
    if (error.status === 401) { requireReauth("Your session ended."); return false; }
    if (error.status === 409 && error.code === 3) d.conflict[id] = true;
    else d.saveErrors[id] = (error.errors && error.errors.length ? error.errors : [error.message]).map(String);
    return false;
  } finally {
    if (session === state.session) { d.saving = false; rerenderDisplays(); }
  }
}

async function loadSerialPorts() {
  const d = state.displays;
  d.serialPortError = "";
  try {
    const answer = await api("/api/displays/serial-ports");
    d.serialPorts = Array.isArray(answer.ports) ? answer.ports : [];
    d.serialPortError = String(answer.error || "");
  } catch (error) {
    d.serialPorts = [];
    d.serialPortError = String(error?.message || "USB port lookup failed. Plug in the display and try Refresh.");
  }
  return d.serialPorts;
}

// The Apply dialog. Resolves {method, target} or null.
async function openApplyDialog(entry, kind = "deploy", saveChanges = false) {
  const dialog = $("#apply-dialog");
  const d = state.displays;
  if (dialog.open || d.serialPortLookup) return null;
  const r = entry.readiness || {};
  const id = displayId(entry);
  const rollback = kind === "rollback";
  $("#apply-title").textContent = rollback ? `Put the previous firmware back on ${displayName(entry)}` : `Apply to screen: ${displayName(entry)}`;
  $("#apply-ok").textContent = rollback ? "Put it back" : saveChanges ? "Save and upload" : "Start";
  const body = $("#apply-body");
  body.textContent = "";
  d.serialPortLookup = true;
  let ports;
  try { ports = await loadSerialPorts(); } finally { d.serialPortLookup = false; }
  if (state.displays !== d || !signedIn()) return null;
  let method = defaultMethod(entry);
  const radio = (value, text, hint) => h("label", { class: "choice" }, h("input", { type: "radio", name: "apply-method", value, "data-apply-method": value, checked: method === value }), h("span", {}, h("strong", { text }), h("span", { class: "small muted", text: ` ${hint}` })));
  const host = h("input", { id: "apply-host", type: "text", value: defaultOtaTarget(entry), autocomplete: "off", spellcheck: "false", "aria-describedby": "apply-error" });
  const port = h("select", { id: "apply-port", "aria-describedby": "apply-error" });
  const fillPorts = (list) => {
    port.textContent = "";
    if (list.length !== 1) port.append(h("option", { value: "", selected: true, text: list.length ? "Choose a USB port" : d.serialPortError ? "USB lookup failed" : "No USB display found" }));
    list.forEach((item, index) => port.append(h("option", { value: item.path, selected: list.length === 1 && index === 0, text: item.path.replace(/^\/dev\/serial\/by-id\//, "") })));
  };
  fillPorts(ports);
  const portHint = h("p", { id: "apply-port-hint", class: "small warn-text", role: "status",
    text: d.serialPortError || (ports.length ? (ports.length > 1 ? "Several USB ports are connected; choose the display's port." : "") : "Plug the display in, then press Refresh.") });
  const error = h("p", { id: "apply-error", class: "small warn-text", role: "alert" });
  const confirmBox = h("input", { id: "apply-confirm-target", type: "checkbox", "data-apply-confirm": "1" });
  const confirmText = h("span", { id: "apply-confirm-text" });
  const confirmRow = h("label", { class: "apply-ack", id: "apply-confirm-row" }, confirmBox, confirmText);
  const minutes = r.toolchain_cache_present ? "about 3 to 6 minutes" : "10 to 15 minutes the first time (the build tools are downloaded once)";
  const notes = [
    rollback ? "This sends the firmware that ran before the last update. It is offered only when the settings match the ones it was built from (restore that older saved copy from History first)."
      : `This builds the firmware if it is out of date and sends it. It takes ${minutes}.`,
    ...(!rollback && saveChanges ? ["Your settings will be saved before the upload starts."] : []),
    "Wi-Fi updates are not yet verified on hardware. The very first time a new display is set up it must be sent by USB cable, and if Wi-Fi does not work, use USB.",
    ...(!rollback && !r.toolchain_cache_present && Number.isFinite(r.free_disk_bytes) ? [`The first build needs about ${formatBytes(r.min_free_bytes_first_build)} of free space; this computer has ${formatBytes(r.free_disk_bytes)}.`] : []),
    ...(!rollback && r.esphome_image_present === false ? ["The build tools (about 250 MB) are downloaded first, which needs an internet connection."] : []),
    "While it runs, backups, updates and settings changes are paused. The display restarts when it is done.",
  ];
  body.append(
    h("fieldset", { class: "methods" }, h("legend", { text: "How should it be sent?" }),
      radio("serial", "By USB cable", "(required for first upload)"),
      h("div", { class: "methodrow" }, h("label", { for: "apply-port", text: "USB port" }), port, h("button", { type: "button", id: "apply-refresh-ports", text: "Refresh" })), portHint,
      radio("ota", "Over Wi-Fi", "(not yet verified on hardware)"),
      h("div", { class: "methodrow" }, h("label", { for: "apply-host", text: "Display address" }), host),
      h("p", { class: "small muted", text: "An IP address is more reliable than a name ending in .local." })),
    h("ul", { class: "applynotes" }, notes.map((text) => h("li", { text }))), confirmRow, error);
  const syncMethod = () => { const radios = $$("[data-apply-method]"); radios.forEach((item) => { if (item.checked) method = item.value || item.getAttribute?.("value") || method; }); };
  // Shows the confirmation (and keeps Start disabled until it is ticked) for a Wi-Fi address that is not the last successful one.
  const needsConfirm = () => { syncMethod(); return method === "ota" && isNewOtaTarget(entry, host.value); };
  const syncConfirm = () => {
    const need = needsConfirm();
    confirmRow.hidden = !need;
    confirmText.textContent = need ? `Send firmware, which contains this boat's Wi-Fi password, to ${String(host.value).trim()}` : "";
    if (!need) confirmBox.checked = false;
    $("#apply-ok").disabled = method === "serial" ? Boolean(serialProblem(port.value, d.serialPorts)) : need && !confirmBox.checked;
  };
  host.oninput = () => { confirmBox.checked = false; syncConfirm(); }; confirmBox.onchange = syncConfirm;
  port.onchange = () => { error.textContent = ""; syncConfirm(); };
  $$("[data-apply-method]").forEach((item) => { item.onchange = syncConfirm; });
  syncConfirm();
  const opener = document.activeElement;
  return new Promise((resolve) => {
    let result = null;
    dialog.onclose = () => {
      dialog.onclose = null;
      if (opener && opener.isConnected !== false && typeof opener.focus === "function") opener.focus();
      resolve(dialog.returnValue === "ok" ? result : null);
    };
    $("#apply-cancel").onclick = () => dialog.close("cancel");
    $("#apply-refresh-ports").onclick = async () => {
      const refreshed = await loadSerialPorts(); fillPorts(refreshed);
      portHint.textContent = d.serialPortError || (refreshed.length ? (refreshed.length > 1 ? "Several USB ports are connected; choose the display's port." : "") : "Plug the display in, then press Refresh.");
      error.textContent = "";
      syncConfirm();
    };
    d.applyDialog = { entry, kind, get method() { syncMethod(); return method; }, host, port, error, confirmBox, confirmRow, sync: syncConfirm };
    $("#apply-ok").onclick = () => {
      syncMethod();
      const target = method === "ota" ? host.value : port.value;
      const needConfirm = needsConfirm();
      const request = uploadRequest(entry, method, target, d.serialPorts, needConfirm && confirmBox.checked);
      if (request.error) { error.textContent = request.error; (method === "ota" ? host : port).focus?.(); return; }
      if (needConfirm && !confirmBox.checked) { error.textContent = "Tick the box to confirm sending the firmware to this address."; syncConfirm(); return; }
      result = request.body;
      dialog.close("ok");
    };
    dialog.returnValue = "";
    dialog.showModal();
  });
}

async function startDisplayUpload(kind, body) {
  const route = { path: kind === "rollback" ? "/api/displays/rollback" : "/api/displays/deploy", label: `display ${kind} ${body.id}` };
  await startOperation(body, route);
  rerenderDisplays();
}

async function applyToScreen(id) {
  const entry = entryById(id);
  const d = state.displays;
  if (!entry) return;
  const block = applyBlock(entry);
  if (block) { toast(block.reason, true); return; }
  const session = state.session;
  const draft = d.drafts[id];
  const saveChanges = draftDirty(entry, draft);
  const choice = await openApplyDialog(entry, "deploy", saveChanges);
  if (!choice || session !== state.session || d.drafts[id] !== draft) return;
  if (saveChanges && !(await saveDraft(entry, { forUpload: true }))) return;
  if (session === state.session) await startDisplayUpload("deploy", choice);
}

async function rollbackScreen(id) {
  const entry = entryById(id);
  if (!entry) return;
  const choice = await openApplyDialog(entry, "rollback");
  if (choice) await startDisplayUpload("rollback", choice);
}

// ---- history ----------------------------------------------------------------------------------

function formatStamp(stamp) {
  const found = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z/.exec(String(stamp));
  return found ? `${found[1]}-${found[2]}-${found[3]} ${found[4]}:${found[5]} UTC` : String(stamp);
}

const currentRevision = () => state.displays.list.find((entry) => entry.revision)?.revision || "";

async function loadHistory() {
  const d = state.displays;
  const session = state.session;
  d.history = { loading: true, backups: [], error: "" };
  renderHistory();
  try {
    const data = await api("/api/displays/history");
    if (session !== state.session) return;
    d.history = { loading: false, backups: data.backups || [], error: "" };
  } catch (error) {
    if (session !== state.session) return;
    d.history = { loading: false, backups: [], error: `The history could not be loaded: ${error.message}` };
  }
  renderHistory();
}

function renderHistory() {
  const d = state.displays;
  const root = $("#history-root");
  root.textContent = "";
  const history = d.history;
  if (!history) return;
  if (history.loading) { root.append(h("p", { class: "muted", text: "Loading…" })); return; }
  if (history.error) { root.append(h("p", { class: "small warn-text", text: history.error })); return; }
  if (d.restored) {
    const names = d.list.filter((entry) => entry.readiness?.firmware?.rollback_possible).map((entry) => entry);
    root.append(h("div", { class: "banner ok" }, h("span", { class: "icon", "aria-hidden": "true", text: "✓" }),
      h("div", { class: "msg" }, "The settings were restored. A screen shows them again after you press Apply to screen.",
        names.length ? h("div", {}, "The previous firmware is still stored, so you can put it back without building: ", names.map((entry) => h("button", { type: "button", "data-act": "rollback", "data-display": displayId(entry), text: `Put previous firmware back on ${displayName(entry)}` }))) : null)));
  }
  if (!history.backups.length) { root.append(h("p", { class: "muted", text: "No saved copies yet. One is made before every change." })); return; }
  const blocked = displaysDirty() ? "Save or discard your edits first." : state.operationRunning ? "Wait for the running operation to finish." : !currentRevision() ? "No display is loaded." : "";
  root.append(h("ul", { class: "drows" }, history.backups.map((backup) => h("li", { class: "drow" },
    h("div", { class: "dmain" }, h("strong", { text: formatStamp(backup.stamp) }), h("span", { class: "small muted", text: `${backup.size} bytes` })),
    h("div", { class: "dside" }, h("button", { type: "button", "data-act": "restore", "data-stamp": backup.stamp, disabled: Boolean(blocked), title: blocked || null, text: "Restore", "aria-label": `Restore the settings from ${formatStamp(backup.stamp)}` }))))));
  if (blocked) root.append(h("p", { class: "small muted", text: blocked }));
}

async function restoreBackup(stamp) {
  const d = state.displays;
  const ok = await ask({ title: "Restore these settings?", intro: `The display settings from ${formatStamp(stamp)} come back.`,
    items: ["The current settings are saved to the history first, so you can undo this", "Nothing changes on a screen until you press Apply to screen"], ok: "Restore", returnFocus: "#history-panel summary" });
  if (!ok) return;
  const session = state.session;
  try {
    await api("/api/displays/restore", { method: "POST", body: JSON.stringify({ stamp, revision: currentRevision() }) });
    if (session !== state.session) return;
    d.restored = true;
    await loadDisplays(true);
    await loadHistory();
  } catch (error) {
    if (session !== state.session) return;
    if (error.status === 401) { requireReauth("Your session ended."); return; }
    toast(error.status === 409 && error.code === 3 ? "The settings changed somewhere else. Refresh the page and try again." : error.message, true);
  }
}

// ---- DOM: editor ------------------------------------------------------------------------------

function editorButton(label, act, extra = {}, text = label) {
  return h("button", { type: "button", class: extra.class || "quiet small", "data-act": act, "aria-label": label, text, ...extra.attrs, disabled: extra.disabled });
}

function pageEditor(entry, draft) {
  const id = displayId(entry);
  const infoShow = draftShow(entry, draft);
  const problems = draftProblems(entry, draft);
  const root = h("div", { class: "pedits" });
  const pages = h("div", { class: "editor-pages", role: "group", "aria-label": "Choose a page to edit" });
  draft.pages.forEach((page, index) => {
    const hasProblem = problems.some((item) => item.page === index);
    pages.append(h("button", { type: "button", "data-act": "select-page", "data-display": id,
      "data-page": String(index), "data-focus": `select-${index}`, "aria-pressed": String(draft.selected === index),
      text: `${index + 1}. ${page.title.trim() || "Untitled page"}${hasProblem ? " • Needs attention" : ""}` }));
  });
  pages.append(editorButton("Add page", "page-add", { disabled: draft.pages.length >= MAX_PAGES,
    attrs: { "data-display": id, "data-focus": "page-add" } }));
  root.append(pages);
  const index = draft.selected;
  const page = draft.pages[index];
  if (page) {
    const spec = entry.layouts?.[page.layout];
    const mine = problems.filter((item) => item.page === index);
    const attrs = (extra) => ({ "data-display": id, "data-page": String(index), ...extra });
    const items = h("ol", { class: "pitems" }, page.items.map((itemId, itemIndex) => {
      const info = itemInfo(infoShow, itemId);
      const slot = spec?.slots?.[itemIndex];
      const name = info.label;
      return h("li", { class: "pitem" },
        h("span", { class: "pname" }, h("strong", { text: name }), slot ? h("span", { class: "chip sea", text: slot.role }) : null, info.path ? h("span", { class: "mono small muted", text: info.path }) : null),
        h("span", { class: "pbtns" },
          editorButton(`Move ${name} up`, "item-up", { attrs: attrs({ "data-item": String(itemIndex), "data-focus": `up-${index}-${itemIndex}` }), disabled: itemIndex === 0 || Boolean(spec?.slots) }, "↑"),
          editorButton(`Move ${name} down`, "item-down", { attrs: attrs({ "data-item": String(itemIndex), "data-focus": `down-${index}-${itemIndex}` }), disabled: itemIndex === page.items.length - 1 || Boolean(spec?.slots) }, "↓"),
          editorButton(`Remove ${name} from page ${index + 1}`, "item-remove", { attrs: attrs({ "data-item": String(itemIndex), "data-focus": `remove-${index}-${itemIndex}` }) }, "Remove")));
    }));
    root.append(h("section", { class: "pedit on", "aria-label": `Page ${index + 1}` },
      h("div", { class: "phead" }, h("strong", { text: `Page ${index + 1}` }),
        h("span", { class: "pbtns" },
          editorButton(`Move page ${index + 1} up`, "page-up", { attrs: attrs({ "data-focus": `pup-${index}` }), disabled: index === 0 }, "↑"),
          editorButton(`Move page ${index + 1} down`, "page-down", { attrs: attrs({ "data-focus": `pdown-${index}` }), disabled: index === draft.pages.length - 1 }, "↓"),
          editorButton(`Remove page ${index + 1}`, "page-remove", { attrs: attrs({ "data-focus": `premove-${index}` }), disabled: draft.pages.length <= 1 }, "Remove page"))),
      h("div", { class: "pfields" },
        h("label", { class: "field" }, h("span", { text: "Page name" }), h("input", { type: "text", value: page.title, maxlength: String(PAGE_TITLE_MAX * 2), autocomplete: "off", "data-page-title": String(index), ...attrs({ "data-focus": `edit-title-${index}` }) })),
        h("label", { class: "field" }, h("span", { text: "Layout" }), h("select", { "data-page-layout": String(index), ...attrs({ "data-focus": `layout-${index}` }) }, layoutChoices(entry).map((name) => h("option", { value: name, selected: name === page.layout, text: LAYOUT_NAMES[name] || name }))),
          editorButton("View this page in the preview", "view-preview", { attrs: { "data-display": id, "data-page": String(index), "data-focus": `view-preview-${index}` } }, "View preview"))),
      spec ? h("p", { class: "small muted", text: `${page.items.length} of ${spec.capacity} values${spec.min_items > 1 ? ` · At least ${spec.min_items} required` : ""}${spec.slots ? " · Fixed slot order" : ""}` }) : null,
      page.items.length ? items : null,
      mine.length ? h("ul", { class: "problems" }, mine.map((item) => h("li", { text: item.text }))) : null,
      editorButton(draft.pickerOpen ? "Close data picker" : "Add values", "toggle-picker", {
        attrs: { "data-display": id, "data-focus": "toggle-picker", "aria-expanded": String(draft.pickerOpen) },
      }),
      draft.pickerOpen ? pageDataPicker(entry, draft) : null));
  }
  return root;
}

function saveBar(entry, draft) {
  const d = state.displays;
  const id = displayId(entry);
  const dirty = draftDirty(entry, draft);
  const problems = draft ? draftProblems(entry, draft) : [];
  const busy = state.operationRunning || d.saving;
  const block = applyBlock(entry);
  const why = busy ? (d.saving ? "Saving…" : "Another operation is running. Wait for it to finish.") : problems.length ? "Fix the points marked on the pages first." : "";
  const applyWhy = busy ? why : block ? block.reason : problems.length ? why : "";
  return h("div", { class: "savebar", "data-savebar": id, role: "group", "aria-label": `Save changes to ${displayName(entry)}` },
    h("span", { class: "small", "aria-live": "polite", text: dirty ? "Unsaved changes" : "No unsaved changes" }),
    h("button", { type: "button", "data-act": "cancel", "data-display": id, disabled: d.saving, text: dirty ? "Cancel" : "Done" }),
    h("button", { type: "button", class: "primary", "data-act": "save", "data-display": id, disabled: !dirty || Boolean(why), title: why || null, text: "Save" }),
    h("button", { type: "button", "data-act": "apply", "data-display": id, disabled: Boolean(applyWhy), title: applyWhy || null, text: "Apply to screen" }),
    why && dirty ? h("span", { class: "small muted", text: why }) : null,
    applyWhy && applyWhy !== why ? h("span", { class: "small muted", text: applyWhy }) : null,
    block && !busy ? h("code", { text: block.command }) : null);
}

function editNotes(entry) {
  const d = state.displays;
  const id = displayId(entry);
  const out = [];
  if (d.conflict[id]) out.push(h("div", { class: "banner fail", role: "alert" }, h("span", { class: "icon", "aria-hidden": "true", text: "!" }),
    h("div", { class: "msg" }, "These settings were changed somewhere else (for example from the command line) after you opened them, so your edits cannot be saved over them. ", h("button", { type: "button", "data-act": "reload", "data-display": id, text: "Reload the latest settings and drop my edits" }))));
  if ((d.saveErrors[id] || []).length) out.push(h("div", { class: "banner fail", role: "alert" }, h("span", { class: "icon", "aria-hidden": "true", text: "!" }),
    h("div", { class: "msg" }, h("strong", { text: "It could not be saved:" }), h("ul", {}, d.saveErrors[id].map((text) => h("li", { text }))))));
  return out;
}

function onDisplaysClick(event) {
  const target = event.target.closest?.("[data-act], [data-preview-mode], [data-preview-severity], [data-preview-page], #displays-refresh");
  if (!target) return;
  const d = state.displays;
  if (target.dataset.act) { runDisplayAction(target.dataset); return; }
  if (target.dataset.previewMode) d.mode = target.dataset.previewMode;
  else if (target.dataset.previewSeverity) d.severity = target.dataset.previewSeverity;
  else if (target.dataset.previewPage !== undefined) {
    d.page[target.dataset.display] = Number(target.dataset.previewPage) || 0;
    renderDisplays();
    $$("[data-preview-page]").find((item) => item.dataset.display === target.dataset.display && item.dataset.previewPage === target.dataset.previewPage)?.focus();
    return;
  }
  else if (target.id === "displays-refresh") { loadDisplays(true); return; }
  rerenderPreviews();
}

function runDisplayAction(ds) {
  const d = state.displays;
  const id = ds.display || d.editing;
  const draft = d.drafts[id];
  const entry = entryById(id);
  const page = Number(ds.page);
  const item = Number(ds.item);
  switch (ds.act) {
    case "edit": startEditing(id); return;
    case "cancel": {
      if (!entry || d.saving) return;
      if (!draft || !draftDirty(entry, draft)) { stopEditing(id); rerenderDisplays(); return; }
      ask({ title: "Discard display edits?", intro: "Your changes to the theme and pages will be discarded.",
        ok: "Discard edits", danger: true }).then((ok) => {
        if (ok && state.displays === d && d.drafts[id] === draft) { stopEditing(id); rerenderDisplays(); }
      });
      return;
    }
    case "save": if (entry) saveDraft(entry); return;
    case "apply": applyToScreen(id); return;
    case "rollback": rollbackScreen(id); return;
    case "reload": stopEditing(id); loadDisplays(true); return;
    case "restore": restoreBackup(ds.stamp); return;
    case "theme": if (draft) { draft.theme = ds.themeId; rerenderDisplays(`theme-${ds.themeId}`); } return;
    case "select-page": if (draft) { draft.selected = page; d.page[id] = page; rerenderDisplays(`select-${page}`); } return;
    case "view-preview": {
      if (!entry) return;
      d.page[id] = page;
      rerenderDisplays(`preview-${id}`);
      const preview = $(`[data-preview="${id}"]`);
      const reducedMotion = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      preview?.scrollIntoView?.({ behavior: reducedMotion ? "auto" : "smooth", block: "start" });
      preview?.focus?.({ preventScroll: true });
      return;
    }
    case "page-add": if (draft && entry && addPage(entry, draft)) { d.page[id] = draft.selected; rerenderDisplays(`edit-title-${draft.selected}`); } return;
    case "page-remove": if (draft && removePage(draft, page)) { d.page[id] = draft.selected; rerenderDisplays(`select-${Math.min(page, draft.pages.length - 1)}`); } return;
    case "page-up": case "page-down": {
      if (!draft) return;
      const step = ds.act === "page-up" ? -1 : 1;
      if (moveWithin(draft.pages, page, step)) { if (draft.selected === page) draft.selected += step; else if (draft.selected === page + step) draft.selected = page; d.page[id] = draft.selected; rerenderDisplays(`${step < 0 ? "pup" : "pdown"}-${page + step}`); }
      return;
    }
    case "item-up": case "item-down": {
      if (!draft) return;
      const step = ds.act === "item-up" ? -1 : 1;
      if (moveWithin(draft.pages[page].items, item, step)) rerenderDisplays(`${step < 0 ? "up" : "down"}-${page}-${item + step}`);
      return;
    }
    case "item-remove": {
      if (!draft) return;
      removeItem(draft, page, item);
      rerenderDisplays(draft.pages[page].items.length ? `remove-${page}-${Math.min(item, draft.pages[page].items.length - 1)}` : `select-${page}`);
      return;
    }
    case "toggle-picker":
      if (draft) {
        draft.pickerOpen = !draft.pickerOpen;
        rerenderDisplays(draft.pickerOpen ? "editor-search" : "toggle-picker");
      }
      return;
    case "add-row": addRowFromBrowser(ds.rowId); return;
    default:
  }
}

// Typing and choosing: page names, layouts and the options next to each data row.
function onDisplaysInput(event) {
  const field = event.target;
  const ds = field?.dataset || {};
  const d = state.displays;
  const id = ds.display || d.editing;
  const draft = d.drafts[id];
  if (ds.editorSearch !== undefined && draft) {
    draft.query = field.value;
    const results = $("#display-picker-results");
    const target = addTarget();
    if (results && target) renderCatalogRows(results, target);
  } else if (ds.pageTitle !== undefined && draft) {
    draft.pages[Number(ds.pageTitle)].title = field.value;
    const entry = entryById(id);
    const old = $$(`[data-savebar="${id}"]`)[0];
    if (old && entry) old.replaceWith(saveBar(entry, draft));
    rerenderPreviews();
  } else if (ds.pageLayout !== undefined && draft) {
    draft.pages[Number(ds.pageLayout)].layout = field.value;
    d.page[id] = Number(ds.pageLayout);
    rerenderDisplays(`layout-${ds.pageLayout}`);
  } else if (ds.rowOpt) {
    const opts = d.rowOpts[ds.rowId] || (d.rowOpts[ds.rowId] = {});
    opts[ds.rowOpt] = field.type === "checkbox" ? Boolean(field.checked) : field.value;
  }
}

// ---- adding data to the selected page -----------------------------------------------------------

function addTarget() {
  const d = state.displays;
  if (!d.editing) return null;
  const entry = entryById(d.editing);
  const draft = d.drafts[d.editing];
  return entry && draft ? { entry, draft } : null;
}

function pageDataPicker(entry, draft) {
  const results = h("div", { id: "display-picker-results" });
  renderCatalogRows(results, { entry, draft });
  return h("div", { class: "page-data-picker" },
    h("label", { class: "field" }, h("span", { text: "Find a value to add" }),
      h("input", { type: "search", value: draft.query, placeholder: "Name, group or Signal K path",
        autocomplete: "off", "data-editor-search": "true", "data-focus": "editor-search" })),
    results);
}

function rowAddControls(entry, draft, row) {
  const d = state.displays;
  const rowId = row.row_id || row.path;
  const opts = d.rowOpts[rowId] || {};
  const check = addCheck(entry, draft, row);
  const page = draft.pages[draft.selected];
  const spec = page ? entry.layouts?.[page.layout] : null;
  const wrap = h("div", { class: "addrow" });
  if (row.template && !row.configured_as && row.instance) {
    const hintId = `source-${rowId}`.replace(/[^A-Za-z0-9_-]/g, "_");
    wrap.append(h("label", { class: "field inline" },
      h("span", { text: "Signal K source" }),
      h("select", { "aria-describedby": hintId, "data-row-opt": "instance", "data-row-id": rowId },
        h("option", { value: "", text: "Choose a source", selected: opts.instance !== row.instance }),
        h("option", { value: row.instance, text: `${row.instance} (suggested)`, selected: opts.instance === row.instance }))),
    h("p", { id: hintId, class: "small muted", text: "Live sources appear in the list after you refresh while Signal K is receiving their data." }));
  }
  if (check.ok && spec?.needs_range && row.kind === "instrument") {
    const configured = entry.instruments?.[row.configured_as];
    const range = configured || row.definition;
    if (Number.isFinite(range?.min) && Number.isFinite(range?.max)) {
      wrap.append(h("span", { class: "small muted", text: `Range ${range.min} to ${range.max} ${range.unit || row.unit || ""}`.trim() }));
    }
  }
  const canAlarm = !row.configured_as && (row.kind === "notification" || row.suggested_thresholds);
  if (canAlarm) wrap.append(h("label", { class: "optcheck" }, h("input", { type: "checkbox", checked: Boolean(opts.alarm), "data-row-opt": "alarm", "data-row-id": rowId }),
    h("span", { text: row.kind === "notification" ? " Count in alarm banner" : " Count in alarm banner (uses the suggested limits)" })));
  const describe = `reason-${rowId}`.replace(/[^A-Za-z0-9_-]/g, "_");
  wrap.append(h("button", { type: "button", "data-act": "add-row", "data-row-id": rowId, "data-focus": `add-${rowId}`, disabled: !check.ok, "aria-describedby": check.ok ? null : describe, "aria-label": `Add ${row.label} to page ${draft.selected + 1}`, text: "Add to page" }));
  if (!check.ok) wrap.append(h("span", { id: describe, class: "small muted", text: check.reason }));
  if (d.rowErrors?.[rowId]) wrap.append(h("span", { class: "small warn-text", role: "alert", text: d.rowErrors[rowId] }));
  return wrap;
}

function addRowFromBrowser(rowId) {
  const d = state.displays;
  const target = addTarget();
  const row = (d.catalog?.rows || []).find((item) => (item.row_id || item.path) === rowId);
  if (!target || !row) return;
  d.rowErrors = d.rowErrors || {};
  const result = addRowToDraft(target.entry, target.draft, row, d.rowOpts[rowId] || {});
  if (!result.ok) { d.rowErrors[rowId] = result.error; const results = $("#display-picker-results"); if (results) renderCatalogRows(results, target); $$(`[data-focus="add-${rowId}"]`)[0]?.focus?.(); return; }
  delete d.rowErrors[rowId];
  delete d.rowOpts[rowId];
  rerenderDisplays("editor-search");
  toast(`Added “${row.label}” to page ${target.draft.selected + 1}.`);
}


// ---------------------------------------------------------------- wiring

$("#login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const token = normalizeToken($("#token").value);
  if (!token) { loginError("Paste the token first. It is the long value after CONTROL_PANEL_TOKEN= on the boat computer.", "token"); $("#token").focus(); return; }
  loginError("");
  state.token = token;
  unlock();
});
$("#pair-code").addEventListener("input", () => loginError(""));
$("#token").addEventListener("input", () => loginError(""));
$("#passphrase").addEventListener("input", () => loginError(""));
$("#passphrase-form").addEventListener("submit", (event) => { event.preventDefault(); passphraseLogin(); });
$("#device-label").value = deviceLabel();
$("#remember-device").addEventListener("change", (event) => { $("#device-label-row").hidden = !event.target.checked; if (event.target.checked) $("#device-label").focus(); });
$("#signin-form").addEventListener("submit", savePassphrase);
$("#pair-form").addEventListener("submit", (event) => { event.preventDefault(); redeemPairing($("#pair-code").value); });
$("#pair-panel").addEventListener("click", () => createPairing("panel"));
$("#pair-chat").addEventListener("click", () => createPairing("chat"));
$("#signin-root").addEventListener("click", (event) => {
  const one = event.target.closest && event.target.closest("[data-revoke-device]");
  if (one) { revokeDevices(one.dataset.revokeDevice); return; }
  if (event.target.closest && event.target.closest("[data-revoke-all]")) {
    ask({ title: "Revoke every signed-in device?", intro: "Every device signed in with a passphrase, including this one, will have to sign in again. The long token keeps working.", ok: "Revoke all", danger: true }).then((yes) => { if (yes) revokeDevices("all"); });
  }
});
$("#show-token").addEventListener("change", (event) => { $("#token").type = event.target.checked ? "text" : "password"; });

const tabsMore = $(".tabs-more");

function syncTabsMode() {
  const compact = Boolean(compactTabs?.matches);
  if (tabsMore) tabsMore.open = !compact;
  setTabSelection($("[data-tab].active")?.dataset.tab || "home");
}
syncTabsMode();
compactTabs?.addEventListener("change", syncTabsMode);

$$("[data-tab]").forEach((button) => button.addEventListener("click", () => {
  const compact = Boolean(compactTabs?.matches);
  if (compact && tabsMore) tabsMore.open = false;
  // Sidebar and bottom-dock changes always begin at the destination top. The
  // keyboard handler below restores focus to the selected control afterward.
  selectTab(button.dataset.tab, { focus: true });
}));
$$("[data-open-chat]").forEach((button) => button.addEventListener("click", () => {
  if (compactTabs?.matches && tabsMore) tabsMore.open = false;
  openBoatChat();
}));
document.addEventListener("click", (event) => {
  if (!compactTabs?.matches || !tabsMore?.open) return;
  if (!event.target.closest(".tabs-more")) tabsMore.open = false;
});
document.addEventListener("click", (event) => {
  const deviceMenu = $("#device-menu");
  if (deviceMenu?.open && !event.target.closest("#device-menu")) deviceMenu.open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $("#device-menu")?.open) {
    $("#device-menu").open = false;
    $("#device-menu summary")?.focus();
    return;
  }
  if (event.key === "Escape" && compactTabs?.matches && tabsMore?.open) {
    tabsMore.open = false;
    $("#tabs-more-label")?.focus();
  }
});

$$("[data-tab]").forEach((button, index, tabs) => button.addEventListener("keydown", (event) => {
  if (compactTabs?.matches) return;
  const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
  const edge = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : null;
  if (!step && edge === null) return;
  event.preventDefault();
  const target = edge !== null ? tabs[edge] : tabs[(index + step + tabs.length) % tabs.length];
  target.click();
  target.focus();
}));

document.addEventListener("click", (event) => {
  const target = event.target.closest?.("[data-action], [data-backup-action], [data-tab-link], [data-configure-section], [data-dismiss-notice], #banner-x, [data-install], [data-heater-continue]");
  if (!target) return;
  if (target.dataset.action === "backup") backupAction("now");
  else if (target.dataset.action) runAction(target.dataset.action);
  else if (target.dataset.backupAction) backupAction(target.dataset.backupAction, target.dataset.backupId || "");
  else if (target.dataset.tabLink) {
    if (compactTabs?.matches && tabsMore) tabsMore.open = false;
    selectTab(target.dataset.tabLink, { focus: true });
    if (target.dataset.anchor) setTimeout(() => scrollToCard(target.dataset.anchor), 0);
  }
  else if (target.dataset.configureSection) jumpToConfiguration(target.dataset.configureSection, target.dataset.configureField);
  else if (target.dataset.dismissNotice) setNotice(target.dataset.dismissNotice, "");
  else if (target.dataset.install) installRelease(target.dataset.install);
  else if (target.dataset.heaterContinue) continueHeaterHold();
  else if (target.id === "banner-x") {
    if (state.operation?.id != null) state.dismissed.add(operationKey(state.operation));
    $("#banner").innerHTML = "";
    state.bannerHtml = "";
  }
});

$$("#backups input, #backups select").forEach((control) => control.addEventListener("input", () => {
  state.backups.dirty = true;
  $("#backup-settings-note").textContent = "Unsaved changes";
  $("#backup-discard").hidden = false;
}));

$("#apps-search")?.addEventListener("input", (event) => { state.apps.query = event.target.value; renderApps(); });
$("#containers-refresh")?.addEventListener("click", () => loadContainers());
$("#containers-search")?.addEventListener("input", (event) => { state.containers.query = event.target.value; renderContainers(); });
$("#containers-filter")?.addEventListener("change", (event) => { state.containers.filter = event.target.value; renderContainers(); });
$("#containers")?.addEventListener("click", (event) => {
  const toggle = event.target.closest?.("[data-container-toggle]");
  if (toggle) {
    const key = toggle.dataset.containerToggle;
    if (state.containers.expanded.has(key)) state.containers.expanded.delete(key); else state.containers.expanded.add(key);
    renderContainers();
    return;
  }
  const action = event.target.closest?.("[data-container-action]");
  const events = event.target.closest?.("[data-container-events]");
  if (events) return containerEvents(state.containers.items.find(item => item.name === events.dataset.containerEvents));
  if (!action || state.busy || state.containers.stale) return;
  const item = state.containers.items.find(row => row.group === "core" && row.id === action.dataset.containerId);
  if (item?.actions?.includes(action.dataset.containerAction)) runComponent(item.id, action.dataset.containerAction, true);
});
$("#apps")?.addEventListener("click", (event) => {
  const secureAccess = event.target.closest?.("[data-secure-access-open]");
  if (secureAccess) { selectTab("settings", { focus: true }); setTimeout(() => { const card = $("#secure-app-access"); if (card) card.open = true; card?.scrollIntoView({ block: "start" }); }, 0); return; }
  const view = event.target.closest?.("[data-app-view]");
  if (view) { appNotice(""); state.apps.query = ""; $("#apps-search").value = ""; state.apps.view = view.dataset.appView; state.apps.selected = null; state.apps.details = null; renderApps(); return; }
  const close = event.target.closest?.("[data-app-close]");
  if (close) {
    const focusTarget = state.apps.returnFocus;
    state.apps.selected = null; state.apps.details = null; state.apps.eventQuery = ""; state.apps.returnFocus = null; renderApps();
    $(`[data-app-detail="${focusTarget}"]`)?.focus?.(); return;
  }
  const eventSearch = event.target.closest?.("#app-event-search");
  if (eventSearch) return;
  const detail = event.target.closest?.("[data-app-detail]");
  if (detail) { state.apps.returnFocus = detail.dataset.appDetail; state.apps.selected = detail.dataset.appDetail; state.apps.details = null; state.apps.eventQuery = ""; renderApps(); $("#app-detail-title")?.focus?.(); loadAppDetails(state.apps.selected); return; }
  const action = event.target.closest?.("[data-app-action]");
  if (action) { runAppAction(action.dataset.appId, action.dataset.appAction); return; }
  const dockgeInstall = event.target.closest?.("[data-dockge-install]");
  if (dockgeInstall) { installDockge(); return; }
  const dockgeSetup = event.target.closest?.("[data-dockge-setup]");
  if (dockgeSetup) { setupDockge(); return; }
  if (event.target.closest?.("[data-chat-launch]")) { openBoatChat(); return; }
  const open = event.target.closest?.("[data-app-open]");
  if (open) { openSecureApp(open.dataset.appOpen); return; }
  const settings = event.target.closest?.("[data-app-settings]");
  if (settings) {
    const session = state.session;
    refreshAppSettings().then(() => {
      if (state.session === session && !$("#apps").hidden) jumpToConfiguration(settings.dataset.appSettings);
    });
  }
});
$("#secure-access-root")?.addEventListener("click", (event) => {
  const target = event.target.closest?.("[data-secure-access-prepare], [data-secure-access-enable], [data-secure-access-cancel], [data-secure-access-retry]");
  if (!target) return;
  if (target.hasAttribute("data-secure-access-retry")) { loadSecureAccess(); return; }
  if (target.hasAttribute("data-secure-access-cancel")) { secureAccessOperation("cancel"); return; }
  if (target.hasAttribute("data-secure-access-enable")) { secureAccessOperation("enable"); return; }
  if (target.hasAttribute("data-secure-access-prepare")) secureAccessOperation("prepare");
});
$("#apps")?.addEventListener("input", (event) => {
  if (event.target.id === "app-event-search") { const query = event.target.value.toLowerCase().trim();
    const rows = $$(".app-events li");
    rows.forEach(row => { row.hidden = !row.textContent.toLowerCase().includes(query); });
    $("#app-no-events").hidden = rows.some(row => !row.hidden); }
});

$("#component-grid").addEventListener("click", (event) => {
  const target = event.target.closest("button");
  if (!target) return;
  if (target.dataset.more) {
    state.menuOpen = state.menuOpen === target.dataset.more ? null : target.dataset.more;
    state.pendingFocus = state.menuOpen ? `${state.menuOpen}-disable` : `${target.dataset.more}-more`;
    renderComponents(state.components, true);
  } else if (target.dataset.disable) {
    state.menuOpen = null;
    runComponent(target.dataset.disable, "remove");
    renderComponents(state.components, true);
  } else if (target.dataset.verb) runComponent(target.dataset.component, target.dataset.verb);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && state.menuOpen && !$("#confirm-dialog").open) {
    const id = state.menuOpen;
    state.menuOpen = null;
    state.pendingFocus = `${id}-more`;
    renderComponents(state.components, true);
  }
});

$("#config-form").addEventListener("toggle", (event) => {
  const section = event.target;
  if (section?.matches?.("details[data-section]")) {
    if (section.open) state.openSections.add(section.dataset.section);
    else state.openSections.delete(section.dataset.section);
  }
}, true);
$("#displays").addEventListener("click", onDisplaysClick);
$("#displays").addEventListener("input", onDisplaysInput);
$("#displays").addEventListener("change", onDisplaysInput);
$("#display-first-board")?.addEventListener("change", renderFirstDisplayCommand);
$("#display-first-id")?.addEventListener("input", renderFirstDisplayCommand);
$("#display-first-name")?.addEventListener("input", renderFirstDisplayCommand);
$("#history-panel").addEventListener("toggle", (event) => { if (event.target.open && signedIn()) loadHistory(); });
$("#catalog-search").addEventListener("input", (event) => { state.displays.query = event.target.value; renderDataBrowser(); });
$("#toast-close").addEventListener("click", () => { $("#toast").className = ""; });
$("#retry").addEventListener("click", retryNow);
$("#headline-retry").addEventListener("click", retryNow);
$("#headline-action").addEventListener("click", headlineAction);
$("#headline").addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-headline-expand]");
  if (!button) return;
  state.homeIssuesExpanded = !state.homeIssuesExpanded;
  try { localStorage.setItem(HOME_ISSUES_EXPANDED_KEY, state.homeIssuesExpanded ? "1" : "0"); } catch (_error) { /* storage blocked */ }
  boat.signature = "";
  renderHeadline();
  return;
});
$("#headline-rows").addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-headline-topic]");
  if (button) openBoatChat(button.dataset.headlineTopic || "");
});
$("#home-measurement")?.addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-ask-topic]");
  if (button) openBoatChat(button.dataset.askTopic || "");
});
$("#sb-save").addEventListener("click", () => saveConfiguration());
$("#sb-apply").addEventListener("click", applyConfiguration);
$("#sb-discard").addEventListener("click", discardEdits);
$("#run-update").addEventListener("click", () => runAction("update", { source_directory: $("#update-source").value.trim() }));
$("#check-releases").addEventListener("click", checkReleases);
$("#include-lab").addEventListener("change", () => {
  // Choosing a channel never contacts GitHub; the next check uses it.
  state.releaseEpoch += 1;
  state.releaseCheckPending = false;
  state.releases = [];
  state.releaseChecked = false;
  state.releaseError = "";
  renderUpdates();
});
$("#lock").addEventListener("click", () => lock());
// Waking a phone or regaining the network should not wait out the retry timer.
function reconnectNow() {
  if (!signedIn()) return;
  if (state.connection === "disconnected") { clearTimeout(state.reconnectTimer); refreshStatus(); }
  else if (!state.busy) refreshStatus();
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { if (signedIn()) renderHome(); reconnectNow(); refreshHome(true); }
  scheduleHomePoll();
});
window.addEventListener("online", reconnectNow);

window.addEventListener("beforeunload", (event) => { if (isConfigDirty() || displaysDirty()) { event.preventDefault(); event.returnValue = ""; } });

const pairFragment = takePairFragment();
if (pairFragment) {
  // The code left the address bar above; redeem it before anything else is requested.
  redeemPairing(pairFragment, true).then((paired) => { if (!paired) refreshAuthStatus(); });
} else if (state.token) {
  $("#token").value = state.token;
  unlock();
} else if (state.device) {
  unlock();
} else {
  refreshAuthStatus();
}
