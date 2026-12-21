function renderHistory() {
  const tasks = [...(S.tasks || [])].reverse();
  $('histCount').textContent = `${tasks.length} task${tasks.length === 1 ? '' : 's'}`;
  if (!tasks.length) {
    $('histList').innerHTML = `<div class="empty-page"><div class="big"><svg width="30" height="30" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg></div><h3>No tasks yet</h3><p>Tasks you ask Aivela to do will show up here.</p></div>`;
    return;
  }
  let h = '';
  tasks.forEach((t, i) => {
    const cls = t.state || 'done';
    const notes = Array.isArray(t.notes) ? t.notes : [];
    h += `<details class="hist-item"${i === 0 ? ' open' : ''}><summary>
      <svg class="hist-caret" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></svg>
      <span class="hist-title">${esc(t.title || 'Task')}</span>
      <span class="state-badge ${esc(cls)}">${esc(STATE_LABEL[cls] || cls)}</span>
    </summary><div class="hist-body">${notes.length ? notes.map((n) => `<div class="note">${esc(n)}</div>`).join('') : '<div class="muted small">No notes for this task.</div>'}</div></details>`;
  });
  $('histList').innerHTML = h;
}
