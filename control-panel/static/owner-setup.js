let ownerSetupState = null;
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

function ownerEvidence(state) {
  const { adapter, storage, boundaries, history, reading } = state;
  const capacity = (value) => value == null ? "Unavailable" : `${(value / 1073741824).toFixed(1)} GiB`;
  const sample = reading.measurement;
  const measurement = sample ? `${sample.value} ${sample.unit} · ${sample.source} · ${equipmentTime(sample.observed_at)}` : reading.reason;
  const evidence = [
    ["Adapter", setupLabels[adapter.status], [...adapter.serial_links, ...adapter.can_interfaces].join(", ")],
    ["Boat data traffic", boundaries.traffic, "An adapter can be present before traffic starts."],
    ["Measurement", reading.status, measurement],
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
      ${feature.guide
        ? `<a href="${escapeHtml(feature.guide)}" target="_blank" rel="noopener noreferrer">${escapeHtml(feature.action)}</a>`
        : `<button type="button" data-owner-setting="${escapeHtml(feature.field)}">${escapeHtml(feature.action)}</button>`}
    </article>`).join("");
}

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

function renderOwnerSetup(state) {
  const route = state.routes.find((item) => item.id === state.draft?.route);
  $("#owner-setup-source").innerHTML = `<option value="">Choose a source</option>` + state.routes.map((item) =>
    `<option value="${escapeHtml(item.id)}" ${route?.id === item.id ? "selected" : ""}>${escapeHtml(item.label)}</option>`).join("");
  const selected = $("#owner-setup-guidance");
  selected.textContent = route ? `${route.detail} ${route.guide}` : "";
  $("#owner-setup-save").disabled = !route;
  ownerEvidence(state);
  renderHomeAssistantIntegrations();
}

async function loadOwnerSetup() {
  const button = $("#owner-setup-resume");
  button.disabled = true;
  ownerSetupMessage("Checking your local sources and storage…");
  try {
    ownerSetupState = await api("/api/owner-setup");
    renderOwnerSetup(ownerSetupState);
    ownerSetupMessage(ownerSetupState.draft ? "Your saved route is ready to continue." : "");
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else ownerSetupMessage(error.message, "fail");
  } finally {
    button.disabled = false;
  }
}

$("#owner-setup-source").addEventListener("change", (event) => {
  const route = ownerSetupState?.routes.find((item) => item.id === event.target.value);
  $("#owner-setup-guidance").textContent = route ? `${route.detail} ${route.guide}` : "";
  $("#owner-setup-save").disabled = !route;
});
$("#owner-setup-save").addEventListener("click", async () => {
  const route = $("#owner-setup-source").value;
  try {
    const result = await api("/api/owner-setup/draft", { method: "POST", body: JSON.stringify({ route }) });
    ownerSetupState.draft = result.draft;
    renderOwnerSetup(ownerSetupState);
    ownerSetupMessage("Source choice saved on this boat computer.", "ok");
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else ownerSetupMessage(error.message, "fail");
  }
});
$("#owner-setup-clear").addEventListener("click", async () => {
  try {
    await api("/api/owner-setup/clear", { method: "POST", body: "{}" });
    $("#owner-setup-source").value = "";
    $("#owner-setup-guidance").textContent = "";
    $("#owner-setup-save").disabled = true;
    await loadOwnerSetup();
    ownerSetupMessage("Your saved source choice was cleared. Choose a source to start again.", "ok");
  } catch (error) {
    if (error.status === 401) requireReauth("Your session ended.");
    else ownerSetupMessage(error.message, "fail");
  }
});
$("#owner-setup-resume").addEventListener("click", loadOwnerSetup);
$("#owner-setup-features").addEventListener("click", (event) => {
  const button = event.target.closest("[data-owner-setting]");
  if (!button) return;
  selectTab("settings");
  const field = document.getElementById(`setting-${button.dataset.ownerSetting}`);
  const section = field?.closest("details");
  if (section) section.open = true;
  field?.focus();
});
