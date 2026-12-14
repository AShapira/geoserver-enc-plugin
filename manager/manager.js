'use strict';
const el = id => document.getElementById(id);
let library, providerId, selectedJob, editing, revision, submitting = false;
let refreshSequence = 0;
const labels = {'test-package':'Test package', 'deploy-package':'Deploy package', 'deploy-export':'Deploy local export', acquire: 'Acquire exchange', prepare: 'Prepare catalog', export: 'Export for transfer', 'export-cache-only': 'Export cache only'};
const date = text => new Date(text).toLocaleString();
function node(tag, text, style) {
  const item = document.createElement(tag);
  item.textContent = text;
  if (style) item.className = style;
  return item;
}
function button(text, click, disabled = false) {
  const item = node('button', text);
  item.onclick = click;
  item.disabled = disabled;
  return item;
}
async function request(url, body) {
  const options = body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {};
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw Error(data.error);
  return data;
}
function error(text, id = 'error') {
  el(id).textContent = text;
  el(id).hidden = !text;
}
function current() { return library.providers.find(p => p.id === providerId); }
function externalLink(label, url) {
  const link = node('a', label);
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}
let atlasSelection;
el('importSelection').onclick = () => {
  atlasSelection = null;
  el('atlasFile').value = '';
  el('atlasApply').disabled = true;
  el('atlasPreview').replaceChildren();
  error('', 'atlasError');
  el('atlasDialog').showModal();
};
el('atlasCancel').onclick = () => el('atlasDialog').close();
el('atlasFile').onchange = async () => {
  const file = el('atlasFile').files[0];
  atlasSelection = null;
  el('atlasApply').disabled = true;
  el('atlasPreview').replaceChildren();
  error('', 'atlasError');
  if (!file) return;
  try {
    if (file.size > 16384) throw Error('Choose the JSON selection exported by the atlas');
    const selection = JSON.parse(await file.text());
    const result = await request('/api/atlas/preview', selection);
    if (el('atlasFile').files[0] !== file) return;
    for (const source of result.sources) {
      const row = node('p', '');
      row.append(externalLink(source.name, source.description),
                 ' · ' + source.license + (source.exists ? ' · Already in library' : ''));
      el('atlasPreview').append(row);
    }
    atlasSelection = selection;
    el('atlasApply').disabled = result.sources.every(s => s.exists);
  } catch (e) {
    if (el('atlasFile').files[0] === file) error(e.message, 'atlasError');
  }
};
el('atlasApply').onclick = async () => {
  el('atlasApply').disabled = true;
  el('atlasFile').disabled = true;
  try {
    const result = await request('/api/atlas/import', atlasSelection);
    providerId = result.sources.find(s => !s.exists)?.id || result.sources[0].id;
    selectedJob = null;
    el('atlasDialog').close();
    await refresh();
  } catch (e) { error(e.message, 'atlasError'); el('atlasApply').disabled = false; }
  finally { el('atlasFile').disabled = false; }
};
function showForm(edit) {
  editing = edit;
  el('formTitle').textContent = edit ? 'Edit provider' : el('add').textContent;
  el('location').value = edit ? current().location : '';
  el('displayName').value = edit ? current().name : '';
  error('', 'formError');
  el('location').oninput();
  el('dialog').showModal();
}
el('location').oninput = () => {
  let path = el('location').value.trim();
  if (/^https?:\/\//i.test(path)) {
    try { const url = new URL(path); path = url.pathname.replace(/\/$/, '') || url.hostname; }
    catch { path = ''; }
  }
  el('displayName').placeholder = path.split('/').filter(Boolean).pop()?.replace(/\.zip$/i, '') || '';
};
el('add').onclick = () => showForm(false);
el('edit').onclick = () => showForm(true);
el('cancel').onclick = () => el('dialog').close();
el('providerForm').onsubmit = async event => {
  event.preventDefault();
  const body = {location:el('location').value, name:el('displayName').value};
  if (editing) body.id = providerId;
  const save = event.submitter;
  save.disabled = true;
  try {
    const result = await request('/api/providers', body);
    providerId = result.id;
    selectedJob = null;
    el('dialog').close();
    await refresh();
  } catch (e) { error(e.message, 'formError'); }
  finally { save.disabled = false; }
};
async function start(action, snapshot, sha256, current) {
  if (submitting) return;
  submitting = true;
  error('');
  try {
    const body = {action};
    if (providerId) body.provider = providerId;
    if (sha256) Object.assign(body, {sha256, current});
    if (snapshot) body.snapshot = snapshot;
    selectedJob = (await request('/api/jobs', body)).id;
    await refresh();
  } catch (e) { error(e.message); }
  finally { submitting = false; }
}
async function reviewPackage(reference, action = library.mode === 'online' ? 'test-package' : 'deploy-package') {
  try {
    const body = action === 'deploy-export' ? {snapshot:reference} : {name:reference};
    const item = await request('/api/packages/inspect', body);
    el('packageTitle').textContent = item.title;
    el('packageSummary').textContent = 'Workspace '+item.workspace+' · '+item.cells+' cells'+
      (item.attribution ? ' · '+item.attribution : '')+' · Generation '+item.generation+
      (item.current ? ' · Currently deployed '+item.current : ' · New workspace');
    el('packageChecksum').textContent = item.sha256;
    el('packageApply').textContent = labels[action];
    el('packageApply').onclick = () => { el('packageDialog').close(); start(action, reference, item.sha256, item.current); };
    el('packageDialog').showModal();
  } catch (e) { error(e.message); }
}
el('packageCancel').onclick = () => el('packageDialog').close();
function renderTransfers(active) {
  el('transfer').hidden = library.mode === 'standalone';
  const list = el('packages');
  list.replaceChildren();
  for (const name of library.packages) {
    const row = node('p', '', 'entry');
    row.append(node('code', name), ' ', button('Review package', () => reviewPackage(name), Boolean(active)));
    list.append(row);
  }
  if (!library.packages.length) list.append(node('p', 'Copy the cache-only ZIP and its .sha256 file into the transfer folder.', 'empty'));
  const receipts = el('receipts');
  receipts.replaceChildren();
  for (const item of library.receipts) {
    const info = node('div', '', 'entry'), preview = node('img', '');
    preview.src = '/api/previews/'+item.workspace+'?generation='+item.generation;
    preview.alt = item.title+' day palette';
    const details = node('details', '');
    details.append(node('summary', 'Verified generation and package checksum'),
                   node('p', 'Generation'), node('code', item.generation),
                   node('p', 'Package SHA-256'), node('code', item.sha256));
    info.append(node('h3',item.title), node('p','Verified WFS, WMS and WMTS · '+item.workspace), details, preview,
                externalLink('Open chart viewer',library.publicUrl+'/enc/viewer/index.html'));
    receipts.append(info);
  }
}
function renderProviders() {
  const offline = library.mode === 'airgapped';
  el('add').textContent = offline ? 'Add local source' : 'Add provider';
  document.querySelector('.atlas-tools').hidden = offline;
  if (offline) el('locationHelp').textContent = 'Enter the path to a ZIP or exchange folder under /input.';
  if (library.mode === 'online') {
    el('locationHelp').textContent = 'Use a direct ZIP download URL or a file or folder under /input.';
  }
  const nav = el('providers');
  nav.replaceChildren();
  const groups = new Map();
  for (const source of library.providers) {
    for (const region of source.continents || ['Custom sources']) {
      if (!groups.has(region)) groups.set(region, []);
      groups.get(region).push(source);
    }
  }
  for (const region of [...groups.keys()].sort()) {
    nav.append(node('h3', region));
    for (const source of groups.get(region)) {
      const choice = button(source.name, () => {
        providerId = source.id; selectedJob = null; error(''); render(); refresh();
      });
      choice.setAttribute('aria-current', String(source.id === providerId));
      nav.append(choice);
    }
  }
  if (!groups.size) nav.append(node('p', 'Add a local source to import charts from /input.', 'empty'));
}
function renderProvider(p, active) {
  const offline = library.mode === 'airgapped';
  el('name').textContent = p.name;
  el('source').textContent = p.location;
  const links = el('datasetLinks');
  links.replaceChildren();
  if (!offline && p.description) links.append(externalLink('Dataset description', p.description), ' · ',
                                  externalLink(p.license, p.terms));
  el('credit').textContent = p.attribution || '';
  el('edit').hidden = p.kind !== 'local' && (offline || p.kind !== 'url');
  el('acquire').hidden = offline && p.kind !== 'local';
  el('acquire').textContent = p.kind === 'local' ? 'Import exchange' : 'Download exchange';
  el('acquire').disabled = Boolean(active);
  el('acquire').onclick = () => start('acquire');
  const list = el('snapshots');
  list.replaceChildren();
  const snapshots = library.snapshots.filter(s => s.provider === providerId);
  if (!snapshots.length) list.append(node('p', 'No saved exchanges for this provider.', 'empty'));
  for (const s of snapshots) {
    const item = node('div', '', 'entry'), row = node('div', '', 'row');
    row.append(node('strong', date(s.created)), node('small', s.generation ? 'Ready · '+s.cells+' cells' : 'Saved'));
    const details = node('details', '');
    details.append(node('summary', 'File locations and checksum'),
                   node('p', 'Saved exchange'), node('code', library.dataDir+'/snapshots/'+s.id),
                   node('p', 'Exchange SHA-256'), node('code', s.digest));
    if (s.generation) {
      details.append(node('p', 'Prepared catalog'), node('code', library.catalogueDir+'/'+p.id+'/'+s.generation));
    }
    item.append(row, node('p', s.location, 'muted'), details);
    const actions = node('div', '', 'actions');
    actions.append(button('Prepare catalog', () => start('prepare', s.id), Boolean(active)));
    if (s.generation) {
      const exports = library.mode === 'standalone' ? ['export', 'export-cache-only'] : ['export-cache-only'];
      for (const action of exports) {
        actions.append(button(labels[action], () => start(action, s.id), Boolean(active)));
      }
    }
    if (offline && s.cache_package?.startsWith(library.dataDir+'/exports/')) {
      actions.append(button('Review local export', () => reviewPackage(s.id, 'deploy-export'), Boolean(active)));
    }
    for (const [kind, path, bytes, checksum] of [
      ['Full transfer package', s.package, s.bytes, s.checksum],
      ['Cache-only package', s.cache_package, s.cache_bytes, s.cache_checksum]
    ]) {
      if (path) item.append(node('p', kind+' · '+(bytes / 1048576).toFixed(1)+' MiB'),
                            node('code', path), node('p', 'SHA-256'), node('code', checksum));
    }
    item.append(actions); list.append(item);
  }
}
function render() {
  const p = current();
  if (p) localStorage.setItem('enc.manager.provider', p.id);
  const active = library.jobs.find(j => j.status === 'running');
  el('activity').textContent = active ? 'Job running' : '';
  renderProviders();
  el('detail').hidden = !p;
  el('exchanges').hidden = !p;
  if (p) renderProvider(p, active);
  renderTransfers(active);
  const history = el('jobs');
  history.replaceChildren();
  const jobs = library.jobs.filter(j => j.provider === providerId || !j.provider);
  if (!jobs.length) history.append(node('p', 'No jobs for this provider.', 'empty'));
  if (!jobs.some(j => j.id === selectedJob)) selectedJob = jobs[0]?.id;
  for (const job of jobs) {
    const entry = button('', () => { selectedJob = job.id; render(); refresh(); });
    entry.className = 'job';
    entry.setAttribute('aria-pressed', String(selectedJob === job.id));
    entry.append(node('span', labels[job.action]+' · '+date(job.created)), node('span', job.status));
    history.append(entry);
    if (job.id === selectedJob && job.error) {
      history.append(node('p', job.error, 'problem'));
      const offline = library.mode === 'airgapped';
      const packageActions = offline ? ['deploy-package', 'deploy-export'] : ['test-package'];
      if (!job.provider && !packageActions.includes(job.action)) continue;
      if (offline && (job.action === 'export' || (job.action === 'acquire' && p?.kind !== 'local'))) continue;
      history.append(button('Retry', () => job.provider ? start(job.action, job.snapshot)
        : reviewPackage(job.snapshot, job.action), Boolean(active)));
    }
  }
  el('logPanel').hidden = !selectedJob;
}
async function refresh() {
  const seq = ++refreshSequence;
  try {
    const data = await request('/api/state');
    if (seq !== refreshSequence) return;
    library = data;
    if (data.mode === 'airgapped') {
      const savedProviders = new Set(data.snapshots.map(s => s.provider));
      data.providers = data.providers.filter(p => p.kind === 'local' || savedProviders.has(p.id));
    }
    if (!current()) {
      const saved = localStorage.getItem('enc.manager.provider');
      providerId = data.providers.find(p => p.id === saved)?.id
        || data.providers.find(p => data.jobs.some(j => j.status === 'running' && j.provider === p.id))?.id
        || data.providers[0]?.id;
    }
    const key = JSON.stringify([providerId, data]);
    if (revision !== key) { revision = key; render(); }
    const job = selectedJob;
    if (job) {
      const result = await request('/api/logs/'+job);
      if (seq === refreshSequence && selectedJob === job) el('log').textContent = result.log || 'Starting…';
    }
  } catch (e) { if (seq === refreshSequence) error(e.message); }
}
async function poll() { await refresh(); setTimeout(poll, 1800); }
poll();
