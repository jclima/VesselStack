// "Finish setup" card on Home. Status only: every button here moves to another tab, and the one terminal command
// is shown as text to copy. Nothing on this card runs a command or changes a setting.
let firstRunSession = null;
const firstRunTabs = ["home", "apps", "equipment", "setup", "settings", "backups", "displays", "updates", "maintenance"];
const firstRunLabels = { done: "Done", todo: "To do", unknown: "Couldn't check", checking: "Checking…" };
// A slow check reports "checking"; ask again every 1.5 s, at most 12 times, so the card settles without a reload.
const FIRST_RUN_POLL_MS = 1500;
const FIRST_RUN_POLL_MAX = 12;
let firstRunTimer = 0;

function firstRunAction(action) {
  if (!action) return "";
  if (action.kind === "link" && firstRunTabs.includes(action.tab)) {
    const anchor = /^[a-z][a-z0-9-]*$/.test(action.anchor || "") ? ` data-anchor="${escapeHtml(action.anchor)}"` : "";
    return `<button type="button" class="linklike" data-tab-link="${escapeHtml(action.tab)}"${anchor}>${escapeHtml(action.label)} &rarr;</button>`;
  }
  if (action.kind === "instruction") {
    return `<p class="small">${escapeHtml(action.text)}</p>${action.command ? `<code>${escapeHtml(action.command)}</code>` : ""}`;
  }
  return "";
}

function renderFirstRun(data) {
  const card = $("#first-run");
  const steps = Array.isArray(data?.steps) ? data.steps : [];
  const moreWasOpen = card.querySelector?.(".first-run-more")?.open;
  // A hidden card is never brought back while every step is done or still being checked: a boat that is fully set up
  // must not see it flash while a slow check runs. Only a real To do or a "couldn't check" opens it.
  const settled = steps.every((step) => step.state === "done" || step.state === "checking");
  if (!steps.length || data.complete || (card.hidden && settled)) {
    card.hidden = true;
    $("#first-run-steps").innerHTML = "";
    return;
  }
  const busy = steps.some((step) => step.state === "checking");
  $("#first-run-intro").textContent = busy ? "Checking your setup…" : data.remaining === 1 ? "One step is left." : `${data.remaining} steps are left.`;
  const stepMarkup = (step) => {
    const state = firstRunLabels[step.state] ? step.state : "unknown";
    return `<li class="first-run-step ${state}"><div class="top"><strong>${escapeHtml(step.label)}</strong><span class="status">${escapeHtml(firstRunLabels[state])}</span></div><p class="small muted">${escapeHtml(step.detail || "")}</p>${firstRunAction(step.action)}</li>`;
  };
  const firstIndex = ["todo", "unknown", "checking"].map((state) => steps.findIndex((step) => step.state === state)).find((index) => index >= 0) ?? -1;
  const index = firstIndex === -1 ? 0 : firstIndex;
  const first = steps[index];
  const rest = steps.filter((_, stepIndex) => stepIndex !== index);
  $("#first-run-steps").innerHTML = first ? stepMarkup(first) + (rest.length ? `<li class="first-run-more-wrap"><details class="first-run-more"${moreWasOpen ? " open" : ""}><summary>Other steps (${rest.length})</summary><ol>${rest.map(stepMarkup).join("")}</ol></details></li>` : "") : "";
  card.hidden = false;
}

// Called by app.js whenever Home is shown (tab selection and unlock). Home is the only place the card lives.
async function loadFirstRun(attempt = 0) {
  clearTimeout(firstRunTimer);
  const session = state.session;
  if (firstRunSession === session && attempt === 0) return null;
  firstRunSession = session;
  let again = false;
  try {
    const data = await api("/api/first-run");
    if (session !== state.session) return null;
    renderFirstRun(data);
    again = Boolean(data?.checking) && attempt < FIRST_RUN_POLL_MAX;
    return true;
  } catch (error) {
    if (session !== state.session) return null;
    // The card is a convenience. A failed check hides it rather than adding another error to Home.
    renderFirstRun(null);
    if (error.status === 401) requireReauth("Your session ended.");
    return false;
  } finally {
    if (firstRunSession === session) firstRunSession = null;
    if (again && session === state.session && !$("#home").hidden) {
      firstRunTimer = setTimeout(() => loadFirstRun(attempt + 1), FIRST_RUN_POLL_MS);
    }
  }
}

// A remembered device may have unlocked before this script finished loading.
if (!$("#app").hidden && !$("#home").hidden) loadFirstRun();
