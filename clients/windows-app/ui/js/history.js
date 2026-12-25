let historySelectedId = null;
let historyCopied = false;

function renderHistory() {
  const mount = $('settingsMount');
  if (mount) renderHistoryV2(mount);
}

function renderHistoryV2(mount) {
  const tasks = [...(S.tasks || [])].reverse();
  const countText = tasks.length === 1 ? t('history.countOne', { n: 1 }) : t('history.countMany', { n: tasks.length });
  let h = `<div class="hist-head" style="display:flex;align-items:flex-start;gap:10px;margin-bottom:12px">
    <div style="flex:1"><h2 style="margin:0">${esc(t('history.title'))}</h2><p class="lead" style="margin:3px 0 0">${esc(t('history.lead'))}</p></div>
    <span class="chip" style="margin-top:4px">${esc(countText)}</span></div>`;
  if (!tasks.length) {
    h += `<div class="empty-page"><div class="big"><svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></div>
      <h3>${esc(t('history.emptyTitle'))}</h3><p>${esc(t('history.emptyP'))}</p></div>`;
    mount.innerHTML = h;
    return;
  }
  if (!historySelectedId || !tasks.some((t2) => String(t2.id) === String(historySelectedId))) {
    historySelectedId = tasks[0].id;
  }
  const listHtml = tasks.map((task) => {
    const cls = task.state || 'done';
    const notes = Array.isArray(task.notes) ? task.notes : [];
    const run = (S.run && String(S.run.id) === String(task.id)) ? S.run : null;
    const subBits = [stateLabel(cls)];
    if (run && run.app) subBits.push(run.app);
    else if (notes.length) subBits.push(`${notes.length} note${notes.length === 1 ? '' : 's'}`);
    return `<button class="hist-item p-box${String(task.id) === String(historySelectedId) ? ' on' : ''}" type="button" data-hist-id="${esc(task.id)}">
      <b>${esc(task.title || t('common.task'))}</b><small>${esc(subBits.join(' · '))}</small></button>`;
  }).join('');
  h += `<div class="hist-wrap"><div class="hist-list" id="histList">${listHtml}</div><div class="hist-detail p-box" id="histDetail"></div></div>`;
  mount.innerHTML = h;
  mount.querySelectorAll('.hist-item').forEach((b) => {
    b.addEventListener('click', () => {
      historySelectedId = b.dataset.histId;
      historyCopied = false;
      renderHistoryV2(mount);
    });
  });
  renderHistoryDetail();
}

function historyTaskRun(task) {
  if (!task) return null;
  if (S.run && String(S.run.id) === String(task.id)) return S.run;
  if (S.tasks && task.id === historySelectedId && S.run && S.current_task && String(S.current_task) === String(task.id)) return S.run;
  return null;
}

function renderHistoryDetail() {
  const el = $('histDetail');
  if (!el) return;
  const tasks = [...(S.tasks || [])].reverse();
  const task = tasks.find((t2) => String(t2.id) === String(historySelectedId));
  if (!task) { el.innerHTML = `<p class="muted">${esc(t('history.selectTask'))}</p>`; return; }
  const cls = task.state || 'done';
  const notes = Array.isArray(task.notes) ? task.notes : [];
  const run = historyTaskRun(task);
  const steps = run && Array.isArray(run.steps) ? run.steps : [];
  const app = run && run.app ? run.app : '';
  const mode = run && run.mode ? run.mode : '';
  const title = task.title || t('common.task');
  let duration = '';
  if (run && run.started_at) {
    const end = run.finished_at || run.updated_at || (Date.now() / 1000);
    const sec = Math.max(0, Math.floor(end - run.started_at));
    duration = Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');
  }
  let h = `<h3>${esc(title)}</h3><div class="hist-meta">
    ${app ? `<span class="chip">${esc(app)}</span>` : ''}
    ${mode ? `<span class="chip mode">${esc(modeLabel(mode))}</span>` : ''}
    <span class="chip">${esc(stateLabel(cls))}</span>
    ${duration ? `<span class="chip">${esc(t('history.duration', { v: duration }))}</span>` : ''}
  </div>`;
  // Steps
  h += `<div class="receipt p-box"><div class="t">${esc(t('history.steps'))}</div><ul>`;
  if (steps.length) {
    steps.slice(-20).forEach((s) => {
      const st = String(s.status || '').toLowerCase();
      const ok = ['succeeded', 'success', 'ok', 'done', 'completed', 'verified'].includes(st);
      const fail = ['failed', 'error', 'denied', 'rejected'].includes(st);
      const mark = ok ? '✓' : (fail ? '✕' : '●');
      const cls2 = ok ? 'ok' : (fail ? 'run' : 'run');
      const op = stepOpLabel(s.operation);
      let ev = '';
      if (s.evidence && typeof s.evidence === 'object') {
        const keys = Object.keys(s.evidence).slice(0, 2);
        ev = keys.map((k) => `${k}: ${typeof s.evidence[k] === 'object' ? '…' : String(s.evidence[k]).slice(0, 32)}`).join(' · ');
      }
      h += `<li><span class="${cls2}">${mark}</span><span>${esc(op)}${ev ? ' · ' + esc(ev) : ''}</span></li>`;
    });
  } else if (notes.length) {
    notes.forEach((n) => { h += `<li><span class="ok">✓</span><span>${esc(n)}</span></li>`; });
  } else {
    h += `<li><span class="ok">•</span><span>${esc(t('history.noSteps'))}</span></li>`;
  }
  h += '</ul></div>';
  // Result & evidence
  const summary = (run && run.result_summary) || (run && run.last_error) || (notes.length ? notes[notes.length - 1] : '');
  const verified = task.verified_count != null ? task.verified_count : null;
  const total = task.total != null ? task.total : null;
  if (summary || verified != null || steps.length) {
    h += `<div class="receipt p-box"><div class="t">${esc(t('history.result'))}</div><ul>`;
    if (summary) h += `<li><span class="ok">✓</span><span>${esc(summary)}</span></li>`;
    if (verified != null || total != null) {
      const vtxt = total != null
        ? t('history.verified', { done: verified != null ? verified : 0, total })
        : t('run.verifiedN', { done: verified != null ? verified : 0 });
      h += `<li><span class="ok">✓</span><span>${esc(vtxt)}</span></li>`;
    }
    if (steps.length) h += `<li><span class="ok">✓</span><span>${esc(t('run.inJournal', { n: steps.length }))}</span></li>`;
    h += `<li><span class="ok">✓</span><span>${esc(t('history.localChecks'))}</span></li></ul></div>`;
  }
  h += `<div class="hist-actions">
    <button class="btn primary small p-button p-button-primary" id="histAgain" type="button">${esc(t('history.useAgain'))}</button>
    <button class="btn ghost small p-button p-button-default" id="histCopy" type="button">${esc(historyCopied ? t('history.copied') : t('history.copyResult'))}</button>
    <button class="btn ghost small p-button p-button-default" id="histClose" type="button">${esc(t('set.back'))}</button>
  </div>`;
  el.innerHTML = h;
  $('histAgain').addEventListener('click', () => sendIpc({ cmd: 'prefill_input', text: title }));
  $('histClose').addEventListener('click', () => sendIpc({ cmd: 'hide' }));
  $('histCopy').addEventListener('click', async () => {
    const text = summary || title;
    try { await navigator.clipboard.writeText(text); historyCopied = true; renderHistoryDetail(); toast(t('history.copied')); } catch (e) {}
  });
}

function stepOpLabel(op) {
  const p = String(op || '').split(':')[0].toLowerCase();
  const k = 'run.step.' + (p === 'act' ? 'act' : p === 'observe' ? 'observe' : p === 'plan' ? 'plan' : p === 'verify' ? 'verify' : p === 'confirm' ? 'confirm' : p === 'recover' ? 'recover' : 'generic');
  return t(k);
}
