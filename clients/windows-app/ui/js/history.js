function renderHistory() {
  const tasks = [...(S.tasks || [])].reverse();
  $('histCount').textContent = tasks.length === 1 ? t('history.countOne', { n: 1 }) : t('history.countMany', { n: tasks.length });
  if (!tasks.length) {
    $('histList').innerHTML = `<div class="empty-page"><div class="big"><svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></div><h3>${esc(t('history.emptyTitle'))}</h3><p>${esc(t('history.emptyP'))}</p></div>`;
    return;
  }
  let h = '';
  tasks.forEach((tt, i) => {
    const cls = tt.state || 'done';
    const notes = Array.isArray(tt.notes) ? tt.notes : [];
    h += `<details class="hist-item"${i === 0 ? ' open' : ''}><summary>
      <svg class="hist-caret" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>
      <span class="hist-title">${esc(tt.title || t('common.task'))}</span>
      <span class="state-badge ${esc(cls)}">${esc(stateLabel(cls))}</span>
    </summary><div class="hist-body">${notes.length ? notes.map((n) => `<div class="note">${esc(n)}</div>`).join('') : `<div class="muted small">${esc(t('history.noNotes'))}</div>`}</div></details>`;
  });
  $('histList').innerHTML = h;
}
