/* Proactive Harness control plane — vanilla JS, no build step. */
'use strict';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  view: 'proactive',
  overview: null,
  integrations: [],
  integrationSummary: null,
  approvals: [],
  approvalSignature: '',
  governance: null,
  events: [],
  ws: null,
  wsRetry: 1000,
  filter: '',
  statusFilter: '',
};

const VIEW_META = {
  proactive: ['Proactive feed', 'Sense → Extract → Prioritize → Plan → Gate → Act → Verify → Learn'],
  approvals: ['Approvals', 'Dry-run diffs, one-tap approve / reject, and rollback'],
  integrations: ['Integrations', '63 repositories · live health matrix with real self-tests'],
  governance: ['Governance', 'Kill switch · budget ceiling · RBAC / trust · hash-chained audit'],
  hermes: ['Hermes chat', 'Native workspace Hermes dashboard, embedded unchanged'],
};

function esc(value) {
  return String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return '—';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function fmtDate(ts) {
  if (!ts) return '—';
  const d = new Date(Number(ts) * 1000);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString();
}

let toastTimer;
function toast(message, cls = '') {
  const el = $('#toast');
  el.textContent = message;
  el.className = `toast show ${cls}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = 'toast'; }, 4200);
}

async function api(path, options = {}) {
  const opts = { ...options };
  if (opts.body && typeof opts.body !== 'string') {
    opts.body = JSON.stringify(opts.body);
    opts.headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), opts.timeout || 30000);
  try {
    const res = await fetch(path, { ...opts, signal: controller.signal });
    const data = await res.json().catch(() => ({ ok: res.ok, error: `HTTP ${res.status}` }));
    if (!res.ok && data.ok !== false) data.ok = false;
    if (data.ok === false) {
      const err = data.error || `request failed (${res.status})`;
      throw new Error(typeof err === 'string' ? err : JSON.stringify(err));
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

function banner(message, cls = '') {
  const el = $('#banner');
  if (!message) { el.classList.add('hidden'); return; }
  el.textContent = message;
  el.className = `banner ${cls}`;
}

function setView(view) {
  if (!VIEW_META[view]) return;
  state.view = view;
  $$('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  $$('.view').forEach((v) => v.classList.toggle('active', v.id === `view-${view}`));
  $('#view-title').textContent = VIEW_META[view][0];
  $('#view-sub').textContent = VIEW_META[view][1];
  if (view === 'approvals') loadApprovals();
  if (view === 'integrations') loadIntegrations();
  if (view === 'governance') loadGovernance();
  if (view === 'hermes') checkHermes();
}

/* ----------------------------- overview ----------------------------- */
async function loadOverview() {
  try {
    const data = await api('/api/overview');
    state.overview = data;
    const counts = (data.integrations && data.integrations.states) || {};
    const approvals = data.approvals || {};
    const paused = data.governance && data.governance.kill_switch && data.governance.kill_switch.paused;
    const budget = (data.governance && data.governance.budget) || {};
    const pending = approvals.pending || 0;

    $('#nav-pending').textContent = pending;
    $('#nav-active').textContent = counts.active || 0;

    const kill = $('#kill-chip');
    kill.textContent = paused ? 'kill switch: PAUSED' : 'kill switch: armed';
    kill.className = `chip ${paused ? 'bad' : 'on'}`;

    const b = $('#budget-chip');
    const pct = Number(budget.pct_used || 0);
    b.textContent = `budget: $${Number(budget.spent_usd || 0).toFixed(2)} / $${Number(budget.ceiling_usd || 0).toFixed(2)}`;
    b.className = `chip ${pct >= 100 ? 'bad' : pct >= 80 ? 'warn' : ''}`;

    const hermesOk = data.hermes === true || !!(data.hermes && (data.hermes.ok ?? data.hermes.reachable));
    const dot = $('#dot-hermes');
    dot.className = `dot ${hermesOk ? 'ok' : 'bad'}`;
    if (data.hermes && (data.hermes.detail || data.hermes.error)) dot.title = data.hermes.detail || data.hermes.error;

    if (data.state_error) {
      banner(`Harness state reported an error: ${data.state_error}`);
    } else if (data.hermes && hermesOk === false) {
      banner('Workspace Hermes dashboard (:9219) is not reachable yet. The harness UI and MCP tools keep working; start it with scripts/dev.sh.');
    } else {
      banner('');
    }
    $('#tick-interval').textContent = data.proactive && data.proactive.interval_seconds != null
      ? String(data.proactive.interval_seconds) : '—';
  } catch (err) {
    banner(`Cannot reach the harness API: ${err.message}`);
  }
}

/* ----------------------------- proactive ---------------------------- */
function renderProactive() {
  const o = state.overview || {};
  const p = o.proactive || {};
  const integ = o.integrations || {};
  const states = integ.states || {};
  const counts = p.last_result ? { obs: (p.last_result.observations || []).length, props: (p.last_result.proposals || []).length } : { obs: 0, props: 0 };
  $('#proactive-stats').innerHTML = [
    ['Ticks', p.ticks ?? 0, ''],
    ['Observations', counts.obs, 'accent'],
    ['Proposed', counts.props, 'warn'],
    ['Pending approvals', (o.approvals || {}).pending || 0, ''],
    ['Integrations active', states.active || 0, 'accent'],
    ['Needs config', states['ready-needs-config'] || 0, 'warn'],
    ['Degraded', states.degraded || 0, (states.degraded || 0) ? 'bad' : ''],
  ].map(([label, n, cls]) => `<div class="stat ${cls}"><div class="n">${esc(n)}</div><div class="l">${esc(label)}</div></div>`).join('');

  $('#cycle-stamp').textContent = p.last_result
    ? `cycle ${String(p.last_result.id || '').slice(0, 8)} · ${fmtTime(p.last_result.started_at)}`
    : 'no cycle yet';

  const stages = (p.last_result && p.last_result.stages) || {};
  const order = ['sense', 'extract', 'prioritize', 'plan', 'gate', 'act', 'verify', 'learn'];
  $('#stages').innerHTML = order.map((name) => {
    const raw = stages[name];
    let value = '—';
    let fill = 0;
    let cls = '';
    if (raw && typeof raw === 'object') {
      const skipped = raw.skipped || raw.skip;
      if (skipped) { value = 'skip'; cls = 'skip'; fill = 100; }
      else {
        const numeric = Object.entries(raw)
          .filter(([, v]) => typeof v === 'number')
          .sort((a, b) => b[1] - a[1])[0];
        if (numeric) {
          value = String(numeric[1]);
          fill = Math.min(100, 12 + numeric[1] * 18);
        } else {
          const list = Object.values(raw).find((v) => Array.isArray(v));
          value = String(raw.count ?? (list ? list.length : Object.keys(raw).length));
          fill = 45;
        }
        cls = 'done';
      }
    } else if (!raw) {
      value = 'wait';
      cls = 'skip';
      fill = 0;
    }
    return `<div class="stage ${cls}"><span>${esc(name)}</span><span class="bar"><i style="width:${fill}%"></i></span><span class="v">${esc(value)}</span></div>`;
  }).join('');

  const sensors = (stages.sense && stages.sense.sensors) || null;
  if (sensors && typeof sensors === 'object') {
    $('#sensors').innerHTML = Object.entries(sensors).map(([name, v]) => {
      const text = typeof v === 'number' ? `${v} obs` : (v && v.error ? v.error : JSON.stringify(v));
      return `<div class="sensor"><span>${esc(name)}</span><b>${esc(text)}</b></div>`;
    }).join('');
  } else {
    $('#sensors').innerHTML = '<div class="empty">No sensor data yet — run a tick.</div>';
  }

  const priority = p.priority || {};
  const weighted = priority.rows || [];
  $('#weights').innerHTML = weighted.length ? weighted.map((row) => {
    const auto = row.decision === 'autonomous';
    const skip = row.decision === 'skip';
    return `<div class="sensor"><span>${esc(row.category)} · ${esc(String(row.key).slice(0, 26))}</span><b class="${skip ? 'muted' : ''}">${esc(row.weight)}${auto ? ' · auto' : skip ? ' · skip' : ''}</b></div>`;
  }).join('') : `<div class="empty">No weighted items yet — the thresholds are autonomy ≥ ${esc(priority.autonomy_weight ?? '—')}.</div>`;

  renderFeed();
}

function renderFeed() {
  const feed = $('#feed');
  if (!state.events.length) {
    feed.innerHTML = '<div class="empty">No events yet. The stream is live; run a tick or wait for the scheduler.</div>';
    return;
  }
  feed.innerHTML = state.events.slice(0, 120).map((e) => {
    const sev = ['info', 'notice', 'warn', 'error'].includes(e.severity) ? e.severity : 'info';
    const payload = e.payload && Object.keys(e.payload).length ? JSON.stringify(e.payload) : '';
    return `<div class="event ${sev}">
      <div class="t">${esc(fmtTime(e.ts))}</div>
      <div>
        <div class="k">${esc(e.kind)} <span class="src">· ${esc(e.source || 'system')}</span>${e.payload && e.payload.weight != null ? ` <span class="src">· w ${esc(e.payload.weight)}</span>` : ''}</div>
        ${payload ? `<div class="d">${esc(payload.length > 320 ? `${payload.slice(0, 320)}…` : payload)}</div>` : ''}
      </div>
    </div>`;
  }).join('');
}

async function loadProactive() {
  try {
    const data = await api('/api/proactive');
    if (Array.isArray(data.events)) {
      state.events = data.events.slice().reverse();
      if (!state.overview) state.overview = {};
      state.overview.proactive = data;
    }
    renderProactive();
  } catch (err) {
    toast(`Proactive feed: ${err.message}`, 'err');
  }
}

async function tick(dryRun) {
  const button = dryRun ? $('#btn-tick-dry') : $('#btn-tick-live');
  button.disabled = true;
  try {
    const data = await api('/api/proactive/tick', { method: 'POST', body: { dry_run: dryRun }, timeout: 120000 });
    const result = data.result || {};
    const stages = Object.keys(result.stages || {});
    toast(`${dryRun ? 'Dry-run' : 'Live'} cycle: ${(result.observations || []).length} observations, ${(result.proposals || []).length} proposals, ${stages.length}/8 stages`, 'ok');
    await loadProactive();
    await loadOverview();
  } catch (err) {
    toast(`Tick failed: ${err.message}`, 'err');
  } finally {
    button.disabled = false;
  }
}

/* ----------------------------- approvals ---------------------------- */
function diffHtml(text) {
  if (!text) return '<div class="result-line">No diff attached to this proposal.</div>';
  return `<pre class="diff">${String(text).split('\n').map((line) => {
    const cls = line.startsWith('+') && !line.startsWith('+++') ? 'add'
      : line.startsWith('-') && !line.startsWith('---') ? 'del' : '';
    return cls ? `<span class="${cls}">${esc(line)}</span>` : esc(line);
  }).join('\n')}</pre>`;
}

function approvalCard(p) {
  const pending = p.status === 'pending';
  const score = {
    critical: 'bad', warn: 'warn', notice: '', info: '',
  }[p.severity] || '';
  return `<article class="approval" data-id="${esc(p.id)}">
    <div class="approval-head">
      <div>
        <h3>${esc(p.title)}</h3>
        <div class="approval-meta">
          <span class="pill ${esc(p.status)}">${esc(p.status)}</span>
          <span class="pill ${score}">${esc(p.severity || 'info')}</span>
          ${p.payload && p.payload.weight != null ? `<span class="pill">w ${esc(p.payload.weight)}${p.payload.category ? ` · ${esc(p.payload.category)}` : ''}</span>` : ''}
          <span>${esc(p.action_class)}</span>
          <span>${esc(p.source)}</span>
          <span>${esc(p.id)}</span>
          <span>${esc(fmtDate(p.created_at))}</span>
        </div>
        <div class="muted small" style="margin-top:5px">${esc(p.rationale || '')}</div>
      </div>
      <div class="approval-actions">
        ${pending ? `
          <input class="input compact note-input" data-role="note" placeholder="note (audited)" />
          <button class="btn tiny" data-decide="approve">Approve</button>
          <button class="btn tiny ghost" data-decide="reject">Reject</button>` : ''}
        ${p.status === 'executed' ? '<button class="btn tiny ghost" data-decide="rollback">Rollback</button>' : ''}
      </div>
    </div>
    ${diffHtml(p.diff)}
    ${p.result ? `<div class="result-line"><b>Result:</b> ${esc(typeof p.result === 'string' ? p.result : JSON.stringify(p.result))}</div>` : ''}
    ${p.note ? `<div class="result-line"><b>Note:</b> ${esc(p.note)}${p.actor ? ` · by ${esc(p.actor)}` : ''}</div>` : ''}
  </article>`;
}

async function loadApprovals(force = false) {
  try {
    const data = await api(`/api/approvals?status=${$('#approval-filter').value}`);
    const rows = data.proposals || data.rows || [];
    const signature = rows.map((p) => `${p.id}:${p.status}`).join('|');
    if (!force && signature === state.approvalSignature) return;
    state.approvalSignature = signature;
    state.approvals = rows;
    $('#approval-list').innerHTML = rows.length
      ? rows.map(approvalCard).join('')
      : '<div class="empty">Queue is clear. The proactive engine stages proposals here before anything irreversible happens.</div>';
  } catch (err) {
    $('#approval-list').innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
}

async function decide(id, decision, note) {
  try {
    const data = await api(`/api/approvals/${encodeURIComponent(id)}/${decision}`, {
      method: 'POST', body: { note: note || '', actor: 'operator' }, timeout: 120000,
    });
    const status = data.proposal ? data.proposal.status : decision;
    toast(`${id}: ${status}`, decision === 'reject' ? '' : 'ok');
    if (data.proposal && decision === 'rollback') {
      toast(`Rollback: ${data.proposal.result ? JSON.stringify(data.proposal.result).slice(0, 160) : 'requested'}`);
    }
    state.approvalSignature = '';
    await loadApprovals(true);
    await loadOverview();
  } catch (err) {
    toast(`${decision} failed: ${err.message}`, 'err');
  }
}

/* ----------------------------- integrations ------------------------- */
function renderIntegrationStats() {
  const s = state.integrationSummary || {};
  const states = s.states || {};
  const items = [
    ['Total registered', s.total ?? state.integrations.length, ''],
    ['Implemented', s.implemented ?? state.integrations.length, 'accent'],
    ['Active', states.active || 0, 'accent'],
    ['Needs config', states['ready-needs-config'] || 0, 'warn'],
    ['Sidecar stopped', states['sidecar-stopped'] || 0, ''],
    ['Degraded', states.degraded || 0, (states.degraded || 0) ? 'bad' : ''],
    ['Disabled', states.disabled || 0, ''],
  ];
  $('#integration-stats').innerHTML = items.map(([label, n, cls]) =>
    `<div class="stat ${cls}"><div class="n">${esc(n)}</div><div class="l">${esc(label)}</div></div>`).join('');
}

function integrationRow(row) {
  const tools = Array.isArray(row.mcp_tools) ? row.mcp_tools : [];
  const hay = `${row.name} ${row.subsystem} ${row.repo || ''} ${row.detail || ''}`.toLowerCase();
  if (state.filter && !hay.includes(state.filter)) return '';
  if (state.statusFilter && row.status !== state.statusFilter) return '';
  const latency = row.latency_ms == null ? '—' : `${Math.round(row.latency_ms)} ms`;
  return `<tr data-id="${esc(row.id)}" data-name="${esc(row.name)}">
    <td><div class="name">${esc(row.name)}</div><div class="repo">${esc(row.repo || '')}</div></td>
    <td>${esc(row.subsystem || '')}</td>
    <td class="mono">T${esc(row.tier ?? '?')}</td>
    <td><span class="pill ${esc(row.status)}">${esc(row.status)}</span></td>
    <td class="lat">${esc(latency)}</td>
    <td class="det">${esc(row.detail || '')}</td>
    <td><button class="btn tiny ghost" data-selftest="${esc(row.id)}">Self-test</button>
      ${tools.length ? `<button class="btn tiny ghost" data-tools="${esc(row.id)}" title="${esc(tools.join(', '))}">${tools.length} tools</button>` : ''}
    </td>
  </tr>`;
}

function renderIntegrations() {
  const body = $('#integration-body');
  const rows = state.integrations.map(integrationRow).join('');
  const shown = state.integrations.filter((row) => {
    const hay = `${row.name} ${row.subsystem} ${row.repo || ''} ${row.detail || ''}`.toLowerCase();
    return (!state.filter || hay.includes(state.filter)) && (!state.statusFilter || row.status === state.statusFilter);
  }).length;
  body.innerHTML = shown ? rows : '<tr><td colspan="7" class="empty">No integrations match this filter.</td></tr>';
  renderIntegrationStats();
}

async function loadIntegrations() {
  try {
    const data = await api('/api/integrations', { timeout: 60000 });
    state.integrations = data.rows || [];
    state.integrationSummary = data.summary || null;
    renderIntegrations();
  } catch (err) {
    $('#integration-body').innerHTML = `<tr><td colspan="7" class="empty">${esc(err.message)}</td></tr>`;
  }
}

async function selfTest(id) {
  const button = document.querySelector(`[data-selftest="${CSS.escape(id)}"]`);
  if (button) { button.disabled = true; button.textContent = 'testing…'; }
  try {
    const data = await api(`/api/integrations/${encodeURIComponent(id)}/self-test`, { method: 'POST', timeout: 90000 });
    const r = data.result || {};
    const ok = data.ok === true;
    toast(`${id}: ${ok ? 'self-test passed' : 'self-test failed'} · ${r.detail || r.error || ''}`.slice(0, 240), ok ? 'ok' : 'err');
    if (button) button.textContent = ok ? 'passed' : 'failed';
  } catch (err) {
    toast(`${id}: ${err.message}`, 'err');
    if (button) button.textContent = 'error';
  }
  await loadIntegrations();
  await loadOverview();
}

async function sweep() {
  const button = $('#btn-sweep');
  button.disabled = true;
  button.textContent = 'Sweeping…';
  try {
    const data = await api('/api/integrations/sweep', { method: 'POST', timeout: 180000 });
    state.integrations = data.rows || [];
    state.integrationSummary = data.summary || null;
    renderIntegrations();
    toast(`Sweep complete: ${(data.rows || []).length} adapters probed`, 'ok');
    await loadOverview();
  } catch (err) {
    toast(`Sweep failed: ${err.message}`, 'err');
  } finally {
    button.disabled = false;
    button.textContent = 'Sweep all';
  }
}

/* ----------------------------- governance --------------------------- */
function renderGovernance(g) {
  const kill = g.kill_switch || {};
  const budget = g.budget || {};
  const audit = g.audit || {};
  $('#kill-state').textContent = kill.paused ? 'PAUSED' : 'ARMED';
  $('#kill-state').className = `chip ${kill.paused ? 'bad' : 'on'}`;

  const pct = Math.max(0, Math.min(100, Number(budget.pct_used || 0)));
  const fill = $('#budget-fill');
  fill.style.width = `${pct}%`;
  fill.className = `meter-fill ${pct >= 100 ? 'over' : ''}`;
  $('#budget-text').textContent = `$${Number(budget.spent_usd || 0).toFixed(2)} spent · $${Number(budget.remaining_usd || 0).toFixed(2)} left of $${Number(budget.ceiling_usd || 0).toFixed(2)} (${pct.toFixed(1)}%)`;
  $('#budget-models').textContent = `day ${budget.day || '—'} · ${(budget.entries || []).length} entries`;

  $('#audit-chip').textContent = audit.chain_ok ? `chain verified · ${audit.records} records` : `chain BROKEN · ${audit.detail || ''}`;
  $('#audit-chip').className = `chip ${audit.chain_ok ? 'on' : 'bad'}`;

  const roles = g.roles || {};
  $('#roles').innerHTML = Object.entries(roles).map(([role, perms]) =>
    `<div><b>${esc(role)}</b> ${esc((perms || []).join(', '))}</div>`).join('') || '<span class="muted">—</span>';

  const trust = g.trust || [];
  $('#trust').innerHTML = trust.length ? trust.map((t) => {
    const cls = t.requires_approval ? 'warn' : '';
    return `<div><b>${esc(t.action_class)}</b> <span class="pill ${cls}">${esc(t.tier)}</span> <span class="muted">${t.observations ?? 0} obs</span></div>`;
  }).join('') : '<span class="muted">—</span>';

  const router = g.router || {};
  const providers = router.providers || {};
  $('#router-providers').innerHTML = Object.entries(providers).map(([name, ok]) =>
    `<span class="pill ${ok ? 'active' : 'disabled'}">${esc(name)}: ${ok ? 'key set' : 'no key'}</span>`).join('') || '<span class="muted">—</span>';
}

async function loadGovernance() {
  try {
    const data = await api('/api/governance');
    state.governance = data;
    renderGovernance(data);
    await Promise.all([loadAudit(), loadRouterPreview(), loadMemory()]);
  } catch (err) {
    toast(`Governance: ${err.message}`, 'err');
  }
}

async function loadAudit() {
  try {
    const data = await api('/api/audit?limit=120');
    $('#audit-chip').textContent = data.chain_ok ? `chain verified · ${data.records.length} shown` : 'chain BROKEN';
    $('#audit-chip').className = `chip ${data.chain_ok ? 'on' : 'bad'}`;
    $('#audit-body').innerHTML = (data.records || []).slice().reverse().map((r) =>
      `<tr><td class="lat">${esc(fmtTime(r.ts))}</td><td>${esc(r.actor)}</td><td class="mono">${esc(r.action)}</td>
       <td class="det">${esc(JSON.stringify(r.detail || {}).slice(0, 180))}</td></tr>`).join('')
      || '<tr><td colspan="4" class="empty">No audit records yet.</td></tr>';
  } catch (err) {
    $('#audit-body').innerHTML = `<tr><td colspan="4" class="empty">${esc(err.message)}</td></tr>`;
  }
}

async function loadRouterPreview() {
  try {
    const data = await api('/api/router/preview?strength=1');
    const r = data.route || {};
    $('#router-preview').textContent = `strength ${r.strength} → ${r.model} (${r.provider}) · ~$${Number(r.estimated_usd || 0).toFixed(5)}\n${r.reason || ''}`;
  } catch (err) {
    $('#router-preview').textContent = err.message;
  }
}

async function loadMemory() {
  try {
    const data = await api('/api/memory?limit=12');
    const stats = data.stats || {};
    $('#memory-stats').textContent = `${stats.total ?? 0} records · ${stats.kinds ? Object.keys(stats.kinds).length : 0} kinds`;
    $('#memory-rows').innerHTML = (data.rows || []).map((row) =>
      `<div class="memory-row"><div>${esc(row.text)}</div><div class="meta">${esc(row.kind)} · ${esc(fmtDate(row.ts))}${row.tags && row.tags.length ? ` · ${esc(row.tags.join(', '))}` : ''}</div></div>`
    ).join('') || '<div class="empty">Memory is empty. Notes you write are stored in the unified SQLite memory.</div>';
  } catch (err) {
    $('#memory-rows').innerHTML = `<div class="empty">${esc(err.message)}</div>`;
  }
}

async function toggleKill(paused) {
  const reason = $('#kill-reason').value.trim() || (paused ? 'operator pause' : 'operator resume');
  try {
    const data = await api('/api/governance/pause', { method: 'POST', body: { paused, reason } });
    const ks = data.kill_switch || {};
    toast(`Kill switch ${ks.paused ? 'engaged' : 'released'}${reason ? `: ${reason}` : ''}`, paused ? 'err' : 'ok');
    await loadGovernance();
    await loadOverview();
  } catch (err) {
    toast(`Kill switch failed: ${err.message}`, 'err');
  }
}

/* ----------------------------- hermes ------------------------------- */
async function checkHermes() {
  try {
    const data = await api('/api/overview');
    const h = data.hermes;
    const ok = h === true || !!(h && (h.ok ?? h.reachable));
    $('#dot-hermes').className = `dot ${ok ? 'ok' : 'bad'}`;
    $('#hermes-fallback').classList.toggle('hidden', !!ok);
    if (!ok) {
      $('#hermes-fallback').textContent = `Workspace Hermes dashboard is not reachable at 127.0.0.1:9219 yet.${h && (h.detail || h.error) ? ` ${h.detail || h.error}` : ''} The embedded frame will connect as soon as it starts.`;
    }
  } catch (_) { /* the dot loader already reports API health */ }
}

/* ----------------------------- websocket ----------------------------- */
function connectWs() {
  const chip = $('#ws-chip');
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  let ws;
  try {
    ws = new WebSocket(`${proto}//${location.host}/ws`);
  } catch (_) {
    chip.textContent = 'live: unsupported';
    return;
  }
  state.ws = ws;
  ws.onopen = () => {
    state.wsRetry = 1000;
    chip.className = 'chip live on';
    chip.innerHTML = '<i></i> live';
  };
  ws.onmessage = (msg) => {
    let data;
    try { data = JSON.parse(msg.data); } catch (_) { return; }
    if (data.type === 'history') {
      state.events = (data.events || []).slice().reverse();
      renderFeed();
    } else if (data.type === 'event' && data.event) {
      state.events.unshift(data.event);
      if (state.events.length > 250) state.events.length = 250;
      if (state.view === 'proactive') renderFeed();
      if (['approval', 'ui.approval', 'proactive.tick', 'gateway.webhook', 'evals.result', 'ui.sweep'].includes(data.event.kind)) {
        loadOverview();
        if (state.view === 'approvals') loadApprovals();
      }
    }
  };
  ws.onclose = () => {
    chip.className = 'chip live';
    chip.innerHTML = '<i></i> reconnecting';
    setTimeout(connectWs, state.wsRetry);
    state.wsRetry = Math.min(state.wsRetry * 1.8, 15000);
  };
  ws.onerror = () => { try { ws.close(); } catch (_) { /* ignore */ } };
}

/* ----------------------------- wiring ------------------------------- */
function wire() {
  $('#nav').addEventListener('click', (ev) => {
    const button = ev.target.closest('.nav-item');
    if (button) setView(button.dataset.view);
  });

  $('#btn-tick-dry').addEventListener('click', () => tick(true));
  $('#btn-tick-live').addEventListener('click', () => tick(false));
  $('#btn-trigger').addEventListener('click', async () => {
    try {
      await api('/api/proactive/trigger', { method: 'POST' });
      toast('Cycle queued; the service wakes immediately.', 'ok');
    } catch (err) { toast(err.message, 'err'); }
  });

  $('#btn-approvals-refresh').addEventListener('click', () => loadApprovals(true));
  $('#approval-filter').addEventListener('change', () => loadApprovals(true));
  $('#approval-list').addEventListener('click', (ev) => {
    const button = ev.target.closest('[data-decide]');
    if (!button) return;
    const card = button.closest('.approval');
    const note = card.querySelector('[data-role="note"]');
    decide(card.dataset.id, button.dataset.decide, note ? note.value : '');
  });

  $('#btn-sweep').addEventListener('click', sweep);
  $('#integration-search').addEventListener('input', (ev) => {
    state.filter = ev.target.value.trim().toLowerCase();
    renderIntegrations();
  });
  $('#integration-filter').addEventListener('change', (ev) => {
    state.statusFilter = ev.target.value;
    renderIntegrations();
  });
  $('#integration-body').addEventListener('click', (ev) => {
    const test = ev.target.closest('[data-selftest]');
    if (test) { selfTest(test.dataset.selftest); return; }
    const tools = ev.target.closest('[data-tools]');
    if (tools) {
      const row = state.integrations.find((r) => r.id === tools.dataset.tools);
      if (row) toast(`${row.name}: ${(row.mcp_tools || []).join(', ') || 'no MCP tools declared'}`);
    }
  });

  $('#btn-pause').addEventListener('click', () => toggleKill(true));
  $('#btn-resume').addEventListener('click', () => toggleKill(false));
  $('#spend-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const amount = Number($('#spend-amount').value);
    const label = $('#spend-label').value.trim() || 'manual entry';
    if (!amount || amount <= 0) { toast('Enter a positive USD amount', 'err'); return; }
    try {
      const data = await api('/api/governance/spend', { method: 'POST', body: { amount_usd: amount, label } });
      toast(`Recorded $${amount.toFixed(4)} · remaining $${Number((data.budget || {}).remaining_usd || 0).toFixed(2)}`, 'ok');
      $('#spend-amount').value = '';
      $('#spend-label').value = '';
      await loadGovernance();
      await loadOverview();
    } catch (err) { toast(err.message, 'err'); }
  });

  $('#btn-evals').addEventListener('click', async () => {
    const el = $('#eval-result');
    el.textContent = 'Running contract suite…';
    try {
      const data = await api('/api/evals/run', { timeout: 120000 });
      const r = data.suite || data.result || data;
      el.innerHTML = `<b>${r.ok ? 'PASS' : 'FAIL'}</b> · ${r.passed}/${r.total} passed · ${r.failed} failed<br><span class="mono small">${esc(JSON.stringify(r.cases || r.results || []).slice(0, 900))}</span>`;
      toast(`Evals: ${r.passed}/${r.total} passed`, r.ok ? 'ok' : 'err');
    } catch (err) { el.textContent = `Eval run failed: ${err.message}`; }
  });

  $('#memory-form').addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const text = $('#memory-q').value.trim();
    if (!text) return;
    try {
      const data = await api('/api/memory', { method: 'POST', body: { text, kind: 'note', tags: ['operator'] } });
      $('#memory-q').value = '';
      toast(`Remembered #${data.id}`, 'ok');
      await loadMemory();
      await loadOverview();
    } catch (err) { toast(err.message, 'err'); }
  });
  $('#memory-q').addEventListener('keydown', (ev) => {
    if (ev.key !== 'Enter' || ev.target.value.trim()) return;
    ev.preventDefault();
  });

  $$('.legend').forEach((el) => {
    el.innerHTML = ['active', 'ready-needs-config', 'sidecar-stopped', 'degraded', 'disabled']
      .map((s) => `<span><span class="pill ${s}">${s}</span></span>`).join('');
  });
}

async function boot() {
  wire();
  connectWs();
  await loadOverview();
  renderProactive();
  await Promise.all([loadIntegrations(), loadApprovals(true)]);
  // The overview contains the last cycle; refresh it once the panels are up.
  if (!state.overview || !state.overview.proactive) await loadProactive();
  checkHermes();
  setInterval(loadOverview, 15000);
  setInterval(() => {
    if (state.view === 'approvals') loadApprovals();
    if (state.view === 'governance') loadGovernance();
  }, 20000);
}

document.addEventListener('DOMContentLoaded', boot);
