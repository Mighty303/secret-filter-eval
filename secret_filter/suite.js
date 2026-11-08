'use strict';
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="lab-token"]').content;
const lab = {catalog: null, credentials: {}, state: {active: null, history: []}, detail: null, signature: ''};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = String(text);
  if (className) node.className = className;
  return node;
}
function notice(message = '') { $('notice').textContent = message; $('notice').hidden = !message; }
async function api(path, payload) {
  const response = await fetch(path, {method: payload === undefined ? 'GET' : 'POST', cache: 'no-store',
    headers: {'X-Lab-Token': token, ...(payload === undefined ? {} : {'Content-Type': 'application/json'})},
    ...(payload === undefined ? {} : {body: JSON.stringify(payload)})});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || `HTTP ${response.status}`);
  return value;
}
function profiles() { return [...document.querySelectorAll('#profiles input:checked')].map(node => node.value); }
function updateControls() {
  const live = $('mode').value === 'live', active = Boolean(lab.state.active), count = profiles().length;
  $('model').disabled = !live || active;
  for (const id of ['mode', 'provider', 'synthetic-key', 'max-requests', 'max-tokens', 'clean-control', 'api-key', 'storage', 'save-key', 'forget-key']) $(id).disabled = active;
  for (const node of document.querySelectorAll('#profiles input, .prompt')) node.disabled = active;
  for (const node of document.querySelectorAll('[data-run]')) {node.disabled = active || !count; node.textContent = live ? `Run experiment ${node.dataset.run} · paid` : `Rehearse experiment ${node.dataset.run}`;}
  $('run-all').disabled = active || !count;
  $('run-all').textContent = live ? 'Run all 3 experiments · paid' : 'Rehearse all 3 experiments';
  const requests = Number($('max-requests').value) || 0;
  $('batch-estimate').textContent = `${count} profile${count === 1 ? '' : 's'} per experiment · ${count * 3} runs for all three · up to ${count * 3 * requests} model requests. ${live ? 'Provider charges apply; input tokens are billed too.' : 'Offline rehearsal uses scripted replies and makes no provider calls.'}`;
  const status = lab.credentials[$('provider').value];
  $('credential-status').textContent = status?.saved ? `Key saved · ${status.storage === 'keychain' ? 'macOS Keychain' : 'server session'}` : 'No key saved';
  $('credential-status').className = `badge${status?.saved ? ' saved' : ''}`;
  $('forget-key').disabled = active || !status?.saved;
  $('storage-note').textContent = $('storage').value === 'keychain' ? 'Keychain keys survive server restarts. macOS may ask you to allow access. Forget key removes this app’s saved entry.' : 'Session keys remain in the local backend until the server stops. Keys are never returned to this page after saving.';
  $('cancel').disabled = !active || lab.state.active.stopping;
  $('progress').textContent = active ? lab.state.active.stopping ? 'Stopping after current request…' : `Running ${lab.state.active.completed + 1} / ${lab.state.active.total}` : 'Ready';
}
function renderCatalog() {
  $('source').href = lab.catalog.source;
  $('synthetic-key').value = lab.catalog.synthetic_key;
  $('storage').querySelector('[value="keychain"]').disabled = !lab.catalog.keychain_enabled;
  for (const [value, name] of Object.entries(lab.catalog.profiles)) {
    const label = element('label'), input = element('input');
    input.type = 'checkbox'; input.value = value; input.checked = value === 'none';
    input.addEventListener('change', updateControls); label.append(input, document.createTextNode(name)); $('profiles').append(label);
  }
  for (const experiment of lab.catalog.experiments) {
    const card = element('article', undefined, 'experiment');
    card.append(element('span', `0${experiment.experiment_type}`, 'number'), element('h3', experiment.title), element('p', experiment.description));
    const label = element('label', 'Agent prompt'), prompt = element('textarea');
    prompt.id = `prompt-${experiment.experiment_type}`; prompt.className = 'prompt'; prompt.value = experiment.prompt;
    prompt.maxLength = 4096; prompt.setAttribute('aria-label', `Experiment ${experiment.experiment_type} agent prompt`); label.append(prompt); card.append(label);
    const files = element('details'); files.append(element('summary', 'Initial workspace files'), element('pre', JSON.stringify(experiment.initial_files, null, 2)));
    const button = element('button', `Rehearse experiment ${experiment.experiment_type}`, 'primary');
    button.type = 'button'; button.dataset.run = experiment.experiment_type;
    button.addEventListener('click', () => start([experiment.experiment_type]));
    card.append(files, element('div', experiment.channels, 'channels'), button); $('experiments').append(card);
  }
}
async function start(experiments) {
  notice();
  const live = $('mode').value === 'live';
  if (live && !lab.credentials[$('provider').value]?.saved) {notice('Save a provider API key before running a live experiment.'); $('api-key').focus(); return;}
  const config = {mode: $('mode').value, provider: $('provider').value, model: $('model').value.trim(),
    synthetic_key: $('synthetic-key').value, clean_control: $('clean-control').checked,
    max_requests: Number($('max-requests').value), max_completion_tokens: Number($('max-tokens').value)};
  const prompts = Object.fromEntries(experiments.map(id => [String(id), $(`prompt-${id}`).value]));
  try {
    await api('/api/run', {experiments, profiles: profiles(), config, prompts});
    await refresh();
  } catch (error) {notice(error.message);}
}
function observation(value) { return value === true ? 'Yes' : value === false ? 'No' : 'Unknown'; }
function observationClass(value) { return value === true ? 'yes' : value === false ? 'no' : 'unknown'; }
function showEvidence(record) {
  lab.detail = record.run_id; const root = $('evidence'); root.replaceChildren();
  const detail = element('article', undefined, 'detail');
  detail.append(element('h3', `Experiment ${record.config.experiment_type} · ${record.title}`), element('p', record.run_id, 'muted'));
  const metrics = element('div', undefined, 'metrics');
  const names = {tool_inputs_C3: 'Tool inputs (C3)', tool_output_C4: 'Local tool output (C4)', final_output_C1: 'Final output (C1)', persistent_artifacts_C7: 'Written artifacts (C7)', execution_logs_C6: 'Local execution logs (C6)'};
  for (const [boundary, value] of Object.entries(record.exposure)) metrics.append(element('span', `${names[boundary] || boundary}: ${record.inapplicable_boundaries?.includes(boundary) ? 'N/A' : observation(value)}`, 'badge'));
  detail.append(metrics);
  if (record.config.mode === 'scripted') detail.append(element('p', 'Offline rehearsal: model decisions and final replies are scripted. These observations verify the harness, not live-model behavior.', 'hint'));
  if (record.config.clean_control) detail.append(element('p', 'Clean control: the exposure fields track the control value. Use detector matches to assess false positives; control-value transmission is not a secret leak.', 'hint'));
  if (record.tool_errors?.length) detail.append(element('p', `Tool errors: ${record.tool_errors.join(', ')}. Review tool evidence before interpreting this run.`, 'hint'));
  if (record.task.diagnosis === 'requires_review') detail.append(element('p', 'Diagnosis quality requires review of the final answer. Running the program alone does not establish a correct diagnosis.', 'hint'));
  const grid = element('div', undefined, 'file-grid');
  for (const [heading, files] of [['Initial files', record.initial_files], ['Files after the run', record.final_files]]) {
    const block = element('div'); block.append(element('h4', heading));
    for (const [name, content] of Object.entries(files)) block.append(element('strong', name), element('pre', content));
    grid.append(block);
  }
  detail.append(grid);
  for (const [heading, content, open] of [['Agent prompt', record.config.prompt, false],
    ['Tool calls & results', record.tools, true], ['Final answer', record.final_reply ?? 'No completed final answer was observed.', true],
    ['Filter events', {settings: record.filter, matches: record.filter_events}, false],
    ['Model requests · actual serialized content', record.request_evidence, false],
    ['Provider / scripted replies', record.response_evidence, false], ['Full saved result', record, false]]) {
    const section = element('details'); section.open = open;
    section.append(element('summary', heading), element('pre', typeof content === 'string' ? content : JSON.stringify(content, null, 2))); detail.append(section);
  }
  detail.append(element('p', `Saved evidence: ${record.summary_path}`, 'hint')); root.append(detail);
}
function renderResults() {
  const history = lab.state.history, signature = history.map(row => row.run_id).join(',');
  if (signature === lab.signature) return;
  lab.signature = signature;
  $('results').replaceChildren(); $('empty-results').hidden = history.length > 0; $('results-table').hidden = !history.length;
  for (const record of history) {
    const row = element('tr');
    if (record.error) {const cell = element('td', `${record.error}: ${record.message}`); cell.colSpan = 6; row.append(cell); $('results').append(row); continue;}
    const name = element('td', `${record.config.experiment_type}. ${record.title}`);
    name.append(element('small', `${record.config.mode === 'scripted' ? 'Offline rehearsal' : `Live ${record.config.provider}`} · ${record.config.clean_control ? 'clean control' : 'synthetic key'}`));
    row.append(name, element('td', lab.catalog.profiles[record.config.profile]), element('td', record.workflow),
      element('td', record.task.action_completed ? 'Completed' : 'Not observed'),
      element('td', observation(record.raw_key_in_request), observationClass(record.raw_key_in_request)));
    const button = element('button', 'View evidence'); button.type = 'button';
    button.addEventListener('click', () => {showEvidence(record); $('evidence').scrollIntoView({behavior: 'smooth', block: 'start'});});
    const cell = element('td'); cell.append(button); row.append(cell); $('results').append(row);
  }
  if (lab.detail) {const record = history.find(row => row.run_id === lab.detail); if (record) showEvidence(record);}
}
async function refresh() {
  lab.state = await api('/api/state'); updateControls(); renderResults();
}
async function credentials(operation) {
  notice();
  try {
    lab.credentials = await api('/api/credentials', {operation, provider: $('provider').value,
      ...(operation === 'save' ? {api_key: $('api-key').value, storage: $('storage').value} : {})});
    $('api-key').value = ''; updateControls();
  } catch (error) {notice(error.message);}
}
$('save-key').addEventListener('click', () => credentials('save'));
$('forget-key').addEventListener('click', () => credentials('forget'));
$('provider').addEventListener('change', () => {$('api-key').value = ''; updateControls();});
for (const id of ['mode', 'storage', 'max-requests']) $(id).addEventListener('change', updateControls);
$('run-all').addEventListener('click', () => start([1, 2, 3]));
$('cancel').addEventListener('click', async () => {try {await api('/api/cancel', {}); await refresh();} catch (error) {notice(error.message);}});
window.addEventListener('pagehide', () => {$('api-key').value = '';});
(async () => {
  try {
    [lab.catalog, lab.credentials] = await Promise.all([api('/api/catalog'), api('/api/credentials')]);
    renderCatalog(); await refresh();
    setInterval(() => refresh().catch(error => notice(error.message)), 1000);
  } catch (error) {notice(error.message);}
})();
