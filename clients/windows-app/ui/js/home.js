/* ---------------- workspace ---------------- */
function currentTask() {
  const all = S.tasks || [];
  if (S.current_task != null) {
    const t = all.find((x) => String(x.id) === String(S.current_task));
    if (t) return t;
  }
  const busy = all.filter((x) => x.state === 'active' || x.state === 'queued');
  if (busy.length) return busy[busy.length - 1];
  return all.length ? all[all.length - 1] : null;
}

function desktopTask() {
  const d = (S && (S.desktop || ((S.session && S.session.task) ? S.session : null))) || null;
  const t = d && d.task;
  if (!t || typeof t !== 'object') return null;
  const id = t.id == null ? '' : String(t.id);
  if (!id) return null;
  const rev = Number.isFinite(Number(t.revision)) ? Number(t.revision) : null;
  return { id, revision: rev, phase: typeof t.phase === 'string' ? t.phase : null };
}
function desktopCardHtml() {
  const d = desktopView();
  const ds = desktopSettings();
  const surfaceText = ds.idle_visibility === 'icon' ? 'Tray icon' : 'Hidden';
  const activeSurface = d.surface && d.surface !== 'hidden' && d.surface !== 'icon' && SURFACE_LABEL[d.surface]
    ? SURFACE_LABEL[d.surface] : null;
  const hotkey = (S && S.hotkey) || 'Ctrl+Alt+Space';
  const hiddenHint = ds.idle_visibility === 'icon'
    ? 'Show desktop assistant icon: on — Aivela keeps a tray icon while idle.'
    : 'Show desktop assistant icon: off (Hidden). Turn it on in Settings → Desktop → While idle → Tray icon.';
  return `<section class="card desktop-card" id="desktopCard">
    <div class="card-head"><span class="eyebrow">Desktop assistant</span><span class="spacer"></span>
      ${activeSurface ? `<span class="state-badge active"><span class="off-dot"></span>Active: ${esc(activeSurface)}</span>` : ''}
      <span class="state-badge${ds.idle_visibility === 'icon' ? ' active' : ''}"><span class="off-dot"></span>Desktop: ${esc(surfaceText)}</span></div>
    <div class="desktop-row"><span class="dk">Talk shortcut</span><span class="hotkey desktop-hotkey">${esc(hotkey)}</span>
      <span class="dk-hint">Hold to talk, release to send</span></div>
    <div class="desktop-row"><button class="btn primary small" data-act="open-quick">Open quick panel</button></div>
    <div class="hint">${esc(hiddenHint)}</div>
  </section>`;
}

/* ---------------- Task Run View ---------------- */
let dismissedRunKey = '';
function runView() {
  // Preferred: the bridge-published run. Fallbacks keep an older backend working.
  const r = S && S.run;
  if (r && typeof r === 'object' && r.id != null && String(r.id) !== '') {
    return {
      id: String(r.id),
      revision: Number.isFinite(Number(r.revision)) ? Number(r.revision) : null,
      phase: typeof r.phase === 'string' ? r.phase : 'running',
      title: typeof r.title === 'string' ? r.title : '',
      app: typeof r.app === 'string' ? r.app : '',
      mode: typeof r.mode === 'string' ? r.mode : '',
      started_at: Number.isFinite(Number(r.started_at)) ? Number(r.started_at) : null,
      updated_at: Number.isFinite(Number(r.updated_at)) ? Number(r.updated_at) : null,
      finished_at: Number.isFinite(Number(r.finished_at)) ? Number(r.finished_at) : null,
      verified_count: r.verified_count != null ? Number(r.verified_count) : null,
      total: r.total != null ? Number(r.total) : null,
      last_error: typeof r.last_error === 'string' ? r.last_error : '',
      result_summary: typeof r.result_summary === 'string' ? r.result_summary : '',
      steps: Array.isArray(r.steps) ? r.steps : [],
      presented: !!((S.desktop && S.desktop.task) || (S.session && S.session.task)),
    };
  }
  const dt = desktopTask();
  if (dt) return Object.assign({ title: '', app: '', mode: '', started_at: null, updated_at: null, finished_at: null, verified_count: null, total: null, last_error: '', result_summary: '', steps: [], presented: true }, dt);
  const active = currentTask();
  if (active && (active.state === 'active' || active.state === 'queued')) {
    return { id: String(active.id), revision: null, phase: active.state === 'queued' ? 'planning' : 'running', title: active.title || '', app: '', mode: '', started_at: null, updated_at: null, finished_at: null, verified_count: null, total: null, last_error: '', result_summary: '', steps: [], presented: false };
  }
  return null;
}
function runIsActive(run) { return !!run && !TERMINAL_PHASES.includes(run.phase || ''); }

const STEP_KIND = {
  succeeded: 'ok', success: 'ok', ok: 'ok', done: 'ok', completed: 'ok', verified: 'ok',
  failed: 'err', error: 'err', denied: 'err', rejected: 'err', timeout: 'err',
  pending: 'pending', running: 'pending', in_progress: 'pending', queued: 'pending',
  awaiting_confirm: 'warn', needs_approval: 'warn', waiting: 'warn',
};
function stepKind(status) { return STEP_KIND[String(status || '').toLowerCase()] || 'idle'; }
function opLabel(op) {
  const p = String(op || '').split(':')[0].split('/')[0].toLowerCase();
  const map = { act: 'Act', action: 'Act', click: 'Act', type: 'Act', key: 'Act', input: 'Act', observe: 'Observe', observation: 'Observe', plan: 'Plan', planning: 'Plan', verify: 'Verify', verification: 'Verify', confirm: 'Confirm', recover: 'Recover' };
  return map[p] || (p ? p.charAt(0).toUpperCase() + p.slice(1) : 'Step');
}
function evidenceText(ev) {
  if (ev == null) return '';
  if (typeof ev === 'string') return ev.slice(0, 120);
  if (Array.isArray(ev)) return ev.length ? ev.length + ' items' : '';
  if (typeof ev !== 'object') return String(ev);
  const bits = [];
  for (const k of Object.keys(ev).slice(0, 3)) {
    const v = ev[k];
    if (v == null) continue;
    bits.push(k + ': ' + (typeof v === 'object' ? (Array.isArray(v) ? v.length + ' items' : '{…}') : String(v).slice(0, 40)));
  }
  return bits.join(' · ');
}
function runSteps(run) {
  const journal = Array.isArray(run.steps) ? run.steps : [];
  if (journal.length) {
    return journal.slice(-20).map((s, i) => ({
      key: s.action_id || ('j' + i),
      kind: stepKind(s.status),
      op: opLabel(s.operation),
      detail: evidenceText(s.evidence) || String(s.operation || ''),
      status: String(s.status || ''),
      error: '',
    }));
  }
  const live = (S.steps || []).map((s, i) => ({
    key: 'l' + i,
    kind: s.ok === true ? 'ok' : (s.ok === false ? 'err' : 'pending'),
    op: 'Act',
    detail: s.line || '',
    status: s.ok === true ? 'succeeded' : (s.ok === false ? 'failed' : 'running'),
    error: s.error || '',
  }));
  return live;
}
function stepIcon(kind) { return kind === 'ok' ? '✓' : kind === 'err' ? '✕' : kind === 'warn' ? '!' : '●'; }
function phaseClass(phase) {
  if (phase === 'completed' || phase === 'done') return 'done';
  if (phase === 'failed') return 'failed';
  if (phase === 'cancelled' || phase === 'stopped' || phase === 'unknown') return 'stopped';
  return 'active';
}
function runActionBtn(cap, act, label, extra) {
  if (!capOf(cap)) return '';
  return `<button class="${extra ? 'btn ghost small' : 'pill-btn'}" data-act="${act}">${esc(label)}</button>`;
}
function runCardHtml(run) {
  const phase = run.phase || 'running';
  const active = runIsActive(run);
  const phaseLabel = TASK_PHASE_LABEL[phase] || phase;
  const pcls = phaseClass(phase);
  const modeLabel = run.mode ? (MODE_LABEL[run.mode] || run.mode) : '';
  const appName = run.app || (S.settings && S.settings.private_app) || 'Full screen';
  const title = run.title || 'Task';
  const usable = run.revision != null;
  const steps = runSteps(run);
  const verified = run.verified_count;
  const total = run.total;
  const pct = verified != null && total ? Math.max(0, Math.min(100, Math.round(verified / total * 100))) : null;
  const started = run.started_at;
  const end = run.finished_at || (active ? null : run.updated_at);
  const elapsedAttr = started ? `data-elapsed data-start="${esc(started)}"${end ? ` data-end="${esc(end)}"` : ''}` : '';

  let headActions = '';
  if (active && usable) {
    if (phase === 'paused') headActions += runActionBtn('resume', 'task-resume', 'Resume');
    else if (phase !== 'pausing' && phase !== 'cancelling') headActions += runActionBtn('pause', 'task-pause', 'Pause');
    headActions += runActionBtn('revise', 'task-revise', 'Revise…');
    headActions += runActionBtn('cancel', 'task-cancel', 'Stop', 'stop');
  }

  let h = `<section class="card run-card${active ? ' active' : ' terminal'}" data-run-id="${esc(run.id)}">`;
  h += `<div class="run-head">
    <div class="run-head-main">
      <div class="eyebrow">${active ? 'Current run' : 'Last run'}</div>
      <div class="task-title">${esc(title)}</div>
      <div class="run-meta">
        <span class="run-chip" title="Target app">${esc(appName)}</span>
        ${modeLabel ? `<span class="run-chip mode">${esc(modeLabel)}</span>` : ''}
        <span class="run-phase ${esc(pcls)}"><span class="dot"></span>${esc(phaseLabel)}</span>
        ${started ? `<span class="run-elapsed" ${elapsedAttr}>${esc(fmtClock(Math.max(0, (end || Date.now() / 1000) - started)))}</span>` : ''}
      </div>
    </div>
    <div class="run-actions">${headActions}</div>
  </div>`;

  if (pct != null) {
    h += `<div class="run-progress"><div class="run-bar"><span style="width:${pct}%"></span></div>
      <span class="run-progress-text">${esc(verified)} / ${esc(total)} verified</span></div>`;
  }

  // Step timeline
  h += '<div class="run-section"><div class="run-section-head"><span class="eyebrow">Steps</span>';
  if (steps.length) h += `<span class="run-count">${steps.length} recorded</span>`;
  h += '</div>';
  if (steps.length) {
    h += '<div class="timeline">';
    for (const s of steps) {
      h += `<div class="tstep ${esc(s.kind)}"><span class="mark">${stepIcon(s.kind)}</span>
        <div class="tstep-body"><div class="tstep-line"><span class="tstep-op">${esc(s.op)}</span><span class="tstep-detail">${esc(s.detail)}</span></div>
        <div class="tstep-sub"><span class="tstep-status">${esc(s.status)}</span>${s.error ? `<span class="errtext">${esc(s.error)}</span>` : ''}</div></div></div>`;
    }
    h += '</div>';
  } else if (active) {
    h += '<div class="run-placeholder">Waiting for the first step…</div>';
  } else {
    h += '<div class="run-placeholder">No steps were recorded for this run.</div>';
  }
  h += '</div>';

  // Evidence
  const journalN = Array.isArray(run.steps) ? run.steps.length : 0;
  if (verified != null || total != null || journalN) {
    h += `<div class="run-section"><div class="run-section-head"><span class="eyebrow">Evidence</span></div>
      <div class="evidence-row">
        ${verified != null || total != null ? `<span class="evidence-chip"><strong>${esc(verified != null ? verified : 0)}</strong>${total != null ? ' / ' + esc(total) : ''} verified</span>` : ''}
        ${journalN ? `<span class="evidence-chip"><strong>${esc(journalN)}</strong> in journal</span>` : ''}
        <span class="evidence-note">Checks stay on this PC</span>
      </div></div>`;
  }

  // Result / failure card for terminal phases
  if (!active) {
    const isFail = phase === 'failed';
    const resLabel = isFail ? 'Failed' : (phase === 'completed' || phase === 'done') ? 'Completed' : (phase === 'cancelled' ? 'Cancelled' : phase === 'stopped' ? 'Stopped' : 'Result unknown');
    let summary = run.result_summary || '';
    if (!summary) summary = isFail ? 'The task did not finish.' : (phase === 'completed' || phase === 'done' ? 'Task finished.' : resLabel + '.');
    const errText = run.last_error && run.last_error !== summary ? run.last_error : '';
    h += `<div class="run-result ${isFail ? 'err' : ''}">
      <div class="run-result-head"><span class="eyebrow">Result</span><span class="run-phase ${esc(pcls)}"><span class="dot"></span>${esc(resLabel)}</span></div>
      <div class="run-result-text">${esc(summary)}</div>
      ${errText ? `<div class="run-result-err">${esc(errText)}</div>` : ''}
      <div class="run-result-actions">
        <button class="btn ghost small" data-act="run-again" data-title="${esc(title)}" title="Put this task back in the box — nothing runs until you press Enter">Use again</button>
        ${usable ? runActionBtn('revise', 'task-revise', 'Revise…', 'ghost') : ''}
        <button class="btn ghost small" data-act="run-dismiss">Close</button>
      </div>
    </div>`;
  }
  h += '</section>';
  return h;
}

function recentTasksHtml() {
  const all = S.tasks || [];
  if (!all.length) return '';
  const recent = [...all].reverse().slice(0, 3);
  let h = `<section class="card recent-card"><div class="card-head"><span class="eyebrow">Recent tasks</span><span class="spacer"></span>
    <button class="link-btn" data-act="open-history">View history</button></div>`;
  for (const t of recent) {
    const cls = t.state || 'done';
    const dot = cls === 'active' || cls === 'queued' ? 'orange' : cls === 'done' ? 'green' : 'amber';
    h += `<div class="recent-row"><span class="dot ${dot}"></span><span class="recent-title">${esc(t.title || 'Task')}</span><span class="recent-state">${esc(STATE_LABEL[cls] || cls)}</span></div>`;
  }
  h += '</section>';
  return h;
}

function scopeSummaryHtml(mode, app) {
  const label = MODE_LABEL[mode] || mode;
  const desc = MODE_DESC[mode] || '';
  const stop = MODE_STOP[mode] || 'Stop anytime';
  const where = app || 'Full screen (all windows)';
  let warn = '';
  if (mode === 'background' && !app) warn = 'Choose an app for In-app mode, or switch to Preview only.';
  else if (!app) warn = 'Full screen touches all visible windows.';
  return `<span class="scope-text"><strong>${esc(label)}</strong> · ${esc(where)} — ${esc(desc)}</span>
    <span class="scope-meta">${warn ? `<span class="scope-warn">${esc(warn)}</span>` : ''}<span class="scope-stop">${esc(stop)}</span></span>`;
}

function renderWorkspace() {
  // rail active state + view visibility
  $('navHome').classList.toggle('active', view === 'home');
  $('navHistory').classList.toggle('active', view === 'history');
  $('navSettings').classList.toggle('active', view === 'settings');
  $('viewHome').classList.toggle('hidden', view !== 'home');
  $('viewHistory').classList.toggle('hidden', view !== 'history');
  $('viewSettings').classList.toggle('hidden', view !== 'settings');

  if (view === 'home') renderHome();
  if (view === 'history') renderHistory();
  if (view === 'settings') renderSettingsMeta();
}

function renderHome() {
  const mode = S.settings.mode || 'dry-run';
  const ds = desktopSettings();
  document.body.dataset.reducedMotion = ds.reduced_motion ? 'true' : 'false';
  $('desktopCardMount').innerHTML = desktopCardHtml();
  const scripted = S.settings.spec && S.settings.spec.startsWith('fake:');
  document.querySelectorAll('#modes button').forEach((b) => {
    const m = b.dataset.mode;
    b.classList.toggle('active', m === mode);
    const locked = scripted && m !== 'dry-run' && m !== 'guide';
    b.disabled = locked;
    b.title = locked ? 'The Demo model plans in Preview only' : (MODE_DESC[m] || '');
  });
  const app = S.settings.private_app || '';
  $('heroModeBadge').textContent = MODE_LABEL[mode] || mode;
  $('scopeSummary').innerHTML = scopeSummaryHtml(mode, app);

  const appSig = JSON.stringify([S.apps.map((a) => [a.exe, a.title]), S.settings.private_app, S.apps_loaded]);
  if (appSig !== lastAppsSig) {
    lastAppsSig = appSig;
    const sel = $('appSelect');
    let opts = '<option value="">Full screen — all windows</option>';
    const cur = S.settings.private_app || '';
    let found = cur === '';
    for (const a of S.apps) {
      if (a.exe.toLowerCase() === cur.toLowerCase()) found = true;
      opts += `<option value="${esc(a.exe)}">${esc(a.exe)} — ${esc(a.title)}</option>`;
    }
    if (!found && cur) opts += `<option value="${esc(cur)}">${esc(cur)}</option>`;
    sel.innerHTML = opts;
    sel.value = cur;
  }

  const liveOn = !!S.live.on;
  const busysession = S.session.phase === 'busy' || liveOn || S.ptt.recording;
  $('liveBtn').classList.toggle('on', liveOn);
  $('liveBtn').disabled = !S.mic_available && !liveOn;
  $('liveBtn').title = S.mic_available ? 'Always-on live voice (uses the microphone)' : 'No microphone found';
  $('stopBtn').classList.toggle('hidden', !busysession);
  $('micBtn').classList.toggle('recording', !!S.ptt.recording);
  $('micBtn').disabled = !S.mic_available;
  $('composerBox').classList.toggle('recording', !!S.ptt.recording);

  // confirm banner (kept above the run card so the task stays visible)
  const cb = $('confirmBanner');
  if (S.confirm) {
    cb.classList.remove('hidden');
    cb.innerHTML = `<div class="txt"><strong>Confirmation needed</strong>${esc(S.confirm.summary)}</div>
      <button class="btn ghost small" data-act="confirm" data-id="${esc(S.confirm.id)}" data-ok="0">Cancel</button>
      <button class="btn primary small" data-act="confirm" data-id="${esc(S.confirm.id)}" data-ok="1">Approve</button>`;
  } else { cb.classList.add('hidden'); cb.innerHTML = ''; }

  // Task Run View (or Idle: recent tasks)
  let run = runView();
  if (run && !runIsActive(run)) {
    const key = run.id + ':' + (run.phase || '') + ':' + (run.finished_at || run.updated_at || '');
    if (dismissedRunKey === key) run = null;
  } else if (run) {
    dismissedRunKey = '';
  }
  const activeRun = runIsActive(run);
  const taskEl = $('taskCard');
  if (run) taskEl.innerHTML = runCardHtml(run);
  else taskEl.innerHTML = recentTasksHtml();

  // composer placeholder: while a run is active, text is a progress question / follow-up
  $('cmdInput').placeholder = activeRun ? 'Ask about progress or add an instruction…' : 'Ask Aivela to do something…';

  let sub;
  if (S.ptt.recording) sub = 'Listening… release the shortcut to send';
  else if (liveOn) sub = 'Live voice' + (S.live.provider ? ' · ' + S.live.provider : '') + ' · on';
  else if (activeRun) sub = 'Task: ' + (TASK_PHASE_LABEL[run.phase] || run.phase);
  else if (S.session.phase === 'busy') sub = 'Working on your request…';
  else if (S.brain.state === 'starting') sub = 'Starting the brain…';
  else if (S.brain.state === 'error') sub = 'The brain is not available';
  else if (!S.session.verified) sub = 'Connected · brain not verified';
  else sub = 'Ready for a new task';
  $('heroSub').textContent = sub;

  // answer card
  const ansEl = $('answerCard');
  if (S.say) {
    ansEl.innerHTML = `<div class="answer-card"><div class="answer-head"><div class="answer-avatar"><span class="brand-mark xs" aria-hidden="true"></span></div><span class="answer-label">Aivela says</span></div><div class="answer-text">${esc(S.say)}</div></div>`;
  } else { ansEl.innerHTML = ''; }

  // live transcripts
  const liveEl = $('liveCard');
  if (S.transcripts && S.transcripts.length) {
    let lh = `<div class="live-card"><div class="eyebrow">${liveOn ? 'Live voice · on' : 'Live transcript'}</div>`;
    for (const t of S.transcripts.slice(-8)) {
      lh += `<div class="live-line ${esc(t.role)}"><span class="who">${t.role === 'user' ? 'You' : 'Aivela'}</span><span class="txt">${esc(t.text)}</span></div>`;
    }
    if (S.live.error) lh += `<div class="live-line"><span class="txt" style="color:var(--red)">${esc(S.live.error)}</span></div>`;
    liveEl.innerHTML = lh + '</div>';
  } else { liveEl.innerHTML = ''; }

  // quick actions: idle only
  $('quickRow').classList.toggle('hidden', !!run || S.session.phase === 'busy');

  // activity feed (no chat bubbles — compact event log of this session)
  const actEl = $('activityCard');
  const rows = (S.entries || []).filter((e) => e.role !== 'say');
  if (rows.length && !run) {
    let ah = '<div class="card"><div class="eyebrow" style="margin-bottom:4px">Activity</div>';
    for (const e of rows.slice(-6)) {
      ah += `<div class="activity-row ${esc(e.role)}"><span class="ar-dot"></span><span class="ar-text">${esc(e.text)}</span></div>`;
    }
    if (rows.length > 6) ah += `<div class="activity-more">+ ${rows.length - 6} earlier events</div>`;
    actEl.innerHTML = ah + '</div>';
  } else { actEl.innerHTML = ''; }

  // footer line
  $('disclosure').textContent = S.disclosure || S.session.detail || '';
  const vchip = $('verifiedChip');
  if (S.brain.state === 'ready') {
    if (S.session.verified) { vchip.className = 'verified'; vchip.textContent = 'brain verified'; }
    else { vchip.className = 'verified warn'; vchip.textContent = 'not verified'; }
  } else { vchip.className = 'verified hidden'; vchip.textContent = ''; }
  const ni = $('notesInline');
  if (S.brain.error) { ni.className = 'foot-note err'; ni.textContent = S.brain.error; ni.title = S.brain.error; }
  else if (S.brain.notes && S.brain.notes.length) { ni.className = 'foot-note'; ni.textContent = S.brain.notes[0]; ni.title = S.brain.notes.join('\n'); }
  else { ni.className = 'foot-note'; ni.textContent = ''; ni.title = ''; }
}

/* Elapsed clock for an active run, updated without a full re-render. */
setInterval(() => {
  document.querySelectorAll('[data-elapsed]').forEach((el) => {
    const start = Number(el.dataset.start);
    if (!Number.isFinite(start) || start <= 0) return;
    const end = Number(el.dataset.end) || (Date.now() / 1000);
    el.textContent = fmtClock(Math.max(0, end - start));
  });
}, 1000);
