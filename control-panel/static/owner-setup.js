let ownerSetupState = null;
let ownerSetupBusy = false;
let ownerSetupSession = null;
let ownerReadingHistory = {};
let ownerReadingBaseline = {};
let ownerReadingChanges = {};
const setupLabels = {
  discovered: "Adapter found", not_found: "No adapter found",
  reporting: "Reporting", "check-source": "Check source", enabled: "Enabled in settings", automatic: "Automatic", optional: "Optional", available: "Source ready",
};

function ownerSetupMessage(text, kind = "info") {
  const node = $("#owner-setup-status");
  node.textContent = text;
  node.className = `banner ${kind}`;
  node.hidden = !text;
}

const routeSettings = {
  nmea2000: { field: "SOCKETCAN_ENABLE", label: "Open NMEA 2000 settings" },
  signalk: { field: "SIGNALK_URL", label: "Open Signal K settings" },
};
const sourceGuides = {
  nmea0183: {
    label: "Set up an NMEA 0183 connection",
    steps: ["Open Signal K from the onboard Homepage. If it is missing, run sudo vesselstackctl urls on the boat computer to find its address.",
      "In Signal K, open Server → Data Connections. Add an NMEA 0183 connection and select serial or network. For serial, use the adapter port and baud rate. For network, use the host, port and protocol supplied by the gateway."],
  },
  wifi_gateway: {
    label: "Set up a Wi-Fi gateway",
    steps: ["Connect the gateway and boat computer to the same trusted boat network. Find the gateway address, port and output protocol in the gateway settings.",
      "Open Signal K from the onboard Homepage, then go to Server → Data Connections to add the gateway using its output protocol. If Signal K is missing from Homepage, find its address with sudo vesselstackctl urls."],
  },
  ethernet_gateway: {
    label: "Set up an Ethernet gateway",
    steps: ["Connect the powered gateway to the boat network. Find its address, port and output protocol in the gateway settings.",
      "Open Signal K from the onboard Homepage, then go to Server → Data Connections to add the gateway using its output protocol. If Signal K is missing from Homepage, find its address with sudo vesselstackctl urls."],
  },
  bluetooth: {
    label: "Set up a Bluetooth sensor",
    steps: ["Open Home Assistant from the onboard Homepage. Go to Settings → Devices & services, accept the Bluetooth adapter when it is offered, then add your nearby sensors.",
      "No sensor appears? Check that the adapter is powered and the sensor is in range. On the boat computer, run sudo vesselstackctl doctor to check the adapter, or bluetoothctl list to see it.",
      "If the installer skipped Bluetooth, attach the adapter and run the installer again. Two apps cannot share one adapter, so use a second adapter or a Bluetooth proxy if they compete."],
  },
  home_assistant: {
    label: "Use an existing Home Assistant sensor",
    steps: ["Open Home Assistant and confirm the sensor has a current value.",
      "Return here after Home Assistant is running. VesselStack only reads the existing local connection; it does not create entities or change its permissions."],
  },
  mixed: {
    label: "Set up sources one at a time",
    steps: ["Select each source above to see its setup steps. Confirm one reading before connecting the next source."],
  },
};

function renderSourceRoute(route) {
  const guidance = $("#owner-setup-guidance");
  const actions = $("#owner-setup-route-settings");
  const setting = routeSettings[route?.id];
  const guide = sourceGuides[route?.id];
  const docs = route?.id === "bluetooth"
    ? { href: "https://github.com/jclima/VesselStack/blob/main/docs/REFERENCE.md#bluetooth-for-home-assistant", label: "Full Bluetooth guide (needs internet)" }
    : route && ["nmea0183", "wifi_gateway", "ethernet_gateway"].includes(route.id)
      ? { href: "https://github.com/SignalK/signalk-server/blob/master/docs/setup/configuration.md", label: "Open the Signal K connection guide" }
      : null;

  guidance.textContent = route
    ? [route.detail, guide ? "" : route.guide].filter(Boolean).join(" ")
    : "";
  actions.innerHTML = setting
    ? `<button type="button" data-owner-setting="${setting.field}">${setting.label}</button><p class="small">After setting up your source, return here and choose Check for a reading.</p>`
    : "";
  if (guide) {
    const link = docs ? `<p><a href="${docs.href}" target="_blank" rel="noopener noreferrer">${docs.label}</a></p>` : "";
    actions.innerHTML = `<h3>${guide.label}</h3>
      <ol>${guide.steps.map(step => `<li>${escapeHtml(step)}</li>`).join("")}</ol>
      ${link}<p class="small">Return here and choose Check for a reading.</p>`;
  }
}
const readingStatus = { fresh: "Fresh at last check", "last known": "Last known reading", "check again": "Over 10 minutes old", "time unverified": "Time unverified", "not verified": "No observation", "dock later": "Connect a source when you are ready", "check failed": "Check failed" };
const OWNER_READING_EXPIRY_MS = 10 * 60 * 1000; // the shared freshness rule: boat-chat/data_age.py FRESH_SECONDS
const OWNER_READING_CLOCK_SKEW_MS = 60 * 1000;
let ownerReadingExpiryTimer = 0;

function cancelOwnerReadingExpiry() {
  clearTimeout(ownerReadingExpiryTimer);
  ownerReadingExpiryTimer = 0;
}

function readingDisplayState(reading, now = Date.now()) {
  const serverStatus = reading?.status || "not verified";
  if (serverStatus !== "fresh") return serverStatus;
  const observed = Date.parse(reading?.measurement?.observed_at || "");
  if (!Number.isFinite(observed) || observed > now + OWNER_READING_CLOCK_SKEW_MS) return "time unverified";
  return now - observed >= OWNER_READING_EXPIRY_MS ? "check again" : serverStatus;
}

function scheduleOwnerReadingExpiry(reading, session) {
  cancelOwnerReadingExpiry();
  const observedTimes = [reading?.measurement?.observed_at]
    .concat(Array.isArray(reading?.pinned) ? reading.pinned.map((item) => item.observed_at) : [])
    .map((value) => Date.parse(value || ""))
    .filter((observed) => Number.isFinite(observed) && observed <= Date.now() + OWNER_READING_CLOCK_SKEW_MS);
  if (!observedTimes.length) return;
  const now = Date.now();
  const delays = observedTimes.map((observed) => observed + OWNER_READING_EXPIRY_MS - now).filter((delay) => delay > 0);
  if (!delays.length) return;
  const delay = Math.min(...delays);
  ownerReadingExpiryTimer = setTimeout(() => {
    ownerReadingExpiryTimer = 0;
    if (session !== state.session || ownerSetupState?.reading !== reading) return;
    renderReading(reading);
    scheduleOwnerReadingExpiry(reading, session);
  }, delay);
}

function ownerEvidence(state) {
  const { adapter, storage, boundaries, history } = state;
  const capacity = (value) => value == null ? "Unavailable" : `${(value / 1073741824).toFixed(1)} GiB`;
  const evidence = [
    ["Adapter", setupLabels[adapter.status], [...adapter.serial_links, ...adapter.can_interfaces].join(", ")],
    ["Boat data traffic", boundaries.traffic, "An adapter can be present before traffic starts."],
    ["Saved history", history.status, history.reason],
    ["Local storage", storage.path, `${capacity(storage.free_bytes)} free of ${capacity(storage.capacity_bytes)} · Mount ${storage.mount}`],
    ["History destination", history.destination.path, `InfluxDB bucket ${history.destination.bucket}`],
  ];
  $("#owner-setup-evidence").innerHTML = evidence.map(([label, value, detail]) => `
    <div><strong>${escapeHtml(label)}</strong><span>${escapeHtml(value)}</span>
      ${detail ? `<small>${escapeHtml(detail)}</small>` : ""}</div>`).join("");
  $("#owner-setup-features").innerHTML = state.features.map((feature) => `
    <article class="comp">
      <div class="top"><h3>${escapeHtml(feature.label)}</h3><span class="status">${escapeHtml(setupLabels[feature.status])}</span></div>
      <p class="small">${escapeHtml(feature.detail)}</p>
      ${Array.isArray(feature.help) && feature.help.length ? `<ol class="small">${feature.help.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ol>` : ""}
      ${feature.guide
        ? `<a href="${escapeHtml(feature.guide)}" target="_blank" rel="noopener noreferrer">${escapeHtml(feature.action)} (needs internet)</a>`
        : feature.tab
          ? `<button type="button" data-tab-link="${escapeHtml(feature.tab)}">${escapeHtml(feature.action)}</button>`
          : `<button type="button" data-owner-setting="${escapeHtml(feature.field)}">${escapeHtml(feature.action)}</button>`}
    </article>`).join("");
}

/* Home Assistant integration shortcut helpers. */
function homeAssistantIntegrationsUrl() {
  const values = typeof state !== "undefined" ? (state.config?.values || {}) : {};
  const disabled = String(values.VESSELSTACK_DISABLED_COMPONENTS || "")
    .split(",").map((item) => item.trim().toLowerCase()).filter(Boolean);
  if (disabled.includes("homeassistant")) return "";
  const raw = typeof values.HOME_ASSISTANT_URL === "string" ? values.HOME_ASSISTANT_URL.trim() : "";
  if (!raw) return "";
  let parsed;
  try { parsed = new URL(raw); } catch (_error) { return ""; }
  if (!["http:", "https:"].includes(parsed.protocol) || !parsed.hostname) return "";
  parsed.username = "";
  parsed.password = "";
  parsed.search = "";
  parsed.hash = "";
  const loopback = (hostname) => {
    const normalized = String(hostname).toLowerCase().replace(/^\[|\]$/g, "");
    return normalized === "localhost" || normalized === "127.0.0.1" || normalized === "::1";
  };
  if (loopback(parsed.hostname)) {
    const panelHostname = window.location.hostname;
    if (!panelHostname || loopback(panelHostname)) return "";
    parsed.hostname = panelHostname;
  }
  parsed.pathname = "/config/integrations/dashboard";
  return parsed.toString();
}

function renderHomeAssistantIntegrations() {
  const card = $("#owner-setup-integrations");
  const link = $("#owner-setup-integrations-link");
  const manual = $("#owner-setup-integrations-manual");
  const values = typeof state !== "undefined" ? (state.config?.values || {}) : {};
  const disabled = String(values.VESSELSTACK_DISABLED_COMPONENTS || "")
    .split(",").map((item) => item.trim().toLowerCase()).filter(Boolean);
  const target = homeAssistantIntegrationsUrl();
  const enabled = !disabled.includes("homeassistant");
  card.hidden = !enabled;
  link.hidden = !target;
  manual.hidden = !enabled || Boolean(target);
  if (target) link.href = target;
  else link.removeAttribute("href");
}

function renderOwnerSetup(state, preferredRoute = "") {
  const route = state.routes.find((item) => item.id === (preferredRoute || state.draft?.route));
  $("#owner-setup-source").innerHTML = `<option value="">Choose a source</option>` + state.routes.map((item) =>
    `<option value="${escapeHtml(item.id)}" ${route?.id === item.id ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("");
  $("#owner-setup-clear").hidden = !route;
  renderSourceRoute(route);
  renderReading(state.reading);
  ownerEvidence(state);
  renderHomeAssistantIntegrations();
}

function renderReading(reading) {
  const sample = reading?.measurement;
  const offline = typeof state !== "undefined" && state.connection === "disconnected";
  // The dock-later message is valid only after a successful check returned no
  // observation. Keep transport failures visible and retryable.
  const dockLater = !sample && reading?.status === "not verified" && ownerSetupState?.draft?.route === "dock_later";
  const status = dockLater ? "dock later" : offline && sample ? "last known" : readingDisplayState(reading);
  const instruments = {
    "environment.wind.speedApparent": "Apparent wind speed",
    "environment.depth.belowTransducer": "Depth below the transducer",
    "navigation.speedThroughWater": "Speed through water",
  };
  const what = instruments[sample?.source_path] || ({ V: "Battery voltage", h: "Generator hours" })[sample?.unit] || "Boat reading";
  const source = sample?.source || sample?.label || "Unknown source";
  const tone = status === "fresh" ? "fresh" : status === "last known" ? "last-known" : status === "check again" ? "check-again" : status === "time unverified" ? "time-unverified" : status === "check failed" ? "check-failed" : "not-verified";
  const needsCheck = ["check again", "time unverified", "last known", "check failed"].includes(status);
  const action = dockLater
    ? `<button type="button" class="reading-check quiet" data-tab-link="setup">Connect a source</button>`
    : !sample && status === "not verified" && !offline && /^No readings yet/i.test(reading?.reason || "") ? `<button type="button" class="reading-check quiet" data-owner-reading-check>Check for a reading</button>`
    : needsCheck && !offline ? `<button type="button" class="reading-check quiet" data-owner-reading-check>Check again</button>` : "";
  const ask = sample && !offline && chatTopicCode(what)
    ? `<button type="button" class="reading-check quiet" data-ask-topic="${escapeHtml(chatTopicCode(what))}">Ask Boat Chat</button>` : "";
  const markup = sample
    ? `<div class="measurement-value ${tone}"><svg class="sensor-line" aria-hidden="true" viewBox="0 0 32 32"><path d="M4 20h5l3-9 5 15 3-9h8"/></svg><strong>${escapeHtml(readingValue(sample))}</strong><span class="measurement-unit">${escapeHtml(sample.unit || "")}</span></div><p class="reading-state ${tone}">${escapeHtml(readingStatus[status] || status)}</p><p class="reading-context"><span class="sr">Source: </span>${escapeHtml(source)} <span aria-hidden="true">·</span> <span class="sr">Observed: </span>${escapeHtml(equipmentTime(sample.observed_at))}</p>${reading.reason && !["This reading arrived in the last 15 minutes.", "This is the last reading received. Nothing newer has arrived."].includes(reading.reason) ? `<p class="small muted reading-reason">${escapeHtml(reading.reason)}</p>` : ""}`
    : `<div class="reading-empty ${status === "check failed" ? "check-failed" : ""}"><svg class="sensor-line" aria-hidden="true" viewBox="0 0 32 32"><path d="M4 20h5l3-9 5 15 3-9h8"/></svg><div><p class="reading-state ${tone}">${escapeHtml(readingStatus[status] || status)}</p><p>${escapeHtml(reading?.reason || "No reading yet. Connect a source to see boat data here.")}</p></div></div>`;
  $("#home-measurement").innerHTML = markup + action + ask;
  $("#owner-setup-measurement").innerHTML = markup;
  $("#home-measurement-title").textContent = sample ? what : "Latest boat reading";
  $("#owner-setup-measurement-title").textContent = sample ? what : "Latest boat reading";
  renderPinnedReadings(reading);
}

function renderPinnedReadings(reading) {
  const pinned = Array.isArray(reading?.pinned) ? reading.pinned : [];
  const now = Date.now();
  for (const item of pinned) {
    const id = item.equipment_id || item.id;
    const numeric = typeof item.value === "number" && Number.isFinite(item.value);
    const disconnected = typeof state !== "undefined" && state.connection === "disconnected";
    const age = Date.parse(item.observed_at || "");
    const stableFresh = !disconnected && item.available !== false && item.fresh && numeric && Number.isFinite(age)
      && age <= now + OWNER_READING_CLOCK_SKEW_MS && now - age < OWNER_READING_EXPIRY_MS;
    if (stableFresh && !ownerReadingBaseline[id]) ownerReadingBaseline[id] = { value: item.value, unit: item.unit };
    const baseline = ownerReadingBaseline[id];
    if (stableFresh && numeric && baseline && (baseline.value !== item.value || baseline.unit !== item.unit)) {
      ownerReadingChanges[id] = { before: baseline.value, after: item.value, unit: item.unit };
    } else if (stableFresh && baseline && baseline.value === item.value && baseline.unit === item.unit) {
      delete ownerReadingChanges[id];
    }
    const history = ownerReadingHistory[id] || (ownerReadingHistory[id] = []);
    const entry = { value: item.value, unit: item.unit, observed_at: item.observed_at, source: item.source, label: item.label };
    if (stableFresh && item.available !== false && numeric && item.observed_at && !history.some((old) => old.value === entry.value && old.unit === entry.unit && old.observed_at === entry.observed_at)) history.push(entry);
    ownerReadingHistory[id] = history.slice(-8);
  }
  const card = (item) => {
    const id = item.equipment_id || item.id;
    const age = Date.parse(item.observed_at || "");
    const disconnected = typeof state !== "undefined" && state.connection === "disconnected";
    const fresh = !disconnected && item.available !== false && item.fresh && Number.isFinite(age) && age <= now + OWNER_READING_CLOCK_SKEW_MS && now - age < OWNER_READING_EXPIRY_MS;
    const status = fresh ? "Live at last check" : item.available === false || disconnected ? "Unavailable" : Number.isFinite(age) ? "Last known reading, source may be old or disconnected" : "Unavailable";
    const change = ownerReadingChanges[id];
    const changeText = change ? ` · Changed since first check: ${readingValue({ value: change.before, unit: change.unit })} → ${readingValue({ value: change.after, unit: change.unit })} ${change.unit || ""}` : "";
    const rows = ownerReadingHistory[id] || [];
    const trend = rows.length > 1 && (rows[0].value !== rows[rows.length - 1].value || rows[0].unit !== rows[rows.length - 1].unit) ? ` · Trend: ${readingValue(rows[0])} → ${readingValue(rows[rows.length - 1])} ${rows[rows.length - 1].unit || ""}` : "";
    const topic = item.equipment_kind === "generator-hours" ? "generator" : "battery";
    const ask = !disconnected ? `<button type="button" data-ask-instrument="${topic}">Ask Boat Chat</button>` : `<button type="button" disabled>Ask Boat Chat</button>`;
    return `<article class="reading-tile"><h3>${escapeHtml(item.equipment_name || item.label || "Pinned instrument")}</h3><p class="measurement-value"><strong>${escapeHtml(item.value == null ? "—" : readingValue(item))}</strong> <span class="measurement-unit">${escapeHtml(item.unit || "")}</span></p><p class="reading-state ${fresh ? "fresh" : "last-known"}">${escapeHtml(status)}${escapeHtml(changeText)}</p><p class="small muted">${escapeHtml(item.source || "Source unavailable")} · ${escapeHtml(equipmentTime(item.observed_at))}${escapeHtml(trend)}</p><div class="row">${ask}<button type="button" data-tab-link="history" data-history-id="${escapeHtml(id)}">History</button></div></article>`;
  };
  const section = $("#home-reading-history")?.closest?.(".home-reading-history");
  const featured = reading?.measurement;
  const featuredIsPinned = Boolean(featured?.binding && pinned.some((item) => item.binding === featured.binding));
  const measurementCard = $("#home-measurement")?.closest?.(".measurement-card");
  if (measurementCard) measurementCard.hidden = featuredIsPinned;
  if (section) section.hidden = pinned.length === 0;
  if ($("#home-reading-history")) $("#home-reading-history").innerHTML = pinned.map(card).join("");
  const historyHtml = pinned.length ? pinned.map((item) => { const id = item.equipment_id || item.id; const rows = ownerReadingHistory[id] || []; const trend = rows.length > 1 && (rows[0].value !== rows[rows.length - 1].value || rows[0].unit !== rows[rows.length - 1].unit) ? `<p class="small">Trend: ${escapeHtml(readingValue(rows[0]))} ${escapeHtml(rows[0].unit || "")} → ${escapeHtml(readingValue(rows[rows.length - 1]))} ${escapeHtml(rows[rows.length - 1].unit || "")}</p>` : ""; return `<article id="equipment-history-${escapeHtml(id)}" tabindex="-1"><h3>${escapeHtml(item.equipment_name || item.label || "Instrument")}</h3>${trend}<ol class="reading-history-list">${rows.slice().reverse().map((entry) => `<li><strong>${escapeHtml(readingValue(entry))} ${escapeHtml(entry.unit || "")}</strong> <time datetime="${escapeHtml(entry.observed_at)}">${escapeHtml(equipmentTime(entry.observed_at))}</time></li>`).join("")}</ol></article>`; }).join("") : `<p class="muted">Open Home to collect readings.</p>`;
  if ($("#equipment-history")) $("#equipment-history").innerHTML = historyHtml;
}

function setOwnerSetupBusy(busy) {
  ownerSetupBusy = busy;
  ["#owner-setup-source", "#owner-setup-clear", "#owner-setup-resume"].forEach((id) => { $(id).disabled = busy; });
  document.querySelectorAll?.("[data-owner-reading-check]").forEach((node) => { node.disabled = busy; node.textContent = busy ? "Checking…" : "Check again"; });
}

async function runOwnerSetupOperation(work) {
  const session = state.session;
  if (ownerSetupBusy && ownerSetupSession === session) {
    ownerSetupMessage("Already checking. Please wait for this check to finish.", "info");
    return false;
  }
  ownerSetupSession = session;
  setOwnerSetupBusy(true);
  try { return await work(); } finally {
    if (session === ownerSetupSession) setOwnerSetupBusy(false);
  }
}

function rerenderOwnerReading() {
  if (ownerSetupState?.reading) renderReading(ownerSetupState.reading);
}

async function refreshOwnerSetup(quiet = false) {
  const session = state.session;
  const preferredRoute = $("#owner-setup-source").value;
  if (!quiet) ownerSetupMessage("Checking your local sources and storage…");
  try {
    const result = await api("/api/owner-setup");
    if (session !== state.session) return null;
    cancelOwnerReadingExpiry();
    ownerSetupState = result;
    renderOwnerSetup(result, preferredRoute);
    scheduleOwnerReadingExpiry(result.reading, session);
    ownerSetupMessage("");
    return true;
  } catch (error) {
    if (session !== state.session) return null;
    if (error.status === 401) { requireReauth("Your session ended."); return null; }
    else {
      cancelOwnerReadingExpiry();
      const sample = ownerSetupState?.reading?.measurement;
      const pinned = ownerSetupState?.reading?.pinned;
      const failed = {
        status: sample ? "last known" : "check failed",
        reason: "Check the connection to your boat computer.",
        ...(sample ? { measurement: sample } : {}),
        ...(pinned ? { pinned: pinned.map((item) => ({ ...item, fresh: false })) } : {}),
      };
      ownerSetupState = ownerSetupState ? { ...ownerSetupState, reading: failed } : { reading: failed };
      renderReading(failed);
      scheduleOwnerReadingExpiry(failed, session);
      ownerSetupMessage(`Couldn't refresh checks: ${error.message}`, "fail");
    }
    return false;
  }
}
// An automatic refresh never talks over a check the owner started.
function loadOwnerSetup(quiet) {
  if (quiet === true && ownerSetupBusy && ownerSetupSession === state.session) return Promise.resolve(false);
  return runOwnerSetupOperation(() => refreshOwnerSetup(quiet === true));
}

function resetOwnerSetup() {
  cancelOwnerReadingExpiry();
  ownerSetupState = null;
  ownerSetupSession = null;
  ownerSetupBusy = false;
  ownerReadingHistory = {};
  ownerReadingBaseline = {};
  ownerReadingChanges = {};
  $("#home-reading-history")?.replaceChildren?.();
  $("#equipment-history")?.replaceChildren?.();
  const measurementCard = $("#home-measurement")?.closest?.(".measurement-card");
  if (measurementCard) measurementCard.hidden = false;
}

function ownerSetting(field) {
  selectTab("settings", { focus: true });
  const input = document.getElementById(`setting-${field}`);
  const section = input?.closest("details");
  if (section) section.open = true;
  // A setting with ready-made choices hides its text box behind a picker; land on whichever one is showing.
  const picker = document.getElementById(`setting-${field}-choice`);
  const target = picker && !picker.hidden && input?.hidden ? picker : input;
  target?.focus();
  target?.scrollIntoView?.({ block: "center" });
}

$("#owner-setup-source").addEventListener("change", (event) => {
  const route = ownerSetupState?.routes.find((item) => item.id === event.target.value);
  const hasSavedRoute = Boolean(ownerSetupState?.draft?.route);
  $("#owner-setup-clear").hidden = !(route || hasSavedRoute);
  ownerSetupMessage("");
  renderSourceRoute(route);
});
$("#owner-setup-clear").addEventListener("click", () => runOwnerSetupOperation(async () => {
  try {
    await api("/api/owner-setup/clear", { method: "POST", body: "{}" });
    if (ownerSetupState) ownerSetupState.draft = null;
    $("#owner-setup-source").value = "";
    $("#owner-setup-clear").hidden = true;
    $("#owner-setup-guidance").textContent = "";
    $("#owner-setup-route-settings").textContent = "";
    const refreshed = await refreshOwnerSetup();
    if (refreshed === null) return;
    ownerSetupMessage(refreshed ? "Choose a source to start again." : "Your choice was cleared. Choose Check for a reading to try again.", refreshed ? "ok" : "fail");
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else ownerSetupMessage(error.message, "fail");
  }
}));
$("#owner-setup-resume").addEventListener("click", () => loadOwnerSetup());
$("#home-measurement").addEventListener("click", (event) => {
  if (event.target.closest?.("[data-owner-reading-check]")) loadOwnerSetup();
});
document.addEventListener("click", (event) => {
  const ask = event.target.closest?.("[data-ask-instrument]");
  if (ask && typeof openBoatChat === "function") openBoatChat(ask.dataset.askInstrument);
  const grafana = event.target.closest?.("[data-history-grafana]");
  if (grafana && typeof selectTab === "function") {
    state.apps.view = "installed";
    state.apps.selected = "grafana";
    selectTab("apps", { focus: true });
    if (typeof renderApps === "function") renderApps();
  }
  const history = event.target.closest?.("[data-history-id]");
  if (history) {
    setTimeout(() => document.getElementById(`equipment-history-${history.dataset.historyId}`)?.focus?.(), 0);
  }
});
document.addEventListener?.("visibilitychange", () => {
  if (!document.hidden && ownerSetupState?.reading) renderReading(ownerSetupState.reading);
});
$("#owner-setup-features").addEventListener("click", (event) => {
  const button = event.target.closest("[data-owner-setting]");
  if (!button) return;
  ownerSetting(button.dataset.ownerSetting);
});
$("#owner-setup-route-settings").addEventListener("click", (event) => {
  const button = event.target.closest("[data-owner-setting]");
  if (button) ownerSetting(button.dataset.ownerSetting);
});

// A remembered device may have unlocked before this script finished loading.
if (!$("#app").hidden && typeof signedIn === "function" && signedIn() && (!$("#home").hidden || !$("#setup").hidden)) loadOwnerSetup();
