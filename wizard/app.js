const state={secrets:{PANEL_PASSPHRASE:'',PANEL_PASSPHRASE2:'',CHAT_PASSPHRASE:'',CHAT_PASSPHRASE2:''},passphraseTyped:{panel:false,chat:false},invalidToken:false,step:0,system:null,sysStatus:'none',saving:false,done:null,checks:[],fieldErrors:{},values:{BOAT_NAME:'My Boat',BOAT_TYPE:'Motor vessel',BOAT_TIMEZONE:Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC',BOAT_UNITS:'us_customary',VESSELSTACK_USER:'boat',SIGNALK_MODE:'docker',SIGNALK_URL:'http://127.0.0.1:3000',SIGNALK_VESSELTWIN_PRELOAD:'true',SIGNALK_DATAPATH_AUTOCONFIG:'true',SOCKETCAN_ENABLE:'false',AIS_ENABLE:'false',VESSELSTACK_FIREWALL_ENABLE:'false',VESSELSTACK_UNTRUSTED_INTERFACE:'wlan0',LAN_ACCESS:'dashboards',CONTROL_PANEL_HOST:'127.0.0.1'}};
const SESSION_KEY = "vesselstack-wizard-v1";
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;
const fragment = new URLSearchParams(location.hash.slice(1));
const providedTokens = fragment.getAll("token");
const explicitToken = providedTokens.length > 0;
const defaults = { ...state.values };

const syncFields=['BOAT_NAME','BOAT_TYPE','BOAT_TIMEZONE','BOAT_UNITS','VESSELSTACK_USER','VESSELSTACK_ROOT','VESSELSTACK_DATA','VESSELSTACK_BACKUP','SIGNALK_MODE','SIGNALK_URL','SOCKETCAN_INTERFACE','VESSELSTACK_UNTRUSTED_INTERFACE','LAN_ACCESS','CONTROL_PANEL_HOST'];
const syncChecks=['SIGNALK_VESSELTWIN_PRELOAD','SIGNALK_DATAPATH_AUTOCONFIG','SIGNALK_MARINE_BUNDLE','SOCKETCAN_ENABLE','AIS_ENABLE','VESSELSTACK_FIREWALL_ENABLE'];

function clearDraft() {
  try { sessionStorage.removeItem(SESSION_KEY); } catch { /* Storage is unavailable. */ }
}

function readDraft() {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw);
    if (saved?.version === 1 && typeof saved.token === "string" && TOKEN_PATTERN.test(saved.token)) return saved;
    clearDraft();
  } catch { clearDraft(); }
  return null;
}

const saved = readDraft();
let token = explicitToken
  ? (providedTokens.length === 1 && TOKEN_PATTERN.test(providedTokens[0]) ? providedTokens[0] : "")
  : (saved?.token || "");
if (explicitToken && token !== saved?.token) clearDraft();
if (explicitToken && !token) state.invalidToken = true;
if (location.hash) history.replaceState(null, "", location.pathname + location.search);

function persist() {
  if (!token || state.done) return;
  const values = {};
  for (const key of [...syncFields, ...syncChecks]) {
    if (typeof state.values[key] === "string" && state.values[key].length <= 4096) values[key] = state.values[key];
  }
  const passphrases = {
    panel: state.passphraseTyped.panel || Boolean(state.secrets.PANEL_PASSPHRASE || state.secrets.PANEL_PASSPHRASE2),
    chat: state.passphraseTyped.chat || Boolean(state.secrets.CHAT_PASSPHRASE || state.secrets.CHAT_PASSPHRASE2),
  };
  try {
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ version: 1, token, values, step: state.step, checks: state.checks, passphrases }));
  } catch {
    clearDraft();
    state.storageUnavailable = true;
  }
}

function restore() {
  if (!token || saved?.token !== token || !Number.isInteger(saved.step) || saved.step < 0 || saved.step >= pages.length) return;
  for (const key of syncFields) {
    const value = saved.values?.[key];
    if (typeof value === "string" && value.length <= 4096) state.values[key] = value;
  }
  for (const key of syncChecks) {
    const value = saved.values?.[key];
    if (value === "true" || value === "false") state.values[key] = value;
  }
  if (Array.isArray(saved.checks)) state.checks = saved.checks.slice(0, hardware.length).map(value => value === true);
  state.step = saved.step;
  state.passphraseTyped = { panel: saved.passphrases?.panel === true, chat: saved.passphrases?.chat === true };
  if (state.step === pages.length - 1 && needsPassphrase()) state.step = stepNames.indexOf("Network");
}

function needsPassphrase() {
  return (state.passphraseTyped.panel && !state.secrets.PANEL_PASSPHRASE)
    || (state.passphraseTyped.chat && !state.secrets.CHAT_PASSPHRASE);
}

const esc=v=>String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
const stepNames=['Preflight','Hardware','Vessel','Storage','Signal K','Network','Review'];
const unitChoices=[['us_customary','US customary (feet, °F, psi, US gallons)'],['metric','Metric (metres, °C, kPa, litres)']];
const modeChoices=[['docker','Install managed Docker Signal K'],['existing','Use an existing Signal K server'],['native','Install native Signal K']];
const modeSummary={docker:'built-in (Docker)',existing:'existing server',native:'native on this Pi'};
const panelChoices=[['127.0.0.1','This Pi only (SSH tunnel)'],['0.0.0.0','Trusted network (access token required)']];
const lanChoices=[['local','Only this Pi (SSH tunnel for everything)','Grafana, Home page, Boat Chat and Home Assistant listen on this Pi only (Home Assistant through a managed http block in its configuration.yaml). Signal K (3000) runs in a host-network container whose server has no bind-address setting, so it still listens on every interface; limit it with the firewall’s strict mode.'],['dashboards','Dashboards on the boat network (recommended)','Grafana, Home page, Boat Chat (needs its access token), Home Assistant and Signal K are reachable on your boat network; InfluxDB, Prometheus and MQTT stay on this Pi.'],['all','Dashboards plus MQTT, InfluxDB, Prometheus on the network','Also InfluxDB (API token), MQTT (password) and Prometheus (no login at all) are open to every device on the network. Turn on the firewall (and keep Ethernet or a VPN as your way in), or use the “dashboards” option.']];
const hardware=['Raspberry Pi 5 (8 GB recommended)','High-endurance USB 3 SSD (256 GB+)','Pi 5 active cooling','10–32 V marine DC/DC power supply','Isolated CAN interface for NMEA 2000','Micro-C drop cable and terminated backbone','Ventilated splash-resistant enclosure','Ethernet cable or configured Wi-Fi'];
const noTokenMessage='This page was opened without its access token, so it cannot save anything. Open the full address printed in the terminal (it ends in #token=…) to continue.';
const URL_RE=/^https?:\/\/[A-Za-z0-9_.-]+(:[0-9]{1,5})?(\/[A-Za-z0-9_.\/-]*)?$/;
const IFACE_RE=/^[A-Za-z][A-Za-z0-9_.-]{0,14}$/;
const labelOf=(list,value)=>{const c=list.find(x=>x[0]===value);return c?c[1]:value};
const field=(id,label,value,help)=>{const error=state.fieldErrors[id],described=[help&&`${id}-help`,error&&`${id}-error`].filter(Boolean).join(' ');return `<label for="${id}">${label}</label><input id="${id}" value="${esc(value)}"${described?` aria-describedby="${described}"`:''}${error?' aria-invalid="true"':''}>${help?`<p class="hint" id="${id}-help">${help}</p>`:''}${error?`<p class="field-error" id="${id}-error" role="alert">${esc(error)}</p>`:''}`};
const pwField=(id,label)=>`<label for="${id}">${label}</label><input id="${id}" type="password" autocomplete="new-password" value="${esc(state.secrets[id])}">`;
const selectField = (id, label, list, value) => {
  const error = state.fieldErrors[id];
  const attributes = error ? ` aria-invalid="true" aria-describedby="${id}-error"` : "";
  return `<label for="${id}">${label}</label><select id="${id}"${attributes}>${list.map(choice => `<option value="${esc(choice[0])}"${choice[0] === value ? " selected" : ""}>${esc(choice[1])}</option>`).join("")}</select>${error ? `<p class="field-error" id="${id}-error" role="alert">${esc(error)}</p>` : ""}`;
};
const checkChoice=(id,title,text)=>`<div class="choice"><input id="${id}" type="checkbox"${state.values[id]==='true'?' checked':''} aria-describedby="${id}-help"><label for="${id}"><strong>${title}</strong></label><p id="${id}-help">${text}</p></div>`;
function lanText(){const c=lanChoices.find(x=>x[0]===state.values.LAN_ACCESS)||lanChoices[1];return c[2]+' The Control Panel has its own access choice below.'}
function lanWarning(){if(state.values.LAN_ACCESS==='local'||state.values.VESSELSTACK_FIREWALL_ENABLE!=='true')return '';const i=esc(state.values.VESSELSTACK_UNTRUSTED_INTERFACE||'wlan0');return `<strong>Warning:</strong> the firewall is on and treats ${i} as untrusted. Devices that reach this Pi over ${i} (usually Wi-Fi) are blocked from Grafana, InfluxDB, Prometheus, MQTT, Node-RED, NMEA 0183 (10110), Signal K, Home Assistant, Boat Chat and the Control Panel. If this Pi is on your network over ${i}, those services will not be reachable from other devices: change the untrusted interface above, or turn the firewall off.`}
const panel=document.querySelector('#panel'),status=document.querySelector('#status'),next=document.querySelector('#next'),back=document.querySelector('#back');
const pages=[
()=>{const s=state.system||{},st=state.sysStatus;let body;if(st==='ok')body=`<div class="grid"><div class="card"><strong>Host</strong>${esc(s.architecture||'unknown')} · ${esc(s.memory_gib||'?')} GiB RAM<br><span class="${s.docker&&s.compose?'ok':'warn'}">${s.docker&&s.compose?'✓ Docker Compose ready':'! Docker Compose is not ready'}</span></div><div class="card"><strong>Network interfaces</strong>${esc((s.interfaces||[]).join(', ')||'none found')}<br><span class="${s.can0?'ok':'warn'}">${s.can0?'✓ can0 detected':'○ can0 not enabled yet'}</span></div></div>`;else if(st==='loading')body='<p class="card">Checking this Pi…</p>';else if(st==='failed')body='<p class="callout" role="alert">Could not read the system details. You can still continue; the checks are for information only.</p>';else body=`<p class="callout" role="alert">${esc(state.invalidToken?rejectedLink:noTokenMessage)}</p>`;return `<h2 tabindex="-1">Preflight at a glance</h2><p class="lead">${s.installer?'Save your configuration here, then return to the installer in your terminal.':'Save your configuration here to get the install commands.'}</p>${body}<p class="lead">This assistant never changes boot firmware, network rules, or attached marine hardware.</p>`},
()=>`<h2 tabindex="-1">Hardware checklist</h2><p class="lead">Confirm the dry, fused, serviceable computer installation before software setup. This list is for your reference only: it is kept while you use the wizard but is not saved to the configuration and does not block setup.</p><div class="grid">${hardware.map((x,i)=>`<div class="card tick"><input class="hw" id="hw-${i}" type="checkbox"${state.checks[i]?' checked':''}><label for="hw-${i}">${esc(x)}</label></div>`).join('')}</div>`,
()=>`<h2 tabindex="-1">Name the vessel</h2><p class="lead">Public identifiers are optional and remain on this Pi.</p><div class="grid"><div>${field('BOAT_NAME','Boat name',state.values.BOAT_NAME)}${field('BOAT_TYPE','Boat type',state.values.BOAT_TYPE,'For example Motor vessel, Sailing yacht or Catamaran.')}</div><div>${field('BOAT_TIMEZONE','Timezone (for example Europe/Lisbon)',state.values.BOAT_TIMEZONE)}${selectField('BOAT_UNITS','Units',unitChoices,state.values.BOAT_UNITS)}<p class="hint">Speeds stay in knots and distances in nautical miles either way.</p></div></div>`,
()=>`<h2 tabindex="-1">Storage and service account</h2><p class="lead">Keep data separate from the checkout and backups on removable media.</p><div class="grid"><div>${field('VESSELSTACK_USER','Linux service account',state.values.VESSELSTACK_USER||'boat')}${field('VESSELSTACK_ROOT','Application path',state.values.VESSELSTACK_ROOT||'/opt/vesselstack')}</div><div>${field('VESSELSTACK_DATA','Data path',state.values.VESSELSTACK_DATA||'/opt/vesselstack-data')}${field('VESSELSTACK_BACKUP','Backup path',state.values.VESSELSTACK_BACKUP||'/media/vesselstack-backup/backups')}</div></div>`,
()=>`<h2 tabindex="-1">Signal K and NMEA 2000</h2><p class="lead">An isolated CAN interface is preferred (safest); a non-isolated one such as the PiCAN-M works with caveats (see docs/BOM.md). Enable it only after its vendor overlay is installed and <code>can0</code> appears.</p>${selectField('SIGNALK_MODE','Signal K installation',modeChoices,state.values.SIGNALK_MODE)}<div id="signalk-url-row"${state.values.SIGNALK_MODE==='existing'?'':' hidden'}>${field('SIGNALK_URL','Address of your Signal K server',state.values.SIGNALK_URL,'For example http://127.0.0.1:3000, or another computer on the boat network.')}</div>${checkChoice('SIGNALK_VESSELTWIN_PRELOAD','Preload VesselTwin plugin','Managed modes install the pinned plugin; existing Signal K is never changed.')}${checkChoice('SIGNALK_DATAPATH_AUTOCONFIG','Configure the Signal K data path','Managed modes install the pinned signalk-to-influxdb2 plugin, add the CAN provider and give the plugin its own InfluxDB token, so history and the Boat overview dashboard fill without manual steps. Existing Signal K is never changed.')}${state.values.SIGNALK_MODE!=='existing'?checkChoice('SIGNALK_MARINE_BUNDLE','Marine essentials bundle','Managed modes only: NMEA 0183 on port 10110 for chartplotter apps, anchor alarm, automatic logbook, KIP and Freeboard-SK. Off by default; needs internet during install.'):''}${checkChoice('SOCKETCAN_ENABLE','Enable SocketCAN / NMEA 2000','Requires a CAN interface (isolated preferred; see docs/BOM.md), a correctly powered and terminated backbone, and <code>can0</code> before preflight.')}${field('SOCKETCAN_INTERFACE','CAN interface',state.values.SOCKETCAN_INTERFACE||'can0')}<p class="callout"><strong>Warning:</strong> never power the Pi from two sources. Leave termination disabled on a normal drop connection.</p>`,
()=>`<h2 tabindex="-1">Optional inputs and network policy</h2><p class="lead">After installation, use Control Panel Settings on the installed system; choose Save, then Apply where appropriate.</p>${checkChoice('AIS_ENABLE','USB AIS receiver','Requires a connected receiver under <code>/dev/bus/usb</code>.')}${checkChoice('VESSELSTACK_FIREWALL_ENABLE','Block administration ports on Wi-Fi','Enable only after confirming the interface and an alternate administration path.')}<div id="iface-row"${state.values.VESSELSTACK_FIREWALL_ENABLE==='true'?'':' hidden'}>${field('VESSELSTACK_UNTRUSTED_INTERFACE','Untrusted network interface',state.values.VESSELSTACK_UNTRUSTED_INTERFACE,'The interface to protect, usually the Wi-Fi adapter. wlan0 is the usual name of the Pi’s built-in Wi-Fi; wired Ethernet is usually eth0.')}</div><h3 id="lan-heading">Who should be able to reach the dashboards?</h3><select id="LAN_ACCESS" aria-labelledby="lan-heading">${lanChoices.map(c=>`<option value="${c[0]}"${c[0]===state.values.LAN_ACCESS?' selected':''}>${esc(c[1])}</option>`).join('')}</select><p id="lan-note" class="${state.values.LAN_ACCESS==='all'?'warn':''}">${lanText()}</p><p id="lan-warning" class="callout" ${lanWarning()?'':'hidden'}>${lanWarning()}</p><p class="lead">You can change this later with: <code>sudo vesselstackctl lan</code></p><h3 id="panel-heading">Who can open the Control Panel?</h3><select id="CONTROL_PANEL_HOST" aria-labelledby="panel-heading">${panelChoices.map(c=>`<option value="${c[0]}"${c[0]===state.values.CONTROL_PANEL_HOST?' selected':''}>${esc(c[1])}</option>`).join('')}</select><p class="lead">This affects the Control Panel only; strict firewall rules may block it. The wizard never relaxes the firewall.</p><h3 id="signin-heading">Sign-in passphrases (optional)</h3><p class="lead">Choose a passphrase to unlock the Control Panel (at least 12 characters) and a different crew passphrase for Boat Chat (at least 8). Leave both empty to skip: you can set them later with <code>sudo vesselstackctl passphrase set panel</code> and <code>sudo vesselstackctl passphrase set chat</code>. Only a salted hash is saved; the passphrase itself is never written to disk.</p><div class="grid"><div>${pwField('PANEL_PASSPHRASE','Control Panel passphrase')}${pwField('PANEL_PASSPHRASE2','Repeat it')}</div><div>${pwField('CHAT_PASSPHRASE','Boat Chat crew passphrase')}${pwField('CHAT_PASSPHRASE2','Repeat it')}</div></div>`,
()=>{const v=state.values,d=state.done;const done=d?.installer?`<div class="callout saved" role="status"><strong>Configuration saved</strong>. Return to the terminal where you started the installer. It will check your settings and show what happens next.</div>`:d?`<div class="callout saved" role="status"><strong>Configuration saved</strong> to <code>${esc(d.saved)}</code> (mode 600). Nothing has been installed yet. Next, from the VesselStack folder on the Pi:<pre>sudo ./install.sh --config ${esc(d.saved)} --dry-run\nsudo ./install.sh --config ${esc(d.saved)} --start\nsudo vesselstackctl doctor</pre>The first command only checks and renders; the second installs and starts the services. If the wizard has stopped by itself, that is expected.</div>`:'';return `<h2 tabindex="-1">Ready to create the configuration</h2><p class="lead">The file is written beside the installer with mode 600. Credentials, including the Boat Chat access token, are generated during installation.</p><div class="grid"><div class="card"><strong>Vessel</strong>${esc(v.BOAT_NAME)}<br>${esc(v.BOAT_TIMEZONE)} · ${esc(labelOf(unitChoices,v.BOAT_UNITS).split(' (')[0])}</div><div class="card"><strong>Data source</strong>Signal K: ${esc(modeSummary[v.SIGNALK_MODE]||v.SIGNALK_MODE)}${v.SIGNALK_MODE==='existing'?' at '+esc(v.SIGNALK_URL):''}<br>NMEA 2000 (CAN): ${v.SOCKETCAN_ENABLE==='true'?'enabled':'not enabled'}</div><div class="card"><strong>Dashboards</strong>${esc(labelOf(lanChoices,v.LAN_ACCESS))}</div><div class="card"><strong>Control Panel</strong>${esc(labelOf(panelChoices,v.CONTROL_PANEL_HOST))}<br>Firewall: ${v.VESSELSTACK_FIREWALL_ENABLE==='true'?'on ('+esc(v.VESSELSTACK_UNTRUSTED_INTERFACE)+' untrusted)':'off'}</div></div>${done}<p>Read <code>docs/INSTALLATION.md</code> before connecting the NMEA backbone.</p>`}];
const rejectedLink = "This terminal link is no longer valid. Open the fresh link printed in the terminal.";
restore();
persist();

function clearRejectedToken() {
  clearDraft();
  token = "";
  state.invalidToken = true;
  state.sysStatus = "none";
  state.step = 0;
  state.values = { ...defaults };
  state.checks = [];
  for (const key of Object.keys(state.secrets)) state.secrets[key] = "";
  state.passphraseTyped = { panel: false, chat: false };
  draw();
}

async function loadSystem() {
  state.sysStatus = "loading";
  try {
    const response = await fetch("/api/system", { headers: { "X-Wizard-Token": token } });
    if (response.status === 403) { clearRejectedToken(); return; }
    if (!response.ok) throw new Error("Status " + response.status);
    state.system = await response.json();
    state.sysStatus = "ok";
  } catch { state.sysStatus = "failed"; }
  if (state.step === 0) draw();
}

function sync() {
  for (const key of syncFields) {
    const input = document.getElementById(key);
    if (input) state.values[key] = input.value;
  }
  for (const key of syncChecks) {
    const input = document.getElementById(key);
    if (input) state.values[key] = String(input.checked);
  }
  for (const key of Object.keys(state.secrets)) {
    const input = document.getElementById(key);
    if (input) state.secrets[key] = input.value;
  }
  panel.querySelectorAll(".hw").forEach((input, index) => { state.checks[index] = input.checked; });
}

const FIELD_STEPS={BOAT_NAME:2,BOAT_TYPE:2,BOAT_TIMEZONE:2,BOAT_UNITS:2,VESSELSTACK_USER:3,VESSELSTACK_ROOT:3,VESSELSTACK_DATA:3,VESSELSTACK_BACKUP:3};
const PLAIN_VALUE_RE=/^[A-Za-z0-9 _.,:/@()+\-]*$/;
const SHARED_DATA_PATHS = new Set(["/", "/var/lib", "/srv", "/opt", "/usr", "/etc", "/var", "/mnt", "/media", "/tmp", "/boot", "/dev"]);
const VALUE_CHARACTERS = "Use letters A–Z, numbers, spaces or these symbols: _ . , : / @ + ( ) -";
const WIZARD_FIELD_HELP = {
  BOAT_NAME: "Use up to 60 letters A–Z, numbers, spaces, periods, underscores or hyphens.",
  BOAT_TYPE: VALUE_CHARACTERS,
  BOAT_TIMEZONE: "Enter a timezone such as UTC or America/Los_Angeles.",
  BOAT_UNITS: "Choose US customary or metric.",
  VESSELSTACK_USER: "Enter a dedicated service account such as boat.",
  VESSELSTACK_ROOT: "Enter an absolute application path such as /opt/vesselstack.",
  VESSELSTACK_DATA: "Enter a dedicated data folder such as /opt/vesselstack-data.",
  VESSELSTACK_BACKUP: "Enter a backup path such as /media/vesselstack-backup/backups.",
};

function validateVesselStorage() {
  const values = state.values;
  const fields = Object.keys(FIELD_STEPS).filter(id => FIELD_STEPS[id] === state.step);
  const pathIsValid = value => /^\/[A-Za-z0-9._/-]*$/.test(value)
    && !value.split("/").includes("..") && (value === "/" || !value.endsWith("/"));
  for (const id of fields) delete state.fieldErrors[id];
  for (const id of fields) {
    const value = values[id].trim();
    let valid = PLAIN_VALUE_RE.test(value);
    if (id === "BOAT_NAME") valid = /^[A-Za-z0-9_. -]{1,60}$/.test(value);
    if (["BOAT_TIMEZONE", "VESSELSTACK_USER", "VESSELSTACK_BACKUP"].includes(id)) valid = valid && Boolean(value);
    if (id === "BOAT_UNITS") valid = unitChoices.some(([key]) => key === value);
    if (id === "VESSELSTACK_USER") valid = valid && value !== "root";
    if (id === "VESSELSTACK_ROOT") valid = pathIsValid(value);
    if (id === "VESSELSTACK_DATA") valid = pathIsValid(value) && !SHARED_DATA_PATHS.has(value);
    if (!valid) {
      state.fieldErrors[id] = WIZARD_FIELD_HELP[id];
      return "Check the highlighted field.";
    }
  }
  return "";
}
function problem(){const v=state.values;if(!token)return state.invalidToken?rejectedLink:noTokenMessage;if(state.step===2||state.step===3){const issue=validateVesselStorage();if(issue)return issue}if(state.step===4){if(v.SIGNALK_MODE==='existing'&&!URL_RE.test(v.SIGNALK_URL))return 'Enter the Signal K address as http://host:port, for example http://127.0.0.1:3000.';if(v.SOCKETCAN_ENABLE==='true'&&!IFACE_RE.test(v.SOCKETCAN_INTERFACE))return 'The CAN interface name uses letters, digits, dot, underscore or hyphen (up to 15 characters), for example can0.'}if(state.step===5&&v.VESSELSTACK_FIREWALL_ENABLE==='true'&&!IFACE_RE.test(v.VESSELSTACK_UNTRUSTED_INTERFACE))return 'The untrusted interface name uses letters, digits, dot, underscore or hyphen (up to 15 characters), for example wlan0.';if(state.step===5){const c=state.secrets;if(state.passphraseTyped.panel&&!c.PANEL_PASSPHRASE)return 'Re-enter the Control Panel passphrase before saving; it is never restored from the browser.';if(state.passphraseTyped.chat&&!c.CHAT_PASSPHRASE)return 'Re-enter the Boat Chat passphrase before saving; it is never restored from the browser.';if(c.PANEL_PASSPHRASE||c.PANEL_PASSPHRASE2){if(c.PANEL_PASSPHRASE.length<12)return 'The Control Panel passphrase needs at least 12 characters.';if(c.PANEL_PASSPHRASE!==c.PANEL_PASSPHRASE2)return 'The two Control Panel passphrases differ.'}if(c.CHAT_PASSPHRASE||c.CHAT_PASSPHRASE2){if(c.CHAT_PASSPHRASE.length<8)return 'The Boat Chat passphrase needs at least 8 characters.';if(c.CHAT_PASSPHRASE!==c.CHAT_PASSPHRASE2)return 'The two Boat Chat passphrases differ.'}if(c.PANEL_PASSPHRASE&&c.PANEL_PASSPHRASE===c.CHAT_PASSPHRASE)return 'Choose different passphrases for the Control Panel and Boat Chat.'}return ''}
function showProgress() {
  status.className = "";
  status.textContent = token
    ? `Step ${state.step + 1} of ${pages.length}: ${stepNames[state.step]}${state.storageUnavailable ? ". Keep this tab open. The browser could not save a draft." : ""}`
    : (state.invalidToken ? rejectedLink : noTokenMessage);
}

function skipPassphrases() {
  for (const key of Object.keys(state.secrets)) state.secrets[key] = "";
  state.passphraseTyped = { panel: false, chat: false };
  persist();
  draw();
  document.querySelector("#PANEL_PASSPHRASE").focus();
}

function draw() {
  document.querySelector("#steps").innerHTML = "<ol>" + stepNames.map((name, index) =>
    `<li class="${index < state.step ? "done" : ""}${index === state.step ? " active" : ""}"${index === state.step ? ' aria-current="step"' : ""}><span class="num" aria-hidden="true">${index + 1}</span><span class="name"><span class="vh">Step ${index + 1}: </span>${name}</span></li>`).join("") + "</ol>";
  panel.innerHTML = pages[state.step]();
  if (state.step === 5 && needsPassphrase()) {
    document.querySelector("#signin-heading").insertAdjacentHTML("afterend",
      '<div class="callout"><p>Re-enter your passphrases after refreshing. Your other answers are ready to review.</p><button type="button" class="secondary" id="skip-passphrases">Skip passphrase setup</button></div>');
    document.querySelector("#skip-passphrases").onclick = skipPassphrases;
  }
  back.disabled = state.step === 0 || state.saving || Boolean(state.done?.finished);
  next.disabled = !token || state.saving || Boolean(state.done?.finished);
  next.textContent = state.done?.finished ? "Saved" : state.saving ? "Saving…" : state.step === pages.length - 1 ? "Save configuration" : "Continue";
  showProgress();

  const lan = document.querySelector("#LAN_ACCESS");
  const firewall = document.querySelector("#VESSELSTACK_FIREWALL_ENABLE");
  const iface = document.querySelector("#VESSELSTACK_UNTRUSTED_INTERFACE");
  function refreshNetwork() {
    sync();
    const note = document.querySelector("#lan-note");
    const warning = document.querySelector("#lan-warning");
    note.textContent = lanText();
    note.className = state.values.LAN_ACCESS === "all" ? "warn" : "";
    warning.innerHTML = lanWarning();
    warning.hidden = !warning.innerHTML;
    document.querySelector("#iface-row").hidden = !firewall.checked;
  }
  if (lan) {
    lan.addEventListener("change", refreshNetwork);
    firewall.addEventListener("change", refreshNetwork);
    iface.addEventListener("input", refreshNetwork);
  }
  const mode = document.querySelector("#SIGNALK_MODE");
  mode?.addEventListener("change", () => {
    document.querySelector("#signalk-url-row").hidden = mode.value !== "existing";
  });
}

function storeCurrentStep() {
  const storageUnavailable = state.storageUnavailable;
  sync();
  persist();
  if (state.storageUnavailable && !storageUnavailable) showProgress();
}

panel.addEventListener("input", storeCurrentStep);
panel.addEventListener("change", storeCurrentStep);
window.addEventListener("hashchange", () => {
  if (new URLSearchParams(location.hash.slice(1)).has("token")) location.reload();
});

function focusHeading() {
  panel.querySelector("h2")?.focus();
}

back.onclick = () => {
  sync();
  state.step--;
  state.done = null;
  persist();
  draw();
  focusHeading();
};

next.onclick = async () => {
  sync();
  const issue = problem();
  if (issue) {
    draw();
    status.className = "error";
    status.textContent = issue;
    const invalid = Object.keys(state.fieldErrors).find(id => FIELD_STEPS[id] === state.step);
    document.getElementById(invalid)?.focus();
    return;
  }
  if (state.step < pages.length - 1) {
    state.step++;
    persist();
    draw();
    focusHeading();
    return;
  }

  state.saving = true;
  next.disabled = true;
  back.disabled = true;
  next.textContent = "Saving…";
  status.className = "";
  status.textContent = "Saving…";
  try {
    const values = { ...state.values };
    if (state.secrets.PANEL_PASSPHRASE) values.PANEL_PASSPHRASE = state.secrets.PANEL_PASSPHRASE;
    if (state.secrets.CHAT_PASSPHRASE) values.CHAT_PASSPHRASE = state.secrets.CHAT_PASSPHRASE;
    const response = await fetch("/api/save", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Wizard-Token": token },
      body: JSON.stringify({ values }),
    });
    if (response.status === 403) {
      state.saving = false;
      clearRejectedToken();
      return;
    }
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.saved) {
      const fieldErrors = result.fieldErrors && typeof result.fieldErrors === "object" ? result.fieldErrors : {};
      const allowed = Object.keys(FIELD_STEPS);
      const message = typeof result.error === "string" ? result.error : "";
      const field = /^(?:Invalid value for |Invalid )?([A-Z_]+)(?=:| is required$|$)/.exec(message)?.[1];
      const mapped = allowed.find(id => typeof fieldErrors[id] === "string")
        || allowed.find(id => id === field);
      if (mapped) {
        state.fieldErrors[mapped] = WIZARD_FIELD_HELP[mapped];
        state.step = FIELD_STEPS[mapped];
        state.saving = false;
        persist();
        draw();
        status.className = "error";
        status.textContent = "Check the highlighted field before saving.";
        document.getElementById(mapped)?.focus();
        return;
      }
      throw new Error(result.error || `The wizard answered with status ${response.status}.`);
    }
    state.done = { saved: result.saved, finished: result.finished, installer: result.installer };
    clearDraft();
    for (const key of Object.keys(state.secrets)) state.secrets[key] = "";
    state.passphraseTyped = { panel: false, chat: false };
    state.saving = false;
    draw();
    status.textContent = "Configuration saved.";
    const receipt = panel.querySelector(".saved");
    receipt?.setAttribute("tabindex", "-1");
    receipt?.focus();
  } catch (error) {
    state.saving = false;
    draw();
    status.className = "error";
    status.textContent = "Could not save: " + (error?.message || "the wizard could not be reached. Is it still running in the terminal?");
  }
};

if (token) loadSystem();
draw();
