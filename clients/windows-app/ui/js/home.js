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
  const surfaceText = ds.idle_visibility === 'icon' ? t('surface.icon') : t('surface.hidden');
  const activeSurface = d.surface && d.surface !== 'hidden' && d.surface !== 'icon' && t('surface.' + d.surface) !== 'surface.' + d.surface
    ? surfaceLabel(d.surface) : null;
  const hotkey = (S && S.hotkey) || 'Ctrl+Alt+Space';
  const hiddenHint = ds.idle_visibility === 'icon' ? t('home.desktop.idleOn') : t('home.desktop.idleOff');
  return `<section class="card desktop-card" id="desktopCard">
    <div class="card-head"><span class="eyebrow">${esc(t('home.desktop.title'))}</span><span class="spacer"></span>
      ${activeSurface ? `<span class="state-badge active"><span class="off-dot"></span>${esc(t('home.desktop.active', { surface: activeSurface }))}</span>` : ''}
      <span class="state-badge${ds.idle_visibility === 'icon' ? ' active' : ''}"><span class="off-dot"></span>${esc(t('home.desktop.desktop', { surface: surfaceText }))}</span></div>
    <div class="desktop-row"><span class="dk">${esc(t('home.desktop.shortcut'))}</span><span class="hotkey desktop-hotkey">${esc(hotkey)}</span>
      <span class="dk-hint">${esc(t('home.desktop.hint'))}</span></div>
    <div class="desktop-row"><button class="btn primary small" data-act="open-quick">${esc(t('home.desktop.openQuick'))}</button></div>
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
  const map = { act: 'act', action: 'act', click: 'act', type: 'act', key: 'act', input: 'act', observe: 'observe', observation: 'observe', plan: 'plan', planning: 'plan', verify: 'verify', verification: 'verify', confirm: 'confirm', recover: 'recover' };
  const key = map[p];
  if (key) return t('run.step.' + key);
  return p ? p.charAt(0).toUpperCase() + p.slice(1) : t('run.step.generic');
}
function stepStatusText(status) {
  const k = 'run.status.' + String(status || '').toLowerCase();
  const v = t(k);
  return v === k ? String(status || '') : v;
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
    op: t('run.step.act'),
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
  const phaseText = phaseLabel(phase);
  const pcls = phaseClass(phase);
  const modeText = run.mode ? modeLabel(run.mode) : '';
  const appName = run.app || (S.settings && S.settings.private_app) || t('run.fullScreen');
  const title = run.title || t('run.task');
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
    if (phase === 'paused') headActions += runActionBtn('resume', 'task-resume', t('run.resume'));
    else if (phase !== 'pausing' && phase !== 'cancelling') headActions += runActionBtn('pause', 'task-pause', t('run.pause'));
    headActions += runActionBtn('revise', 'task-revise', t('run.revise'));
    headActions += runActionBtn('cancel', 'task-cancel', t('run.stop'), 'stop');
  }

  let h = `<section class="card run-card${active ? ' active' : ' terminal'}" data-run-id="${esc(run.id)}">`;
  h += `<div class="run-head">
    <div class="run-head-main">
      <div class="eyebrow">${esc(active ? t('run.current') : t('run.last'))}</div>
      <div class="task-title">${esc(title)}</div>
      <div class="run-meta">
        <span class="run-chip">${esc(appName)}</span>
        ${modeText ? `<span class="run-chip mode">${esc(modeText)}</span>` : ''}
        <span class="run-phase ${esc(pcls)}"><span class="dot"></span>${esc(phaseText)}</span>
        ${started ? `<span class="run-elapsed" ${elapsedAttr}>${esc(fmtClock(Math.max(0, (end || Date.now() / 1000) - started)))}</span>` : ''}
      </div>
    </div>
    <div class="run-actions">${headActions}</div>
  </div>`;

  if (pct != null) {
    h += `<div class="run-progress"><div class="run-bar"><span style="width:${pct}%"></span></div>
      <span class="run-progress-text">${esc(t('run.verified', { done: verified, total: total }))}</span></div>`;
  }

  // Step timeline
  h += `<div class="run-section"><div class="run-section-head"><span class="eyebrow">${esc(t('run.steps'))}</span>`;
  if (steps.length) h += `<span class="run-count">${esc(t('run.recorded', { n: steps.length }))}</span>`;
  h += '</div>';
  if (steps.length) {
    h += '<div class="timeline">';
    for (const s of steps) {
      h += `<div class="tstep ${esc(s.kind)}"><span class="mark">${stepIcon(s.kind)}</span>
        <div class="tstep-body"><div class="tstep-line"><span class="tstep-op">${esc(s.op)}</span><span class="tstep-detail">${esc(s.detail)}</span></div>
        <div class="tstep-sub"><span class="tstep-status">${esc(stepStatusText(s.status))}</span>${s.error ? `<span class="errtext">${esc(s.error)}</span>` : ''}</div></div></div>`;
    }
    h += '</div>';
  } else if (active) {
    h += `<div class="run-placeholder">${esc(t('run.waiting'))}</div>`;
  } else {
    h += `<div class="run-placeholder">${esc(t('run.noSteps'))}</div>`;
  }
  h += '</div>';

  // Evidence
  const journalN = Array.isArray(run.steps) ? run.steps.length : 0;
  if (verified != null || total != null || journalN) {
    const vText = total != null
      ? t('run.verified', { done: verified != null ? verified : 0, total: total })
      : t('run.verifiedN', { done: verified != null ? verified : 0 });
    h += `<div class="run-section"><div class="run-section-head"><span class="eyebrow">${esc(t('run.evidence'))}</span></div>
      <div class="evidence-row">
        ${verified != null || total != null ? `<span class="evidence-chip">${esc(vText)}</span>` : ''}
        ${journalN ? `<span class="evidence-chip">${esc(t('run.inJournal', { n: journalN }))}</span>` : ''}
        <span class="evidence-note">${esc(t('run.staysLocal'))}</span>
      </div></div>`;
  }

  // Result / failure card for terminal phases
  if (!active) {
    const isFail = phase === 'failed';
    const resLabel = isFail ? t('run.failed') : (phase === 'completed' || phase === 'done') ? t('run.completed') : (phase === 'cancelled' ? t('run.cancelled') : phase === 'stopped' ? t('run.stopped') : t('run.unknown'));
    let summary = run.result_summary || '';
    if (!summary) {
      summary = isFail ? t('run.summaryFailed')
        : (phase === 'completed' || phase === 'done') ? t('run.summaryDone')
          : t('run.summaryTerminated', { status: resLabel });
    }
    const errText = run.last_error && run.last_error !== summary ? run.last_error : '';
    h += `<div class="run-result ${isFail ? 'err' : ''}">
      <div class="run-result-head"><span class="eyebrow">${esc(t('run.result'))}</span><span class="run-phase ${esc(pcls)}"><span class="dot"></span>${esc(resLabel)}</span></div>
      <div class="run-result-text">${esc(summary)}</div>
      ${errText ? `<div class="run-result-err">${esc(errText)}</div>` : ''}
      <div class="run-result-actions">
        <button class="btn ghost small" data-act="run-again" data-title="${esc(title)}" title="${esc(t('run.useAgainTitle'))}">${esc(t('run.useAgain'))}</button>
        ${usable ? runActionBtn('revise', 'task-revise', t('run.revise'), 'ghost') : ''}
        <button class="btn ghost small" data-act="run-dismiss">${esc(t('run.close'))}</button>
      </div>
    </div>`;
  }
  h += '</section>';
  return h;
}

function entryText(e) {
  if (!e || e.role !== 'system') return e ? e.text : '';
  const map = {
    'Settings saved.': 'activity.settingsSaved',
    'Stopped.': 'activity.stopped',
    'Approved.': 'activity.approved',
    'Declined.': 'activity.declined',
    'Confirmation timed out: denied.': 'activity.confirmTimeout',
    'Background mode needs a target app: pick one first.': 'activity.bgNeedsApp',
    'No microphone found: connect one and restart Aivela.': 'activity.noMic',
  };
  if (map[e.text]) return t(map[e.text]);
  const m = /^Removed the saved (.+)\.$/.exec(e.text || '');
  if (m) return t('activity.removedKey', { env: m[1] });
  return e.text;
}

function recentTasksHtml() {
  const all = S.tasks || [];
  if (!all.length) return '';
  const recent = [...all].reverse().slice(0, 3);
  let h = `<section class="card recent-card"><div class="card-head"><span class="eyebrow">${esc(t('recent.title'))}</span><span class="spacer"></span>
    <button class="link-btn" data-act="open-history">${esc(t('recent.viewHistory'))}</button></div>`;
  for (const task of recent) {
    const cls = task.state || 'done';
    const dot = cls === 'active' || cls === 'queued' ? 'orange' : cls === 'done' ? 'green' : 'amber';
    h += `<div class="recent-row"><span class="dot ${dot}"></span><span class="recent-title">${esc(task.title || t('common.task'))}</span><span class="recent-state">${esc(stateLabel(cls))}</span></div>`;
  }
  h += '</section>';
  return h;
}

function scopeSummaryHtml(mode, app) {
  const label = modeLabel(mode);
  const desc = modeDesc(mode);
  const stop = modeStop(mode);
  const where = app || t('scope.fullScreen');
  let warn = '';
  if (mode === 'background' && !app) warn = t('scope.needApp');
  else if (!app) warn = t('scope.fullScreenWarn');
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
    b.title = locked ? t('scope.demoLocked') : modeDesc(m);
  });
  const app = S.settings.private_app || '';
  $('heroModeBadge').textContent = modeLabel(mode);
  $('scopeSummary').innerHTML = scopeSummaryHtml(mode, app);

  const appSig = JSON.stringify([S.apps.map((a) => [a.exe, a.title]), S.settings.private_app, S.apps_loaded]);
  if (appSig !== lastAppsSig) {
    lastAppsSig = appSig;
    const sel = $('appSelect');
    let opts = `<option value="">${esc(t('scope.fullScreenOption'))}</option>`;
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
  const liveOff = !S.settings.live_provider || S.settings.live_provider === 'off';
  const liveReady = S.settings.live_available === true || liveOn;
  $('liveBtn').classList.toggle('on', liveOn);
  $('liveBtn').disabled = (!S.mic_available && !liveOn) || (!liveReady && !liveOn);
  $('liveBtn').title = liveOff ? t('hero.liveOff')
    : (!liveReady ? t('hero.liveMissingKey')
      : (S.mic_available ? t('hero.liveTitle') : t('hero.liveNoMic')));
  $('stopBtn').classList.toggle('hidden', !busysession);
  $('micBtn').classList.toggle('recording', !!S.ptt.recording);
  $('micBtn').disabled = !S.mic_available;
  $('composerBox').classList.toggle('recording', !!S.ptt.recording);

  // confirm banner (kept above the run card so the task stays visible)
  const cb = $('confirmBanner');
  if (S.confirm) {
    cb.classList.remove('hidden');
    cb.innerHTML = `<div class="txt"><strong>${esc(t('confirm.needed'))}</strong>${esc(S.confirm.summary)}</div>
      <button class="btn ghost small" data-act="confirm" data-id="${esc(S.confirm.id)}" data-ok="0">${esc(t('confirm.cancel'))}</button>
      <button class="btn primary small" data-act="confirm" data-id="${esc(S.confirm.id)}" data-ok="1">${esc(t('confirm.approve'))}</button>`;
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
  $('cmdInput').placeholder = activeRun ? t('hero.placeholderRun') : t('hero.placeholder');

  let sub;
  if (S.ptt.recording) sub = t('status.listeningRelease');
  else if (liveOn) sub = t('status.liveVoiceOn', { provider: S.live.provider ? ' · ' + S.live.provider : '' });
  else if (activeRun) sub = t('status.task', { phase: phaseLabel(run.phase) });
  else if (S.session.phase === 'busy') sub = t('status.workingOnRequest');
  else if (S.brain.state === 'starting') sub = t('status.startingBrain');
  else if (S.brain.state === 'error') sub = t('status.brainUnavailable');
  else if (!S.session.verified) sub = t('status.connectedUnverified');
  else sub = t('status.readyTask');
  $('heroSub').textContent = sub;

  // answer card
  const ansEl = $('answerCard');
  if (S.say) {
    ansEl.innerHTML = `<div class="answer-card"><div class="answer-head"><div class="answer-avatar"><span class="brand-mark xs" aria-hidden="true"></span></div><span class="answer-label">${esc(t('answer.says'))}</span></div><div class="answer-text">${esc(S.say)}</div></div>`;
  } else { ansEl.innerHTML = ''; }

  // live transcripts
  const liveEl = $('liveCard');
  const hasTranscripts = S.transcripts && S.transcripts.length;
  if (hasTranscripts || S.live.error) {
    let lh = `<div class="live-card"><div class="eyebrow">${esc(liveOn ? t('status.liveVoiceOn', { provider: '' }) : t('live.errorTitle'))}</div>`;
    if (hasTranscripts) {
      for (const tr of S.transcripts.slice(-8)) {
        lh += `<div class="live-line ${esc(tr.role)}"><span class="who">${esc(tr.role === 'user' ? t('answer.you') : t('answer.aivela'))}</span><span class="txt">${esc(tr.text)}</span></div>`;
      }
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
    let ah = `<div class="card"><div class="eyebrow" style="margin-bottom:4px">${esc(t('activity.title'))}</div>`;
    for (const e of rows.slice(-6)) {
      ah += `<div class="activity-row ${esc(e.role)}"><span class="ar-dot"></span><span class="ar-text">${esc(entryText(e))}</span></div>`;
    }
    if (rows.length > 6) ah += `<div class="activity-more">${esc(t('activity.more', { n: rows.length - 6 }))}</div>`;
    actEl.innerHTML = ah + '</div>';
  } else { actEl.innerHTML = ''; }

  // footer line
  $('disclosure').textContent = S.disclosure || S.session.detail || '';
  const vchip = $('verifiedChip');
  if (S.brain.state === 'ready') {
    if (S.session.verified) { vchip.className = 'verified'; vchip.textContent = t('footer.brainVerified'); }
    else { vchip.className = 'verified warn'; vchip.textContent = t('footer.notVerified'); }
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
