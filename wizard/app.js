const state={secrets:{PANEL_PASSPHRASE:'',PANEL_PASSPHRASE2:'',CHAT_PASSPHRASE:'',CHAT_PASSPHRASE2:''},passphraseTyped:{panel:false,chat:false},intent:'first-reading',accessMode:'custom',invalidToken:false,step:0,system:null,sysStatus:'none',saving:false,done:null,advancedOpen:false,invalidSecret:null,fieldErrors:{},signalkChoiceTouched:false,signalkAutoSelected:false,values:{BOAT_NAME:'My Boat',BOAT_TYPE:'Motor vessel',BOAT_TIMEZONE:Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC',BOAT_UNITS:'us_customary',VESSELSTACK_USER:'boat',SIGNALK_MODE:'docker',SIGNALK_URL:'http://127.0.0.1:3000',SIGNALK_VESSELTWIN_PRELOAD:'true',SIGNALK_DATAPATH_AUTOCONFIG:'true',SOCKETCAN_ENABLE:'false',AIS_ENABLE:'false',VESSELSTACK_FIREWALL_ENABLE:'false',VESSELSTACK_UNTRUSTED_INTERFACE:'wlan0',LAN_ACCESS:'dashboards',CONTROL_PANEL_HOST:'0.0.0.0',SECURE_APP_ACCESS:'false'}};
const SESSION_KEY = "vesselstack-wizard-v1";
const TOKEN_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;
const fragment = new URLSearchParams(location.hash.slice(1));
const providedTokens = fragment.getAll("token");
const explicitToken = providedTokens.length > 0;
const defaults = { ...state.values };

const syncFields=['BOAT_NAME','BOAT_TYPE','BOAT_TIMEZONE','BOAT_UNITS','VESSELSTACK_USER','VESSELSTACK_ROOT','VESSELSTACK_DATA','VESSELSTACK_BACKUP','SIGNALK_MODE','SIGNALK_URL','SOCKETCAN_INTERFACE','VESSELSTACK_UNTRUSTED_INTERFACE','LAN_ACCESS','CONTROL_PANEL_HOST'];
const syncChecks=['SIGNALK_VESSELTWIN_PRELOAD','SIGNALK_DATAPATH_AUTOCONFIG','SIGNALK_MARINE_BUNDLE','SOCKETCAN_ENABLE','AIS_ENABLE','VESSELSTACK_FIREWALL_ENABLE','SECURE_APP_ACCESS'];

function clearDraft() {
  try { sessionStorage.removeItem(SESSION_KEY); } catch { /* Storage is unavailable. */ }
}

function readDraft() {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const saved = JSON.parse(raw);
    if (saved?.version === 1 && Number.isInteger(saved.step)) {
      // Map the old seven pages to their new homes without losing a draft.
      saved.step = [0, 0, 0, 2, 1, 2, 3][saved.step];
      saved.version = 2;
    }
    if (saved?.version === 2 && typeof saved.token === "string" && TOKEN_PATTERN.test(saved.token)) return saved;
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
    sessionStorage.setItem(SESSION_KEY, JSON.stringify({ version: 2, token, values, step: state.step, intent: state.intent, accessMode: state.accessMode, passphrases }));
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
  state.step = saved.step;
  if (["first-reading", "existing-signalk", "home-assistant", "nmea2000", "later"].includes(saved.intent)) state.intent = saved.intent;
  if (["secure", "local", "custom"].includes(saved.accessMode)) state.accessMode = saved.accessMode;
  else state.accessMode = state.values.SECURE_APP_ACCESS === "true" ? "secure" : (state.values.CONTROL_PANEL_HOST === "127.0.0.1" && state.values.LAN_ACCESS === "local" ? "local" : "custom");
  state.passphraseTyped = { panel: saved.passphrases?.panel === true, chat: saved.passphrases?.chat === true };
  if (state.step === pages.length - 1 && (needsPassphrase() || state.values.SECURE_APP_ACCESS === 'true')) state.step = 2;
}

function needsPassphrase() {
  return (state.passphraseTyped.panel && !state.secrets.PANEL_PASSPHRASE)
    || (state.passphraseTyped.chat && !state.secrets.CHAT_PASSPHRASE);
}

const esc=v=>String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
const stepNames=['Your boat','Where your data comes from','Who can open it','Review'];
const navNames=['Boat','Data','Access','Review'];
const unitChoices=[['us_customary','US customary (feet, °F, psi, US gallons)'],['metric','Metric (metres, °C, kPa, litres)']];
const modeChoices = [
  ['docker','VesselStack runs Signal K'],
  ['existing','Use your existing Signal K server'],
  ['native','Install Signal K on your computer'],
];
const panelChoices = [['127.0.0.1','This computer only'],['0.0.0.0','Boat network']];
const secureAccess = () => state.values.SECURE_APP_ACCESS === 'true';
const networkPanel = () => state.values.CONTROL_PANEL_HOST !== '127.0.0.1';
const lanChoices = [
  ['local','This computer only','Only your boat computer can open the dashboards. Signal K is still reachable on every network.'],
  ['dashboards','Devices on your boat network (recommended)','You can open the dashboards on your boat network. InfluxDB, Prometheus and MQTT stay on your boat computer.'],
  ['all','Boat network, including data services','Anyone on your network can reach Prometheus (no login at all). Turn on the firewall or share only dashboards.'],
];
const noTokenMessage='This page was opened without its access token, so it cannot save anything. Open the full address printed in the terminal (it ends in #token=…) to continue.';
const URL_RE=/^https?:\/\/[A-Za-z0-9_.-]+(:[0-9]{1,5})?(\/[A-Za-z0-9_.\/-]*)?$/;
const IFACE_RE=/^[A-Za-z][A-Za-z0-9_.-]{0,14}$/;
const labelOf=(list,value)=>{const c=list.find(x=>x[0]===value);return c?c[1]:value};
const field=(id,label,value,help)=>{const error=state.fieldErrors[id],described=[help&&`${id}-help`,error&&`${id}-error`].filter(Boolean).join(' ');return `<label for="${id}">${label}</label><input id="${id}" value="${esc(value)}"${described?` aria-describedby="${described}"`:''}${error?' aria-invalid="true"':''}>${help?`<p class="hint" id="${id}-help">${help}</p>`:''}${error?`<p class="field-error" id="${id}-error" role="alert">${esc(error)}</p>`:''}`};
const OTHER_CHOICE='__other__';
const boatTypeChoices=['Sailing yacht','Motor vessel','Motor yacht','Catamaran','Power catamaran','Trimaran','Trawler','Sportfisher','Fishing boat','Narrowboat','Houseboat','RIB','Workboat'];
const choiceIds=['BOAT_TYPE','BOAT_TIMEZONE','SOCKETCAN_INTERFACE','VESSELSTACK_UNTRUSTED_INTERFACE'];
function timeZoneChoices(){
  try {
    const zones=Intl.supportedValuesOf('timeZone');
    if(!Array.isArray(zones)||!zones.length) return [];
    return zones.includes('UTC')?[...zones]:['UTC',...zones];
  } catch { return []; }
}
const interfaceChoices=keep=>(Array.isArray(state.system?.interfaces)?state.system.interfaces:[]).filter(name=>typeof name==='string'&&keep(name));
// A list of choices plus "Other…". The text input keeps the field id, so saving,
// drafts and validation read the same value as before. No list means the plain input.
const choiceField=(id,label,options,value,help)=>{
  if(!options.length) return field(id,label,value,help);
  const error=state.fieldErrors[id],described=[help&&`${id}-help`,error&&`${id}-error`].filter(Boolean).join(' ');
  const other=!options.includes(value),aria=`${described?` aria-describedby="${described}"`:''}${error?' aria-invalid="true"':''}`;
  return `<label for="${id}-choice">${label}</label><div class="select-wrap"><select id="${id}-choice"${aria}>${options.map(o=>`<option value="${esc(o)}"${o===value?' selected':''}>${esc(o)}</option>`).join('')}<option value="${OTHER_CHOICE}"${other?' selected':''}>Other…</option></select></div><input id="${id}" aria-label="${esc(label)}, other" value="${esc(value)}"${other?'':' hidden'}${aria}>${help?`<p class="hint" id="${id}-help">${help}</p>`:''}${error?`<p class="field-error" id="${id}-error" role="alert">${esc(error)}</p>`:''}`;
};
const pwField=(id,label,required=false)=>`<label for="${id}">${label}</label><input id="${id}" type="password" autocomplete="new-password"${required?' required':''} value="${esc(state.secrets[id])}">`;
const selectField = (id, label, list, value) => {
  const error = state.fieldErrors[id];
  const attributes = error ? ` aria-invalid="true" aria-describedby="${id}-error"` : "";
  return `<label for="${id}">${label}</label><div class="select-wrap"><select id="${id}"${attributes}>${list.map(choice => `<option value="${esc(choice[0])}"${choice[0] === value ? " selected" : ""}>${esc(choice[1])}</option>`).join("")}</select></div>${error ? `<p class="field-error" id="${id}-error" role="alert">${esc(error)}</p>` : ""}`;
};
const accessChoice = (id, label, list, value) => `<label for="${id}">${label}</label><div class="select-wrap"><select id="${id}">${list.map(choice => `<option value="${esc(choice[0])}"${choice[0] === value ? " selected" : ""}>${esc(choice[1])}</option>`).join("")}</select></div>`;
const checkChoice = (id, title, text) => `<label class="choice">
  <input id="${id}" type="checkbox"${state.values[id]==='true'?' checked':''} aria-labelledby="${id}-label" aria-describedby="${id}-help">
  <span><strong id="${id}-label">${title}</strong> <span class="hint" id="${id}-help">${text}</span></span></label>`;
function lanText() {
  const choice = lanChoices.find(x=>x[0]===state.values.LAN_ACCESS) || lanChoices[1];
  return choice[2];
}
function lanWarning() {
  if (state.values.VESSELSTACK_FIREWALL_ENABLE !== 'true' || (state.values.LAN_ACCESS === 'local' && !networkPanel() && !secureAccess())) return '';
  const iface = esc(state.values.VESSELSTACK_UNTRUSTED_INTERFACE || 'wlan0');
  return `Devices that reach your boat computer over <code>${iface}</code> (usually Wi-Fi) are blocked from Grafana, InfluxDB, Prometheus, MQTT, Node-RED, NMEA 0183 (10110), Signal K, Home Assistant, Boat Chat and the Control Panel. Check which connection the firewall blocks under Advanced. Keep another way to connect.`;
}
function systemCheck() {
  const s = state.system || {};
  if (state.sysStatus === 'loading') return '<p>Checking your boat computer…</p>';
  if (state.sysStatus === 'failed') return '<p class="warn">Needs attention. The check could not run. You can still continue.</p>';
  if (state.sysStatus !== 'ok') return `<p role="alert">${esc(state.invalidToken ? rejectedLink : noTokenMessage)}</p>`;
  const signalk = s.signalk?.verified && s.signalk.url
    ? `<p class="ok">Signal K found at <code>${esc(s.signalk.url)}</code>.${state.signalkAutoSelected ? ' Existing mode is preselected below.' : ''} You can edit the address or choose another mode.</p>`
    : '<p class="hint">No local Signal K server was verified. You can choose an existing server below, or let VesselStack provide one.</p>';
  return signalk + `<p class="${s.docker && s.compose ? 'ok' : 'warn'}">${s.docker && s.compose
    ? 'Pass. The software that starts your apps is ready.'
    : 'Needs attention. Check the required software before installation.'}</p>
    <p class="${s.can0 ? 'ok' : 'warn'}">${s.can0
    ? 'Pass. Your boat computer can see the default instrument connection.'
    : 'Needs attention only if you use NMEA 2000. Check your adapter before you turn it on.'}</p>
    <details><summary>Technical details</summary><p>${esc(s.architecture || 'Unknown processor')} · ${esc(s.memory_gib || '?')} GiB RAM<br>
    Docker Compose ${s.docker && s.compose ? 'ready' : 'not ready'}<br>
    Network connections: ${esc((s.interfaces || []).join(', ') || 'none found')}<br>
    <code>can0</code> ${s.can0 ? 'detected' : 'not detected'}</p></details>`;
}

function boatPage() {
  const v = state.values;
  return `<h2 tabindex="-1">Your boat</h2>
    <div class="grid"><div>${field('BOAT_NAME','Boat name',v.BOAT_NAME)}
    ${choiceField('BOAT_TYPE','Boat type',boatTypeChoices,v.BOAT_TYPE,'Choose the closest match. Choose Other to describe it yourself.')}</div>
    <div>${(zones=>choiceField('BOAT_TIMEZONE','Time zone',zones,v.BOAT_TIMEZONE,zones.length?'Choose where your boat spends most of its time. Not listed? Choose Other… to type a name such as <code>Europe/Lisbon</code>.':'Use a name such as <code>Europe/Lisbon</code>.'))(timeZoneChoices())}
    ${selectField('BOAT_UNITS','Display units',unitChoices,v.BOAT_UNITS)}
    <p class="hint">Speeds stay in knots and distances in nautical miles.</p></div></div>
    <h3>Check this Pi</h3><div id="system-check" aria-live="polite">${systemCheck()}</div>
    <p class="hint">You can continue. The setup wizard does not change startup settings, network rules or connected equipment.</p>`;
}

function dataPage() {
  const v = state.values;
  return `<h2 tabindex="-1">Where your data comes from</h2>
    <p class="lead">Choose the outcome you want first. Installation can finish without a reading, but VesselStack will never claim that it has one until a source reports a real value.</p>
    <fieldset class="intent-choice"><legend>What are you setting up now?</legend>
      <label class="choice"><input type="radio" name="setup-intent" value="first-reading"${state.intent==='first-reading'?' checked':''}><span><strong>Get my first reading</strong><span class="hint">A powered source is ready to check.</span></span></label>
      <label class="choice"><input type="radio" name="setup-intent" value="existing-signalk"${state.intent==='existing-signalk'?' checked':''}><span><strong>Use an existing Signal K server</strong><span class="hint">Keep its plugins and permissions unchanged.</span></span></label>
      <label class="choice"><input type="radio" name="setup-intent" value="home-assistant"${state.intent==='home-assistant'?' checked':''}><span><strong>Read from Home Assistant</strong><span class="hint">Use existing local sensors.</span></span></label>
      <label class="choice"><input type="radio" name="setup-intent" value="nmea2000"${state.intent==='nmea2000'?' checked':''}><span><strong>Read NMEA 2000</strong><span class="hint">Prepare the adapter, then enable it explicitly under Advanced.</span></span></label>
      <label class="choice"><input type="radio" name="setup-intent" value="later"${state.intent==='later'?' checked':''}><span><strong>Install now, connect instruments later</strong><span class="hint">The next step after install is to return to Boat data.</span></span></label>
    </fieldset>
    <p>Signal K collects readings from your instruments for the apps on your boat.</p>
    ${v.SIGNALK_MODE === 'existing' ? `${selectField('SIGNALK_MODE','How do you want to run Signal K?',modeChoices,v.SIGNALK_MODE)}
    <p class="hint" id="signalk-mode-help">Let VesselStack use the server you already have.</p>
    <div id="signalk-url-row">${field('SIGNALK_URL','Address of your Signal K server',v.SIGNALK_URL,'Use the base address, such as <code>http://127.0.0.1:3000</code>. Do not paste <code>/signalk/v1/api</code>. For another boat computer, enter its reachable address manually. VesselStack leaves that server and its plugins unchanged.')}</div>` : `<details><summary>Signal K technical settings</summary>
      ${selectField('SIGNALK_MODE','How do you want to run Signal K?',modeChoices,v.SIGNALK_MODE)}
      <p class="hint" id="signalk-mode-help">Let VesselStack run Signal K for you, use a server you already have, or install Signal K directly on your boat computer.</p>
      <div id="signalk-url-row" hidden>${field('SIGNALK_URL','Address of your Signal K server',v.SIGNALK_URL,'Use the base address, such as <code>http://127.0.0.1:3000</code>. Do not paste <code>/signalk/v1/api</code>. For another boat computer, enter its reachable address manually. VesselStack leaves that server and its plugins unchanged.')}</div>
    </details>`}
    <p class="hint" id="plugin-note"${v.SIGNALK_MODE==='existing'?' hidden':''}>You can choose Signal K plugins under Advanced on the next step.</p>
    ${checkChoice('SOCKETCAN_ENABLE','Read your NMEA 2000 instruments','Off by default. Use an isolated adapter if possible. Turn this on only after you set up and test the adapter and check that the network has power and correct termination. See <code>docs/BOM.md</code>.')}
    ${checkChoice('AIS_ENABLE','Use a USB AIS receiver','Off by default. Connect your receiver to see nearby vessels.')}
    <p class="callout">Never power your boat computer from two sources. Leave termination off on a normal drop connection. Read <code>docs/INSTALLATION.md</code> before connecting to NMEA 2000.</p>`;
}

function panelPassphrases(required) {
  if (!required) return `<p>You can choose a boat code with at least 6 characters, or 8 if it is only digits. It opens the Control Panel and Boat Chat. Leave it blank and one is made for you and shown during installation.</p>
    <div class="grid"><div>${pwField('PANEL_PASSPHRASE','Boat code')}</div>
    <div>${pwField('PANEL_PASSPHRASE2','Repeat boat code')}</div></div>`;
  return `<p>Choose a Control Panel passphrase with at least 12 characters.</p>
    <div class="grid"><div>${pwField('PANEL_PASSPHRASE','Control Panel passphrase',required)}</div>
    <div>${pwField('PANEL_PASSPHRASE2','Repeat Control Panel passphrase',required)}</div></div>`;
}

function advancedSettings() {
  const v = state.values;
  const managed = v.SIGNALK_MODE !== 'existing';
  return `<details id="advanced"${state.advancedOpen ? ' open' : ''}><summary>Advanced</summary>
    <div><h3>Optional passphrases</h3>
    ${networkPanel() || secureAccess() ? '' : panelPassphrases(false)}
    <p>Choose a different passphrase for Boat Chat with at least 8 characters.</p>
    <div class="grid"><div>${pwField('CHAT_PASSPHRASE','Boat Chat crew passphrase')}</div>
    <div>${pwField('CHAT_PASSPHRASE2','Repeat Boat Chat passphrase')}</div></div>
    <p class="hint">For private access from another device, use an SSH tunnel. You can change passphrases later with <code>sudo vesselstackctl passphrase set boat</code> and <code>sudo vesselstackctl passphrase set chat</code>. The setup wizard never saves the text of your passphrases.</p>
    ${managed ? `<h3>Signal K plugins</h3>
    ${checkChoice('SIGNALK_VESSELTWIN_PRELOAD','Include the VesselTwin for Signal K plugin, switched off.',"Nothing is sent until you pair it and turn sending on. VesselTwin keeps your boat's long-term record. You do not need a VesselTwin account to use VesselStack.")}
    ${checkChoice('SIGNALK_DATAPATH_AUTOCONFIG','Save readings for your history and dashboard','Let VesselStack connect Signal K to InfluxDB and set up your NMEA 2000 adapter if you selected one.')}
    ${checkChoice('SIGNALK_MARINE_BUNDLE','Add marine apps and an anchor alarm','Off by default. Includes an automatic logbook, KIP, Freeboard-SK and NMEA 0183 on port <code>10110</code> for chartplotter apps. You need internet access during installation.')}` : ''}
    <h3>Instrument connections</h3>
    ${choiceField('SOCKETCAN_INTERFACE','NMEA 2000 adapter name',interfaceChoices(n=>/^v?can[0-9]{1,3}$/.test(n)),v.SOCKETCAN_INTERFACE ?? 'can0','Install the driver and check that the adapter appears before you enable NMEA 2000. Check for USB AIS receivers under <code>/dev/bus/usb</code>.')}
    <h3>Firewall</h3>
    ${checkChoice('VESSELSTACK_FIREWALL_ENABLE','Block access over an untrusted connection','Off by default. Check the connection name first. Make sure you can still reach your boat computer another way, such as Ethernet.')}
    <div id="iface-row"${v.VESSELSTACK_FIREWALL_ENABLE==='true'?'':' hidden'}>
    ${choiceField('VESSELSTACK_UNTRUSTED_INTERFACE','Connection to block',interfaceChoices(n=>IFACE_RE.test(n)&&!/^v?can/.test(n)),v.VESSELSTACK_UNTRUSTED_INTERFACE,'Wi-Fi is usually <code>wlan0</code>. Ethernet is usually <code>eth0</code>.')}</div>
    <h3>Dashboard access notes</h3>
    <p class="hint">Signal K can still be reached on every network when dashboards are local, so use strict firewall rules to limit access. Boat Chat requires sign-in. The Control Panel has its own access choice.</p>
    <p class="hint">Change dashboard access later in Control Panel settings. For terminal changes, use <code>sudo vesselstackctl lan</code>. The setup wizard keeps your firewall rules in place.</p>
    <h3>Account and folders</h3>
    <p>Keep your data separate from the application. Use a removable drive for backups.</p>
    <div class="grid"><div>${field('VESSELSTACK_USER','Linux service account',v.VESSELSTACK_USER)}
    ${field('VESSELSTACK_ROOT','Application folder',v.VESSELSTACK_ROOT ?? '/opt/vesselstack')}</div>
    <div>${field('VESSELSTACK_DATA','Data folder',v.VESSELSTACK_DATA ?? '/opt/vesselstack-data')}
    ${field('VESSELSTACK_BACKUP','Backup folder',v.VESSELSTACK_BACKUP ?? '/media/vesselstack-backup/backups')}</div></div></div></details>`;
}

function accessPage() {
  const v = state.values;
  const required = secureAccess();
  return `<h2 tabindex="-1">Who can open it</h2>
    <fieldset class="preset-choice"><legend>Primary access</legend>
      <label class="choice"><input type="radio" name="access-mode" value="secure"${state.accessMode==='secure'?' checked':''}><span><strong>Secure phone access</strong><span class="hint">Private HTTPS access on boat Wi-Fi, with certificate verification.</span></span></label>
      <label class="choice"><input type="radio" name="access-mode" value="local"${state.accessMode==='local'?' checked':''}><span><strong>This computer only</strong><span class="hint">Keep the Control Panel and dashboards local.</span></span></label>
      <label class="choice"><input type="radio" name="access-mode" value="custom"${state.accessMode==='custom'?' checked':''}><span><strong>Custom network access</strong><span class="hint">Choose the existing listener and dashboard permissions below.</span></span></label>
    </fieldset>
    ${state.accessMode==='secure' ? '<p class="callout">Choose a passphrase below. After installation, scan the code on the boat computer to set up your device. Before trusting the certificate, compare its fingerprint with the one on the boat computer. Existing direct dashboard links will stop working. Clients using port 3000 on this computer will need a new connection. External Signal K servers stay unchanged.</p>' : ''}
    <div id="access-custom"${state.accessMode==='custom'?'':' hidden'}><span class="vh">Who should be able to reach the dashboards?</span>${accessChoice('CONTROL_PANEL_HOST','Control Panel access',[["127.0.0.1","This computer only"],["0.0.0.0","Boat network"]],v.CONTROL_PANEL_HOST)}${accessChoice('LAN_ACCESS','Dashboard access',[["local","This computer only"],["dashboards","Boat network"],["all","Boat network + data services"]],v.LAN_ACCESS)}</div>
    ${secureAccess() ? panelPassphrases(true) : networkPanel() ? `<p class="callout">Your boat code travels unencrypted on the boat network. Use this option only on a network you trust. This shares the Control Panel on every connected network unless your firewall blocks access.</p>${panelPassphrases(false)}`
      : '<p class="hint">A boat code is optional here. You can add one under Advanced.</p>'}
    ${needsPassphrase() ? `<div class="callout"><p>Enter your passphrases again after refreshing. Your other answers are saved.</p>
      ${!required || state.passphraseTyped.chat ? '<button type="button" id="skip-passphrases">Skip optional passphrases</button>' : ''}</div>` : ''}
    <p id="lan-note" class="hint${v.LAN_ACCESS==='all'?' warn':''}">${lanText()}</p>
    <p id="lan-warning" class="callout"${lanWarning()?'':' hidden'}>${lanWarning()}</p>
    ${advancedSettings()}`;
}

function reviewPage() {
  const v = state.values, d = state.done;
  const firewallSummary = v.VESSELSTACK_FIREWALL_ENABLE === 'true'
    ? `The VesselStack firewall will block connections over ${esc(v.VESSELSTACK_UNTRUSTED_INTERFACE)}.`
    : 'The VesselStack firewall will be off.';
  const signalSummary = v.SIGNALK_MODE === 'existing'
    ? `Signal K runs on your existing server at ${esc(v.SIGNALK_URL)}.`
    : `${v.SIGNALK_MODE === 'docker' ? 'VesselStack will run Signal K.' : 'Signal K will be installed directly on your boat computer.'} ${v.SIGNALK_VESSELTWIN_PRELOAD === 'true' ? 'If available, VesselTwin for Signal K will be included but switched off. Nothing is sent.' : 'VesselTwin for Signal K will not be included.'}`;
  const dashboardSummary = secureAccess() ? 'Open dashboards from Apps in your secure Control Panel.' : v.LAN_ACCESS === 'local'
    ? 'You can open the dashboards only on this computer.'
    : v.LAN_ACCESS === 'all'
      ? 'You can open the dashboards and data services on your boat network.'
      : 'You can open the dashboards on your boat network.';
  const panelSummary = secureAccess() ? 'your boat’s Wi-Fi using the secure address' : v.CONTROL_PANEL_HOST === '127.0.0.1'
    ? 'this computer only'
    : 'devices on your boat network';
  const done = d?.installer ? `<div class="callout saved" role="status"><strong>Configuration saved.</strong> Return to the terminal where you started the installer. It will check your settings and show what happens next.</div>`
    : d ? `<div class="callout saved" role="status"><strong>Configuration saved</strong> to <code id="saved-config-path"></code>. Nothing has been installed yet. Run these commands from the VesselStack folder on your boat computer.
    <pre id="install-commands" class="command-list"></pre>
    The first command checks your settings. The second installs and starts the apps. The third checks your installation. The setup wizard may close automatically.</div>` : '';
  const readingOutcome = state.intent === 'later'
    ? '<strong>Installation complete is separate from data ready.</strong> No instrument reading is expected yet. Return to Boat data when a source is powered, then choose Check for a reading.'
    : state.intent === 'home-assistant'
      ? '<strong>After installation, verify the Home Assistant source.</strong> Open Home Assistant, confirm the sensor has a current value, then compare its value, units, source and observation time here.'
      : state.intent === 'nmea2000'
        ? '<strong>After installation, verify the NMEA 2000 feed.</strong> Confirm the adapter, power and termination are correct, then compare the value, units, source and observation time with your instrument.'
        : '<strong>After installation, verify a genuine reading.</strong> Compare its value, units, source and observation time with your instrument.';
  return `<h2 tabindex="-1">Review</h2>
    <p>The setup wizard saves your settings in a private file. The installer creates access tokens, including the one for Boat Chat.</p>
    ${!d ? '<p>' + (state.system?.installer ? 'After saving, return to the installer in your terminal.' : 'After saving, you will see the installation commands.') + '</p>' : ''}
    ${v.SECURE_APP_ACCESS === 'true' ? '<p class="callout"><strong>Secure app access is on.</strong> Scan the setup code after installation. Before trusting the certificate, compare its fingerprint with the one on the boat computer.</p>' : ''}
    <p class="callout">${readingOutcome}</p>
    <div class="grid">
    <div class="card"><strong>Your boat</strong><p>Boat name: ${esc(v.BOAT_NAME)}.<br>Boat type: ${esc(v.BOAT_TYPE)}.<br>Time zone: ${esc(v.BOAT_TIMEZONE)}.<br>Display units: ${esc(labelOf(unitChoices,v.BOAT_UNITS).split(' (')[0])}.</p></div>
    <div class="card"><strong>Signal K</strong><p>${signalSummary} ${v.SIGNALK_MODE !== 'existing' && v.SIGNALK_MARINE_BUNDLE === 'true' ? 'Marine apps and an anchor alarm are selected. ' : ''}NMEA 2000 is ${v.SOCKETCAN_ENABLE === 'true' ? 'on' : 'off'}, and USB AIS is ${v.AIS_ENABLE === 'true' ? 'on' : 'off'}.</p></div>
    <div class="card"><strong>Dashboards</strong><p>${dashboardSummary}</p></div>
    <div class="card"><strong>Control Panel</strong><p>You can open the Control Panel on ${panelSummary}. ${firewallSummary}</p></div></div>
    <p class="callout">VesselStack is not certified navigation, collision-avoidance, engine-control, alarm, or life-safety equipment. Maintain independent marine instruments and alarms. Never depend on this software as the sole source of safety data.</p>
    ${done}<p>Read <code>docs/INSTALLATION.md</code> before connecting to NMEA 2000.</p>`;
}

function renderInstallCommands() {
  const list = document.querySelector("#install-commands");
  const pathNode = document.querySelector("#saved-config-path");
  const savedPath = state.done?.saved;
  if (typeof savedPath !== "string") return;
  if (pathNode) pathNode.textContent = savedPath;
  if (!list) return;
  const commands = [
    `sudo ./install.sh --config ${savedPath} --dry-run`,
    `sudo ./install.sh --config ${savedPath} --start`,
    "sudo vesselstackctl doctor",
  ];
  list.textContent = "";
  commands.forEach((command, index) => {
    if (index) list.appendChild(document.createTextNode("\n"));
    const line = document.createElement("span");
    line.className = "command-line";
    line.textContent = command;
    list.appendChild(line);
  });
}

const panel=document.querySelector('#panel'),status=document.querySelector('#status'),next=document.querySelector('#next'),back=document.querySelector('#back');
const pages = [boatPage, dataPage, accessPage, reviewPage];
const rejectedLink = "This terminal link is no longer valid. Open the fresh link printed in the terminal.";
restore();
persist();

function clearRejectedToken() {
  clearDraft();
  token = "";
  state.invalidToken = true;
  state.sysStatus = "none";
  state.step = 0;
  state.intent = "first-reading";
  state.accessMode = "custom";
  state.fieldErrors = {};
  state.advancedOpen = false;
  state.values = { ...defaults };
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
    // Discovery is only a suggestion on a fresh page. A draft or any prior
    // choice always wins, including a deliberate choice to run a managed server.
    if ((!saved || saved.token !== token) && state.system.signalk?.verified && state.system.signalk.url
      && !state.signalkChoiceTouched && state.values.SIGNALK_MODE === defaults.SIGNALK_MODE
      && state.values.SIGNALK_URL === defaults.SIGNALK_URL) {
      state.values.SIGNALK_MODE = 'existing';
      state.values.SIGNALK_URL = state.system.signalk.url;
      state.signalkAutoSelected = true;
      persist();
    }
    state.sysStatus = "ok";
    if (state.step === 2 && state.system.interfaces?.length) {
      // The adapter and connection lists arrived after this page was drawn.
      // Keep the cursor, any typed text and the visible message across the redraw.
      const active = document.activeElement;
      const focusId = active?.id && panel.contains(active) ? active.id : "";
      const selStart = Number.isInteger(active?.selectionStart) ? active.selectionStart : null;
      const selEnd = Number.isInteger(active?.selectionEnd) ? active.selectionEnd : null;
      const shown = { className: status.className, text: status.textContent };
      sync();
      state.advancedOpen = Boolean(document.querySelector("#advanced")?.open);
      draw();
      status.className = shown.className;
      status.textContent = shown.text;
      if (focusId) {
        const again = document.getElementById(focusId);
        const target = again?.hidden ? document.getElementById(focusId + "-choice") : again;
        target?.focus();
        try { if (selStart !== null && selEnd !== null && target === again) again.setSelectionRange(selStart, selEnd); } catch {}
      }
    }
  } catch { state.sysStatus = "failed"; }
  const check = document.getElementById("system-check");
  if (check) check.innerHTML = systemCheck();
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
}

const FIELD_STEPS = {
  BOAT_NAME:0, BOAT_TYPE:0, BOAT_TIMEZONE:0, BOAT_UNITS:0, SIGNALK_URL:1,
  VESSELSTACK_USER:2, VESSELSTACK_ROOT:2, VESSELSTACK_DATA:2, VESSELSTACK_BACKUP:2,
  SOCKETCAN_INTERFACE:2, VESSELSTACK_UNTRUSTED_INTERFACE:2,
};
const PLAIN_VALUE_RE=/^[A-Za-z0-9 _.,:/@()+\-]*$/;
const SHARED_DATA_PATHS = new Set(["/", "/var/lib", "/srv", "/opt", "/usr", "/etc", "/var", "/mnt", "/media", "/tmp", "/boot", "/dev"]);
const VALUE_CHARACTERS = "Use letters A–Z, numbers, spaces or these symbols: _ . , : / @ + ( ) -";
const WIZARD_FIELD_HELP = {
  SIGNALK_URL: "Enter the address of your Signal K server, including http:// or https://.",
  SOCKETCAN_INTERFACE: "Enter an adapter name such as can0 or vcan0.",
  VESSELSTACK_UNTRUSTED_INTERFACE: "Enter a connection name such as wlan0, up to 15 characters.",
  BOAT_NAME: "Use up to 60 letters A–Z, numbers, spaces, periods, underscores or hyphens.",
  BOAT_TYPE: VALUE_CHARACTERS,
  BOAT_TIMEZONE: "Enter a time zone such as UTC or America/Los_Angeles.",
  BOAT_UNITS: "Choose US customary or metric.",
  VESSELSTACK_USER: "Enter a dedicated service account such as boat.",
  VESSELSTACK_ROOT: "Enter an absolute application path such as /opt/vesselstack.",
  VESSELSTACK_DATA: "Enter a dedicated data folder such as /opt/vesselstack-data.",
  VESSELSTACK_BACKUP: "Enter a backup path such as /media/vesselstack-backup/backups.",
};

function validateFields() {
  const values = state.values;
  const fields = Object.keys(FIELD_STEPS).filter(id => FIELD_STEPS[id] === state.step);
  const pathIsValid = value => /^\/[A-Za-z0-9._/-]*$/.test(value)
    && !value.split("/").includes("..") && (value === "/" || !value.endsWith("/"));
  for (const id of fields) delete state.fieldErrors[id];
  for (const id of fields) {
    const value = (values[id] || "").trim();
    let valid = PLAIN_VALUE_RE.test(value);
    if (id === "BOAT_NAME") valid = /^[A-Za-z0-9_. -]{1,60}$/.test(value);
    if (["BOAT_TIMEZONE", "VESSELSTACK_USER", "VESSELSTACK_BACKUP"].includes(id)) valid = valid && Boolean(value);
    if (id === "BOAT_UNITS") valid = unitChoices.some(([key]) => key === value);
    if (id === "VESSELSTACK_USER") valid = valid && value !== "root";
    if (id === "VESSELSTACK_ROOT") valid = pathIsValid(value);
    if (id === "VESSELSTACK_DATA") valid = pathIsValid(value) && !SHARED_DATA_PATHS.has(value);
    if (id === "SIGNALK_URL") valid = values.SIGNALK_MODE !== "existing" || URL_RE.test(value);
    if (id === "SOCKETCAN_INTERFACE") valid = /^v?can[0-9]{1,3}$/.test(value);
    if (id === "VESSELSTACK_UNTRUSTED_INTERFACE") valid = values.VESSELSTACK_FIREWALL_ENABLE !== "true" || IFACE_RE.test(value);
    if (!valid) {
      state.fieldErrors[id] = WIZARD_FIELD_HELP[id];
      return "Check the highlighted field.";
    }
  }
  return "";
}
function problem() {
  if (!token) return state.invalidToken ? rejectedLink : noTokenMessage;
  state.invalidSecret = null;
  const issue = validateFields();
  if (issue || state.step < 2) return issue;
  const c = state.secrets;
  for (const [key, name, min, required, reenter] of [
    ["PANEL_PASSPHRASE", "Control Panel", secureAccess() ? 12 : 6, secureAccess(), state.passphraseTyped.panel],
    ["CHAT_PASSPHRASE", "Boat Chat", 8, false, state.passphraseTyped.chat],
  ]) {
    const value = c[key], repeat = c[key+"2"];
    const what = key === "PANEL_PASSPHRASE" && !secureAccess() ? "boat code" : `${name} passphrase`;
    if (!required && !reenter && !value && !repeat) continue;
    state.invalidSecret = key;
    if (!value && reenter) return `Enter your ${what} again after refreshing.`;
    if (!value && required) return "Enter a Control Panel passphrase for secure phone access.";
    if ([...value].length < min || [...value].length > 256) return `Use ${min} to 256 characters for your ${what}.`;
    if (value !== repeat) {
      state.invalidSecret = key+"2";
      return `The two ${what} entries differ.`;
    }
  }
  if (c.PANEL_PASSPHRASE && c.PANEL_PASSPHRASE === c.CHAT_PASSPHRASE) return "Choose different passphrases for the Control Panel and Boat Chat.";
  state.invalidSecret = null;
  return "";
}

function focusField(id) {
  const input = document.getElementById(id);
  if (input && state.invalidSecret) {
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-describedby", "status");
  }
  const details = input?.closest("details");
  if (details) details.open = true;
  (input?.hidden ? document.getElementById(id + "-choice") : input)?.focus();
}

function showProgress() {
  status.className = "";
  status.textContent = token
    ? `Step ${state.step + 1} of ${pages.length}: ${stepNames[state.step]}${state.storageUnavailable ? ". Keep this tab open. The browser could not save a draft." : ""}`
    : (state.invalidToken ? rejectedLink : noTokenMessage);
}

function skipPassphrases() {
  for (const key of Object.keys(state.secrets)) {
    if (!secureAccess() || key.startsWith("CHAT_")) state.secrets[key] = "";
  }
  state.passphraseTyped = { panel: secureAccess() && state.passphraseTyped.panel, chat: false };
  persist();
  draw();
  document.querySelector(secureAccess() ? "#PANEL_PASSPHRASE" : "#CONTROL_PANEL_HOST").focus();
}

function draw() {
  if (state.step === 1) state.signalkChoiceTouched = true;
  document.querySelector("#steps").innerHTML = "<ol>" + navNames.map((name, index) =>
    `<li class="${index < state.step ? "done" : ""}${index === state.step ? " active" : ""}"${index === state.step ? ' aria-current="step"' : ""}><span class="num" aria-hidden="true">${index + 1}</span><span class="name"><span class="vh">Step ${index + 1}: </span>${name}</span></li>`).join("") + "</ol>";
  panel.innerHTML = pages[state.step]();
  renderInstallCommands();
  if (state.step === 2) {
    const advanced = document.querySelector("#advanced");
    if (needsPassphrase() && ((!networkPanel() && !secureAccess()) || state.passphraseTyped.chat)) advanced.open = true;
    const skip = document.querySelector("#skip-passphrases");
    if (skip) skip.onclick = skipPassphrases;
    document.querySelector("#CONTROL_PANEL_HOST").addEventListener("change", () => {
      if (secureAccess()) {
        state.values.CONTROL_PANEL_HOST = "127.0.0.1";
        state.values.LAN_ACCESS = "local";
        draw();
        return;
      }
      state.advancedOpen = advanced.open;
      storeCurrentStep();
      draw();
      document.querySelector("#CONTROL_PANEL_HOST").focus();
    });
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
    if (secureAccess()) {
      state.values.LAN_ACCESS = "local";
      state.values.CONTROL_PANEL_HOST = "127.0.0.1";
    }
    const note = document.querySelector("#lan-note");
    const warning = document.querySelector("#lan-warning");
    note.textContent = lanText();
    note.classList.toggle("warn", state.values.LAN_ACCESS === "all");
    warning.innerHTML = lanWarning();
    warning.hidden = !warning.innerHTML;
    document.querySelector("#iface-row").hidden = !firewall.checked;
  }
  for (const id of choiceIds) {
    const choice = document.getElementById(id + "-choice"), input = document.getElementById(id);
    choice?.addEventListener("change", () => {
      if (choice.value === OTHER_CHOICE) { input.hidden = false; input.focus(); input.select(); }
      else { input.hidden = true; input.value = choice.value; }
      if (id === "VESSELSTACK_UNTRUSTED_INTERFACE" && lan) refreshNetwork();
    });
  }
  document.querySelectorAll?.("input[name='access-mode']")?.forEach((radio) => radio.addEventListener("change", () => {
    state.accessMode = radio.value;
    if (radio.value === "secure") {
      state.values.SECURE_APP_ACCESS = "true";
      state.values.CONTROL_PANEL_HOST = "127.0.0.1";
      state.values.LAN_ACCESS = "local";
    } else if (radio.value === "local") {
      state.values.SECURE_APP_ACCESS = "false";
      state.values.CONTROL_PANEL_HOST = "127.0.0.1";
      state.values.LAN_ACCESS = "local";
    } else {
      state.values.SECURE_APP_ACCESS = "false";
    }
    persist();
    draw();
  }));
  if (lan) {
    lan.addEventListener("change", refreshNetwork);
    firewall.addEventListener("change", refreshNetwork);
    iface.addEventListener("input", refreshNetwork);
  }
  const mode = document.querySelector("#SIGNALK_MODE");
  mode?.addEventListener("change", () => {
    state.signalkChoiceTouched = true;
    state.signalkAutoSelected = false;
    state.values.SIGNALK_MODE = mode.value;
    draw();
  });
  document.querySelectorAll?.('input[name="setup-intent"]')?.forEach((input) => input.addEventListener("change", () => {
    state.intent = input.value;
    // This convenience choice never enables NMEA or secure access implicitly.
    if (state.intent === "existing-signalk") state.values.SIGNALK_MODE = "existing";
    persist();
    draw();
  }));
}

function storeCurrentStep() {
  const storageUnavailable = state.storageUnavailable;
  const intent = document.querySelector('input[name="setup-intent"]:checked');
  if (intent) state.intent = intent.value;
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
    if (state.invalidSecret) {
      state.step = 2;
      state.done = null;
      persist();
    }
    draw();
    status.className = "error";
    status.textContent = issue;
    const invalid = Object.keys(state.fieldErrors).find(id => FIELD_STEPS[id] === state.step);
    focusField(state.invalidSecret || invalid);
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
        focusField(mapped);
        return;
      }
      throw new Error(result.error || `The setup wizard answered with status ${response.status}.`);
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
    status.textContent = "Could not save: " + (error?.message || "the setup wizard could not be reached. Is it still running in the terminal?");
  }
};

if (token) loadSystem();
draw();
