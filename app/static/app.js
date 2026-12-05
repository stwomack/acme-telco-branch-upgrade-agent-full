// Branch upgrade agent: presenter screen.
// Renderer structure adapted from temporal-sa/canonical-ai-demo web/app.js at
// 5c81ec37c96767a885901d7a08bc3467b485fadb. Vanilla JavaScript, no build step.
//
// Everything on screen is rebuilt from three sources that work while the agent
// Worker is down: the web app's case projection, the telecom API's attempt logs
// (passed through by the web app) and the Worker's own status endpoint.

'use strict';

const $ = (id) => document.getElementById(id);
const escapeHtml = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
const fmt = (mbps) => (typeof mbps === 'number' ? `${mbps.toLocaleString('en-US')} Mbps` : 'pending');
const fmtShort = (mbps) => (typeof mbps === 'number' && mbps >= 1000 && mbps % 100 === 0 ? `${mbps / 1000} Gbps` : fmt(mbps));
const time = (iso) => { try { return new Date(iso).toLocaleTimeString('en-US', { hour12: false }); } catch { return iso; } };

const CHECK = '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3 3 7-7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const SITE_NAMES = { 'st-louis': 'St. Louis', tulsa: 'Tulsa' };
const LOOKUP_TOOLS = {
  current_service_speed: 'get_current_service_speed',
  circuit_capacity: 'get_circuit_capacity',
  router_capacity: 'get_router_capacity',
};
const LOOKUP_LABELS = { current_service_speed: 'current service speed', circuit_capacity: 'circuit capacity', router_capacity: 'router capacity' };
const STATUS = {
  starting: ['Starting', 'pending'],
  investigating: ['Checking sites', 'pending'],
  awaiting_approval: ['Awaiting approval', 'awaiting'],
  submitting: ['Submitting orders', 'pending'],
  completed: ['Completed', 'completed'],
  rejected: ['Rejected', 'rejected'],
  blocked: ['Blocked, no eligible sites', 'blocked'],
  needs_clarification: ['Needs clarification', 'blocked'],
  error: ['Error', 'error'],
};
const IN_PROGRESS = new Set(['starting', 'investigating', 'submitting']);

const app = { config: null, worker: null, caseId: null, view: null, attempts: null, pendingToken: null, prefilledFor: null, busy: false };

// HTTP
async function call(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    const err = new Error((data && data.error) || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function showError(message) {
  const el = $('error');
  el.textContent = message;
  el.style.display = 'block';
  clearTimeout(showError.timer);
  showError.timer = setTimeout(() => { el.style.display = 'none'; }, 7000);
}

// keyed block rendering (no flicker on the 1 s poll)
const openAttempts = new Set(JSON.parse(sessionStorage.getItem('branchAgent.openAttempts') || '[]'));
function rememberOpen(key, open) {
  if (open) openAttempts.add(key); else openAttempts.delete(key);
  sessionStorage.setItem('branchAgent.openAttempts', JSON.stringify([...openAttempts]));
}

// toggle does not bubble, so one capturing listener records every row.
document.addEventListener('toggle', (e) => {
  const d = e.target;
  if (d instanceof HTMLDetailsElement && d.dataset.openKey && d.isConnected) rememberOpen(d.dataset.openKey, d.open);
}, true);

function renderBlocks(blocks) {
  const thread = $('thread');
  const wanted = new Set(blocks.map((b) => b.key));
  [...thread.children].forEach((el) => { if (!wanted.has(el.dataset.key)) el.remove(); });
  let prev = null;
  let grew = false;
  for (const b of blocks) {
    let el = thread.querySelector(`:scope > [data-key="${b.key}"]`);
    if (!el) {
      el = document.createElement('div');
      el.dataset.key = b.key;
      grew = true;
    }
    if (el.className !== b.cls) el.className = b.cls;
    if (el.dataset.html !== b.html) {
      // Keep rows the presenter opened since the last render, even if the
      // toggle event has not been delivered yet.
      el.querySelectorAll('details[data-open-key][open]').forEach((d) => rememberOpen(d.dataset.openKey, true));
      el.innerHTML = b.html;
      el.dataset.html = b.html;
      el.querySelectorAll('details[data-open-key]').forEach((d) => { if (openAttempts.has(d.dataset.openKey)) d.open = true; });
      if (b.bind) b.bind(el);
    }
    const expectedPrev = prev ? prev.nextSibling : thread.firstChild;
    if (el !== expectedPrev) thread.insertBefore(el, expectedPrev);
    prev = el;
  }
  if (grew && prev) {
    // A case's first render (open, refresh, back) lands on its newest card at once;
    // cards that arrive later scroll in smoothly.
    const first = renderBlocks.shownFor !== app.caseId;
    renderBlocks.shownFor = app.caseId;
    prev.scrollIntoView({ behavior: first ? 'auto' : 'smooth', block: 'end' });
  }
}

// evidence helpers
function lookupRows(view, attempts) {
  const rows = new Map();
  const key = (site, lookup) => `${site}|${lookup}`;
  for (const a of attempts?.inventory || []) {
    const k = key(a.site, a.lookup);
    if (!rows.has(k)) rows.set(k, { site: a.site, lookup: a.lookup, attempts: [], result: null });
    rows.get(k).attempts.push(a);
  }
  for (const e of view?.state?.evidence || []) {
    const k = key(e.site, e.lookup);
    if (!rows.has(k)) rows.set(k, { site: e.site, lookup: e.lookup, attempts: [], result: null });
    rows.get(k).result = e;
  }
  return [...rows.values()];
}

function siteFacts(view) {
  const state = view?.state || {};
  const sites = [];
  const add = (s) => { if (s && !sites.includes(s)) sites.push(s); };
  (state.check?.sites || []).forEach(add);
  (state.evidence || []).forEach((e) => add(e.site));
  return sites.map((site) => {
    const ev = (lookup) => (state.evidence || []).find((e) => e.site === site && e.lookup === lookup);
    const decision = (state.decisions || []).find((d) => d.site === site);
    const cur = ev('current_service_speed');
    return {
      site,
      name: SITE_NAMES[site] || cur?.site_name || site,
      service: decision?.service_id || cur?.service_id || null,
      current: cur?.status === 'ok' ? cur.value : null,
      circuit: ev('circuit_capacity')?.status === 'ok' ? ev('circuit_capacity').value : null,
      router: ev('router_capacity')?.status === 'ok' ? ev('router_capacity').value : null,
      requested: state.check?.requested_mbps ?? null,
      decision,
    };
  });
}

// blocks
function progressBlock(view, attempts) {
  const rows = lookupRows(view, attempts);
  const status = view.status;
  const investigating = status === 'investigating' || status === 'starting';
  if (!rows.length && !investigating) return null;
  const title = investigating
    ? '<span class="spinner"></span>Checking inventory'
    : `<span style="color:var(--green)">${CHECK}</span>Inventory lookups finished`;
  const items = rows.map((r) => {
    const last = r.attempts[r.attempts.length - 1];
    let state = 'active';
    let ic = '<span class="spinner"></span>';
    let val = last ? `HTTP ${last.http_status}` : 'requesting';
    if (r.result?.status === 'ok') { state = 'done'; ic = CHECK; val = fmt(r.result.value); }
    else if (r.result) { state = 'failed'; ic = '!'; val = r.result.status === 'missing' ? 'not available' : 'failed'; }
    const fails = r.attempts.filter((a) => a.http_status !== 200).length;
    const attText = r.attempts.length ? `${r.attempts.length} attempt${r.attempts.length > 1 ? 's' : ''}${fails ? `, ${fails} failed` : ''}` : '';
    const openKey = `${view.case_id}|${r.site}|${r.lookup}`;
    const list = r.attempts.map((a) =>
      `<li class="attempt"><span class="code ${a.http_status === 200 ? 'ok' : 'bad'}">HTTP ${a.http_status}</span>` +
      `<span>Activity attempt ${escapeHtml(a.activity_attempt ?? '?')}</span>` +
      `<span class="meta">${escapeHtml(time(a.observed_at))} | Activity ID ${escapeHtml(a.activity_id ?? '?')}${a.value_mbps != null ? ` | ${escapeHtml(fmt(a.value_mbps))}` : ''}</span></li>`
    ).join('');
    return `<details class="stage ${state}${r.attempts.length ? ' has-attempts' : ''}" data-open-key="${escapeHtml(openKey)}" data-site="${escapeHtml(r.site)}" data-lookup="${escapeHtml(r.lookup)}">` +
      `<summary><span class="ic">${ic}</span><span class="label">${escapeHtml(SITE_NAMES[r.site] || r.site)} <span class="tool">${LOOKUP_TOOLS[r.lookup] || r.lookup}</span></span>` +
      `<span class="att">${escapeHtml(attText)}</span><span class="val">${escapeHtml(val)}</span></summary>` +
      (r.attempts.length ? `<ul class="plan-list">${list}</ul>` : '') + '</details>';
  }).join('');
  const empty = rows.length ? '' : '<div class="stage active"><summary><span class="ic"><span class="spinner"></span></span><span class="label">Reading the request</span></summary></div>';
  return {
    key: 'progress', cls: 'progress-card',
    html: `<div class="title">${title}</div><div class="conf-note">Each lookup is one Temporal Activity. Retries happen inside it. Expand a row for its HTTP results.</div><div class="stages">${items}${empty}</div>`,
  };
}

function findingsBlock(view) {
  const st = view.state || {};
  if (!st.interpretation || !st.check) return null;
  const interp = st.interpretation;
  const sites = (st.check.sites || []).map((s) => SITE_NAMES[s] || s);
  let html = '';
  if (st.check.ok) {
    html += `<p><strong>Interpreted request:</strong> ${escapeHtml(sites.join(' and '))} at ${escapeHtml(fmt(st.check.requested_mbps))}` +
      `${st.check.requested_mbps >= 1000 ? ` (${escapeHtml(fmtShort(st.check.requested_mbps))})` : ''}.</p>`;
  }
  if (interp.summary) html += `<p>${escapeHtml(interp.summary)}</p>`;
  const facts = siteFacts(view).filter((f) => f.decision);
  if (facts.length) {
    html += '<table><thead><tr><th>Site</th><th>Subscribed</th><th>Requested</th><th>Circuit</th><th>Router</th><th>Outcome</th></tr></thead><tbody>' +
      facts.map((f) => `<tr data-site="${escapeHtml(f.site)}"><td data-label="Site">${escapeHtml(f.name)}</td>` +
        `<td data-label="Subscribed">${escapeHtml(fmt(f.current))}</td><td data-label="Requested">${escapeHtml(fmt(f.requested))}</td>` +
        `<td data-label="Circuit">${escapeHtml(fmt(f.circuit))}</td><td data-label="Router">${escapeHtml(fmt(f.router))}</td>` +
        `<td data-label="Outcome">${escapeHtml(f.decision.outcome_label)}</td></tr>`).join('') +
      '</tbody></table>';
    html += facts.map((f) => `<p>${escapeHtml(f.decision.reason)}</p>`).join('');
  }
  return { key: 'findings', cls: 'msg assistant', html };
}

function approvalBlock(view) {
  const st = view.state || {};
  const p = st.proposal;
  if (!p) return null;
  const held = (st.decisions || []).filter((d) => d.outcome !== 'eligible');
  const ds = view.decision_status;
  const decided = st.decision?.applied ? st.decision.decision : null;
  const canDecide = view.status === 'awaiting_approval' && ds === 'none';
  let banner = '';
  if (ds === 'sending') banner = '<div class="decision-banner">Sending decision</div>';
  if (ds === 'queued') banner = `<div class="decision-banner" id="decision-banner">Approval received by Temporal<span class="order-count">Orders: <strong id="approval-order-count">${view.order_count}</strong></span></div>`;
  if (decided === 'approve') banner = `<div class="decision-banner processed" id="decision-banner">Approved. The Workflow processed the decision.<span class="order-count">Orders: <strong id="approval-order-count">${view.order_count}</strong></span></div>`;
  if (decided === 'reject') banner = '<div class="decision-banner rejected" id="decision-banner">Rejected. No orders will be submitted.</div>';
  if (ds === 'queued' && view.receipt?.decision === 'reject') banner = '<div class="decision-banner" id="decision-banner">Rejection received by Temporal</div>';
  const lines = p.lines.map((l) =>
    `<div class="line" data-site="${escapeHtml(l.site)}"><span><strong>${escapeHtml(l.site_name)}</strong> <span class="svc">${escapeHtml(l.service_id)}</span></span>` +
    `<span>${escapeHtml(fmt(l.old_mbps))} to ${escapeHtml(fmt(l.new_mbps))}</span></div>`).join('');
  const heldNote = held.length ? `<div class="conf-note">Not included: ${held.map((d) => `${escapeHtml(d.site_name)} (${escapeHtml(d.outcome_label.toLowerCase())})`).join(', ')}.</div>` : '';
  return {
    key: 'approval', cls: 'approval-card',
    html: `<div class="title">Proposed change orders for your review</div>` +
      `<div class="desc">Eligible sites: ${p.lines.map((l) => escapeHtml(l.site_name)).join(', ')}. Orders so far: <strong id="orders-before">${view.order_count}</strong>. Approving releases the prepared order on the customer's behalf.</div>` +
      `<div class="conf-args-label">Existing service and speed change</div><div class="conf-args">${lines}</div>${heldNote}` +
      `<button class="pill approve" type="button" ${canDecide ? '' : 'disabled'}>Approve</button>` +
      `<button class="reject" type="button" ${canDecide ? '' : 'disabled'}>Reject</button>${banner}`,
    bind: (el) => {
      el.querySelector('.approve').onclick = () => decide(p.proposal_id, 'approve', el);
      el.querySelector('.reject').onclick = () => decide(p.proposal_id, 'reject', el);
    },
  };
}

function receiptBlock(view, attempts) {
  const orders = view.state?.orders || [];
  if (!orders.length) return null;
  const subs = attempts?.orders?.attempts || [];
  const rows = orders.map((o) =>
    `<div class="line receipt" data-site="${escapeHtml(o.site)}"><span><strong>${escapeHtml(SITE_NAMES[o.site] || o.site)}</strong> <span class="svc">${escapeHtml(o.service_id)}</span></span>` +
    `<span>${escapeHtml(fmt(o.old_mbps))} to ${escapeHtml(fmt(o.new_mbps))}</span><span class="svc">Receipt ${escapeHtml(o.receipt_id)}</span></div>`).join('');
  const subList = subs.map((a) =>
    `<li class="attempt"><span class="code ${a.http_status < 300 ? 'ok' : 'bad'}">HTTP ${a.http_status}</span><span>${escapeHtml(a.outcome.replaceAll('_', ' '))}</span>` +
    `<span class="meta">${escapeHtml(time(a.observed_at))} | key ${escapeHtml(a.order_key)} | Activity attempt ${escapeHtml(a.activity_attempt ?? '?')}</span></li>`).join('');
  const openKey = `${view.case_id}|orders`;
  return {
    key: 'receipt', cls: 'receipt-card',
    html: `<div class="title"><span style="color:var(--green)">${CHECK}</span>Order receipt${orders.length > 1 ? 's' : ''} from the order service</div>` +
      `<div class="conf-args">${rows}</div>` +
      `<details class="stage has-attempts" data-open-key="${escapeHtml(openKey)}"><summary><span class="ic">#</span><span class="label">Submissions recorded by the order service</span>` +
      `<span class="val">${subs.length} submission${subs.length === 1 ? '' : 's'}, ${orders.length} order${orders.length === 1 ? '' : 's'}</span></summary><ul class="plan-list">${subList}</ul></details>` +
      '<div class="conf-note">A demo change order was submitted. No network configuration was changed.</div>',
  };
}

function outcomeBlock(view) {
  const st = view.state || {};
  if (view.start_error && !view.run_id) return { key: 'outcome', cls: 'msg assistant error', html: `<p>${escapeHtml(view.start_error)}</p>` };
  switch (view.status) {
    case 'needs_clarification':
      return { key: 'outcome', cls: 'msg assistant', html: `<p>${escapeHtml(st.reason)}</p><p>Edit the request below and send it again.</p>` };
    case 'blocked':
      return { key: 'outcome', cls: 'msg assistant', html: '<p><strong>No site needs and qualifies for this upgrade, so no approval is needed and no orders were created.</strong></p>' };
    case 'rejected':
      return { key: 'outcome', cls: 'msg assistant', html: '<p>The proposal was rejected. No orders were submitted.</p>' };
    case 'completed':
      return { key: 'outcome', cls: 'msg assistant', html: `<p>${escapeHtml(st.reason)}</p>` };
    case 'error':
      return { key: 'outcome', cls: 'msg assistant error', html: `<p><strong>The case stopped.</strong> ${escapeHtml(st.reason)}</p><p>No orders were submitted.</p>` };
    default:
      return null;
  }
}

function typingBlock(view) {
  if (!IN_PROGRESS.has(view.status)) return null;
  const label = view.status === 'submitting' ? 'Submitting the approved order' : 'The agent is gathering evidence';
  return { key: 'typing', cls: 'msg assistant typing', html: `<span class="typing-dots" aria-hidden="true"><span></span><span></span><span></span></span><span class="typing-label">${label}</span>` };
}

// page render
function renderCase() {
  const view = app.view;
  if (!view) { renderBlocks([]); renderSummary(null); return; }
  const blocks = [
    { key: 'user', cls: 'msg user', html: escapeHtml(view.request_text) },
    progressBlock(view, app.attempts),
    findingsBlock(view),
    approvalBlock(view),
    receiptBlock(view, app.attempts),
    outcomeBlock(view),
    typingBlock(view),
  ].filter(Boolean);
  renderBlocks(blocks);
  renderSummary(view);
  renderChips();
  renderDrawer();
  if (view.status === 'needs_clarification' && app.prefilledFor !== view.case_id) {
    app.prefilledFor = view.case_id;
    $('input').value = view.request_text;
    autoGrow();
  }
}

function renderSummary(view) {
  const list = $('summary-items');
  const facts = view ? siteFacts(view) : [];
  $('summary-count').textContent = view ? `${facts.length} site${facts.length === 1 ? '' : 's'}` : 'no case';
  $('summary-orders').textContent = view ? String(view.order_count) : '0';
  const html = facts.length ? facts.map((f) => {
    const lim = f.decision?.limiting_component;
    const outcome = f.decision ? f.decision.outcome : 'pending';
    const label = f.decision ? f.decision.outcome_label : 'Gathering evidence';
    return `<div class="site-card" data-site="${escapeHtml(f.site)}"><div class="it-kind">Customer site</div><div class="it-title">${escapeHtml(f.name)}</div>` +
      `<div class="it-sub">${escapeHtml(f.service || 'service record pending')}</div><dl>` +
      `<dt>Subscribed today</dt><dd class="cur">${escapeHtml(fmt(f.current))}</dd>` +
      `<dt>Requested</dt><dd class="req">${escapeHtml(fmt(f.requested))}</dd>` +
      `<dt>Circuit limit</dt><dd class="circuit${lim === 'circuit' ? ' limit' : ''}">${escapeHtml(fmt(f.circuit))}</dd>` +
      `<dt>Router limit</dt><dd class="router${lim === 'router' ? ' limit' : ''}">${escapeHtml(fmt(f.router))}</dd></dl>` +
      `<div class="outcome ${escapeHtml(outcome)}">${escapeHtml(label)}</div></div>`;
  }).join('') : '<div class="itin-empty">Customer sites appear here as the agent gathers evidence.</div>';
  if (list.dataset.html !== html) { list.innerHTML = html; list.dataset.html = html; }
}

function renderChips() {
  const mode = app.view?.mode_label || app.config?.mode_label || 'Mode';
  $('mode-chip').textContent = mode;
  const chip = $('status-chip');
  const link = $('case-link');
  if (!app.view) { chip.hidden = true; link.hidden = true; return; }
  const [label, cls] = STATUS[app.view.status] || [app.view.status, 'pending'];
  chip.hidden = false;
  chip.textContent = label;
  chip.className = `chip status status-${cls}`;
  chip.dataset.status = app.view.status;
  link.hidden = false;
  link.href = app.view.temporal_ui_url;
  link.innerHTML = `<span class="label">Temporal execution </span>${escapeHtml(app.view.case_id)}`;
}

function renderDrawer() {
  const cfg = app.config;
  if (cfg) {
    $('as-mode').textContent = app.view?.mode_label || cfg.mode_label;
    $('as-model').textContent = `Model ${app.view?.model || cfg.model}`;
    $('crash-cmd').textContent = cfg.crash_command;
    $('restart-cmd').textContent = cfg.restart_command;
  }
  const w = app.worker;
  const online = !!w?.online;
  $('worker-state').textContent = w ? (online ? 'Online' : 'Offline') : 'unknown';
  $('worker-state').className = `worker-state ${online ? 'online' : 'offline'}`;
  $('worker-detail').textContent = w
    ? (online ? `PID ${w.pid}, ${w.mode}, task queue ${w.task_queue}${w.mode_mismatch ? ' (mode mismatch)' : ''}` : 'Not running. Cases wait durably in Temporal.')
    : 'Checking';
  $('controls-dot').className = `status-dot${w && !online ? ' offline' : ''}`;
  $('crash-row').hidden = !(online && app.view?.status === 'awaiting_approval');
  $('restart-row').hidden = !(w && !online);
}

// actions
async function decide(proposalId, decision, el) {
  el.querySelectorAll('button').forEach((b) => (b.disabled = true));
  try {
    const res = await call('POST', `/api/cases/${app.caseId}/decision`, { proposal_id: proposalId, decision });
    app.view = res.case;
    renderCase();
  } catch (e) {
    showError(e.message);
    await refresh();
  }
}

function faultChoices() {
  return {
    st_louis_current_speed: $('fault-stl').checked,
    tulsa_router_capacity: $('fault-tulsa').checked,
    lost_order_response: $('fault-lost').checked,
  };
}

async function submitRequest() {
  const text = $('input').value.trim();
  if (!text || app.busy) return;
  app.busy = true;
  $('send').disabled = true;
  if (!app.pendingToken) app.pendingToken = (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`).replace(/[^A-Za-z0-9_-]/g, '');
  try {
    const view = await call('POST', '/api/cases', { submit_token: app.pendingToken, request_text: text, faults: faultChoices() });
    app.pendingToken = null;
    $('input').value = '';
    openCase(view.case_id, view, true);
  } catch (e) {
    showError(e.message);
    if (e.data?.case) openCase(e.data.case.case_id, e.data.case, true);
  } finally {
    app.busy = false;
    $('send').disabled = false;
  }
}

function openCase(caseId, view, push) {
  app.caseId = caseId;
  app.view = view ? { ...view } : null;
  app.attempts = null;
  if (push && location.pathname !== `/cases/${caseId}`) history.pushState({}, '', `/cases/${caseId}`);
  $('composer-note').textContent = 'Sending starts a new case. The open case stays where it is.';
  renderCase();
  refresh();
}

function newCase() {
  app.caseId = null;
  app.view = null;
  app.attempts = null;
  app.pendingToken = null;
  if (location.pathname !== '/') history.pushState({}, '', '/');
  $('input').value = app.config?.featured_request || '';
  $('composer-note').textContent = 'Fault choices for this case are in Demo controls.';
  autoGrow();
  renderBlocks([]);
  renderSummary(null);
  renderChips();
  renderDrawer();
}

// polling
async function refresh() {
  if (!app.caseId) return;
  const id = app.caseId;
  try {
    const [view, attempts] = await Promise.all([
      call('GET', `/api/cases/${id}`),
      call('GET', `/api/cases/${id}/attempts`).catch(() => app.attempts),
    ]);
    if (id !== app.caseId) return;
    app.view = view;
    app.attempts = attempts;
    renderCase();
  } catch (e) {
    if (e.status === 404) { showError('That case does not exist.'); newCase(); }
  }
}

async function refreshWorker() {
  try { app.worker = await call('GET', '/api/worker-status'); } catch { app.worker = null; }
  renderDrawer();
}

// drawer and composer wiring
function openControls() {
  $('controls-panel').classList.add('open');
  $('controls-backdrop').classList.add('open');
  $('controls-toggle').setAttribute('aria-expanded', 'true');
  $('controls-panel').setAttribute('aria-hidden', 'false');
  refreshWorker();
}
function closeControls() {
  $('controls-panel').classList.remove('open');
  $('controls-backdrop').classList.remove('open');
  $('controls-toggle').setAttribute('aria-expanded', 'false');
  $('controls-panel').setAttribute('aria-hidden', 'true');
}
$('controls-toggle').onclick = () => ($('controls-panel').classList.contains('open') ? closeControls() : openControls());
$('controls-close').onclick = closeControls;
$('controls-backdrop').onclick = closeControls;
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeControls(); });
$('new-case-top').onclick = newCase;

const inputEl = $('input');
function autoGrow() { inputEl.style.height = 'auto'; inputEl.style.height = `${Math.min(inputEl.scrollHeight, 168)}px`; }
inputEl.addEventListener('input', () => { app.pendingToken = null; autoGrow(); });
inputEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submitRequest(); }
});
$('composer').addEventListener('submit', (e) => { e.preventDefault(); submitRequest(); });
['fault-stl', 'fault-tulsa', 'fault-lost'].forEach((id) => $(id).addEventListener('change', () => { app.pendingToken = null; }));
window.addEventListener('popstate', () => route());

function route() {
  const m = location.pathname.match(/^\/cases\/([A-Za-z0-9_-]+)$/);
  if (m) openCase(m[1], null, false); else newCase();
}

async function boot() {
  try {
    app.config = await call('GET', '/api/config');
    const f = app.config.default_faults || {};
    $('fault-stl').checked = !!f.st_louis_current_speed;
    $('fault-tulsa').checked = !!f.tulsa_router_capacity;
    $('fault-lost').checked = !!f.lost_order_response;
    if (app.config.temporal_error) showError(app.config.temporal_error);
  } catch (e) {
    showError(`Configuration unavailable: ${e.message}`);
  }
  route();
  refreshWorker();
  setInterval(refresh, 1000);
  setInterval(refreshWorker, 2000);
}

boot();
