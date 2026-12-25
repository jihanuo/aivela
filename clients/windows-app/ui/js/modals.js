/* ---------------- modal focus management ---------------- */
let modalReturnFocus = null;
const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';
function modalFocusables(m) {
  return Array.from(m.querySelectorAll(FOCUSABLE)).filter((el) => el.offsetWidth > 0 || el.offsetHeight > 0 || el === document.activeElement);
}
function rememberModalFocus() {
  if (!modalReturnFocus) modalReturnFocus = document.activeElement;
}
function restoreModalFocus() {
  const el = modalReturnFocus;
  modalReturnFocus = null;
  if (el && typeof el.focus === 'function') { try { el.focus(); } catch (_) {} }
}
function focusModalFirst(m) {
  const list = modalFocusables(m);
  if (list.length) { try { list[0].focus(); } catch (_) {} }
}
document.addEventListener('keydown', (e) => {
  const m = document.querySelector('.modal:not(.hidden)');
  if (!m) return;
  if (e.key === 'Escape') {
    const cancel = m.querySelector('[data-act="consent-decline"], [data-act="drive-cancel"], [data-act="revise-cancel"]');
    if (cancel) { e.preventDefault(); cancel.click(); }
    return;
  }
  if (e.key !== 'Tab') return;
  const list = modalFocusables(m);
  if (!list.length) return;
  const first = list[0], last = list[list.length - 1];
  const active = document.activeElement;
  if (e.shiftKey && (active === first || !m.contains(active))) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && (active === last || !m.contains(active))) { e.preventDefault(); first.focus(); }
});

/* ---------------- modals ---------------- */
function renderConsent() {
  const m = $('modalConsent');
  if (!S || !S.consent) {
    const wasOpen = !m.classList.contains('hidden');
    m.classList.add('hidden'); m.innerHTML = '';
    if (wasOpen) restoreModalFocus();
    return;
  }
  const names = S.consent.length ? S.consent.map((n) => `<li>${esc(n)}</li>`).join('')
    : `<li>${esc(t('consent.defaultRecipient'))}</li>`;
  const wasHidden = m.classList.contains('hidden');
  m.classList.remove('hidden');
  m.innerHTML = `<div class="dialog p-glass-md">
    <div class="card-icon"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/></svg></div>
    <h3>${esc(t('consent.title'))}</h3>
    <p class="dialog-text">${esc(t('consent.desc'))}</p>
    <ul class="recipients">${names}</ul>
    <p class="dialog-note">${esc(t('consent.note'))}</p>
    <div class="row">
      <button class="btn ghost p-button p-button-default p-button-large" data-act="consent-decline">${esc(t('consent.cancel'))}</button>
      <button class="btn primary p-button p-button-primary p-button-large" data-act="consent-accept">${esc(t('consent.accept'))}</button>
    </div>
  </div>`;
  if (wasHidden) { rememberModalFocus(); focusModalFirst(m); }
}

function openDriveModal(what) {
  modalDriveMode = what;
  const m = $('modalDrive');
  rememberModalFocus();
  m.classList.remove('hidden');
  if (what === 'drive') {
    m.innerHTML = `<div class="dialog p-glass-md">
      <div class="card-icon warn"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/></svg></div>
      <h3>${esc(t('drive.title'))}</h3>
      <p class="dialog-text">${t('drive.desc')}</p>
      <p class="dialog-note">${esc(t('drive.note'))}</p>
      <div class="row">
        <button class="btn ghost p-button p-button-default p-button-large" data-act="drive-cancel">${esc(t('confirm.cancel'))}</button>
        <button class="btn primary p-button p-button-primary p-button-large" data-act="drive-enable">${esc(t('drive.enable'))}</button>
      </div></div>`;
  } else {
    m.innerHTML = `<div class="dialog p-glass-md">
      <div class="card-icon"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M3 9h18"/></svg></div>
      <h3>${esc(t('inapp.title'))}</h3>
      <p class="dialog-text">${t('inapp.desc')}</p>
      <div class="row"><button class="btn primary p-button p-button-primary p-button-large" data-act="drive-cancel">OK</button></div></div>`;
  }
  focusModalFirst(m);
}
function closeDriveModal() { const m = $('modalDrive'); const wasOpen = !m.classList.contains('hidden'); modalDriveMode = null; m.classList.add('hidden'); m.innerHTML = ''; if (wasOpen) restoreModalFocus(); }

/* Revise a running task. The task id/revision come from the snapshot, never
   from user input; the instruction is free text and is sent as-is. */
function openReviseModal() {
  const task = desktopTask();
  if (!task || task.revision == null || !capOf('revise')) return;
  const m = $('modalRevise');
  rememberModalFocus();
  m.classList.remove('hidden');
  m.innerHTML = `<div class="dialog p-glass-md">
    <div class="card-icon"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg></div>
    <h3>${esc(t('revise.title'))}</h3>
    <p class="dialog-text">${esc(t('revise.desc'))}</p>
    <div class="field"><label>${esc(t('revise.instruction'))}</label><input id="reviseInput" class="p-field p-field-large" type="text" autocomplete="off" spellcheck="false" placeholder="${esc(t('revise.placeholder'))}"></div>
    <p class="dialog-note" id="reviseNote"></p>
    <div class="row">
      <button class="btn ghost p-button p-button-default p-button-large" data-act="revise-cancel">${esc(t('revise.cancel'))}</button>
      <button class="btn primary p-button p-button-primary p-button-large" data-act="revise-send">${esc(t('revise.send'))}</button>
    </div></div>`;
  $('reviseInput').focus();
  $('reviseInput').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); sendRevise(); } });
}
function closeReviseModal() { const m = $('modalRevise'); const wasOpen = !m.classList.contains('hidden'); m.classList.add('hidden'); m.innerHTML = ''; if (wasOpen) restoreModalFocus(); }
function sendRevise() {
  const task = desktopTask();
  const input = $('reviseInput');
  const text = input ? input.value.trim() : '';
  if (!task || task.revision == null || !capOf('revise')) { closeReviseModal(); return; }
  if (!text) { const n = $('reviseNote'); if (n) n.textContent = t('revise.empty'); return; }
  sendIpc({ cmd: 'revise', task_id: task.id, revision: task.revision, instruction: text });
  closeReviseModal();
  // No success claim: the card stays as-is until the snapshot confirms it.
}
function sendTaskControl(cmd) {
  const task = desktopTask();
  if (!task || task.revision == null || !capOf(cmd)) return;
  sendIpc({ cmd, task_id: task.id, revision: task.revision });
  // Optimistic UI is deliberately avoided; the next snapshot is the truth.
}
